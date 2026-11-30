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

from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from backend.db_meta.enums.cluster_type import ClusterType
from backend.db_meta.models import Cluster
from backend.db_periodic_task.models import MySQLBackupRecoverTask, TaskPhase
from backend.db_report.enums import ReportStateType
from backend.dbm_aiagent.mcp_tools.common.auth_parser.base import auth_parse_bizs, auth_parse_taskflow
from backend.dbm_aiagent.mcp_tools.common.impl.taskflow_error_log import get_taskflow_error_logs
from backend.dbm_aiagent.mcp_tools.common.impl.taskflow_running_nodes import get_running_nodes_with_duration
from backend.dbm_aiagent.mcp_tools.common.serializers.taskflow_log_query import (
    FailedTaskflowListInputSerializer,
    FailedTaskflowListOutputSerializer,
    TaskflowErrorLogOutputSerializer,
    TaskflowLogQueryInputSerializer,
)
from backend.dbm_aiagent.mcp_tools.common.serializers.taskflow_running_nodes import (
    TaskflowRunningNodesInputSerializer,
    TaskflowRunningNodesOutputSerializer,
)
from backend.dbm_aiagent.mcp_tools.constants import DBMMCPTags, DBMMcpTools
from backend.dbm_aiagent.mcp_tools.decorators import mcp_tools_api_decorator
from backend.dbm_aiagent.mcp_tools.views import McpToolsViewSet
from backend.flow.consts import StateType
from backend.flow.models import FlowTree
from backend.iam_app.handlers.drf_perm.mcp import McpBizManageOrDbaPermission, McpTaskflowDetailPermission
from backend.ticket.constants import TicketType

logger = logging.getLogger("root")


