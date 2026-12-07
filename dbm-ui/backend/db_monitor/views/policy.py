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
import ast
import json
import logging

from django.core.cache import cache
from django.db.models import CharField, Q, Value
from django.db.models.functions import Cast, Concat
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django_filters import rest_framework as filters
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from backend import env
from backend.bk_web.pagination import AuditedLimitOffsetPagination
from backend.bk_web.swagger import common_swagger_auto_schema
from backend.bk_web.viewsets import AuditedModelViewSet
from backend.components import BKMonitorV3Api
from backend.configuration.constants import PLAT_BIZ_ID
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import AppCache, Cluster, DBModule, ProxyInstance, StorageInstance, TenDBClusterSpiderExt
from backend.db_monitor import constants, serializers, tag_policy
from backend.db_monitor.handlers import get_policy_threshold
from backend.db_monitor.models import MonitorPolicy
from backend.db_monitor.views.callbacks import kafka  # noqa: F401 - 注册 Kafka 告警回调
from backend.db_monitor.views.callbacks import mysql  # noqa: F401 - 注册 MySQL 告警回调
from backend.db_monitor.views.callbacks import redis  # noqa: F401 - 注册 Redis 告警回调
from backend.db_monitor.views.callbacks.base import AlarmCallback
from backend.iam_app.dataclass import ResourceEnum
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.handlers.drf_perm.base import DBManagePermission, RejectPermission
from backend.iam_app.handlers.drf_perm.monitor import (
    MonitorPolicyBatchDestroyPermission,
    MonitorPolicyBatchUpdateNotifyGroupPermission,
    MonitorPolicyClonePermission,
    MonitorPolicyCreatePermission,
    MonitorPolicyListPermission,
    MonitorPolicyManagePermission,
    MonitorPolicyResetPermission,
    MonitorPolicyRetrievePermission,
)
from backend.iam_app.handlers.permission import Permission
from backend.ticket.models import Ticket
from backend.utils.trace import detached_root_span

logger = logging.getLogger("root")


class MonitorPolicyListFilter(filters.FilterSet):
    id = filters.NumberFilter(field_name="id", label=_("ID"))
    name = filters.CharFilter(field_name="name", lookup_expr="icontains", label=_("策略名"))
    updater = filters.CharFilter(lookup_expr="exact", label=_("更新人"))
    creator = filters.CharFilter(lookup_expr="creator", label=_("创建人"))
    db_type = filters.CharFilter(lookup_expr="exact", label=_("db类型"))
    target_keyword = filters.CharFilter(lookup_expr="icontains", label=_("目标关键字检索"))
    target_level = filters.CharFilter(method="filter_target_level", label=_("策略来源"))
    is_enabled = filters.BooleanFilter(label=_("是否启用"))
    monitor_policy_ids = filters.CharFilter(method="filter_monitor_policy_id", label=_("监控策略ID列表"))
    bk_biz_id = filters.NumberFilter(method="filter_bk_biz_id", label=_("业务ID"))

    # 如果只需要开区间，可以简化配置，这里的注释留作学习示例
    # (create_at_after, create_at_before): create_at_after=2023-09-05 14:29:00&create_at_before=2023-09-05 14:30:05
    create_at = filters.DateTimeFromToRangeFilter("create_at")
    # 拆分rangeFilter，支持两端闭区间
    create_at_before = filters.DateTimeFilter(field_name="create_at", lookup_expr="lte")
    create_at_after = filters.DateTimeFilter(field_name="create_at", lookup_expr="gte")

    # 需要利用Q查询
    notify_groups = filters.CharFilter(method="filter_notify_groups", label=_("告警组"))

    def filter_notify_groups(self, queryset, name, value):
        """过滤多个告警组: value=1,2,3"""

        qs = Q()
        for group in map(lambda x: int(x), value.split(",")):
            qs = qs | Q(notify_groups__contains=group)

        return queryset.filter(qs)

    def filter_monitor_policy_id(self, queryset, name, value):
        """过滤多个策略ID: value=1,2,3"""
        return queryset.filter(monitor_policy_id__in=value.split(","))

    def filter_bk_biz_id(self, queryset, name, value):
        """默认包含平台告警策略"""
        return queryset.filter(bk_biz_id__in=[PLAT_BIZ_ID, value])

    def filter_target_level(self, queryset, name, value):
        """策略来源"""
        return queryset.filter(target_level__in=value.split(","))

    class Meta:
        model = MonitorPolicy
        fields = [
            "id",
            "bk_biz_id",
            "name",
            "db_type",
            "updater",
            "creator",
            "create_at_before",
            "create_at_after",
            "is_enabled",
            "target_keyword",
            "notify_groups",
            "target_level",
        ]


