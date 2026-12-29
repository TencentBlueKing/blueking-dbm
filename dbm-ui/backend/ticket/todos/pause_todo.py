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
from dataclasses import dataclass

from django.db import transaction
from django.utils.translation import gettext as _

from backend.db_meta.models.sqlserver_dts import DtsStatus, SqlserverDtsInfo
from backend.db_services.redis.hot_key_analysis.models import RedisHotKeyRecord
from backend.flow.consts import StateType
from backend.ticket import todos
from backend.ticket.authz import assert_todo_action
from backend.ticket.constants import (
    TODO_RUNNING_STATUS,
    FlowType,
    TicketFlowStatus,
    TicketModifyType,
    TicketType,
    TodoType,
)
from backend.ticket.exceptions import TodoDuplicateProcessException
from backend.ticket.flow_manager.inner import InnerFlow
from backend.ticket.flow_manager.manager import TicketFlowManager
from backend.ticket.models import Ticket, TicketSnapshot
from backend.ticket.todos import BaseTodoContext, TodoActionType


@dataclass
class PauseTodoContext(BaseTodoContext):
    pass


@dataclass
class ResourceReplenishTodoContext(BaseTodoContext):
    user: str
    administrators: list


@todos.TodoActorFactory.register(TodoType.APPROVE)
class PauseTodo(todos.TodoActor):
    """来自主流程的待办"""

    def update_context(self, params):
        # 屏蔽基类在锁外的备注写入，改为在 _process 锁内刷新 context 后通过 super().update_context 补做，
        # 避免用旧 context 覆盖并发改单写入的 next_flow
        pass

    def _process(self, username, action, params):
        """确认/终止"""
        # 与改单共用单据行锁，锁内重读待办与流程并复核状态/权限，避免并发覆盖改单结果
        with transaction.atomic():
            ticket = Ticket.objects.select_for_update().get(id=self.todo.ticket_id)
            self.todo.refresh_from_db(fields=["status", "operators", "helpers", "context"])
            self.todo.flow.refresh_from_db(fields=["status", "context"])
            if self.todo.status not in TODO_RUNNING_STATUS:
                raise TodoDuplicateProcessException(_("当前代办操作已经处理，不能重复处理！"))

            # 复核处理人权限：免审批改单可能已同步移除了旧协助人，按锁内最新状态与待办快照校验
            assert_todo_action(self.todo, username, action, ticket=ticket)

            if action == TodoActionType.TERMINATE:
                super().update_context(params)
                self.todo.set_terminated(username, action)

                # 如果是数据迁移单据，更改迁移记录状态信息
                if ticket.ticket_type in [TicketType.SQLSERVER_INCR_MIGRATE, TicketType.SQLSERVER_FULL_MIGRATE]:
                    SqlserverDtsInfo.objects.filter(ticket_id=ticket.id).update(status=DtsStatus.Terminated.value)

                # 处理redis专属热key分析记录状态
                if ticket.ticket_type == TicketType.REDIS_HOT_KEY_ANALYSIS:
                    RedisHotKeyRecord.objects.filter(ticket_id=ticket.id).update(status=StateType.REVOKED)
                return

            # 仅对发生过重新编辑的单据强校验内容版本，避免未改过单的存量调用方(如外部 OpenAPI)因不带版本号被拦截
            if self.todo.flow.flow_type == FlowType.PAUSE.value:
                from backend.ticket.modify import TicketModifyHandler

                if TicketSnapshot.objects.filter(ticket_id=ticket.id, mode=TicketModifyType.RE_EDIT).exists():
                    TicketModifyHandler.check_content_version(ticket, (params or {}).get("version"))

            super().update_context(params)
            self.todo.set_success(username, action)

            # 无未完成待办时先把暂停节点落为成功，使并发的待执行重新编辑因找不到 RUNNING 的 PAUSE 而失败
            if not ticket.todo_of_ticket.exist_unfinished():
                self.todo.flow.update_status(TicketFlowStatus.SUCCEEDED)
                transaction.on_commit(lambda: TicketFlowManager(ticket=ticket).run_next_flow())


@todos.TodoActorFactory.register(TodoType.RESOURCE_REPLENISH)
class ResourceReplenishTodo(todos.TodoActor):
    """资源池补货的代办"""

    def _process(self, username, action, params):
        """确认/终止"""
        # 终止单据
        if action == TodoActionType.TERMINATE:
            self.todo.set_terminated(username, action)
            return

        # 尝试重新申请资源，申请成功则关闭todo单
        resource_apply_flow = TicketFlowManager(ticket=self.todo.ticket).get_ticket_flow_cls(self.todo.flow.flow_type)(
            self.todo.flow
        )
        resource_apply_flow.retry()

        # 注意这里需要刷新flow字段
        self.todo.refresh_from_db(fields=["flow"])
        if self.todo.flow.status == TicketFlowStatus.SUCCEEDED:
            self.todo.set_success(username, action)


@todos.TodoActorFactory.register(TodoType.INNER_FAILED)
class FailedTodo(todos.TodoActor):
    """来自主流程-失败后待确认"""

    def _process(self, username, action, params):
        # 任务执行失败的单据层仅允许终止单据；重试/跳过请在任务历史（taskflow）中操作
        InnerFlow(self.todo.flow).revoke(username, (params or {}).get("remark", ""))
        self.todo.set_terminated(username, action)
