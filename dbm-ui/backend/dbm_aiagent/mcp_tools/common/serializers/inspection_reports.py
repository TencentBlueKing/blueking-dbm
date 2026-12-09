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

from backend.configuration.constants import DBType
from backend.db_report.enums import ReportStateType
from backend.dbm_aiagent.mcp_tools.common.impl.inspection_reports import (
    MAX_INSPECTION_REPORT_OFFSET,
    MONGODB_SUBTYPE_VALUES,
    SUPPORTED_DB_TYPES,
)
from backend.dbm_aiagent.mcp_tools.redis.enums import RedisReportSubtype

_DB_TYPE_CHOICES = [(v, v) for v in sorted(SUPPORTED_DB_TYPES)]


class InspectionReportsByBizInputSerializer(serializers.Serializer):
    db_type = serializers.ChoiceField(
        choices=_DB_TYPE_CHOICES,
        help_text=_("数据库类型：redis 或 mongodb"),
    )
    bk_biz_id = serializers.IntegerField(
        help_text=_("业务 ID（与 bk_biz_abbr 均不传时查询全平台所有业务）"),
        required=False,
        default=None,
        allow_null=True,
    )
    bk_biz_abbr = serializers.CharField(
        help_text=_("业务英文缩写（与 bk_biz_id 二选一；均不传时查询全平台所有业务）"),
        required=False,
        default=None,
        allow_null=True,
        allow_blank=True,
    )
    subtypes = serializers.ListField(
        child=serializers.CharField(),
        allow_empty=True,
        required=False,
        default=None,
        help_text=_(
            "巡检子项列表。redis 见 RedisReportSubtype；"
            "mongodb 支持 full_backup/incr_backup/mongodb_up/cluster_affinity。"
            "不传则查该 db_type 全部支持的 subtype。"
        ),
    )
    states = serializers.ListField(
        child=serializers.ChoiceField(choices=ReportStateType.get_choices()),
        required=False,
        default=[ReportStateType.ABNORMAL.value, ReportStateType.WARNING.value],
        help_text=_('状态过滤，默认 ["warning","abnormal"]'),
    )
    start_time = serializers.DateTimeField(help_text=_("开始时间"), required=False, default=None, allow_null=True)
    end_time = serializers.DateTimeField(help_text=_("结束时间"), required=False, default=None, allow_null=True)
    offset = serializers.IntegerField(
        help_text=_("分页偏移量，默认 0，最大 {max_offset}").format(max_offset=MAX_INSPECTION_REPORT_OFFSET),
        min_value=0,
        max_value=MAX_INSPECTION_REPORT_OFFSET,
        required=False,
        default=0,
    )
    limit = serializers.IntegerField(help_text=_("返回条数上限（最大 2000）"), min_value=1, max_value=2000, default=100)

    def validate(self, attrs):
        if attrs.get("start_time") and attrs.get("end_time") and attrs["start_time"] >= attrs["end_time"]:
            raise serializers.ValidationError(_("Start time must be earlier than end time"))
        self._validate_subtypes(attrs)
        return attrs

    @staticmethod
    def _validate_subtypes(attrs):
        subtypes = attrs.get("subtypes")
        if not subtypes:
            return
        db_type = attrs["db_type"]
        if db_type == DBType.Redis.value:
            allowed = {c[0] for c in RedisReportSubtype.get_choices()}
        else:
            allowed = set(MONGODB_SUBTYPE_VALUES)
        invalid = [s for s in subtypes if s not in allowed]
        if invalid:
            raise serializers.ValidationError(
                _("unsupported subtypes for {db_type}: {invalid}").format(db_type=db_type, invalid=invalid)
            )


