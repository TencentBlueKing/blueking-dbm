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
from backend.dbm_aiagent.mcp_tools.common.impl.redis_keystat_report import (
    query_keystat_details,
    query_keystat_rank,
    query_keystat_records,
)
from backend.dbm_aiagent.mcp_tools.common.serializers.redis_keystat_report import (
    QueryKeyStatDetailsInputSerializer,
    QueryKeyStatDetailsOutputSerializer,
    QueryKeyStatRankInputSerializer,
    QueryKeyStatRankOutputSerializer,
    QueryKeyStatRecordsInputSerializer,
    QueryKeyStatRecordsOutputSerializer,
)
from backend.dbm_aiagent.mcp_tools.constants import DBMMCPTags, DBMMcpTools
from backend.dbm_aiagent.mcp_tools.decorators import mcp_tools_api_decorator
from backend.dbm_aiagent.mcp_tools.views import McpToolsViewSet
from backend.iam_app.handlers.drf_perm.base import DBManagePermission
from backend.iam_app.handlers.drf_perm.mcp import McpIsDbaPermission


class Team2AdminKeyStatReportMcpToolsViewSet(McpToolsViewSet):
    """team2admin-mcp Redis 内存分析结果查询。"""

    default_permission_class = [DBManagePermission()]

    @mcp_tools_api_decorator(
        description=str(
            _(
                "查询 Redis 内存分析记录列表（ReportRecord）。"
                "支持按 bk_biz_id、cluster_id、immute_domain、ticket_id、status、时间范围过滤与分页。"
                "获取 record_id 后可继续调用 query_keystat_details / query_keystat_rank 查看分析结果。"
            )
        ),
        request_slz=QueryKeyStatRecordsInputSerializer,
        response_slz=QueryKeyStatRecordsOutputSerializer,
        permission_classes=[McpIsDbaPermission],
        mcp_auth_parser=auth_default,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.TEAM2ADMIN_MCP],
        name_prefix="team2admin",
    )
    def query_keystat_records(self, request, *args, **kwargs):
        p = self.params_validate(self.get_serializer_class())
        return Response(
            query_keystat_records(
                bk_biz_id=p.get("bk_biz_id"),
                cluster_id=p.get("cluster_id"),
                immute_domain=p.get("immute_domain"),
                ticket_id=p.get("ticket_id"),
                status=p.get("status"),
                start_time=p.get("start_time"),
                end_time=p.get("end_time"),
                offset=p.get("offset") or 0,
                limit=p.get("limit") or 50,
            )
        )

    @mcp_tools_api_decorator(
        description=str(
            _("查询单条 Redis 内存分析记录的 Key 模式统计详情（ReportItem），按内存占用倒序。" "需传入 record_id，支持按 key_type、key_class 过滤与分页。")
        ),
        request_slz=QueryKeyStatDetailsInputSerializer,
        response_slz=QueryKeyStatDetailsOutputSerializer,
        permission_classes=[McpIsDbaPermission],
        mcp_auth_parser=auth_default,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.TEAM2ADMIN_MCP],
        name_prefix="team2admin",
    )
    def query_keystat_details(self, request, *args, **kwargs):
        p = self.params_validate(self.get_serializer_class())
        return Response(
            query_keystat_details(
                record_id=p["record_id"],
                key_type=p.get("key_type"),
                key_class=p.get("key_class"),
                offset=p.get("offset") or 0,
                limit=p.get("limit") or 100,
            )
        )

    @mcp_tools_api_decorator(
        description=str(_("查询单条 Redis 内存分析记录的大 Key 排行榜（RankItem），按内存占用倒序。" "需传入 record_id，支持按 key_type 过滤与分页。")),
        request_slz=QueryKeyStatRankInputSerializer,
        response_slz=QueryKeyStatRankOutputSerializer,
        permission_classes=[McpIsDbaPermission],
        mcp_auth_parser=auth_default,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.TEAM2ADMIN_MCP],
        name_prefix="team2admin",
    )
    def query_keystat_rank(self, request, *args, **kwargs):
        p = self.params_validate(self.get_serializer_class())
        return Response(
            query_keystat_rank(
                record_id=p["record_id"],
                key_type=p.get("key_type"),
                offset=p.get("offset") or 0,
                limit=p.get("limit") or 100,
            )
        )
