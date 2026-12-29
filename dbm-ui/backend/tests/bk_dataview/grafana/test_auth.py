# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
import json
from unittest.mock import patch

import pytest
from django.test import RequestFactory

from backend.bk_dataview.grafana.views import ProxyBaseView, ProxyView
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.iam_app.dataclass import ResourceEnum
from backend.iam_app.dataclass.actions import ActionEnum

pytestmark = pytest.mark.django_db

PROMQL_PATH = "/grafana/api/datasources/proxy/1/timeseries/graph_promql_query/"
UNIFY_QUERY_PATH = "/grafana/api/datasources/proxy/1/timeseries/time_series/unify_query/"

BIZ_ID = 100
OTHER_BIZ_ID = 200
NAMESPACE = f"qdrant01-testbiz-{BIZ_ID}"

PLATFORM_NAMESPACE = "ieg-bkbase-vm-bkop"
CLUSTER_BIZ_MAP = {
    "monitor-op-common": {"namespace": PLATFORM_NAMESPACE, "bk_biz_id": BIZ_ID},
    "monitor-op-strategy": {"namespace": PLATFORM_NAMESPACE, "bk_biz_id": BIZ_ID},
    "query-gse": {"namespace": PLATFORM_NAMESPACE, "bk_biz_id": BIZ_ID},
}

CLUSTER_BIZ_MAP_PATH = "backend.bk_dataview.grafana.views.SystemSettings.get_setting_value"


def patch_cluster_biz_map(cluster_map):
    """mock SystemSettings 的平台集群映射配置"""
    return patch(CLUSTER_BIZ_MAP_PATH, return_value=cluster_map)


@pytest.fixture
def qdrant_cluster():
    return Cluster.objects.create(
        name="qdrant01",
        bk_biz_id=BIZ_ID,
        cluster_type=ClusterType.K8sQdrantHa.value,
        immute_domain="qdrant01.test.db",
    )


@pytest.fixture
def pulsar_cluster():
    return Cluster.objects.create(
        name="pulsar01",
        bk_biz_id=BIZ_ID,
        cluster_type=ClusterType.Pulsar.value,
        immute_domain="pulsar01.test.db",
    )


@pytest.fixture
def iam_check():
    with patch.object(ProxyBaseView, "_ProxyBaseView__check_iam_permission", return_value=True) as mock_check:
        yield mock_check


def auth(path, body):
    request = RequestFactory().post(path, data=json.dumps(body), content_type="application/json")
    return ProxyView()._auth(request)


def auth_promql(promql):
    return auth(PROMQL_PATH, {"promql": promql})


def k8s_selector(namespace=NAMESPACE, instance="qdrant01"):
    return f'qdrant_collections_total{{bk_monitor_namespace="{namespace}", app_kubernetes_io_instance="{instance}"}}'


def k8s_ns_selector(namespace=NAMESPACE, instance="qdrant01"):
    return f'qdrant_collections_total{{namespace="{namespace}", app_kubernetes_io_instance="{instance}"}}'


