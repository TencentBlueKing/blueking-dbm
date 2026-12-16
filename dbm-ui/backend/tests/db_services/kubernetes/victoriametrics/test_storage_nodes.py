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
from unittest.mock import patch

import pytest
from django.urls import resolve
from rest_framework.test import APIRequestFactory, force_authenticate

from backend.components.kubernetes.client import KubernetesApi
from backend.db_meta.enums import ClusterPhase, ClusterType
from backend.db_meta.models import Cluster
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.query import (
    VictoriaMetricsSelectListRetrieveResource,
)
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.serializers import ListStorageNodesSerializer
from backend.exceptions import AppBaseException
from backend.iam_app.dataclass import ResourceEnum

pytestmark = pytest.mark.django_db
URL = "/apis/kubernetes/bizs/10/vmselect/vmselect_resources/list_storage_nodes/"
list_nodes = VictoriaMetricsSelectListRetrieveResource.list_storage_nodes


@pytest.fixture
def dbs():
    Cluster.objects.create(
        id=1,
        bk_biz_id=10,
        name="vm",
        immute_domain="vm.example.com",
        cluster_type=ClusterType.K8sVictoriametricsCluster,
    )
    Cluster.objects.create(
        id=2,
        bk_biz_id=10,
        name="query",
        immute_domain="query.example.com",
        cluster_type=ClusterType.K8sVictoriametricsSelect,
    )
    storage = {
        "id": 101,
        "dbmClusterId": 1,
        "bkBizId": 10,
        "clusterName": "vm",
        "k8sClusterName": "BCS-A",
        "namespace": "vm-storage-10",
        "vmstorageReplicas": 2,
        "storageEntryEnabled": False,
    }
    query = {
        "id": 102,
        "bkBizId": 10,
        "clusterName": "query",
        "namespace": "vm-query-10",
        "topoName": "select",
        "addonInfo": {"addonType": "victoriametrics"},
        "k8sClusterConfig": {"clusterName": "BCS-A"},
    }
    with patch.object(KubernetesApi, "cluster_detail", return_value=query) as detail, patch.object(
        KubernetesApi, "batch_cluster_detail", return_value=[storage]
    ) as batch:
        yield detail, batch


def get_nodes(user, **params):
    request = APIRequestFactory().get(URL, {"storage_cluster_id": 1, "bk_biz_id": 11, "cluster_id": 999, **params})
    force_authenticate(request, user=user)
    route = resolve(URL)
    return route.func(request, **route.kwargs)


def test_existing_query_uses_storage_namespace_without_clb(bk_admin, dbs):
    detail, batch = dbs
    resource = ResourceEnum.K8S_VICTORIAMETRICS
    with patch.object(resource, "batch_create_instances", wraps=resource.batch_create_instances) as authorize:
        response = get_nodes(bk_admin, query_cluster_id=2)
    assert response.status_code == 200
    authorize.assert_called_once_with([1, 2])
    detail.assert_called_once_with({"cluster_id": 2}, use_admin=True)
    batch.assert_called_once_with({"clusterIds": [1], "vmStorageOnly": True}, use_admin=True)
    assert response.data == {
        "storage_cluster_id": 1,
        "cluster_name": "vm",
        "same_k8s_cluster": True,
        "access_mode": "in_cluster",
        "is_storage_entry_enabled": False,
        "storage_nodes": [
            "vm-vmstorage-0.vm-vmstorage-headless.vm-storage-10.svc.cluster.local:8401",
            "vm-vmstorage-1.vm-vmstorage-headless.vm-storage-10.svc.cluster.local:8401",
        ],
    }


@pytest.mark.parametrize("enabled", [True, False, None, "false"])
def test_deployment_requires_confirmed_shared_clb(bk_admin, dbs, enabled):
    detail, batch = dbs
    batch.return_value[0]["storageEntryEnabled"] = enabled
    with patch.object(KubernetesApi, "expose_instance") as expose, patch.object(
        KubernetesApi, "list_vm_cluster_bindings"
    ) as bindings:
        response = get_nodes(bk_admin, k8s_cluster_name="BCS-B")
    assert response.status_code == 200
    assert response.data == {
        "storage_cluster_id": 1,
        "cluster_name": "vm",
        "same_k8s_cluster": False,
        "access_mode": "clb_vip",
        "is_storage_entry_enabled": enabled is True,
        "storage_nodes": ["vm.example.com:8000", "vm.example.com:8001"] if enabled is True else [],
    }
    batch.assert_called_once_with({"clusterIds": [1], "vmStorageOnly": True}, use_admin=True)
    detail.assert_not_called()
    expose.assert_not_called()
    bindings.assert_not_called()


