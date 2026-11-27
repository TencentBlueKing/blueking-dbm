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
from unittest.mock import MagicMock

import pytest

from backend.iam_app.views.views import IAMViewSet


def _has_permission(action: str, is_jwt: bool, is_superuser: bool) -> bool:
    viewset = IAMViewSet()
    request = MagicMock()
    request.is_bk_jwt.return_value = is_jwt
    request.user = SimpleNamespace(username="normal_user", is_superuser=is_superuser)
    viewset.request = request
    viewset.action = action
    return all(perm.has_permission(request, viewset) for perm in viewset.get_permissions())


class TestIAMViewSetPermissions:
    @pytest.mark.parametrize("action", ["assign_auth_to_dba", "flush_groups_auth"])
    def test_normal_user_rejected(self, action):
        assert not _has_permission(action, is_jwt=False, is_superuser=False)

    @pytest.mark.parametrize("action", ["assign_auth_to_dba", "flush_groups_auth"])
    def test_superuser_allowed(self, action):
        assert _has_permission(action, is_jwt=False, is_superuser=True)

    @pytest.mark.parametrize("action", ["assign_auth_to_dba", "flush_groups_auth"])
    def test_apigw_rejected(self, action):
        assert not _has_permission(action, is_jwt=True, is_superuser=False)

    @pytest.mark.parametrize(
        "action",
        ["get_system_info", "check_allowed", "simple_check_allowed", "get_apply_data", "simple_get_apply_data"],
    )
    def test_query_actions_unchanged(self, action):
        assert _has_permission(action, is_jwt=False, is_superuser=False)
