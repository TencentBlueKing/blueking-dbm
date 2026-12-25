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
from django.db.models.signals import post_save

from backend.ticket.builders import TicketFlowBuilder
from backend.ticket.constants import FlowType, TicketFlowStatus, TicketStatus, TicketType, TodoStatus, TodoType
from backend.ticket.exceptions import TodoWrongOperatorException
from backend.ticket.models import Flow, Ticket, Todo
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
