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
import importlib
import logging
import signal
import uuid
from datetime import datetime
from typing import Any, Dict, Union

from celery import current_app
from django.db import transaction
from django.utils.translation import gettext as _

from backend import env
from backend.bk_dataview.prometheus import metrics
from backend.bk_dataview.prometheus.handlers import pipeline_build_label_func, setup_histogram
from backend.db_meta.exceptions import ClusterExclusiveOperateException
from backend.db_meta.models import Cluster
from backend.db_meta.models.mysql_dts import MysqlDtsInfo
from backend.db_meta.models.sqlserver_dts import SqlserverDtsInfo
from backend.db_services.cmdb.biz import get_hcm_apply_resource_biz
from backend.flow.models import FlowTree
from backend.ticket import constants
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.common.base import fetch_cluster_ids
from backend.ticket.constants import (
    BAMBOO_STATE__TICKET_STATE_MAP,
    INNER_FLOW_TODO_STATUS_MAP,
    FlowCallbackType,
    FlowContext,
    FlowErrCode,
    TicketFlowStatus,
    TicketType,
    TodoStatus,
    TodoType,
)
from backend.ticket.flow_manager.base import BaseTicketFlow
from backend.ticket.models import Flow, Todo
from backend.ticket.tasks.ticket_tasks import async_run_flow
from backend.ticket.todos import BaseTodoContext
from backend.utils.basic import generate_root_id
from backend.utils.local import local
from backend.utils.time import datetime2str

logger = logging.getLogger("root")

# 这些单据在 inner 启动时预占 MysqlDtsInfo.ToDo。中止或预占后失败必须把 ToDo 收掉，
# 因为此时经常还没有 pipeline，REVOKED 信号不会发出。
_MYSQL_DTS_MIGRATE_TICKET_TYPES = (
    TicketType.MYSQL_DTS_DATA_MIGRATE,
    TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO,
    TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME,
    TicketType.TENDBCLUSTER_DTS_DATA_MIGRATE,
    TicketType.TENDBCLUSTER_DTS_DATA_MIGRATE_RENAME,
)


class InnerFlowDataClass:
    def __init__(self, func):
        self.func_name = func.__name__
        self.class_name = func.__qualname__.split(".")[0]
        self.module = func.__module__

    def to_dict(self) -> Dict[str, str]:
        return {"func_name": self.func_name, "class_name": self.class_name, "module": self.module}


