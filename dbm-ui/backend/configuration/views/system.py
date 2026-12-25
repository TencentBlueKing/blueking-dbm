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

from django.shortcuts import get_object_or_404
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response

from backend import env
from backend.bk_web import viewsets
from backend.bk_web.swagger import common_swagger_auto_schema
from backend.components import BKBaseApi
from backend.configuration.common_sqls import DB_TYPE__COMMON_SQL_MAP, PROXY_COMMON_SQL_STATEMENTS
from backend.configuration.constants import (
    BIZ_DEFAULT_CONFIGS,
    DEFAULT_LOG_DOWNLOAD_PAGE_SIZE,
    DEFAULT_LOG_LINES_CONFIG,
    DEFAULT_MACHINE_PROPERTY,
    DISK_CLASSES,
    SystemSettingsEnum,
)
from backend.configuration.models.system import BizSettings, SystemSettings
from backend.configuration.serializers import (
    BatchUpdateBizSettingsSerializer,
    BizSettingsSerializer,
    GetCommonSQLSerializer,
    ListBizSettingsResponseSerializer,
    ListBizSettingsSerializer,
    UpdateBizSettingsSerializer,
)
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import AppCache
from backend.db_services.cmdb.biz import get_resource_biz
from backend.db_services.ipchooser.constants import IDLE_HOST_MODULE
from backend.flow.utils.cc_manage import CcManage
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.dataclass.resources import ResourceEnum
from backend.iam_app.handlers.drf_perm.base import DBManagePermission, RejectPermission, ResourceActionPermission
from backend.iam_app.handlers.drf_perm.dbconfig import BizBatchSettingsPermission, BizSettingsPermission

tags = [_("系统设置")]


