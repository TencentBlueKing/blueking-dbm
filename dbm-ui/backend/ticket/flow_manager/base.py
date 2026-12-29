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
import traceback
from abc import ABC, abstractmethod
from functools import reduce
from typing import Any, Optional, Union

from django.db import transaction
from django.db.models import Q
from django.utils.translation import gettext as _

from backend import env
from backend.constants import DEFAULT_SYSTEM_USER
from backend.ticket import constants
from backend.ticket.builders.common.base import fetch_cluster_ids, fetch_instance_ids
from backend.ticket.constants import (
    FLOW_FINISHED_STATUS,
    FLOW_NOT_EXECUTE_STATUS,
    FLOW_TASK_TYPES,
    FLOW_TYPE__EXPIRE_TYPE_CONFIG,
    TICKET_EXPIRE_DEFAULT_CONFIG,
    FlowContext,
    FlowErrCode,
    FlowTypeConfig,
    TicketFlowStatus,
    TodoStatus,
)
from backend.ticket.flow_config import expire_days_to_hours
from backend.ticket.models import ClusterOperateRecord, Flow, InstanceOperateRecord, TicketFlowsConfig, Todo

logger = logging.getLogger("root")


class BaseTicketFlow(ABC):
    def __init__(self, flow_obj: Flow):
        self.ticket = flow_obj.ticket
        self.flow_obj = flow_obj

    @property
    def status(self) -> str:
        """查询对应流程的状态，并转化为统一的status状态返回"""

        if self.flow_obj.status in FLOW_FINISHED_STATUS:
            # 如果flow的状态已经处于跳过，成功，则直接返回
            return self.flow_obj.status

        if self.flow_obj.status in [TicketFlowStatus.REVOKED, TicketFlowStatus.TERMINATED]:
            # 如果flow的状态已经被撤销、终止，则直接返回
            return self.flow_obj.status

        if self.flow_obj.err_msg:
            # 如果flow的状态包含错误信息，则是saas侧出错，当前的flow流程直接返回失败
            # 注意：这里不能直接根据flow的状态为失败就进行返回，有可能是pipeline跳过失败的操作
            # 如果是任务流程(inner_flow)，则进入子status处理
            if self.flow_obj.flow_type in FLOW_TASK_TYPES:
                return self._status

            return TicketFlowStatus.FAILED

        if self.flow_obj.status in [TicketFlowStatus.RUNNING, TicketFlowStatus.FAILED]:
            # ticket flow 创建成功，查询对应状态
            # 1. 如果是running状态，则查询对应子flow的status
            # 2. 如果是failed状态，但不包含err_msg，说明是异步任务导致的(inner flow)，也要查询对应状态(因为存在重试可能)
            return self._status

        if not self.flow_obj.flow_obj_id:
            # 任务流程未创建时未PENDING状态
            return constants.TicketFlowStatus.PENDING

        # 其他情况暂时认为在PENDING状态
        return TicketFlowStatus.PENDING

    @property
    def start_time(self) -> Optional[str]:
        """开始时间"""
        if self.flow_obj.status not in FLOW_NOT_EXECUTE_STATUS:
            return self._start_time

        return None

    @property
    def end_time(self) -> Optional[str]:
        """结束时间"""
        if self.flow_obj.status not in FLOW_NOT_EXECUTE_STATUS:
            return self._end_time

        return None

    @property
    def url(self) -> str:
        """查询对应流程的状态，并转化为统一的status状态返回"""

        # 如果有错误信息(saas侧失败)或者处于未执行状态，则默认不允许跳转
        if self.flow_obj.status not in FLOW_NOT_EXECUTE_STATUS and not self.flow_obj.err_msg:
            return self._url

        return ""

    @property
    def summary(self) -> str:
        if self.flow_obj.err_msg:
            return self.flow_obj.err_msg

        if self.flow_obj.status == TicketFlowStatus.SKIPPED:
            return _("{}流程已跳过").format(self.flow_obj.flow_alias)

        if self.flow_obj.status != TicketFlowStatus.PENDING:
            return self._summary

        return ""

    @transaction.atomic
    def check_flow_ack(self):
        """确认flow是首次执行，用于避免重复执行"""
        flow = Flow.objects.select_for_update().get(id=self.flow_obj.id)
        if flow.context.get("ack"):
            logger.error(f"[{flow.ticket.id}] flow[{flow.flow_obj_id}]-{flow.flow_alias} already run, skip...")
            return True
        flow.context["ack"] = True
        flow.save(update_fields=["context"])
        return False

    def run_error_status_handler(self, err: Exception):
        """run异常处理，更新失败状态和错误信息"""
        err_code = FlowErrCode.get_err_code(err, self.flow_obj.retry_type)
        self.flow_obj.err_msg = f"{err}, traceback: {traceback.format_exc()}"
        self.flow_obj.err_code = err_code
        # 更新flow和ticket的错误信息
        self.flow_obj.status = TicketFlowStatus.FAILED
        self.flow_obj.save(update_fields=["err_code", "err_msg", "status", "update_at"])

        # 如果是自动重试，则认为flow和ticket都在执行，否则打印异常的堆栈
        if err_code == FlowErrCode.AUTO_EXCLUSIVE_ERROR.value:
            self.run_status_handler(flow_obj_id=self.flow_obj.flow_obj_id)
        else:
            logger.error(traceback.format_exc())

        # 记录AI错误日志分析。任务按 flow_obj_id 查 Flow 并写入结果，不能传 Flow 主键。
        if env.ENABLE_DBM_AI and self.flow_obj.flow_obj_id:
            from backend.dbm_aiagent.agent.services.log_analysis.tasks import ticket_flow_log_ai_analysis

            ticket_flow_log_ai_analysis.apply_async(args=(self.flow_obj.flow_obj_id,))

    def run_status_handler(self, flow_obj_id: str):
        """run成功时，更新相关状态为RUNNING中"""
        self.flow_obj.flow_obj_id = flow_obj_id
        self.flow_obj.status = TicketFlowStatus.RUNNING
        self.flow_obj.save(update_fields=["flow_obj_id", "status", "update_at"])

    def init_flow_context(self):
        # 清空流程上下文，但保留 next_flow 指针，避免改单插入节点后重试丢失流程顺序
        next_flow = self.flow_obj.context.get(FlowContext.NEXT_FLOW.value)
        self.flow_obj.context = {"ack": False}
        if next_flow:
            self.flow_obj.context[FlowContext.NEXT_FLOW.value] = next_flow

    def flush_error_status_handler(self):
        """重试刷新错误节点，更新相关状态，剔除错误信息"""
        self.flow_obj.err_msg = self.flow_obj.err_code = None
        self.flow_obj.status = TicketFlowStatus.RUNNING
        self.init_flow_context()
        self.flow_obj.save(update_fields=["err_msg", "status", "err_code", "update_at", "context"])

    def flush_revoke_status_handler(self, operator, remark=""):
        """终止节点，更新相关状态和错误信息"""
        self.flow_obj.status = TicketFlowStatus.TERMINATED
        self.flow_obj.context.update(remark=remark)
        # 系统终止认为是超时
        if operator == DEFAULT_SYSTEM_USER:
            self.flow_obj.err_code = FlowErrCode.SYSTEM_TERMINATED_ERROR
            expire_days = self.get_current_config_expire_time()
            self.flow_obj.context[FlowContext.EXPIRE_TIME_HOURS] = expire_days_to_hours(expire_days)
        else:
            self.flow_obj.err_code = FlowErrCode.GENERAL_ERROR
        self.flow_obj.save(update_fields=["status", "err_code", "context", "update_at"])
        # 更新操作者
        self.ticket.updater = operator
        self.ticket.save(update_fields=["updater"])

    def get_current_config_expire_time(self):
        """获取当前配置的flow过期时间"""
        if self.flow_obj.flow_type not in FLOW_TYPE__EXPIRE_TYPE_CONFIG:
            return -1
        config = TicketFlowsConfig.get_config(ticket_type=self.ticket.ticket_type).configs
        expire_config = config.get(FlowTypeConfig.EXPIRE_CONFIG, TICKET_EXPIRE_DEFAULT_CONFIG)
        expire_type = FLOW_TYPE__EXPIRE_TYPE_CONFIG[self.flow_obj.flow_type]
        return expire_config.get(expire_type, TICKET_EXPIRE_DEFAULT_CONFIG[expire_type])

    def create_operate_records(self, object_key, record_model, object_ids):
        """
        写入操作记录的通用方法
        每一轮flow在running时，需要更新当前集群的record.flow为当前flow，为新出现的集群增加record(如定点回档包含了新出现的集群)
        """
        import operator

        if not object_ids:
            return

        record_filter = reduce(operator.or_, [Q(**{object_key: id, "ticket": self.ticket}) for id in object_ids])
        # 修改当前的flow引用，并批量更新
        to_update_records = record_model.objects.filter(record_filter)
        for record in to_update_records:
            record.flow = self.flow_obj
        record_model.objects.bulk_update(to_update_records, fields=["flow"])

        # 创建新加入的record，并批量创建
        object_ticket_tuples = list(to_update_records.values_list(object_key, "ticket"))
        # 注意都转成int
        object_ticket_tuples = list(map(lambda x: (int(x[0]), int(x[1])), object_ticket_tuples))
        to_create_records = [
            record_model(
                **{object_key: obj_id, "flow": self.flow_obj, "ticket": self.ticket, "creator": self.ticket.creator}
            )
            for obj_id in object_ids
            if (obj_id, self.ticket.id) not in object_ticket_tuples
        ]
        record_model.objects.bulk_create(to_create_records)

    def create_cluster_operate_records(self):
        """写入集群操作记录"""
        obj_ids = list(set(fetch_cluster_ids(self.flow_obj.details) + fetch_cluster_ids(self.ticket.details)))
        self.create_operate_records(object_key="cluster_id", record_model=ClusterOperateRecord, object_ids=obj_ids)

    def create_instance_operate_records(self):
        """写入实例的操作记录"""
        obj_ids = list(set(fetch_instance_ids(self.flow_obj.details) + fetch_instance_ids(self.ticket.details)))
        self.create_operate_records(object_key="instance_id", record_model=InstanceOperateRecord, object_ids=obj_ids)

    def run(self):
        """执行流程并记录流程对象ID"""
        if self.check_flow_ack():
            return
        try:
            flow_obj_id = self._run()
        except Exception as err:  # pylint: disable=broad-except
            self.run_error_status_handler(err)
            return
        try:
            self.create_cluster_operate_records()
            self.create_instance_operate_records()
        except Exception as err:  # pylint: disable=broad-except
            logger.warning("create operate record error, {}".format(err))

        self.run_status_handler(flow_obj_id)

    def retry(self):
        """重试当前的flow节点（默认只能重新执行错误节点）"""
        return self._retry()

    def revoke(self, operator, remark=""):
        """终止当前flow节点，终止后不允许重试"""
        return self._revoke(operator, remark)

    @property
    @abstractmethod
    def _status(self) -> str:
        pass

    @property
    @abstractmethod
    def _end_time(self) -> Optional[str]:
        pass

    @property
    @abstractmethod
    def _url(self) -> str:
        pass

    @property
    @abstractmethod
    def _summary(self) -> str:
        pass

    @staticmethod
    @abstractmethod
    def _run() -> Union[int, str]:
        """创建对应流程，返回流程对象ID"""
        pass

    @property
    @abstractmethod
    def _start_time(self) -> str:
        pass

    def _retry(self) -> Any:
        # 清空错误信息, 默认重跑run
        self.flush_error_status_handler()
        self.run()

    def _revoke(self, operator, remark="") -> Any:
        from backend.ticket.authz import assert_todo_action
        from backend.ticket.todos import TodoActionType, TodoActorFactory

        todos = list(Todo.objects.filter(ticket=self.ticket, flow=self.flow_obj, status=TodoStatus.TODO))
        # 先按终止前的单据状态完成待办权限校验：任一待办无权限则整体拒绝，
        # 避免先改状态后校验失败导致流程已终止但待办残留
        for todo in todos:
            assert_todo_action(todo, operator, TodoActionType.TERMINATE)

        # 刷新flow和单据状态 --> 终止
        self.flush_revoke_status_handler(operator, remark)

        # 停止相关联的todo（流程已置为终止，级联关闭不再重复校验权限）
        for todo in todos:
            TodoActorFactory.actor(todo).process(
                operator, TodoActionType.TERMINATE, params={"remark": remark}, check_permission=False
            )
