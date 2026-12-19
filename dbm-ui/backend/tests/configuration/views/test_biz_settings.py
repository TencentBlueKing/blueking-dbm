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
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.http import Http404
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIRequestFactory, force_authenticate

from backend.configuration.models.system import BizSettings
from backend.configuration.views.system import BizSettingsViewSet
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.dataclass.resources import ResourceEnum
from backend.iam_app.handlers.drf_perm.base import DBManagePermission, RejectPermission

pytestmark = pytest.mark.django_db

factory = APIRequestFactory()


def _permission_types(action):
    viewset = BizSettingsViewSet()
    viewset.request = MagicMock()
    viewset.action = action
    return [type(perm) for perm in viewset.get_permissions()]


class TestBizSettingsWritePermissions:
    @pytest.fixture
    def check(self):
        with patch("backend.iam_app.handlers.drf_perm.base.env.BK_IAM_SKIP", False), patch(
            "backend.iam_app.handlers.drf_perm.base.Permission"
        ) as permission, patch("backend.iam_app.handlers.drf_perm.base.IAMPermission.add_audit_event"):
            yield permission.return_value.is_allowed

    def _write(self, user, keys, batch=True):
        action = "batch_update_settings" if batch else "update_settings"
        items = [{"key": key, "value": True} for key in keys]
        data = {"settings": items} if batch else items[0]
        request = factory.post("/", {"bk_biz_id": 42, **data}, format="json")
        force_authenticate(request, user=user)
        view = BizSettingsViewSet.as_view({"post": action}, **getattr(BizSettingsViewSet, action).kwargs)
        return view(request)

    @pytest.mark.parametrize(
        "keys, expected",
        [
            (["BIZ_ASSISTANCE_SWITCH", "BIZ_ASSISTANCE_VARS"], [ActionEnum.BIZ_ASSISTANCE_VARS_CONFIG]),
            (["SQL_IMPORT_FORCE_ITSM", "SKIP_GRAMMAR_CHECK"], [ActionEnum.PLATFORM_MANAGE]),
            (["NOTIFY_CONFIG", "SQL_IMPORT_FORCE_ITSM"], [ActionEnum.PLATFORM_MANAGE, ActionEnum.BIZ_NOTIFY_CONFIG]),
        ],
    )
    def test_batch_setting_actions(self, bk_user, check, keys, expected):
        with patch.object(BizSettings, "batch_insert_setting_value") as write:
            self._write(bk_user, keys)
            write.assert_called_once()
        assert [call.kwargs["action"] for call in check.call_args_list] == expected
        for call in check.call_args_list:
            ids = [resource.id for resource in call.kwargs["resources"]]
            assert ids == ([] if call.kwargs["action"] == ActionEnum.PLATFORM_MANAGE else ["42"])
            assert call.kwargs["is_raise_exception"] is True

    @pytest.mark.parametrize("batch", [True, False])
    def test_unmapped_key_requires_platform_manage(self, bk_user, check, batch):
        check.side_effect = PermissionDenied()
        self._write(bk_user, ["SQL_IMPORT_FORCE_ITSM"], batch=batch)
        assert check.call_args.kwargs["action"] == ActionEnum.PLATFORM_MANAGE
        assert not BizSettings.objects.filter(bk_biz_id=42).exists()

    def test_mixed_batch_rejected_if_business_permission_missing(self, bk_user, check):
        check.side_effect = [True, PermissionDenied()]
        self._write(bk_user, ["BIZ_ASSISTANCE_SWITCH", "SQL_IMPORT_FORCE_ITSM"])
        assert check.call_args.kwargs["action"] == ActionEnum.BIZ_ASSISTANCE_VARS_CONFIG
        assert not BizSettings.objects.filter(bk_biz_id=42).exists()

    def test_empty_batch_rejected(self, bk_user, check):
        response = self._write(bk_user, [])
        assert json.loads(response.content)["result"] is False
        check.assert_not_called()


class TestBizSettingsPermissions:
    @pytest.mark.parametrize("action", ["create", "update", "partial_update", "destroy"])
    def test_write_only_superuser(self, action):
        assert RejectPermission in _permission_types(action)

    def test_retrieve_use_object_biz(self):
        setting = BizSettings.objects.create(bk_biz_id=1, type="dict", key="k1", value={}, desc="")
        viewset = BizSettingsViewSet()
        viewset.request = MagicMock()
        viewset.action = "retrieve"
        perm = viewset.get_permissions()[-1]
        request = MagicMock(method="GET", query_params={"bk_biz_id": 2}, parser_context={"kwargs": {}})
        view = SimpleNamespace(kwargs={"pk": setting.id}, lookup_url_kwarg=None, lookup_field="pk")
        assert perm.actions == [ActionEnum.DB_MANAGE]
        assert perm.resource_meta == ResourceEnum.BUSINESS
        assert perm.get_instance_ids(request, view) == [1]

    def test_retrieve_not_found(self):
        viewset = BizSettingsViewSet()
        viewset.request = MagicMock()
        viewset.action = "retrieve"
        perm = viewset.get_permissions()[-1]
        view = SimpleNamespace(kwargs={"pk": 0}, lookup_url_kwarg=None, lookup_field="pk")
        with pytest.raises(Http404):
            perm.get_instance_ids(MagicMock(), view)

    @pytest.mark.parametrize("action", ["list", "simple"])
    def test_query_actions_use_biz_permission(self, action):
        types = _permission_types(action)
        assert DBManagePermission in types
        assert RejectPermission not in types


class TestBizSettingsList:
    @pytest.fixture(autouse=True)
    def skip_permissions(self):
        with patch.object(BizSettingsViewSet, "get_permissions", return_value=[]):
            yield

    @pytest.fixture
    def settings_data(self):
        BizSettings.objects.bulk_create(
            [
                BizSettings(bk_biz_id=1, type="dict", key="k1", value={}, desc=""),
                BizSettings(bk_biz_id=2, type="dict", key="k1", value={}, desc=""),
                BizSettings(bk_biz_id=2, type="dict", key="k2", value={}, desc=""),
            ]
        )

    def _list(self, user, params):
        request = factory.get("/apis/conf/biz_settings/", params)
        force_authenticate(request, user=user)
        return BizSettingsViewSet.as_view({"get": "list"})(request)

    def test_require_bk_biz_id(self, settings_data, bk_admin):
        response = self._list(bk_admin, {})
        assert json.loads(response.content)["result"] is False

    def test_filter_by_biz(self, settings_data, bk_admin):
        results = self._list(bk_admin, {"bk_biz_id": 2}).data["results"]
        assert {item["bk_biz_id"] for item in results} == {2}
        assert len(results) == 2

    def test_filter_by_biz_and_key(self, settings_data, bk_admin):
        results = self._list(bk_admin, {"bk_biz_id": 2, "key": "k2"}).data["results"]
        assert [item["key"] for item in results] == ["k2"]
