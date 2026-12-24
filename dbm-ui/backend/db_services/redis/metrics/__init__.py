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
from backend.db_services.redis.metrics.constants import (
    LATENCY_DISTRIBUTION_BUCKETS,
    METRIC_REGISTRY,
    METRICS_END_TIME_MAX_FUTURE_SKEW_SECONDS,
    METRICS_MAX_DATAPOINTS_LIMIT,
    METRICS_MAX_QUERY_RANGE_SECONDS,
    METRICS_PROMQL_LOOKBACK_SECONDS,
    METRICS_QUERY_MAX_ATTEMPTS,
    METRICS_QUERY_RETRY_DELAY_SEC,
    TREND_UNIT_BY_METRIC_KEY,
    UNIFY_QUERY_PARAMS,
)
from backend.db_services.redis.metrics.enums import (
    BUCKET_DIMENSION,
    CAPACITY_TYPE_DIMENSION,
    CMD_DIMENSION,
    MOUNT_POINT_DIMENSION,
    IntrinsicDimension,
    IntrinsicDimensionKind,
    MetricsAggFunction,
    MetricsAggregationLevel,
    MetricsGroupBy,
    MetricsInstanceRole,
    MetricType,
)
from backend.db_services.redis.metrics.models import (
    InstanceFilter,
    MetricSeries,
    MetricsQueryBatch,
    MetricsQueryParams,
)
from backend.db_services.redis.metrics.query_service import SCOPE_KEY_ORDER, RedisMetricsQueryService
from backend.db_services.redis.metrics.utils import (
    calculate_time_range_window,
    explain_missing_metric_key,
    resolve_metric_key,
)

__all__ = [
    "BUCKET_DIMENSION",
    "CAPACITY_TYPE_DIMENSION",
    "CMD_DIMENSION",
    "LATENCY_DISTRIBUTION_BUCKETS",
    "METRIC_REGISTRY",
    "METRICS_END_TIME_MAX_FUTURE_SKEW_SECONDS",
    "METRICS_MAX_DATAPOINTS_LIMIT",
    "METRICS_MAX_QUERY_RANGE_SECONDS",
    "METRICS_PROMQL_LOOKBACK_SECONDS",
    "METRICS_QUERY_MAX_ATTEMPTS",
    "METRICS_QUERY_RETRY_DELAY_SEC",
    "MOUNT_POINT_DIMENSION",
    "SCOPE_KEY_ORDER",
    "TREND_UNIT_BY_METRIC_KEY",
    "UNIFY_QUERY_PARAMS",
    "InstanceFilter",
    "IntrinsicDimension",
    "IntrinsicDimensionKind",
    "MetricSeries",
    "MetricType",
    "MetricsAggFunction",
    "MetricsAggregationLevel",
    "MetricsGroupBy",
    "MetricsInstanceRole",
    "MetricsQueryBatch",
    "MetricsQueryParams",
    "RedisMetricsQueryService",
    "calculate_time_range_window",
    "explain_missing_metric_key",
    "resolve_metric_key",
]
