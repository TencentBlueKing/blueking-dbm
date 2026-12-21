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
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from backend.configuration.constants import DBType
from backend.db_meta.enums.comm import TagType
from backend.db_meta.models import Tag
from backend.db_services.mysql.toolbox.views import TdbctlUpgradeViewSet
from backend.db_services.risk_memo.models.risk_memo import RiskMemo, RiskMemoFollowUp
from backend.db_services.risk_memo.viewsets.risk_memo import RiskMemoViewSet
from backend.db_services.risk_memo.viewsets.risk_memo_follow_up import RiskMemoFollowUpViewSet
from backend.db_services.tag.views import TagViewSet
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.dataclass.resources import ResourceEnum
from backend.iam_app.handlers.drf_perm.base import ResourceActionPermission
from backend.iam_app.handlers.drf_perm.risk_memo import RiskFollowUpPermission, RiskMemoPermission
from backend.iam_app.handlers.drf_perm.tag import TagPermission

pytestmark = pytest.mark.django_db

factory = APIRequestFactory()


def _make_request(method="post", data=None, username="normal_user"):
    req_factory = getattr(factory, method.lower())
    wsgi_req = req_factory("/", data or {}, format="json")
    request = Request(wsgi_req, parsers=[JSONParser()], parser_context={"kwargs": {}})
    request.user = SimpleNamespace(username=username, is_superuser=False)
    return request


class TestTagPermission:
    @pytest.fixture
    def tags(self):
        global_tag = Tag.objects.create(bk_biz_id=0, key="env", value="global", type=TagType.CLUSTER.value)
        biz_tag = Tag.objects.create(bk_biz_id=3, key="env", value="prod", type=TagType.CLUSTER.value)
        return {0: global_tag, 3: biz_tag}

    def test_viewset_returns_fresh_permission_instances(self):
        view = TagViewSet()
        p1 = view.get_default_permission_class()[0]
        p2 = view.get_default_permission_class()[0]
        assert isinstance(p1, TagPermission)
        assert p1 is not p2

    @pytest.mark.parametrize("action", ["create", "batch_create", "batch_delete"])
    def test_collection_actions_biz_and_global(self, action):
        perm = TagPermission()
        biz_req = _make_request("post", {"bk_biz_id": 3})
        view = SimpleNamespace(action=action, kwargs={})
        assert perm.instance_ids_getter(biz_req, view) == [3]
        assert perm.actions == [ActionEnum.RESOURCE_TAG_MANAGE]
        assert perm.resource_meta == ResourceEnum.BUSINESS

        # 复用同一实例校验全局标签时，resource_meta 必须重置为 None，不能残留 BUSINESS
        global_req = _make_request("post", {"bk_biz_id": 0})
        assert perm.instance_ids_getter(global_req, view) == []
        assert perm.actions == [ActionEnum.GLOBAL_RESOURCE_TAG_MANAGE]
        assert perm.resource_meta is None

    def test_global_tag_checked_by_iam_without_empty_resource_bypass(self):
        perm = TagPermission()
        view = SimpleNamespace(action="batch_create", kwargs={}, lookup_url_kwarg=None, lookup_field="pk")
        perm.instance_ids_getter(_make_request("post", {"bk_biz_id": 3}), view)
        assert perm.resource_meta == ResourceEnum.BUSINESS

        global_req = _make_request("post", {"bk_biz_id": 0})
        with patch("backend.iam_app.handlers.drf_perm.base.Permission") as permission, patch(
            "backend.iam_app.handlers.drf_perm.base.env.BK_IAM_SKIP", False
        ), patch.object(TagPermission, "add_audit_event"):
            perm.has_permission(global_req, view)
        permission.return_value.is_allowed.assert_called_once_with(
            action=ActionEnum.GLOBAL_RESOURCE_TAG_MANAGE, resources=[], is_raise_exception=True
        )

    @pytest.mark.parametrize("action", ["retrieve", "update", "partial_update", "destroy"])
    def test_object_actions_resolve_biz_from_db(self, tags, action):
        perm = TagPermission()
        req = _make_request("patch", {})
        biz_view = SimpleNamespace(action=action, kwargs={"pk": tags[3].id})
        assert perm.instance_ids_getter(req, biz_view) == [3]
        assert perm.actions == [ActionEnum.RESOURCE_TAG_MANAGE]
        assert perm.resource_meta == ResourceEnum.BUSINESS

        global_view = SimpleNamespace(action=action, kwargs={"pk": tags[0].id})
        assert perm.instance_ids_getter(req, global_view) == []
        assert perm.actions == [ActionEnum.GLOBAL_RESOURCE_TAG_MANAGE]
        assert perm.resource_meta is None

    @pytest.mark.parametrize("action", ["update", "partial_update"])
    def test_object_update_rejects_spoofed_bk_biz_id(self, tags, action):
        req = _make_request("patch", {"bk_biz_id": 3, "value": "hijacked"})
        view = SimpleNamespace(action=action, kwargs={"pk": tags[0].id})
        with pytest.raises(PermissionDenied):
            TagPermission().instance_ids_getter(req, view)

        same_req = _make_request("patch", {"bk_biz_id": 0, "value": "ok"})
        perm = TagPermission()
        assert perm.instance_ids_getter(same_req, view) == []
        assert perm.actions == [ActionEnum.GLOBAL_RESOURCE_TAG_MANAGE]
        assert perm.resource_meta is None

    def test_object_action_missing_tag_raises_404(self):
        with pytest.raises(Http404):
            TagPermission().instance_ids_getter(
                _make_request("delete", {}), SimpleNamespace(action="destroy", kwargs={"pk": 999999})
            )


