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
from rest_framework import serializers

from backend.dbm_aiagent.mcp_tools.common.impl.redis_keystat_report import MAX_KEYSTAT_OFFSET


class QueryKeyStatRecordsInputSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(help_text=_("业务 ID（不传查全平台）"), required=False, default=None, allow_null=True)
    cluster_id = serializers.IntegerField(help_text=_("集群 ID"), required=False, default=None, allow_null=True)
    immute_domain = serializers.CharField(
        help_text=_("集群域名（支持模糊匹配）"), required=False, default=None, allow_null=True, allow_blank=True
    )
    ticket_id = serializers.IntegerField(help_text=_("关联单据 ID"), required=False, default=None, allow_null=True)
    status = serializers.CharField(
        help_text=_("报告状态，如 READY / RUNNING / FINISHED / FAILED"),
        required=False,
        default=None,
        allow_null=True,
        allow_blank=True,
    )
    start_time = serializers.DateTimeField(help_text=_("开始时间"), required=False, default=None, allow_null=True)
    end_time = serializers.DateTimeField(help_text=_("结束时间"), required=False, default=None, allow_null=True)
    offset = serializers.IntegerField(
        help_text=_("分页偏移量，默认 0，最大 {max_offset}").format(max_offset=MAX_KEYSTAT_OFFSET),
        min_value=0,
        max_value=MAX_KEYSTAT_OFFSET,
        required=False,
        default=0,
    )
    limit = serializers.IntegerField(help_text=_("返回条数上限（最大 500）"), min_value=1, max_value=500, default=50)

    def validate(self, attrs):
        if attrs.get("start_time") and attrs.get("end_time") and attrs["start_time"] >= attrs["end_time"]:
            raise serializers.ValidationError(_("Start time must be earlier than end time"))
        return attrs


class QueryKeyStatRecordsOutputSerializer(serializers.Serializer):
    total = serializers.IntegerField(help_text=_("总记录数"))
    items = serializers.ListField(child=serializers.DictField(), help_text=_("内存分析记录列表"))


class QueryKeyStatDetailsInputSerializer(serializers.Serializer):
    record_id = serializers.IntegerField(help_text=_("内存分析记录 ID（来自 query_keystat_records）"))
    key_type = serializers.CharField(
        help_text=_("Key 类型过滤，如 string / hash / list / set / zset"),
        required=False,
        default=None,
        allow_null=True,
        allow_blank=True,
    )
    key_class = serializers.CharField(
        help_text=_("Key 模式模糊匹配"),
        required=False,
        default=None,
        allow_null=True,
        allow_blank=True,
    )
    offset = serializers.IntegerField(
        help_text=_("分页偏移量，默认 0，最大 {max_offset}").format(max_offset=MAX_KEYSTAT_OFFSET),
        min_value=0,
        max_value=MAX_KEYSTAT_OFFSET,
        required=False,
        default=0,
    )
    limit = serializers.IntegerField(help_text=_("返回条数上限（最大 500）"), min_value=1, max_value=500, default=100)


class QueryKeyStatDetailsOutputSerializer(serializers.Serializer):
    total = serializers.IntegerField(help_text=_("总条数"))
    items = serializers.ListField(child=serializers.DictField(), help_text=_("Key 模式内存统计列表（按内存占用倒序）"))


class QueryKeyStatRankInputSerializer(serializers.Serializer):
    record_id = serializers.IntegerField(help_text=_("内存分析记录 ID（来自 query_keystat_records）"))
    key_type = serializers.CharField(
        help_text=_("Key 类型过滤，如 string / hash / list / set / zset"),
        required=False,
        default=None,
        allow_null=True,
        allow_blank=True,
    )
    offset = serializers.IntegerField(
        help_text=_("分页偏移量，默认 0，最大 {max_offset}").format(max_offset=MAX_KEYSTAT_OFFSET),
        min_value=0,
        max_value=MAX_KEYSTAT_OFFSET,
        required=False,
        default=0,
    )
    limit = serializers.IntegerField(help_text=_("返回条数上限（最大 500）"), min_value=1, max_value=500, default=100)


class QueryKeyStatRankOutputSerializer(serializers.Serializer):
    total = serializers.IntegerField(help_text=_("总条数"))
    items = serializers.ListField(child=serializers.DictField(), help_text=_("大 Key 排行榜列表（按内存占用倒序）"))
