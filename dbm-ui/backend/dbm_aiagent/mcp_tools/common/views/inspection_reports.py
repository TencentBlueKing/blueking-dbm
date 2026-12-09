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

from backend.configuration.constants import DBType
from backend.dbm_aiagent.mcp_tools.common.auth_parser.base import auth_default
from backend.dbm_aiagent.mcp_tools.common.impl.biz_helpers import get_managed_biz
from backend.dbm_aiagent.mcp_tools.common.impl.inspection_reports import (
    query_inspection_reports_by_biz,
    query_inspection_reports_by_cluster,
    resolve_biz_ids_for_query,
)
from backend.dbm_aiagent.mcp_tools.common.serializers.inspection_reports import (
    InspectionReportsByBizInputSerializer,
    InspectionReportsByClusterInputSerializer,
    InspectionReportsByMyBizsInputSerializer,
    InspectionReportsOutputSerializer,
)
from backend.dbm_aiagent.mcp_tools.constants import DBMMCPTags, DBMMcpTools
from backend.dbm_aiagent.mcp_tools.decorators import mcp_tools_api_decorator
from backend.dbm_aiagent.mcp_tools.views import McpToolsViewSet
from backend.iam_app.handlers.drf_perm.base import DBManagePermission
from backend.iam_app.handlers.drf_perm.mcp import McpIsDbaPermission


class InspectionReportMcpToolsViewSet(McpToolsViewSet):
    """team2admin-mcp 通用巡检报告查询（db_type=redis|mongodb）。"""

    default_permission_class = [DBManagePermission()]

    @mcp_tools_api_decorator(
        description=str(
            _(
                "按业务或全平台查询巡检报告。db_type=redis 或 mongodb。"
                "不传 bk_biz_id/bk_biz_abbr 时查全平台所有业务；支持 offset/limit 分页（limit 最大 2000）。"
                "redis 覆盖 RedisCheckReport 与 MetaCheckReport；"
                "mongodb 查询 MongodbBackupCheckReport（full_backup/incr_backup/mongodb_up/cluster_affinity）。"
            )
        ),
        request_slz=InspectionReportsByBizInputSerializer,
        response_slz=InspectionReportsOutputSerializer,
        permission_classes=[McpIsDbaPermission],
        mcp_auth_parser=auth_default,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.TEAM2ADMIN_MCP],
        name_prefix="team2admin",
    )
    def query_inspection_reports_by_biz(self, request, *args, **kwargs):
        p = self.params_validate(self.get_serializer_class())
        bk_biz_id = p.get("bk_biz_id")
        bk_biz_abbr = p.get("bk_biz_abbr")
        bk_biz_ids = resolve_biz_ids_for_query(bk_biz_id=bk_biz_id, app_abbr=bk_biz_abbr)
        if (bk_biz_id is not None or bk_biz_abbr) and not bk_biz_ids:
            return Response({"total": 0, "items": []})
        return Response(
            query_inspection_reports_by_biz(
                db_type=p["db_type"],
                bk_biz_ids=bk_biz_ids,
                subtypes=p.get("subtypes"),
                states=p.get("states"),
                start_time=p.get("start_time"),
                end_time=p.get("end_time"),
                offset=p.get("offset") or 0,
                limit=p.get("limit") or 100,
            )
        )

    @mcp_tools_api_decorator(
        description=str(_("按集群域名查询巡检报告。db_type=redis 或 mongodb。")),
        request_slz=InspectionReportsByClusterInputSerializer,
        response_slz=InspectionReportsOutputSerializer,
        permission_classes=[McpIsDbaPermission],
        mcp_auth_parser=auth_default,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.TEAM2ADMIN_MCP],
        name_prefix="team2admin",
    )
    def query_inspection_reports_by_cluster(self, request, *args, **kwargs):
        p = self.params_validate(self.get_serializer_class())
        return Response(
            query_inspection_reports_by_cluster(
                db_type=p["db_type"],
                cluster_domain=p["cluster_domain"],
                subtypes=p.get("subtypes"),
                states=p.get("states"),
                start_time=p.get("start_time"),
                end_time=p.get("end_time"),
                offset=p.get("offset") or 0,
                limit=p.get("limit") or 100,
            )
        )

    @mcp_tools_api_decorator(
        description=str(_("查询当前用户作为 DBA 所管业务的巡检报告。" "db_type=redis 或 mongodb，默认返回 warning/abnormal。")),
        request_slz=InspectionReportsByMyBizsInputSerializer,
        response_slz=InspectionReportsOutputSerializer,
        permission_classes=[McpIsDbaPermission],
        mcp_auth_parser=auth_default,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.TEAM2ADMIN_MCP],
        name_prefix="team2admin",
    )
    def query_inspection_reports_by_my_bizs(self, request, *args, **kwargs):
        p = self.params_validate(self.get_serializer_class())
        try:
            bk_biz_ids = get_managed_biz(request.user.username, DBType(p["db_type"]))
        except ValueError:
            return Response({"total": 0, "items": []})
        return Response(
            query_inspection_reports_by_biz(
                db_type=p["db_type"],
                bk_biz_ids=bk_biz_ids,
                subtypes=p.get("subtypes"),
                states=p.get("states"),
                start_time=p.get("start_time"),
                end_time=p.get("end_time"),
                offset=p.get("offset") or 0,
                limit=p.get("limit") or 100,
            )
        )
