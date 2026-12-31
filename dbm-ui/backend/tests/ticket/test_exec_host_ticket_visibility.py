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
from django.conf import settings
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.test import APIClient

from backend.configuration.constants import PLAT_BIZ_ID
from backend.db_services.plugin.ticket.views import TicketApiGwViewSet
from backend.tests.mock_data.iam_app.permission import PermissionMock
from backend.ticket.constants import ADMIN_ONLY_TICKET_TYPES, TicketStatus, TicketType
from backend.ticket.handler import TicketHandler
from backend.ticket.models import Ticket, TicketFlowsConfig
from backend.ticket.views import TicketViewSet

pytestmark = pytest.mark.django_db

client = APIClient()

ADMIN_ONLY_ERROR = "仅允许通过 Admin 创建"


@pytest.fixture(autouse=True)
def set_empty_middleware():
    with patch.object(settings, "MIDDLEWARE", []):
        yield


@pytest.fixture(autouse=True)
def authenticate_admin():
    user, _ = get_user_model().objects.get_or_create(
        username="admin", defaults={"is_superuser": True, "is_staff": True}
    )
    client.force_authenticate(user=user)
    yield
    client.force_authenticate(user=None)


@pytest.fixture(autouse=True)
def disable_ticket_permissions(monkeypatch):
    monkeypatch.setattr(TicketViewSet, "permission_classes", [AllowAny])
    monkeypatch.setattr(TicketViewSet, "get_permissions", lambda self: [])
    monkeypatch.setattr(TicketApiGwViewSet, "permission_classes", [AllowAny])
    monkeypatch.setattr(TicketApiGwViewSet, "get_permissions", lambda self: [])
    monkeypatch.setattr("backend.iam_app.handlers.permission.Permission", PermissionMock)


def _create_ticket(ticket_type, bk_biz_id, creator="admin"):
    return Ticket.objects.create(
        bk_biz_id=bk_biz_id,
        ticket_type=ticket_type,
        status=TicketStatus.PENDING,
        creator=creator,
        updater=creator,
        remark="visibility test",
        details={},
        group="common" if ticket_type in ADMIN_ONLY_TICKET_TYPES else "mysql",
    )


def _ticket_type_keys(payload):
    return {item["key"] for item in payload}


def _grouped_ticket_types(payload):
    values = set()
    for group in payload:
        for child in group.get("children") or []:
            values.add(child["value"])
    return values


