# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and limitations under the License.
"""

from unittest.mock import call, patch

import pytest

from backend.components.kubernetes.client import KubernetesApi
from backend.db_meta.enums import ClusterPhase, ClusterStatus, ClusterType
from backend.db_meta.models import Cluster
from backend.db_services.kubernetes.victoriametrics.storage import (
    get_bound_select_clusters,
    list_bound_select_versions,
)
from backend.exceptions import AppBaseException

STORAGE_ID = 5000


def binding(select_id=200, binding_id=7):
    return {"id": binding_id, "storageClusterId": STORAGE_ID, "selectClusterId": select_id}


def detail(select_id=200):
    return {
        "id": select_id,
        "bkBizId": 10,
        "topoName": "select",
        "addonInfo": {"addonType": "victoriametrics"},
        "clusterName": f"vm-{select_id}",
        "namespace": f"ns-{select_id}",
        "k8sClusterConfig": {"clusterName": f"BCS-{select_id}"},
    }


@pytest.fixture
def dbs():
    with (
        patch.object(
            KubernetesApi, "list_vm_cluster_bindings", return_value={"count": 1, "result": [binding()]}
        ) as rows,
        patch.object(KubernetesApi, "cluster_detail_by_crd_id", return_value=detail()) as reverse,
        patch.object(KubernetesApi, "cluster_detail", return_value=detail()) as forward,
    ):
        yield rows, reverse, forward


def test_empty_bindings_skip_cluster_lookup(dbs):
    rows, reverse, forward = dbs
    rows.return_value = {"count": 0, "result": []}
    assert get_bound_select_clusters(10, STORAGE_ID) == []
    reverse.assert_not_called()
    forward.assert_not_called()


def test_read_all_pages_by_storage_crd_id(dbs):
    rows, reverse, forward = dbs
    bindings = [binding(i, i + 1000) for i in range(1, 102)]
    rows.side_effect = [{"count": 101, "result": bindings[:100]}, {"count": 101, "result": bindings[100:]}]
    assert list_bound_select_versions(STORAGE_ID) == {i: i + 1000 for i in range(1, 102)}
    assert rows.call_args_list == [
        call({"storageClusterId": STORAGE_ID, "page": page, "limit": 100}, use_admin=True) for page in (1, 2)
    ]
    reverse.assert_not_called()
    forward.assert_not_called()


@pytest.mark.parametrize("storage_id", [0, True, "5000", 2**63])
def test_invalid_storage_id_not_sent_to_dbs(dbs, storage_id):
    with pytest.raises(AppBaseException):
        list_bound_select_versions(storage_id)
    dbs[0].assert_not_called()


@pytest.mark.parametrize(
    "second_page",
    [
        None,
        [binding()],
        {"count": 1, "result": [binding(201, 8)]},
        {"count": 2, "result": []},
        {"count": 2, "result": [binding(201, 8), binding(202, 9)]},
        {"count": 2, "result": [binding(200, 8)]},
        {"count": 2, "result": [binding(201, 7)]},
    ],
)
def test_reject_changed_incomplete_or_duplicate_pages(dbs, second_page):
    dbs[0].side_effect = [{"count": 2, "result": [binding()]}, second_page]
    with pytest.raises(AppBaseException):
        get_bound_select_clusters(10, STORAGE_ID)
    dbs[1].assert_not_called()


@pytest.mark.parametrize(
    "row",
    [
        None,
        {},
        binding(True),
        binding(STORAGE_ID),
        binding(2**63),
        binding(200, 0),
        binding(200, "7"),
        {**binding(), "storageClusterId": 5001},
    ],
)
def test_reject_invalid_binding(dbs, row):
    dbs[0].return_value = {"count": 1, "result": [row]}
    with pytest.raises(AppBaseException):
        list_bound_select_versions(STORAGE_ID)


def create_query(dbm_id, select_id=200, biz=10, cluster_type=ClusterType.K8sVictoriametricsSelect, **kwargs):
    return Cluster.objects.create(
        id=dbm_id,
        bk_biz_id=biz,
        name=f"vm-{select_id}",
        cluster_type=cluster_type,
        immute_domain=f"vm-{dbm_id}.example.com",
        **kwargs,
    )


@pytest.mark.django_db
def test_resolve_sorted_targets_and_verify_forward_mapping(dbs):
    rows, reverse, forward = dbs
    # 刻意交叉 DBM ID 与 DBS 主键，并加入其他业务、其他类型的同名集群。
    create_query(201, 200)
    create_query(200, 201)
    create_query(202, biz=11)
    create_query(203, cluster_type=ClusterType.K8sVictoriametricsCluster)
    rows.return_value = {"count": 2, "result": [binding(201, 6), binding(200, 7)]}
    reverse.side_effect = [detail(200), detail(201)]
    forward.side_effect = [detail(200), detail(201)]
    assert get_bound_select_clusters(10, STORAGE_ID) == [
        {
            "cluster_id": dbm_id,
            "select_crd_id": select_id,
            "binding_id": binding_id,
            "k8s_cluster_name": f"BCS-{select_id}",
            "namespace": f"ns-{select_id}",
            "cluster_name": f"vm-{select_id}",
        }
        for dbm_id, select_id, binding_id in [(201, 200, 7), (200, 201, 6)]
    ]
    assert reverse.call_args_list == [call({"id": i}, use_admin=True) for i in (200, 201)]
    assert forward.call_args_list == [call({"cluster_id": i}, use_admin=True) for i in (201, 200)]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "candidates",
    [
        [],
        [{"biz": 11}],
        [{"cluster_type": ClusterType.K8sVictoriametricsCluster}],
        [{}, {"phase": ClusterPhase.OFFLINE}],
        [{"phase": ClusterPhase.OFFLINE}],
        [{"status": ClusterStatus.ABNORMAL}],
    ],
)
def test_reject_missing_ambiguous_or_inaccessible_target(dbs, candidates):
    for dbm_id, kwargs in enumerate(candidates, 1):
        create_query(dbm_id, **kwargs)
    with pytest.raises(AppBaseException):
        get_bound_select_clusters(10, STORAGE_ID)
    dbs[2].assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize("direction", ["reverse", "forward"])
@pytest.mark.parametrize(
    "invalid",
    [
        {"id": 201},
        {"bkBizId": 11},
        {"topoName": "cluster"},
        {"addonInfo": {"addonType": "other"}},
        {"clusterName": "other"},
        {"namespace": "other"},
        {"namespace": " "},
        {"k8sClusterConfig": "invalid"},
        {"k8sClusterConfig": {"clusterName": "BCS-X"}},
    ],
)
def test_reject_inconsistent_dbs_metadata(dbs, direction, invalid):
    create_query(201)
    _, reverse, forward = dbs
    api = reverse if direction == "reverse" else forward
    api.return_value.update(invalid)
    with pytest.raises(AppBaseException):
        get_bound_select_clusters(10, STORAGE_ID)