class InspectionReportsByClusterInputSerializer(serializers.Serializer):
    db_type = serializers.ChoiceField(
        choices=_DB_TYPE_CHOICES,
        help_text=_("数据库类型：redis 或 mongodb"),
    )
    cluster_domain = serializers.CharField(help_text=_("集群域名"))
    subtypes = serializers.ListField(
        child=serializers.CharField(),
        allow_empty=True,
        required=False,
        default=None,
        help_text=_("巡检子项列表，语义同 by_biz"),
    )
    states = serializers.ListField(
        child=serializers.ChoiceField(choices=ReportStateType.get_choices()),
        required=False,
        default=[ReportStateType.ABNORMAL.value, ReportStateType.WARNING.value],
        help_text=_('状态过滤，默认 ["warning","abnormal"]'),
    )
    start_time = serializers.DateTimeField(help_text=_("开始时间"), required=False, default=None, allow_null=True)
    end_time = serializers.DateTimeField(help_text=_("结束时间"), required=False, default=None, allow_null=True)
    offset = serializers.IntegerField(
        help_text=_("分页偏移量，默认 0，最大 {max_offset}").format(max_offset=MAX_INSPECTION_REPORT_OFFSET),
        min_value=0,
        max_value=MAX_INSPECTION_REPORT_OFFSET,
        required=False,
        default=0,
    )
    limit = serializers.IntegerField(help_text=_("返回条数上限（最大 2000）"), min_value=1, max_value=2000, default=100)

    def validate(self, attrs):
        if attrs.get("start_time") and attrs.get("end_time") and attrs["start_time"] >= attrs["end_time"]:
            raise serializers.ValidationError(_("Start time must be earlier than end time"))
        InspectionReportsByBizInputSerializer._validate_subtypes(attrs)
        return attrs


class InspectionReportsByMyBizsInputSerializer(serializers.Serializer):
    db_type = serializers.ChoiceField(
        choices=_DB_TYPE_CHOICES,
        help_text=_("数据库类型：redis 或 mongodb"),
    )
    subtypes = serializers.ListField(
        child=serializers.CharField(),
        allow_empty=True,
        required=False,
        default=None,
        help_text=_("巡检子项列表，语义同 by_biz"),
    )
    states = serializers.ListField(
        child=serializers.ChoiceField(choices=ReportStateType.get_choices()),
        allow_empty=True,
        required=False,
        default=[ReportStateType.ABNORMAL.value, ReportStateType.WARNING.value],
        help_text=_('状态过滤，默认 ["warning","abnormal"]'),
    )
    start_time = serializers.DateTimeField(help_text=_("开始时间"), required=False, default=None, allow_null=True)
    end_time = serializers.DateTimeField(help_text=_("结束时间"), required=False, default=None, allow_null=True)
    offset = serializers.IntegerField(
        help_text=_("分页偏移量，默认 0，最大 {max_offset}").format(max_offset=MAX_INSPECTION_REPORT_OFFSET),
        min_value=0,
        max_value=MAX_INSPECTION_REPORT_OFFSET,
        required=False,
        default=0,
    )
    limit = serializers.IntegerField(help_text=_("返回条数上限（最大 2000）"), min_value=1, max_value=2000, default=100)

    def validate(self, attrs):
        if attrs.get("start_time") and attrs.get("end_time") and attrs["start_time"] >= attrs["end_time"]:
            raise serializers.ValidationError(_("Start time must be earlier than end time"))
        InspectionReportsByBizInputSerializer._validate_subtypes(attrs)
        return attrs


class InspectionReportItemSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(help_text=_("业务 ID"))
    cluster = serializers.CharField(help_text=_("集群域名"))
    cluster_type = serializers.CharField(help_text=_("集群类型"))
    shard = serializers.CharField(help_text=_("分片信息"), required=False, allow_blank=True)
    instance = serializers.CharField(help_text=_("实例信息"), required=False, allow_blank=True)
    subtype = serializers.CharField(help_text=_("巡检子项"))
    msg = serializers.CharField(help_text=_("详情"))
    create_at = serializers.DateTimeField(help_text=_("创建时间"))
    failed_days = serializers.IntegerField(help_text=_("连续失败天数"))
    state = serializers.CharField(help_text=_("状态"))


class InspectionReportsOutputSerializer(serializers.Serializer):
    total = serializers.IntegerField(help_text=_("去重后的总条数"))
    items = InspectionReportItemSerializer(many=True, help_text=_("巡检记录"))
