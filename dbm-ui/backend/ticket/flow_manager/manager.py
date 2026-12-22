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
import logging

from django.db import transaction
from django.utils.translation import gettext as _

from backend.core import notify
from backend.iam_app.handlers.drf_perm.ticket import add_ticket_audit_event, audit_ticket_status
from backend.ticket import constants
from backend.ticket.builders import BuilderFactory
from backend.ticket.constants import (
    CLUSTER_APPLY_TICKET_TO_CLUSTER_TYPE,
    FLOW_FINISHED_STATUS,
    FlowType,
    TicketStatus,
    TicketType,
)
from backend.ticket.flow_manager.confirm_modify import ConfirmModifyFlow
from backend.ticket.flow_manager.delivery import DeliveryFlow, DescribeTaskFlow
from backend.ticket.flow_manager.inner import (
    HCMReplenishResourceTaskFlow,
    IgnoreResultInnerFlow,
    InnerFlow,
    QuickInnerFlow,
    SimpleTaskFlow,
)
from backend.ticket.flow_manager.itsm import ItsmFlow
from backend.ticket.flow_manager.pause import PauseFlow
from backend.ticket.flow_manager.resource import ResourceApplyFlow, ResourceBatchApplyFlow, ResourceDeliveryFlow
from backend.ticket.flow_manager.timer import TimerFlow
from backend.ticket.models import Ticket
from backend.ticket.tasks.ticket_tasks import (
    create_cluster_todo,
    create_dts_destroy_after_migrate,
    create_monitor_grafana,
    create_mysql_rollback_switch,
    create_recycle_ticket,
    create_tendb_rollback_switch,
    send_ticket_delivery_info,
)

SUPPORTED_FLOW_MAP = {
    FlowType.BK_ITSM.value: ItsmFlow,
    FlowType.INNER_FLOW.value: InnerFlow,
    FlowType.QUICK_INNER_FLOW.value: QuickInnerFlow,
    FlowType.PAUSE.value: PauseFlow,
    FlowType.CONFIRM_MODIFY.value: ConfirmModifyFlow,
    FlowType.DELIVERY.value: DeliveryFlow,
    FlowType.IGNORE_RESULT_INNER_FLOW.value: IgnoreResultInnerFlow,
    FlowType.DESCRIBE_TASK.value: DescribeTaskFlow,
    FlowType.TIMER.value: TimerFlow,
    FlowType.RESOURCE_APPLY: ResourceApplyFlow,
    FlowType.RESOURCE_DELIVERY: ResourceDeliveryFlow,
    FlowType.RESOURCE_BATCH_DELIVERY: ResourceDeliveryFlow,
    FlowType.RESOURCE_BATCH_APPLY: ResourceBatchApplyFlow,
    FlowType.HOST_RECYCLE: SimpleTaskFlow,
    FlowType.RESOURCE_HCM_REPLENISH: HCMReplenishResourceTaskFlow,
}

logger = logging.getLogger("root")


