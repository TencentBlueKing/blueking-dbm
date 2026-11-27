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
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory, force_authenticate

from backend.dbm_aiagent.agent.services.log_analysis.views import AILogAnalysisViewSet
from backend.flow.models import FlowNode
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.dataclass.resources import ResourceEnum
from backend.iam_app.handlers.drf_perm.base import IAMPermission

pytestmark = pytest.mark.django_db

factory = APIRequestFactory()
VIEW_PATH = "backend.dbm_aiagent.agent.services.log_analysis.views"


@pytest.fixture
def iam():
    """resource 直接以实例 ID 代替，便于断言鉴权对象"""
    with patch("backend.iam_app.handlers.drf_perm.base.Permission") as permission, patch(
        "backend.iam_app.handlers.drf_perm.base.env.BK_IAM_SKIP", False
    ), patch.object(IAMPermission, "add_audit_event"), patch.object(
        ResourceEnum.TICKET, "batch_create_instances", side_effect=lambda ids: ids
    ), patch.object(
        ResourceEnum.TASKFLOW, "batch_create_instances", side_effect=lambda ids: ids
    ):
        yield permission.return_value.is_allowed


@pytest.fixture
def flow_node():
    FlowNode.objects.bulk_create(
        [FlowNode(uid="1", root_id="root_a", node_id="node_a", status="FAILED", version_id="v1")]
    )


def _call(user, action, data):
    request = factory.post(f"/apis/ai/agent/log/{action}/", data, format="json")
    force_authenticate(request, user=user)
    initkwargs = getattr(AILogAnalysisViewSet, action).kwargs
    return AILogAnalysisViewSet.as_view({"post": action}, **initkwargs)(request)


def _deny(*args, **kwargs):
    raise PermissionDenied()


class TestTicketLogAnalysisPermission:
    @pytest.mark.parametrize("action", ["get_flow_log_analysis", "get_resource_lack_log_analysis"])
    def test_check_ticket_view(self, bk_admin, iam, action):
        with patch(f"{VIEW_PATH}.DBResourceApi.resource_lack_analysis", return_value={"markdown_text": "ok"}), patch(
            f"{VIEW_PATH}.TicketFlowAILog.objects.get"
        ):
            response = _call(bk_admin, action, {"ticket_id": 10, "flow_id": "f1"})
        assert response.status_code == 200
        iam.assert_called_once_with(action=ActionEnum.TICKET_VIEW, resources=[10], is_raise_exception=True)

    def test_flow_log_denied(self, bk_admin, iam):
        iam.side_effect = _deny
        with patch(f"{VIEW_PATH}.TicketFlowAILog.objects.get") as get_log:
            _call(bk_admin, "get_flow_log_analysis", {"ticket_id": 10, "flow_id": "f1"})
        get_log.assert_not_called()

    def test_resource_lack_denied(self, bk_admin, iam):
        iam.side_effect = _deny
        with patch(f"{VIEW_PATH}.DBResourceApi.resource_lack_analysis") as lack_analysis:
            _call(bk_admin, "get_resource_lack_log_analysis", {"ticket_id": 10})
        lack_analysis.assert_not_called()


class TestNodeLogAnalysisPermission:
    def test_check_flow_detail_of_node_root(self, bk_admin, iam, flow_node):
        with patch(f"{VIEW_PATH}.TaskFlowHandler") as handler, patch(
            f"{VIEW_PATH}.AgentHandler.ask_agent_with_command", return_value=Response("ok")
        ) as ask_agent:
            handler.return_value.get_version_logs.return_value = []
            _call(bk_admin, "get_node_log_analysis", {"node_id": "node_a", "command": "log_analysis"})
        iam.assert_called_once_with(action=ActionEnum.FLOW_DETAIL, resources=["root_a"], is_raise_exception=True)
        ask_agent.assert_called_once()

    def test_denied_not_ask_agent(self, bk_admin, iam, flow_node):
        iam.side_effect = _deny
        with patch(f"{VIEW_PATH}.TaskFlowHandler") as handler, patch(
            f"{VIEW_PATH}.AgentHandler.ask_agent_with_command"
        ) as ask_agent:
            _call(bk_admin, "get_node_log_analysis", {"node_id": "node_a", "command": "log_analysis"})
        handler.assert_not_called()
        ask_agent.assert_not_called()

    def test_node_not_exist(self, bk_admin, iam):
        with patch(f"{VIEW_PATH}.AgentHandler.ask_agent_with_command") as ask_agent:
            response = _call(bk_admin, "get_node_log_analysis", {"node_id": "not_exist", "command": "log_analysis"})
        iam.assert_not_called()
        ask_agent.assert_not_called()
        assert response.data == "节点不存在"
