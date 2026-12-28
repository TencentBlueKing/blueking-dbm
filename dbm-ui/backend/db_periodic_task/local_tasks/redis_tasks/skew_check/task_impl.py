# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Dispatch consumer (``CheckRedisSkewTask``) and daily producer helper for
deterministic Redis skew inspection on ``BKMonitorQueue``.
"""
from __future__ import annotations

import logging
from collections import Counter
from datetime import timedelta
from typing import Dict, List, Optional, Sequence

from django.utils import timezone
from django.utils.translation import gettext as _

from backend.db_meta.enums import ClusterPhase
from backend.db_meta.models import Cluster
from backend.db_periodic_task.dispatch.base import DispatchTask
from backend.db_periodic_task.dispatch.bkmonitor_queue import BKMonitorQueue
from backend.db_periodic_task.dispatch.job import DispatchJob
from backend.db_periodic_task.dispatch.outcomes import DispatchOutcome, DispatchOutcomeType
from backend.db_periodic_task.dispatch.registry import register_dispatch_task
from backend.db_periodic_task.dispatch.scheduling import spread
from backend.db_periodic_task.local_tasks.redis_tasks.skew_check.config import RedisSkewCheckConfig
from backend.db_periodic_task.local_tasks.redis_tasks.skew_check.evaluator import (
    evaluate_backend_data_skew,
    evaluate_backend_load_skew,
    evaluate_proxy_load_skew,
)
from backend.db_periodic_task.local_tasks.redis_tasks.skew_check.fetcher import (
    RedisSkewMetricsFetcher,
    RetryableBKMonitorError,
)
from backend.db_periodic_task.local_tasks.redis_tasks.skew_check.selector import (
    EXCLUDED_CLUSTER_TYPES,
    RedisSkewClusterSelector,
    get_busy_cluster_ids,
    resolve_eligible_cluster_types,
)
from backend.db_report.enums.redis_sub_type import RedisCheckSubType
from backend.db_report.models import RedisCheckReport
from backend.db_report.portrait.redis_dimensions import RedisPortraitDimensionCode
from backend.db_report.portrait.redis_ingest import ingest_daily_cluster_rows
from backend.db_report.repo.task_record_repo import get_report_day_from_time
from backend.flow.utils.redis.redis_report_utils import RedisReportWriter

logger = logging.getLogger("root")


def _portrait_prefix_by_subtype() -> dict[str, str]:
    return {
        RedisCheckSubType.BackendDataSkew.value: _("[数据倾斜]"),
        RedisCheckSubType.BackendLoadSkew.value: _("[负载倾斜]"),
        RedisCheckSubType.ProxyLoadSkew.value: _("[Proxy倾斜]"),
    }


@register_dispatch_task(
    config_cls=RedisSkewCheckConfig,
    metadata={"db_type": "redis"},
)
class CheckRedisSkewTask(DispatchTask):
    """Batched deterministic Redis skew inspection task bound to ``BKMonitorQueue``."""

    queue_cls = BKMonitorQueue
    config_cls = RedisSkewCheckConfig

    def _filter_still_eligible_clusters(self, cluster_ids: Sequence[int]) -> List[Cluster]:
        """Re-check cluster eligibility right before execution to skip stale queued clusters."""
        if not cluster_ids:
            return []
        allowed_cluster_types = set(resolve_eligible_cluster_types(self.config.cluster_types))
        if not allowed_cluster_types:
            return []
        now = timezone.now()
        lookback_cutoff = now - timedelta(days=self.config.lookback_days)
        ignored = set(self.config.ignore_cluster_domains or [])

        clusters = list(
            Cluster.objects.filter(
                id__in=list(cluster_ids),
                cluster_type__in=sorted(allowed_cluster_types),
                phase=ClusterPhase.ONLINE.value,
                create_at__lte=lookback_cutoff,
            )
        )
        candidates = [
            c
            for c in clusters
            if str(c.cluster_type) in allowed_cluster_types
            and str(c.cluster_type) not in EXCLUDED_CLUSTER_TYPES
            and c.immute_domain not in ignored
        ]
        if not candidates:
            return []

        busy_ids = get_busy_cluster_ids(
            [c.id for c in candidates],
            lookback_days=self.config.lookback_days,
            now=now,
        )
        return [c for c in candidates if c.id not in busy_ids]

    def execute(
        self,
        item: dict,
        *,
        job: Optional[DispatchJob] = None,
        overrides: Optional[dict] = None,
    ) -> DispatchOutcome:
        cluster_ids = list(item.get("cluster_ids") or []) if isinstance(item, dict) else []
        if not cluster_ids:
            return DispatchOutcome(outcome=DispatchOutcomeType.SKIPPED)

        eligible_clusters = self._filter_still_eligible_clusters(cluster_ids)
        if not eligible_clusters:
            logger.info(
                "%s: work_item=%s skipped (all %d clusters ineligible at execute time)",
                self.task_key,
                item.get("work_item_id", ""),
                len(cluster_ids),
            )
            return DispatchOutcome(outcome=DispatchOutcomeType.SKIPPED)

        report_day = int(item.get("report_day") or get_report_day_from_time(timezone.now()))
        fetcher = RedisSkewMetricsFetcher(self.config)
        try:
            batch_metrics = fetcher.fetch_batch(eligible_clusters)
        except RetryableBKMonitorError as exc:
            logger.warning(
                "%s: work_item=%s hit retryable BKMonitor error (%s); requesting requeue",
                self.task_key,
                item.get("work_item_id", ""),
                exc,
            )
            return DispatchOutcome(
                outcome=DispatchOutcomeType.REQUEUED,
                error=exc,
                should_requeue=True,
                requeue_cooldown_seconds=self.config.requeue_cooldown_seconds,
                exhausted_outcome=DispatchOutcomeType.REQUEUE_EXHAUSTED,
            )

        writer = RedisReportWriter()
        pending_rows: List[Dict] = []

        for cluster in eligible_clusters:
            metrics = batch_metrics.get(cluster.immute_domain)
            if metrics is None:
                continue

            checks = [
                (
                    RedisCheckSubType.BackendDataSkew.value,
                    "redis_master",
                    evaluate_backend_data_skew(
                        is_disk_cluster=metrics.is_disk_cluster,
                        instance_used_bytes=metrics.backend_instance_used_bytes,
                        instance_total_bytes=metrics.backend_instance_total_bytes,
                        host_used_bytes=metrics.backend_host_used_bytes,
                        host_total_bytes=metrics.backend_host_total_bytes,
                        config=self.config,
                    ),
                ),
                (
                    RedisCheckSubType.BackendLoadSkew.value,
                    "redis_master",
                    evaluate_backend_load_skew(
                        qps=metrics.backend_qps,
                        host_qps=metrics.backend_host_qps,
                        instance_cpu=metrics.backend_instance_cpu,
                        host_cpu=metrics.backend_host_cpu,
                        host_latency=metrics.backend_host_latency,
                        config=self.config,
                    ),
                ),
            ]
            if metrics.has_proxy:
                checks.append(
                    (
                        RedisCheckSubType.ProxyLoadSkew.value,
                        "proxy",
                        evaluate_proxy_load_skew(
                            connections=metrics.proxy_connections,
                            qps=metrics.proxy_qps,
                            host_cpu=metrics.proxy_host_cpu,
                            instance_cpu=metrics.proxy_instance_cpu or None,
                            host_latency=metrics.proxy_host_latency,
                            config=self.config,
                        ),
                    )
                )

            for subtype_value, shard_label, eval_result in checks:
                if not eval_result.applicable:
                    logger.debug(
                        "%s: cluster=%s subtype=%s skipped (not applicable: %s)",
                        self.task_key,
                        cluster.immute_domain,
                        subtype_value,
                        eval_result.msg,
                    )
                    continue

                if self.config.dry_run:
                    logger.info(
                        "%s [dry_run]: cluster=%s subtype=%s state=%s msg=%s",
                        self.task_key,
                        cluster.immute_domain,
                        subtype_value,
                        eval_result.state,
                        eval_result.msg,
                    )
                    continue

                pending_rows.append(
                    {
                        "cluster_id": cluster.id,
                        "subtype": subtype_value,
                        "cluster": cluster.immute_domain,
                        "cluster_type": cluster.cluster_type,
                        "bk_biz_id": cluster.bk_biz_id,
                        "bk_cloud_id": cluster.bk_cloud_id,
                        "report_day": report_day,
                        "creator": "system",
                        "state": eval_result.state,
                        "msg": eval_result.msg,
                        "shard": shard_label,
                        "instance": "all",
                    }
                )

        saved_rows: List[RedisCheckReport] = []
        if pending_rows and not self.config.dry_run:
            saved_rows = writer.write_redis_reports(pending_rows)

        if saved_rows and not self.config.dry_run:
            try:
                ingest_daily_cluster_rows(
                    saved_rows,
                    dimension=RedisPortraitDimensionCode.LOAD_CAPACITY,
                    prefix_by_subtype=_portrait_prefix_by_subtype(),
                )
            except Exception:
                logger.exception(
                    "%s: work_item=%s portrait ingestion failed (fail-open, %d report rows saved)",
                    self.task_key,
                    item.get("work_item_id", ""),
                    len(saved_rows),
                )

        return DispatchOutcome(outcome=DispatchOutcomeType.SUCCESS)


def produce_redis_skew_check(task_cls=CheckRedisSkewTask) -> int:
    """Daily producer: select eligible clusters, pack into batches, and spread submission."""
    task = task_cls()
    cfg = task.config
    if not cfg.enabled:
        logger.debug("%s: producer skip (disabled)", task.task_key)
        return 0

    batches = RedisSkewClusterSelector(cfg).select_batches()
    if not batches:
        logger.info("%s: producer found no eligible clusters", task.task_key)
        return 0

    window = max(0, int(cfg.produce_spread_window_seconds))
    outcomes = task.submit(batches, ready_at=spread(window) if window > 0 else None)
    outcome_counts = Counter(o.outcome.value for o in outcomes)
    enqueued = outcome_counts.get(DispatchOutcomeType.ENQUEUED.value, 0)
    if enqueued < len(batches):
        rejected_breakdown = {
            k: v for k, v in sorted(outcome_counts.items()) if k != DispatchOutcomeType.ENQUEUED.value
        }
        logger.warning(
            "%s: daily produce had rejected batches submitted=%d enqueued=%d rejected=%s",
            task.task_key,
            len(batches),
            enqueued,
            rejected_breakdown,
        )
    logger.info(
        "%s: daily produce submitted=%d enqueued=%d spread=%ds",
        task.task_key,
        len(batches),
        enqueued,
        window,
    )
    return enqueued