@method_decorator(
    name="list",
    decorator=common_swagger_auto_schema(
        operation_summary=_("获取策略列表"),
        tags=[constants.SWAGGER_TAG],
        responses={status.HTTP_200_OK: serializers.MonitorPolicyListSerializer()},
    ),
)
@method_decorator(
    name="retrieve",
    decorator=common_swagger_auto_schema(
        operation_summary=_("获取策略详情"),
        tags=[constants.SWAGGER_TAG],
        responses={status.HTTP_200_OK: serializers.MonitorPolicySerializer()},
    ),
)
@method_decorator(
    name="update",
    decorator=common_swagger_auto_schema(tags=[constants.SWAGGER_TAG]),
)
@method_decorator(
    name="destroy",
    decorator=common_swagger_auto_schema(operation_summary=_("删除策略"), tags=[constants.SWAGGER_TAG]),
)
@method_decorator(
    name="create",
    decorator=common_swagger_auto_schema(tags=[constants.SWAGGER_TAG]),
)
class MonitorPolicyViewSet(AuditedModelViewSet):
    """监控策略管理"""

    pagination_class = AuditedLimitOffsetPagination
    queryset = MonitorPolicy.objects.order_by("-create_at")

    http_method_names = ["get", "post", "delete"]
    filter_class = MonitorPolicyListFilter
    ordering_fields = ("-create_at",)

    def _get_custom_permissions(self):
        if self.action == "list":
            return [MonitorPolicyListPermission()]
        elif self.action == "create":
            return [MonitorPolicyCreatePermission()]
        elif self.action == "retrieve":
            return [MonitorPolicyRetrievePermission()]
        elif self.action in ["update_strategy", "destroy", "enable", "disable"]:
            return [MonitorPolicyManagePermission()]
        elif self.action == "clone_strategy":
            return [MonitorPolicyClonePermission()]
        elif self.action == "patch_destroy":
            return [MonitorPolicyBatchDestroyPermission()]
        elif self.action == "batch_update_notify_group":
            return [MonitorPolicyBatchUpdateNotifyGroupPermission()]
        elif self.action == "reset":
            return [MonitorPolicyResetPermission()]
        elif self.action in ["callback", "alarm_callback"]:
            # 监控平台回调，通过 Bearer Token 校验
            return []
        elif self.action == "search_alarm_strategy":
            # 监控侧策略 ID 不是本地主键，按 DBM 本地策略归属鉴权。
            monitor_policy_id = self.params_validate(serializers.AlarmStrategySerializer)["monitor_policy_id"]
            biz_ids = (
                MonitorPolicy.objects.filter(monitor_policy_id=monitor_policy_id)
                .order_by()
                .values_list("bk_biz_id", flat=True)
                .distinct()
            )
            if len(biz_ids) != 1:
                raise ValidationError(_("无法确定监控策略所属业务"))
            return [] if biz_ids[0] == PLAT_BIZ_ID else [DBManagePermission(bk_biz_id=biz_ids[0])]
        elif self.action in [
            "get_policy_threshold",
            "cluster_list",
            "instance_list",
            "ip_list",
            "instance_role_list",
            "db_module_list",
        ]:
            # 均以 bk_biz_id 为必填参数，按业务管理权限校验
            return [DBManagePermission()]
        # 兜底拒绝，避免新增接口忘记分配权限类
        return [RejectPermission()]

    @classmethod
    def _get_login_exempt_view_func(cls):
        # 需要豁免的接口方法与名字
        return {"post": [cls.callback.__name__, cls.alarm_callback.__name__], "put": [], "get": [], "delete": []}

    def get_serializer_class(self):
        if self.action == "list":
            return serializers.MonitorPolicyListSerializer
        if self.action == "create":
            return serializers.MonitorPolicyCreateSerializer
        return serializers.MonitorPolicySerializer

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["events"] = json.loads(cache.get(constants.MONITOR_EVENTS, "{}"))
        if self.action == "list":
            # 列表查询固定带 bk_biz_id，一次性查出该业务下全部集群标签，避免标签条件状态逐条查库
            context["tag_values_cache"] = tag_policy.get_biz_tag_values_cache(
                self.request.query_params.get("bk_biz_id", "")
            )
        return context

    @Permission.decorator_external_permission_field(
        param_field=lambda d: {ResourceEnum.DBTYPE.id: d["db_type"], ResourceEnum.BUSINESS.id: d["bk_biz_id"]},
        actions=[ActionEnum.MONITOR_POLICY_MANAGE],
        resource_meta=[ResourceEnum.DBTYPE, ResourceEnum.BUSINESS],
    )
    @Permission.decorator_permission_field(
        id_field=lambda d: d["id"],
        data_field=lambda d: d["results"],
        actions=ActionEnum.get_actions_by_resource(ResourceEnum.MONITOR_POLICY.id),
        resource_meta=ResourceEnum.MONITOR_POLICY,
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @common_swagger_auto_schema(
        operation_summary=_("启用策略"),
        tags=[constants.SWAGGER_TAG],
        request_body=serializers.MonitorPolicyEmptySerializer(),
    )
    @action(methods=["POST"], detail=True)
    def enable(self, request, *args, **kwargs):
        return Response(self.get_object().enable())

    @common_swagger_auto_schema(
        operation_summary=_("停用策略"),
        tags=[constants.SWAGGER_TAG],
        request_body=serializers.MonitorPolicyEmptySerializer(),
    )
    @action(methods=["POST"], detail=True)
    def disable(self, request, *args, **kwargs):
        return Response(self.get_object().disable())

    @common_swagger_auto_schema(
        operation_summary=_("克隆策略"),
        tags=[constants.SWAGGER_TAG],
        request_body=serializers.MonitorPolicyCloneSerializer(),
    )
    @action(methods=["POST"], detail=False, serializer_class=serializers.MonitorPolicyCloneSerializer)
    def clone_strategy(self, request, *args, **kwargs):
        return Response(MonitorPolicy.clone(self.validated_data, request.user.username))

    @common_swagger_auto_schema(
        operation_summary=_("更新策略"),
        tags=[constants.SWAGGER_TAG],
        request_body=serializers.MonitorPolicyUpdateSerializer(),
    )
    @action(methods=["POST"], detail=True, serializer_class=serializers.MonitorPolicyUpdateSerializer)
    def update_strategy(self, request, *args, **kwargs):
        return Response(self.get_object().update(self.validated_data, request.user.username))

    @common_swagger_auto_schema(
        operation_summary=_("批量更新策略告警组"),
        tags=[constants.SWAGGER_TAG],
        request_body=serializers.BatchUpdateMonitorPolicyNotifySerializer(),
    )
    @action(methods=["POST"], detail=False, serializer_class=serializers.BatchUpdateMonitorPolicyNotifySerializer)
    def batch_update_notify_group(self, request, *args, **kwargs):
        notify_groups = self.validated_data["notify_groups"]
        bk_biz_id = self.validated_data["bk_biz_id"]
        app_cache = AppCache.objects.filter(bk_biz_id=bk_biz_id).first()
        # 更新较慢考虑采用多线程方案
        policy_map = MonitorPolicy.objects.in_bulk(id_list=[info["policy_id"] for info in notify_groups])
        for info in notify_groups:
            policy = policy_map[info["policy_id"]]
            notify_config = policy.notify_config
            if self.validated_data.get("voice_notice"):
                notify_config["voice_notice"] = self.validated_data["voice_notice"]
            # 批量替换等于平台策略的时候要走克隆
            if policy.target_level == "platform":
                app_tag = app_cache.db_app_abbr or str(app_cache.bk_biz_id)
                params = {
                    "agg_info": policy.agg_info,
                    "bk_biz_id": bk_biz_id,
                    "custom_conditions": policy.custom_conditions,
                    "detects_config": policy.detects_config,
                    "is_enabled": policy.is_enabled,
                    "name": f"DBM#{app_tag} {policy.name}",
                    "no_data_config": policy.no_data_config,
                    "notify_config": notify_config,
                    "notify_rules": policy.notify_rules,
                    "parent_id": policy.id,
                    "policy_tag": "inner",
                    "targets": [
                        {
                            "level": "appid",
                            "rule": {
                                "key": "appid",
                                "method": policy.targets[0]["rule"]["method"],
                                "value": [str(bk_biz_id)],
                            },
                        }
                    ],
                    "test_rules": policy.test_rules,
                    "notify_groups": info["groups"],
                }
                policy.clone(params, username=request.user.username)
            else:
                params = {"notify_groups": info["groups"], "notify_config": notify_config}
                policy.update(params, username=request.user.username)
        return Response()

    @common_swagger_auto_schema(
        operation_summary=_("全局策略恢复初始值"),
        tags=[constants.SWAGGER_TAG],
        request_body=serializers.MonitorPolicyResetSerializer(),
    )
    @action(methods=["POST"], detail=False, serializer_class=serializers.MonitorPolicyResetSerializer)
    def reset(self, request, *args, **kwargs):
        policy_id = self.validated_data["policy_id"]
        policy = MonitorPolicy.objects.filter(id=policy_id).first()
        db_type = policy.db_type
        name = policy.name
        MonitorPolicy.sync_plat_monitor_policy(db_type=db_type, specified_name=name, force=True)
        return Response()

    @common_swagger_auto_schema(
        operation_summary=_("查询策略阈值"),
        tags=[constants.SWAGGER_TAG],
        query_serializer=serializers.GetPolicyThreshold,
    )
    @action(
        methods=["GET"],
        detail=False,
        serializer_class=serializers.GetPolicyThreshold,
        pagination_class=None,
        filter_class=None,
    )
    def get_policy_threshold(self, request, *args, **kwargs):
        data = self.validated_data
        result = get_policy_threshold(**data)
        return Response(result)

    @common_swagger_auto_schema(
        operation_summary=_("根据db类型查询集群列表"),
        tags=[constants.SWAGGER_TAG],
        query_serializer=serializers.ListClusterSerializer,
    )
    @action(
        methods=["GET"],
        detail=False,
        serializer_class=serializers.ListClusterSerializer,
        pagination_class=None,
        filter_class=None,
    )
    def cluster_list(self, request, *args, **kwargs):
        dbtype = self.validated_data.get("dbtype")
        bk_biz_id = self.validated_data["bk_biz_id"]
        clusters = Cluster.objects.filter(bk_biz_id=bk_biz_id)
        if dbtype:
            clusters = clusters.filter(cluster_type__in=ClusterType.db_type_to_cluster_types(dbtype))

        return Response(clusters.values_list("immute_domain", flat=True))

    @common_swagger_auto_schema(
        operation_summary=_("根据db类型查询实例列表"),
        tags=[constants.SWAGGER_TAG],
        query_serializer=serializers.ListClusterSerializer,
    )
    @action(
        methods=["GET"],
        detail=False,
        serializer_class=serializers.ListClusterSerializer,
        pagination_class=None,
        filter_class=None,
    )
    def instance_list(self, request, *args, **kwargs):
        bk_biz_id = self.validated_data["bk_biz_id"]
        storage_instances = (
            StorageInstance.objects.select_related("machine")
            .filter(bk_biz_id=bk_biz_id)
            .annotate(
                instance=Concat(
                    Cast("machine__ip", output_field=CharField()), Value("-"), Cast("port", output_field=CharField())
                )
            )
            .values_list("instance", flat=True)
        )
        proxy_instances = (
            ProxyInstance.objects.select_related("machine")
            .filter(bk_biz_id=bk_biz_id)
            .annotate(
                instance=Concat(
                    Cast("machine__ip", output_field=CharField()), Value("-"), Cast("port", output_field=CharField())
                )
            )
            .values_list("instance", flat=True)
        )
        return Response(list(storage_instances) + list(proxy_instances))

    @common_swagger_auto_schema(
        operation_summary=_("根据db类型查询IP列表"),
        tags=[constants.SWAGGER_TAG],
        query_serializer=serializers.ListClusterSerializer,
    )
    @action(
        methods=["GET"],
        detail=False,
        serializer_class=serializers.ListClusterSerializer,
        pagination_class=None,
        filter_class=None,
    )
    def ip_list(self, request, *args, **kwargs):
        bk_biz_id = self.validated_data["bk_biz_id"]
        storage_ips = (
            StorageInstance.objects.select_related("machine")
            .filter(bk_biz_id=bk_biz_id)
            .values_list("machine__ip", flat=True)
        )
        proxy_ips = (
            ProxyInstance.objects.select_related("machine")
            .filter(bk_biz_id=bk_biz_id)
            .values_list("machine__ip", flat=True)
        )
        return Response(list(set(list(storage_ips) + list(proxy_ips))))

    @common_swagger_auto_schema(
        operation_summary=_("根据db类型查询角色列表"),
        tags=[constants.SWAGGER_TAG],
        query_serializer=serializers.ListClusterSerializer,
    )
    @action(
        methods=["GET"],
        detail=False,
        serializer_class=serializers.ListClusterSerializer,
        pagination_class=None,
        filter_class=None,
    )
    def instance_role_list(self, request, *args, **kwargs):
        bk_biz_id = self.validated_data["bk_biz_id"]
        storage_roles = StorageInstance.objects.filter(bk_biz_id=bk_biz_id).values_list("instance_role", flat=True)
        proxy_roles = ProxyInstance.objects.filter(bk_biz_id=bk_biz_id).values_list("access_layer", flat=True)
        # 添加spider 相关角色
        spider_roles = TenDBClusterSpiderExt.objects.filter(instance__bk_biz_id=bk_biz_id).values_list(
            "spider_role", flat=True
        )
        return Response(list(set(list(storage_roles) + list(proxy_roles) + list(spider_roles))))

    @common_swagger_auto_schema(
        operation_summary=_("根据db类型查询模块列表"),
        tags=[constants.SWAGGER_TAG],
        query_serializer=serializers.ListModuleSerializer,
    )
    @action(
        methods=["GET"],
        detail=False,
        serializer_class=serializers.ListModuleSerializer,
        pagination_class=None,
        filter_class=None,
    )
    def db_module_list(self, request, *args, **kwargs):
        dbtype = self.validated_data["dbtype"]
        bk_biz_id = self.validated_data["bk_biz_id"]
        return Response(
            DBModule.objects.filter(
                cluster_type__in=ClusterType.db_type_to_cluster_types(dbtype), bk_biz_id=bk_biz_id
            ).values("db_module_id", "db_module_name")
        )

    @common_swagger_auto_schema(
        operation_summary=_("告警策略回调（处理套餐）"),
        tags=[constants.SWAGGER_TAG],
        request_body=serializers.MySQLAlarmCallbackDataSerializer,
    )
    @action(
        methods=["POST"],
        detail=False,
        url_path="alarm_callback",
        serializer_class=serializers.MySQLAlarmCallbackDataSerializer,
        permission_classes=[AllowAny],
    )
    @detached_root_span
    def alarm_callback(self, request, *args, **kwargs):
        # 处理套餐: dbm_alarm_http_callback. 定义在 ALARM_CALLBACK_ACTIONS
        logger.info("[alarm_callback] request data: %s", json.dumps(request.data))
        # 监控回调需要使用 Bearer Token 进行验证
        # 从请求头中获取 Authorization 头
        auth_header = request.headers.get("Authorization")
        if not auth_header:
            raise PermissionError("Missing Authorization header")
        # 提取 Bearer Token
        token = auth_header.split(" ")[1]
        if token != env.BKMONITOR_BEARER_TOKEN:
            raise PermissionError("Bearer token is not valid")

        # 根据告警回调数据分发到匹配的回调处理器
        callback_data = self.validated_data
        # appointees 格式为 Python 列表的 str 表示，如 "['user1', 'user2']"，需要用 ast.literal_eval 解析
        try:
            callback_data["appointees"] = ast.literal_eval(callback_data["appointees"])
        except (ValueError, SyntaxError):
            # 兜底：如果解析失败，按逗号分隔处理
            callback_data["appointees"] = [r.strip() for r in callback_data["appointees"].split(",") if r.strip()]
        if not callback_data["appointees"]:
            # 告警恢复中/被抑制，可能会导致告警接收人为空
            logger.warning(
                "[alarm_callback] no receivers found in callback_data for %s",
                json.dumps(callback_data["callback_message"]["event"]),
            )
        else:
            AlarmCallback.dispatch(callback_data)
        return Response()

    @common_swagger_auto_schema(
        operation_summary=_("告警策略回调（故障自愈）"),
        tags=[constants.SWAGGER_TAG],
        request_body=serializers.AlarmCallBackDataSerializer,
    )
    @action(
        methods=["POST"],
        detail=False,
        serializer_class=serializers.AlarmCallBackDataSerializer,
        permission_classes=[AllowAny],
    )
    @detached_root_span
    def callback(self, request, *args, **kwargs):
        # 处理套餐: dbm_autofix_http_callback. 定义在 ALARM_CALLBACK_ACTIONS
        # 监控回调需要使用 Bearer Token 进行验证
        # 从请求头中获取 Authorization 头
        auth_header = request.headers.get("Authorization")
        if not auth_header:
            raise PermissionError("Missing Authorization header")
        # 提取 Bearer Token
        token = auth_header.split(" ")[1]
        if token != env.BKMONITOR_BEARER_TOKEN:
            raise PermissionError("Bearer token is not valid")
        return Response(Ticket.create_ticket_from_bk_monitor(self.validated_data))

    @common_swagger_auto_schema(
        operation_summary=_("查询监控的策略信息"),
        tags=[constants.SWAGGER_TAG],
        query_serializer=serializers.AlarmStrategySerializer,
    )
    @action(
        methods=["GET"],
        detail=False,
        serializer_class=serializers.AlarmStrategySerializer,
        pagination_class=None,
        filter_class=None,
    )
    def search_alarm_strategy(self, request, *args, **kwargs):
        # 监控侧统一托管在 DBA 业务。
        bk_biz_id = env.DBA_APP_BK_BIZ_ID
        monitor_policy_id = self.params_validate(serializers.AlarmStrategySerializer)["monitor_policy_id"]

        data = {}

        res = BKMonitorV3Api.search_alarm_strategy(
            {
                "conditions": [{"key": "strategy_id", "value": [monitor_policy_id]}],
                "bk_biz_id": bk_biz_id,
            },
            use_admin=True,
        )

        if res:
            metric_ids = []
            agg_dimension = []
            data["data_source_list"] = []
            strategy_config_list = res.get("strategy_config_list", [])
            for config in strategy_config_list:
                for item in config["items"]:
                    for query_config in item["query_configs"]:
                        data["data_source_list"].append(
                            {
                                "data_source_label": query_config["data_source_label"],
                                "data_type_label": query_config["data_type_label"],
                            }
                        )
                        agg_dimension.extend(query_config.get("agg_dimension", []))
                        metric_ids.append(query_config["metric_id"])

            data["agg_dimension"] = list(set(agg_dimension))
            if metric_ids:
                metric_info = BKMonitorV3Api.metric_list(
                    params={"bk_biz_id": bk_biz_id, "conditions": [{"key": "metric_id", "value": metric_ids}]},
                    use_admin=True,
                )
                data["metric_list"] = metric_info.get("metric_list", [])

        return Response(data)

    @common_swagger_auto_schema(
        operation_summary=_("批量恢复默认"),
        tags=[constants.SWAGGER_TAG],
        request_body=serializers.PatchDestroySerializer,
    )
    @action(
        methods=["POST"],
        detail=False,
        serializer_class=serializers.PatchDestroySerializer,
    )
    def patch_destroy(self, request, *args, **kwargs):
        policy_ids = self.validated_data["ids"]
        for policy in MonitorPolicy.objects.filter(id__in=policy_ids, target_level=constants.TargetLevel.APP):
            policy.delete()
        return Response()
