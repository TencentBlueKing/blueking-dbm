# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2021 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and limitations under the License.
"""
from unittest.mock import call, patch

import pytest
from django.urls import resolve
from rest_framework.test import APIRequestFactory, force_authenticate

from backend.components.kubernetes.client import KubernetesApi
from backend.db_meta.enums import ClusterPhase, ClusterType
from backend.db_meta.models import Cluster
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.query import (
    VictoriaMetricsSelectListRetrieveResource,
)
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.serializers import (
    ListStorageSourceClustersSerializer,
)
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.views import (
    VictoriaMetricsSelectResourceViewSet,
)
from backend.exceptions import AppBaseException

pytestmark = pytest.mark.django_db
URL = "/apis/kubernetes/bizs/10/vmselect/vmselect_resources/list_storage_source_clusters/"


def create_cluster(name, biz=10, cluster_type=ClusterType.K8sVictoriametricsCluster, **kwargs):
    return Cluster.objects.create(
        bk_biz_id=biz,
        name=name,
        immute_domain=kwargs.pop("immute_domain", f"{name}.example.com"),
        cluster_type=cluster_type,
        **kwargs,
    )


def summary(cluster, source="BCS-A", enabled=False):
    return {
        "id": cluster.id + 10000,
        "dbmClusterId": cluster.id,
        "bkBizId": cluster.bk_biz_id,
        "clusterName": cluster.name,
        "k8sClusterName": source,
        "namespace": "vm-test-10",
        "vmstorageReplicas": 2,
        "storageEntryEnabled": enabled,
    }


def list_clusters(limit=20, offset=0, **params):
    return VictoriaMetricsSelectListRetrieveResource.list_storage_source_clusters(10, params, limit, offset)


@pytest.fixture
def batch():
    with patch.object(KubernetesApi, "batch_cluster_detail", return_value=[]) as batch:
        yield batch


def test_endpoint_only_pages_current_business_standard_clusters(bk_admin, batch):
    create_cluster("other-biz", biz=11)
    create_cluster("query", cluster_type=ClusterType.K8sVictoriametricsSelect)
    create_cluster("other-type", cluster_type=ClusterType.K8sQdrantHa)
    create_cluster("legacy", cluster_type=ClusterType.K8sVictoriametricsHa)
    clusters = [create_cluster(f"test-{i}") for i in range(22)]
    batch.return_value = [summary(cluster) for cluster in reversed(clusters[1:21])]
    request = APIRequestFactory().get(URL, {"offset": 1, "k8s_cluster_name": "BCS-A", "bk_biz_id": 11})
    force_authenticate(request, user=bk_admin)
    route = resolve(URL)
    with patch.object(VictoriaMetricsSelectResourceViewSet, "get_permissions", return_value=[]):
        response = route.func(request, **route.kwargs)
    assert response.status_code == 200
    assert response.data["count"] == 22
    ids = [cluster.id for cluster in clusters[1:21]]
    assert [item["id"] for item in response.data["results"]] == ids
    batch.assert_called_once_with({"clusterIds": ids, "vmStorageOnly": True}, use_admin=True)


@pytest.mark.parametrize("keyword", ["NGIN", "xample.c", "存储"])
def test_keyword(keyword, batch):
    matched = create_cluster("engine", alias="存储A", immute_domain="domain.example.com")
    create_cluster("another", alias="无关", immute_domain="unrelated.db")
    result = list_clusters(keyword=keyword)
    assert result.count == 1 and result.data[0]["id"] == matched.id


def test_access_modes(batch):
    same = create_cluster("engine-a", alias="存储A")
    closed = create_cluster("engine-b", alias="存储B")
    opened = create_cluster("engine-c", alias="存储C")
    batch.return_value = [summary(same), summary(closed, "BCS-B"), summary(opened, "BCS-B", True)]
    result = list_clusters(k8s_cluster_name="BCS-A")
    assert result.count == 3
    assert result.data[0] == {
        "id": same.id,
        "cluster_name": "engine-a",
        "cluster_alias": "存储A",
        "immute_domain": same.immute_domain,
        "phase": "online",
        "k8s_cluster_name": "BCS-A",
        "vmstorage_replicas": 2,
        "is_storage_entry_enabled": False,
        "access_mode": "in_cluster",
        "selectable": True,
    }
    assert [(item["access_mode"], item["selectable"]) for item in result.data[1:3]] == [
        ("clb_vip", False),
        ("clb_vip", True),
    ]


def test_missing_target_invalid_metadata_and_offline_are_not_selectable(batch):
    offline = create_cluster("offline", phase=ClusterPhase.OFFLINE)
    other = create_cluster("wrong-biz")
    mismatch = create_cluster("wrong-name")
    create_cluster("missing")
    healthy = create_cluster("online")
    batch.return_value = [
        summary(offline, enabled=True),
        {**summary(other, enabled=True), "bkBizId": 11},
        {**summary(mismatch, enabled=True), "clusterName": "another"},
    ]
    rows = list_clusters(k8s_cluster_name="BCS-B").data
    assert not any(row["selectable"] for row in rows)
    assert not any(row["k8s_cluster_name"] for row in rows[1:])
    batch.return_value = [summary(healthy, enabled=True)]
    assert not any(row["access_mode"] or row["selectable"] for row in list_clusters().data)


def test_large_business_batches_after_pagination(batch, django_assert_num_queries):
    Cluster.objects.bulk_create(
        [
            Cluster(
                bk_biz_id=10,
                cluster_type=ClusterType.K8sVictoriametricsCluster,
                name=f"vm-{i}",
                immute_domain=f"vm-{i}.db",
            )
            for i in range(185)
        ]
    )
    with patch.object(KubernetesApi, "cluster_detail") as detail, patch.object(
        KubernetesApi, "cluster_describe"
    ) as describe, patch.object(KubernetesApi, "cluster_services") as services:
        with django_assert_num_queries(2):
            page = list_clusters(limit=10, offset=178)
        assert page.count == 185 and len(page.data) == 7
        assert len(batch.call_args.args[0]["clusterIds"]) == 7
        batch.reset_mock()
        with django_assert_num_queries(2):
            assert len(list_clusters(limit=-1).data) == 185
        assert [len(args.args[0]["clusterIds"]) for args in batch.call_args_list] == [100, 85]
        detail.assert_not_called()
        describe.assert_not_called()
        services.assert_not_called()
    batch.reset_mock()
    assert list_clusters(offset=185).data == []
    batch.assert_not_called()


def test_exclude_bound_of_uses_dbs_ids_and_all_pages_before_count(batch):
    query = create_cluster("query", cluster_type=ClusterType.K8sVictoriametricsSelect)
    bound, available = create_cluster("bound"), create_cluster("available")
    crd_id = summary(bound)["id"]
    first = [{"storageClusterId": i} for i in range(1, 101)]
    batch.side_effect = [[], [summary(bound)], [summary(available)]]
    detail = {
        "id": query.id + 20000,
        "clusterName": query.name,
        "bkBizId": 10,
        "topoName": "select",
        "addonInfo": {"addonType": "victoriametrics"},
    }
    with patch.object(KubernetesApi, "cluster_detail", return_value=detail) as get_detail, patch.object(
        KubernetesApi,
        "list_vm_cluster_bindings",
        side_effect=[{"count": 101, "result": first}, {"count": 101, "result": [{"storageClusterId": crd_id}]}],
    ) as bindings:
        result = list_clusters(limit=1, exclude_bound_of=query.id)
    assert result.count == 1 and result.data[0]["id"] == available.id
    get_detail.assert_called_once_with({"cluster_id": query.id}, use_admin=True)
    assert bindings.call_args_list == [
        call({"selectClusterId": detail["id"], "page": page, "limit": 100}, use_admin=True) for page in [1, 2]
    ]
    assert batch.call_args_list == [
        call({"crdClusterIds": list(range(1, 101)), "vmStorageOnly": True}, use_admin=True),
        call({"crdClusterIds": [crd_id], "vmStorageOnly": True}, use_admin=True),
        call({"clusterIds": [available.id], "vmStorageOnly": True}, use_admin=True),
    ]


def test_reject_invalid_query_before_dbs():
    other = create_cluster("other", biz=11, cluster_type=ClusterType.K8sVictoriametricsSelect)
    standard = create_cluster("standard")
    with patch.object(KubernetesApi, "cluster_detail") as detail:
        for cluster in [other, standard]:
            with pytest.raises(AppBaseException):
                list_clusters(exclude_bound_of=cluster.id)
        detail.assert_not_called()


def test_reject_inconsistent_dbs_identity(batch):
    cluster = create_cluster("unreliable")
    batch.return_value = [summary(cluster), summary(cluster)]
    with pytest.raises(AppBaseException):
        list_clusters()
    batch.return_value = [{"id": cluster.id, "clusterName": cluster.name}]
    with pytest.raises(AppBaseException):
        list_clusters()


@pytest.mark.parametrize("params", [{"limit": -2}, {"limit": 0}, {"offset": -1}, {"exclude_bound_of": 0}])
def test_invalid_params(params):
    assert not ListStorageSourceClustersSerializer(data=params).is_valid()
