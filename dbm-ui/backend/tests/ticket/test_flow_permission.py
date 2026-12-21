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
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from django.conf import settings
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from backend.flow.models import FlowTree
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.dataclass.resources import ResourceEnum
from backend.iam_app.exceptions import PermissionDeniedError
from backend.iam_app.handlers.drf_perm.base import IAMPermission
from backend.iam_app.handlers.drf_perm.taskflow import TicketFlowPermission
from backend.tests.conftest import mock_bk_user
from backend.ticket.constants import FlowType, TicketFlowStatus, TicketStatus, TicketType
from backend.ticket.flow_manager.manager import TicketFlowManager
from backend.ticket.handler import TicketHandler
from backend.ticket.models import Flow, Ticket
from backend.ticket.views import TicketViewSet

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def skip_flow_status_signal():
    """创建 Flow 时不触发单据状态联动，避免测试数据触发真实流程状态计算"""
    with patch.object(TicketFlowManager, "update_ticket_status"):
        yield


@contextmanager
def patched_iam():
    with (
        patch("backend.iam_app.handlers.drf_perm.base.Permission") as permission,
        patch.object(IAMPermission, "add_audit_event"),
        patch("backend.iam_app.handlers.drf_perm.base.env.BK_IAM_SKIP", False),
    ):
        yield permission.return_value.is_allowed


def make_ticket(bk_biz_id=2):
    return Ticket.objects.create(
        bk_biz_id=bk_biz_id,
        ticket_type=TicketType.MYSQL_SINGLE_APPLY,
        status=TicketStatus.RUNNING,
        creator="creator",
        updater="creator",
        remark="test ticket",
        details={},
        group=TicketType.MYSQL_SINGLE_APPLY.value,
    )


def make_flow(ticket, flow_type, flow_obj_id=""):
    return Flow.objects.create(
        ticket=ticket,
        flow_type=flow_type,
        flow_obj_id=flow_obj_id,
        status=TicketFlowStatus.RUNNING,
    )


def make_flow_tree(ticket, root_id):
    return FlowTree.objects.create(
        root_id=root_id,
        bk_biz_id=ticket.bk_biz_id,
        db_type="mysql",
        ticket_type=ticket.ticket_type,
        created_by=ticket.creator,
    )


def make_request(data, username="tester"):
    return SimpleNamespace(
        method="POST",
        data=data,
        query_params={},
        parser_context={"kwargs": {}},
        path="/apis/tickets/1/retry_flow/",
        user=SimpleNamespace(username=username, is_superuser=False),
        COOKIES={},
    )


def make_view(ticket, action="retry_flow"):
    return SimpleNamespace(kwargs={"pk": str(ticket.id)}, action=action, lookup_field="pk", lookup_url_kwarg="pk")


class TestTicketFlowPermission:
    def test_checks_flow_detail_with_flow_obj_id(self):
        ticket = make_ticket()
        flow = make_flow(ticket, FlowType.INNER_FLOW.value, "root_id_001")
        make_flow_tree(ticket, "root_id_001")

        with patched_iam() as iam:
            assert TicketFlowPermission([ActionEnum.FLOW_DETAIL], ResourceEnum.TASKFLOW).has_permission(
                make_request({"flow_id": flow.id}), make_view(ticket)
            )

        call_kwargs = iam.call_args.kwargs
        assert call_kwargs["action"] == ActionEnum.FLOW_DETAIL
        resource = call_kwargs["resources"][0]
        assert resource.type == ResourceEnum.TASKFLOW.id
        assert str(resource.id) == "root_id_001"

    def test_denied_without_flow_detail(self):
        ticket = make_ticket()
        flow = make_flow(ticket, FlowType.INNER_FLOW.value, "root_id_002")
        make_flow_tree(ticket, "root_id_002")
        denied = PermissionDeniedError(ActionEnum.FLOW_DETAIL.name, {}, "http://apply.url")
        with patched_iam() as iam:
            iam.side_effect = denied
            with pytest.raises(PermissionDeniedError):
                TicketFlowPermission([ActionEnum.FLOW_DETAIL], ResourceEnum.TASKFLOW).has_permission(
                    make_request({"flow_id": flow.id}), make_view(ticket)
                )

    def test_flow_of_other_ticket_denied(self):
        ticket = make_ticket()
        other_ticket = make_ticket(3)
        flow = make_flow(other_ticket, FlowType.INNER_FLOW.value, "root_id_003")

        with patched_iam() as iam:
            with pytest.raises(PermissionDenied):
                TicketFlowPermission([ActionEnum.FLOW_DETAIL], ResourceEnum.TASKFLOW).has_permission(
                    make_request({"flow_id": flow.id}), make_view(ticket)
                )
            iam.assert_not_called()

    @pytest.mark.parametrize("flow_id", [None, "", "abc", 999999])
    def test_invalid_or_missing_flow_id_denied(self, flow_id):
        ticket = make_ticket()
        with patched_iam() as iam:
            with pytest.raises(PermissionDenied):
                TicketFlowPermission([ActionEnum.FLOW_DETAIL], ResourceEnum.TASKFLOW).has_permission(
                    make_request({"flow_id": flow_id}), make_view(ticket)
                )
            iam.assert_not_called()

    def test_flow_without_flow_obj_id_denied(self):
        ticket = make_ticket()
        flow = make_flow(ticket, FlowType.RESOURCE_APPLY.value, "")

        with patched_iam() as iam:
            with pytest.raises(PermissionDenied):
                TicketFlowPermission([ActionEnum.FLOW_DETAIL], ResourceEnum.TASKFLOW).has_permission(
                    make_request({"flow_id": flow.id}), make_view(ticket)
                )
            iam.assert_not_called()


