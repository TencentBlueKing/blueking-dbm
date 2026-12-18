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

from django.utils.translation import gettext_lazy as _
from rest_framework.response import Response

from backend.dbm_aiagent.mcp_tools.common.auth_parser.base import auth_default
from backend.dbm_aiagent.mcp_tools.common.impl.team2admin_bill import describe_bill_schema, submit_bill
from backend.dbm_aiagent.mcp_tools.common.serializers.team2admin_bill import (
    DescribeBillSchemaInputSerializer,
    DescribeBillSchemaOutputSerializer,
    SubmitBillInputSerializer,
    SubmitBillOutputSerializer,
)
from backend.dbm_aiagent.mcp_tools.constants import DBMMCPTags, DBMMcpTools
from backend.dbm_aiagent.mcp_tools.decorators import mcp_tools_api_decorator
from backend.dbm_aiagent.mcp_tools.views import McpToolsViewSet
from backend.iam_app.handlers.drf_perm.base import DBManagePermission
from backend.iam_app.handlers.drf_perm.mcp import McpIsDbaPermission


class Team2AdminBillMcpToolsViewSet(McpToolsViewSet):
    """team2admin-mcp 通用建单：白名单内单据原样透传 Ticket.create_ticket。"""

    default_permission_class = [DBManagePermission()]

    @mcp_tools_api_decorator(
        description=str(
            _(
                "查询 team2admin-mcp 白名单单据的 details 字段结构。"
                "当前仅支持 REDIS_CLUSTER_APPLY、REDIS_SCALE_UPDOWN、REDIS_KEYSTAT。"
                "先调用本工具再 submit_bill，勿把全部单据字段写进常驻说明。"
            )
        ),
        request_slz=DescribeBillSchemaInputSerializer,
        response_slz=DescribeBillSchemaOutputSerializer,
        permission_classes=[McpIsDbaPermission],
        mcp_auth_parser=auth_default,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.TEAM2ADMIN_MCP],
        name_prefix="team2admin",
    )
    def describe_bill_schema(self, request, *args, **kwargs):
        ticket_type = self.get_param("ticket_type")
        return Response(describe_bill_schema(ticket_type))

    @mcp_tools_api_decorator(
        description=str(
            _(
                "提交 team2admin-mcp 白名单单据。入参为 ticket_type、bk_biz_id、remark、details；"
                "details 原样交给 Ticket.create_ticket，由官方单据 Serializer 校验，无额外阉割。"
                "当前仅支持 REDIS_CLUSTER_APPLY、REDIS_SCALE_UPDOWN、REDIS_KEYSTAT。"
                "提交前请先调用 describe_bill_schema。"
            )
        ),
        request_slz=SubmitBillInputSerializer,
        response_slz=SubmitBillOutputSerializer,
        permission_classes=[McpIsDbaPermission],
        mcp_auth_parser=auth_default,
        tags=[DBMMCPTags.READ, DBMMCPTags.WRITE],
        mcp=[DBMMcpTools.TEAM2ADMIN_MCP],
        name_prefix="team2admin",
    )
    def submit_bill(self, request, *args, **kwargs):
        p = self.params_validate(self.get_serializer_class())
        return Response(
            submit_bill(
                ticket_type=p["ticket_type"],
                bk_biz_id=p["bk_biz_id"],
                creator=request.user.username,
                details=p["details"],
                remark=p.get("remark") or "",
                helpers=p.get("helpers") or [],
                request=request,
            )
        )
