# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Doris 慢查询分析 MCP 工具。
"""

from django.utils.translation import gettext_lazy as _
from rest_framework.response import Response

from backend.dbm_aiagent.mcp_tools.common.auth_parser.base import auth_parse_clusters
from backend.dbm_aiagent.mcp_tools.constants import DBMMCPTags, DBMMcpTools
from backend.dbm_aiagent.mcp_tools.decorators import mcp_tools_api_decorator
from backend.dbm_aiagent.mcp_tools.doris.impl.doris_slow_query import (
    query_doris_audit_logs,
    query_doris_show_create_tables,
)
from backend.dbm_aiagent.mcp_tools.doris.serializers.doris_slow_query import (
    DorisAuditLogsInputSerializer,
    DorisShowCreateTablesInputSerializer,
    DorisSlowQueryOutputSerializer,
)
from backend.dbm_aiagent.mcp_tools.views import McpToolsViewSet
from backend.iam_app.handlers.drf_perm.base import RejectPermission
from backend.iam_app.handlers.drf_perm.mcp import McpClusterDetailPermission


class DorisSlowQueryMcpToolsViewSet(McpToolsViewSet):
    """Doris 慢查询分析 MCP：审计日志和建表语句。"""

    # 未挂 mcp_tools_api_decorator 的方法默认拒绝，防止误暴露；工具方法的鉴权由装饰器里的 permission_classes 决定
    default_permission_class = [RejectPermission()]

    @mcp_tools_api_decorator(
        description=str(
            _(
                "查询 Doris 指定时间范围内的慢查询审计日志。"
                "服务端只执行固定的审计日志查询，不接受任意 SQL。"
                "慢查询耗时阈值最小 5 秒，默认 10 秒。"
                "时间使用集群本地时间，start_time 与 end_time 的跨度最多 7 天；"
                "end_time 不包含在结果内，查询一整天时应把结束时间写成次日 00:00:00。"
                "审计日志按批次写入，最近约 60 秒的语句可能尚未入库；审计表默认保留最近 30 天。"
                "结果已排除 root、admin 账号执行的语句。"
                "db_name 只允许字母、数字和下划线，不支持带 - 的库名。"
                "返回 data 包含：table 审计表名；rows 慢查询明细，按 query_time 降序，"
                "每行的 stmt_truncated 为 true 表示 stmt 已被 Doris 或执行端截断，不是完整 SQL；"
                "count 本次返回行数；has_more 为 true 表示超出 limit 后仍有未返回的行，"
                "可缩小时间范围或提高 min_query_time_ms 后再查。"
            )
        ),
        request_slz=DorisAuditLogsInputSerializer,
        response_slz=DorisSlowQueryOutputSerializer,
        permission_classes=[McpClusterDetailPermission],
        mcp_auth_parser=auth_parse_clusters,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.DORIS_SLOW_QUERY],
        name_prefix="doris_slow_query",
    )
    def audit_logs(self, request, *args, **kwargs):
        """查询 Doris 慢查询审计日志。"""
        # 一次性取出全部参数：McpToolsViewSet.get_param 每次调用都会重跑一遍序列化器校验
        validated_params = self.params_validate(self.get_serializer_class())
        return Response(
            query_doris_audit_logs(
                cluster_domain=validated_params["cluster_domain"],
                start_time=validated_params["start_time"],
                end_time=validated_params["end_time"],
                min_query_time_ms=validated_params["min_query_time_ms"],
                limit=validated_params["limit"],
                db_name=validated_params["db_name"],
            )
        )

    @mcp_tools_api_decorator(
        description=str(
            _(
                "批量查询 Doris 指定库表的建表语句。"
                "服务端只执行 SHOW CREATE TABLE，并裁剪冗长的分区定义；"
                "适用于结合慢查询审计日志分析分区、排序键、分桶和 bloom filter。"
                "库名、表名只允许字母、数字和下划线，不支持带 - 的库表名。"
                "返回 data.tables 列表，每项包含：db_name、table_name；"
                "create_table 建表语句，分区定义列表已替换为注释；partition_count 被裁剪的分区数量；"
                "partition_range 首个和最后一个分区定义；partition_clipped 是否裁剪了分区定义；"
                "error 单表查询失败原因，失败时 create_table 为空。"
            )
        ),
        request_slz=DorisShowCreateTablesInputSerializer,
        response_slz=DorisSlowQueryOutputSerializer,
        permission_classes=[McpClusterDetailPermission],
        mcp_auth_parser=auth_parse_clusters,
        tags=[DBMMCPTags.READ],
        mcp=[DBMMcpTools.DORIS_SLOW_QUERY],
        name_prefix="doris_slow_query",
    )
    def show_create_tables(self, request, *args, **kwargs):
        """批量查询 Doris 建表语句。"""
        validated_params = self.params_validate(self.get_serializer_class())
        return Response(
            query_doris_show_create_tables(
                cluster_domain=validated_params["cluster_domain"],
                tables=validated_params["tables"],
            )
        )
