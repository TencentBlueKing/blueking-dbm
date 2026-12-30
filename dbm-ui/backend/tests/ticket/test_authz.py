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
from blueapps.account.models import User
from rest_framework.exceptions import PermissionDenied

from backend.configuration.constants import DBType
from backend.configuration.models import DBAdministrator
from backend.db_services.taskflow.exceptions import OperateNodeException
from backend.flow.consts import StateType
from backend.flow.models import FlowTree
from backend.ticket.authz import (
    TaskFlowAction,
    TicketCapability,
    assert_retry_flow,
    assert_taskflow_action,
    assert_ticket_capability,
    assert_todo_action,
    get_allowed_capabilities,
    is_platform_admin,
)
from backend.ticket.constants import FlowType, TicketFlowStatus, TicketStatus, TicketType, TodoStatus, TodoType
from backend.ticket.exceptions import TicketActionForbiddenException, TicketActionStatusException
from backend.ticket.models import Flow, Ticket, Todo
from backend.ticket.todos import TodoActionType

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def mock_flow_signal():
    """断开 Flow post_save 信号，避免建流程时联动修改单据状态/触发外部调用"""
    from django.db.models.signals import post_save

    from backend.ticket.signals import update_ticket_status

    post_save.disconnect(update_ticket_status, sender=Flow)
    yield
    post_save.connect(update_ticket_status, sender=Flow)


@pytest.fixture
def dba1(test_ticket_bk_biz_id):
    DBAdministrator.objects.update_or_create(
        bk_biz_id=test_ticket_bk_biz_id,
        db_type=DBType.MySQL.value,
        defaults={"users": ["dba1"]},
    )
    return "dba1"


def _make_ticket(bk_biz_id, ticket_id, status, creator="creator", helpers=None):
    return Ticket.objects.create(
        id=ticket_id,
        bk_biz_id=bk_biz_id,
        ticket_type=TicketType.MYSQL_HA_APPLY,
        status=status,
        creator=creator,
        updater=creator,
        remark="test authz",
        details={"nodes": {}},
        config={"helpers": helpers or []},
        group=DBType.MySQL.value,
    )


def _add_itsm_todo(ticket, approvers=("approver1", "approver2")):
    flow = Flow.objects.create(
        ticket=ticket,
        flow_type=FlowType.BK_ITSM.value,
        flow_alias="单据审批",
        details={"fields": [{"key": "approver", "value": ",".join(approvers)}]},
        status=TicketFlowStatus.RUNNING.value,
    )
    todo = Todo.objects.create(
        ticket=ticket,
        flow=flow,
        type=TodoType.ITSM,
        status=TodoStatus.TODO,
        context={"flow_id": flow.id, "ticket_id": ticket.id},
    )
    return flow, todo


def _add_todo(ticket, flow_type, todo_type):
    flow = Flow.objects.create(
        ticket=ticket, flow_type=flow_type, flow_alias="测试流程", status=TicketFlowStatus.RUNNING.value
    )
    todo = Todo.objects.create(
        ticket=ticket,
        flow=flow,
        type=todo_type,
        status=TodoStatus.TODO,
        context={"flow_id": flow.id, "ticket_id": ticket.id},
    )
    return flow, todo


def _has_capability(ticket, username, capability, todo=None):
    try:
        assert_ticket_capability(ticket, username, capability, todo=todo)
        return True
    except (TicketActionForbiddenException, TicketActionStatusException):
        return False


class TestPlatformAdmin:
    def test_only_admin_account_is_platform_admin(self):
        User.objects.create(username="admin", is_superuser=True)
        User.objects.create(username="super_x", is_superuser=True)

        assert is_platform_admin("admin") is True
        assert is_platform_admin("super_x") is False
        assert is_platform_admin("") is False


