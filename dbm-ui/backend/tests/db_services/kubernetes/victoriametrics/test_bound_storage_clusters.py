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
from unittest.mock import call, patch

import pytest
from django.urls import resolve
from rest_framework.test import APIRequestFactory, force_authenticate

from backend.components.kubernetes.client import KubernetesApi
from backend.db_meta.enums import ClusterPhase, ClusterType
from backend.db_meta.models import Cluster
from backend.db_services.kubernetes.victoriametrics.query import VictoriaMetricsBaseListRetrieveResource
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.query import (
    VictoriaMetricsSelectListRetrieveResource,
)
from backend.exceptions import AppBaseException

pytestmark = pytest.mark.django_db
SELECT_CRD_ID = 9000
list_bound = VictoriaMetricsSelectListRetrieveResource.list_bound_storage_clusters


def make_cluster(pk, name, biz=10, cluster_type=ClusterType.K8sVictoriametricsCluster):
    return Cluster(
        id=pk,
        bk_biz_id=biz,
        cluster_type=cluster_type,
        name=name,
        alias=f"alias-{pk}",
        immute_domain=f"vm-{pk}.example.com",
    )


def binding(crd_id):
    return {
        "selectClusterId": SELECT_CRD_ID,
        "storageClusterId": crd_id,
        "createdAt": "2026-03-14 19:00:00",
    }


def summary(crd_id, dbm_id, source="BCS-A"):
    return {
        "id": crd_id,
        "dbmClusterId": dbm_id,
        "bkBizId": 10,
        "clusterName": "vm",
        "namespace": "vm-test-10",
        "k8sClusterName": source,
        "vmstorageReplicas": 2,
        "storageEntryEnabled": True,
    }


@pytest.fixture
def dbs():
    make_cluster(1, "select", cluster_type=ClusterType.K8sVictoriametricsSelect).save()
    detail = {
        "id": SELECT_CRD_ID,
        "clusterName": "select",
        "bkBizId": 10,
        "topoName": "select",
        "addonInfo": {"addonType": "victoriametrics"},
        "k8sClusterConfig": {"clusterName": "BCS-A"},
    }
    with patch.object(KubernetesApi, "cluster_detail", return_value=detail) as get_detail, patch.object(
        KubernetesApi, "list_vm_cluster_bindings", return_value={"count": 0, "result": []}
    ) as get_bindings, patch.object(KubernetesApi, "batch_vm_storage_summaries", return_value=[]) as batch:
        yield get_detail, get_bindings, batch


def get_response(user, cluster_id):
    url = f"/apis/kubernetes/bizs/10/vmselect/vmselect_resources/{cluster_id}/list_bound_storage_clusters/"
    request = APIRequestFactory().get(url, {"bk_biz_id": 11, "cluster_id": 999})
    force_authenticate(request, user=user)
    route = resolve(url)
    return route.func(request, **route.kwargs)


def test_endpoint_resolves_by_ids_in_binding_order(bk_admin, dbs):
    detail, bindings, batch = dbs
    # 同名集群的 DBM ID 与绑定表的 CRD ID 刻意交叉，按名称或直接使用 CRD ID 均会选错。
    Cluster.objects.bulk_create([make_cluster(2, "vm"), make_cluster(3, "vm")])
    remote = binding(3)
    remote["createdAt"] = "2026-03-14 19:05:00"
    bindings.return_value = {"count": 2, "result": [binding(2), remote]}
    batch.return_value = [summary(3, 2, "BCS-B"), summary(2, 3)]
    response = get_response(bk_admin, 1)
    assert response.status_code == 200
    detail.assert_called_once_with({"cluster_id": 1}, use_admin=True)
    batch.assert_called_once_with({"crdClusterIds": [2, 3]}, use_admin=True)
    assert response.data["count"] == 2
    local, remote = response.data["results"]
    assert local == {
        "id": 3,
        "cluster_name": "vm",
        "cluster_alias": "alias-3",
        "immute_domain": "vm-3.example.com",
        "k8s_cluster_name": "BCS-A",
        "vmstorage_replicas": 2,
        "access_mode": "in_cluster",
        "storage_nodes": [
            "vm-vmstorage-0.vm-vmstorage-headless.vm-test-10.svc.cluster.local:8401",
            "vm-vmstorage-1.vm-vmstorage-headless.vm-test-10.svc.cluster.local:8401",
        ],
        "bound_at": "2026-03-14T19:00:00+08:00",
    }
    assert remote["id"] == 2
    assert remote["access_mode"] == "clb_vip"
    assert remote["storage_nodes"] == ["vm-2.example.com:8000", "vm-2.example.com:8001"]
    assert remote["bound_at"] == "2026-03-14T19:05:00+08:00"