class TaskflowQueryMcpToolsViewSet(McpToolsViewSet):
    @staticmethod
    def _check_clusters_in_flow_biz(root_id: str, cluster_ids: list):
        """
        历史耗时对比的 cluster_ids 必须与任务同业务，避免借此读取其他业务的历史任务。
        无 FlowTree 的任务已在鉴权层限定为 DBA，这里不再校验。
        """
        flow = FlowTree.objects.filter(root_id=root_id).only("bk_biz_id").first()
        if not flow:
            return
        target_ids = set(cluster_ids)
        biz_cluster_count = Cluster.objects.filter(id__in=target_ids, bk_biz_id=flow.bk_biz_id).count()
        if biz_cluster_count != len(target_ids):
            raise PermissionDenied(_("cluster_ids 必须属于任务所在业务 {}").format(flow.bk_biz_id))

    @mcp_tools_api_decorator(
        description=str(_("根据任务 root_id 查询最后一个失败节点的错误日志")),
        request_slz=TaskflowLogQueryInputSerializer,
        response_slz=TaskflowErrorLogOutputSerializer,
        tags=[DBMMCPTags.READ],
        permission_classes=[McpTaskflowDetailPermission],
        mcp_auth_parser=auth_parse_taskflow,
        mcp=[DBMMcpTools.TASKFLOW_QUERY],
        name_prefix="taskflow_query",
    )
    def get_taskflow_error_logs(self, request, *args, **kwargs):
        root_id = self.get_param("root_id")
        result = get_taskflow_error_logs(root_id)
        return Response(result)

    @mcp_tools_api_decorator(
        description=str(
            _(
                "根据任务 root_id 查询正在运行的节点及其耗时。可选传入 worker_subprocess_id 精确过滤主任务子流程下的节点，不传则查询所有节点。"
                "支持开启历史耗时对比(enable_historical_comparison=True + cluster_ids)，"
                "通过同集群同类型历史单据的入参相似度匹配，返回每个运行节点的历史耗时基准数据。"
            )
        ),
        request_slz=TaskflowRunningNodesInputSerializer,
        response_slz=TaskflowRunningNodesOutputSerializer,
        tags=[DBMMCPTags.READ],
        permission_classes=[McpTaskflowDetailPermission],
        mcp_auth_parser=auth_parse_taskflow,
        mcp=[DBMMcpTools.TASKFLOW_QUERY],
        name_prefix="taskflow_query",
    )
    def get_running_nodes_with_duration(self, request, *args, **kwargs):
        root_id = self.get_param("root_id")
        worker_subprocess_id = self.get_param("worker_subprocess_id") or None
        enable_historical_comparison = self.get_param("enable_historical_comparison") or False
        cluster_ids = self.get_param("cluster_ids") or None
        if cluster_ids:
            self._check_clusters_in_flow_biz(root_id, cluster_ids)
        result = get_running_nodes_with_duration(
            root_id=root_id,
            worker_subprocess_id=worker_subprocess_id,
            enable_historical_comparison=enable_historical_comparison,
            cluster_ids=cluster_ids,
        )
        return Response(result)

    @mcp_tools_api_decorator(
        description=str(_("根据日期范围和单据类型查询失败的任务流 root_id 列表；传入 bk_biz_id 只返回该业务任务，不传则仅 DBA 可调用")),
        request_slz=FailedTaskflowListInputSerializer,
        response_slz=FailedTaskflowListOutputSerializer,
        tags=[DBMMCPTags.READ],
        permission_classes=[McpBizManageOrDbaPermission],
        mcp_auth_parser=auth_parse_bizs,
        mcp=[DBMMcpTools.TASKFLOW_QUERY],
        name_prefix="taskflow_query",
    )
    def list_failed_taskflow(self, request, *args, **kwargs):
        start_time = self.get_param("start_time")
        end_time = self.get_param("end_time")
        ticket_types = self.get_param("ticket_types")
        bk_biz_id = self.get_param("bk_biz_id")

        root_ids = []

        has_exercise = ticket_types and TicketType.MYSQL_ROLLBACK_EXERCISE.value in ticket_types
        other_types = (
            [t for t in ticket_types if t != TicketType.MYSQL_ROLLBACK_EXERCISE.value] if ticket_types else []
        )

        if has_exercise:
            exercise_qs = MySQLBackupRecoverTask.objects.filter(
                create_at__gte=start_time,
                create_at__lte=end_time,
                phase=TaskPhase.DONE,
                state=ReportStateType.ABNORMAL.value,
                cluster_type__in=[ClusterType.TenDBHA, ClusterType.TenDBCluster],
            ).exclude(task_id="")
            if bk_biz_id:
                # 演练任务的 bk_biz_id 是演练业务，按备份来源集群所属业务过滤
                biz_cluster_ids = Cluster.objects.filter(bk_biz_id=bk_biz_id).values_list("id", flat=True)
                exercise_qs = exercise_qs.filter(cluster_id__in=biz_cluster_ids)
            root_ids.extend(exercise_qs.values_list("task_id", flat=True))

        # 当 ticket_types 为空（查全部）或存在非 MYSQL_ROLLBACK_EXERCISE 的类型时，查询 FlowTree
        if not ticket_types or other_types:
            qs = FlowTree.objects.filter(
                status=StateType.FAILED,
                created_at__gte=start_time,
                created_at__lte=end_time,
            )
            if bk_biz_id:
                qs = qs.filter(bk_biz_id=bk_biz_id)
            if ticket_types:
                # 排除 MYSQL_ROLLBACK_EXERCISE，避免与上方查询重复
                qs = qs.filter(ticket_type__in=other_types)
            else:
                # 查全部时，排除 MYSQL_ROLLBACK_EXERCISE（已通过 MySQLBackupRecoverTask 查询）
                qs = qs.exclude(ticket_type=TicketType.MYSQL_ROLLBACK_EXERCISE.value)
            root_ids.extend(qs.values_list("root_id", flat=True))

        return Response({"root_ids": list(set(root_ids))})