class TestApproveTicket:
    """待审批：通过/拒绝/代为修改 = 当前节点审批人、DBA、平台管理员；撤销 = 提单人"""

    def test_roles(self, test_ticket_bk_biz_id, dba1):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2401, TicketStatus.APPROVE, helpers=["helper1"])
        _, todo = _add_itsm_todo(ticket, approvers=("dba1", "approver2"))

        # 审批人 / DBA / 平台管理员：通过、拒绝、代为修改
        for username in ("dba1", "approver2", "admin"):
            assert _has_capability(ticket, username, TicketCapability.APPROVE_TICKET, todo=todo)
            assert _has_capability(ticket, username, TicketCapability.REFUSE_TICKET, todo=todo)
            assert _has_capability(ticket, username, TicketCapability.MODIFY_ON_BEHALF, todo=todo)

        # 提单人：仅撤销与重新编辑
        assert _has_capability(ticket, "creator", TicketCapability.REVOKE_TICKET, todo=todo)
        assert _has_capability(ticket, "creator", TicketCapability.RE_EDIT_TICKET, todo=todo)
        assert not _has_capability(ticket, "creator", TicketCapability.APPROVE_TICKET, todo=todo)

        # 平台管理员不再允许撤单与重新编辑
        assert not _has_capability(ticket, "admin", TicketCapability.REVOKE_TICKET, todo=todo)
        assert not _has_capability(ticket, "admin", TicketCapability.RE_EDIT_TICKET, todo=todo)

        # 无关用户（含普通超管）无任何权限
        User.objects.create(username="super_x", is_superuser=True)
        for username in ("helper1", "super_x", "normal"):
            for capability in (
                TicketCapability.APPROVE_TICKET,
                TicketCapability.REFUSE_TICKET,
                TicketCapability.MODIFY_ON_BEHALF,
                TicketCapability.REVOKE_TICKET,
            ):
                assert not _has_capability(ticket, username, capability, todo=todo)

    def test_itsm_action_translation(self, test_ticket_bk_biz_id, dba1):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2402, TicketStatus.APPROVE)
        _, todo = _add_itsm_todo(ticket, approvers=("dba1", "approver2"))

        # 提单人终止=撤单，审批人终止=拒单
        assert_todo_action(todo, "creator", TodoActionType.TERMINATE)
        assert_todo_action(todo, "dba1", TodoActionType.TERMINATE)
        assert_todo_action(todo, "dba1", TodoActionType.APPROVE)
        assert_todo_action(todo, "admin", TodoActionType.APPROVE)
        with pytest.raises(TicketActionForbiddenException):
            assert_todo_action(todo, "normal", TodoActionType.APPROVE)
        with pytest.raises(TicketActionForbiddenException):
            assert_todo_action(todo, "creator", TodoActionType.APPROVE)


class TestConfirmPending:
    """待确认修改：确认修改/重新编辑/终止单据 = 提单人（平台管理员不再放行）"""

    def test_roles(self, test_ticket_bk_biz_id):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2403, TicketStatus.CONFIRM_PENDING, helpers=["helper1"])
        _, todo = _add_todo(ticket, FlowType.CONFIRM_MODIFY, TodoType.CONFIRM_MODIFY)

        for capability in (
            TicketCapability.CONFIRM_MODIFY,
            TicketCapability.RE_EDIT_TICKET,
            TicketCapability.TERMINATE_TICKET,
        ):
            assert _has_capability(ticket, "creator", capability, todo=todo)
            for username in ("helper1", "dba1", "admin", "normal"):
                assert not _has_capability(ticket, username, capability, todo=todo)


class TestTodo:
    """待执行：确认执行/终止单据 = 提单人、协助人；重新编辑 = 提单人"""

    def test_roles(self, test_ticket_bk_biz_id):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2404, TicketStatus.TODO, helpers=["helper1"])
        _, todo = _add_todo(ticket, FlowType.PAUSE, TodoType.APPROVE)

        for username in ("creator", "helper1"):
            assert _has_capability(ticket, username, TicketCapability.CONFIRM_EXECUTE, todo=todo)
            assert _has_capability(ticket, username, TicketCapability.TERMINATE_TICKET, todo=todo)
        assert _has_capability(ticket, "creator", TicketCapability.RE_EDIT_TICKET, todo=todo)
        assert not _has_capability(ticket, "helper1", TicketCapability.RE_EDIT_TICKET, todo=todo)

        for username in ("dba1", "admin", "normal"):
            for capability in (
                TicketCapability.CONFIRM_EXECUTE,
                TicketCapability.TERMINATE_TICKET,
                TicketCapability.RE_EDIT_TICKET,
            ):
                assert not _has_capability(ticket, username, capability, todo=todo)

    def test_snapshot_helpers_override_current_config(self, test_ticket_bk_biz_id):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2405, TicketStatus.TODO, helpers=["old_helper"])
        _, todo = _add_todo(ticket, FlowType.PAUSE, TodoType.APPROVE)
        ticket.config["helpers"] = ["new_helper"]
        ticket.save(update_fields=["config"])

        assert _has_capability(ticket, "old_helper", TicketCapability.CONFIRM_EXECUTE, todo=todo)
        assert not _has_capability(ticket, "new_helper", TicketCapability.CONFIRM_EXECUTE, todo=todo)


