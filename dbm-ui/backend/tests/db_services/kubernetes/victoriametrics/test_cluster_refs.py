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
from unittest.mock import Mock, call, patch

import pytest
from django.http import QueryDict
from rest_framework.response import Response

from backend.components.kubernetes.client import KubernetesApi
from backend.db_services.dbbase.resources.query import ListRetrieveResource
from backend.db_services.kubernetes.qdrant.views import QdrantHaResourceViewSet
from backend.db_services.kubernetes.surrealdb.surrealdbha.views import SurrealDBHaResourceViewSet
from backend.db_services.kubernetes.surrealdb.surrealdbsingle.views import SurrealDBSingleResourceViewSet
from backend.db_services.kubernetes.victoriametrics.victoriametricscluster.views import (
    VictoriaMetricsClusterResourceViewSet,
)
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.views import (
    VictoriaMetricsSelectResourceViewSet,
)
from backend.exceptions import AppBaseException

OTHER_VIEWS = [SurrealDBHaResourceViewSet, SurrealDBSingleResourceViewSet, QdrantHaResourceViewSet]


@pytest.mark.parametrize(
    "view_cls", [VictoriaMetricsClusterResourceViewSet, VictoriaMetricsSelectResourceViewSet, *OTHER_VIEWS]
)
def test_list_cluster_refs(view_cls):
    data = {"count": 10, "results": [{"id": i} for i in [3, 1, 2, 3]]}
    rows = [
        {"dbmClusterId": i, "clusterName": f"db-{i}", "k8sClusterName": f"BCS-K8S-{i}", "namespace": f"ns-{i}"}
        for i in [1, 3]
    ]
    view = view_cls()
    view.list_perm_actions = []
    view.params_validate = Mock(return_value={})
    view.paginator.paginate_list = Mock(return_value=data["results"])
    view.paginator.get_paginated_response = lambda items: Response({"count": 10, "results": items})
    with patch.object(KubernetesApi, "batch_cluster_refs", return_value=rows) as batch:
        result = view.list(Mock(data={}, query_params=QueryDict()), 10).data
    batch.assert_called_once_with({"clusterIds": [3, 1, 2]}, use_admin=True)
    assert result["count"] == 10
    assert [r["id"] for r in result["results"]] == [3, 1, 2, 3]
    assert [r["namespace"] for r in result["results"]] == ["ns-3", "ns-1", "", "ns-3"]
    assert [r["k8s_cluster_name"] for r in result["results"]] == ["BCS-K8S-3", "BCS-K8S-1", "", "BCS-K8S-3"]


def test_batch_limit_and_partial_failure():
    fill = VictoriaMetricsClusterResourceViewSet.query_class.fill_cluster_refs
    clusters = [{"id": i} for i in range(1, 102)]
    with patch.object(KubernetesApi, "batch_cluster_refs") as batch:
        fill([])
        batch.assert_not_called()
        batch.side_effect = [AppBaseException("DBS"), [{"dbmClusterId": 101, "namespace": "ns"}]]
        fill(clusters)
    assert batch.call_args_list == [
        call({"clusterIds": list(range(1, 101))}, use_admin=True),
        call({"clusterIds": [101]}, use_admin=True),
    ]
    assert clusters[0] == {"id": 1, "k8s_cluster_name": "", "namespace": ""}
    assert clusters[-1]["namespace"] == "ns"


@pytest.mark.parametrize("view_cls", OTHER_VIEWS)
@pytest.mark.parametrize("value", ["test", None])
def test_cluster_detail_fields(view_cls, value):
    detail = {"k8sClusterConfig": {"clusterName": value}, "namespace": value}
    with patch.object(ListRetrieveResource, "_retrieve_cluster", return_value={}), patch.object(
        KubernetesApi, "cluster_detail", return_value=detail
    ), patch.object(KubernetesApi, "batch_cluster_refs") as batch:
        result = view_cls.query_class._retrieve_cluster({}, 1)
    assert result["k8s_cluster_name"] == (value or "")
    assert result["namespace"] == (value or "")
    batch.assert_not_called()