class TestTicketViewSetFlowPermission:
    @pytest.mark.parametrize("action", ["retry_flow", "revoke_flow"])
    def test_retry_and_revoke_use_ticket_flow_permission(self, action):
        view = TicketViewSet()
        view.action = action
        view.request = Mock(data={"flow_id": 1})
        perms = view._get_custom_permissions()
        assert len(perms) == 1
        assert isinstance(perms[0], TicketFlowPermission)
        assert perms[0].actions == [ActionEnum.FLOW_DETAIL]
        assert perms[0].resource_meta == ResourceEnum.TASKFLOW


class TestTicketFlowEndpoints:
    @pytest.fixture(autouse=True)
    def no_middleware(self):
        with patch.object(settings, "MIDDLEWARE", []):
            yield

    @pytest.fixture
    def api_client(self):
        user = mock_bk_user("flow-tester")
        client = APIClient()
        client.force_authenticate(user=user)
        return client, user

    def test_revoke_flow_runs_permission_and_passes_remark(self, api_client):
        ticket = make_ticket()
        flow = make_flow(ticket, FlowType.INNER_FLOW.value, "root_id_100")
        make_flow_tree(ticket, "root_id_100")
        client, user = api_client

        with patched_iam() as iam, patch.object(TicketHandler, "operate_flow") as operate_flow:
            response = client.post(
                f"/apis/tickets/{ticket.id}/revoke_flow/",
                {"flow_id": flow.id, "remark": "test revoke"},
                format="json",
            )

        assert response.status_code == 200
        operate_flow.assert_called_once_with(
            ticket_id=str(ticket.id), flow_id=flow.id, func="revoke", remark="test revoke", operator=user.username
        )
        assert iam.call_args.kwargs["action"] == ActionEnum.FLOW_DETAIL
        assert str(iam.call_args.kwargs["resources"][0].id) == "root_id_100"

    def test_revoke_flow_without_remark_uses_default(self, api_client):
        ticket = make_ticket()
        flow = make_flow(ticket, FlowType.INNER_FLOW.value, "root_id_101")
        make_flow_tree(ticket, "root_id_101")
        client, user = api_client

        with patched_iam(), patch.object(TicketHandler, "operate_flow") as operate_flow:
            response = client.post(
                f"/apis/tickets/{ticket.id}/revoke_flow/",
                {"flow_id": flow.id},
                format="json",
            )

        assert response.status_code == 200
        operate_flow.assert_called_once_with(
            ticket_id=str(ticket.id), flow_id=flow.id, func="revoke", remark="", operator=user.username
        )

    def test_revoke_flow_denied_by_permission(self, api_client):
        ticket = make_ticket()
        flow = make_flow(ticket, FlowType.INNER_FLOW.value, "root_id_102")
        make_flow_tree(ticket, "root_id_102")
        client, _ = api_client
        denied = PermissionDeniedError(ActionEnum.FLOW_DETAIL.name, {}, "http://apply.url")

        with patched_iam() as iam:
            iam.side_effect = denied
            with patch.object(TicketHandler, "operate_flow") as operate_flow:
                response = client.post(
                    f"/apis/tickets/{ticket.id}/revoke_flow/",
                    {"flow_id": flow.id, "remark": "test revoke"},
                    format="json",
                )

        assert not operate_flow.called
        assert response.json()["result"] is False

    def test_retry_flow_uses_flow_detail_and_endpoint_runs(self, api_client):
        ticket = make_ticket()
        flow = make_flow(ticket, FlowType.INNER_FLOW.value, "root_id_901")
        make_flow_tree(ticket, "root_id_901")
        client, _ = api_client

        with patched_iam() as iam, patch.object(TicketHandler, "operate_flow") as operate_flow:
            response = client.post(
                f"/apis/tickets/{ticket.id}/retry_flow/",
                {"flow_id": flow.id},
                format="json",
            )

        assert response.status_code == 200
        operate_flow.assert_called_once_with(ticket_id=str(ticket.id), flow_id=flow.id, func="retry")
        assert iam.call_args.kwargs["action"] == ActionEnum.FLOW_DETAIL
        assert str(iam.call_args.kwargs["resources"][0].id) == "root_id_901"
