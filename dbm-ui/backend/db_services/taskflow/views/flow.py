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
import json
import logging

from django.http import HttpResponse
from django.utils.translation import gettext as _
from rest_framework.decorators import action
from rest_framework.response import Response

from backend import env
from backend.bk_web import viewsets
from backend.bk_web.swagger import common_swagger_auto_schema
from backend.db_services.dbbase.constants import IpSource
from backend.db_services.taskflow.handlers import TaskFlowHandler
from backend.db_services.taskflow.serializers import (
    BatchNodesSerializer,
    CallbackNodeSerializer,
    DownloadExcelSerializer,
    FlowTaskSerializer,
    GetSpecifiedNodeSerializer,
    NodeLogV2Serializer,
    NodeRecordSerializer,
    NodeSerializer,
    VersionSerializer,
)
from backend.db_services.taskflow.views.filters import TaskFlowFilter
from backend.flow.consts import StateType
from backend.flow.engine.bamboo.engine import BambooEngine
from backend.flow.models import FlowTree
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.dataclass.resources import ResourceEnum
from backend.iam_app.handlers.drf_perm.taskflow import TaskFlowListPermission, TaskFlowPermission
from backend.iam_app.handlers.permission import Permission
from backend.ticket.authz import TaskFlowAction, assert_taskflow_action
from backend.ticket.builders.common.base import fetch_host_ids
from backend.ticket.constants import TODO_RUNNING_STATUS, TodoType
from backend.ticket.flow_manager.manager import TicketFlowManager
from backend.ticket.models import Flow, Todo
from backend.ticket.serializers import TodoSerializer

logger = logging.getLogger("root")
SWAGGER_TAG = "taskflow"


