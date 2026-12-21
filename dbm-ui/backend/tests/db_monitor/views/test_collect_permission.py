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
from contextlib import contextmanager
from unittest.mock import Mock, patch

import pytest

from backend.db_monitor.views.collect import CollectViewSet
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.exceptions import PermissionDeniedError
from backend.iam_app.handlers.drf_perm.base import IAMPermission


@contextmanager
def patched_iam():
    with (
        patch("backend.iam_app.handlers.drf_perm.base.Permission") as permission,
        patch.object(IAMPermission, "add_audit_event"),
        patch("backend.iam_app.handlers.drf_perm.base.env.BK_IAM_SKIP", False),
    ):
        yield permission


def make_request(method, data=None, query_params=None, username="tester"):
    return Mock(
        method=method,
        data={} if data is None else data,
        query_params={} if query_params is None else query_params,
        parser_context={"kwargs": {}},
        path="/apis/monitor/collect/",
        user=Mock(is_superuser=False, username=username),
        COOKIES={},
    )


def make_view(action, method, data=None, query_params=None):
    view = CollectViewSet()
    view.action = action
    view.kwargs = {}
    view.request = make_request(method, data=data, query_params=query_params)
    return view


class TestCollectPermissionMapping:
    @pytest.mark.parametrize("action", ["sync_strategy", "plugin_list", "plugin_import"])
    def test_all_actions_use_platform_manage(self, action):
        perms = CollectViewSet().get_permission_class_with_action(action)
        assert len(perms) == 1
        assert perms[0].actions == [ActionEnum.PLATFORM_MANAGE]
        assert perms[0].resource_meta is None


class TestCollectPermissionCheck:
    @pytest.mark.parametrize(
        "action,method",
        [
            ("sync_strategy", "POST"),
            ("plugin_list", "GET"),
            ("plugin_import", "POST"),
        ],
    )
    def test_all_actions_check_platform_manage(self, action, method):
        payload = {"bk_biz_id": 12}
        if method == "GET":
            view = make_view(action, method, query_params=payload)
        else:
            view = make_view(action, method, data=payload)

        with patched_iam() as permission:
            view.check_permissions(view.request)
            permission.return_value.is_allowed.assert_called_once_with(
                action=ActionEnum.PLATFORM_MANAGE,
                resources=[],
                is_raise_exception=True,
            )

    @pytest.mark.parametrize("action,method", [("plugin_list", "GET"), ("sync_strategy", "POST")])
    def test_denied_without_platform_manage(self, action, method):
        if method == "GET":
            view = make_view(action, method, query_params={})
        else:
            view = make_view(action, method, data={})
        denied = PermissionDeniedError(ActionEnum.PLATFORM_MANAGE.name, {}, "http://apply.url")
        with patched_iam() as permission:
            permission.return_value.is_allowed.side_effect = denied
            with pytest.raises(PermissionDeniedError):
                view.check_permissions(view.request)
            permission.return_value.is_allowed.assert_called_once()