class TicketFlowManager(object):
    def __init__(self, ticket: Ticket):
        self.ticket = ticket

    @staticmethod
    def get_ticket_flow_cls(flow_type):
        try:
            return SUPPORTED_FLOW_MAP[flow_type]
        except KeyError:
            raise NotImplementedError(f"unsupported step type: {flow_type}")

    def run_next_flow(self):
        next_flow = self.ticket.next_flow()
        current_flow = self.ticket.current_flow()

        # 没有下一个节点，说明流程已结束
        if not next_flow:
            logger.error(_("无可执行的下一流程"))
            return

        # 先取下一个流程，再取当前流程，可以根据流程的顺序保证并发的一致性
        # 如果current_flow晚于next_flow，说明流程已经发起
        # 按 next_flow 链表在内存中排序后，用位置索引比较，兼容存量数据(无标记时退化为按 id)
        ordered_flows = self.ticket.ordered_flows()
        flow_index = {flow.id: idx for idx, flow in enumerate(ordered_flows)}
        first_flow = ordered_flows[0] if ordered_flows else None
        is_init_flow = first_flow is not None and next_flow.id == first_flow.id

        if flow_index.get(current_flow.id, 0) >= flow_index.get(next_flow.id, 0) and not is_init_flow:
            logger.error(_("流程非预期：当前流程晚于下一个流程"))
            return

        # 满足下面两种条件之一，则继续执行下一个流程
        # 1. 初始状态的任务流程
        # 2. 当前流程已完成
        current_flow_status = self.get_ticket_flow_cls(flow_type=current_flow.flow_type)(current_flow).status
        if is_init_flow or current_flow_status in FLOW_FINISHED_STATUS:
            logger.info(_("[{}]流程已触发:{}").format(self.ticket.id, next_flow.flow_alias))
            self.get_ticket_flow_cls(flow_type=next_flow.flow_type)(next_flow).run()

    def update_ticket_status(self):
        # 获取流程状态集合
        flow_status_map = {
            self.get_ticket_flow_cls(flow_type=flow.flow_type)(flow).status: flow for flow in self.ticket.flows.all()
        }
        statuses = set(flow_status_map.keys())
        logger.info(f"update_ticket_status for ticket:{self.ticket.id}, statuses: {statuses}")
        # 只要存在其中一个终止，则单据状态为已终止
        if constants.TicketFlowStatus.TERMINATED in statuses:
            target_status = constants.TicketStatus.TERMINATED
        # 只要存在其中一个失败，则单据状态为失败态
        elif constants.TicketFlowStatus.FAILED in statuses:
            target_status = constants.TicketStatus.FAILED
        # 只要存在其中一个撤销，则单据状态为撤销态
        elif constants.TicketFlowStatus.REVOKED in statuses:
            target_status = constants.TicketStatus.REVOKED
        # 只要有一个存在running，则需要根据flow的type决定单据的状态
        elif constants.TicketFlowStatus.RUNNING in statuses:
            flow = flow_status_map[constants.TicketFlowStatus.RUNNING]
            target_status = constants.RUNNING_FLOW__TICKET_STATUS.get(flow.flow_type, constants.TicketStatus.RUNNING)
        # 如果所有flow的状态处于完成态，则单据为成功
        elif statuses.issubset(set(FLOW_FINISHED_STATUS)):
            target_status = constants.TicketStatus.SUCCEEDED
        else:
            # 其他场景下状态未变更，无需更新DB
            return

        # 原子更新单据状态
        with transaction.atomic():
            ticket = Ticket.objects.select_for_update().get(id=self.ticket.id)
            origin_status, ticket.status = ticket.status, target_status
            if origin_status == target_status:
                return
            ticket.save(update_fields=["status", "update_at"])

        # 执行状态更新钩子函数
        self.ticket_status_trigger(origin_status, target_status)

    def ticket_status_trigger(self, origin_status, target_status):
        """单据状态更新后的钩子函数。注：如果钩子函数非关键链路，请异步发起"""

        # 上报单据状态流转事件，针对任务运行、成功、失败、终止状态上报
        if target_status in audit_ticket_status:
            add_ticket_audit_event.apply_async(args=(self.ticket.id,))

        # 单据状态变更后，发送通知。
        # 忽略运行中：流转到内置任务无需通知，待继续在todo创建时才触发通知
        # 忽略待补货：到资源申请节点，单据状态总会流转为待补货，但是只有待补货todo创建才触发通知
        # 忽略审批：创建itsm单据后，发送通知
        if target_status not in [TicketStatus.RUNNING, TicketStatus.RESOURCE_REPLENISH, TicketStatus.APPROVE]:
            notify.send_msg.apply_async(args=(self.ticket.id,))

        # 如果是待下架单据，正常结束要联动回收主机
        is_recycle = self.ticket.ticket_type in BuilderFactory.recycle_ticket_type
        recycle_terminal_status = target_status == TicketStatus.SUCCEEDED or (
            self.ticket.ticket_type == TicketType.EXEC_HOST_DESTROY
            and target_status in (TicketStatus.TERMINATED, TicketStatus.REVOKED)
        )
        if is_recycle and recycle_terminal_status:
            if self.ticket.ticket_type == TicketType.EXEC_HOST_DESTROY:
                from backend.flow.plugins.components.collections.common.exec_host.destroy_meta import (
                    collect_exec_host_destroy_recycle_hosts,
                )

                recycle_hosts = collect_exec_host_destroy_recycle_hosts(self.ticket.id)
            else:
                if hasattr(self.ticket, "refresh_from_db"):
                    self.ticket.refresh_from_db(fields=["details"])
                recycle_hosts = self.ticket.details.get("recycle_hosts", [])
            create_recycle_ticket.apply_async(args=(self.ticket.id, recycle_hosts, TicketType.RECYCLE_OLD_HOST))

        # DTS 迁移整单成功后再挂销毁单（与主从迁移「单据完成后挂回收」同时机，不走 inner post_callback）
        if target_status == TicketStatus.SUCCEEDED:
            from backend.ticket.builders.mysql.dts.mysql_dts_tickets import DTS_MIGRATE_TICKET_TYPES

            if self.ticket.ticket_type in DTS_MIGRATE_TICKET_TYPES:
                create_dts_destroy_after_migrate.apply_async(args=(self.ticket.id,))

        # 新机回档单据的最后一个人工确认节点执行通过后，自动发起构造回档切换单据
        if target_status == TicketStatus.SUCCEEDED:
            if self.ticket.ticket_type == TicketType.TENDBCLUSTER_ROLLBACK_NEW_HOST:
                create_tendb_rollback_switch.apply_async(args=(self.ticket.id,))
            elif self.ticket.ticket_type == TicketType.MYSQL_ROLLBACK_NEW_HOST:
                create_mysql_rollback_switch.apply_async(args=(self.ticket.id,))

        # 如果是部署类单据，异常终止要联动回收主机
        # 新机构造回档类单据的机器回收属于集群下架范畴，源集群/目标集群是否保留由用户自己决定，这里不做自动回收
        recycle_skip_ticket_types = [
            TicketType.TENDBCLUSTER_ROLLBACK_NEW_HOST,
            TicketType.MYSQL_ROLLBACK_NEW_HOST,
        ]
        is_apply = self.ticket.ticket_type in BuilderFactory.apply_ticket_type
        need_recycle = is_apply and self.ticket.ticket_type not in recycle_skip_ticket_types
        if target_status == TicketStatus.TERMINATED and need_recycle:
            create_recycle_ticket.apply_async(args=(self.ticket.id, [], TicketType.RECYCLE_APPLY_HOST))

        # 如果是集群的禁用、启动、删除、sqlserver重置则处理相对应代办操作
        if (
            self.ticket.ticket_type in BuilderFactory.ticket_type__cluster_phase
            and target_status == TicketStatus.SUCCEEDED
        ):
            create_cluster_todo.apply_async(
                args=(self.ticket.id, BuilderFactory.ticket_type__cluster_phase[self.ticket.ticket_type])
            )

        # 如果是部署集群单据，则下发监控大盘
        if self.ticket.ticket_type in CLUSTER_APPLY_TICKET_TO_CLUSTER_TYPE and target_status == TicketStatus.SUCCEEDED:
            # redis类型的集群部署的details中有cluster_type字段 其它类型的部署都是一对一的，从map映射中获取
            cluster_type = self.ticket.details.get("cluster_type") or CLUSTER_APPLY_TICKET_TO_CLUSTER_TYPE.get(
                self.ticket.ticket_type
            )
            bk_biz_id = self.ticket.bk_biz_id
            create_monitor_grafana.apply_async(args=(bk_biz_id, cluster_type))

        # 如果需要发送交付结果
        if self.ticket.config.get("send_msg_config", {}).get("is_send") and target_status == TicketStatus.SUCCEEDED:
            send_ticket_delivery_info.apply_async(args=(self.ticket.id,))