class TestTimer:
    """定时中：立即执行/修改时间/终止单据 = 提单人、协助人"""

    def test_roles(self, test_ticket_bk_biz_id):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2406, TicketStatus.TIMER, helpers=["helper1"])
        _, todo = _add_todo(ticket, FlowType.TIMER, TodoType.TIMER)

        for username in ("creator", "helper1"):
            for capability in (
                TicketCapability.FIRE_TIMER,
                TicketCapability.MODIFY_TIMER,
                TicketCapability.TERMINATE_TICKET,
            ):
                assert _has_capability(ticket, username, capability, todo=todo)
        for username in ("dba1", "admin", "normal"):
            for capability in (
                TicketCapability.FIRE_TIMER,
                TicketCapability.MODIFY_TIMER,
                TicketCapability.TERMINATE_TICKET,
            ):
                assert not _has_capability(ticket, username, capability, todo=todo)

    def test_timer_action_translation(self, test_ticket_bk_biz_id):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2407, TicketStatus.TIMER, helpers=["helper1"])
        _, todo = _add_todo(ticket, FlowType.TIMER, TodoType.TIMER)

        assert_todo_action(todo, "helper1", TodoActionType.SKIP)
        assert_todo_action(todo, "helper1", TodoActionType.CHANGE)
        with pytest.raises(TicketActionForbiddenException):
            assert_todo_action(todo, "dba1", TodoActionType.SKIP)


class TestResourceReplenish:
    """待补货：重试/调整申请/终止单据 = 提单人、DBA、协助人"""

    def test_roles(self, test_ticket_bk_biz_id, dba1):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2408, TicketStatus.RESOURCE_REPLENISH, helpers=["helper1"])
        _, todo = _add_todo(ticket, FlowType.RESOURCE_APPLY, TodoType.RESOURCE_REPLENISH)

        for username in ("creator", "dba1", "helper1"):
            for capability in (
                TicketCapability.RETRY_REPLENISH,
                TicketCapability.ADJUST_APPLY,
                TicketCapability.TERMINATE_TICKET,
            ):
                assert _has_capability(ticket, username, capability, todo=todo)
        for username in ("admin", "normal"):
            for capability in (
                TicketCapability.RETRY_REPLENISH,
                TicketCapability.ADJUST_APPLY,
                TicketCapability.TERMINATE_TICKET,
            ):
                assert not _has_capability(ticket, username, capability, todo=todo)

    def test_dba_snapshot_override_current_config(self, test_ticket_bk_biz_id, dba1):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2409, TicketStatus.RESOURCE_REPLENISH, helpers=["helper1"])
        _, todo = _add_todo(ticket, FlowType.RESOURCE_APPLY, TodoType.RESOURCE_REPLENISH)
        DBAdministrator.objects.update_or_create(
            bk_biz_id=test_ticket_bk_biz_id,
            db_type=DBType.MySQL.value,
            defaults={"users": ["dba2"]},
        )

        assert _has_capability(ticket, "dba1", TicketCapability.RETRY_REPLENISH, todo=todo)
        assert not _has_capability(ticket, "dba2", TicketCapability.RETRY_REPLENISH, todo=todo)


class TestFailed:
    """已失败：任务创建失败重试/终止单据 = 提单人、DBA、协助人；任务执行失败单据层仅终止"""

    def test_retry_create_flow(self, test_ticket_bk_biz_id, dba1):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2410, TicketStatus.FAILED, helpers=["helper1"])

        for username in ("creator", "dba1", "helper1"):
            assert _has_capability(ticket, username, TicketCapability.RETRY_CREATE_FLOW)
            assert _has_capability(ticket, username, TicketCapability.TERMINATE_TICKET)
        for username in ("admin", "normal"):
            assert not _has_capability(ticket, username, TicketCapability.RETRY_CREATE_FLOW)
            assert not _has_capability(ticket, username, TicketCapability.TERMINATE_TICKET)

    def test_inner_failed_only_supports_terminate(self, test_ticket_bk_biz_id, dba1):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2411, TicketStatus.FAILED, helpers=["helper1"])
        _, todo = _add_todo(ticket, FlowType.INNER_FLOW, TodoType.INNER_FAILED)

        assert_todo_action(todo, "creator", TodoActionType.TERMINATE)
        assert_todo_action(todo, "helper1", TodoActionType.TERMINATE)
        with pytest.raises(TicketActionForbiddenException):
            assert_todo_action(todo, "creator", TodoActionType.APPROVE)
        with pytest.raises(TicketActionForbiddenException):
            assert_todo_action(todo, "admin", TodoActionType.TERMINATE)


