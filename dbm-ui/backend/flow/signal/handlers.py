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

from django.utils import timezone
from django.utils.translation import gettext as _

from backend import env
from backend.dbm_aiagent.agent.constants import FLOW_LOG_AI_ANALYSIS_KEY
from backend.flow.consts import StateType
from backend.flow.engine.bamboo.engine import BambooEngine
from backend.flow.models import FlowNode, FlowTree
from backend.flow.signal.callback_map import call_ticket_handler
from backend.ticket.constants import FLOW_FINISHED_STATUS, FlowCallbackType, FlowType, TicketFlowStatus
from backend.ticket.flow_manager.manager import TicketFlowManager
from backend.ticket.models import Ticket
from backend.utils.redis import RedisConn

logger = logging.getLogger("flow")


def post_set_state_signal_handler(sender, node_id, to_state, version, root_id, *args, **kwargs):
    engine = BambooEngine(root_id=root_id)
    pipeline_states = engine.get_pipeline_states().data

    now = timezone.now()
    logger.debug(_("【状态信号捕获】{} root_id={}, node_id={}, status:{}").format(now, root_id, node_id, to_state))
    if to_state == StateType.RUNNING:
        # 记录开始时间
        FlowNode.objects.filter(root_id=root_id, node_id=node_id).update(started_at=now)

    if to_state == StateType.FAILED and env.ENABLE_DBM_AI:
        # 任务失败加入失败队列，进行AI日志分析
        RedisConn.sadd(FLOW_LOG_AI_ANALYSIS_KEY, root_id)

    FlowNode.objects.filter(root_id=root_id, node_id=node_id).update(
        version_id=version, status=to_state, updated_at=now
    )
    try:
        tree = FlowTree.objects.defer("tree").get(root_id=root_id)
    except FlowTree.DoesNotExist:
        logger.debug(_("【状态信号捕获】未查找到FlowTree root_id={}").format(root_id))
        return

    # 流转当前的flow状态
    origin_tree_status = tree.status
    # 如果当前节点或者流程已失败，则状态为失败
    if to_state == StateType.FAILED or pipeline_states[root_id]["state"] == StateType.FAILED:
        target_tree_status = StateType.FAILED
    # 如果流程已撤销，则状态为撤销
    elif pipeline_states[root_id]["state"] == StateType.REVOKED:
        target_tree_status = StateType.REVOKED
    # 如果当前节点和流程都已完成，则状态为完成
    elif to_state == StateType.FINISHED and pipeline_states[root_id]["state"] == StateType.FINISHED:
        target_tree_status = StateType.FINISHED
    # 如果当前节点已完成，流程不处于完成态，则状态为进行
    elif to_state == StateType.FINISHED and pipeline_states[root_id]["state"] != StateType.FINISHED:
        target_tree_status = StateType.RUNNING
    else:
        target_tree_status = to_state

    # 如果状态发生改变，则触发单据回调和污点池转移
    if origin_tree_status != target_tree_status:
        try:
            # 更新flow tree和inner flow的状态，仅更新状态字段避免重写大体积 tree JSON
            tree.updated_at, tree.status = now, target_tree_status
            tree.save(update_fields=["status", "updated_at"])
            if target_tree_status in (StateType.FINISHED, StateType.FAILED, StateType.REVOKED):
                try:
                    from backend.exec_host.allocator import ExecHostAllocator

                    ExecHostAllocator.release_by_root_id(root_id)
                except Exception as release_err:  # pylint: disable=broad-except
                    logger.warning(_("释放 ExecHost 槽位失败 root_id={}, err={}").format(root_id, release_err))
            callback_ticket(tree.uid, root_id)
        except Exception as e:  # pylint: disable=broad-except
            logger.debug(_("【状态信号捕获】污点池处理/回调单据 发生错误，错误信息{}").format(e))
            return

    # 针对不同类型单据，调用个性化方法
    # 所有不同类型传入的参数这里是一致的
    # 注：SQL 执行耗时入队（IMPORT_SQLFILE 类单据）通过装饰器风格收敛在
    #     backend.flow.signal.sql_exec_duration_handler 中按 ticket_type 自动派发。
    logger.info("call_ticket_handler execute")
    call_ticket_handler(
        ticket_type=tree.ticket_type, node_id=node_id, root_id=root_id, ticket_id=tree.uid, status=to_state
    )


def callback_ticket(ticket_id, root_id):
    """回调单据以进行后续的步骤"""
    try:
        ticket = Ticket.objects.get(id=ticket_id)
        manager = TicketFlowManager(ticket=ticket)
    except (Ticket.DoesNotExist, ValueError):
        return

    # 初始化结束后，流转为当前流程
    current_flow = ticket.current_flow()
    inner_flow_obj = manager.get_ticket_flow_cls(current_flow.flow_type)(flow_obj=current_flow)
    inner_flow_status = inner_flow_obj.status

    # 在inner flow执行成功的情况下，获取flow的缓存数据
    if inner_flow_status == TicketFlowStatus.SUCCEEDED:
        from backend.flow.plugins.components.collections.common.base_service import BaseService

        BaseService.get_flow_output(flow=current_flow)

    # 在认为inner flow执行结束情况下，执行inner flow的后继动作
    if inner_flow_status not in [TicketFlowStatus.PENDING, TicketFlowStatus.RUNNING]:
        inner_flow_obj.callback(callback_type=FlowCallbackType.POST_CALLBACK.value)

    # 如果flow type的类型为快速任务，则跳过callback
    if current_flow.flow_type == FlowType.QUICK_INNER_FLOW:
        return

    if current_flow.flow_obj_id == root_id and inner_flow_status in FLOW_FINISHED_STATUS:
        manager.run_next_flow()
