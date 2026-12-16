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

import logging

from django.db.models import Case, CharField, F, Q, Value, When
from django.utils.translation import gettext as _
from rest_framework import serializers

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType
from backend.db_periodic_task.constants import DBHA_QUERY_ERROR, DBHA_TIMEOUT, DBHA_UNKNOWN
from backend.db_periodic_task.models import MysqlFailoverDrillV1Dbha
from backend.db_report.enums import DrillFilterType, ReportFieldFormat, ReportStateType, ReportType
from backend.db_report.models import FailoverDrillReport
from backend.db_report.register import register_drill_report
from backend.db_report.views.failover_drill_report_view import FailoverDrillReportViewSet, FailoverDrillSerializer
from backend.db_services.redis.autofix.enums import DBHASwitchResult

logger = logging.getLogger("root")

TRIGGER_DBHA_TIMEOUT = 70


MYSQL_CUSTOM_FIELDS = [
    {
        "name": "duration",
        "display_name": _("切换恢复耗时(秒)"),
        "format": ReportFieldFormat.TEXT.value,
        "ordering": True,
    },
    {
        "name": "dbha_health_status",
        "display_name": _("DBHA 健康状态"),
        "format": ReportFieldFormat.STATUS.value,
        "ordering": True,
    },
]


class MySQLFailoverDrillSerializer(FailoverDrillSerializer):

    duration = serializers.SerializerMethodField(help_text=_("触发dbha到切换完成耗时"))
    dbha_health_status = serializers.SerializerMethodField(help_text=_("dbha健康状态"))

    def get_duration(self, obj):
        if obj.trigger_dbha_time and obj.switch_finished_time:
            logger.info(_("type: obj({}), time({})").format(type(obj), type(obj.trigger_dbha_time)))
            return round((obj.switch_finished_time - obj.trigger_dbha_time).total_seconds(), 2)
        return 0

    def get_dbha_health_status(self, obj):
        # 触发dbha超时时间阈值为70秒
        if self.get_duration(obj) > TRIGGER_DBHA_TIMEOUT:
            return ReportStateType.ABNORMAL.value

        if self.get_duration(obj) == 0:
            return ReportStateType.WARNING.value

        return ReportStateType.NORMAL.value

    class Meta(FailoverDrillSerializer.Meta):
        fields = (
            "city",
            "cluster_domain",
            "cluster_type",
            "instance_type",
            "state",
            "create_at",
            "trigger_dbha_time",
            "switch_start_time",
            "switch_finished_time",
            "dbha_status",
            "duration",  # MySQL-specific
            "dbha_health_status",  # MySQL-specific
            "dbha_info",
            "version",
        )


class MySQLFailoverDrillReportViewSet(FailoverDrillReportViewSet):
    cluster_types = [ClusterType.TenDBSingle, ClusterType.TenDBHA]
    queryset = FailoverDrillReport.objects.filter(cluster_type__in=cluster_types)
    serializer_class = MySQLFailoverDrillSerializer
    report_title = list(FailoverDrillReportViewSet.report_title)
    report_title[-1:-1] = MYSQL_CUSTOM_FIELDS


class TendbClusterFailoverDrillReportViewSet(FailoverDrillReportViewSet):
    cluster_types = [ClusterType.TenDBCluster]
    queryset = FailoverDrillReport.objects.filter(cluster_type__in=cluster_types)
    serializer_class = MySQLFailoverDrillSerializer
    report_title = list(FailoverDrillReportViewSet.report_title)
    report_title[-1:-1] = MYSQL_CUSTOM_FIELDS


def drill_switch_duration(trigger_dbha_time, switch_finished_time) -> float:
    if trigger_dbha_time and switch_finished_time:
        return round((switch_finished_time - trigger_dbha_time).total_seconds(), 2)
    return 0


def drill_dbha_health_status(duration: float) -> str:
    if duration > TRIGGER_DBHA_TIMEOUT:
        return ReportStateType.ABNORMAL.value
    if duration == 0:
        return ReportStateType.WARNING.value
    return ReportStateType.NORMAL.value


class MysqlFailoverDrillV1Serializer(serializers.Serializer):
    city = serializers.CharField()
    cluster_type = serializers.CharField()
    instance_type = serializers.CharField()
    cluster_domain = serializers.CharField()
    version = serializers.CharField()
    state = serializers.CharField()
    create_at = serializers.DateTimeField()
    trigger_dbha_time = serializers.DateTimeField(allow_null=True)
    switch_start_time = serializers.DateTimeField(allow_null=True)
    switch_finished_time = serializers.DateTimeField(allow_null=True)
    dbha_status = serializers.SerializerMethodField()
    duration = serializers.SerializerMethodField()
    dbha_health_status = serializers.SerializerMethodField()
    dbha_info = serializers.CharField(allow_blank=True)

    def get_dbha_status(self, obj):
        if obj.dbha_status:
            return obj.dbha_status
        if obj.dbha_result == DBHA_UNKNOWN:
            return ""
        return "failed"

    def get_duration(self, obj):
        return drill_switch_duration(obj.trigger_dbha_time, obj.switch_finished_time)

    def get_dbha_health_status(self, obj):
        return drill_dbha_health_status(self.get_duration(obj))