class TestRunningTask:
    """执行中：终止任务/确认继续/终止单据 = 提单人、DBA、协助人"""

    def test_roles(self, test_ticket_bk_biz_id, dba1):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2412, TicketStatus.RUNNING, helpers=["helper1"])
        _, todo = _add_todo(ticket, FlowType.INNER_FLOW, TodoType.INNER_APPROVE)

        for username in ("creator", "dba1", "helper1"):
            assert _has_capability(ticket, username, TicketCapability.TERMINATE_TASK, todo=todo)
            assert _has_capability(ticket, username, TicketCapability.CONTINUE_TASK, todo=todo)
            assert _has_capability(ticket, username, TicketCapability.TERMINATE_TICKET, todo=todo)
            assert_todo_action(todo, username, TodoActionType.APPROVE)
            assert_todo_action(todo, username, TodoActionType.TERMINATE)
        for username in ("admin", "normal"):
            assert not _has_capability(ticket, username, TicketCapability.TERMINATE_TASK, todo=todo)
            assert not _has_capability(ticket, username, TicketCapability.CONTINUE_TASK, todo=todo)


class TestRetryFlow:
    def test_retry_create_failed_flow(self, test_ticket_bk_biz_id, dba1):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2413, TicketStatus.FAILED)
        flow = Flow.objects.create(
            ticket=ticket, flow_type=FlowType.INNER_FLOW, flow_alias="执行", status=TicketFlowStatus.FAILED.value
        )

        assert_retry_flow(ticket, "creator", flow)
        assert_retry_flow(ticket, "dba1", flow)
        with pytest.raises(TicketActionForbiddenException):
            assert_retry_flow(ticket, "admin", flow)
        with pytest.raises(TicketActionForbiddenException):
            assert_retry_flow(ticket, "normal", flow)

    def test_retry_flow_status_and_tree_check(self, test_ticket_bk_biz_id):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2414, TicketStatus.FAILED)
        succeeded_flow = Flow.objects.create(
            ticket=ticket, flow_type=FlowType.INNER_FLOW, flow_alias="执行", status=TicketFlowStatus.SUCCEEDED.value
        )
        with pytest.raises(TicketActionStatusException):
            assert_retry_flow(ticket, "creator", succeeded_flow)

        running_flow = Flow.objects.create(
            ticket=ticket,
            flow_type=FlowType.INNER_FLOW,
            flow_alias="执行",
            flow_obj_id="root_retry_flow",
            status=TicketFlowStatus.FAILED.value,
        )
        FlowTree.objects.create(
            root_id="root_retry_flow",
            bk_biz_id=test_ticket_bk_biz_id,
            ticket_type=TicketType.MYSQL_HA_APPLY.value,
            status=StateType.FAILED.value,
        )
        with pytest.raises(TicketActionForbiddenException):
            assert_retry_flow(ticket, "creator", running_flow)

        # SaaS 侧失败（err_code 0/2）与海磊资源不足（4）即使已有流程树，仍允许单据层重试
        for err_code in (0, 2, 4):
            flow_with_err = Flow.objects.create(
                ticket=ticket,
                flow_type=FlowType.INNER_FLOW,
                flow_alias="执行",
                flow_obj_id="root_retry_flow",
                status=TicketFlowStatus.FAILED.value,
                err_code=err_code,
            )
            assert_retry_flow(ticket, "creator", flow_with_err)

        with pytest.raises(TicketActionStatusException):
            assert_retry_flow(ticket, "creator", None)