class InnerFlow(BaseTicketFlow):
    """内置任务流程，对应 backend.flow 中编排的任务"""

    def __init__(self, flow_obj: Flow):
        self.root_id = flow_obj.flow_obj_id
        super().__init__(flow_obj=flow_obj)

    @property
    def flow_tree(self) -> FlowTree:
        # 查询 bamboo pipeline 的状态树
        if getattr(self, "_flow_tree", None):
            return self._flow_tree

        try:
            # 仅使用状态与时间字段，不加载大体积 tree JSON
            _flow_tree = FlowTree.objects.defer("tree").get(root_id=self.root_id, is_expired=False)
        except FlowTree.DoesNotExist:
            _flow_tree = None

        setattr(self, "_flow_tree", _flow_tree)
        return _flow_tree

    @property
    def _start_time(self) -> Union[str, datetime]:
        # 如果存在flow tree则根据flow tree的时间为准，否则根据单据时间
        if self.flow_tree:
            return datetime2str(self.flow_tree.created_at)

        return self.flow_obj.create_at

    @property
    def _end_time(self) -> Union[str, datetime]:
        if self.flow_tree:
            return datetime2str(self.flow_tree.updated_at)

        return self.flow_obj.update_at

    @property
    def _summary(self) -> str:
        status = self.flow_obj.status
        return _("任务{status_display}").format(status_display=constants.TicketFlowStatus.get_choice_label(status))

    @property
    def _status(self) -> str:
        # 如果是自动重试互斥错误，则返回RUNNING状态
        if self.flow_obj.err_msg and self.flow_obj.err_code == FlowErrCode.AUTO_EXCLUSIVE_ERROR:
            return TicketFlowStatus.RUNNING

        # 查询流程树状态，如果未找到则直接取flow_obj的status
        if not self.flow_tree:
            status = self.flow_obj.status
        else:
            status = BAMBOO_STATE__TICKET_STATE_MAP.get(self.flow_tree.status, constants.TicketFlowStatus.RUNNING)

        # 根据流程状态映射todo的状态
        self.set_inner_flow_todo(status)

        return self.flow_obj.update_status(status)

    @property
    def _url(self) -> str:
        if not self.flow_tree:
            return ""
        return f"{env.BK_SAAS_HOST}/{self.ticket.bk_biz_id}/task-history/detail/{self.root_id}"

    def set_inner_flow_todo(self, status):
        """更新任务流程的todo状态"""
        todo_status = INNER_FLOW_TODO_STATUS_MAP.get(status, TodoStatus.DONE_SUCCESS)
        with transaction.atomic():
            flow = Flow.objects.select_for_update().get(pk=self.flow_obj.pk)
            fail_todo = flow.todo_of_flow.filter(type=TodoType.INNER_FAILED).first()

            # 如果任务失败，且不存在todo，则创建一条
            if not fail_todo and todo_status == TodoStatus.TODO:
                Todo.objects.create(
                    name=_("【{}】单据任务执行失败，待处理").format(self.ticket.get_ticket_type_display()),
                    flow=flow,
                    ticket=self.ticket,
                    type=TodoType.INNER_FAILED,
                    context=BaseTodoContext(flow.id, self.ticket.id).to_dict(),
                    status=TodoStatus.TODO,
                )

            # 存在todo 且状态需要变更，则更新状态
            if fail_todo and fail_todo.status != todo_status:
                try:
                    local_request = local.request
                    operator = local_request.user.username if local_request else ""
                except (AttributeError, Exception):
                    operator = ""
                fail_todo.set_status(operator, todo_status)

    def _is_mysql_dts_precheck_flow(self) -> bool:
        """判断当前 InnerFlow 是否为 MySQL DTS 只读预检查节点。

        预检查节点与正式迁移节点共用同一张单据的 ticket_type，因此不能仅凭 ticket_type 决定是否预占 ToDo，
        需通过 controller_info.func_name 区分。
        """
        controller_info = (self.flow_obj.details or {}).get("controller_info") or {}
        return controller_info.get("func_name") == "mysql_dts_precheck_scene"

    def check_exclusive_operations(self):
        """判断执行互斥（包含两套相互独立的互斥检查）。

        1. 业务迁移记录互斥（SqlserverDtsInfo / MysqlDtsInfo.dts_info_clusive）：
           仅检查迁移记录表中的活跃状态，不联查 Ticket.status。
           对于 MySQL DTS 迁移单据：
           - 预检查 InnerFlow：仅做只读 dts_info_clusive() 检查，不提前写入 ToDo 占坑，
             避免后续资源池申请等待期白白锁死集群，或在非 InnerFlow 节点中止时残留 ToDo。
           - 正式迁移 InnerFlow：调用 check_exclusive_and_reserve() 原子预占 ToDo 并校验互斥，
             缩小 check→update_meta 并发窗口。
        2. 集群操作互斥（Cluster.handle_exclusive_operations）：
           基于 ClusterOperateRecord 与 ticket/exclusive_ticket.xlsx 矩阵校验。
        """
        # TODO: 目前来说，执行互斥对于同时提单或者同时重试的操作是防不住的。
        #  一种更好的实现机制是利用二阶段锁(利用select_for_update, 需要mysql 8.0后端)：
        #  1. 首先获取全局锁global key
        #  2. 然后获取与当前inner flow互斥操作的锁，具体格式为clusterid_ticket_key(在数据库落地记录)
        #  3. 然后释放全局锁
        #  4. 执行后台任务，后台任务执行完成以后，释放互斥锁(即在数据库删掉对应记录)
        #  考虑：如果单纯是为了防住同时操作，是不是设计一个全局锁就好了？
        ticket_type = self.ticket.ticket_type
        if ticket_type == TicketType.SQLSERVER_DISABLE.value or ticket_type in [
            TicketType.SQLSERVER_INCR_MIGRATE,
            TicketType.SQLSERVER_FULL_MIGRATE,
        ]:
            # 判断禁用、迁移集群跟迁移记录是否互斥
            SqlserverDtsInfo.dts_info_clusive(
                ticket_id=self.ticket.id, ticket_type=ticket_type, details=self.ticket.details
            )
        if ticket_type in _MYSQL_DTS_MIGRATE_TICKET_TYPES:
            if self._is_mysql_dts_precheck_flow():
                # 预检查阶段仅做只读互斥校验，不提前占坑
                MysqlDtsInfo.dts_info_clusive(
                    ticket_id=self.ticket.id,
                    ticket_type=ticket_type,
                    details=self.ticket.details,
                )
            else:
                # 正式迁移入口预占 ToDo + 互斥（ToDo/FullOnline），缩小 check→update_meta 并发窗口
                # rename 单按行推断 migrate_type，这里不整单写死
                if ticket_type == TicketType.MYSQL_DTS_DATA_MIGRATE:
                    migrate_type = "mysql_to_mysql"
                elif ticket_type == TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO:
                    migrate_type = "ha_to_cluster"
                elif ticket_type in (
                    TicketType.TENDBCLUSTER_DTS_DATA_MIGRATE,
                    TicketType.TENDBCLUSTER_DTS_DATA_MIGRATE_RENAME,
                ):
                    # 不能沿用 rename 留空按行推断：TenDBCluster 源不在推断函数支持范围内
                    migrate_type = "cluster_to_cluster"
                else:
                    migrate_type = ""
                MysqlDtsInfo.check_exclusive_and_reserve(
                    ticket_id=self.ticket.id,
                    ticket_type=ticket_type,
                    details=self.ticket.details,
                    bk_biz_id=self.ticket.bk_biz_id,
                    migrate_type=migrate_type,
                    creator=getattr(self.ticket, "creator", "") or "",
                )

        cluster_ids = fetch_cluster_ids(details=self.ticket.details)
        Cluster.handle_exclusive_operations(
            cluster_ids=cluster_ids, ticket_type=ticket_type, exclude_ticket_ids=[self.ticket.id]
        )

    def callback(self, callback_type: FlowCallbackType) -> None:
        """
        inner节点独有的钩子函数，执行前置/后继流程节点动作
        前置/后继动作可以被子流程继承重写，默认是调用ParamBuilder的前置/后继方法
        """
        callback_info = self.flow_obj.details["callback_info"]
        callback_module = importlib.import_module(callback_info[f"{callback_type}_callback_module"])
        callback_class = getattr(callback_module, callback_info[f"{callback_type}_callback_class"])
        getattr(callback_class(self.ticket), f"{callback_type}_callback")()

    def _handle_exclusive_operations(self) -> None:
        """处理 InnerFlow 入口互斥校验。

        若 flow.context 中存在启用的 SKIP_EXCLUSIVE 标记，则记录告警日志并跳过本次入口互斥检查；
        否则按正常流程执行 check_exclusive_operations()。
        """
        self.flow_obj.refresh_from_db(fields=["context"])
        skip_info = (self.flow_obj.context or {}).get(FlowContext.SKIP_EXCLUSIVE.value)
        if isinstance(skip_info, dict) and skip_info.get("enabled"):
            logger.warning(f"flow[{self.flow_obj.id}] force skip exclusive operations check: {skip_info}")
            return
        self.check_exclusive_operations()

    def run(self) -> None:
        """inner flow执行流程"""
        if self.check_flow_ack():
            return
        # 获取or生成inner flow的root id
        root_id = self.flow_obj.flow_obj_id or generate_root_id()
        try:
            # 由于 _run 执行后可能会触发信号，导致 current_flow 的误判，因此需提前写入 flow_obj_id
            self.run_status_handler(root_id)
            # 判断执行互斥
            self._handle_exclusive_operations()
            # flow回调前置钩子函数
            self.callback(callback_type=FlowCallbackType.PRE_CALLBACK.value)
            # 根据单据类型决定：同步编排/异步编排
            if BuilderFactory.is_async_build_ticket(self.ticket.ticket_type):
                task_id = uuid.uuid4().hex
                self.flow_obj.refresh_from_db(fields=["context"])
                self.flow_obj.update_context(**{FlowContext.BUILD_TASK_ID.value: task_id})
                async_run_flow.apply_async(args=(self.flow_obj.id,), task_id=task_id)
            else:
                self._run()
        except (Exception, ClusterExclusiveOperateException) as err:  # pylint: disable=broad-except
            # 预占已提交。失败时信号不会把 ToDo 收成 Terminated，这里先释放占坑。
            self._release_mysql_dts_todo()
            self.run_error_status_handler(err)
            return
        else:
            # 记录inner flow的集群动作和实例动作
            self.create_cluster_operate_records()
            self.create_instance_operate_records()

    @setup_histogram([metrics.pipeline_tree_build_duration_histogram], labels=pipeline_build_label_func)
    def _run(self) -> None:
        # 创建并执行后台任务流程
        self.flow_obj.refresh_from_db()
        root_id = self.flow_obj.flow_obj_id
        flow_details = self.flow_obj.details

        controller_info = flow_details["controller_info"]
        controller_module = importlib.import_module(controller_info["module"])
        controller_class = getattr(controller_module, controller_info["class_name"])
        controller_inst = controller_class(root_id=root_id, ticket_data=flow_details["ticket_data"])

        return getattr(controller_inst, controller_info["func_name"])()

    def _retry(self) -> Any:
        super()._retry()

    def _release_mysql_dts_todo(self) -> None:
        """幂等释放本单仍处于 ToDo 的 MySQL DTS 占位记录（仅针对迁移单据类型）。"""
        if self.ticket.ticket_type not in _MYSQL_DTS_MIGRATE_TICKET_TYPES:
            return
        MysqlDtsInfo.release_todo_placeholders(ticket_id=self.ticket.id)

    def _revoke(self, operator, remark="") -> Any:
        from backend.db_services.taskflow.handlers import TaskFlowHandler

        # 编排任务ID在 flow 的 context 中
        # 需在刷新 context 之前取出来，否则会被 flush_revoke_status_handler 覆盖掉。
        build_task_id = self.flow_obj.context.get(FlowContext.BUILD_TASK_ID.value)
        # 没有 FlowTree 或树还在待创建时，不会发出 REVOKED，ToDo 占坑要在这里收掉。
        self._release_mysql_dts_todo()
        # 刷新flow和单据状态 --> 终止
        self.flush_revoke_status_handler(operator, remark)
        # 停止相关联的todo
        todos = Todo.objects.filter(ticket=self.ticket, flow=self.flow_obj, status=TodoStatus.TODO)
        todos.update(status=TodoStatus.DONE_FAILED, done_by=operator)
        # 终止正在运行的pipeline
        if FlowTree.objects.filter(root_id=self.flow_obj.flow_obj_id).exists():
            TaskFlowHandler(self.flow_obj.flow_obj_id).revoke_pipeline(operator, remark)
            return
        # 如果不存在flow tree，说明流程还在编排，则终止编排任务
        if build_task_id:
            current_app.control.revoke(build_task_id, terminate=True, signal=signal.SIGTERM)
            return


