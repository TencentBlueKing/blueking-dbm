# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

单据层 / 任务层操作权限统一校验（纯 Python 内校验，不查询 IAM 资源权限）。

- 角色：提单人、主/备/二线 DBA、协助人成员、当前节点审批人、平台管理员（admin）。
- DBA 与协助人优先按进入当前状态时的待办快照核对，无待办上下文时回退当前配置。
- 平台管理员仅保留待审批的通过/拒绝与代为修改，不再拥有其他操作权限。
- 系统内置用户（定时过期清理等内部调用）放行。
"""
import logging
from typing import Dict, FrozenSet, Iterable, List, Optional, Set

from blue_krill.data_types.enum import EnumField, StrStructuredEnum
from django.utils.translation import gettext_lazy as _

from backend.configuration.models import BizSettings, DBAdministrator
from backend.constants import DEFAULT_SYSTEM_USER
from backend.ticket.constants import (
    TODO_RUNNING_STATUS,
    FlowErrCode,
    FlowType,
    TicketFlowStatus,
    TicketStatus,
    TodoType,
)
from backend.ticket.exceptions import TicketActionForbiddenException, TicketActionStatusException

logger = logging.getLogger("root")

PLATFORM_ADMIN_USERNAME = "admin"


class TicketRole(StrStructuredEnum):
    """单据操作角色"""

    PLATFORM_ADMIN = EnumField("PLATFORM_ADMIN", _("平台管理员"))
    CREATOR = EnumField("CREATOR", _("提单人"))
    DBA = EnumField("DBA", _("主/备/二线DBA"))
    HELPER = EnumField("HELPER", _("协助人成员"))
    APPROVER = EnumField("APPROVER", _("当前节点审批人"))


class TicketCapability(StrStructuredEnum):
    """单据层 / 任务层可执行能力（与需求表格逐行对应）"""

    # 2.1 单据层
    APPROVE_TICKET = EnumField("APPROVE_TICKET", _("待审批-通过"))
    REFUSE_TICKET = EnumField("REFUSE_TICKET", _("待审批-拒绝"))
    REVOKE_TICKET = EnumField("REVOKE_TICKET", _("待审批-撤销"))
    MODIFY_ON_BEHALF = EnumField("MODIFY_ON_BEHALF", _("待审批-代为修改"))
    RE_EDIT_TICKET = EnumField("RE_EDIT_TICKET", _("重新编辑"))
    CONFIRM_MODIFY = EnumField("CONFIRM_MODIFY", _("待确认修改-确认修改"))
    CONFIRM_EXECUTE = EnumField("CONFIRM_EXECUTE", _("待执行-确认执行"))
    FIRE_TIMER = EnumField("FIRE_TIMER", _("定时中-立即执行"))
    MODIFY_TIMER = EnumField("MODIFY_TIMER", _("定时中-修改时间"))
    RETRY_REPLENISH = EnumField("RETRY_REPLENISH", _("待补货-重试"))
    ADJUST_APPLY = EnumField("ADJUST_APPLY", _("待补货-调整申请"))
    RETRY_CREATE_FLOW = EnumField("RETRY_CREATE_FLOW", _("已失败-任务创建重试"))
    TERMINATE_TICKET = EnumField("TERMINATE_TICKET", _("终止单据"))
    # 2.2 任务层
    TERMINATE_TASK = EnumField("TERMINATE_TASK", _("终止任务"))
    CONTINUE_TASK = EnumField("CONTINUE_TASK", _("确认继续"))
    SKIP_TASK_NODE = EnumField("SKIP_TASK_NODE", _("跳过任务节点"))
    RETRY_TASK_NODE = EnumField("RETRY_TASK_NODE", _("重试任务节点"))


class TaskFlowAction(StrStructuredEnum):
    """任务历史（taskflow）操作动作"""

    TERMINATE_TASK = EnumField("TERMINATE_TASK", _("终止任务"))
    RETRY_NODE = EnumField("RETRY_NODE", _("重试节点"))
    SKIP_NODE = EnumField("SKIP_NODE", _("跳过节点"))
    FORCE_FAIL_NODE = EnumField("FORCE_FAIL_NODE", _("强制失败节点"))


_CREATOR = frozenset({TicketRole.CREATOR})
_OWNER = frozenset({TicketRole.CREATOR, TicketRole.HELPER})
_DBA_OWNER = frozenset({TicketRole.CREATOR, TicketRole.DBA, TicketRole.HELPER})
_APPROVER = frozenset({TicketRole.APPROVER, TicketRole.DBA})
_ADMIN = frozenset({TicketRole.PLATFORM_ADMIN})

# 能力 -> {单据状态: 允许角色}
# 平台管理员仅保留待审批的通过/拒绝与代为修改，其余操作不放行
CAPABILITY_RULES: Dict[TicketCapability, Dict[str, FrozenSet[TicketRole]]] = {
    # 待审批
    TicketCapability.APPROVE_TICKET: {TicketStatus.APPROVE.value: _APPROVER | _ADMIN},
    TicketCapability.REFUSE_TICKET: {TicketStatus.APPROVE.value: _APPROVER | _ADMIN},
    TicketCapability.REVOKE_TICKET: {TicketStatus.APPROVE.value: _CREATOR},
    TicketCapability.MODIFY_ON_BEHALF: {TicketStatus.APPROVE.value: _APPROVER | _ADMIN},
    # 重新编辑：待审批/待确认修改/待执行均仅提单人
    TicketCapability.RE_EDIT_TICKET: {
        TicketStatus.APPROVE.value: _CREATOR,
        TicketStatus.CONFIRM_PENDING.value: _CREATOR,
        TicketStatus.TODO.value: _CREATOR,
    },
    # 待确认修改
    TicketCapability.CONFIRM_MODIFY: {TicketStatus.CONFIRM_PENDING.value: _CREATOR},
    # 待执行
    TicketCapability.CONFIRM_EXECUTE: {TicketStatus.TODO.value: _OWNER},
    # 定时中
    TicketCapability.FIRE_TIMER: {TicketStatus.TIMER.value: _OWNER},
    TicketCapability.MODIFY_TIMER: {TicketStatus.TIMER.value: _OWNER},
    # 待补货
    TicketCapability.RETRY_REPLENISH: {TicketStatus.RESOURCE_REPLENISH.value: _DBA_OWNER},
    TicketCapability.ADJUST_APPLY: {TicketStatus.RESOURCE_REPLENISH.value: _DBA_OWNER},
    # 已失败（任务创建失败）
    TicketCapability.RETRY_CREATE_FLOW: {TicketStatus.FAILED.value: _DBA_OWNER},
    # 终止单据
    TicketCapability.TERMINATE_TICKET: {
        TicketStatus.CONFIRM_PENDING.value: _CREATOR,
        TicketStatus.TODO.value: _OWNER,
        TicketStatus.TIMER.value: _OWNER,
        TicketStatus.RESOURCE_REPLENISH.value: _DBA_OWNER,
        TicketStatus.FAILED.value: _DBA_OWNER,
        TicketStatus.RUNNING.value: _DBA_OWNER,
    },
    # 2.2 任务层
    TicketCapability.TERMINATE_TASK: {
        TicketStatus.RUNNING.value: _DBA_OWNER,
        TicketStatus.FAILED.value: _DBA_OWNER,
    },
    TicketCapability.CONTINUE_TASK: {TicketStatus.RUNNING.value: _DBA_OWNER},
    TicketCapability.SKIP_TASK_NODE: {TicketStatus.FAILED.value: _DBA_OWNER},
    TicketCapability.RETRY_TASK_NODE: {TicketStatus.FAILED.value: _DBA_OWNER},
}

TASKFLOW_ACTION_CAPABILITY: Dict[TaskFlowAction, TicketCapability] = {
    TaskFlowAction.TERMINATE_TASK: TicketCapability.TERMINATE_TASK,
    TaskFlowAction.RETRY_NODE: TicketCapability.RETRY_TASK_NODE,
    TaskFlowAction.SKIP_NODE: TicketCapability.SKIP_TASK_NODE,
}


def is_platform_admin(username: str) -> bool:
    """平台管理员：仅内置 admin 账号"""
    return username == PLATFORM_ADMIN_USERNAME


def resolve_ticket_roles(ticket, username: str, todo=None) -> Set[TicketRole]:
    """解析用户在单据当前状态下的角色集合。

    - 传入 todo 时，DBA / 协助人 / 审批人按该待办快照（进入当前状态时的名单）核对；
    - 未传 todo 时，回退到当前 DBA 配置、单据协助人配置与运行中的 ITSM 审批节点审批人。
    """
    roles: Set[TicketRole] = set()
    if is_platform_admin(username):
        roles.add(TicketRole.PLATFORM_ADMIN)
    if username == ticket.creator:
        roles.add(TicketRole.CREATOR)

    # 业务 DBA：待审批（含 ITSM 待办）与无待办上下文时按当前配置核对
    if todo is None or todo.type == TodoType.ITSM.value:
        from backend.ticket.builders import BuilderFactory

        db_type = BuilderFactory.get_builder_cls(ticket.ticket_type).group
        if username in DBAdministrator.get_biz_db_type_admins(ticket.bk_biz_id, db_type):
            roles.add(TicketRole.DBA)

    if todo is not None:
        operators = todo.operators or []
        helpers = todo.helpers or []
        if todo.type == TodoType.ITSM.value:
            if username in operators or username in helpers:
                roles.add(TicketRole.APPROVER)
            return roles
        if username in helpers:
            roles.add(TicketRole.HELPER)
        # 待办快照中除提单人外的处理人即进入该状态时的 DBA 名单
        if username in operators and username != ticket.creator:
            roles.add(TicketRole.DBA)
        return roles

    if username in (ticket.helpers or BizSettings.get_assistance(ticket.bk_biz_id)):
        roles.add(TicketRole.HELPER)

    itsm_flow = ticket.flows.filter(flow_type=FlowType.BK_ITSM.value, status=TicketFlowStatus.RUNNING.value).first()
    if itsm_flow:
        fields = {field["key"]: field["value"] for field in itsm_flow.details.get("fields", [])}
        if username in fields.get("approver", "").split(","):
            roles.add(TicketRole.APPROVER)
    return roles


def assert_ticket_capability(
    ticket,
    username: str,
    capability: TicketCapability,
    *,
    todo=None,
    forbidden: Optional[Exception] = None,
    status_invalid: Optional[Exception] = None,
) -> None:
    """校验用户在单据上是否具备某项能力，不通过时抛出指定异常。

    校验顺序：角色（跨状态兜底，避免无权限用户探测状态） -> 当前状态是否支持该能力 -> 当前状态下角色是否匹配。
    """
    if username == DEFAULT_SYSTEM_USER:
        return

    status_roles = CAPABILITY_RULES[capability]
    roles = resolve_ticket_roles(ticket, username, todo=todo)
    forbidden = forbidden or TicketActionForbiddenException(detail=str(capability.value))
    status_invalid = status_invalid or TicketActionStatusException(status=TicketStatus.get_choice_label(ticket.status))

    if not roles & set().union(*status_roles.values()):
        raise forbidden
    if ticket.status not in status_roles:
        raise status_invalid
    if not roles & status_roles[ticket.status]:
        raise forbidden


def get_allowed_capabilities(ticket, username: str, todo=None) -> List[str]:
    """计算用户在单据当前状态下可执行的能力列表（供前端按钮显隐与守卫同源）"""
    roles = resolve_ticket_roles(ticket, username, todo=todo)
    ticket_status = ticket.status
    if ticket_status == TicketStatus.INNER_TODO.value:
        ticket_status = TicketStatus.RUNNING.value
    return [
        capability.value
        for capability, status_roles in CAPABILITY_RULES.items()
        if ticket_status in status_roles and roles & status_roles[ticket_status]
    ]


def assert_todo_action(todo, username: str, action, ticket=None) -> None:
    """待办操作统一入口校验（TodoActor.process 调用）"""
    from backend.ticket.todos import TodoActionType

    ticket = ticket or todo.ticket
    if todo.type == TodoType.ITSM.value:
        if action == TodoActionType.APPROVE.value:
            capability = TicketCapability.APPROVE_TICKET
        elif action == TodoActionType.TERMINATE.value:
            # 提单人终止即撤单，审批人终止即拒单
            capability = (
                TicketCapability.REVOKE_TICKET if username == ticket.creator else TicketCapability.REFUSE_TICKET
            )
        else:
            capability = None
    else:
        capability = {
            (TodoType.APPROVE.value, TodoActionType.APPROVE.value): TicketCapability.CONFIRM_EXECUTE,
            (TodoType.APPROVE.value, TodoActionType.TERMINATE.value): TicketCapability.TERMINATE_TICKET,
            (TodoType.CONFIRM_MODIFY.value, TodoActionType.APPROVE.value): TicketCapability.CONFIRM_MODIFY,
            (TodoType.CONFIRM_MODIFY.value, TodoActionType.TERMINATE.value): TicketCapability.TERMINATE_TICKET,
            (TodoType.TIMER.value, TodoActionType.SKIP.value): TicketCapability.FIRE_TIMER,
            (TodoType.TIMER.value, TodoActionType.CHANGE.value): TicketCapability.MODIFY_TIMER,
            (TodoType.TIMER.value, TodoActionType.TERMINATE.value): TicketCapability.TERMINATE_TICKET,
            (TodoType.RESOURCE_REPLENISH.value, TodoActionType.APPROVE.value): TicketCapability.RETRY_REPLENISH,
            (TodoType.RESOURCE_REPLENISH.value, TodoActionType.TERMINATE.value): TicketCapability.TERMINATE_TICKET,
            # 任务执行失败的单据层仅允许终止单据，重试/跳过在任务层操作
            (TodoType.INNER_FAILED.value, TodoActionType.TERMINATE.value): TicketCapability.TERMINATE_TICKET,
            (TodoType.INNER_APPROVE.value, TodoActionType.APPROVE.value): TicketCapability.CONTINUE_TASK,
            (TodoType.INNER_APPROVE.value, TodoActionType.TERMINATE.value): TicketCapability.TERMINATE_TASK,
        }.get((todo.type, action))

    if capability is None:
        raise TicketActionForbiddenException(detail=_("当前待办[{}]不支持操作[{}]").format(todo.type, action))

    forbidden = TicketActionForbiddenException(detail=_("{}不在处理人: {}中，无法处理").format(username, todo.operators))
    assert_ticket_capability(ticket, username, capability, todo=todo, forbidden=forbidden)
    if capability == TicketCapability.TERMINATE_TASK:
        # 终止任务同时校验任务终止与单据终止权限
        assert_ticket_capability(ticket, username, TicketCapability.TERMINATE_TICKET, todo=todo, forbidden=forbidden)


def assert_retry_flow(ticket, username: str, flow) -> None:
    """单据层流程重试：仅任务创建失败时允许，任务执行失败需在任务历史中重试"""
    assert_ticket_capability(ticket, username, TicketCapability.RETRY_CREATE_FLOW)

    if flow is None or flow.status != TicketFlowStatus.FAILED.value:
        raise TicketActionStatusException(
            status=TicketStatus.get_choice_label(ticket.status), detail=_("仅执行失败的流程支持重试")
        )

    from backend.flow.models import FlowTree

    # 已生成流程树说明任务已进入执行阶段；但 SaaS 侧失败（err_code 0/2）与海磊资源不足（4）仍走单据层重试
    retryable_err_codes = (
        FlowErrCode.GENERAL_ERROR.value,
        FlowErrCode.MANUAL_EXCLUSIVE_ERROR.value,
        FlowErrCode.HCM_APPLY_LACK_RESOURCE_ERROR.value,
    )
    if (
        flow.err_code not in retryable_err_codes
        and flow.flow_obj_id
        and FlowTree.objects.filter(root_id=flow.flow_obj_id).exists()
    ):
        raise TicketActionForbiddenException(detail=_("任务已开始执行，请在任务历史中重试或跳过"))


def assert_taskflow_action(
    root_id: str,
    username: str,
    action: TaskFlowAction,
    *,
    node_id: Optional[str] = None,
    node_ids: Optional[Iterable[str]] = None,
    is_force: bool = False,
) -> None:
    """任务历史（taskflow）操作统一校验。

    - 强制操作（is_force / 强制失败节点）仅平台管理员可执行；
    - 无关联单据的独立任务流程仅平台管理员可操作；
    - 关联单据时按单据角色 + 单据状态 + 节点状态校验；
    - 终止任务同时校验任务终止与单据终止权限（需求 2.2）。
    """
    from rest_framework.exceptions import PermissionDenied

    from backend.db_services.taskflow.exceptions import OperateNodeException
    from backend.db_services.taskflow.handlers import TaskFlowHandler
    from backend.flow.consts import StateType
    from backend.flow.models import FlowTree
    from backend.ticket.models import Flow, Ticket, Todo

    if username == DEFAULT_SYSTEM_USER:
        return

    is_admin = is_platform_admin(username)
    if is_force or action == TaskFlowAction.FORCE_FAIL_NODE:
        if not is_admin:
            raise PermissionDenied(_("仅平台管理员可执行强制操作"))
        return

    ticket_flow = Flow.objects.select_related("ticket").filter(flow_obj_id=root_id).first()
    if ticket_flow is not None:
        ticket = ticket_flow.ticket
        todo = (
            Todo.objects.filter(ticket=ticket, flow=ticket_flow, status__in=TODO_RUNNING_STATUS)
            .order_by("-id")
            .first()
            or Todo.objects.filter(ticket=ticket, status__in=TODO_RUNNING_STATUS).order_by("-id").first()
        )
    else:
        # SQL 模拟执行等前置任务没有 Flow 记录，通过 FlowTree.uid 关联单据
        flow_tree_uid = FlowTree.objects.filter(root_id=root_id).values_list("uid", flat=True).first()
        ticket = Ticket.objects.filter(id=flow_tree_uid).first() if str(flow_tree_uid or "").isdigit() else None
        if ticket is None:
            if not is_admin:
                raise PermissionDenied(_("仅平台管理员可操作该任务流程"))
            return
        todo = None

    if (
        action in (TaskFlowAction.RETRY_NODE, TaskFlowAction.SKIP_NODE)
        and not FlowTree.objects.filter(root_id=root_id).exists()
    ):
        raise OperateNodeException(_("任务流程不存在或尚未创建"))

    assert_ticket_capability(
        ticket,
        username,
        TASKFLOW_ACTION_CAPABILITY[action],
        todo=todo,
        forbidden=PermissionDenied(_("无权执行该任务操作")),
        status_invalid=OperateNodeException(
            _("当前单据状态[{}]不支持该操作").format(TicketStatus.get_choice_label(ticket.status))
        ),
    )
    if action == TaskFlowAction.TERMINATE_TASK:
        assert_ticket_capability(
            ticket,
            username,
            TicketCapability.TERMINATE_TICKET,
            todo=todo,
            forbidden=PermissionDenied(_("无权终止该单据")),
            status_invalid=OperateNodeException(
                _("当前单据状态[{}]不支持终止").format(TicketStatus.get_choice_label(ticket.status))
            ),
        )
    if action in (TaskFlowAction.RETRY_NODE, TaskFlowAction.SKIP_NODE):
        # 非强制模式下，重试/跳过仅允许操作执行失败的节点
        failed_nodes = set(TaskFlowHandler(root_id=root_id).get_specific_node_ids(status=StateType.FAILED))
        targets = [node_id] if node_id else list(node_ids or [])
        if any(target not in failed_nodes for target in targets):
            raise OperateNodeException(_("仅执行失败的节点支持重试或跳过"))