def test_empty_bindings(bk_admin, dbs):
    assert get_response(bk_admin, 1).data == {"count": 0, "results": []}
    dbs[2].assert_not_called()


def test_all_pages_without_per_cluster_requests(dbs, django_assert_num_queries):
    detail, bindings, batch = dbs
    ids = list(range(2, 103))
    Cluster.objects.bulk_create([make_cluster(i, "vm") for i in ids])
    rows = [binding(i + 1000) for i in ids]
    batch.side_effect = [[summary(i + 1000, i) for i in reversed(chunk)] for chunk in (ids[:100], ids[100:])]
    bindings.side_effect = [{"count": 101, "result": rows[:100]}, {"count": 101, "result": rows[100:]}]
    with django_assert_num_queries(2):
        result = list_bound(10, 1)
    assert [item["id"] for item in result] == ids
    detail.assert_called_once_with({"cluster_id": 1}, use_admin=True)
    assert bindings.call_args_list == [
        call({"selectClusterId": SELECT_CRD_ID, "page": page, "limit": 100}, use_admin=True) for page in (1, 2)
    ]
    assert batch.call_args_list == [
        call({"crdClusterIds": [i + 1000 for i in chunk]}, use_admin=True) for chunk in (ids[:100], ids[100:])
    ]


@pytest.mark.parametrize("cluster_id", [2, 3, 4, "invalid", 0])
def test_invalid_query_does_not_call_dbs(bk_admin, dbs, cluster_id):
    make_cluster(2, "other", biz=11, cluster_type=ClusterType.K8sVictoriametricsSelect).save()
    make_cluster(3, "standard").save()
    response = get_response(bk_admin, cluster_id)
    assert json.loads(response.content)["result"] is False
    dbs[0].assert_not_called()
    dbs[1].assert_not_called()
    dbs[2].assert_not_called()


@pytest.mark.parametrize(
    "invalid", [{"id": 0}, {"bkBizId": 11}, {"topoName": "cluster"}, {"addonInfo": {}}, {"k8sClusterConfig": {}}]
)
def test_invalid_query_metadata(dbs, invalid):
    dbs[0].return_value.update(invalid)
    with pytest.raises(AppBaseException):
        list_bound(10, 1)
    dbs[1].assert_not_called()
    dbs[2].assert_not_called()


@pytest.mark.parametrize("cluster_id", [2, 3, 4, 5])
def test_reject_missing_or_mismatched_dbm_storage(dbs, cluster_id):
    make_cluster(2, "vm", biz=11).save()
    make_cluster(3, "vm", cluster_type=ClusterType.K8sVictoriametricsSelect).save()
    make_cluster(4, "another").save()
    dbs[1].return_value = {"count": 1, "result": [binding(200)]}
    dbs[2].return_value = [summary(200, cluster_id)]
    with pytest.raises(AppBaseException):
        list_bound(10, 1)


@pytest.mark.parametrize(
    "invalid",
    [{"bkBizId": 11}, {"dbmClusterId": 0}, {"namespace": ""}, {"vmstorageReplicas": 0}, {"k8sClusterName": ""}],
)
def test_reject_invalid_storage_metadata(dbs, invalid):
    make_cluster(2, "vm").save()
    dbs[1].return_value = {"count": 1, "result": [binding(200)]}
    dbs[2].return_value = [{**summary(200, 2), **invalid}]
    with pytest.raises(AppBaseException):
        list_bound(10, 1)


