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
        """查询 namespace 与映射不一致时映射不生效，回落原逻辑按 namespace 自身业务鉴权"""
        with patch_cluster_biz_map(CLUSTER_BIZ_MAP):
            auth_promql('monitor_metric_total{bk_monitor_namespace="other-ns-100", cluster="monitor-op-common"}')
        _, actions, resources, _ = iam_check.call_args.args
        assert actions == [ActionEnum.DB_MANAGE]
        assert resources == [BIZ_ID]

    def test_unmapped_cluster_in_k8s_branch_rejected(self, iam_check):
        """映射外的 cluster 值回落原逻辑，因平台 namespace 末段非数字被原逻辑拒绝"""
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

    def test_namespace_only_without_cluster_candidate_rejected(self, iam_check):
        """仅带 namespace（无集群名候选）：不再反查映射，回落原逻辑，平台 namespace 末段非数字被拒绝"""
        with patch_cluster_biz_map(CLUSTER_BIZ_MAP):
            with pytest.raises(PermissionError):
                auth_promql(f'kubelet_volume_stats_used_bytes{{bk_monitor_namespace="{PLATFORM_NAMESPACE}"}}')
        iam_check.assert_not_called()

    def test_multi_biz_same_namespace_picks_single_biz(self, iam_check):
        """同一 namespace 映射多个业务：按集群名精确命中，只校验该集群归属业务"""
        cluster_map = {
            "query-gse": {"namespace": PLATFORM_NAMESPACE, "bk_biz_id": BIZ_ID},
            "monitor-op-common": {"namespace": PLATFORM_NAMESPACE, "bk_biz_id": OTHER_BIZ_ID},
        }
        with patch_cluster_biz_map(cluster_map):
            auth_promql(f'metric{{bk_monitor_namespace="{PLATFORM_NAMESPACE}", cluster="query-gse"}}')
        biz_ids = {c.args[2][0] for c in iam_check.call_args_list}
        assert biz_ids == {BIZ_ID}

    def test_multi_biz_same_namespace_wrong_biz_denied(self, iam_check):
        """同一 namespace 映射多个业务：只持有其它业务权限时拒绝，不得改走其它业务"""
        cluster_map = {
            "query-gse": {"namespace": PLATFORM_NAMESPACE, "bk_biz_id": BIZ_ID},
            "monitor-op-common": {"namespace": PLATFORM_NAMESPACE, "bk_biz_id": OTHER_BIZ_ID},
        }
        iam_check.side_effect = lambda request, actions, resources, resource_meta: resources == [OTHER_BIZ_ID]
        with patch_cluster_biz_map(cluster_map):
            with pytest.raises(PermissionError):
                auth_promql(f'metric{{bk_monitor_namespace="{PLATFORM_NAMESPACE}", cluster="query-gse"}}')

    def test_app_instance_as_cluster_source(self, iam_check):
        """app_kubernetes_io_instance 也可作为集群名来源命中映射"""
        with patch_cluster_biz_map(CLUSTER_BIZ_MAP):
            auth_promql(
                f'metric{{bk_monitor_namespace="{PLATFORM_NAMESPACE}", '
                'app_kubernetes_io_instance="monitor-op-common"}'
            )
        _, actions, resources, _ = iam_check.call_args.args
        assert actions == [ActionEnum.DB_MANAGE]
        assert resources == [BIZ_ID]

    def test_mapped_namespace_digit_suffix_override(self, iam_check):
        """命中映射的 namespace 即使末段为数字也以映射 biz 为准，不追加数字后缀（PR 新版 R01）"""
        cluster_map = {"query-gse": {"namespace": "vm-ns-200", "bk_biz_id": BIZ_ID}}
        with patch_cluster_biz_map(cluster_map):
            auth_promql('metric{bk_monitor_name="query-gse-servicemonitor", namespace="vm-ns-200"}')
        biz_ids = {c.args[2][0] for c in iam_check.call_args_list}
        assert biz_ids == {BIZ_ID}

    def test_mapped_namespace_digit_suffix_override_denied(self, iam_check):
        """同上：只持有数字后缀业务 200 权限时拒绝，不得改用数字后缀业务（PR 新版 R02）"""
        cluster_map = {"query-gse": {"namespace": "vm-ns-200", "bk_biz_id": BIZ_ID}}
        iam_check.side_effect = lambda request, actions, resources, resource_meta: resources == [OTHER_BIZ_ID]
        with patch_cluster_biz_map(cluster_map):
            with pytest.raises(PermissionError):
                auth_promql('metric{bk_monitor_name="query-gse-servicemonitor", namespace="vm-ns-200"}')

    def test_mapped_cluster_without_namespace_rejected(self, iam_check):
        """缺少 namespace 时不使用映射，回落原逻辑拒绝"""
        with patch_cluster_biz_map(CLUSTER_BIZ_MAP):
            with pytest.raises(PermissionError):
                auth_promql('metric{cluster="monitor-op-common", bcs_cluster_id="BCS-K8S-00001"}')
        iam_check.assert_not_called()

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

    def test_vm_bk_monitor_name_maps_single_biz(self, iam_check):
        """VM 面板：bk_monitor_name 按约定去 -servicemonitor 后缀识别集群，仅校验该集群归属业务（PR 问题01）"""
        cluster_map = {
            "query-gse": {"namespace": PLATFORM_NAMESPACE, "bk_biz_id": BIZ_ID},
            "monitor-op-common": {"namespace": PLATFORM_NAMESPACE, "bk_biz_id": OTHER_BIZ_ID},
        }
        with patch_cluster_biz_map(cluster_map):
            auth_promql(
                "sum(rate(bkmonitor:vm_http_requests_total"
                '{bk_monitor_name=~"query-gse-servicemonitor", '
                f'bk_monitor_namespace="{PLATFORM_NAMESPACE}"}}[1m]))'
            )
        _, actions, resources, _ = iam_check.call_args.args
        assert actions == [ActionEnum.DB_MANAGE]
        assert resources == [BIZ_ID]

    def test_unify_query_vm_bk_monitor_name(self, iam_check):
        """VM UI 查询同样按 bk_monitor_name 识别集群（PR 问题01 T02）"""
        body = {
            "query_configs": [
                {
                    "where": [
                        {"key": "bk_monitor_namespace", "method": "eq", "value": [PLATFORM_NAMESPACE]},
                        {"key": "bk_monitor_name", "method": "eq", "value": ["query-gse-servicemonitor"]},
                    ]
                }
            ]
        }
        with patch_cluster_biz_map(CLUSTER_BIZ_MAP):
            auth(UNIFY_QUERY_PATH, body)
        _, actions, resources, _ = iam_check.call_args.args
        assert actions == [ActionEnum.DB_MANAGE]
        assert resources == [BIZ_ID]

    def test_empty_map_keeps_normal_query(self, iam_check):
        """映射为空时，普通查询保持原行为不被误拒（PR 问题02 T03）"""
        with patch_cluster_biz_map({}):
            auth_promql('metric{namespace="demo-biz-100", cluster="demo"}')
        _, actions, resources, _ = iam_check.call_args.args
        assert actions == [ActionEnum.DB_MANAGE]
        assert resources == [BIZ_ID]

    def test_unmapped_cluster_keeps_normal_query(self, iam_check):
        """映射非空但不含该集群：普通数字后缀 namespace 查询仍走原逻辑（PR 问题02 T04）"""
        with patch_cluster_biz_map(CLUSTER_BIZ_MAP):
            auth_promql('metric{namespace="demo-biz-100", cluster="demo"}')
        _, actions, resources, _ = iam_check.call_args.args
        assert actions == [ActionEnum.DB_MANAGE]
        assert resources == [BIZ_ID]

    def test_invalid_null_entry_not_affect_unrelated(self, iam_check):
        """非法映射条目（null）不影响无关查询；直接引用时受控拒绝（PR 问题03 T07）"""
        with patch_cluster_biz_map({"monitor-op-common": None}):
            auth_promql('metric{namespace="demo-biz-100"}')
        _, actions, resources, _ = iam_check.call_args.args
        assert actions == [ActionEnum.DB_MANAGE]
        assert resources == [BIZ_ID]

        iam_check.reset_mock()
        with patch_cluster_biz_map({"monitor-op-common": None}):
            with pytest.raises(PermissionError):
                auth_promql(f'metric{{bk_monitor_namespace="{PLATFORM_NAMESPACE}", cluster="monitor-op-common"}}')
        iam_check.assert_not_called()

    def test_config_read_once_per_request(self, iam_check):
        """同一请求多个选择器只读取一次配置（PR 问题04 T08）"""
        promql = (
            f'metric{{bk_monitor_namespace="{PLATFORM_NAMESPACE}", cluster="monitor-op-common"}} + '
            f'metric{{bk_monitor_namespace="{PLATFORM_NAMESPACE}", cluster="query-gse"}}'
        )
        with patch(CLUSTER_BIZ_MAP_PATH, return_value=CLUSTER_BIZ_MAP) as mock_get:
            auth_promql(promql)
        assert mock_get.call_count == 1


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
