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
from unittest.mock import MagicMock, patch

import pytest
from django.db.models.signals import post_save

from backend.ticket.builders import TicketFlowBuilder
from backend.ticket.constants import (
    FlowContext,
    FlowType,
    TicketFlowStatus,
    TicketModifyType,
    TicketStatus,
    TicketType,
    TodoStatus,
    TodoType,
)
from backend.ticket.exceptions import (
    TicketContentChangedException,
    TicketContentVersionMissingException,
    TicketModifyForbiddenException,
    TicketModifyNotSupportedException,
    TodoDuplicateProcessException,
    TodoWrongOperatorException,
)
from backend.ticket.models import Flow, Ticket, TicketSnapshot, Todo
from backend.ticket.modify import TicketModifyHandler
from backend.ticket.todos import TodoActionType, TodoActorFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def mock_flow_signal():
    """断开 Flow post_save 信号，避免重建流程时 update_ticket_status 触发 ITSM 接口调用"""
    from backend.ticket.signals import update_ticket_status

    post_save.disconnect(update_ticket_status, sender=Flow)
    yield
    post_save.connect(update_ticket_status, sender=Flow)


class ConfigurableFlowBuilder(TicketFlowBuilder):
    """按需返回流程配置的 builder，用于验证改单按最新配置重建后续流程"""

    def __init__(self, ticket, *, need_itsm=True, need_manual_confirm=True, need_timer=False):
        super().__init__(ticket)
        self._need_itsm = need_itsm
        self._need_manual_confirm = need_manual_confirm
        self._need_timer = need_timer

    @property
    def need_itsm(self):
        return self._need_itsm

    @property
    def need_manual_confirm(self):
        return self._need_manual_confirm

    @property
    def need_timer(self):
        return self._need_timer

    def build_itsm_flow(self):
        if not self.need_itsm:
            return None
        return Flow(ticket=self.ticket, flow_type=FlowType.BK_ITSM.value, details={}, flow_alias="单据审批")

    def build_flows_after_resource(self):
        return [Flow(ticket=self.ticket, flow_type=FlowType.INNER_FLOW.value, details={}, flow_alias="执行")]


def _create_todo_ticket(bk_biz_id, ticket_id, helpers=("old_helper",)):
    """待执行单据：运行中的 PAUSE 节点 + APPROVE 待办(协助人取自 ticket.config.helpers)"""
    ticket = Ticket.objects.create(
        id=ticket_id,
        bk_biz_id=bk_biz_id,
        ticket_type=TicketType.MYSQL_HA_APPLY,
        status=TicketStatus.TODO,
        creator="creator",
        updater="creator",
        remark="test re edit from todo",
        details={"nodes": {}},
        config={"helpers": list(helpers)},
        group=TicketType.MYSQL_HA_APPLY.value,
    )
    pause_flow = Flow.objects.create(
        ticket=ticket,
        flow_type=FlowType.PAUSE.value,
        flow_alias="人工确认",
        details={"operators": []},
        status=TicketFlowStatus.RUNNING,
    )
    todo = Todo.objects.create(
        name="确认执行",
        flow=pause_flow,
        ticket=ticket,
        type=TodoType.APPROVE,
        status=TodoStatus.TODO,
        context={},
    )
    return ticket, pause_flow, todo


def test_re_edit_from_todo_syncs_pause_todo_helpers(test_ticket_bk_biz_id):
    """免审批重新编辑更新 config.helpers 时，运行中 PAUSE 待办的协助人同步刷新"""
    ticket, pause_flow, todo = _create_todo_ticket(test_ticket_bk_biz_id, 2301)
    assert todo.helpers == ["old_helper"]

    builder = ConfigurableFlowBuilder(ticket, need_itsm=False)
    with patch("backend.ticket.modify.BuilderFactory.create_builder", return_value=builder):
        TicketModifyHandler._re_edit_from_todo(
            ticket,
            "creator",
            details={"nodes": {}},
            change_details=[],
            ticket_remark="",
            remark="edit",
            change_count=1,
            config={"helpers": ["new_helper"]},
        )

    todo.refresh_from_db()
    assert todo.helpers == ["new_helper"]
    assert "new_helper" in todo.operators + todo.helpers
    assert "old_helper" not in todo.operators + todo.helpers

    # 被移除的旧协助人不再拥有确认执行权限
    with pytest.raises(TodoWrongOperatorException):
        TodoActorFactory.actor(todo).process("old_helper", TodoActionType.APPROVE, {"version": 1})