@pytest.mark.parametrize("domain,replicas", [("", 2), ("vm.example.com", 481)])
def test_reject_missing_domain_and_clb_port_conflict(dbs, domain, replicas):
    cluster = make_cluster(2, "vm")
    cluster.immute_domain = domain
    cluster.save()
    dbs[1].return_value = {"count": 1, "result": [binding(200)]}
    dbs[2].return_value = [{**summary(200, 2, "BCS-B"), "vmstorageReplicas": replicas}]
    with pytest.raises(AppBaseException):
        list_bound(10, 1)


@pytest.mark.parametrize(
    "invalid",
    [{"selectClusterId": 22}, {"createdAt": None}, {"storageClusterId": None}, {"storageClusterId": SELECT_CRD_ID}],
)
def test_reject_inconsistent_binding(dbs, invalid):
    make_cluster(2, "vm").save()
    dbs[1].return_value = {"count": 1, "result": [{**binding(200), **invalid}]}
    with pytest.raises(AppBaseException):
        list_bound(10, 1)
    dbs[2].assert_not_called()


@pytest.mark.parametrize(
    "summaries",
    [
        None,
        [],
        [summary(200, 2)],
        [summary(200, 2), summary(None, 3)],
        [summary(200, 2), summary(200, 3)],
        [summary(200, 2), summary(201, 2)],
        [summary(200, 2), summary(202, 3)],
    ],
)
def test_reject_missing_duplicate_or_unrelated_summaries(dbs, summaries):
    Cluster.objects.bulk_create([make_cluster(2, "vm"), make_cluster(3, "vm")])
    dbs[1].return_value = {"count": 2, "result": [binding(200), binding(201)]}
    dbs[2].return_value = summaries
    with pytest.raises(AppBaseException):
        list_bound(10, 1)


@pytest.mark.parametrize("second", [[], [binding(200)]])
def test_reject_incomplete_or_repeated_pages(dbs, second):
    dbs[1].side_effect = [{"count": 2, "result": [binding(200)]}, {"count": 2, "result": second}]
    with pytest.raises(AppBaseException):
        list_bound(10, 1)


def test_reject_changed_count_between_pages(dbs):
    dbs[1].side_effect = [{"count": 2, "result": [binding(200)]}, {"count": 1, "result": []}]
    with pytest.raises(AppBaseException, match="分页"):
        list_bound(10, 1)


def display_detail(phase=ClusterPhase.ONLINE):
    data = {"bk_biz_id": 10, "phase": phase}
    with patch.object(VictoriaMetricsBaseListRetrieveResource, "_retrieve_cluster", return_value=data):
        return VictoriaMetricsSelectListRetrieveResource._retrieve_cluster(data, 1)


def test_display_legacy_sources_and_topology(dbs):
    detail, bindings, batch = dbs
    detail.return_value["namespace"] = "query-ns"
    Cluster.objects.bulk_create([make_cluster(2, "vm"), make_cluster(3, "vm"), make_cluster(4, "other", biz=11)])
    batch.return_value = [summary(12, 2), summary(13, 3, "BCS-B")]
    local = "vm-vmstorage-1.vm-vmstorage-headless.vm-test-10.svc.cluster.local:8401"
    remote = "vm-3.example.com:8000"
    unknown = ["manual:8401", "vm-4.example.com:8000", "vm-3.example.com:8481", local.replace("vm-test-10", "other")]
    nodes = [remote, local, *unknown]
    config = {"config": {"storageNode": " , " + ", ".join(nodes) + ","}}
    with patch.object(KubernetesApi, "component_config", return_value=config) as get_config:
        result = display_detail()
        get_config.assert_called_once_with(
            {"k8sClusterName": "BCS-A", "clusterName": "select", "namespace": "query-ns", "componentName": "vmselect"},
            use_admin=True,
        )
        assert result["storage_nodes"] == unknown
        assert [(s["id"], s["storage_nodes"], s["bound_at"]) for s in result["storage_clusters"]] == [
            (3, [remote], None),
            (2, [local], None),
        ]
        assert list_bound(10, 1) == []
        with patch.object(KubernetesApi, "component_pods", return_value={"result": []}):
            graph = VictoriaMetricsSelectListRetrieveResource.get_topo_graph(10, 1, "BCS-A", "query-ns")
        legacy_group = next(g for g in graph["groups"] if g["node_id"] == "vmstorage")
        assert legacy_group["group_name"] == "存储来源集群的 vmstorage"
        assert legacy_group["children_id"] == nodes
        assert graph["lines"][-1]["target"] == "vmstorage"
        batch.assert_called_once()


