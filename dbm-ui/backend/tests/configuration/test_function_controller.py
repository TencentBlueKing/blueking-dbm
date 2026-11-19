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
from unittest.mock import patch

import pytest

from backend import env
from backend.configuration.models.function_controller import FUNCTION_CONTROLLER_INIT_MAP, FunctionController

pytestmark = pytest.mark.django_db


class TestFunctionControllerInit:
    def test_init_map_excludes_unrelated_default_off_switches(self):
        assert "dashboard" not in FUNCTION_CONTROLLER_INIT_MAP
        assert "k8s" not in FUNCTION_CONTROLLER_INIT_MAP
        assert "resourceManage" not in FUNCTION_CONTROLLER_INIT_MAP
        assert "toolbox" not in FUNCTION_CONTROLLER_INIT_MAP["bigdata"]["children"]

    def test_init_does_not_override_existing_unrelated_switch(self):
        FunctionController.objects.update_or_create(
            name="dashboard", parent_name=None, defaults={"is_enabled": True, "is_frozen": False}
        )

        FunctionController.init_function_controller()

        dashboard = FunctionController.objects.get(name="dashboard", parent_name=None)
        assert dashboard.is_enabled is True

    def test_community_created_from_env_only_once(self, monkeypatch):
        FunctionController.objects.filter(name="community", parent_name=None).delete()
        monkeypatch.setattr(env, "IS_COMMUNITY_ENABLE", True)

        FunctionController.init_function_controller()
        community = FunctionController.objects.get(name="community", parent_name=None)
        assert community.is_enabled is True

        community.is_enabled = False
        community.save(update_fields=["is_enabled"])
        monkeypatch.setattr(env, "IS_COMMUNITY_ENABLE", True)

        FunctionController.init_function_controller()
        community.refresh_from_db()
        assert community.is_enabled is False


class TestFunctionControllerCommunity:
    def test_is_community_enabled_follows_switch(self):
        FunctionController.objects.update_or_create(name="community", defaults={"is_enabled": True})
        assert FunctionController.is_community_enabled() is True

        FunctionController.objects.filter(name="community").update(is_enabled=False)
        assert FunctionController.is_community_enabled() is False

    def test_is_community_enabled_missing_record(self):
        FunctionController.objects.filter(name="community").delete()
        assert FunctionController.is_community_enabled() is False

    def test_is_community_enabled_query_failure(self):
        with patch.object(FunctionController.objects, "filter", side_effect=Exception("db down")):
            assert FunctionController.is_community_enabled() is False

    def test_is_community_enabled_ignores_child_switch(self):
        FunctionController.objects.update_or_create(name="community", parent_name=None, defaults={"is_enabled": False})
        FunctionController.objects.update_or_create(
            name="community", parent_name="some_parent", defaults={"is_enabled": True}
        )
        assert FunctionController.is_community_enabled() is False
