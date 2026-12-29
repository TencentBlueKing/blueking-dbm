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
import copy
import logging

from django.db import transaction
from django.utils.translation import gettext as _

from backend.components import ItsmApiAdapter as ItsmApi
from backend.configuration.models import BizSettings, DBAdministrator
from backend.core import notify
from backend.ticket.authz import TicketCapability, assert_ticket_capability
from backend.ticket.builders import BuilderFactory, TicketFlowBuilder
from backend.ticket.constants import (
    FLOW_TASK_TYPES,
    FlowContext,
    FlowType,
    OperateNodeActionType,
    TicketFlowStatus,
    TicketModifyType,
    TicketStatus,
    TodoStatus,
    TodoType,
)
from backend.ticket.exceptions import (
    TicketAlreadyApprovedException,
    TicketContentChangedException,
    TicketContentVersionMissingException,
    TicketModifyForbiddenException,
    TicketModifyNotSupportedException,
    TicketModifyStatusException,
)
from backend.ticket.flow_manager.manager import TicketFlowManager
from backend.ticket.handler import TicketHandler
from backend.ticket.models import Flow, Ticket, TicketSnapshot

logger = logging.getLogger("root")

# 重写了 init_ticket_flows 但实际直接委托基类流程构建的兼容 builder
COMPATIBLE_INIT_FLOW_BUILDERS = {
    "MysqlDeleteClearDBFlowBuilder",
    "TendbClusterDeleteClearDBFlowBuilder",
}