@pytest.mark.parametrize(
    "need_manual_confirm, need_timer, expected_tail_types",
    [
        (False, False, [FlowType.BK_ITSM, FlowType.INNER_FLOW]),
        (True, True, [FlowType.BK_ITSM, FlowType.TIMER, FlowType.PAUSE, FlowType.INNER_FLOW]),
    ],
)
def test_re_edit_from_todo_rebuilds_tail_with_latest_builder_config(
    test_ticket_bk_biz_id,
    need_manual_confirm,
    need_timer,
    expected_tail_types,
):
    """需审批重新编辑按最新 builder 配置生成后续流程，且流程流转延后到事务提交后"""
    ticket, pause_flow, todo = _create_todo_ticket(test_ticket_bk_biz_id, 2302)

    builder = ConfigurableFlowBuilder(
        ticket, need_itsm=True, need_manual_confirm=need_manual_confirm, need_timer=need_timer
    )
    callbacks = []
    with patch("backend.ticket.modify.BuilderFactory.create_builder", return_value=builder), patch(
        "backend.ticket.modify.TicketFlowManager"
    ) as mock_manager_cls, patch("backend.ticket.modify.transaction.on_commit", side_effect=callbacks.append):
        TicketModifyHandler._re_edit_from_todo(
            ticket,
            "creator",
            details={"nodes": {}},
            change_details=[],
            ticket_remark="",
            remark="edit",
            change_count=1,
        )
        # 事务提交前不启动外部审批流程
        mock_manager_cls.return_value.run_next_flow.assert_not_called()

        assert len(callbacks) == 1
        callbacks[0]()
        mock_manager_cls.return_value.run_next_flow.assert_called_once()

    ordered = ticket.ordered_flows()
    assert [flow.flow_type for flow in ordered] == [FlowType.PAUSE.value, *[t.value for t in expected_tail_types]]
    assert ordered[0].id == pause_flow.id
    assert ordered[0].status == TicketFlowStatus.SKIPPED
    assert all(flow.status == TicketFlowStatus.PENDING for flow in ordered[1:])
    mock_manager_cls.return_value.run_next_flow.assert_called_once()


def test_re_edit_from_todo_rejects_post_pause(test_ticket_bk_biz_id):
    """PAUSE 前已有任务/资源节点执行完成（后置 PAUSE）时禁止重新编辑，避免重跑已完成步骤"""
    ticket, pause_flow, todo = _create_todo_ticket(test_ticket_bk_biz_id, 2303)
    Flow.objects.create(
        ticket=ticket,
        flow_type=FlowType.INNER_FLOW.value,
        flow_alias="已完成任务",
        status=TicketFlowStatus.SUCCEEDED,
        context={FlowContext.NEXT_FLOW.value: pause_flow.id},
    )
    snapshot_count = TicketSnapshot.objects.count()

    with pytest.raises(TicketModifyForbiddenException):
        TicketModifyHandler._re_edit_from_todo(
            ticket,
            "creator",
            details={"nodes": {}},
            change_details=[],
            ticket_remark="",
            remark="edit",
            change_count=1,
        )

    assert TicketSnapshot.objects.count() == snapshot_count


