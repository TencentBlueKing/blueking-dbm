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

    @property
    def allow_superuser_process(self):
        # 单据未执行前（待审批、待执行时）超管不拥有特权。规避超管误点的风险
        return False

    def _process(self, username, action, params):
        """确认/终止"""
        if action == TodoActionType.TERMINATE:
            self.todo.set_terminated(username, action)

            # 如果是数据迁移单据，更改迁移记录状态信息
            if self.todo.ticket.ticket_type in [TicketType.SQLSERVER_INCR_MIGRATE, TicketType.SQLSERVER_FULL_MIGRATE]:
                SqlserverDtsInfo.objects.filter(ticket_id=self.todo.ticket.id).update(
                    status=DtsStatus.Terminated.value
                )

            # 处理redis专属热key分析记录状态
            if self.todo.ticket.ticket_type == TicketType.REDIS_HOT_KEY_ANALYSIS:
                RedisHotKeyRecord.objects.filter(ticket_id=self.todo.ticket.id).update(status=StateType.REVOKED)
            return

        # 确认执行：与改单共用单据行锁，避免版本校验通过后被并发重新编辑改写内容；
        # 下一流程在事务提交后触发，避免把资源申请等外部调用包进事务
        with transaction.atomic():
            ticket = Ticket.objects.select_for_update().get(id=self.todo.ticket_id)
            # 锁内重读待办状态：并发的需审批改单可能已先拿到锁并关闭了该待办
            self.todo.refresh_from_db(fields=["status"])
            if self.todo.status not in TODO_RUNNING_STATUS:
                raise TodoDuplicateProcessException(_("当前代办操作已经处理，不能重复处理！"))

            # 仅对发生过重新编辑的单据强校验内容版本，避免未改过单的存量调用方(如外部 OpenAPI)因不带版本号被拦截
            if self.todo.flow.flow_type == FlowType.PAUSE.value:
                from backend.ticket.modify import TicketModifyHandler

                if TicketSnapshot.objects.filter(ticket_id=ticket.id, mode=TicketModifyType.RE_EDIT).exists():
                    TicketModifyHandler.check_content_version(ticket, (params or {}).get("version"))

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
        # 终止-仅将todo和单据进行终止，确认-关联flow进行重试
        if action == TodoActionType.TERMINATE:
            InnerFlow(self.todo.flow).revoke(username, params.get("remark"))
            self.todo.set_terminated(username, action)
        else:
            manager = TicketFlowManager(ticket=self.todo.ticket)
            fail_inner_flow = manager.get_ticket_flow_cls(self.todo.flow.flow_type)(self.todo.flow)
            fail_inner_flow.retry()
