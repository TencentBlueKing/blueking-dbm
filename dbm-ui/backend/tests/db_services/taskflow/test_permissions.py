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
from unittest.mock import MagicMock, patch

import pytest
from django.http import QueryDict

from backend.db_services.taskflow.views.flow import TaskFlowViewSet
from backend.db_services.taskflow.views.redis import KeyOpsViewSet
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.dataclass.resources import ResourceEnum
from backend.iam_app.handlers.drf_perm.base import IAMPermission, RejectPermission
from backend.iam_app.handlers.drf_perm.taskflow import TaskFlowListPermission, TaskFlowPermission


@pytest.fixture
def iam():
    with patch("backend.iam_app.handlers.drf_perm.base.Permission") as permission, patch(
        "backend.iam_app.handlers.drf_perm.base.env.BK_IAM_SKIP", False
    ), patch.object(IAMPermission, "add_audit_event"), patch.object(
        ResourceEnum.BUSINESS, "batch_create_instances", side_effect=lambda ids: ids
    ):
        yield permission.return_value.is_allowed


def _list_request(query):
    return SimpleNamespace(
        method="GET",
        query_params=QueryDict(query),
        data={},
        parser_context={"kwargs": {}},
        user=SimpleNamespace(is_superuser=False, username="tester"),
    )


def _permissions(viewset_cls, action):
    viewset = viewset_cls()
    viewset.request = MagicMock()
    viewset.action = action
    return viewset.get_permissions()


class TestTaskFlowListPermission:
    def test_list_use_list_permission(self):
        assert any(isinstance(perm, TaskFlowListPermission) for perm in _permissions(TaskFlowViewSet, "list"))

    def test_with_biz_check_db_manage(self, iam):
        TaskFlowListPermission().has_permission(_list_request("bk_biz_id=3"), MagicMock(kwargs={}))
        iam.assert_called_once_with(action=ActionEnum.DB_MANAGE, resources=["3"], is_raise_exception=True)

    @pytest.mark.parametrize("query", ["", "bk_biz_id=", "bk_biz_id__in=3,4", "root_id=xxx"])
    def test_without_biz_check_platform_view(self, iam, query):
        TaskFlowListPermission().has_permission(_list_request(query), MagicMock())
        iam.assert_called_once_with(action=ActionEnum.PLATFORM_TASKFLOW_VIEW, resources=[], is_raise_exception=True)


class TestKeyOpsPermission:
    @pytest.mark.parametrize("action", ["retrieve", "key_files"])
    def test_detail_check_flow_detail(self, action):
        perms = [perm for perm in _permissions(KeyOpsViewSet, action) if isinstance(perm, TaskFlowPermission)]
        assert perms and perms[0].actions == [ActionEnum.FLOW_DETAIL]

    def test_list_only_superuser(self):
        assert any(isinstance(perm, RejectPermission) for perm in _permissions(KeyOpsViewSet, "list"))
