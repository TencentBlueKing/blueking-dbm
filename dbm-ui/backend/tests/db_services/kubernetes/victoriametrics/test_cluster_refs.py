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
from unittest.mock import call, patch

import pytest
from rest_framework.response import Response

from backend.components.kubernetes.client import KubernetesApi
from backend.db_services.kubernetes.resources.views import KubernetesResourceViewSet
from backend.db_services.kubernetes.victoriametrics.victoriametricscluster.views import (
    VictoriaMetricsClusterResourceViewSet,
)
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.views import (
    VictoriaMetricsSelectResourceViewSet,
)
from backend.exceptions import AppBaseException


@pytest.mark.parametrize("view_cls", [VictoriaMetricsClusterResourceViewSet, VictoriaMetricsSelectResourceViewSet])
def test_list_cluster_refs(view_cls):
    data = {"count": 10, "results": [{"id": i} for i in [3, 1, 2, 3]]}
    rows = [
        {"dbmClusterId": i, "clusterName": f"db-{i}", "k8sClusterName": f"BCS-K8S-{i}", "namespace": f"ns-{i}"}
        for i in [1, 3]
    ]
    with patch.object(KubernetesResourceViewSet, "list", return_value=Response(data)), patch.object(
        KubernetesApi, "batch_cluster_refs", return_value=rows
    ) as batch:
        result = view_cls().list(None, 10).data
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