class TaskFlowViewSet(viewsets.AuditedModelViewSet):
    lookup_field = "root_id"
    serializer_class = FlowTaskSerializer
    queryset = FlowTree.objects.all()
    filter_class = TaskFlowFilter

    action_permission_map = {
        ("list",): [TaskFlowListPermission()],
        # 操作类接口：仅校验登录态，权限统一由 authz.assert_taskflow_action 按单据角色/状态校验
        (
            "revoke_pipeline",
            "retry_node",
            "skip_node",
            "force_fail_node",
            "batch_retry_nodes",
            "batch_skip_nodes",
            "batch_force_fail_nodes",
        ): [],
    }
    default_permission_class = [TaskFlowPermission([ActionEnum.FLOW_DETAIL], ResourceEnum.TASKFLOW)]

    def get_queryset(self):
        if self.action != self.list.__name__:
            return super().get_queryset()

        return self.queryset

    @common_swagger_auto_schema(
        operation_summary=_("任务列表"),
        tags=[SWAGGER_TAG],
    )
    @Permission.decorator_permission_field(
        id_field=lambda d: d["root_id"],
        data_field=lambda d: d["results"],
        actions=[ActionEnum.FLOW_DETAIL],
        resource_meta=ResourceEnum.TASKFLOW,
    )
    @Permission.decorator_permission_field(
        id_field=lambda d: d["uid"],
        data_field=lambda d: d["results"],
        actions=[ActionEnum.TICKET_VIEW],
        resource_meta=ResourceEnum.TICKET,
    )
    def list(self, requests, *args, **kwargs):
        return super().list(requests, *args, **kwargs)

    @common_swagger_auto_schema(
        operation_summary=_("任务详情"),
        tags=[SWAGGER_TAG],
    )
    def retrieve(self, requests, *args, **kwargs):
        root_id = kwargs["root_id"]
        tree_states = BambooEngine(root_id=root_id).get_pipeline_tree_states()
        flow_info = super().retrieve(requests, *args, **kwargs).data

        # 补充获取业务和主机信息
        try:
            # 递归遍历字典，获取主机ID
            details = Flow.objects.get(flow_obj_id=root_id).details["ticket_data"]
            bk_biz_id, bk_host_ids = details["bk_biz_id"], fetch_host_ids(details)
            # 如果当前pipeline整在运行中，并且是从资源池拿取的机器，则bk_biz_id设置为DBA_APP_BK_BIZ_ID
            if flow_info["status"] != StateType.FINISHED and details.get("ip_source") == IpSource.RESOURCE_POOL:
                bk_biz_id = env.DBA_APP_BK_BIZ_ID
            flow_info.update(bk_host_ids=bk_host_ids, bk_biz_id=bk_biz_id)
        except Exception as e:
            # 如果没找到flow或者相关bk_host_id参数，则忽略
            logger.info("can not find related host, root_id: {} Exception: {} ".format(root_id, e))

        # 补充获取正在进行的todo
        todo_qs = Todo.objects.filter(
            flow__flow_obj_id=root_id, type=TodoType.INNER_APPROVE, status__in=TODO_RUNNING_STATUS
        )
        todos = TodoSerializer(todo_qs, many=True).data

        return Response({"flow_info": flow_info, "todos": todos, **tree_states})

    @common_swagger_auto_schema(
        operation_summary=_("撤销流程"),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=True)
    def revoke_pipeline(self, requests, *args, **kwargs):
        root_id = kwargs["root_id"]
        user = requests.user.username
        assert_taskflow_action(root_id, user, TaskFlowAction.TERMINATE_TASK)
        ticket_flow = Flow.objects.filter(flow_obj_id=root_id).first()
        # 如果存在flow，则利用flow的revoke
        if ticket_flow:
            manager = TicketFlowManager(ticket=ticket_flow.ticket)
            manager.get_ticket_flow_cls(ticket_flow.flow_type)(ticket_flow).revoke(user)
        else:
            TaskFlowHandler(root_id=root_id).revoke_pipeline(user)
        return Response()

    @common_swagger_auto_schema(
        operation_summary=_("重试节点"),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=True, serializer_class=NodeSerializer)
    def retry_node(self, requests, *args, **kwargs):
        user = requests.user.username
        root_id = kwargs["root_id"]
        validated_data = self.params_validate(self.get_serializer_class())
        assert_taskflow_action(
            root_id,
            user,
            TaskFlowAction.RETRY_NODE,
            node_id=validated_data["node_id"],
            is_force=validated_data["is_force"],
        )
        return Response(
            TaskFlowHandler(root_id=root_id)
            .retry_node(
                validated_data["node_id"],
                operator=user,
                remark=validated_data["remark"],
                is_force=validated_data["is_force"],
            )
            .result
        )

    @common_swagger_auto_schema(
        operation_summary=_("跳过节点"),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=True, serializer_class=NodeSerializer)
    def skip_node(self, requests, *args, **kwargs):
        user = requests.user.username
        root_id = kwargs["root_id"]
        validated_data = self.params_validate(self.get_serializer_class())
        assert_taskflow_action(
            root_id,
            user,
            TaskFlowAction.SKIP_NODE,
            node_id=validated_data["node_id"],
            is_force=validated_data["is_force"],
        )
        return Response(
            TaskFlowHandler(root_id=root_id)
            .skip_node(
                validated_data["node_id"],
                operator=user,
                remark=validated_data["remark"],
                is_force=validated_data["is_force"],
            )
            .result
        )

    @common_swagger_auto_schema(
        operation_summary=_("强制失败节点"),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=True, serializer_class=NodeSerializer)
    def force_fail_node(self, requests, *args, **kwargs):
        user = requests.user.username
        root_id = kwargs["root_id"]
        validated_data = self.params_validate(self.get_serializer_class())
        assert_taskflow_action(root_id, user, TaskFlowAction.FORCE_FAIL_NODE, node_id=validated_data["node_id"])
        return Response(
            TaskFlowHandler(root_id=root_id).force_fail_node(validated_data["node_id"], operator=user).result
        )

    @common_swagger_auto_schema(
        operation_summary=_("批量重试"),
        request_body=BatchNodesSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=True, serializer_class=BatchNodesSerializer)
    def batch_retry_nodes(self, requests, *args, **kwargs):
        user = requests.user.username
        validated_data = self.params_validate(self.get_serializer_class())
        root_id, nodes, is_force, remark = (
            kwargs["root_id"],
            validated_data["nodes"],
            validated_data["is_force"],
            validated_data["remark"],
        )
        assert_taskflow_action(root_id, user, TaskFlowAction.RETRY_NODE, node_ids=nodes, is_force=is_force)
        return Response(
            TaskFlowHandler(root_id=root_id).batch_retry_nodes(user, nodes, is_force=is_force, remark=remark)
        )

    @common_swagger_auto_schema(
        operation_summary=_("批量强制失败节点"),
        request_body=BatchNodesSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=True, serializer_class=BatchNodesSerializer)
    def batch_force_fail_nodes(self, requests, *args, **kwargs):
        user = requests.user.username
        validated_data = self.params_validate(self.get_serializer_class())
        root_id, nodes = kwargs["root_id"], validated_data["nodes"]
        assert_taskflow_action(root_id, user, TaskFlowAction.FORCE_FAIL_NODE, node_ids=nodes)
        return Response(TaskFlowHandler(root_id=root_id).batch_force_fail_nodes(user, nodes))

    @common_swagger_auto_schema(
        operation_summary=_("批量跳过节点"),
        request_body=BatchNodesSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=True, serializer_class=BatchNodesSerializer)
    def batch_skip_nodes(self, requests, *args, **kwargs):
        user = requests.user.username
        validated_data = self.params_validate(self.get_serializer_class())
        root_id, nodes, is_force, remark = (
            kwargs["root_id"],
            validated_data["nodes"],
            validated_data["is_force"],
            validated_data["remark"],
        )
        assert_taskflow_action(root_id, user, TaskFlowAction.SKIP_NODE, node_ids=nodes, is_force=is_force)
        return Response(
            TaskFlowHandler(root_id=root_id).batch_skip_nodes(user, nodes, is_force=is_force, remark=remark)
        )

    @common_swagger_auto_schema(
        operation_summary=_("获取特定状态节点"),
        request_body=GetSpecifiedNodeSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=GetSpecifiedNodeSerializer)
    def get_specific_nodes(self, requests, *args, **kwargs):
        data = self.params_validate(self.get_serializer_class())
        nodes = TaskFlowHandler(root_id=data["root_id"]).get_specific_nodes(status=data["status"], with_node_name=True)
        return Response(nodes)

    @common_swagger_auto_schema(
        operation_summary=_("节点版本列表"),
        query_serializer=NodeSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=True, serializer_class=NodeSerializer)
    def node_histories(self, requests, *args, **kwargs):
        root_id = kwargs["root_id"]
        validated_data = self.params_validate(self.get_serializer_class())
        return Response(TaskFlowHandler(root_id=root_id).get_node_histories(node_id=validated_data["node_id"]))

    @common_swagger_auto_schema(
        operation_summary=_("获取节点运行时数据"),
        query_serializer=NodeSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=True, serializer_class=NodeSerializer)
    def node_execution_data(self, requests, *args, **kwargs):
        root_id = kwargs["root_id"]
        validated_data = self.params_validate(self.get_serializer_class())
        execution_data = TaskFlowHandler(root_id=root_id).get_node_execution_data(node_id=validated_data["node_id"])
        # 兼容：execution_data如果无法json序列化，则直接str输出
        try:
            json.dumps(execution_data)
        except (TypeError, Exception):
            execution_data = {"inputs": str(execution_data["inputs"]), "outputs": str(execution_data["outputs"])}
        return Response(execution_data)

    @common_swagger_auto_schema(
        operation_summary=_("获取节点操作记录"),
        query_serializer=NodeRecordSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=True, serializer_class=NodeRecordSerializer)
    def node_operate_records(self, requests, *args, **kwargs):
        root_id = kwargs["root_id"]
        validated_data = self.params_validate(self.get_serializer_class())
        return Response(TaskFlowHandler(root_id=root_id).get_node_operate_records(node_id=validated_data["node_id"]))

    @common_swagger_auto_schema(
        operation_summary=_("节点日志"),
        query_serializer=VersionSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=True, serializer_class=VersionSerializer)
    def node_log(self, requests, *args, **kwargs):
        root_id = kwargs["root_id"]
        validated_data = self.params_validate(self.get_serializer_class())
        node_id = validated_data["node_id"]
        version_id = validated_data["version_id"]
        label_filters = validated_data.get("labels")
        label_filters = label_filters.split(",") if label_filters else []
        # 下载需要全量日志，只有预览才启用前后缀取样与省略行
        logs = TaskFlowHandler(root_id=root_id).get_version_logs(node_id, version_id, label_filters)
        if validated_data["download"]:
            # 导出下载日志
            return HttpResponse(
                logs,
                content_type="application/text charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{root_id}-{node_id}-{version_id}.log"'},
            )
        else:
            return Response(logs)

    @common_swagger_auto_schema(
        operation_summary=_("节点日志V2"),
        query_serializer=NodeLogV2Serializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=True, serializer_class=NodeLogV2Serializer)
    def node_log_v2(self, requests, *args, **kwargs):
        """节点日志V2: 首屏返回 前 N 行 + 省略提示(超阈值时) + 最新 N 行，并可凭 cursor 续拉。

        响应字段: result/running/cursor 恒返回；too_large 仅在首屏(不带 cursor)返回，
        用于标识是否触发了前后缀取样与日志省略。带 cursor 的请求是增量追加，不透传该字段。
        running=True 表示节点仍在执行中，可用返回的 cursor 继续拉取后续日志。
        """
        root_id = kwargs["root_id"]
        validated_data = self.params_validate(self.get_serializer_class())
        node_id = validated_data["node_id"]
        version_id = validated_data["version_id"]
        cursor = validated_data.get("cursor")
        label_filters = validated_data.get("labels")
        label_filters = label_filters.split(",") if label_filters else []
        handler = TaskFlowHandler(root_id=root_id)
        if validated_data["download"]:
            return handler.stream_version_logs(node_id, version_id, label_filters)
        if cursor:
            log_data = handler.get_version_logs_v2(node_id, version_id, label_filters, cursor)
            return Response(
                {
                    "result": log_data["logs"],
                    "running": log_data["running"],
                    "cursor": log_data["cursor"],
                    "too_large": log_data["too_large"],
                }
            )

        log_data = handler.get_version_logs_v2(node_id, version_id, label_filters)
        return Response(
            {
                "result": log_data["logs"],
                "too_large": log_data["too_large"],
                "running": log_data["running"],
                "cursor": log_data["cursor"],
            }
        )

    @common_swagger_auto_schema(
        operation_summary=_("回调节点"),
        query_serializer=CallbackNodeSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=True, serializer_class=CallbackNodeSerializer)
    def callback_node(self, requests, *args, **kwargs):
        root_id = kwargs["root_id"]

        validated_data = self.params_validate(self.get_serializer_class())
        node_id = validated_data["node_id"]
        desc = {"info": validated_data.get("desc"), "operator": requests.user.username}

        return Response(TaskFlowHandler(root_id=root_id).callback_node(node_id=node_id, desc=desc).result)

    @common_swagger_auto_schema(
        operation_summary=_("流程Excel文件下载"),
        query_serializer=DownloadExcelSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["GET"], detail=False, serializer_class=DownloadExcelSerializer, filter_class=None)
    def excel_download(self, request):
        # 获取root_id缓存数据
        validated_data = self.params_validate(self.get_serializer_class())
        results = BaseService().excel_download(**validated_data)
        if not results:
            return Response({"error": _("获取root_id缓存数据失败")})
        # 返回响应
        return results
