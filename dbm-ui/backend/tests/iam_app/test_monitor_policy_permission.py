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
from django.http import Http404
from rest_framework.exceptions import ValidationError

from backend.db_services.dbbase.views import DBBaseViewSet
from backend.db_services.mysql.toolbox.views import ToolboxViewSet
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.handlers.drf_perm.cluster import ClusterDetailPermission, ClusterListPermission
from backend.iam_app.handlers.drf_perm.monitor import MonitorPolicyListPermission, MonitorPolicyRetrievePermission


def _fake_request(query_params=None, is_superuser=False):
    return SimpleNamespace(
        method="GET",
        path="/apis/monitor/policy/",
        query_params=query_params or {},
        user=SimpleNamespace(username="tester", is_superuser=is_superuser),
    )


class TestMonitorPolicyPermissions:
    @patch("backend.iam_app.handlers.drf_perm.base.logger")
    def test_list_platform_view_clears_actions_without_warning(self, mock_logger):
        permission = MonitorPolicyListPermission()
        request = _fake_request(query_params={"bk_biz_id": "0"})
        view = SimpleNamespace(action="list", lookup_url_kwarg=None, lookup_field=None, kwargs={})

        assert permission.has_permission(request, view) is True
        assert permission.actions == []
        mock_logger.warning.assert_not_called()

    def test_list_biz_view_returns_biz_id(self):
        permission = MonitorPolicyListPermission()
        request = _fake_request(query_params={"bk_biz_id": "100"})
        view = SimpleNamespace(action="list", lookup_url_kwarg=None, lookup_field=None, kwargs={})

        assert permission.instance_ids_getter(request, view) == [100]
        assert permission.actions == [ActionEnum.DB_MANAGE]

    @pytest.mark.parametrize("bk_biz_id", [None, "", "abc", "-1"])
    def test_list_invalid_or_missing_biz_id_raises_validation_error(self, bk_biz_id):
        permission = MonitorPolicyListPermission()
        params = {} if bk_biz_id is None else {"bk_biz_id": bk_biz_id}
        request = _fake_request(query_params=params)
        view = SimpleNamespace(action="list", lookup_url_kwarg=None, lookup_field=None, kwargs={})

        with pytest.raises(ValidationError):
            permission.instance_ids_getter(request, view)

    @pytest.mark.parametrize("policy", [None, SimpleNamespace(bk_biz_id=0)])
    @patch("backend.iam_app.handlers.drf_perm.base.logger")
    @patch("backend.iam_app.handlers.drf_perm.monitor.get_monitor_policy")
    def test_retrieve_platform_or_missing_policy_clears_actions_without_warning(
        self, mock_get_policy, mock_logger, policy
    ):
        mock_get_policy.return_value = policy
        permission = MonitorPolicyRetrievePermission()
        request = _fake_request()
        view = SimpleNamespace(action="retrieve", lookup_url_kwarg=None, lookup_field=None, kwargs={"pk": "1"})

        assert permission.has_permission(request, view) is True
        assert permission.actions == []
        mock_logger.warning.assert_not_called()

    @patch("backend.iam_app.handlers.drf_perm.monitor.get_monitor_policy")
    def test_retrieve_biz_policy_returns_biz_id(self, mock_get_policy):
        mock_get_policy.return_value = SimpleNamespace(bk_biz_id=200)
        permission = MonitorPolicyRetrievePermission()
        request = _fake_request()
        view = SimpleNamespace(action="retrieve", lookup_url_kwarg=None, lookup_field=None, kwargs={"pk": "2"})

        assert permission.instance_ids_getter(request, view) == [200]
        assert permission.actions == [ActionEnum.DB_MANAGE]


class TestViewSetActionPermissionMappings:
    @patch("backend.db_services.dbbase.views.DirtyMachine.objects.filter")
    @patch("backend.db_services.dbbase.views.Todo.objects.filter")
    def test_query_dirty_machine_attrs_only_current_todos(self, todos, machines):
        todos.return_value = [SimpleNamespace(context={"host_id": 1})]
        view = DBBaseViewSet(request=_fake_request({"pool": "fault", "is_todo": "true", "machine_attrs": "city"}))
        view.action = "query_dirty_machine_attrs"
        assert view._get_custom_permissions() == []
        view.query_dirty_machine_attrs(view.request)
        todos.assert_called_once_with(operators__contains="tester", status="TODO", type="FAULT_HOST")
        machines.assert_called_once_with(pool="fault", bk_host_id__in=[1])

    @pytest.mark.parametrize("params", [{}, {"is_todo": "false"}])
    def test_dirty_machine_pool_requires_resource_manage(self, params):
        view = DBBaseViewSet(request=_fake_request({"machine_attrs": "city,sub_zone,os_name,device_class", **params}))
        view.action = "query_dirty_machine_attrs"
        assert view._get_custom_permissions()[0].actions == [ActionEnum.RESOURCE_MANAGE]

    @pytest.mark.parametrize("params", [{"machine_attrs": "city,ip"}, {"is_todo": "true", "machine_attrs": "city"}])
    def test_dirty_machine_query_rejects_invalid_scope(self, params):
        view = DBBaseViewSet(request=_fake_request(params))
        view.action = "query_dirty_machine_attrs"
        with pytest.raises(ValidationError):
            view._get_custom_permissions()

    def test_filter_clusters_by_type_uses_cluster_list_permission(self):
        view = DBBaseViewSet()
        view.action = "filter_clusters_by_type"
        perms = view._get_custom_permissions()
        assert len(perms) == 1
        assert isinstance(perms[0], ClusterListPermission)

    @pytest.mark.django_db
    def test_toolbox_missing_cluster_returns_not_found(self):
        view = ToolboxViewSet(request=_fake_request({"cluster_id": "999999"}), kwargs={})
        view.action = "query_higher_version_pkg_list"
        view.request.parser_context = {"kwargs": {}}
        with pytest.raises(Http404):
            view._get_custom_permissions()[0].get_instance_ids(view.request, view)

    @pytest.mark.parametrize(
        "action_name",
        [
            "query_higher_version_pkg_list",
            "query_spider_higher_version_pkg_list",
            "get_spider_version_modules",
            "get_storage_version_modules",
        ],
    )
    def test_mysql_toolbox_readonly_actions_use_cluster_detail_permission(self, action_name):
        view = ToolboxViewSet()
        view.action = action_name
        perms = view._get_custom_permissions()
        assert len(perms) == 1
        assert isinstance(perms[0], ClusterDetailPermission)
        assert perms[0] is not view._get_custom_permissions()[0]