class SystemSettingsViewSet(viewsets.SystemViewSet):
    """系统设置视图"""

    action_permission_map = {
        ("sensitive_environ",): [RejectPermission()],
        (
            "disk_classes",
            "device_classes",
            "duty_notice_config",
            "environ",
            "common_sqls",
            "machine_property",
            "builtin_labels",
            "operation_data_switch",
            "update_duty_notice_config",
        ): [],
    }
    default_permission_class = [ResourceActionPermission([ActionEnum.GLOBAL_MANAGE])]

    @common_swagger_auto_schema(
        operation_summary=_("查询内置标签"),
        tags=tags,
    )
    @action(methods=["GET"], detail=False)
    def builtin_labels(self, request, *args, **kwargs):
        return Response(SystemSettings.get_setting_value(SystemSettingsEnum.BUILTIN_LABELS.value, default=[]))

    @common_swagger_auto_schema(
        operation_summary=_("查询磁盘类型"),
        tags=tags,
    )
    @action(methods=["GET"], detail=False)
    def disk_classes(self, request, *args, **kwargs):
        return Response(DISK_CLASSES)

    @common_swagger_auto_schema(
        operation_summary=_("查询平台常用SQL语句"), tags=tags, query_serializer=GetCommonSQLSerializer()
    )
    @action(methods=["GET"], detail=False, serializer_class=GetCommonSQLSerializer)
    def common_sqls(self, request, *args, **kwargs):
        db_type = self.validated_data["db_type"]
        is_proxy = self.validated_data["is_proxy"]
        if is_proxy:
            return Response(PROXY_COMMON_SQL_STATEMENTS)
        return Response(DB_TYPE__COMMON_SQL_MAP.get(db_type, []))

    @common_swagger_auto_schema(
        operation_summary=_("查询机型类型"),
        tags=tags,
    )
    @action(methods=["GET"], detail=False)
    def device_classes(self, request, *args, **kwargs):
        return Response(SystemSettings.get_setting_value(SystemSettingsEnum.DEVICE_CLASSES.value, default=[]))

    @common_swagger_auto_schema(
        operation_summary=_("查询doris 低频存储开关"),
        tags=tags,
    )
    @action(methods=["GET"], detail=False)
    def doris_cos_switch(self, request, *args, **kwargs):
        return Response(
            SystemSettings.get_setting_value(
                SystemSettingsEnum.DORIS_COS_SWITCH.value, default={"DORIS_COS_SWITCH": False}
            )
        )

    @common_swagger_auto_schema(operation_summary=_("查询环境变量"), tags=tags)
    @action(detail=False, methods=["get"])
    def environ(self, request):
        """按需提供非敏感环境变量"""
        envs = {
            "APP_CODE": env.APP_CODE,
            "APP_VERSION": env.APP_VERSION,
            "BK_DOMAIN": env.BK_DOMAIN,
            "BK_HELPER_URL": env.BK_HELPER_URL,
            "BKPAAS_SHARED_RES_URL": env.BKPAAS_SHARED_RES_URL,
            "BK_DBM_URL": env.BK_SAAS_HOST,
            "DBA_APP_BK_BIZ_ID": env.DBA_APP_BK_BIZ_ID,
            "DBA_APP_BK_BIZ_NAME": AppCache.get_biz_name(env.DBA_APP_BK_BIZ_ID),
            "RESOURCE_INDEPENDENT_BIZ": get_resource_biz(),
            "RESOURCE_INDEPENDENT_BIZ_NAME": AppCache.get_biz_name(get_resource_biz()),
            "CC_MANAGE_TOPO": SystemSettings.get_setting_value(key=SystemSettingsEnum.MANAGE_TOPO),
            "AFFINITY": SystemSettings.get_setting_value(key=SystemSettingsEnum.AFFINITY.value),
            "ENABLE_EXTERNAL_PROXY": env.ENABLE_EXTERNAL_PROXY,
            "DBA_ROBOT": SystemSettings.get_setting_value(key=SystemSettingsEnum.DBA_ROBOT.value, default={}),
            "ENABLE_DBM_AI": env.ENABLE_DBM_AI,
            "DNS_DOMAIN_SERVICE_ENABLED": env.DNS_DOMAIN_SERVICE_ENABLED,
            "CLUSTER_DOMAIN_SUFFIX": ClusterType.get_domain_suffix(ClusterType.TenDBHA),
            "USER_MANAGE_FRONTEND_APIGW_DOMAIN": env.USER_MANAGE_FRONTEND_APIGW_DOMAIN,
            "RUM_ENABLED": env.RUM_ENABLED,
            "RUM_APP_NAME": env.RUM_APP_NAME,
            "RUM_TOKEN": env.RUM_TOKEN,
            "LOG_DOWNLOAD_PAGE_SIZE": SystemSettings.get_setting_value(
                SystemSettingsEnum.LOG_DOWNLOAD_PAGE_SIZE.value, default=DEFAULT_LOG_DOWNLOAD_PAGE_SIZE
            ),
            "LOG_LINES_CONFIG": SystemSettings.get_setting_value(
                SystemSettingsEnum.LOG_LINES_CONFIG.value, default=DEFAULT_LOG_LINES_CONFIG
            ),
        }
        # 非外部环境，补充额外环境变量
        if not env.ENABLE_EXTERNAL_PROXY and not env.ENABLE_OPEN_EXTERNAL_PROXY:
            envs.update(
                {
                    "CC_IDLE_MODULE_ID": CcManage(env.DBA_APP_BK_BIZ_ID, "")
                    .get_biz_internal_module(env.DBA_APP_BK_BIZ_ID)
                    .get(IDLE_HOST_MODULE, {})
                    .get("bk_module_id"),
                    "BK_COMPONENT_API_URL": env.BK_COMPONENT_API_URL,
                    "BK_CMDB_URL": env.BK_CMDB_URL,
                    "BK_NODEMAN_URL": env.BK_NODEMAN_URL,
                    "BK_SCR_URL": env.BK_SCR_URL,
                    "BKDATA_FRONTEND_REPORT_URL": BKBaseApi.get_bkdata_frontend_report_url(),
                    # TODO: ai-agent临时配置多个url，后续二次开发做成api接口模式
                    "BK_AIDEV_URL": env.BK_AIDEV_URL,
                    "BK_AIDEV_LOG_ANALYSIS_URL": env.BK_AIDEV_LOG_ANALYSIS_URL,
                    "BKMONITOR_URL": env.BKMONITOR_URL,
                    "BK_HCM_URL": env.BK_HCM_URL,
                    "BK_IAM_URL": env.BK_IAM_URL,
                    "BK_USER_MANAGE_URL": env.BK_USER_MANAGE_URL,
                }
            )
        return Response(envs)

    @common_swagger_auto_schema(operation_summary=_("查询敏感环境变量"), tags=tags)
    @action(detail=False, methods=["get"])
    def sensitive_environ(self, request):
        """按需提供敏感环境变量"""
        dbm_report = SystemSettings.get_setting_value(key=SystemSettingsEnum.BKM_DBM_REPORT.value)
        return Response(
            {
                "MONITOR_METRIC_DATA_ID": dbm_report["metric"]["data_id"],
                "MONITOR_EVENT_DATA_ID": dbm_report["event"]["data_id"],
                "MONITOR_METRIC_ACCESS_TOKEN": dbm_report["metric"]["token"],
                "MONITOR_EVENT_ACCESS_TOKEN": dbm_report["event"]["token"],
                "MONITOR_SERVICE": dbm_report["proxy"],
            }
        )

    @common_swagger_auto_schema(
        operation_summary=_("查询主机属性开关配置"),
        tags=tags,
    )
    @action(methods=["GET"], detail=False, pagination_class=None)
    def machine_property(self, request, *args, **kwargs):
        return Response(
            SystemSettings.get_setting_value(
                SystemSettingsEnum.MACHINE_PROPERTY.value, default=DEFAULT_MACHINE_PROPERTY
            )
        )

    @common_swagger_auto_schema(
        operation_summary=_("查询平台运营数据开关配置"),
        tags=tags,
    )
    @action(methods=["GET"], detail=False, pagination_class=None)
    def operation_data_switch(self, request, *args, **kwargs):
        return Response(
            SystemSettings.get_setting_value(SystemSettingsEnum.OPERATION_DATA_SWITCH.value, default=False)
        )