@pytest.mark.parametrize(
    "ticket_type, rejected",
    [
        (TicketType.MYSQL_IMPORT_SQLFILE, True),
        (TicketType.MYSQL_DUMP_DATA, True),
        (TicketType.MYSQL_DELETE_CLEAR_DB, False),
    ],
)
def test_re_edit_from_todo_checks_builder_flow_contract(test_ticket_bk_biz_id, ticket_type, rejected):
    """重写 init_ticket_flows 的非标流程拒绝重建；明确兼容类放行"""
    ticket, pause_flow, todo = _create_todo_ticket(test_ticket_bk_biz_id, 2304)
    ticket.ticket_type = ticket_type
    ticket.group = ticket_type.value
    ticket.save(update_fields=["ticket_type", "group"])

    builder = ConfigurableFlowBuilder(ticket, need_itsm=False)
    with patch("backend.ticket.modify.BuilderFactory.create_builder", return_value=builder):
        if rejected:
            with pytest.raises(TicketModifyNotSupportedException):
                TicketModifyHandler._re_edit_from_todo(
                    ticket,
                    "creator",
                    details={"nodes": {}},
                    change_details=[],
                    ticket_remark="",
                    remark="edit",
                    change_count=1,
                )
        else:
            TicketModifyHandler._re_edit_from_todo(
                ticket,
                "creator",
                details={"nodes": {}},
                change_details=[],
                ticket_remark="",
                remark="edit",
                change_count=1,
            )


def test_other_modify_modes_check_builder_flow_contract(test_ticket_bk_biz_id):
    """代为修改、待审批/待确认修改阶段重新编辑同样受流程契约校验保护"""
    ticket, pause_flow, todo = _create_todo_ticket(test_ticket_bk_biz_id, 2305)
    ticket.ticket_type = TicketType.MYSQL_DUMP_DATA
    ticket.group = TicketType.MYSQL_DUMP_DATA.value
    ticket.status = TicketStatus.APPROVE
    ticket.save(update_fields=["ticket_type", "group", "status"])
    itsm_flow = Flow.objects.create(ticket=ticket, flow_type=FlowType.BK_ITSM.value, status=TicketFlowStatus.RUNNING)

    with patch("backend.ticket.modify.TicketModifyHandler._check_dba_approver", return_value=True), patch(
        "backend.ticket.modify.User"
    ) as mock_user:
        mock_user.objects.filter.return_value.first.return_value = MagicMock(is_superuser=True)
        with pytest.raises(TicketModifyNotSupportedException):
            TicketModifyHandler.on_behalf_modify(
                ticket,
                "operator",
                details={"nodes": {}},
                change_details=[],
                ticket_remark="",
                remark="edit",
                change_count=1,
            )

    with pytest.raises(TicketModifyNotSupportedException):
        TicketModifyHandler._re_edit_from_approve(
            ticket,
            "creator",
            details={"nodes": {}},
            change_details=[],
            ticket_remark="",
            remark="edit",
            change_count=1,
        )

    itsm_flow.status = TicketFlowStatus.SUCCEEDED
    itsm_flow.save(update_fields=["status", "context", "update_at"])
    Flow.objects.create(ticket=ticket, flow_type=FlowType.CONFIRM_MODIFY.value, status=TicketFlowStatus.RUNNING)
    with pytest.raises(TicketModifyNotSupportedException):
        TicketModifyHandler._re_edit_from_confirm(
            ticket,
            "creator",
            details={"nodes": {}},
            change_details=[],
            ticket_remark="",
            remark="edit",
            change_count=1,
        )


def test_pause_todo_version_check(test_ticket_bk_biz_id):
    """存在 RE_EDIT 快照时确认执行强校验版本：缺版本/旧版本拦截，正确版本放行且不覆写 flow.context"""
    ticket, pause_flow, todo = _create_todo_ticket(test_ticket_bk_biz_id, 2306)
    TicketSnapshot.objects.create(ticket_id=ticket.id, mode=TicketModifyType.RE_EDIT)
    pause_flow.context = {FlowContext.NEXT_FLOW.value: 9999}
    pause_flow.save(update_fields=["context"])

    with pytest.raises(TicketContentVersionMissingException):
        TodoActorFactory.actor(todo).process("creator", TodoActionType.APPROVE, None)
    with pytest.raises(TicketContentChangedException):
        TodoActorFactory.actor(todo).process("creator", TodoActionType.APPROVE, {"version": 0})

    with patch("backend.ticket.todos.pause_todo.TicketFlowManager"), patch(
        "backend.ticket.todos.pause_todo.transaction.on_commit"
    ):
        TodoActorFactory.actor(todo).process("creator", TodoActionType.APPROVE, {"version": 1})

    todo.refresh_from_db()
    pause_flow.refresh_from_db()
    assert todo.status == TodoStatus.DONE_SUCCESS
    # 无备注的确认请求不应把旧 context 写回，抹掉改单写入的 next_flow
    assert pause_flow.context == {FlowContext.NEXT_FLOW.value: 9999}