class TicketModifyHandler:
    """
    单据改单服务
    三种模式共用同一份事务骨架：
      - 代为修改(ON_BEHALF)：审批人在待审批阶段，拒绝外部 ITSM 单据后转入待确认修改
      - 重新编辑(RE_EDIT)：提单人在待审批/待确认修改阶段重新编辑内容(待审批阶段撤销旧审批单并重新提单)
      - 调整申请(ADJUST_APPLY)：处理人在待补货阶段，调整资源申请条件并重新申领

    改单后的 flow 操作规则：
      - 已结束的 flow 冻结为 SKIPPED + 出口词，不删除
      - 未执行的 PENDING 尾巴按最新模板整段删除后 bulk_create 重建
      - 需要在中间插入新节点(确认修改 / 新一轮审批)时，用 context.next_flow 链表重建整单流程顺序
    """

    @classmethod
    def modify(
        cls,
        ticket_id,
        operator,
        mode,
        details,
        change_details,
        ticket_remark="",
        remark="",
        version=None,
        change_count=0,
        config=None,
    ):
        """改单统一入口，事务内完成乐观锁/权限/状态校验并分发到具体模式"""
        with transaction.atomic():
            ticket = Ticket.objects.select_for_update().get(id=ticket_id)

            # 内容版本乐观锁：version 由前端随提交传入，当前版本 = 已落库的改单快照数
            if version is not None and cls._current_version(ticket) != version:
                raise TicketContentChangedException()

            if mode == TicketModifyType.ON_BEHALF.value:
                cls.on_behalf_modify(
                    ticket, operator, details, change_details, ticket_remark, remark, change_count, config
                )
            elif mode == TicketModifyType.RE_EDIT.value:
                cls.re_edit(ticket, operator, details, change_details, ticket_remark, remark, change_count, config)
            elif mode == TicketModifyType.ADJUST_APPLY.value:
                cls.adjust_apply(ticket, operator, details, change_details, remark, change_count)
            else:
                raise TicketModifyForbiddenException()

            # 状态流转在 TicketFlowManager.update_ticket_status 中通过新的 ticket 实例落库，
            # 事务提交后再刷新本地实例的状态(此时 on_commit 中的流程流转已执行完)，
            # 保证返回给前端/上层调用方的 ticket.status 与 DB 一致
        ticket.refresh_from_db(fields=["status"])
        return ticket

    @staticmethod
    def _current_version(ticket):
        """当前内容版本号 = 已落库的改单快照数。

        Ticket 表数据量大，不为其新增字段；每次改单都会落一条 TicketSnapshot，
        记录数即版本号，前端提交的 version 与此值比对即可实现乐观锁。
        """
        return TicketSnapshot.objects.filter(ticket_id=ticket.id).count()

    @staticmethod
    def check_content_version(ticket, version):
        """审批通过/拒绝时校验内容版本，version 必传。

        版本号与改单提交的乐观锁同源（改单快照数），待审批阶段提单人每次重新编辑都会落一条
        RE_EDIT 记录使版本递增，审批人持旧版本操作即被拦截。
        审批通过/拒绝属终态操作，缺少 version 说明前端未带上版本号，直接拒绝，避免漏校验放行。
        """
        if version is None:
            raise TicketContentVersionMissingException()
        if TicketModifyHandler._current_version(ticket) != version:
            raise TicketContentChangedException()

    @staticmethod
    def _notify_creator(ticket, operator, mode, remark):
        """改单后通知提单人：异步发送，事务提交后再投递，避免读到未提交数据"""
        transaction.on_commit(
            lambda: notify.send_modify_notify.apply_async(args=(ticket.id, operator, mode.value, remark))
        )

    @staticmethod
    def _notify_approvers(ticket):
        """重新编辑后通知审批人：复用现网「进入待审批」通知，不新增通知类型"""
        transaction.on_commit(lambda: notify.send_msg.apply_async(args=(ticket.id,)))

    @staticmethod
    def _run_next_flow_on_commit(ticket):
        """流程流转放到事务提交后：避免事务内创建外部 ITSM 单/投递通知导致读到未提交数据或回滚残留"""
        transaction.on_commit(lambda: TicketFlowManager(ticket=ticket).run_next_flow())

    # ------------------------------------------------------------------
    # 代为修改：审批人 -> 拒绝外部 ITSM -> 待确认修改
    # ------------------------------------------------------------------
    @classmethod
    def on_behalf_modify(
        cls, ticket, operator, details, change_details, ticket_remark, remark, change_count, config=None
    ):
        # 权限与状态校验：当前节点审批人、业务 DBA、平台管理员，且单据须处于待审批
        itsm_todo = ticket.todo_of_ticket.filter(type=TodoType.ITSM, status=TodoStatus.TODO).first()
        assert_ticket_capability(
            ticket,
            operator,
            TicketCapability.MODIFY_ON_BEHALF,
            todo=itsm_todo,
            forbidden=TicketModifyForbiddenException(),
            status_invalid=TicketModifyStatusException(status=TicketStatus.get_choice_label(ticket.status)),
        )

        cls._check_flow_contract(ticket)

        itsm_flow = cls._get_running_itsm_flow(ticket)
        old_sn = itsm_flow.flow_obj_id
        # 平台管理员不在该 ITSM 单据的审批人名单里，而 ITSM 只接受节点处理人操作，
        # 故代为修改时以 admin 身份发起拒单；在审批人名单内的操作人仍用本人身份
        itsm_operator = operator if itsm_todo and operator in itsm_todo.operators + itsm_todo.helpers else "admin"

        # 冻结审批节点并关闭其待办
        cls._freeze_flow(itsm_flow, remark=remark)
        cls._close_flow_todos(itsm_flow, operator)

        # 覆盖详情并重新初始化派生字段(快照存前端传入、未初始化的原始详情)
        raw_details = copy.deepcopy(ticket.details)
        raw_config = copy.deepcopy(ticket.config)
        builder = cls._patch_details(ticket, details, ticket_remark, config)
        cls._record(
            ticket,
            itsm_flow,
            TicketModifyType.ON_BEHALF,
            operator,
            remark,
            raw_details,
            change_count,
            change_details,
            raw_config,
        )

        # 插入确认修改节点并覆盖 pending 尾巴
        auto_confirm = operator == ticket.creator
        confirm_flow = cls._insert_flow_after(
            ticket,
            itsm_flow,
            Flow(
                ticket=ticket,
                flow_type=FlowType.CONFIRM_MODIFY.value,
                flow_alias=_("修改内容确认"),
                details={"operators": [ticket.creator], "auto_confirm": auto_confirm},
            ),
        )
        cls._rebuild_pending_tail(ticket, builder.build_flows_after_itsm(), confirm_flow)

        if auto_confirm:
            # 提单人自身具备审批权限时的代为修改：不产待办/通知，提交后直接流转下一节点
            cls._auto_confirm_modify(ticket)
            cls._run_next_flow_on_commit(ticket)
        else:
            # 运行确认修改节点：创建待确认修改待办，post_save 信号会把 status 置为 CONFIRM_PENDING
            cls._run_next_flow_on_commit(ticket)
            # 通知提单人：内容已被审批人代为修改
            # TODO: 暂时先注释，等通知模板出来再放开
            # cls._notify_creator(ticket, ticket.creator, TicketModifyType.ON_BEHALF, remark)

        # 拒绝外部 ITSM 单据(审批人终止即拒单)放在事务提交后：冻结(SKIPPED)已提交，
        # 拒单触发的 ITSM 回调读到的是已冻结节点，不会再走 _status 把流程置为终止
        transaction.on_commit(
            lambda: TicketHandler.operate_itsm_ticket(
                ticket.id,
                action=OperateNodeActionType.TRANSITION,
                operator=itsm_operator,
                is_approved=False,
                action_message=remark or _("审批人代为修改"),
                sn=old_sn,
            )
        )

    # ------------------------------------------------------------------
    # 重新编辑：待审批/待确认修改/待执行阶段均由提单人重新编辑内容
    # ------------------------------------------------------------------
    @classmethod
    def re_edit(cls, ticket, operator, details, change_details, ticket_remark, remark, change_count, config=None):
        assert_ticket_capability(
            ticket,
            operator,
            TicketCapability.RE_EDIT_TICKET,
            forbidden=TicketModifyForbiddenException(),
            status_invalid=TicketModifyStatusException(status=TicketStatus.get_choice_label(ticket.status)),
        )
        if ticket.status == TicketStatus.CONFIRM_PENDING:
            cls._re_edit_from_confirm(
                ticket, operator, details, change_details, ticket_remark, remark, change_count, config
            )
        elif ticket.status == TicketStatus.APPROVE:
            cls._re_edit_from_approve(
                ticket, operator, details, change_details, ticket_remark, remark, change_count, config
            )
        elif ticket.status == TicketStatus.TODO:
            cls._re_edit_from_todo(
                ticket, operator, details, change_details, ticket_remark, remark, change_count, config
            )
        else:
            raise TicketModifyStatusException(status=TicketStatus.get_choice_label(ticket.status))

    @classmethod
    def _re_edit_from_confirm(
        cls, ticket, operator, details, change_details, ticket_remark, remark, change_count, config=None
    ):
        """待确认修改阶段的重新编辑：结束确认修改节点，按需重审后重新执行"""
        confirm_flow = ticket.flows.filter(
            flow_type=FlowType.CONFIRM_MODIFY.value, status=TicketFlowStatus.RUNNING
        ).first()

        if not confirm_flow:
            raise TicketModifyStatusException(status=TicketStatus.get_choice_label(ticket.status))

        cls._check_flow_contract(ticket)

        # 冻结确认修改节点并关闭其待办
        cls._freeze_flow(confirm_flow, remark=remark)
        cls._close_flow_todos(confirm_flow, operator)

        # 覆盖详情并重新初始化派生字段(快照存前端传入、未初始化的原始详情)
        raw_details = copy.deepcopy(ticket.details)
        raw_config = copy.deepcopy(ticket.config)
        builder = cls._patch_details(ticket, details, ticket_remark, config)
        cls._record(
            ticket,
            confirm_flow,
            TicketModifyType.RE_EDIT,
            operator,
            remark,
            raw_details,
            change_count,
            change_details,
            raw_config,
        )

        if builder.need_itsm:
            # 需要重审：在确认修改节点之后插入新一轮审批节点，覆盖尾巴
            itsm_flow = cls._insert_flow_after(ticket, confirm_flow, builder.build_itsm_flow())
            cls._rebuild_pending_tail(ticket, builder.build_flows_after_itsm(), itsm_flow)
        else:
            # 免审批：直接覆盖尾巴并执行
            cls._rebuild_pending_tail(ticket, builder.build_flows_after_itsm(), confirm_flow)

        cls._run_next_flow_on_commit(ticket)

    @classmethod
    def _re_edit_from_approve(
        cls, ticket, operator, details, change_details, ticket_remark, remark, change_count, config=None
    ):
        """待审批阶段的重新编辑：先撤销旧审批单再重新提单，单据仍停待审批，支持多次编辑"""
        itsm_flow = cls._get_running_itsm_flow(ticket)
        if not itsm_flow:
            # 审批节点已结束(已被审批/终止)，禁止编辑
            raise TicketAlreadyApprovedException()

        cls._check_flow_contract(ticket)

        # 覆盖详情并重新初始化派生字段(快照存前端传入、未初始化的原始详情)
        raw_details = copy.deepcopy(ticket.details)
        raw_config = copy.deepcopy(ticket.config)
        builder = cls._patch_details(ticket, details, ticket_remark, config)
        cls._record(
            ticket,
            itsm_flow,
            TicketModifyType.RE_EDIT,
            operator,
            remark,
            raw_details,
            change_count,
            change_details,
            raw_config,
        )

        # 改后内容命中免审批策略：先冻结审批节点，再撤销外部 ITSM 单据，审批节点以「免审批」出口结束，直达待执行
        if not builder.need_itsm:
            old_sn = itsm_flow.flow_obj_id
            cls._freeze_flow(itsm_flow)
            cls._close_flow_todos(itsm_flow, operator)
            cls._rebuild_pending_tail(ticket, builder.build_flows_after_itsm(), itsm_flow)

            # 撤销旧单放在事务提交后：冻结(SKIPPED)已提交，撤销旧单触发的 ITSM 回调读到的是已冻结的节点，
            # 不会再走 _status 把流程置为终止；先启动下一节点再撤销旧单，保持原有执行顺序
            cls._run_next_flow_on_commit(ticket)
            transaction.on_commit(
                lambda: TicketHandler.operate_itsm_ticket(
                    ticket.id, action=OperateNodeActionType.WITHDRAW, operator=operator, sn=old_sn
                )
            )

            return

        # 仍需要审批：先撤销旧 ITSM 审批单，再重新提一张新审批单
        cls._recreate_itsm_ticket(ticket, itsm_flow, operator, builder)

        # 用新内容覆盖 pending 尾巴(不冻结、不插节点，单据仍待审批)
        cls._rebuild_pending_tail(ticket, builder.build_flows_after_itsm(), itsm_flow)

        # 通知审批人：内容已被重新编辑(复用现网「进入待审批」通知)
        cls._notify_approvers(ticket)

    @classmethod
    def _re_edit_from_todo(
        cls, ticket, operator, details, change_details, ticket_remark, remark, change_count, config=None
    ):
        """待执行阶段的重新编辑：
        - 需审批：当前人工确认节点以「重新编辑」结束，一次性重建「单据审批 -> 人工确认 -> 后续节点」，
          审批通过后由现有 ITSM 回调启动新的确认节点
        - 免审批：保留原人工确认节点及其待办，仅重建其后的资源申请/inner 节点，单据保持待执行
        """
        pause_flow = ticket.flows.filter(flow_type=FlowType.PAUSE.value, status=TicketFlowStatus.RUNNING).first()
        if not pause_flow:
            raise TicketModifyStatusException(status=TicketStatus.get_choice_label(ticket.status))

        # 后置 PAUSE（之前已有任务/资源节点执行完成）重新编辑会重跑已完成步骤，直接拒绝
        ordered_flows = ticket.ordered_flows()
        pause_idx = next(i for i, f in enumerate(ordered_flows) if f.id == pause_flow.id)
        blocked_prefix_types = {
            *(t.value for t in FLOW_TASK_TYPES),
            FlowType.RESOURCE_APPLY.value,
            FlowType.RESOURCE_BATCH_APPLY.value,
        }
        if any(f.flow_type in blocked_prefix_types for f in ordered_flows[:pause_idx]):
            raise TicketModifyForbiddenException()

        # 重写 init_ticket_flows/build_flows_after_itsm 的非标流程无法按基类契约重建尾巴
        # (如二级审批被降级、缺少 inner_flow_builder 崩溃)，除明确兼容类外直接拒绝
        cls._check_flow_contract(ticket)

        # 覆盖详情并重新初始化派生字段(快照存前端传入、未初始化的原始详情)
        raw_details = copy.deepcopy(ticket.details)
        raw_config = copy.deepcopy(ticket.config)
        builder = cls._patch_details(ticket, details, ticket_remark, config)
        cls._record(
            ticket,
            pause_flow,
            TicketModifyType.RE_EDIT,
            operator,
            remark,
            raw_details,
            change_count,
            change_details,
            raw_config,
        )

        if builder.need_itsm:
            # 重新审批：旧确认节点 -> 新单据审批 -> [定时] -> [人工确认] -> 后续节点
            new_flows = [builder.build_itsm_flow(), *builder.build_flows_after_itsm()]
            cls._rebuild_pending_tail(ticket, new_flows, pause_flow)

            # 先重连再冻结：避免旧确认节点冻结瞬间所有 flow 处于完成态被误判单据成功
            pause_flow.refresh_from_db(fields=["context"])
            cls._freeze_flow(pause_flow, remark=remark)
            cls._close_flow_todos(pause_flow, operator)
            cls._run_next_flow_on_commit(ticket)
        else:
            # 免审批：不动原确认节点与待办，只重建后续待执行节点，单据保持待执行
            cls._rebuild_pending_tail(ticket, builder.build_flows_after_pause(), pause_flow)
            if config and "helpers" in config:
                cls._sync_pause_todo_helpers(ticket, pause_flow)

    # ------------------------------------------------------------------
    # 调整申请：待补货阶段调整资源申请条件并重新申领
    # ------------------------------------------------------------------
    @classmethod
    def adjust_apply(cls, ticket, operator, details, change_details, remark, change_count):
        # 权限与状态校验：提单人、主/备/二线 DBA、协助人成员（按进入待补货时的待办快照）
        replenish_todo = ticket.todo_of_ticket.filter(type=TodoType.RESOURCE_REPLENISH, status=TodoStatus.TODO).first()
        assert_ticket_capability(
            ticket,
            operator,
            TicketCapability.ADJUST_APPLY,
            todo=replenish_todo,
            forbidden=TicketModifyForbiddenException(),
            status_invalid=TicketModifyStatusException(status=TicketStatus.get_choice_label(ticket.status)),
        )

        resource_flow = (
            ticket.flows.filter(flow_type__in=[FlowType.RESOURCE_APPLY.value, FlowType.RESOURCE_BATCH_APPLY.value])
            .exclude(status__in=[TicketFlowStatus.SUCCEEDED, TicketFlowStatus.SKIPPED])
            .first()
        )

        # 覆盖详情并重新初始化派生字段(快照存前端传入、未初始化的原始详情)
        raw_details = copy.deepcopy(ticket.details)
        builder = cls._patch_details(ticket, details)
        resource_builder = builder.resource_apply_builder or builder.resource_batch_apply_builder
        if not resource_builder:
            raise TicketModifyForbiddenException()

        cls._record(
            ticket,
            resource_flow,
            TicketModifyType.ADJUST_APPLY,
            operator,
            remark,
            raw_details,
            change_count,
            change_details,
        )

        # 用重新初始化后的详情重建资源申请参数(覆盖 resource flow 的 details)
        resource_flow.details = resource_builder(ticket).get_params()
        resource_flow.save(update_fields=["details", "update_at"])

        # 覆盖资源申请节点及其之后的 flow(inner/自定义)，而非仅覆盖资源申请节点
        cls._rebuild_pending_tail(ticket, builder.build_flows_after_resource(), resource_flow)

        # _rebuild_pending_tail/_relink_flows 内部通过重新查询出的 Flow 实例写 next_flow，
        # resource_flow 本体的 context 仍是调整前的旧值；retry -> flush_error_status_handler ->
        # init_flow_context 会用旧 context 覆盖落库，把刚写好的 next_flow 指针抹掉。
        resource_flow.refresh_from_db()

        # 资源申请及其后的部署编排必须在事务提交后再发起：
        # retry() 会同步跑到 run_pipeline(建 FlowTree + 启动 bamboo pipeline)，首节点由独立的
        # worker 去库里读编排数据，事务未提交时读不到，节点永远不会被调度；而 flow 与 FlowTree
        # 的 RUNNING 状态已经落库，单据就永久卡在「执行中」且无报错。
        # on_commit 回调在 commit 之后、请求返回之前执行，接口仍保持同步语义。
        transaction.on_commit(
            lambda: TicketFlowManager.get_ticket_flow_cls(resource_flow.flow_type)(resource_flow).retry()
        )

        # 调整申请：仅当操作人非提单人时通知提单人
        # TODO: 暂时先注释，等通知模板出来再放开
        # if operator != ticket.creator:
        # cls._notify_creator(ticket, ticket.creator, TicketModifyType.ADJUST_APPLY, remark)

    # ------------------------------------------------------------------
    # 权限校验
    # ------------------------------------------------------------------
    @staticmethod
    def _check_flow_contract(ticket):
        """重写 init_ticket_flows/build_flows_after_itsm 的非标流程无法按基类契约重建尾巴
        (如二级审批被降级、缺少 inner_flow_builder 崩溃)，除明确兼容类外不支持改单"""
        builder_cls = BuilderFactory.get_builder_cls(ticket.ticket_type)
        if builder_cls.__name__ in COMPATIBLE_INIT_FLOW_BUILDERS:
            return
        if (
            builder_cls.init_ticket_flows is not TicketFlowBuilder.init_ticket_flows
            or builder_cls.build_flows_after_itsm is not TicketFlowBuilder.build_flows_after_itsm
        ):
            raise TicketModifyNotSupportedException(ticket_type=ticket.ticket_type)

    @staticmethod
    def _check_dba_approver(ticket, operator):
        """
        判断是否是dba审批人员
        """
        db_type = BuilderFactory.get_builder_cls(ticket.ticket_type).group
        admins = DBAdministrator.get_biz_db_type_admins(ticket.bk_biz_id, db_type)
        if operator not in admins:
            return False
        return True

    # ------------------------------------------------------------------
    # flow 操作 helper
    # ------------------------------------------------------------------
    @staticmethod
    def _get_running_itsm_flow(ticket):
        return ticket.flows.filter(flow_type=FlowType.BK_ITSM.value, status=TicketFlowStatus.RUNNING).first()

    @staticmethod
    def _recreate_itsm_ticket(ticket, itsm_flow, operator, builder):
        """待审批重新编辑：先建新审批单并切换 flow_obj_id，事务提交后再撤销旧审批单

        撤销旧单必须放在事务提交后(on_commit)：撤销会触发 ITSM 回调 run_next_flow，而回调是独立请求，
        读到的是已提交的数据。若在事务内撤销，回调读到的仍是未提交的旧 flow_obj_id(已撤单)，_status
        会把 REVOKED 映射为流程终止，导致整单被终止。提交后 flow_obj_id 已切换为新单(运行中)，再撤销旧单，
        回调读到的就是新单，不会再终止流程。
        """
        old_sn = itsm_flow.flow_obj_id

        # 用改后内容重建 ITSM 参数，先创建新单拿到新 sn 并切换 flow_obj_id
        new_params = builder.itsm_flow_builder(ticket).get_params()
        data = ItsmApi.create_ticket(new_params)
        itsm_flow.details = new_params
        itsm_flow.flow_obj_id = data["sn"]
        itsm_flow.save(update_fields=["details", "flow_obj_id", "update_at"])

        # 事务提交后再按切换前记录的旧 sn 撤销旧审批单
        transaction.on_commit(
            lambda: TicketHandler.operate_itsm_ticket(
                ticket.id, action=OperateNodeActionType.WITHDRAW, operator=operator, sn=old_sn
            )
        )

    @staticmethod
    def _freeze_flow(flow, remark=""):
        """冻结节点：置 SKIPPED，不删除"""
        flow.status = TicketFlowStatus.SKIPPED
        if remark:
            flow.context[FlowContext.MODIFY_SUMMARY.value] = remark
        flow.save(update_fields=["status", "context", "update_at"])

    @staticmethod
    def _close_flow_todos(flow, operator):
        """关闭节点关联的待办"""
        for todo in flow.todo_of_flow.filter(status=TodoStatus.TODO):
            todo.set_status(operator, TodoStatus.DONE_SUCCESS)

    @staticmethod
    def _sync_pause_todo_helpers(ticket, pause_flow):
        """待执行阶段重新编辑更新了单据协助人时，同步刷新运行中人工确认待办的协助人"""
        helpers = ticket.helpers or BizSettings.get_assistance(ticket.bk_biz_id)
        for todo in pause_flow.todo_of_flow.filter(status=TodoStatus.TODO):
            new_helpers = [h for h in dict.fromkeys(helpers) if h not in todo.operators]
            if new_helpers != todo.helpers:
                todo.helpers = new_helpers
                todo.save(update_fields=["helpers", "update_at"])

    @staticmethod
    def _patch_details(ticket, details, ticket_remark="", config=None):
        """覆盖单据详情并走 builder.patch_ticket_detail 重新初始化派生字段。

        建单时 create_ticket 依次执行 patch_ticket_detail -> init_ticket_flows，
        改单同样要先 patch 再重建 flow：新 details 中依赖后端派生的字段(集群/规格/实例/主机信息、
        db_version/charset 等)在此刷新，后续 build_flows_after_itsm/get_params 才能读到完整内容。
        返回补丁后的 builder，供调用方据此重建尾巴 flow。
        """
        ticket.details = details
        update_fields = ["details", "update_at"]
        if ticket_remark:
            ticket.remark = ticket_remark
            update_fields.append("remark")
        if config is not None:
            # config 为可选字段，仅覆盖前端提交的键，避免清空未提交的配置(如 send_msg_config/helpers)
            ticket.config = {**(ticket.config or {}), **config}
            update_fields.append("config")
        ticket.save(update_fields=update_fields)
        builder = BuilderFactory.create_builder(ticket)
        builder.patch_ticket_detail()
        return builder

    @classmethod
    def _record(cls, ticket, flow, mode, operator, remark, details, change_count, change_details, config=None):
        """落库改单快照：details 存前端传入、尚未经过单据初始化的原始详情"""
        TicketSnapshot.objects.create(
            ticket_id=ticket.id,
            flow_id=flow.id if flow else 0,
            mode=mode.value,
            operator=operator,
            remark=remark,
            details=details,
            change_details=change_details,
            change_count=change_count,
            creator=operator,
            updater=operator,
            config=config if config else ticket.config,
        )

    @staticmethod
    def _relink_flows(ordered_flows):
        """按给定顺序重写整单流程的 context.next_flow，形成单链表"""
        next_flow_key = FlowContext.NEXT_FLOW.value
        for idx, flow in enumerate(ordered_flows):
            next_id = ordered_flows[idx + 1].id if idx + 1 < len(ordered_flows) else None
            if next_id:
                if flow.context.get(next_flow_key) != next_id:
                    flow.context[next_flow_key] = next_id
                    flow.save(update_fields=["context", "update_at"])

            # 尾部节点没有next_flow
            elif next_flow_key in flow.context:
                flow.context.pop(next_flow_key, None)
                flow.save(update_fields=["context", "update_at"])

    @classmethod
    def _insert_flow_after(cls, ticket, anchor_flow, new_flow):
        """在 anchor_flow 之后插入 new_flow，并为整单流程补充 next_flow"""
        ordered = ticket.ordered_flows()
        anchor_idx = next(i for i, f in enumerate(ordered) if f.id == anchor_flow.id)
        new_flow.ticket = ticket
        new_flow.save()
        ordered.insert(anchor_idx + 1, new_flow)
        cls._relink_flows(ordered)
        return new_flow

    @classmethod
    def _rebuild_pending_tail(cls, ticket, new_flows, anchor_flow):
        """删除 anchor_flow 之后的 PENDING 节点，按 new_flows 模板整段重建并重连整单 next_flow。

        旧 PENDING 节点均未执行、无待办与历史，直接删除后 bulk_create 新节点，避免按类型对齐时
        多个同类节点(如多个 INNER_FLOW)错配；anchor 之后已结束的节点(如动态追加的关联交付 DELIVERY)
        保留并按原相对顺序接在新尾部之后。
        """
        ordered = ticket.ordered_flows()
        anchor_idx = next(i for i, f in enumerate(ordered) if f.id == anchor_flow.id)
        head = ordered[: anchor_idx + 1]
        old_tail = ordered[anchor_idx + 1 :]
        old_pending_ids = [f.id for f in old_tail if f.status == TicketFlowStatus.PENDING]
        extra_flows = [f for f in old_tail if f.status != TicketFlowStatus.PENDING]

        if old_pending_ids:
            Flow.objects.filter(id__in=old_pending_ids).delete()

        for flow in new_flows:
            flow.ticket = ticket
            flow.status = TicketFlowStatus.PENDING
            flow.context = {}
        Flow.objects.bulk_create(new_flows)

        # MySQL 的 bulk_create 不回填自增主键，按排除法回读新节点，id 升序即模板顺序
        exists_ids = [f.id for f in head + extra_flows]
        created_flows = list(Flow.objects.filter(ticket=ticket).exclude(id__in=exists_ids).order_by("id"))
        cls._relink_flows(head + created_flows + extra_flows)

    @staticmethod
    def _auto_confirm_modify(ticket):
        """代为修改时 operator==creator：直接结束确认修改节点，不建待办/通知"""
        confirm_flow = ticket.flows.filter(
            flow_type=FlowType.CONFIRM_MODIFY.value, status=TicketFlowStatus.PENDING
        ).first()
        if not confirm_flow:
            raise TicketModifyStatusException(status=TicketStatus.get_choice_label(ticket.status))
        confirm_flow.status = TicketFlowStatus.SUCCEEDED
        confirm_flow.save(update_fields=["status", "context", "update_at"])