def biz_settings_biz_getter(request, view):
    """以路由 pk 对应记录的业务鉴权"""
    return [get_object_or_404(BizSettings, pk=view.kwargs["pk"]).bk_biz_id]


class BizSettingsViewSet(viewsets.AuditedModelViewSet):
    """业务设置视图"""

    serializer_class = BizSettingsSerializer
    queryset = BizSettings.objects.all()

    def get_action_permission_map(self):
        return {
            ("batch_update_settings",): [BizBatchSettingsPermission()],
            ("update_settings",): [BizSettingsPermission()],
            ("retrieve",): [
                ResourceActionPermission([ActionEnum.DB_MANAGE], ResourceEnum.BUSINESS, biz_settings_biz_getter)
            ],
            # 业务侧写配置统一走 update_settings/batch_update_settings，按配置项鉴权
            ("create", "update", "partial_update", "destroy"): [RejectPermission()],
        }

    def get_default_permission_class(self):
        return [DBManagePermission()]

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.action == "list":
            queryset = queryset.filter(**self.params_validate(ListBizSettingsSerializer))
        return queryset

    @common_swagger_auto_schema(
        operation_summary=_("业务设置列表"),
        query_serializer=ListBizSettingsSerializer(),
        responses={status.HTTP_200_OK: BizSettingsSerializer(_("业务设置"), many=True)},
        tags=tags,
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @common_swagger_auto_schema(
        operation_summary=_("业务设置列表键值映射表"),
        query_serializer=ListBizSettingsSerializer(),
        responses={status.HTTP_200_OK: ListBizSettingsResponseSerializer()},
        tags=tags,
    )
    @action(detail=False, methods=["GET"], serializer_class=ListBizSettingsSerializer)
    def simple(self, request, *args, **kwargs):
        filter_field = self.params_validate(self.get_serializer_class())
        data = {q.key: q.value for q in self.queryset.filter(**filter_field)}
        if data:
            return Response(data)

        if filter_field.get("key"):
            # 从system settings获取全局的默认业务配置
            biz_configs = SystemSettings.get_setting_value(key=SystemSettingsEnum.BIZ_CONFIG, default={})
            data = {
                filter_field["key"]: biz_configs.get(filter_field["key"], {})
                or BIZ_DEFAULT_CONFIGS.get(filter_field["key"])
            }
        return Response(data)

    @cached_property
    def setting_data(self):
        """单项和批量更新的鉴权、写入使用同一份校验后的数据。"""
        return self.params_validate(self.get_serializer_class())

    @common_swagger_auto_schema(
        operation_summary=_("更新业务设置列表键值"),
        request_body=UpdateBizSettingsSerializer(),
        tags=tags,
    )
    @action(detail=False, methods=["POST"], serializer_class=UpdateBizSettingsSerializer)
    def update_settings(self, request, *args, **kwargs):
        BizSettings.insert_setting_value(**self.setting_data, user=request.user.username)
        return Response()

    @common_swagger_auto_schema(
        operation_summary=_("批量更新业务设置列表键值"),
        request_body=BatchUpdateBizSettingsSerializer(),
        tags=tags,
    )
    @action(detail=False, methods=["POST"], serializer_class=BatchUpdateBizSettingsSerializer)
    def batch_update_settings(self, request, *args, **kwargs):
        BizSettings.batch_insert_setting_value(**self.setting_data, user=request.user.username)
        return Response()