class TestTaskflowAction:
    @staticmethod
    def _bind_flow(ticket, root_id, flow_type=FlowType.INNER_FLOW):
        return Flow.objects.create(
            ticket=ticket,
            flow_type=flow_type,
            flow_alias="执行",
            flow_obj_id=root_id,
            status=TicketFlowStatus.RUNNING.value,
        )

    def test_terminate_task(self, test_ticket_bk_biz_id, dba1):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2415, TicketStatus.RUNNING, helpers=["helper1"])
        self._bind_flow(ticket, "root_terminate")

        for username in ("creator", "dba1", "helper1"):
            assert_taskflow_action("root_terminate", username, TaskFlowAction.TERMINATE_TASK)
        for username in ("admin", "normal"):
            with pytest.raises(PermissionDenied):
                assert_taskflow_action("root_terminate", username, TaskFlowAction.TERMINATE_TASK)

    def test_force_operations_only_admin(self, test_ticket_bk_biz_id):
        with pytest.raises(PermissionDenied):
            assert_taskflow_action("root_force", "creator", TaskFlowAction.FORCE_FAIL_NODE)
        with pytest.raises(PermissionDenied):
            assert_taskflow_action("root_force", "creator", TaskFlowAction.RETRY_NODE, is_force=True)

        # 平台管理员（admin）可执行强制操作
        assert_taskflow_action("root_force", "admin", TaskFlowAction.FORCE_FAIL_NODE)
        assert_taskflow_action("root_force", "admin", TaskFlowAction.RETRY_NODE, is_force=True)

    def test_standalone_flow_only_admin(self, test_ticket_bk_biz_id):
        with pytest.raises(PermissionDenied):
            assert_taskflow_action("root_standalone", "creator", TaskFlowAction.TERMINATE_TASK)
        assert_taskflow_action("root_standalone", "admin", TaskFlowAction.TERMINATE_TASK)

    @patch("backend.db_services.taskflow.handlers.TaskFlowHandler.get_specific_node_ids", return_value=["node_failed"])
    def test_flow_tree_linked_ticket_without_flow(self, mock_failed_nodes, test_ticket_bk_biz_id, dba1):
        """无 Flow 记录的前置任务（如 SQL 模拟执行）通过 FlowTree.uid 关联单据鉴权"""
        ticket = _make_ticket(test_ticket_bk_biz_id, 2420, TicketStatus.FAILED, helpers=["helper1"])
        FlowTree.objects.create(
            root_id="root_semantic",
            uid=str(ticket.id),
            bk_biz_id=test_ticket_bk_biz_id,
            ticket_type=TicketType.MYSQL_SEMANTIC_CHECK.value,
            status=StateType.FAILED.value,
        )
        for username in ("creator", "dba1", "helper1"):
            assert_taskflow_action("root_semantic", username, TaskFlowAction.RETRY_NODE, node_id="node_failed")
        for username in ("normal", "admin"):
            with pytest.raises(PermissionDenied):
                assert_taskflow_action("root_semantic", username, TaskFlowAction.RETRY_NODE, node_id="node_failed")

    @patch("backend.db_services.taskflow.handlers.TaskFlowHandler.get_specific_node_ids", return_value=["node_failed"])
    def test_retry_and_skip_failed_node(self, mock_failed_nodes, test_ticket_bk_biz_id, dba1):
        ticket = _make_ticket(test_ticket_bk_biz_id, 2416, TicketStatus.FAILED, helpers=["helper1"])
        self._bind_flow(ticket, "root_failed")
        FlowTree.objects.create(
            root_id="root_failed",
            bk_biz_id=test_ticket_bk_biz_id,
            ticket_type=TicketType.MYSQL_HA_APPLY.value,
            status=StateType.FAILED.value,
        )

        for action in (TaskFlowAction.RETRY_NODE, TaskFlowAction.SKIP_NODE):
            assert_taskflow_action("root_failed", "creator", action, node_id="node_failed")
            assert_taskflow_action("root_failed", "helper1", action, node_id="node_failed")
            with pytest.raises(OperateNodeException):
                assert_taskflow_action("root_failed", "creator", action, node_id="node_running")
            with pytest.raises(PermissionDenied):
                assert_taskflow_action("root_failed", "admin", action, node_id="node_failed")
            with pytest.raises(PermissionDenied):
                assert_taskflow_action("root_failed", "normal", action, node_id="node_failed")


class TestAllowedActions:
    def test_allowed_actions_match_rules(self, test_ticket_bk_biz_id, dba1):
        approve_ticket = _make_ticket(test_ticket_bk_biz_id, 2417, TicketStatus.APPROVE)
        _, itsm_todo = _add_itsm_todo(approve_ticket, approvers=("dba1", "approver2"))

        admin_actions = get_allowed_capabilities(approve_ticket, "admin", todo=itsm_todo)
        assert set(admin_actions) == {
            TicketCapability.APPROVE_TICKET.value,
            TicketCapability.REFUSE_TICKET.value,
            TicketCapability.MODIFY_ON_BEHALF.value,
        }

        todo_ticket = _make_ticket(test_ticket_bk_biz_id, 2418, TicketStatus.TODO, helpers=["helper1"])
        _, pause_todo = _add_todo(todo_ticket, FlowType.PAUSE, TodoType.APPROVE)
        assert set(get_allowed_capabilities(todo_ticket, "creator", todo=pause_todo)) == {
            TicketCapability.CONFIRM_EXECUTE.value,
            TicketCapability.TERMINATE_TICKET.value,
            TicketCapability.RE_EDIT_TICKET.value,
        }
        assert set(get_allowed_capabilities(todo_ticket, "helper1", todo=pause_todo)) == {
            TicketCapability.CONFIRM_EXECUTE.value,
            TicketCapability.TERMINATE_TICKET.value,
        }
        assert get_allowed_capabilities(todo_ticket, "admin", todo=pause_todo) == []
