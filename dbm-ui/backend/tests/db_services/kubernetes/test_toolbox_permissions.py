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
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from backend.db_meta.enums import ClusterType
from backend.db_services.kubernetes import permissions
from backend.db_services.kubernetes.surrealdb.toolbox.views import ToolboxViewSet

TARGET = {"clusterName": "db", "k8sClusterName": "bcs", "namespace": "ns"}


def make_view(action, params):
    handler = getattr(ToolboxViewSet, action)
    view = ToolboxViewSet(**handler.kwargs)
    view.action = action
    factory = APIRequestFactory()
    if "get" in handler.mapping:
        request = factory.get("/", params)
    else:
        request = factory.post("/", params, format="json")
    view.request = Request(request, parsers=view.get_parsers())
    view.request.user = SimpleNamespace(username="tester", is_authenticated=True)
    view.kwargs = {}
    return view


def check(view):
    (permission,) = view._get_custom_permissions()
    return permission.has_permission(view.request, view)


@pytest.fixture
def manage():
    with patch.object(permissions.DBManagePermission, "has_permission", autospec=True, return_value=True) as mock:
        yield mock


@pytest.fixture
def clusters():
    with patch.object(permissions.Cluster.objects, "filter") as query, patch.object(
        permissions.KubernetesApi, "cluster_detail"
    ) as detail, patch.object(
        permissions.KubernetesApi,
        "batch_cluster_refs",
        return_value=[
            {"dbmClusterId": 7, "k8sClusterName": "bcs", "namespace": "ns"},
            {"dbmClusterId": 8, "k8sClusterName": "bcs", "namespace": "ns"},
        ],
    ):
        query.return_value = [
            SimpleNamespace(id=7, name="db", bk_biz_id=10, cluster_type=ClusterType.K8sVictoriametricsCluster)
        ]
        detail.return_value = {
            "clusterName": "db",
            "bkBizId": 10,
            "k8sClusterConfig": {"clusterName": "bcs"},
            "namespace": "ns",
        }
        yield query, detail


@pytest.mark.parametrize("action", ["get_addon_versions", "get_addon_spec_plan"])
def test_catalog(action):
    view = make_view(action, {})
    assert isinstance(view._get_custom_permissions()[0], IsAuthenticated)
    assert check(view)
    view.request.user.is_authenticated = False
    assert not check(view)


@pytest.mark.parametrize("action", ["get_regions", "get_k8s_cluster_config"])
def test_region_permission(action, manage):
    assert check(make_view(action, {"isPublic": "true"}))
    for value in ("", "0"):
        view = make_view(action, {"isPublic": "true", "bkBizId": value})
        assert check(view)
        assert view.toolbox_params == {"isPublic": True}
    for params in ({}, {"bkBizId": "0"}, {"bk_biz_id": 99}):
        with pytest.raises(PermissionDenied, match="bkBizId"):
            check(make_view(action, {"isPublic": "false", **params}))
    manage.assert_not_called()
    for public in ("false", "true"):
        view = make_view(action, {"isPublic": public, "bkBizId": 10, "bk_biz_id": 99})
        assert check(view)
        assert manage.call_args.args[0].bk_biz_id == 10
        assert view.toolbox_params == {"isPublic": public == "true", "bkBizId": 10}


@pytest.mark.parametrize(
    "action,extra",
    [
        ("restart_component", {"restart": []}),
        ("hscaling_component", {"horizontalScaling": []}),
        ("vscaling_component", {"componentList": []}),
        ("vexpansion_component", {"componentList": []}),
        ("patch_component_config", {"componentList": []}),
        ("delete_component", {"podName": "pod"}),
        ("component_config", {"componentName": "vmselect"}),
        ("pod_log", {"componentName": "vmselect", "podName": "pod", "container": "db"}),
    ],
)
@pytest.mark.parametrize("kind", [ClusterType.K8sVictoriametricsSelect, ClusterType.K8sSurrealdbHa])
def test_authorize_real_owner(action, extra, manage, clusters, kind):
    clusters[0].return_value[0].cluster_type = kind
    view = make_view(action, {**TARGET, **extra, "bk_biz_id": 99, "bk_username": "admin"})
    with patch.object(
        permissions.ResourceActionPermission, "has_permission", autospec=True, return_value=False
    ) as iam:
        assert not check(view)
    permission = iam.call_args.args[0]
    key = "VIEW" if action in ("component_config", "pod_log") else "MANAGE"
    assert permission.actions == [permissions.ActionEnum.cluster_type_to_action(kind, key)]
    assert permission.resource_meta == permissions.ResourceEnum.cluster_type_to_resource_meta(kind)
    assert permission.get_instance_ids(view.request, view) == [7]
    manage.assert_not_called()
    assert view.toolbox_params["bk_username"] == "tester"
    assert "bk_biz_id" not in view.toolbox_params


