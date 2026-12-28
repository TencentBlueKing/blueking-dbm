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

from backend.db_services.redis.metrics.enums import MetricsGroupBy, MetricType


# Shared start/end time window and meta toggle across all Redis metrics scopes.
class RedisMetricsTimeWindowSerializer(serializers.Serializer):
    start_time = serializers.DateTimeField(
        required=False,
        help_text=_(
            "Query start in ISO 8601 with timezone (e.g. '2026-01-08T16:33:38+08:00'). Default: 30 minutes ago."
        ),
    )
    end_time = serializers.DateTimeField(
        required=False,
        help_text=_("Query end in ISO 8601 with timezone. Default: now. Cannot exceed server time + 300s."),
    )
    include_meta = serializers.BooleanField(
        default=False,
        help_text=_(
            "If true, include per-cluster_domain metadata ({cluster_type, entities}) in response. "
            "Useful for multi-cluster or mixed-role queries."
        ),
    )


# ---------------------------------------------------------------------------
# Cluster scope: proxy vs backend (master/slave)
# ---------------------------------------------------------------------------

_GROUP_BY_HELP_CLUSTER = _(
    "Grouping dimensions. Default: ['cluster_domain'] (one entry per cluster); "
    "null/[] falls back to the same per-cluster breakdown (no cross-cluster aggregate). "
    "Metric-specific breakdowns (command/bucket/capacity) are automatic."
)


class ClusterDomainsFieldMixin(serializers.Serializer):
    cluster_domains = serializers.ListField(
        child=serializers.CharField(),
        min_length=1,
        max_length=50,
        required=True,
        help_text=_("Redis cluster domain names (1-50 domains)."),
    )


# Cluster-level proxy queries: cluster_domains + proxy metric and group_by sets.
class RedisMetricsClusterProxyInputSerializer(ClusterDomainsFieldMixin, RedisMetricsTimeWindowSerializer):
    metric_type = serializers.ChoiceField(
        choices=MetricType.get_proxy_cluster_api_choices(),
        help_text=_(
            "Proxy metric. cpu_usage is host multi-core; instance_cpu_usage is Twemproxy process CPU only "
            "(unsupported on Predixy — use cpu_usage). command_latency and latency_distribution "
            "auto-break down by command / latency bucket."
        ),
    )
    group_by = serializers.ListField(
        child=serializers.ChoiceField(choices=MetricsGroupBy.get_cluster_api_choices()),
        required=False,
        allow_null=True,
        default=[MetricsGroupBy.CLUSTER_DOMAIN.value],
        help_text=_GROUP_BY_HELP_CLUSTER,
    )


# Cluster-level master/slave queries: cluster_domains + backend metric and group_by sets.
class RedisMetricsClusterBackendInputSerializer(ClusterDomainsFieldMixin, RedisMetricsTimeWindowSerializer):
    metric_type = serializers.ChoiceField(
        choices=MetricType.get_backend_cluster_api_choices(),
        help_text=_(
            "Backend metric. cpu_usage is host multi-core; instance_cpu_usage is per Redis process. "
            "command_latency auto-breaks down by command; capacity into used/available/total bytes "
            "(plus per mount point for disk clusters)."
        ),
    )
    group_by = serializers.ListField(
        child=serializers.ChoiceField(choices=MetricsGroupBy.get_cluster_api_choices()),
        required=False,
        allow_null=True,
        default=[MetricsGroupBy.CLUSTER_DOMAIN.value],
        help_text=_GROUP_BY_HELP_CLUSTER,
    )


# ---------------------------------------------------------------------------
# Machine scope
# ---------------------------------------------------------------------------


# Machine-level batch queries: ips (1-100) + full metric_type + machine group_by.
class RedisMetricsMachineInputSerializer(RedisMetricsTimeWindowSerializer):
    ips = serializers.ListField(
        child=serializers.CharField(),
        min_length=1,
        max_length=100,
        required=True,
        help_text=_("Machine IP addresses to query (1-100 IPs; clusters and roles auto-resolved)."),
    )
    metric_type = serializers.ChoiceField(
        choices=MetricType.get_choices(),
        help_text=_(
            "Metric to query (role auto-resolved per IP: latency_distribution is proxy-only; "
            "capacity is backend-only). cpu_usage is host multi-core; "
            "instance_cpu_usage is Redis/Twemproxy process CPU (Predixy unsupported). "
            "command_latency, latency_distribution, and capacity auto-break down by command/bucket/subtype."
        ),
    )
    group_by = serializers.ListField(
        child=serializers.ChoiceField(choices=MetricsGroupBy.get_machine_api_choices()),
        required=False,
        allow_null=True,
        default=[MetricsGroupBy.IP.value],
        help_text=_(
            "Grouping dimensions. Default: ['ip'] (per host); use ['instance'] for per ip:port on those hosts. "
            "null/[] falls back to the same per-IP breakdown (no cross-IP aggregate). "
            "Metric-specific breakdowns are automatic."
        ),
    )


class InstanceIdentifierSerializer(serializers.Serializer):
    ip = serializers.CharField(help_text=_("Instance IP"))
    port = serializers.IntegerField(help_text=_("Instance port"))