class QuickInnerFlow(InnerFlow):
    """
    内置快速任务流程
    只需要执行，不需要等待任务结果就可以进入下一个flow
    """

    @property
    def _status(self) -> str:
        return constants.TicketFlowStatus.SUCCEEDED

    @property
    def _summary(self) -> str:
        return _("该任务流程跳过，相关信息可在历史任务中查看")

    def run(self):
        # 执行任务
        super(QuickInnerFlow, self).run()

        # 跳过任务执行结果，直接进入下一流程
        from backend.ticket.flow_manager.manager import TicketFlowManager

        TicketFlowManager(ticket=self.ticket).run_next_flow()


class IgnoreResultInnerFlow(InnerFlow):
    """
    内置可忽略执行结果任务流程
    该任务流程只需要执行完毕，不需要关心执行结果便可以进入下一流程
    """

    @property
    def _summary(self) -> str:
        return _("(执行结果可忽略)任务状态: {status_display}").format(
            status_display=constants.TicketFlowStatus.get_choice_label(self._raw_status)
        )

    @property
    def _raw_status(self) -> str:
        return super(IgnoreResultInnerFlow, self)._status

    @property
    def _status(self) -> str:
        status = self._raw_status
        if status in [constants.TicketFlowStatus.FAILED, *constants.TICKET_FINISHED_STATUS_SET]:
            return constants.TicketFlowStatus.SUCCEEDED

        return status