def test_display_bound_sources_keeps_unmatched_vmselect_nodes_visible(dbs):
    detail, bindings, batch = dbs
    detail.return_value["namespace"] = "query-ns"
    storage_cluster = make_cluster(2, "vm")
    storage_cluster.save()
    bindings.return_value = {"count": 1, "result": [binding(12)]}
    batch.return_value = [{**summary(12, storage_cluster.id, "BCS-B"), "vmstorageReplicas": 1}]
    expected = "vm-2.example.com:8000"
    manual = "manual-a:8401"
    with patch.object(
        KubernetesApi,
        "component_config",
        return_value={"config": {"storageNode": f"{manual},{expected}"}},
    ) as get_config:
        result = display_detail()

    get_config.assert_called_once_with(
        {"k8sClusterName": "BCS-A", "clusterName": "select", "namespace": "query-ns", "componentName": "vmselect"},
        use_admin=True,
    )
    assert result["storage_nodes"] == [manual]
    assert result["storage_clusters"][0]["storage_nodes"] == [expected]


@pytest.mark.parametrize("config", [{}, {"storageNode": ""}, {"storageNode": " , "}])
def test_display_empty_storage_arrays(dbs, config):
    dbs[0].return_value["namespace"] = "query-ns"
    with patch.object(KubernetesApi, "component_config", return_value={"config": config}):
        result = display_detail()
    assert result["storage_clusters"] == []
    assert result["storage_nodes"] == []


def test_display_binding_priority_and_errors(dbs):
    detail, bindings, batch = dbs
    detail.return_value["namespace"] = "query-ns"
    make_cluster(2, "vm").save()
    with patch.object(
        KubernetesApi,
        "component_config",
        return_value={
            "config": {"storageNode": "vm-vmstorage-0.vm-vmstorage-headless.vm-test-10.svc.cluster.local:8401"}
        },
    ) as config:
        offline = display_detail(ClusterPhase.OFFLINE)
        assert offline["storage_clusters"] == []
        assert offline["storage_nodes"] == []
        bindings.return_value = {"count": 1, "result": [binding(12)]}
        batch.return_value = [{**summary(12, 2), "vmstorageReplicas": 1}]
        result = display_detail()
        assert result["storage_clusters"][0]["bound_at"]
        assert result["storage_nodes"] == []
        bindings.return_value = {"count": 1, "result": []}
        with pytest.raises(AppBaseException):
            display_detail()
        config.assert_called_once_with(
            {"k8sClusterName": "BCS-A", "clusterName": "select", "namespace": "query-ns", "componentName": "vmselect"},
            use_admin=True,
        )


def test_ambiguous_legacy_headless_stays_unmatched(dbs):
    detail, bindings, batch = dbs
    detail.return_value["namespace"] = "query-ns"
    Cluster.objects.bulk_create([make_cluster(2, "vm"), make_cluster(3, "vm")])
    batch.return_value = [summary(12, 2), summary(13, 3)]
    node = "vm-vmstorage-0.vm-vmstorage-headless.vm-test-10.svc.cluster.local:8401"
    with patch.object(KubernetesApi, "component_config", return_value={"config": {"storageNode": node}}):
        result = display_detail()
        assert result["storage_clusters"] == []
        assert result["storage_nodes"] == [node]