class TestK8sAuth:
    def test_allowed(self, qdrant_cluster, iam_check):
        auth_promql(f"sum({k8s_selector()})")

        iam_check.assert_called_once()
        _, actions, resources, resource_meta = iam_check.call_args.args
        assert actions == [ActionEnum.K8S_QDRANT_VIEW]
        assert resources == [qdrant_cluster.id]
        assert resource_meta == ResourceEnum.K8S_QDRANT

    def test_iam_denied(self, qdrant_cluster, iam_check):
        iam_check.return_value = False
        with pytest.raises(PermissionError):
            auth_promql(k8s_selector())

    def test_cross_biz_namespace(self, qdrant_cluster, iam_check):
        """bk_monitor_namespace 解析出的业务与集群所在业务不一致时，定位不到集群"""
        with pytest.raises(PermissionError):
            auth_promql(k8s_selector(namespace=f"qdrant01-otherbiz-{OTHER_BIZ_ID}"))
        iam_check.assert_not_called()

    def test_cluster_not_exist(self, qdrant_cluster, iam_check):
        with pytest.raises(PermissionError):
            auth_promql(k8s_selector(instance="not_exist"))
        iam_check.assert_not_called()

    def test_invalid_namespace(self, qdrant_cluster, iam_check):
        with pytest.raises(PermissionError):
            auth_promql(k8s_selector(namespace="kube-system"))

    def test_only_bcs_cluster_id_rejected(self, iam_check):
        with pytest.raises(PermissionError):
            auth_promql('container_memory_working_set_bytes{bcs_cluster_id="BCS-K8S-00001"}')
        iam_check.assert_not_called()

    def test_namespace_only_fallback_biz(self, iam_check):
        auth_promql(f'container_memory_working_set_bytes{{bk_monitor_namespace="{NAMESPACE}"}}')

        _, actions, resources, resource_meta = iam_check.call_args.args
        assert actions == [ActionEnum.DB_MANAGE]
        assert resources == [BIZ_ID]
        assert resource_meta == ResourceEnum.BUSINESS

    def test_namespace_key_allowed(self, qdrant_cluster, iam_check):
        """namespace 维度（非 bk_monitor_namespace）同样参与 k8s 鉴权"""
        auth_promql(f"sum({k8s_ns_selector()})")

        _, actions, resources, resource_meta = iam_check.call_args.args
        assert actions == [ActionEnum.K8S_QDRANT_VIEW]
        assert resources == [qdrant_cluster.id]
        assert resource_meta == ResourceEnum.K8S_QDRANT

    def test_namespace_key_cross_biz(self, qdrant_cluster, iam_check):
        with pytest.raises(PermissionError):
            auth_promql(k8s_ns_selector(namespace=f"qdrant01-otherbiz-{OTHER_BIZ_ID}"))
        iam_check.assert_not_called()

    def test_namespace_key_invalid(self, qdrant_cluster, iam_check):
        with pytest.raises(PermissionError):
            auth_promql(k8s_ns_selector(namespace="kube-system"))

    def test_namespace_key_only_fallback_biz(self, iam_check):
        auth_promql(f'container_memory_working_set_bytes{{namespace="{NAMESPACE}"}}')

        _, actions, resources, resource_meta = iam_check.call_args.args
        assert actions == [ActionEnum.DB_MANAGE]
        assert resources == [BIZ_ID]
        assert resource_meta == ResourceEnum.BUSINESS

    def test_bk_monitor_namespace_priority(self, qdrant_cluster, iam_check):
        """两者同时存在时优先取 bk_monitor_namespace，忽略非法的 namespace"""
        auth_promql(
            f'qdrant_collections_total{{bk_monitor_namespace="{NAMESPACE}", '
            'namespace="kube-system", app_kubernetes_io_instance="qdrant01"}'
        )
        iam_check.assert_called_once()

    def test_bk_monitor_namespace_priority_invalid(self, qdrant_cluster, iam_check):
        """bk_monitor_namespace 存在时以其为准，即使非法也不回退 namespace"""
        with pytest.raises(PermissionError):
            auth_promql(
                f'qdrant_collections_total{{bk_monitor_namespace="kube-system", '
                f'namespace="{NAMESPACE}", app_kubernetes_io_instance="qdrant01"}}'
            )
        iam_check.assert_not_called()

    def test_histogram_quantile(self, qdrant_cluster, iam_check):
        auth_promql(f"histogram_quantile(0.99, sum(rate({k8s_selector()}[5m])) by (le))")
        iam_check.assert_called_once()

    def test_binary_rhs_checked(self, qdrant_cluster, iam_check):
        """二元表达式右侧选择器越权时拒绝"""
        with pytest.raises(PermissionError):
            auth_promql(f'{k8s_selector()} / {k8s_selector(namespace=f"x-y-{OTHER_BIZ_ID}")}')

    def test_id_not_checked(self, qdrant_cluster, iam_check):
        """集合 id 不参与鉴权"""
        auth_promql(
            f'qdrant_collection_points{{bk_monitor_namespace="{NAMESPACE}", app_kubernetes_io_instance="qdrant01", id=~"a|b"}}'
        )
        iam_check.assert_called_once()

    def test_unify_query_all_configs_checked(self, qdrant_cluster, iam_check):
        def where(namespace):
            return [
                {"key": "bk_monitor_namespace", "method": "eq", "value": [namespace]},
                {"key": "app_kubernetes_io_instance", "method": "eq", "value": ["qdrant01"]},
            ]

        body = {"query_configs": [{"where": where(NAMESPACE)}, {"where": where(f"x-y-{OTHER_BIZ_ID}")}]}
        with pytest.raises(PermissionError):
            auth(UNIFY_QUERY_PATH, body)


