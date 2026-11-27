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
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from backend.db_monitor.models import NoticeGroup
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.dataclass.resources import ResourceEnum
from backend.iam_app.handlers.drf_perm.monitor import NotifyGroupPermission

pytestmark = pytest.mark.django_db

factory = APIRequestFactory()


@pytest.fixture
def notice_groups():
    # bulk_create 跳过 NoticeGroup.save 中的监控平台同步
    NoticeGroup.objects.bulk_create(
        [
            NoticeGroup(name="platform", bk_biz_id=0, receivers=[], details={}),
            NoticeGroup(name="biz", bk_biz_id=3, receivers=[], details={}),
        ]
    )
    return {group.bk_biz_id: group for group in NoticeGroup.objects.all()}


def _getter(action, data=None, pk=None):
    request = Request(
        factory.post("/", data or {}, format="json"), parsers=[JSONParser()], parser_context={"kwargs": {}}
    )
    request.user = SimpleNamespace(username="normal_user", is_superuser=False)
    view = SimpleNamespace(action=action, kwargs={"pk": pk} if pk else {})
    perm = NotifyGroupPermission(view_action=action)
    return perm, perm.instance_ids_getter(request, view)


class TestNotifyGroupPermission:
    @pytest.mark.parametrize("data", [{"bk_biz_id": 0}, {}])
    def test_create_platform_group_requires_global_manage(self, data):
        perm, instance_ids = _getter("create", data=data)
        assert perm.actions == [ActionEnum.GLOBAL_MANAGE]
        assert instance_ids == []

    def test_create_biz_group(self):
        perm, instance_ids = _getter("create", data={"bk_biz_id": 3})
        assert perm.actions == [ActionEnum.NOTIFY_GROUP_MANAGE]
        assert perm.resource_meta == ResourceEnum.BUSINESS
        assert instance_ids == [3]

    @pytest.mark.parametrize("action", ["update", "partial_update", "destroy"])
    def test_modify_platform_group_requires_global_manage(self, notice_groups, action):
        perm, instance_ids = _getter(action, pk=notice_groups[0].id)
        assert perm.actions == [ActionEnum.GLOBAL_MANAGE]
        assert instance_ids == []

    @pytest.mark.parametrize("action", ["update", "partial_update", "destroy"])
    def test_modify_biz_group(self, notice_groups, action):
        perm, instance_ids = _getter(action, pk=notice_groups[3].id)
        assert perm.actions == [ActionEnum.NOTIFY_GROUP_MANAGE]
        assert instance_ids == [3]

    def test_not_found(self):
        with pytest.raises(Http404):
            _getter("destroy", pk=0)

    def test_platform_group_checked_by_iam(self, notice_groups):
        request = Request(factory.delete("/"), parser_context={"kwargs": {}})
        request.user = SimpleNamespace(username="normal_user", is_superuser=False)
        view = SimpleNamespace(
            action="destroy", kwargs={"pk": notice_groups[0].id}, lookup_url_kwarg=None, lookup_field="pk"
        )
        with patch("backend.iam_app.handlers.drf_perm.base.Permission") as permission, patch(
            "backend.iam_app.handlers.drf_perm.base.env.BK_IAM_SKIP", False
        ), patch.object(NotifyGroupPermission, "add_audit_event"):
            NotifyGroupPermission(view_action="destroy").has_permission(request, view)
        permission.return_value.is_allowed.assert_called_once_with(
            action=ActionEnum.GLOBAL_MANAGE, resources=[], is_raise_exception=True
        )
