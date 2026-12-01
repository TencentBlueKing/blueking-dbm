# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Doris 慢查询分析请求的序列化器。

这里不提供通用 SQL 字段。查询内容由服务端根据 sql_type 和结构化参数生成，
避免 MCP 调用者把任意 SQL 下发到生产 Doris。
"""

from datetime import datetime, timedelta

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

# 库名、表名最长 64，只允许字母、数字和下划线，与执行端 SafeIdentifier 一致。
# Doris 本身允许库表名带 -，本工具不支持，已在工具描述和 help_text 中写明。
DORIS_IDENTIFIER_MAX_LENGTH = 64
DORIS_IDENTIFIER_PATTERN = rf"^[A-Za-z0-9_]{{1,{DORIS_IDENTIFIER_MAX_LENGTH}}}$"
# 库名过滤允许空串，表示不按库过滤。
DORIS_DB_NAME_PATTERN = rf"^[A-Za-z0-9_]{{0,{DORIS_IDENTIFIER_MAX_LENGTH}}}$"
# 以下上限与执行端（dbactuator pkg/components/doris）一一对应，修改时两端同步。
# query_time 的单位是毫秒。慢查询下限 5 秒，未传时默认 10 秒。
# 执行端对应 doris_audit_log.go 的 minAuditQueryTimeMs、defaultAuditQueryTimeMs。
MIN_QUERY_TIME_MS = 5000
DEFAULT_MIN_QUERY_TIME_MS = 10000
# 单次返回条数。未传时默认 20 行，最多 50 行。执行端同样把超过 50 的请求收成 50。
# 执行端对应 doris_audit_log.go 的 defaultAuditLimit、maxAuditLimit。
MIN_QUERY_LIMIT = 1
MAX_QUERY_LIMIT = 50
DEFAULT_QUERY_LIMIT = 20
# 一次最多查 20 张表的建表语句，避免分区裁剪前的 DDL 撑大作业输出。
# 执行端对应 doris_show_create.go 的 maxShowCreateTables。
MIN_TABLE_COUNT = 1
MAX_TABLE_COUNT = 20
# 单次审计查询的最大时间跨度（天），end_time - start_time 允许等于该值。
# 执行端 doris_audit_log.go 的 maxAuditQueryWindowDays 与此一致。
MAX_QUERY_WINDOW_DAYS = 7
# 接受空格分隔和 T 分隔的时间，小数秒可有可无。按集群本地时间解析，不带时区。
QUERY_TIME_LAYOUTS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%S.%f",
)


def _parse_query_time(value: str, field_name: str) -> datetime:
    """按集群本地时间解析查询时间，不带时区。

    @param value: 调用方传入的时间文本
    @param field_name: 失败信息里使用的字段名
    @return: 解析后的本地时间
    """
    for layout in QUERY_TIME_LAYOUTS:
        try:
            return datetime.strptime(value, layout)
        except ValueError:
            continue
    raise serializers.ValidationError(_("{} 时间格式非法，示例：2026-11-20 00:00:00").format(field_name))


class DorisAuditLogsInputSerializer(serializers.Serializer):
    """慢查询审计日志的请求参数。"""

    cluster_domain = serializers.CharField(help_text=_("Doris 集群访问域名"))
    start_time = serializers.CharField(help_text=_("查询开始时间，使用集群本地时间，格式如 2026-11-20 00:00:00。与 end_time 的跨度最多 7 天"))
    end_time = serializers.CharField(
        help_text=_("查询结束时间，使用集群本地时间且不包含该时刻。查询 2026-11-20 全天应写成 2026-11-21 00:00:00。" "与 start_time 的跨度最多 7 天")
    )
    min_query_time_ms = serializers.IntegerField(
        help_text=_("最小查询耗时（毫秒），最小 5000，默认 10000"),
        required=False,
        min_value=MIN_QUERY_TIME_MS,
        default=DEFAULT_MIN_QUERY_TIME_MS,
    )
    limit = serializers.IntegerField(
        help_text=_("最多返回慢查询数量，默认 20，最大 50"),
        required=False,
        min_value=MIN_QUERY_LIMIT,
        max_value=MAX_QUERY_LIMIT,
        default=DEFAULT_QUERY_LIMIT,
    )
    db_name = serializers.RegexField(
        regex=DORIS_DB_NAME_PATTERN,
        help_text=_("按数据库过滤，只允许字母、数字和下划线，不支持带 - 的库名"),
        required=False,
        allow_blank=True,
        default="",
    )

    def validate(self, attrs):
        """校验时间格式，要求 end_time 晚于 start_time，且跨度不超过 MAX_QUERY_WINDOW_DAYS 天。

        @param attrs: 字段校验后的参数
        @return: 原样返回 attrs
        """
        start_dt = _parse_query_time(attrs["start_time"], "start_time")
        end_dt = _parse_query_time(attrs["end_time"], "end_time")
        if end_dt <= start_dt:
            raise serializers.ValidationError(_("end_time 必须晚于 start_time"))
        if end_dt - start_dt > timedelta(days=MAX_QUERY_WINDOW_DAYS):
            raise serializers.ValidationError(_("查询时间跨度不能超过 {} 天").format(MAX_QUERY_WINDOW_DAYS))
        return attrs


class DorisTableRefSerializer(serializers.Serializer):
    """一张需要查询建表语句的库表。"""

    db_name = serializers.RegexField(
        regex=DORIS_IDENTIFIER_PATTERN,
        max_length=DORIS_IDENTIFIER_MAX_LENGTH,
        help_text=_("数据库名，只允许字母、数字和下划线，最长 64 字符，不支持带 - 的库名"),
    )
    table_name = serializers.RegexField(
        regex=DORIS_IDENTIFIER_PATTERN,
        max_length=DORIS_IDENTIFIER_MAX_LENGTH,
        help_text=_("表名，只允许字母、数字和下划线，最长 64 字符，不支持带 - 的表名"),
    )


class DorisShowCreateTablesInputSerializer(serializers.Serializer):
    """批量查询建表语句的请求参数。"""

    cluster_domain = serializers.CharField(help_text=_("Doris 集群访问域名"))
    tables = serializers.ListField(
        child=DorisTableRefSerializer(),
        min_length=MIN_TABLE_COUNT,
        max_length=MAX_TABLE_COUNT,
        help_text=_("需要查询建表语句的库表列表，最多 20 张，重复的库表只查询一次"),
    )


class DorisSlowQueryOutputSerializer(serializers.Serializer):
    """慢查询分析的统一返回。data 的结构由 sql_type 决定。

    sql_type=audit_logs 时 data 包含：
    - table: 审计表名
    - rows: 慢查询明细，按 query_time 降序；每行带 stmt_truncated，表示 stmt 已被 Doris 或执行端截断
    - count: 本次返回的行数
    - has_more: 为 true 表示超出 limit 后仍有未返回的行

    sql_type=show_create_tables 时 data 包含 tables 列表，每项为：
    - db_name、table_name: 库表名
    - create_table: 建表语句，分区定义列表已被替换为注释
    - partition_count: 被裁剪的分区数量
    - partition_range: 首个和最后一个分区定义
    - partition_clipped: 是否裁剪了分区定义
    - error: 单表查询失败原因，失败时 create_table 为空
    """

    sql_type = serializers.CharField(help_text=_("服务端执行的固定 SQL 类型：audit_logs 或 show_create_tables"))
    data = serializers.DictField(
        help_text=_(
            "查询结果。audit_logs 返回 table、rows、count、has_more；"
            "show_create_tables 返回 tables 列表，每项含 db_name、table_name、create_table、"
            "partition_count、partition_range、partition_clipped、error"
        )
    )