class TestK8sClusterBizMap:
    """k8s 平台集群映射鉴权（SystemSettings.GRAFANA_K8S_CLUSTER_BIZ_MAP）"""

    def test_mapped_cluster_with_namespace(self, iam_check):
        with patch_cluster_biz_map(CLUSTER_BIZ_MAP):
            auth_promql(
                f'sum(monitor_metric_total{{bk_monitor_namespace="{PLATFORM_NAMESPACE}", '
                'cluster="monitor-op-common"})'
            )
        _, actions, resources, resource_meta = iam_check.call_args.args
        assert actions == [ActionEnum.DB_MANAGE]
        assert resources == [BIZ_ID]
        assert resource_meta == ResourceEnum.BUSINESS

    def test_mapped_cluster_namespace_mismatch(self, iam_check):
        """查询 namespace 与映射不一致时拒绝"""
        with patch_cluster_biz_map(CLUSTER_BIZ_MAP):
            with pytest.raises(PermissionError):
                auth_promql('monitor_metric_total{bk_monitor_namespace="other-ns-100", cluster="monitor-op-common"}')
        iam_check.assert_not_called()

    def test_unmapped_cluster_in_k8s_branch_rejected(self, iam_check):
        """k8s 鉴权分支里出现映射外的 cluster 值直接拒绝"""
        with patch_cluster_biz_map(CLUSTER_BIZ_MAP):
            with pytest.raises(PermissionError):
                auth_promql(
                    f'monitor_metric_total{{bk_monitor_namespace="{PLATFORM_NAMESPACE}", cluster="unknown-cluster"}}'
                )
        iam_check.assert_not_called()

    def test_unmapped_cluster_only_keeps_original_pass(self, iam_check):
        """仅字面 cluster 标签且不在映射中：保持原行为直接放行（如 influxdb 面板）"""
        with patch_cluster_biz_map(CLUSTER_BIZ_MAP):
            auth_promql('http_response_result_code{cluster="influxdb01"}')
        iam_check.assert_not_called()

    def test_invalid_map_entry_rejected(self, iam_check):
        """映射条目缺 namespace 或 bk_biz_id 非法时拒绝"""
        with patch_cluster_biz_map({"monitor-op-common": {"namespace": "", "bk_biz_id": BIZ_ID}}):
            with pytest.raises(PermissionError):
                auth_promql(
                    f'monitor_metric_total{{bk_monitor_namespace="{PLATFORM_NAMESPACE}", '
                    'cluster="monitor-op-common"}'
                )
        iam_check.assert_not_called()

        with patch_cluster_biz_map({"monitor-op-common": {"namespace": PLATFORM_NAMESPACE, "bk_biz_id": "100"}}):
            with pytest.raises(PermissionError):
                auth_promql(
                    f'monitor_metric_total{{bk_monitor_namespace="{PLATFORM_NAMESPACE}", '
                    'cluster="monitor-op-common"}'
                )
        iam_check.assert_not_called()

    def test_biz_permission_denied(self, iam_check):
        iam_check.return_value = False
        with patch_cluster_biz_map(CLUSTER_BIZ_MAP):
            with pytest.raises(PermissionError):
                auth_promql(
                    f'monitor_metric_total{{bk_monitor_namespace="{PLATFORM_NAMESPACE}", '
                    'cluster="monitor-op-common"}'
                )

    def test_namespace_only_reverse_lookup(self, iam_check):
        """节点级指标仅带 namespace：反查映射按归属业务鉴权"""
        with patch_cluster_biz_map(CLUSTER_BIZ_MAP):
            auth_promql(f'kubelet_volume_stats_used_bytes{{bk_monitor_namespace="{PLATFORM_NAMESPACE}"}}')
        _, actions, resources, _ = iam_check.call_args.args
        assert actions == [ActionEnum.DB_MANAGE]
        assert resources == [BIZ_ID]

    def test_mixed_mapped_and_dbm_cluster(self, qdrant_cluster, iam_check):
        """同一查询混入映射集群与 DBM 集群：两边分别鉴权"""
        with patch_cluster_biz_map(CLUSTER_BIZ_MAP):
            auth_promql(
                f'monitor_metric_total{{bk_monitor_namespace="{PLATFORM_NAMESPACE}", '
                'cluster="monitor-op-common"} / ' + k8s_selector()
            )
        assert iam_check.call_count == 2
        biz_calls = [c for c in iam_check.call_args_list if c.args[1] == [ActionEnum.DB_MANAGE]]
        cluster_calls = [c for c in iam_check.call_args_list if c.args[1] == [ActionEnum.K8S_QDRANT_VIEW]]
        assert len(biz_calls) == 1
        assert len(cluster_calls) == 1

    def test_unify_query_mapped_cluster(self, iam_check):
        """unify_query 路径同样按映射鉴权"""
        body = {
            "query_configs": [
                {
                    "where": [
                        {"key": "bk_monitor_namespace", "method": "eq", "value": [PLATFORM_NAMESPACE]},
                        {"key": "cluster", "method": "eq", "value": ["monitor-op-strategy"]},
                    ]
                }
            ]
        }
        with patch_cluster_biz_map(CLUSTER_BIZ_MAP):
            auth(UNIFY_QUERY_PATH, body)
        _, actions, resources, _ = iam_check.call_args.args
        assert actions == [ActionEnum.DB_MANAGE]
        assert resources == [BIZ_ID]


class TestClusterAuth:
    def test_cluster_domain_priority(self, pulsar_cluster, iam_check):
        """带 cluster_domain 时按集群鉴权，即使带 bk_monitor_namespace 也不进入 k8s 鉴权"""
        auth_promql(
            'pulsar_rate_in{app="test",cluster_domain="pulsar01.test.db",bk_monitor_namespace="public/default",topic="t1"}'
        )

        _, actions, resources, _ = iam_check.call_args.args
        assert actions == [ActionEnum.PULSAR_VIEW]
        assert resources == [pulsar_cluster.id]

    def test_no_auth_key_pass(self, iam_check):
        auth_promql('up{job="test"}')
        iam_check.assert_not_called()

    def test_not_query_url(self, iam_check):
        request = RequestFactory().get("/grafana/api/dashboards/uid/xxx")
        assert ProxyView()._auth(request) is True
        iam_check.assert_not_called()