class SimpleTaskFlow(InnerFlow):
    """
    内置简单任务流程。
    此任务通常跟集群无关，eg: 主机清理，资源导入等
    """

    def __init__(self, flow_obj: Flow):
        self.root_id = flow_obj.flow_obj_id
        super().__init__(flow_obj=flow_obj)

    def run(self) -> None:
        if self.check_flow_ack():
            return
        # 获取or生成inner flow的root id
        root_id = self.flow_obj.flow_obj_id or generate_root_id()
        self.run_status_handler(root_id)
        # 运行回收流程
        try:
            self.callback(callback_type=FlowCallbackType.PRE_CALLBACK.value)
            self._run()
        except Exception as err:  # pylint: disable=broad-except
            self.run_error_status_handler(err)

    def _run(self) -> None:
        return super()._run()


class HCMReplenishResourceTaskFlow(SimpleTaskFlow):
    """
    海磊资源申请专属任务流程
    """

    def run_lack_resource_status_handler(self, count, applied_count):
        self.flow_obj.err_code = FlowErrCode.HCM_APPLY_LACK_RESOURCE_ERROR.value
        self.flow_obj.err_msg = _("海磊资源申请不足，预期数量: {count}, 实际申请数量: {applied_count}").format(
            count=count, applied_count=applied_count
        )
        return TicketFlowStatus.FAILED

    @property
    def url(self) -> str:
        # 直接返回url构造(父类url方法因为有error msg会屏蔽路由跳转)
        return super()._url

    @property
    def _status(self) -> str:
        if not self.flow_tree:
            return self.flow_obj.status

        status = BAMBOO_STATE__TICKET_STATE_MAP.get(self.flow_tree.status) or constants.TicketFlowStatus.RUNNING
        if status != TicketFlowStatus.SUCCEEDED:
            return self.flow_obj.update_status(status)

        # 如果流程已完成，但是补货数量不及预期，则仍然失败
        count = self.ticket.details["count"]
        applied_count = len(self.flow_obj.output_data[0]["values"]) if self.flow_obj.output_data else 0
        # 更新补货错误信息
        if count != applied_count:
            status = self.run_lack_resource_status_handler(count, applied_count)

        # 更新todo状态和flow_obj状态
        self.set_inner_flow_todo(status)
        if self.flow_obj.status != status:
            self.flow_obj.status = status
            self.flow_obj.save()

        return status

    def _retry(self) -> Any:
        # 把flow_obj_id置空，则每次重试就会重新发起任务
        self.flow_obj.flow_obj_id = ""
        self.flow_obj.save(update_fields=["flow_obj_id"])
        super()._retry()

    def _revoke(self, operator, remark="") -> Any:
        from backend.components.hcm.client import HCMApi

        # 终止海磊申请单
        suborder_id = self.flow_obj.context.get("suborder_id")
        bk_biz_id = get_hcm_apply_resource_biz()
        if suborder_id:
            try:
                params = {"bk_biz_id": bk_biz_id, "suborder_id": [suborder_id]}
                HCMApi.update_ticket_apply_terminate(params, use_admin=True)
            except Exception as err:
                logger.error(_("终止海磊申请单失败: {}").format(err))
        super()._revoke(operator, remark)
