# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Batched BKMonitor 24h time-series fetcher for Redis skew inspection.
Uses ``backend.db_services.redis.metrics.RedisMetricsQueryService`` exclusively,
reuses instance-level series to derive host-level memory/QPS in Python, never
queries ``redis_slave``, skips unsupported Predixy ``instance_cpu_usage``,
falls back gracefully on empty RocksDB series, and surfaces retryable BKMonitor
errors via ``RetryableBKMonitorError`` for ``BKMonitorQueue`` AIMD requeueing.
"""
from __future__ import annotations

import logging
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from backend.db_meta.models import Cluster
from backend.db_periodic_task.local_tasks.redis_tasks.skew_check.config import RedisSkewCheckConfig
from backend.db_periodic_task.local_tasks.redis_tasks.skew_check.evaluator import SeriesMap
from backend.db_services.redis.metrics import (
    MetricSeries,
    MetricsGroupBy,
    MetricsInstanceRole,
    MetricType,
    RedisMetricsQueryService,
)
from backend.db_services.redis.util import (
    is_have_proxy,
    is_tendisplus_instance_type,
    is_tendisssd_instance_type,
    is_twemproxy_proxy_type,
)

logger = logging.getLogger("root")


class RetryableBKMonitorError(RuntimeError):
    """Raised when BKMonitor returns a transient retryable error (timeout/429/5xx)."""

    def __init__(self, message: str, *, metric_type: str = "", errors: Optional[List[dict]] = None):
        super().__init__(message)
        self.metric_type = metric_type
        self.errors = errors or []


@dataclass
class ClusterSkewMetrics:
    """All 24h series fetched for one cluster, ready for deterministic skew evaluation."""

    cluster_domain: str
    cluster_type: str
    is_disk_cluster: bool
    has_proxy: bool

    # Backend master data series
    backend_instance_used_bytes: SeriesMap = field(default_factory=dict)
    backend_instance_total_bytes: SeriesMap = field(default_factory=dict)
    backend_host_used_bytes: SeriesMap = field(default_factory=dict)
    backend_host_total_bytes: SeriesMap = field(default_factory=dict)

    # Backend master load series
    backend_qps: SeriesMap = field(default_factory=dict)
    backend_host_qps: SeriesMap = field(default_factory=dict)
    backend_instance_cpu: SeriesMap = field(default_factory=dict)
    backend_host_cpu: SeriesMap = field(default_factory=dict)
    backend_host_latency: SeriesMap = field(default_factory=dict)

    # Proxy load series
    proxy_connections: SeriesMap = field(default_factory=dict)
    proxy_qps: SeriesMap = field(default_factory=dict)
    proxy_host_cpu: SeriesMap = field(default_factory=dict)
    proxy_instance_cpu: SeriesMap = field(default_factory=dict)
    proxy_host_latency: SeriesMap = field(default_factory=dict)


def is_disk_cluster_type(cluster_type: str) -> bool:
    return is_tendisssd_instance_type(cluster_type) or is_tendisplus_instance_type(cluster_type)


def _has_retryable_error(partial_errors: List[dict]) -> bool:
    for err in partial_errors or []:
        if not isinstance(err, dict):
            continue
        if err.get("retryable"):
            return True
        detail = err.get("detail")
        if isinstance(detail, dict) and detail.get("retryable"):
            return True
    return False


def _extract_ip(entity_key: str) -> str:
    base = entity_key.split("@", 1)[0]
    if ":" in base:
        return base.rsplit(":", 1)[0]
    return base


def aggregate_instance_series_to_host(instance_series: SeriesMap, *, step_seconds: int) -> SeriesMap:
    """Aggregate per-instance series into per-host series by summing aligned timestamps per IP."""
    if not instance_series:
        return {}

    per_ip_bucket_inst: Dict[str, Dict[int, Dict[str, List[float]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(list))
    )
    for inst_key, datapoints in instance_series.items():
        if not datapoints:
            continue
        ip = _extract_ip(inst_key)
        for pt in datapoints:
            if len(pt) < 2:
                continue
            val, ts = pt[0], pt[1]
            if (
                not isinstance(val, (int, float))
                or isinstance(val, bool)
                or not math.isfinite(val)
                or not isinstance(ts, (int, float))
                or isinstance(ts, bool)
                or not math.isfinite(ts)
            ):
                continue
            bucket_ts = int(float(ts) // step_seconds) * step_seconds
            per_ip_bucket_inst[ip][bucket_ts][inst_key].append(float(val))

    host_series: SeriesMap = {}
    for ip, buckets in per_ip_bucket_inst.items():
        points: List[List[float]] = []
        for bucket_ts in sorted(buckets.keys()):
            inst_map = buckets[bucket_ts]
            total = sum(sum(vals) / len(vals) for vals in inst_map.values() if vals)
            points.append([total, float(bucket_ts)])
        if points:
            host_series[ip] = points
    return host_series


def _split_capacity_series(raw_series: Optional[SeriesMap]) -> Tuple[SeriesMap, SeriesMap]:
    """Split capacity ``used@<scope>`` / ``total@<scope>`` raw_series into (used, total) dicts."""
    used: SeriesMap = {}
    total: SeriesMap = {}
    for key, datapoints in (raw_series or {}).items():
        if key.startswith("used@"):
            used[key[len("used@") :]] = datapoints
        elif key.startswith("total@"):
            total[key[len("total@") :]] = datapoints
    return used, total


_SKEW_FETCH_SLIMIT: int = 2000


class RedisSkewMetricsFetcher:
    """Fetches 24h BKMonitor series for a same-``cluster_type`` batch of Redis clusters."""

    def __init__(
        self,
        config: RedisSkewCheckConfig,
        *,
        query_service: Optional[RedisMetricsQueryService] = None,
        slimit: int = _SKEW_FETCH_SLIMIT,
    ):
        self.config = config
        self.query_service = query_service or RedisMetricsQueryService()
        self.slimit = slimit

    def _query(
        self,
        *,
        clusters: Sequence[Cluster],
        metric_type: MetricType,
        time_range: Tuple[int, int],
        instance_role: MetricsInstanceRole,
        group_by: List[MetricsGroupBy],
        allow_empty: bool = True,
    ) -> Dict[str, MetricSeries]:
        series_by_cluster, partial_errors = self.query_service.query_metrics(
            clusters=list(clusters),
            metric_type=metric_type,
            time_range=time_range,
            time_window=self.config.query_step_seconds,
            instance_role=instance_role,
            group_by=group_by,
            slimit=self.slimit,
        )
        if _has_retryable_error(partial_errors):
            raise RetryableBKMonitorError(
                f"Retryable BKMonitor error querying {metric_type.value} ({instance_role.value})",
                metric_type=metric_type.value,
                errors=partial_errors,
            )
        if partial_errors and not series_by_cluster:
            log_fn = logger.warning if not allow_empty else logger.info
            log_fn(
                "redis.skew_check: non-retryable empty/partial result metric=%s role=%s errors=%s",
                metric_type.value,
                instance_role.value,
                partial_errors,
            )
        result = series_by_cluster or {}
        total_series = sum(len(ms.raw_series or {}) for ms in result.values())
        if self.slimit > 0 and total_series >= self.slimit:
            logger.warning(
                "redis.skew_check: returned %d series reaching slimit=%d (possible truncation) "
                "metric=%s role=%s clusters=%s",
                total_series,
                self.slimit,
                metric_type.value,
                instance_role.value,
                [c.immute_domain for c in clusters],
            )
        return result

    def fetch_batch(
        self,
        clusters: Sequence[Cluster],
        *,
        now_ts: Optional[int] = None,
    ) -> Dict[str, ClusterSkewMetrics]:
        """Fetch all required 24h series for a batch of same-``cluster_type`` clusters."""
        if not clusters:
            return {}

        end_ts = int(now_ts if now_ts is not None else time.time())
        start_ts = end_ts - self.config.query_window_hours * 3600
        time_range = (start_ts, end_ts)
        step = self.config.query_step_seconds

        cluster_type = str(clusters[0].cluster_type)
        is_disk = is_disk_cluster_type(cluster_type)
        has_proxy = is_have_proxy(cluster_type)

        result: Dict[str, ClusterSkewMetrics] = {
            c.immute_domain: ClusterSkewMetrics(
                cluster_domain=c.immute_domain,
                cluster_type=cluster_type,
                is_disk_cluster=is_disk,
                has_proxy=has_proxy,
            )
            for c in clusters
        }

        # 1. Backend Master Data (never query redis_slave)
        if is_disk:
            disk_cap = self._query(
                clusters=clusters,
                metric_type=MetricType.CAPACITY,
                time_range=time_range,
                instance_role=MetricsInstanceRole.MASTER,
                group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.IP],
            )
            rocksdb_series = self._query(
                clusters=clusters,
                metric_type=MetricType.ROCKSDB_DATA_SIZE,
                time_range=time_range,
                instance_role=MetricsInstanceRole.MASTER,
                group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.INSTANCE],
                allow_empty=False,  # log warning on empty RocksDB series, then gracefully fall back to host df
            )
            for domain, item in result.items():
                ms_disk = disk_cap.get(domain)
                if ms_disk and ms_disk.raw_series:
                    used_h, total_h = _split_capacity_series(ms_disk.raw_series)
                    item.backend_host_used_bytes = used_h
                    item.backend_host_total_bytes = total_h
                ms_rdb = rocksdb_series.get(domain)
                if ms_rdb and ms_rdb.raw_series:
                    item.backend_instance_used_bytes = dict(ms_rdb.raw_series)
        else:
            mem_cap = self._query(
                clusters=clusters,
                metric_type=MetricType.CAPACITY,
                time_range=time_range,
                instance_role=MetricsInstanceRole.MASTER,
                group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.INSTANCE],
            )
            for domain, item in result.items():
                ms_mem = mem_cap.get(domain)
                if ms_mem and ms_mem.raw_series:
                    used_i, total_i = _split_capacity_series(ms_mem.raw_series)
                    item.backend_instance_used_bytes = used_i
                    item.backend_instance_total_bytes = total_i
                    # Reuse instance-level memory series to aggregate host-level memory in Python
                    item.backend_host_used_bytes = aggregate_instance_series_to_host(used_i, step_seconds=step)
                    item.backend_host_total_bytes = aggregate_instance_series_to_host(total_i, step_seconds=step)

        # 2. Backend Master Load (never query redis_slave)
        master_qps = self._query(
            clusters=clusters,
            metric_type=MetricType.QPS,
            time_range=time_range,
            instance_role=MetricsInstanceRole.MASTER,
            group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.INSTANCE],
        )
        master_inst_cpu = self._query(
            clusters=clusters,
            metric_type=MetricType.INSTANCE_CPU_USAGE,
            time_range=time_range,
            instance_role=MetricsInstanceRole.MASTER,
            group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.INSTANCE],
        )
        master_host_cpu = self._query(
            clusters=clusters,
            metric_type=MetricType.CPU_USAGE,
            time_range=time_range,
            instance_role=MetricsInstanceRole.MASTER,
            group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.IP],
        )
        master_latency = self._query(
            clusters=clusters,
            metric_type=MetricType.HOST_LATENCY,
            time_range=time_range,
            instance_role=MetricsInstanceRole.MASTER,
            group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.INSTANCE],
        )

        for domain, item in result.items():
            if domain in master_qps and master_qps[domain].raw_series:
                item.backend_qps = dict(master_qps[domain].raw_series)
                item.backend_host_qps = aggregate_instance_series_to_host(item.backend_qps, step_seconds=step)
            if domain in master_inst_cpu and master_inst_cpu[domain].raw_series:
                item.backend_instance_cpu = dict(master_inst_cpu[domain].raw_series)
            if domain in master_host_cpu and master_host_cpu[domain].raw_series:
                item.backend_host_cpu = dict(master_host_cpu[domain].raw_series)
            if domain in master_latency and master_latency[domain].raw_series:
                item.backend_host_latency = dict(master_latency[domain].raw_series)

        # 3. Proxy Load (when cluster type has proxies; skip instance_cpu_usage for Predixy)
        if has_proxy:
            proxy_conns = self._query(
                clusters=clusters,
                metric_type=MetricType.CONNECTIONS,
                time_range=time_range,
                instance_role=MetricsInstanceRole.PROXY,
                group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.INSTANCE],
            )
            proxy_qps = self._query(
                clusters=clusters,
                metric_type=MetricType.QPS,
                time_range=time_range,
                instance_role=MetricsInstanceRole.PROXY,
                group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.INSTANCE],
            )
            proxy_host_cpu = self._query(
                clusters=clusters,
                metric_type=MetricType.CPU_USAGE,
                time_range=time_range,
                instance_role=MetricsInstanceRole.PROXY,
                group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.IP],
            )
            proxy_latency = self._query(
                clusters=clusters,
                metric_type=MetricType.HOST_LATENCY,
                time_range=time_range,
                instance_role=MetricsInstanceRole.PROXY,
                group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.INSTANCE],
            )
            proxy_inst_cpu: Dict[str, MetricSeries] = {}
            if is_twemproxy_proxy_type(cluster_type):
                proxy_inst_cpu = self._query(
                    clusters=clusters,
                    metric_type=MetricType.INSTANCE_CPU_USAGE,
                    time_range=time_range,
                    instance_role=MetricsInstanceRole.PROXY,
                    group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.INSTANCE],
                )

            for domain, item in result.items():
                if domain in proxy_conns and proxy_conns[domain].raw_series:
                    item.proxy_connections = dict(proxy_conns[domain].raw_series)
                if domain in proxy_qps and proxy_qps[domain].raw_series:
                    item.proxy_qps = dict(proxy_qps[domain].raw_series)
                if domain in proxy_host_cpu and proxy_host_cpu[domain].raw_series:
                    item.proxy_host_cpu = dict(proxy_host_cpu[domain].raw_series)
                if domain in proxy_inst_cpu and proxy_inst_cpu[domain].raw_series:
                    item.proxy_instance_cpu = dict(proxy_inst_cpu[domain].raw_series)
                if domain in proxy_latency and proxy_latency[domain].raw_series:
                    item.proxy_host_latency = dict(proxy_latency[domain].raw_series)

        return result