def test_pause_todo_without_re_edit_snapshot_skips_version_check(test_ticket_bk_biz_id):
    """无 RE_EDIT 快照的存量单据确认执行不要求版本号，保持兼容"""
    ticket, pause_flow, todo = _create_todo_ticket(test_ticket_bk_biz_id, 2307)

    with patch("backend.ticket.todos.pause_todo.TicketFlowManager"), patch(
        "backend.ticket.todos.pause_todo.transaction.on_commit"
    ):
        TodoActorFactory.actor(todo).process("creator", TodoActionType.APPROVE, None)

    todo.refresh_from_db()
    assert todo.status == TodoStatus.DONE_SUCCESS


def test_pause_todo_terminate_rejects_stale_todo_after_need_approval_re_edit(test_ticket_bk_biz_id):
    """需审批改单已关闭旧待办/冻结节点后，旧请求不能再终止单据或覆写节点状态"""
    ticket, pause_flow, todo = _create_todo_ticket(test_ticket_bk_biz_id, 2308)
    actor = TodoActorFactory.actor(todo)

    # 模拟并发需审批改单已提交：旧待办被关闭、旧 PAUSE 被冻结
    Todo.objects.filter(id=todo.id).update(status=TodoStatus.DONE_SUCCESS)
    Flow.objects.filter(id=pause_flow.id).update(status=TicketFlowStatus.SKIPPED)

    with patch("backend.ticket.todos.User.objects.get", return_value=MagicMock(is_superuser=False)):
        with pytest.raises(TodoDuplicateProcessException):
            actor.process("creator", TodoActionType.TERMINATE, {})

    pause_flow.refresh_from_db()
    ticket.refresh_from_db()
    assert pause_flow.status == TicketFlowStatus.SKIPPED
    assert ticket.status == TicketStatus.TODO


def test_pause_todo_terminate_rechecks_helpers_in_lock(test_ticket_bk_biz_id):
    """被免审批改单移除的旧协助人即使通过锁外前置校验，也不能终止单据"""
    ticket, pause_flow, todo = _create_todo_ticket(test_ticket_bk_biz_id, 2309)
    actor = TodoActorFactory.actor(todo)

    Todo.objects.filter(id=todo.id).update(helpers=["new_helper"])
    with patch("backend.ticket.todos.User.objects.get", return_value=MagicMock(is_superuser=False)), patch(
        "backend.ticket.todos.pause_todo.User.objects.get", return_value=MagicMock(is_superuser=False)
    ):
        with pytest.raises(TodoWrongOperatorException):
            actor.process("old_helper", TodoActionType.TERMINATE, {})

    pause_flow.refresh_from_db()
    assert pause_flow.status == TicketFlowStatus.RUNNING


def test_pause_todo_terminate_allows_superuser_still(test_ticket_bk_biz_id):
    """TERMINATE 的锁内权限复核保留超管例外"""
    ticket, pause_flow, todo = _create_todo_ticket(test_ticket_bk_biz_id, 2310)

    with patch("backend.ticket.todos.User.objects.get", return_value=MagicMock(is_superuser=True)), patch(
        "backend.ticket.todos.pause_todo.User.objects.get", return_value=MagicMock(is_superuser=True)
    ):
        TodoActorFactory.actor(todo).process("superadmin", TodoActionType.TERMINATE, {})

    todo.refresh_from_db()
    pause_flow.refresh_from_db()
    assert todo.status == TodoStatus.DONE_FAILED
    assert pause_flow.status == TicketFlowStatus.TERMINATED
