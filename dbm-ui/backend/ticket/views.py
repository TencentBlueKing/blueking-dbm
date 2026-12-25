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
import inspect
import logging
from collections import Counter, defaultdict
from typing import Dict, List

from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.utils.translation import gettext_lazy as _
from drf_yasg.utils import swagger_auto_schema
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from backend.bk_dataview.prometheus import metrics
from backend.bk_dataview.prometheus.handlers import observe
from backend.bk_web import viewsets
from backend.bk_web.pagination import AuditedLimitOffsetPagination
from backend.bk_web.swagger import (
    PaginatedResponseSwaggerAutoSchema,
    ResponseSwaggerAutoSchema,
    common_swagger_auto_schema,
)
from backend.configuration.constants import DBType
from backend.configuration.models import FunctionController
from backend.db_meta.models import Cluster
from backend.db_services.ipchooser.query.resource import ResourceQueryHelper
from backend.iam_app.dataclass import ResourceEnum
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.handlers.drf_perm.base import RejectPermission, ResourceActionPermission
from backend.iam_app.handlers.drf_perm.cluster import ClusterDetailPermission, InstanceDetailPermission
from backend.iam_app.handlers.drf_perm.taskflow import TicketFlowPermission
from backend.iam_app.handlers.drf_perm.ticket import (
    BatchApprovalPermission,
    TicketListPermission,
    create_ticket_permission,
    ticket_flows_config_permission,
)
from backend.iam_app.handlers.permission import Permission
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.common.base import fetch_cluster_ids
from backend.ticket.constants import (
    FLOW_NOT_EXECUTE_STATUS,
    FLOW_TASK_TYPES,
    TICKET_FINISHED_STATUS_SET,
    TICKET_TODO_STATUS_SET,
    TODO_RUNNING_STATUS,
    CountType,
    TicketStatus,
    TicketType,
    TodoStatus,
    TodoType,
)
from backend.ticket.contexts import TicketContext
from backend.ticket.exceptions import TicketDuplicationException, TicketParamsVerifyException
from backend.ticket.filters import (
    ClusterDisableTodoFilter,
    ClusterOpRecordListFilter,
    InstanceOpRecordListFilter,
    TicketListFilter,
)
from backend.ticket.flow_manager.manager import TicketFlowManager
from backend.ticket.handler import CheckDomainRepeatHandler, TicketHandler
from backend.ticket.itsm_callback import verify_callback
from backend.ticket.models import (
    ClusterOperateRecord,
    Flow,
    InstanceOperateRecord,
    Ticket,
    TicketFlowsConfig,
    TicketSnapshot,
    Todo,
)
from backend.ticket.modify import TicketModifyHandler
from backend.ticket.serializers import (
    BatchTicketOperateSerializer,
    BatchTodoOperateSerializer,
    CheckDomainRepeatSerializer,
    CheckTicketFlowConfigClusterRepeatSerializer,
    CheckTicketFlowConfigClusterTagRepeatSerializer,
    CheckUpdateTicketFlowConfigSerializer,
    ClusterDisableTodoSerializer,
    ClusterModifyOpSerializer,
    CreateTicketFlowConfigSerializer,
    DeleteTicketFlowConfigSerializer,
    FastCreateCloudComponentSerializer,
    GetInnerFlowSerializer,
    GetNodesSLZ,
    InstanceModifyOpSerializer,
    ListTicketStatusSerializer,
    QueryTicketFlowDescribeSerializer,
    RetryFlowSLZ,
    RevokeFlowSLZ,
    RevokeTicketSLZ,
    SaveTicketFlowConfigSerializer,
    SensitiveTicketSerializer,
    TicketFlowConfigCheckResultSerializer,
    TicketFlowDescribeSerializer,
    TicketFlowSerializer,
    TicketModifySerializer,
    TicketSerializer,
    TicketSnapshotSerializer,
    TicketTypeResponseSLZ,
    TicketTypeSLZ,
    TicketVersionSerializer,
    TodoOperateSerializer,
    TodoSerializer,
    UpdateTicketFlowConfigSerializer,
)
from backend.ticket.todos import TodoActorFactory

logger = logging.getLogger("ticket.views")

TICKET_TAG = "ticket"


class _NoFilterSwaggerAutoSchema(ResponseSwaggerAutoSchema):
    """Swagger schema that skips filter/paginator parameter generation.
    Use on custom @action endpoints whose query_serializer fields overlap
    with the viewset's filter_backends or paginator_class.
    """

    def should_filter(self):
        return False

    def should_page(self):
        return False


