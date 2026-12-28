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
from dataclasses import dataclass, field
from typing import ClassVar

from django.core.exceptions import ValidationError

from backend.db_periodic_task.dispatch.config import DispatchTaskConfig, IdempotenceMode

REDIS_SKEW_CHECK_TASK_KEY: str = "redis.skew_check"
DEFAULT_LOOKBACK_DAYS: int = 7


@dataclass
class RedisSkewCheckConfig(DispatchTaskConfig):
    """Runtime configuration for daily deterministic Redis skew inspection.

    Persisted in ``DispatchTaskSettings`` under ``task_key="redis.skew_check"``
    on the ``bkmonitor`` queue so operators can tune batch sizes and statistical
    thresholds without code deployments.
    """

    task_key: ClassVar[str] = REDIS_SKEW_CHECK_TASK_KEY
    idempotence_mode: IdempotenceMode = IdempotenceMode.DEDUPE

    # Eligibility & scheduling
    lookback_days: int = DEFAULT_LOOKBACK_DAYS
    ignore_cluster_domains: list[str] = field(default_factory=list)
    cluster_types: list[str] = field(default_factory=list)
    produce_spread_window_seconds: int = 3600
    dry_run: bool = False

    # Batch packing & BKMonitor query window
    max_clusters_per_batch: int = 8
    max_instances_per_batch: int = 150
    query_window_hours: int = 24
    query_step_seconds: int = 600
    data_steady_window_seconds: int = 3600

    # Core statistical operator thresholds
    mad_z_threshold: float = 3.5
    global_spread_p90_p10_warning: float = 2.0
    global_spread_p90_p10_abnormal: float = 3.0

    # Backend Master Data Skew thresholds
    data_gate_min_util_pct: float = 40.0
    data_gate_min_used_gb: float = 5.0
    data_warning_ratio: float = 1.8
    data_warning_gap_gb: float = 2.0
    data_warning_util_pct: float = 50.0
    data_abnormal_ratio: float = 2.5
    data_abnormal_gap_gb: float = 5.0
    data_abnormal_util_pct: float = 75.0

    # Backend Master Load Skew thresholds (24h time-bucketed)
    backend_load_idle_instance_cpu_pct: float = 25.0
    backend_load_idle_host_cpu_pct: float = 30.0
    backend_load_idle_qps: float = 1000.0

    backend_load_qps_ratio: float = 2.0
    backend_load_qps_gap: float = 1000.0
    backend_load_instance_cpu_ratio: float = 2.0
    backend_load_instance_cpu_min_pct: float = 40.0
    backend_load_instance_cpu_gap_pct: float = 15.0
    backend_load_host_cpu_ratio: float = 2.0
    backend_load_host_cpu_min_pct: float = 40.0
    backend_load_host_cpu_gap_pct: float = 15.0
    backend_load_latency_ratio: float = 2.0
    backend_load_latency_min_us: float = 500.0

    backend_load_min_skewed_buckets: int = 3
    backend_load_warning_bucket_ratio: float = 0.10
    backend_load_abnormal_bucket_ratio: float = 0.20
    backend_load_abnormal_ratio: float = 3.0
    backend_load_abnormal_instance_cpu_pct: float = 70.0
    backend_load_abnormal_host_cpu_pct: float = 65.0
    backend_load_abnormal_latency_us: float = 2000.0

    # Proxy Load Skew thresholds (24h time-bucketed)
    proxy_load_idle_cpu_pct: float = 20.0
    proxy_load_idle_qps: float = 2000.0
    proxy_load_idle_connections: float = 500.0

    proxy_load_connections_ratio: float = 2.0
    proxy_load_connections_gap: float = 500.0
    proxy_load_qps_ratio: float = 2.0
    proxy_load_qps_gap: float = 2000.0
    proxy_load_cpu_ratio: float = 2.0
    proxy_load_cpu_min_pct: float = 35.0
    proxy_load_cpu_gap_pct: float = 15.0
    proxy_load_latency_ratio: float = 2.0
    proxy_load_latency_min_us: float = 500.0

    proxy_load_min_skewed_buckets: int = 3
    proxy_load_warning_bucket_ratio: float = 0.10
    proxy_load_abnormal_bucket_ratio: float = 0.20
    proxy_load_abnormal_ratio: float = 3.0
    proxy_load_abnormal_cpu_pct: float = 60.0
    proxy_load_abnormal_latency_us: float = 2000.0

    @classmethod
    def validate_raw(cls, raw: dict) -> None:
        super().validate_raw(raw)
        config = cls.from_raw(raw)

        positive_int_fields = (
            "lookback_days",
            "max_clusters_per_batch",
            "max_instances_per_batch",
            "query_window_hours",
            "query_step_seconds",
            "data_steady_window_seconds",
            "backend_load_min_skewed_buckets",
            "proxy_load_min_skewed_buckets",
        )
        for name in positive_int_fields:
            if getattr(config, name) < 1:
                raise ValidationError({"config": f"{name} must be at least 1"})

        non_negative_fields = (
            "produce_spread_window_seconds",
            "data_gate_min_used_gb",
            "data_warning_gap_gb",
            "data_abnormal_gap_gb",
            "backend_load_idle_instance_cpu_pct",
            "backend_load_idle_qps",
            "backend_load_qps_gap",
            "backend_load_instance_cpu_min_pct",
            "backend_load_instance_cpu_gap_pct",
            "backend_load_host_cpu_gap_pct",
            "backend_load_latency_min_us",
            "backend_load_abnormal_instance_cpu_pct",
            "backend_load_abnormal_latency_us",
            "proxy_load_idle_qps",
            "proxy_load_idle_connections",
            "proxy_load_connections_gap",
            "proxy_load_qps_gap",
            "proxy_load_cpu_gap_pct",
            "proxy_load_latency_min_us",
            "proxy_load_abnormal_latency_us",
        )
        for name in non_negative_fields:
            if getattr(config, name) < 0:
                raise ValidationError({"config": f"{name} cannot be negative"})

        if config.mad_z_threshold <= 0:
            raise ValidationError({"config": "mad_z_threshold must be greater than 0"})

        ratio_gt_one_fields = (
            "global_spread_p90_p10_warning",
            "global_spread_p90_p10_abnormal",
            "data_warning_ratio",
            "data_abnormal_ratio",
            "backend_load_qps_ratio",
            "backend_load_instance_cpu_ratio",
            "backend_load_host_cpu_ratio",
            "backend_load_latency_ratio",
            "backend_load_abnormal_ratio",
            "proxy_load_connections_ratio",
            "proxy_load_qps_ratio",
            "proxy_load_cpu_ratio",
            "proxy_load_latency_ratio",
            "proxy_load_abnormal_ratio",
        )
        for name in ratio_gt_one_fields:
            if getattr(config, name) <= 1.0:
                raise ValidationError({"config": f"{name} must be greater than 1.0"})

        bucket_ratio_fields = (
            "backend_load_warning_bucket_ratio",
            "backend_load_abnormal_bucket_ratio",
            "proxy_load_warning_bucket_ratio",
            "proxy_load_abnormal_bucket_ratio",
        )
        for name in bucket_ratio_fields:
            val = getattr(config, name)
            if val <= 0.0 or val > 1.0:
                raise ValidationError({"config": f"{name} must be in (0.0, 1.0]"})

        pct_0_100_fields = (
            "data_gate_min_util_pct",
            "data_warning_util_pct",
            "data_abnormal_util_pct",
            "backend_load_idle_host_cpu_pct",
            "backend_load_host_cpu_min_pct",
            "backend_load_abnormal_host_cpu_pct",
            "proxy_load_idle_cpu_pct",
            "proxy_load_cpu_min_pct",
            "proxy_load_abnormal_cpu_pct",
        )
        for name in pct_0_100_fields:
            val = getattr(config, name)
            if val < 0.0 or val > 100.0:
                raise ValidationError({"config": f"{name} must be between 0 and 100"})

        if config.data_abnormal_ratio < config.data_warning_ratio:
            raise ValidationError({"config": "data_abnormal_ratio must be >= data_warning_ratio"})
        if config.data_abnormal_gap_gb < config.data_warning_gap_gb:
            raise ValidationError({"config": "data_abnormal_gap_gb must be >= data_warning_gap_gb"})
        if config.data_abnormal_util_pct < config.data_warning_util_pct:
            raise ValidationError({"config": "data_abnormal_util_pct must be >= data_warning_util_pct"})
        if config.backend_load_abnormal_bucket_ratio < config.backend_load_warning_bucket_ratio:
            raise ValidationError(
                {"config": "backend_load_abnormal_bucket_ratio must be >= backend_load_warning_bucket_ratio"}
            )
        if config.proxy_load_abnormal_bucket_ratio < config.proxy_load_warning_bucket_ratio:
            raise ValidationError(
                {"config": "proxy_load_abnormal_bucket_ratio must be >= proxy_load_warning_bucket_ratio"}
            )
        if config.global_spread_p90_p10_abnormal < config.global_spread_p90_p10_warning:
            raise ValidationError(
                {"config": "global_spread_p90_p10_abnormal must be >= global_spread_p90_p10_warning"}
            )
        if config.data_steady_window_seconds > config.query_window_hours * 3600:
            raise ValidationError({"config": "data_steady_window_seconds cannot exceed query_window_hours"})