# Instance-level batch queries: instances (1-100) + instance-safe metrics + instance group_by.
class RedisMetricsInstanceInputSerializer(RedisMetricsTimeWindowSerializer):
    instances = InstanceIdentifierSerializer(
        many=True,
        required=True,
        help_text=_("Instances to query as {ip, port} items (1-100 instances; clusters and roles auto-resolved)."),
    )
    metric_type = serializers.ChoiceField(
        choices=MetricType.get_instance_api_choices(),
        help_text=_(
            "Instance-level metric (role auto-resolved per ip:port: latency_distribution is proxy-only; "
            "capacity is backend-only; host cpu/memory/io/disk unavailable). "
            "instance_cpu_usage is Redis/Twemproxy process CPU (Predixy unsupported). "
            "command_latency, latency_distribution, and capacity auto-break down automatically."
        ),
    )
    group_by = serializers.ListField(
        child=serializers.ChoiceField(choices=MetricsGroupBy.get_instance_api_choices()),
        required=False,
        allow_null=True,
        default=[MetricsGroupBy.INSTANCE.value],
        help_text=_(
            "Grouping dimensions. Default: ['instance'] (per ip:port); "
            "null/[] falls back to the same per-instance breakdown (no cross-instance aggregate). "
            "Metric-specific breakdowns are automatic."
        ),
    )

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if not attrs.get("instances"):
            raise serializers.ValidationError(_("instances is required"))
        if len(attrs["instances"]) > 100:
            raise serializers.ValidationError(_("instances max length is 100"))
        return attrs


# ---------------------------------------------------------------------------
# Mode-specific max_len_datapoints mixins & concrete input serializers
# ---------------------------------------------------------------------------


class _SeriesDatapointsMixin(serializers.Serializer):
    max_len_datapoints = serializers.IntegerField(
        default=100,
        help_text=_(
            "Max datapoints returned per series (hard limit: 500; default: 100). "
            "Also controls step granularity; keep <=15 for LLM context."
        ),
    )


class _StatsDatapointsMixin(serializers.Serializer):
    max_len_datapoints = serializers.IntegerField(
        default=100,
        help_text=_(
            "Internal sampling resolution for computing scalar statistics, not returned series length "
            "(default: 100; no 500-point cap). Higher values improve statistical accuracy "
            "without increasing response size."
        ),
    )


class RedisClusterProxySeriesInputSerializer(RedisMetricsClusterProxyInputSerializer, _SeriesDatapointsMixin):
    pass


class RedisClusterProxyStatsInputSerializer(RedisMetricsClusterProxyInputSerializer, _StatsDatapointsMixin):
    pass


class RedisClusterBackendSeriesInputSerializer(RedisMetricsClusterBackendInputSerializer, _SeriesDatapointsMixin):
    pass


class RedisClusterBackendStatsInputSerializer(RedisMetricsClusterBackendInputSerializer, _StatsDatapointsMixin):
    pass


class RedisMachineSeriesInputSerializer(RedisMetricsMachineInputSerializer, _SeriesDatapointsMixin):
    pass


class RedisMachineStatsInputSerializer(RedisMetricsMachineInputSerializer, _StatsDatapointsMixin):
    pass


class RedisInstanceSeriesInputSerializer(RedisMetricsInstanceInputSerializer, _SeriesDatapointsMixin):
    pass


class RedisInstanceStatsInputSerializer(RedisMetricsInstanceInputSerializer, _StatsDatapointsMixin):
    pass


# ---------------------------------------------------------------------------
# Output serializers (shared by all scopes)
# ---------------------------------------------------------------------------


# Output serializer for Redis metrics series queries.
class RedisMetricsSeriesOutputSerializer(serializers.Serializer):
    series = serializers.JSONField(
        required=False,
        help_text=_(
            "Time series as {key: [[value, unix_timestamp], ...]}. "
            "Keys reflect the active group_by dimension (cluster_domain at cluster scope, ip at machine scope, "
            "ip:port at instance scope or when grouped by instance) plus automatic metric-specific breakdowns. "
            "Units: % (usage), count (connections), ops/s (qps), μs (latency), bytes (capacity). "
            "Capacity emits used/available/total series; disk clusters add mount points "
            "('used@<mount_point>' at cluster scope, 'used@<ip>@<mount_point>' at ip scope)."
        ),
    )
    partial_errors = serializers.JSONField(
        required=False,
        help_text=_(
            "Optional per-cluster_type errors when partial data is returned; "
            "internal failures return error='internal metrics query failed' with error_id."
        ),
    )


# Output serializer for Redis metrics stats queries.
class RedisMetricsStatsOutputSerializer(serializers.Serializer):
    statistics = serializers.JSONField(
        required=False,
        help_text=_(
            "Dict keyed by active group_by dimension (cluster_domain/ip/instance) plus automatic "
            "metric-specific breakdowns (command, latency bucket, capacity used/available/total, and "
            "'@<mount_point>' for disk capacity: 'used@<mount_point>' at cluster scope, "
            "'used@<ip>@<mount_point>' at ip scope). "
            "Values contain window stats: min, max, avg, median, p95, cv (%), trend (slope/min), "
            "trend_unit, latest. Units: % (usage), count (connections), ops/s (qps), μs (latency), "
            "bytes (capacity)."
        ),
    )
    partial_errors = serializers.JSONField(
        required=False,
        help_text=_(
            "Optional per-cluster_type errors when partial data is returned; "
            "internal failures return error='internal metrics query failed' with error_id."
        ),
    )