@pytest.mark.parametrize("case", ["missing", "duplicate", "namespace", "bcs", "owner"])
def test_reject_unknown_target(case, clusters, manage):
    query, detail = clusters
    if case == "missing":
        query.return_value = []
    elif case == "duplicate":
        query.return_value *= 2
    elif case == "namespace":
        detail.return_value["namespace"] = "other"
    elif case == "bcs":
        detail.return_value["k8sClusterConfig"] = {}
    else:
        detail.return_value["bkBizId"] = 99
    with pytest.raises(PermissionDenied):
        check(make_view("component_config", {**TARGET, "componentName": "vmselect"}))
    manage.assert_not_called()


def test_instance_permission_uses_resolved_cluster(clusters):
    view = SimpleNamespace(instance_params=TARGET, kwargs={"bk_biz_id": 10})
    with patch.object(permissions.ClusterDetailPermission, "has_permission", autospec=True) as check_detail:
        permissions.K8sInstancePermission().has_permission(None, view)
        assert check_detail.call_args.args[0].cluster_id == 7
        view.kwargs["bk_biz_id"] = 99
        with pytest.raises(PermissionDenied):
            permissions.K8sInstancePermission().has_permission(None, view)
        check_detail.assert_called_once()


def test_resolve_operate_cluster_prefilters_with_batch_refs(clusters):
    query, detail = clusters
    with patch.object(
        permissions.KubernetesApi,
        "batch_cluster_refs",
        return_value=[{"dbmClusterId": 7, "k8sClusterName": "bcs", "namespace": "ns"}],
    ) as refs:
        assert permissions.resolve_operate_cluster(TARGET).id == 7
    refs.assert_called_once_with({"clusterIds": [7]}, use_admin=True)
    detail.assert_called_once_with({"cluster_id": 7}, use_admin=True)


def test_vmstorage_reuses_authorized_cluster(clusters, manage):
    params = {**TARGET, "horizontalScaling": [{"componentName": "vmstorage"}]}
    view = make_view("hscaling_component", params)
    with patch.object(permissions.ResourceActionPermission, "has_permission", return_value=True):
        assert check(view)
    with patch("backend.db_services.kubernetes.surrealdb.toolbox.views.scale_out_vmstorage") as scale:
        view.hscaling_component(view.request)
        assert scale.call_args.args[0].id == 7
    assert view.toolbox_params["ignoreDuplication"] is False
    clusters[1].assert_called_once()


@pytest.mark.parametrize("kind", [ClusterType.K8sRisingwaveHa, ClusterType.K8sGreptimedbHa])
def test_unregistered_action_uses_owner_business(kind, clusters, manage):
    clusters[0].return_value[0].cluster_type = kind
    assert check(make_view("restart_component", {**TARGET, "restart": [], "bk_biz_id": 99}))
    assert manage.call_args.args[0].bk_biz_id == 10


@pytest.mark.parametrize("bad", [None, {}, {"namespace": "other"}, permissions.AppBaseException("DBS")])
def test_skip_unavailable_namesake(bad, clusters):
    query, detail = clusters
    query.return_value.insert(0, SimpleNamespace(id=8, name="db", bk_biz_id=20))
    detail.side_effect = [bad, detail.return_value]
    assert permissions.resolve_operate_cluster(TARGET).id == 7


def test_reject_conflicting_owner_even_with_valid_match(clusters):
    query, detail = clusters
    query.return_value.append(SimpleNamespace(id=8, name="db", bk_biz_id=20))
    with pytest.raises(PermissionDenied):
        permissions.resolve_operate_cluster(TARGET)


def test_pod_log_preserves_cached_params(clusters):
    view = make_view("pod_log", {**TARGET, "componentName": "vmselect", "podName": "pod", "container": "db"})
    original = dict(view.toolbox_params)
    with patch.object(permissions.KubernetesApi, "pod_log"):
        view.pod_log(view.request)
    assert view.toolbox_params == original