class TestExecHostTicketAdminOnly:
    def test_flow_types_shows_exec_host_tickets(self):
        apply_resp = client.get("/apis/tickets/flow_types/", {"is_apply": True})
        assert apply_resp.status_code == status.HTTP_200_OK
        apply_keys = _ticket_type_keys(apply_resp.json()["data"])
        assert TicketType.EXEC_HOST_APPLY in apply_keys
        assert TicketType.MYSQL_SINGLE_APPLY in apply_keys

        all_resp = client.get("/apis/tickets/flow_types/", {"is_apply": False})
        assert all_resp.status_code == status.HTTP_200_OK
        all_keys = _ticket_type_keys(all_resp.json()["data"])
        assert TicketType.EXEC_HOST_APPLY in all_keys
        assert TicketType.EXEC_HOST_DESTROY in all_keys

    def test_ticket_group_types_shows_exec_host_tickets(self):
        apply_resp = client.get("/apis/tickets/ticket_group_types/", {"is_apply": True})
        assert apply_resp.status_code == status.HTTP_200_OK
        apply_values = _grouped_ticket_types(apply_resp.json()["data"])
        assert TicketType.EXEC_HOST_APPLY in apply_values
        assert TicketType.MYSQL_SINGLE_APPLY in apply_values

        all_resp = client.get("/apis/tickets/ticket_group_types/", {"is_apply": False})
        assert all_resp.status_code == status.HTTP_200_OK
        all_values = _grouped_ticket_types(all_resp.json()["data"])
        assert TicketType.EXEC_HOST_APPLY in all_values
        assert TicketType.EXEC_HOST_DESTROY in all_values

    def test_query_ticket_flow_describe_shows_exec_host_configs(self):
        TicketHandler.ticket_flow_config_init()
        assert TicketFlowsConfig.objects.filter(bk_biz_id=PLAT_BIZ_ID, ticket_type=TicketType.EXEC_HOST_APPLY).exists()
        assert TicketFlowsConfig.objects.filter(
            bk_biz_id=PLAT_BIZ_ID, ticket_type=TicketType.EXEC_HOST_DESTROY
        ).exists()

        describe = TicketHandler.query_ticket_flows_describe(bk_biz_id=PLAT_BIZ_ID, db_type="common")
        describe_types = {item["ticket_type"] for item in describe}
        assert TicketType.EXEC_HOST_APPLY in describe_types
        assert TicketType.EXEC_HOST_DESTROY in describe_types
        assert TicketType.RESOURCE_IMPORT in describe_types

        response = client.get(
            "/apis/tickets/query_ticket_flow_describe/",
            {"db_type": "mysql", "bk_biz_id": PLAT_BIZ_ID, "ticket_types": TicketType.MYSQL_SINGLE_APPLY},
        )
        assert response.status_code == status.HTTP_200_OK

    def test_list_and_count_show_exec_host_tickets(self, test_ticket_bk_biz_id):
        visible = _create_ticket(TicketType.MYSQL_SINGLE_APPLY, test_ticket_bk_biz_id)
        apply_ticket = _create_ticket(TicketType.EXEC_HOST_APPLY, test_ticket_bk_biz_id)
        destroy_ticket = _create_ticket(TicketType.EXEC_HOST_DESTROY, test_ticket_bk_biz_id)

        list_resp = client.get("/apis/tickets/", {"limit": 100, "offset": 0})
        assert list_resp.status_code == status.HTTP_200_OK
        listed_ids = {item["id"] for item in list_resp.json()["data"]["results"]}
        listed_types = {item["ticket_type"] for item in list_resp.json()["data"]["results"]}
        assert visible.id in listed_ids
        assert apply_ticket.id in listed_ids
        assert destroy_ticket.id in listed_ids
        assert TicketType.EXEC_HOST_APPLY in listed_types
        assert TicketType.EXEC_HOST_DESTROY in listed_types

        filtered_resp = client.get("/apis/tickets/", {"ticket_type": TicketType.EXEC_HOST_APPLY, "limit": 100})
        assert filtered_resp.status_code == status.HTTP_200_OK
        filtered_ids = {item["id"] for item in filtered_resp.json()["data"]["results"]}
        assert apply_ticket.id in filtered_ids

        count_before = Ticket.objects.filter(creator="admin").count()
        extra_apply = _create_ticket(TicketType.EXEC_HOST_APPLY, test_ticket_bk_biz_id)
        count_after = client.get("/apis/tickets/get_tickets_count/").json()["data"]["MY_APPROVE"]
        assert extra_apply.id
        assert count_after == count_before + 1
        assert count_after == Ticket.objects.filter(creator="admin").count()

        retrieve_resp = client.get(f"/apis/tickets/{apply_ticket.id}/")
        assert retrieve_resp.status_code == status.HTTP_200_OK
        assert retrieve_resp.json()["data"]["id"] == apply_ticket.id
        assert retrieve_resp.json()["data"]["ticket_type"] == TicketType.EXEC_HOST_APPLY

    @pytest.mark.parametrize("ticket_type", [TicketType.EXEC_HOST_APPLY, TicketType.EXEC_HOST_DESTROY])
    def test_external_create_apis_reject_exec_host_tickets(self, ticket_type, test_ticket_bk_biz_id):
        payload = {
            "bk_biz_id": test_ticket_bk_biz_id,
            "ticket_type": ticket_type,
            "remark": "external create",
            "details": {},
        }
        create_resp = client.post("/apis/tickets/", payload, format="json")
        assert not create_resp.json()["result"]
        assert ADMIN_ONLY_ERROR in create_resp.json()["message"]

        batch_resp = client.post("/apis/tickets/batch_create_ticket/", {"tickets": [payload]}, format="json")
        assert not batch_resp.json()["result"]
        assert ADMIN_ONLY_ERROR in batch_resp.json()["message"]

        sensitive_resp = client.post("/apis/tickets/create_sensitive_ticket/", payload, format="json")
        assert not sensitive_resp.json()["result"]
        assert ADMIN_ONLY_ERROR in sensitive_resp.json()["message"]

        openapi_resp = client.post("/apis/plugin/ticket/", payload, format="json")
        assert not openapi_resp.json()["result"]
        assert ADMIN_ONLY_ERROR in openapi_resp.json()["message"]

        assert Ticket.objects.filter(ticket_type=ticket_type).count() == 0

    def test_admin_create_ticket_succeeds(self, test_ticket_bk_biz_id):
        TicketHandler.ticket_flow_config_init()
        ticket = Ticket.create_ticket(
            ticket_type=TicketType.EXEC_HOST_APPLY,
            creator="admin",
            bk_biz_id=test_ticket_bk_biz_id,
            remark="admin create",
            details={
                "bk_cloud_id": 0,
                "resource_spec": {"exechost": {"spec_id": 1, "count": 1}},
                "max_slots": 4,
            },
            auto_execute=False,
        )
        assert ticket.ticket_type == TicketType.EXEC_HOST_APPLY

        retrieve_resp = client.get(f"/apis/tickets/{ticket.id}/")
        assert retrieve_resp.status_code == status.HTTP_200_OK
        assert retrieve_resp.json()["data"]["ticket_type"] == TicketType.EXEC_HOST_APPLY

        list_resp = client.get("/apis/tickets/", {"limit": 100, "offset": 0})
        listed_ids = {item["id"] for item in list_resp.json()["data"]["results"]}
        assert ticket.id in listed_ids
