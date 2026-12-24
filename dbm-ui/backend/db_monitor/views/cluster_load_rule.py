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
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django_filters.rest_framework import DjangoFilterBackend

from backend.bk_web import viewsets
from backend.bk_web.pagination import AuditedLimitOffsetPagination
from backend.bk_web.swagger import common_swagger_auto_schema
from backend.db_monitor.models import ClusterLoadRule
from backend.db_monitor.serializers import ClusterLoadRuleSerializer
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.handlers.drf_perm.base import ResourceActionPermission

SWAGGER_TAG = _("集群负载判定规则")


@method_decorator(
    name="list",
    decorator=common_swagger_auto_schema(operation_summary=_("查询集群负载判定规则列表"), tags=[SWAGGER_TAG]),
)
@method_decorator(
    name="retrieve",
    decorator=common_swagger_auto_schema(operation_summary=_("获取集群负载判定规则"), tags=[SWAGGER_TAG]),
)
@method_decorator(
    name="create",
    decorator=common_swagger_auto_schema(
        operation_summary=_("新建集群负载判定规则"), tags=[SWAGGER_TAG], request_body=ClusterLoadRuleSerializer()
    ),
)
@method_decorator(
    name="update",
    decorator=common_swagger_auto_schema(
        operation_summary=_("更新集群负载判定规则"), tags=[SWAGGER_TAG], request_body=ClusterLoadRuleSerializer()
    ),
)
@method_decorator(
    name="partial_update",
    decorator=common_swagger_auto_schema(
        operation_summary=_("部分更新集群负载判定规则"),
        tags=[SWAGGER_TAG],
        request_body=ClusterLoadRuleSerializer(),
    ),
)
@method_decorator(
    name="destroy",
    decorator=common_swagger_auto_schema(operation_summary=_("删除集群负载判定规则"), tags=[SWAGGER_TAG]),
)
class MonitorClusterLoadRuleViewSet(viewsets.AuditedModelViewSet):
    """集群负载判定规则视图"""

    queryset = ClusterLoadRule.objects.all().order_by("-priority", "id")
    serializer_class = ClusterLoadRuleSerializer
    pagination_class = AuditedLimitOffsetPagination
    filter_backends = [DjangoFilterBackend]
    filterset_fields = [
        "bk_biz_id",
        "db_type",
        "cluster_type",
        "tag_key",
        "tag_value",
        "machine_type",
        "metric",
        "is_enabled",
    ]
    default_permission_class = [ResourceActionPermission([ActionEnum.GLOBAL_MANAGE])]