V1_REPORT_TITLE = [
    {
        "name": "city",
        "display_name": _("城市"),
        "format": ReportFieldFormat.TEXT.value,
        "filter": {"type": DrillFilterType.TEXT.value},
    },
    {
        "name": "cluster_type",
        "display_name": _("架构类型"),
        "format": ReportFieldFormat.TEXT.value,
        "filter": {"type": DrillFilterType.TEXT.value},
    },
    {
        "name": "instance_type",
        "display_name": _("实例角色"),
        "format": ReportFieldFormat.TEXT.value,
        "filter": {"type": DrillFilterType.TEXT.value},
    },
    {"name": "cluster_domain", "display_name": _("域名"), "format": ReportFieldFormat.TEXT.value},
    {
        "name": "version",
        "display_name": _("dbha版本"),
        "format": ReportFieldFormat.TEXT.value,
        "filter": {"type": DrillFilterType.TEXT.value},
    },
    {"name": "state", "display_name": _("切换状态"), "format": ReportFieldFormat.STATUS.value},
    {
        "name": "create_at",
        "display_name": _("任务创建时间"),
        "format": ReportFieldFormat.TIME.value,
        "ordering": True,
    },
    {
        "name": "trigger_dbha_time",
        "display_name": _("触发 DBHA 时间"),
        "format": ReportFieldFormat.TIME.value,
        "ordering": True,
    },
    {
        "name": "switch_start_time",
        "display_name": _("DBHA 切换开始时间"),
        "format": ReportFieldFormat.TIME.value,
        "ordering": True,
    },
    {
        "name": "switch_finished_time",
        "display_name": _("DBHA 切换完成时间"),
        "format": ReportFieldFormat.TIME.value,
        "ordering": True,
    },
    {
        "name": "dbha_status",
        "display_name": _("DBHA 切换结果"),
        "format": ReportFieldFormat.TEXT.value,
        "filter": {
            "type": DrillFilterType.ENUM.value,
            "enums": [{"value": item[0], "label": item[1]} for item in DBHASwitchResult.get_choices()],
        },
    },
    {"name": "duration", "display_name": _("切换恢复耗时(秒)"), "format": ReportFieldFormat.TEXT.value},
    {"name": "dbha_health_status", "display_name": _("DBHA 健康状态"), "format": ReportFieldFormat.STATUS.value},
    {"name": "dbha_info", "display_name": _("DBHA 切换信息"), "format": ReportFieldFormat.LOG.value},
]


class MysqlFailoverDrillV1ReportViewSet(FailoverDrillReportViewSet):
    """新版演练报告。一行是一次演练里的一个实例角色。"""

    queryset = MysqlFailoverDrillV1Dbha.objects.all()
    serializer_class = MysqlFailoverDrillV1Serializer
    report_type = ReportType.FAIL_OVER_DRILL_V1.value
    report_title = V1_REPORT_TITLE
    filter_backends = []
    ordering_fields = ["create_at", "trigger_dbha_time", "switch_start_time", "switch_finished_time"]
    cluster_types = []
    exact_filters = ("city", "cluster_type", "instance_type", "version", "state", "dbha_status", "cluster_domain")

    def get_queryset(self):
        return (
            MysqlFailoverDrillV1Dbha.objects.select_related("run")
            .filter(run__cluster_type__in=self.cluster_types)
            .annotate(
                city=F("run__city"),
                cluster_type=F("run__cluster_type"),
                cluster_domain=F("run__master_domain"),
                bk_biz_id=F("run__bk_biz_id"),
                create_at=F("run__create_at"),
                state=Case(
                    When(dbha_result=DBHA_UNKNOWN, then=Value(ReportStateType.WARNING.value)),
                    When(dbha_status__in=["failed", ""], then=Value(ReportStateType.ABNORMAL.value)),
                    When(
                        dbha_result__in=[DBHA_TIMEOUT, DBHA_QUERY_ERROR],
                        then=Value(ReportStateType.ABNORMAL.value),
                    ),
                    default=Value(ReportStateType.NORMAL.value),
                    output_field=CharField(),
                ),
            )
        )

    def _filter_exact(self, queryset, field, values):
        if field != "dbha_status" or "failed" not in values:
            return queryset.filter(**{"{}__in".format(field): values})
        # 没写到 status 时列表按 failed 展示，和旧报告 info.get("status", "failed") 一致
        return queryset.filter(Q(dbha_status__in=values) | (Q(dbha_status="") & ~Q(dbha_result=DBHA_UNKNOWN)))

    def filter_queryset(self, queryset):
        params = self.request.query_params
        for field in self.exact_filters:
            value = params.get(field)
            if value:
                queryset = self._filter_exact(queryset, field, [value])
            values = params.get("{}__in".format(field))
            if values:
                queryset = self._filter_exact(queryset, field, values.split(","))
        queryset = self._filter_time_range(queryset)
        bk_biz_id = params.get("bk_biz_id")
        if bk_biz_id:
            queryset = queryset.filter(bk_biz_id=bk_biz_id)
        ordering = params.get("ordering")
        if ordering:
            allowed = set(self.ordering_fields)
            names = [item for item in ordering.split(",") if item.lstrip("-") in allowed]
            if names:
                queryset = queryset.order_by(*names)
        return FailoverDrillReportViewSet.filter_queryset(self, queryset)


@register_drill_report(DBType.MySQL)
class MySQLFailoverDrillV1ReportViewSet(MysqlFailoverDrillV1ReportViewSet):
    cluster_types = [ClusterType.TenDBHA.value]


@register_drill_report(DBType.TenDBCluster)
class TendbClusterFailoverDrillV1ReportViewSet(MysqlFailoverDrillV1ReportViewSet):
    cluster_types = [ClusterType.TenDBCluster.value]