def test_existing_remote_query_and_deployment_resolve_same_nodes(dbs):
    detail, batch = dbs
    detail.return_value["k8sClusterConfig"]["clusterName"] = "BCS-B"
    batch.return_value[0]["storageEntryEnabled"] = True
    existing = list_nodes(10, 1, query_cluster_id=2)
    assert existing == list_nodes(10, 1, k8s_cluster_name="BCS-B")
    assert existing["storage_nodes"] == ["vm.example.com:8000", "vm.example.com:8001"]
    assert list_nodes(10, 1, k8s_cluster_name="BCS-A")["access_mode"] == "in_cluster"


@pytest.mark.parametrize(
    "params",
    [
        {"query_cluster_id": 2},
        {"storage_cluster_id": 1},
        {"storage_cluster_id": 1, "query_cluster_id": 2, "k8s_cluster_name": "BCS-A"},
        {"storage_cluster_id": 1, "k8s_cluster_name": " "},
        {"storage_cluster_id": 1, "query_cluster_id": 0},
        {"storage_cluster_id": -1, "query_cluster_id": 2},
        {"storage_cluster_id": 2**63, "query_cluster_id": 2},
        {"storage_cluster_id": 1, "query_cluster_id": 2**63},
    ],
)
def test_invalid_params(params):
    assert not ListStorageNodesSerializer(data=params).is_valid()


@pytest.mark.parametrize(
    "cluster_id,changes",
    [
        (1, {"bk_biz_id": 11}),
        (1, {"cluster_type": ClusterType.K8sVictoriametricsHa}),
        (1, {"phase": ClusterPhase.OFFLINE}),
        (2, {"bk_biz_id": 11}),
        (2, {"cluster_type": ClusterType.K8sVictoriametricsCluster}),
    ],
)
def test_invalid_dbm_clusters_before_dbs(dbs, cluster_id, changes):
    Cluster.objects.filter(id=cluster_id).update(**changes)
    with pytest.raises(AppBaseException):
        list_nodes(10, 1, query_cluster_id=2)
    dbs[0].assert_not_called()
    dbs[1].assert_not_called()


@pytest.mark.parametrize(
    "invalid",
    [
        {"id": 0},
        {"bkBizId": 11},
        {"clusterName": "other"},
        {"topoName": "cluster"},
        {"addonInfo": {}},
        {"k8sClusterConfig": {}},
    ],
)
def test_invalid_query_metadata(dbs, invalid):
    dbs[0].return_value.update(invalid)
    with pytest.raises(AppBaseException):
        list_nodes(10, 1, query_cluster_id=2)
    dbs[1].assert_not_called()


@pytest.mark.parametrize(
    "invalid",
    [
        {"id": 0},
        {"bkBizId": 11},
        {"dbmClusterId": 3},
        {"clusterName": "other"},
        {"namespace": " "},
        {"k8sClusterName": ""},
    ]
    + [{"vmstorageReplicas": value} for value in (None, 0, -1, True, "2", 1001)],
)
def test_invalid_storage_metadata(dbs, invalid):
    dbs[1].return_value[0].update(invalid)
    with pytest.raises(AppBaseException):
        list_nodes(10, 1, k8s_cluster_name="BCS-A")


@pytest.mark.parametrize("rows", [None, [], [{}]])
def test_missing_storage_summary(dbs, rows):
    dbs[1].return_value = rows
    with pytest.raises(AppBaseException):
        list_nodes(10, 1, k8s_cluster_name="BCS-A")


@pytest.mark.parametrize("domain,replicas", [("", 2), ("vm.example.com", 481)])
def test_invalid_clb_domain_or_port(dbs, domain, replicas):
    Cluster.objects.filter(id=1).update(immute_domain=domain)
    dbs[1].return_value[0].update(storageEntryEnabled=True, vmstorageReplicas=replicas)
    with pytest.raises(AppBaseException):
        list_nodes(10, 1, k8s_cluster_name="BCS-B")