class TestRiskMemoAndFollowUpPermission:
    @pytest.fixture
    def risk_and_follow_up(self):
        risk = RiskMemo.objects.create(name="disk full", bk_biz_id=7, db_type=DBType.MySQL.value)
        follow_up = RiskMemoFollowUp.objects.create(risk=risk, content="handling")
        return risk, follow_up

    def test_follow_up_viewset_disables_get_and_uses_fresh_permission(self):
        assert "get" not in RiskMemoFollowUpViewSet.http_method_names
        view = RiskMemoFollowUpViewSet()
        p1 = view.get_default_permission_class()[0]
        p2 = view.get_default_permission_class()[0]
        assert isinstance(p1, RiskFollowUpPermission)
        assert p1 is not p2

    def test_risk_memo_viewset_returns_fresh_permissions(self):
        view = RiskMemoViewSet()
        m1 = view.get_action_permission_map()
        m2 = view.get_action_permission_map()
        assert m1[("list",)][0] is not m2[("list",)][0]
        assert (
            m1[("retrieve", "update", "create", "update_risk_status")][0]
            is not m2[("retrieve", "update", "create", "update_risk_status")][0]
        )

    def test_follow_up_create_and_modify(self, risk_and_follow_up):
        risk, follow_up = risk_and_follow_up
        req = _make_request("post", {"risk": risk.id, "content": "next"})
        assert RiskFollowUpPermission().instance_ids_getter(req, SimpleNamespace(action="create", kwargs={})) == [7]

        for action in ["update", "partial_update", "destroy"]:
            perm = RiskFollowUpPermission()
            view = SimpleNamespace(action=action, kwargs={"pk": follow_up.id})
            assert perm.instance_ids_getter(_make_request("put", {}), view) == [7]
            assert perm.actions == [ActionEnum.RISK_MEMO_MANAGE]
            assert perm.resource_meta == ResourceEnum.BUSINESS

    def test_follow_up_missing_object_raises_404(self):
        with pytest.raises(Http404):
            RiskFollowUpPermission().instance_ids_getter(
                _make_request("post", {"risk": 999999}), SimpleNamespace(action="create", kwargs={})
            )
        with pytest.raises(Http404):
            RiskFollowUpPermission().instance_ids_getter(
                _make_request("delete", {}), SimpleNamespace(action="destroy", kwargs={"pk": 999999})
            )

    @pytest.mark.parametrize("action", ["list", "retrieve", "unknown"])
    def test_follow_up_unsupported_action_denied(self, action):
        with pytest.raises(PermissionDenied):
            RiskFollowUpPermission().instance_ids_getter(
                _make_request("get", {}), SimpleNamespace(action=action, kwargs={})
            )

    def test_risk_memo_permission_actions(self, risk_and_follow_up):
        risk, _ = risk_and_follow_up
        perm = RiskMemoPermission()
        assert perm.instance_ids_getter(
            _make_request("post", {"bk_biz_id": 7}), SimpleNamespace(action="create", kwargs={})
        ) == [7]
        assert perm.actions == [ActionEnum.RISK_MEMO_CREATE]

        for action, expected_action in [
            ("retrieve", ActionEnum.DB_MANAGE),
            ("update", ActionEnum.RISK_MEMO_MANAGE),
            ("update_risk_status", ActionEnum.RISK_MEMO_MANAGE),
        ]:
            p = RiskMemoPermission()
            assert p.instance_ids_getter(
                _make_request("get", {}), SimpleNamespace(action=action, kwargs={"pk": risk.id})
            ) == [7]
            assert p.actions == [expected_action]

    def test_risk_memo_create_missing_biz_id_and_missing_object(self):
        with pytest.raises(ValidationError):
            RiskMemoPermission().instance_ids_getter(
                _make_request("post", {}), SimpleNamespace(action="create", kwargs={})
            )
        with pytest.raises(Http404):
            RiskMemoPermission().instance_ids_getter(
                _make_request("get", {}), SimpleNamespace(action="retrieve", kwargs={"pk": 999999})
            )
        with pytest.raises(PermissionDenied):
            RiskMemoPermission().instance_ids_getter(
                _make_request("delete", {}), SimpleNamespace(action="destroy", kwargs={"pk": 1})
            )


class TestTdbctlUpgradeViewSetPermission:
    def test_requires_global_manage_permission(self):
        view = TdbctlUpgradeViewSet()
        perms = view.get_default_permission_class()
        assert len(perms) == 1
        assert isinstance(perms[0], ResourceActionPermission)
        assert perms[0].actions == [ActionEnum.GLOBAL_MANAGE]
        assert perms[0].resource_meta is None

        request = _make_request("post", {})
        view.action = "progress"
        with patch("backend.iam_app.handlers.drf_perm.base.Permission") as permission, patch(
            "backend.iam_app.handlers.drf_perm.base.env.BK_IAM_SKIP", False
        ), patch.object(ResourceActionPermission, "add_audit_event"):
            perms[0].has_permission(request, view)
        permission.return_value.is_allowed.assert_called_once_with(
            action=ActionEnum.GLOBAL_MANAGE, resources=[], is_raise_exception=True
        )