class TicketViewSet(viewsets.AuditedModelViewSet):
    """
    单据视图
    """

    queryset = Ticket.objects.all()
    serializer_class = TicketSerializer
    filter_class = TicketListFilter
    pagination_class = AuditedLimitOffsetPagination

    def _get_custom_permissions(self):
        if self.action == "check_update_ticket_flow_config":
            # 预检查读取同一批配置，沿用更新接口权限。
            return ticket_flows_config_permission("update_ticket_flow_config", self.request)
        if self.action == "list":
            return [TicketListPermission()]
        # 创建单据，关联单据类型的动作
        if self.action == "create":
            return create_ticket_permission(self.request.data["ticket_type"])
        if self.action == "batch_create_ticket":
            # 批量鉴权按单一单据类型构造，混合类型会导致后续单据未按自身动作鉴权
            ticket_types = {ticket.get("ticket_type") for ticket in self.request.data.get("tickets") or []}
            if len(ticket_types) != 1:
                raise serializers.ValidationError(_("批量创建单据仅支持同一种单据类型"))
            return create_ticket_permission(ticket_types.pop(), batch=True)
        if self.action == "batch_approval":
            return [BatchApprovalPermission()]
        if self.action == "revoke_ticket":
            instance_getter = lambda request, view: view.params_validate(RevokeTicketSLZ)["ticket_ids"]  # noqa
            return [ResourceActionPermission([ActionEnum.TICKET_VIEW], ResourceEnum.TICKET, instance_getter)]
        # 创建敏感单据，只允许通过jwt校验的用户访问(warning: 这个网关接口授权需谨慎)
        if self.action == "create_sensitive_ticket":
            permission_class = [] if self.request.is_bk_jwt() else [RejectPermission()]
            return permission_class
        # 查看集群/实例变更条件，关联集群详情
        elif self.action == "get_cluster_operate_records":
            return [ClusterDetailPermission()]
        elif self.action == "get_instance_operate_records":
            return [InstanceDetailPermission()]
        # 单据详情，关联单据查看动作
        elif self.action in ["retrieve", "flows", "get_modify_records"]:
            instance_getter = lambda request, view: [request.parser_context["kwargs"]["pk"]]  # noqa
            return [ResourceActionPermission([ActionEnum.TICKET_VIEW], ResourceEnum.TICKET, instance_getter)]
        # 单据流程重试/终止，关联任务流程查看动作
        elif self.action in ["retry_flow", "revoke_flow"]:
            return [TicketFlowPermission([ActionEnum.FLOW_DETAIL], ResourceEnum.TASKFLOW)]
        # 单据流程设置，关联单据流程设置动作
        elif self.action in [
            "save_ticket_flow_config",
            "update_ticket_flow_config",
            "create_ticket_flow_config",
            "delete_ticket_flow_config",
        ]:
            return ticket_flows_config_permission(self.action, self.request)
        # 改单接口：权限由 modify handler 内部校验(审批人/提单人/补货处理人)
        elif self.action == "modify":
            return []
        # 对于处理todo的接口，可以不用鉴权，todo本身会判断是否是确认人
        elif self.action in ["process_todo", "batch_process_todo", "batch_process_ticket", "cluster_disable_todo"]:
            return []
        # 其他非敏感GET接口，不鉴权
        elif self.action in [
            "flow_types",
            "get_nodes",
            "get_ticket_version",
            "get_host_todo_count",
            "get_cluster_disable_count",
            "get_tickets_count",
            "query_ticket_flow_describe",
            "list_ticket_status",
            "get_inner_flow_infos",
            "ticket_group_types",
            "check_domain_repeat",
            "check_ticket_flow_config_cluster_repeat",
            "check_ticket_flow_config_cluster_tag_repeat",
        ]:
            return []
        # 回调和处理无需鉴权
        elif self.action in ["itsm_callback"]:
            return []

        return [RejectPermission()]

    @classmethod
    def _get_login_exempt_view_func(cls):
        # 需要豁免的接口方法与名字
        return {"post": [cls.itsm_callback.__name__], "put": [], "get": [], "delete": []}

    def filter_queryset(self, queryset):
        """filter_class可能导致预取的todo失效，这里重新取一次"""
        queryset = super().filter_queryset(queryset)
        return queryset.prefetch_related("todo_of_ticket")

    def get_serializer_context(self):
        context = super(TicketViewSet, self).get_serializer_context()
        if self.action == "retrieve":
            context["ticket_ctx"] = TicketContext(ticket=self.get_object())
        else:
            context["ticket_ctx"] = TicketContext()
        return context

    def verify_duplicate_ticket(self, ticket_type, details):
        """校验是否重复提交"""

        active_tickets = (
            self.get_queryset().filter(ticket_type=ticket_type).exclude(status__in=TICKET_FINISHED_STATUS_SET)
        )

        cluster_ids = fetch_cluster_ids(details=details)
        for ticket in active_tickets:
            active_cluster_ids = fetch_cluster_ids(details=ticket.details)
            duplicate_ids = list(set(active_cluster_ids).intersection(cluster_ids))
            if duplicate_ids:
                raise TicketDuplicationException(
                    context=_("系统检测到已提交过包含相同集群的同类单据[{}]，是否继续?").format(ticket.id),
                    data={"duplicate_cluster_ids": duplicate_ids, "duplicate_ticket_id": ticket.id},
                )

    def perform_create(self, serializer):
        ticket_type = self.request.data["ticket_type"]
        bk_biz_id = self.request.data["bk_biz_id"]
        ignore_duplication = self.request.data.get("ignore_duplication") or False
        # 如果不允许忽略重复提交，则进行校验
        if not ignore_duplication:
            self.verify_duplicate_ticket(ticket_type, self.request.data["details"])

        with observe(metrics.ticket_create_duration_histogram, bk_biz_id=bk_biz_id, ticket_type=ticket_type):
            with transaction.atomic():
                # 设置单据类别 TODO: 这里会请求两次数据库，是否考虑group参数让前端传递
                ticket = super().perform_create(serializer)
                serializer.save(group=BuilderFactory.get_builder_cls(ticket_type).group)
                # 初始化builder类
                builder = BuilderFactory.create_builder(ticket)
                builder.patch_ticket_detail()
                builder.init_ticket_flows()

        TicketFlowManager(ticket=ticket).run_next_flow()

    @swagger_auto_schema(
        operation_summary=_("单据详情"),
        responses={status.HTTP_200_OK: TicketSerializer(label=_("单据详情"))},
        tags=[TICKET_TAG],
    )
    def retrieve(self, request, *args, **kwargs):
        """单据实例详情"""

        # 标记单据是否已读(这个已读属性只用于与todo代办联动，正常可以不管)
        is_reviewed = int(request.query_params.get("is_reviewed") or 0)
        if is_reviewed:
            instance = self.get_object()
            instance.is_reviewed = int(is_reviewed)
            instance.save()

        instance = self.get_object()
        resp = super().retrieve(request, *args, **kwargs)

        if BuilderFactory.ai_details_summary_enabled(instance.ticket_type):
            try:
                builder_cls = BuilderFactory.get_builder_cls(instance.ticket_type)
                resp.data["ai_details_summary"] = builder_cls.ai_summary_details(instance)
            except NotImplementedError:
                return resp

        return resp

    @common_swagger_auto_schema(
        operation_summary=_("单据列表"),
        auto_schema=PaginatedResponseSwaggerAutoSchema,
        tags=[TICKET_TAG],
    )
    @Permission.decorator_permission_field(
        id_field=lambda d: d["id"],
        data_field=lambda d: d["results"],
        actions=[ActionEnum.TICKET_VIEW],
        resource_meta=ResourceEnum.TICKET,
        always_allowed=lambda d: d.pop("skip_iam", False),
    )
    def list(self, request, *args, **kwargs):
        resp = super().list(request, *args, **kwargs)
        # 补充单据关联信息
        resp.data["results"] = TicketHandler.add_related_object(resp.data["results"])
        return resp

    @common_swagger_auto_schema(
        operation_summary=_("查询单据状态"),
        query_serializer=ListTicketStatusSerializer(),
        auto_schema=PaginatedResponseSwaggerAutoSchema,
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=ListTicketStatusSerializer, filter_class=None)
    def list_ticket_status(self, request, *args, **kwargs):
        ticket_ids = self.params_validate(self.get_serializer_class())["ticket_ids"].split(",")
        tickets = Ticket.objects.filter(id__in=ticket_ids)
        ticket_status_map = {ticket.id: ticket.status for ticket in tickets}
        # 对于包含内置任务代办的单据，状态更新为待继续
        pipe_todo_q = Q(todo_of_ticket__type=TodoType.INNER_APPROVE, todo_of_ticket__status=TodoStatus.TODO)
        todo_tickets = tickets.filter(pipe_todo_q, status=TicketStatus.RUNNING)
        for ticket in todo_tickets:
            ticket_status_map[ticket.id] = TicketStatus.INNER_TODO
        return Response(ticket_status_map)

    @common_swagger_auto_schema(
        operation_summary=_("创建单据"),
        responses={status.HTTP_200_OK: TicketSerializer(label=_("创建单据"))},
        tags=[TICKET_TAG],
    )
    def create(self, request, *args, **kwargs):
        return super().create(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary=_("批量创建单据"),
        responses={status.HTTP_200_OK: TicketSerializer(label=_("批量创建单据"))},
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=False)
    def batch_create_ticket(self, request, *args, **kwargs):
        tickets = request.data.get("tickets", [])

        # 与单个提单保持一致的序列化校验：敏感单据拦截、集群业务归属、details 字段校验(含单据 validator)
        # validator 产生的结构化错误先收集，所有单据校验完后统一返回
        errors = []
        validated_tickets = []
        for ticket in tickets:
            context = self.get_serializer_context()
            context.update(ticket_type=ticket["ticket_type"], bk_biz_id=ticket.get("bk_biz_id"))
            serializer = self.get_serializer(data=ticket, context=context)
            try:
                serializer.is_valid(raise_exception=True)
            except TicketParamsVerifyException as e:
                if not e.errors:
                    raise
                errors.extend(e.errors)
                continue
            validated_tickets.append({**ticket, "details": serializer.validated_data["details"]})

        if errors:
            raise TicketParamsVerifyException(errors=errors, ticket_type=tickets[0]["ticket_type"])

        # 批量创建单据
        ticket_datas = []
        for ticket in validated_tickets:
            try:
                # 获取 create_ticket 方法需要的参数名
                create_ticket_params = inspect.signature(Ticket.create_ticket).parameters
                # 使用字典表达式过滤掉不在方法参数中的键
                filtered_ticket = {k: v for k, v in ticket.items() if k in create_ticket_params}

                filtered_ticket["creator"] = request.user.username
                obj = Ticket.create_ticket(**filtered_ticket)
                serializer = self.get_serializer(instance=obj)
                ticket_datas.append(serializer.data)

            except Exception as e:
                errors.append(e)
                raise TicketParamsVerifyException(errors=errors, ticket_type=tickets[0]["ticket_type"])
        return Response(ticket_datas)

    @common_swagger_auto_schema(
        operation_summary=_("创建单据(允许创建敏感单据)"),
        request_body=SensitiveTicketSerializer(),
        responses={status.HTTP_200_OK: SensitiveTicketSerializer(label=_("创建单据(允许创建敏感单据)"))},
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=SensitiveTicketSerializer)
    def create_sensitive_ticket(self, request, *args, **kwargs):
        return super().create(request, *args, **kwargs)

    @common_swagger_auto_schema(
        operation_summary=_("获取单据流程"),
        responses={status.HTTP_200_OK: TicketFlowSerializer(label=_("流程信息"), many=True)},
        tags=[TICKET_TAG],
    )
    @action(methods=["GET"], detail=True, serializer_class=TicketFlowSerializer)
    def flows(self, request, *args, **kwargs):
        """补充todo列表"""
        ticket = self.get_object()
        flows = ticket.ordered_flows(ticket.flows.select_related("flowsummary"))
        serializer = self.get_serializer(flows, many=True)
        return Response(serializer.data)

    @common_swagger_auto_schema(
        operation_summary=_("单据回调"),
        request_body=serializers.Serializer(),
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=True, permission_classes=[AllowAny], url_path="callback", url_name="callback")
    def itsm_callback(self, request, pk):
        logger.info(_("收到 ITSM 回调：单据 ID=%s"), pk)
        stage = _("查询单据")
        try:
            ticket = Ticket.objects.get(id=pk)
            stage = _("校验回调凭证")
            verify_callback(ticket, request.data)
            stage = _("推进单据流程")
            logger.info(_("ITSM 回调开始推进流程：单据 ID=%s"), pk)
            manager = TicketFlowManager(ticket=ticket)
            manager.run_next_flow()
        except PermissionDenied:
            raise
        except Exception as exc:
            # 验证接口的异常消息可能包含请求参数，只记录异常类型，避免泄露回调凭证。
            logger.error(
                _("ITSM 回调处理失败：单据 ID=%s，失败阶段=%s，异常类型=%s"),
                pk,
                stage,
                type(exc).__name__,
            )
            raise
        logger.info(_("ITSM 回调处理完成：单据 ID=%s"), pk)
        return Response()

    @common_swagger_auto_schema(
        operation_summary=_("单据流程重试"),
        request_body=RetryFlowSLZ(),
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=True, serializer_class=RetryFlowSLZ)
    def retry_flow(self, request, pk):
        validated_data = self.params_validate(self.get_serializer_class())
        TicketHandler.operate_flow(ticket_id=pk, flow_id=validated_data["flow_id"], func="retry")
        return Response()

    @common_swagger_auto_schema(
        operation_summary=_("单据流程终止"),
        request_body=RevokeFlowSLZ(),
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=True, serializer_class=RevokeFlowSLZ)
    def revoke_flow(self, request, pk):
        data = self.params_validate(self.get_serializer_class())
        user = self.request.user.username
        flow_id, remark = data["flow_id"], data["remark"]
        TicketHandler.operate_flow(ticket_id=pk, flow_id=flow_id, func="revoke", remark=remark, operator=user)
        return Response()

    @common_swagger_auto_schema(
        operation_summary=_("单据终止"),
        request_body=RevokeTicketSLZ(),
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=RevokeTicketSLZ)
    def revoke_ticket(self, request, *args, **kwargs):
        data = self.params_validate(self.get_serializer_class())
        ticket_ids = data["ticket_ids"]
        remark = data["remark"]
        TicketHandler.revoke_ticket(ticket_ids, operator=request.user.username, remark=remark)
        return Response()

    @common_swagger_auto_schema(
        operation_summary=_("改单"),
        request_body=TicketModifySerializer(),
        responses={status.HTTP_200_OK: TicketSerializer(label=_("改单后的单据"))},
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=True, serializer_class=TicketModifySerializer)
    def modify(self, request, pk):
        """改单统一入口：代为修改/重新编辑/调整申请，权限与状态校验在 modify handler 内完成"""
        data = self.params_validate(self.get_serializer_class(), context={"ticket_ctx": TicketContext()})
        ticket = TicketModifyHandler.modify(
            ticket_id=pk,
            operator=request.user.username,
            mode=data["mode"],
            details=data["details"],
            change_details=data["change_details"],
            ticket_remark=data.get("ticket_remark") or "",
            remark=data.get("remark") or "",
            version=data.get("version"),
            change_count=data.get("change_count") or 0,
            config=data.get("config"),
        )
        # 注意：不能复用 self.get_serializer(ticket)，@action 的 serializer_class 是请求体校验器
        # TicketModifySerializer，会覆盖掉视图默认的 TicketSerializer，导致序列化出错
        return Response(TicketSerializer(ticket, context=self.get_serializer_context()).data)

    @common_swagger_auto_schema(
        operation_summary=_("获取改单记录"),
        responses={status.HTTP_200_OK: TicketSnapshotSerializer(many=True)},
        tags=[TICKET_TAG],
    )
    @action(methods=["GET"], detail=True, filter_class=None, pagination_class=None)
    def get_modify_records(self, request, pk):
        """单据改单快照记录，用于前端渲染变更对比抽屉"""
        ticket = self.get_object()
        records = TicketSnapshot.objects.filter(ticket_id=ticket.id).order_by("id")
        return Response(TicketSnapshotSerializer(records, many=True).data)

    @common_swagger_auto_schema(
        operation_summary=_("获取单据版本号"),
        tags=[TICKET_TAG],
    )
    @action(
        methods=["GET"],
        detail=False,
        filter_class=None,
        pagination_class=None,
        serializer_class=TicketVersionSerializer,
    )
    def get_ticket_version(self, request, *args, **kwargs):
        """获取单据版本号"""
        data = self.params_validate(self.get_serializer_class())
        ticket_ids = [int(ticket_id) for ticket_id in data["ticket_ids"].split(",")]

        # 按 ticket_id 聚合统计快照条数，即版本号
        version_qs = (
            TicketSnapshot.objects.filter(ticket_id__in=ticket_ids).values("ticket_id").annotate(version=Count("id"))
        )

        # 默认所有单据初始版本号为 0（无任何快照记录）
        version_map = {ticket_id: 0 for ticket_id in ticket_ids}
        for item in version_qs:
            version_map[item["ticket_id"]] = item["version"]

        return Response(version_map)

    @swagger_auto_schema(
        operation_summary=_("获取单据类型列表"),
        query_serializer=TicketTypeSLZ(),
        responses={status.HTTP_200_OK: TicketTypeResponseSLZ(many=True)},
        tags=[TICKET_TAG],
    )
    @action(methods=["GET"], detail=False, filter_class=None, pagination_class=None, serializer_class=TicketTypeSLZ)
    def flow_types(self, request, *args, **kwargs):
        is_apply = self.params_validate(self.get_serializer_class())["is_apply"]
        is_community = FunctionController.is_community_enabled()
        ticket_type_list = []
        for choice in TicketType.get_choices():
            # 社区版开放 mysql/redis/kafka/es 及资源池等公共单据，并屏蔽 CLB、DTS 等功能单据
            if is_community and not TicketType.is_community_supported(choice[0]):
                continue
            if not is_apply or choice[0] in BuilderFactory.apply_ticket_type:
                ticket_type_list.append({"key": choice[0], "value": choice[1]})
        return Response(ticket_type_list)

    @swagger_auto_schema(
        operation_summary=_("获取单据类型优化版"),
        query_serializer=TicketTypeSLZ(),
        responses={status.HTTP_200_OK: TicketTypeResponseSLZ(many=True)},
        tags=[TICKET_TAG],
    )
    @action(methods=["GET"], detail=False, filter_class=None, pagination_class=None, serializer_class=TicketTypeSLZ)
    def ticket_group_types(self, request, *args, **kwargs):
        is_apply = self.params_validate(self.get_serializer_class())["is_apply"]

        is_community = FunctionController.is_community_enabled()

        grouped_tickets = defaultdict(list)

        for ticket_type in TicketType.get_values():
            # 社区版开放 mysql/redis/kafka/es 及资源池等公共单据，并屏蔽 CLB、DTS 等功能单据
            if is_community and not TicketType.is_community_supported(ticket_type):
                continue

            db_type = TicketType.get_db_type_by_ticket(ticket_type)

            # 找不到该DB类型，设为common
            if not db_type:
                db_type = "common"
                db_type_label = "Common"
            else:
                db_type_label = DBType.get_choice_label(db_type)

            ticket_label = TicketType.get_choice_label(ticket_type)

            if not is_apply or ticket_type in BuilderFactory.apply_ticket_type:
                # 按DB类型分组
                grouped_tickets[(db_type, db_type_label)].append({"label": ticket_label, "value": ticket_type})

        ticket_type_list = [
            {"children": children, "label": db_type_label, "value": db_type}
            for (db_type, db_type_label), children in grouped_tickets.items()
        ]

        return Response(ticket_type_list)

    @common_swagger_auto_schema(
        operation_summary=_("节点列表"),
        query_serializer=GetNodesSLZ(),
        tags=[TICKET_TAG],
    )
    @action(methods=["GET"], detail=True, serializer_class=GetNodesSLZ)
    def get_nodes(self, request, *args, **kwargs):
        """从上架单中获取节点信息"""

        ticket = self.get_object()

        validated_data = self.params_validate(self.get_serializer_class())
        role, keyword = validated_data["role"], validated_data.get("keyword")
        role_nodes = ticket.details["nodes"].get(role, [])
        instances_hash = {role_node["bk_host_id"]: role_node.get("instance_num", 1) for role_node in role_nodes}
        role_host_ids = [role_node["bk_host_id"] for role_node in role_nodes]

        if not role_host_ids:
            return Response([])

        hosts = ResourceQueryHelper.search_cc_hosts(role_host_ids, keyword)

        # 补充实例数，默认为1
        for host in hosts:
            host["instance_num"] = instances_hash.get(host["bk_host_id"])

        return Response(hosts)

    @swagger_auto_schema(
        operation_summary=_("待办处理"),
        request_body=TodoOperateSerializer(),
        responses={status.HTTP_200_OK: TodoSerializer()},
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=True, serializer_class=TodoOperateSerializer)
    def process_todo(self, request, *args, **kwargs):
        """
        处理待办: 返回处理后的待办列表
        """

        ticket = self.get_object()

        validated_data = self.params_validate(self.get_serializer_class())

        todo = ticket.todo_of_ticket.get(id=validated_data["todo_id"])
        TodoActorFactory.actor(todo).process(request.user.username, validated_data["action"], validated_data["params"])

        return Response(TodoSerializer(ticket.todo_of_ticket.all(), many=True).data)

    @common_swagger_auto_schema(
        operation_summary=_("集群下架代办"),
        tags=[TICKET_TAG],
    )
    @action(
        methods=["GET"],
        detail=False,
        queryset=Todo.objects.filter(type=TodoType.CLUSTER_DISABLE, status=TodoStatus.TODO)
        .select_related("ticket")
        .order_by("-update_at"),
        serializer_class=ClusterDisableTodoSerializer,
        filter_class=ClusterDisableTodoFilter,
    )
    def cluster_disable_todo(self, request, *args, **kwargs):
        data = []
        self.params_validate(self.get_serializer_class())
        todo_queryset = super().filter_queryset(self.get_queryset())
        pages = self.paginate_queryset(todo_queryset)

        cluster_ids = [todo.context["cluster_id"] for todo in todo_queryset]
        clusters = Cluster.objects.filter(id__in=cluster_ids)
        cluster_map = {cluster.id: cluster.simple_desc for cluster in clusters}

        for todo in pages:
            cluster_info = cluster_map[todo.context["cluster_id"]]
            cluster_info["disable_time"] = todo.create_at
            cluster_info["disable_person"] = todo.ticket.creator
            data.append(cluster_info)
        return self.get_paginated_response(data=data)

    @common_swagger_auto_schema(
        operation_summary=_("集群下架待办单据数"),
        tags=[TICKET_TAG],
    )
    @action(methods=["GET"], detail=False, filter_class=None, pagination_class=None)
    def get_cluster_disable_count(self, request, *args, **kwargs):
        user = request.user.username
        data = {}

        def calculate_count(field_name):
            todos = Todo.objects.filter(
                status=TodoStatus.TODO, type=TodoType.CLUSTER_DISABLE, **{f"{field_name}__contains": user}
            )
            cluster_type_count = {}
            for todo in todos:
                if todo.context["db_type"] not in cluster_type_count:
                    cluster_type_count[todo.context["db_type"]] = 1
                else:
                    cluster_type_count[todo.context["db_type"]] += 1
            return cluster_type_count

        data["todo"] = calculate_count("operators")
        data["to_assist"] = calculate_count("helpers")
        return Response(data)

    @common_swagger_auto_schema(
        operation_summary=_("主机待办单据数"),
        tags=[TICKET_TAG],
    )
    @action(methods=["GET"], detail=False, filter_class=None, pagination_class=None)
    def get_host_todo_count(self, request, *args, **kwargs):
        user = request.user.username

        result = Todo.objects.filter(
            operators__contains=user, status="TODO", type__in=["RECYCLE_HOST", "FAULT_HOST"]
        ).aggregate(
            recycle_count=Count("id", filter=Q(type="RECYCLE_HOST")),
            fault_count=Count("id", filter=Q(type="FAULT_HOST")),
        )
        return Response(result)

    @common_swagger_auto_schema(
        operation_summary=_("待办单据数"),
        tags=[TICKET_TAG],
    )
    @action(methods=["GET"], detail=False, filter_class=None, pagination_class=None)
    def get_tickets_count(self, request, *args, **kwargs):
        """
        获取单据的数量，目前需要获取
        - 我的申请
        - (代办：待我处理、待我协助)待我审批、待我确认，待我补货
        - 我的已办
        """
        user = request.user.username
        tickets = self.get_queryset()
        exclude_values = {"MY_APPROVE", "SELF_MANAGE", "DONE"}

        # 初始化 count_map
        def initialize_count_map():
            return {count_type: 0 for count_type in CountType.get_values() if count_type not in exclude_values}

        results = {}

        # 通用的函数来计算待办和协助状态
        def calculate_status_count(field_name, relation_name):
            status_counts = (
                tickets.filter(
                    status__in=TICKET_TODO_STATUS_SET,
                    **{f"{relation_name}__{field_name}__contains": user},
                    **{f"{relation_name}__status__in": TODO_RUNNING_STATUS},
                )
                .distinct()
                .values_list("status", flat=True)
            )
            count_map = initialize_count_map()
            for sts, count in Counter(status_counts).items():
                sts = CountType.INNER_TODO.value if sts == "RUNNING" else sts
                count_map[sts] = count
            return count_map

        # 计算我的代办
        results["pending"] = calculate_status_count("operators", "todo_of_ticket")
        # 计算我的协助
        results["to_help"] = calculate_status_count("helpers", "todo_of_ticket")
        # 我的申请
        results[CountType.MY_APPROVE] = tickets.filter(creator=user).count()
        # 我的已办
        results[CountType.DONE] = tickets.filter(todo_of_ticket__done_by=user).values("pk").distinct().count()
        # 定时timer
        results[CountType.TIMER] = tickets.filter(status=TicketStatus.TIMER).count()
        return Response(results)

    @common_swagger_auto_schema(
        operation_summary=_("查询集群变更单据事件"),
        tags=[TICKET_TAG],
    )
    @action(
        methods=["GET"],
        detail=False,
        serializer_class=ClusterModifyOpSerializer,
        queryset=ClusterOperateRecord.objects.select_related("ticket")
        .prefetch_related(
            Prefetch(
                "ticket__todo_of_ticket",
                queryset=Todo.objects.filter(status=TodoStatus.TODO),
                to_attr="prefetched_running_todos",
            )
        )
        .exclude(ticket__ticket_type=TicketType.REDIS_ROLLBACK_EXERCISE)
        .order_by("-create_at"),
        filter_class=ClusterOpRecordListFilter,
    )
    def get_cluster_operate_records(self, request, *args, **kwargs):
        op_records_page_qs = self.paginate_queryset(super().filter_queryset(self.queryset))
        op_records_page_data = self.serializer_class(op_records_page_qs, many=True).data
        return self.get_paginated_response(data=op_records_page_data)

    @common_swagger_auto_schema(
        operation_summary=_("查询集群实例变更单据事件"),
        tags=[TICKET_TAG],
    )
    @action(
        methods=["GET"],
        detail=False,
        serializer_class=InstanceModifyOpSerializer,
        queryset=InstanceOperateRecord.objects.select_related("ticket").order_by("-create_at"),
        filter_class=InstanceOpRecordListFilter,
    )
    def get_instance_operate_records(self, request, *args, **kwargs):
        op_records_page_qs = self.paginate_queryset(super().filter_queryset(self.queryset))
        op_records_page_data = self.serializer_class(op_records_page_qs, many=True).data
        return self.get_paginated_response(data=op_records_page_data)

    @swagger_auto_schema(
        operation_summary=_("查询可编辑单据流程描述"),
        query_serializer=QueryTicketFlowDescribeSerializer(),
        responses={status.HTTP_200_OK: TicketFlowDescribeSerializer},
        tags=[TICKET_TAG],
    )
    @action(
        methods=["GET"],
        detail=False,
        serializer_class=QueryTicketFlowDescribeSerializer,
        filter_class=None,
        pagination_class=None,
    )
    @Permission.decorator_external_permission_field(
        param_field=lambda d: d["db_type"],
        actions=[ActionEnum.GLOBAL_TICKET_CONFIG_SET],
        resource_meta=ResourceEnum.DBTYPE,
    )
    @Permission.decorator_external_permission_field(
        param_field=lambda d: {ResourceEnum.DBTYPE.id: d["db_type"], ResourceEnum.BUSINESS.id: d.get("bk_biz_id")},
        actions=[ActionEnum.BIZ_TICKET_CONFIG_SET],
        resource_meta=[ResourceEnum.DBTYPE, ResourceEnum.BUSINESS],
    )
    def query_ticket_flow_describe(self, request, *args, **kwargs):
        data = self.params_validate(self.get_serializer_class())
        return Response(TicketHandler.query_ticket_flows_describe(**data))

    @swagger_auto_schema(
        operation_summary=_("预检查平台单据流程配置更新"),
        request_body=CheckUpdateTicketFlowConfigSerializer(),
        responses={status.HTTP_200_OK: TicketFlowConfigCheckResultSerializer()},
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=CheckUpdateTicketFlowConfigSerializer)
    def check_update_ticket_flow_config(self, request, *args, **kwargs):
        data = self.params_validate(self.get_serializer_class())
        return Response(TicketHandler.check_update_ticket_flow_config(**data))

    @swagger_auto_schema(
        operation_summary=_("部分更新单据流程规则"),
        request_body=UpdateTicketFlowConfigSerializer(),
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=UpdateTicketFlowConfigSerializer)
    def update_ticket_flow_config(self, request, *args, **kwargs):
        data = self.params_validate(self.get_serializer_class())
        TicketHandler.update_ticket_flow_config(**data, operator=request.user.username)
        return Response()

    @swagger_auto_schema(
        operation_summary=_("保存单据流程规则"),
        request_body=SaveTicketFlowConfigSerializer(),
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=SaveTicketFlowConfigSerializer)
    def save_ticket_flow_config(self, request, *args, **kwargs):
        data = self.params_validate(self.get_serializer_class())
        config_ids = data.get("config_ids") or []

        if config_ids:
            TicketHandler.update_ticket_flow_config(**data, operator=request.user.username)
        else:
            data.pop("config_ids", None)
            TicketHandler.create_ticket_flow_config(**data, operator=request.user.username)
        return Response()

    @swagger_auto_schema(
        operation_summary=_("创建单据流程规则"),
        request_body=CreateTicketFlowConfigSerializer(),
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=CreateTicketFlowConfigSerializer)
    def create_ticket_flow_config(self, request, *args, **kwargs):
        data = self.params_validate(self.get_serializer_class())
        TicketHandler.create_ticket_flow_config(**data, operator=request.user.username)
        return Response()

    @swagger_auto_schema(
        operation_summary=_("查询单据流程规则集群是否重复"),
        query_serializer=CheckTicketFlowConfigClusterRepeatSerializer(),
        auto_schema=_NoFilterSwaggerAutoSchema,
        tags=[TICKET_TAG],
    )
    @action(methods=["GET"], detail=False, serializer_class=CheckTicketFlowConfigClusterRepeatSerializer)
    def check_ticket_flow_config_cluster_repeat(self, request, *args, **kwargs):
        data = self.params_validate(self.get_serializer_class())
        return Response(TicketHandler.check_ticket_flow_config_cluster_repeat(**data))

    @swagger_auto_schema(
        operation_summary=_("查询单据流程规则集群标签是否重复"),
        request_body=CheckTicketFlowConfigClusterTagRepeatSerializer(),
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=CheckTicketFlowConfigClusterTagRepeatSerializer)
    def check_ticket_flow_config_cluster_tag_repeat(self, request, *args, **kwargs):
        data = self.params_validate(self.get_serializer_class())
        return Response(TicketHandler.check_ticket_flow_config_cluster_tag_repeat(**data))

    @swagger_auto_schema(
        operation_summary=_("删除单据流程规则"),
        request_body=DeleteTicketFlowConfigSerializer(),
        tags=[TICKET_TAG],
    )
    @action(methods=["DELETE"], detail=False, serializer_class=DeleteTicketFlowConfigSerializer)
    def delete_ticket_flow_config(self, request, *args, **kwargs):
        config_ids = self.params_validate(self.get_serializer_class())["config_ids"]
        TicketFlowsConfig.objects.filter(id__in=config_ids).delete()
        return Response()

    @common_swagger_auto_schema(
        operation_summary=_("快速部署云区域组件"),
        request_body=FastCreateCloudComponentSerializer(),
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=FastCreateCloudComponentSerializer)
    def fast_create_cloud_component(self, request, *args, **kwargs):
        """快速创建云区域组件 TODO: 目前部署方案暂支持两台, 后续可以拓展"""
        validated_data = self.params_validate(self.get_serializer_class())
        bk_cloud_id = validated_data["bk_cloud_id"]
        ips = validated_data["ips"]
        bk_biz_id = validated_data["bk_biz_id"]
        TicketHandler.fast_create_cloud_component_method(bk_biz_id, bk_cloud_id, ips, request.user.username)
        return Response()

    @swagger_auto_schema(
        operation_summary=_("批量待办处理"),
        request_body=BatchTodoOperateSerializer(),
        responses={status.HTTP_200_OK: TodoSerializer(many=True)},
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=BatchTodoOperateSerializer)
    def batch_process_todo(self, request, *args, **kwargs):
        """
        批量处理待办: 返回处理后的待办列表
        """
        data = self.params_validate(self.get_serializer_class())
        user = request.user.username
        return Response(TicketHandler.batch_process_todo(user=user, **data))

    @swagger_auto_schema(
        operation_summary=_("批量单据待办处理"),
        request_body=BatchTicketOperateSerializer(),
        responses={status.HTTP_200_OK: TodoSerializer(many=True)},
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=BatchTicketOperateSerializer)
    def batch_process_ticket(self, request, *args, **kwargs):
        """
        批量处理单据的待办，处理单据的第一个todo
        根据todo的类型可以触发不同的factor函数
        """
        data = self.params_validate(self.get_serializer_class())
        return Response(TicketHandler.batch_process_ticket(username=request.user.username, **data))

    @swagger_auto_schema(
        operation_summary=_("获取单据关联任务流程信息"),
        query_serializer=GetInnerFlowSerializer(),
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=GetInnerFlowSerializer, filter_class=None)
    def get_inner_flow_infos(self, request, *args, **kwargs):
        """
        获取单据关联后台任务的信息
        """
        ticket_ids = self.params_validate(self.get_serializer_class())["ticket_ids"].split(",")
        inner_flows = Flow.objects.filter(flow_type__in=FLOW_TASK_TYPES, ticket_id__in=ticket_ids).values(
            "ticket_id", "flow_obj_id", "flow_alias", "err_msg", "status"
        )
        ticket__inner_flow_map: Dict[int, List] = {int(t_id): [] for t_id in ticket_ids}
        for flow in inner_flows:
            # 快速判断流程树是否存在：有root_id，不包含error_msg，并且流程状态是执行过
            has_tree = bool(
                flow["flow_obj_id"] and not flow["err_msg"] and flow["status"] not in FLOW_NOT_EXECUTE_STATUS
            )
            flow_info = {"flow_id": flow["flow_obj_id"], "flow_alias": flow["flow_alias"], "pipeline_tree": has_tree}
            # 默认只将产生过pipeline tree的返回给前端
            if has_tree:
                ticket__inner_flow_map[flow["ticket_id"]].append(flow_info)
        return Response(ticket__inner_flow_map)

    @common_swagger_auto_schema(
        operation_summary=_("查询集群域名是否重复"),
        tags=[TICKET_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=CheckDomainRepeatSerializer)
    def check_domain_repeat(self, request, *args, **kwargs):
        validated_data = self.params_validate(self.get_serializer_class())
        return Response(
            CheckDomainRepeatHandler(validated_data["cluster_type"]).check_domain(
                validated_data["domains"], validated_data["db_app_abbr"], validated_data["db_module_id"]
            )
        )
