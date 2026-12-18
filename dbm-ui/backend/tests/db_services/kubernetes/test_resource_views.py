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
from rest_framework.test import APIRequestFactory, force_authenticate

from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.db_services.dbbase.resources.query import ResourceList
from backend.db_services.kubernetes.surrealdb.surrealdbha.views import SurrealDBHaResourceViewSet

pytestmark = pytest.mark.django_db

factory = APIRequestFactory()
QUERY_CLASS = "backend.db_services.kubernetes.surrealdb.surrealdbha.views.SurrealDBHaResourceViewSet.query_class"


@pytest.fixture(autouse=True)
def skip_permissions():
    with patch.object(SurrealDBHaResourceViewSet, "get_permissions", return_value=[]):
        yield


@pytest.fixture
def k8s_clusters():
    return [
        Cluster.objects.create(
            bk_biz_id=bk_biz_id,
            name=f"surreal-{bk_biz_id}",
            immute_domain=f"surreal-{bk_biz_id}.db",
            cluster_type=ClusterType.K8sSurrealdbHa,
            db_module_id=0,
            bk_cloud_id=0,
        )
        for bk_biz_id in [1, 2]
    ]


def _as_view(method, action):
    initkwargs = getattr(SurrealDBHaResourceViewSet, action).kwargs
    return SurrealDBHaResourceViewSet.as_view({method: action}, **initkwargs)


def _operation_log_params(bk_biz_id, cluster_name):
    return {
        "bk_biz_id": bk_biz_id,
        "k8sClusterName": "k8s",
        "clusterName": cluster_name,
        "nameSpace": "ns",
    }


class TestKubernetesOperationLog:
    @pytest.fixture(autouse=True)
    def cluster_detail(self):
        with patch("backend.db_services.kubernetes.permissions.KubernetesApi.cluster_detail") as detail:
            detail.return_value = {
                "bkBizId": 1,
                "clusterName": "surreal-1",
                "k8sClusterConfig": {"clusterName": "k8s"},
                "namespace": "ns",
            }
            yield detail

    def _get(self, user, url_biz_id, params):
        request = factory.get(f"/apis/k8s/bizs/{url_biz_id}/surrealdbha/resources/get_operation_log/", params)
        force_authenticate(request, user=user)
        return _as_view("get", "get_operation_log")(request, bk_biz_id=url_biz_id)

    def test_use_url_biz_id(self, k8s_clusters, bk_admin):
        with patch(f"{QUERY_CLASS}.get_operation_log", return_value=ResourceList(count=0, data=[])) as query:
            self._get(bk_admin, 1, _operation_log_params(2, "surreal-1"))
        assert query.call_args.args[0] == 1
        assert query.call_args.kwargs["query_params"]["bk_biz_id"] == 1

    def test_skip_other_business_before_dbs(self, k8s_clusters, bk_admin, cluster_detail):
        Cluster.objects.filter(id=k8s_clusters[1].id).update(name=k8s_clusters[0].name)
        with patch(f"{QUERY_CLASS}.get_operation_log", return_value=ResourceList(count=0, data=[])) as query:
            self._get(bk_admin, 1, _operation_log_params(1, "surreal-1"))
        query.assert_called_once()
        cluster_detail.assert_called_once_with({"cluster_id": k8s_clusters[0].id}, use_admin=True)

    def test_reject_cross_business_topology(self, k8s_clusters, bk_admin, cluster_detail):
        request = factory.get("/", {"k8sClusterName": "k8s", "namespace": "ns"})
        force_authenticate(request, user=bk_admin)
        response = _as_view("get", "get_topo_graph")(request, bk_biz_id=1, cluster_id=k8s_clusters[1].id)
        assert json.loads(response.content)["code"] % 1000 == 403
        cluster_detail.assert_not_called()

    def test_reject_other_namespace(self, k8s_clusters, bk_admin):
        params = {**_operation_log_params(1, "surreal-1"), "nameSpace": "other"}
        with patch(f"{QUERY_CLASS}.get_operation_log") as query:
            response = self._get(bk_admin, 1, params)
        # 项目异常处理器将 DRF 状态码编码到业务码末三位。
        assert json.loads(response.content)["code"] % 1000 == 403
        query.assert_not_called()

    def test_reject_cluster_of_other_biz(self, k8s_clusters, bk_admin):
        with patch(f"{QUERY_CLASS}.get_operation_log") as query:
            self._get(bk_admin, 1, _operation_log_params(2, "surreal-2"))
        query.assert_not_called()


class TestKubernetesUpdateClusterMeta:
    def test_use_url_biz_id(self, k8s_clusters, bk_admin):
        other = k8s_clusters[1]
        request = factory.post(
            "/apis/k8s/bizs/1/surrealdbha/resources/update_cluster_meta/",
            {"bk_biz_id": 2, "cluster_id": other.id, "cluster_alias": "hacked"},
            format="json",
        )
        force_authenticate(request, user=bk_admin)
        with patch(f"{QUERY_CLASS}.update_cluster_meta") as update:
            _as_view("post", "update_cluster_meta")(request, bk_biz_id=1)
        assert update.call_args.kwargs["bk_biz_id"] == 1
