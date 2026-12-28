# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Daily eligible Redis cluster selection and instance-bounded batch packing
for deterministic skew inspection.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from django.db.models import Count, Q
from django.utils import timezone

from backend.db_meta.enums import ClusterPhase, ClusterType, InstanceRole
from backend.db_meta.models import Cluster, ProxyInstance, StorageInstance
from backend.db_periodic_task.local_tasks.redis_tasks.agent_checks.redis_adapter import (
    REDIS_EXCLUSIVE_TICKET_TYPES,
    TICKET_RUNNING_STATUS_VALUES,
)
from backend.db_periodic_task.local_tasks.redis_tasks.skew_check.config import RedisSkewCheckConfig
from backend.db_report.repo.task_record_repo import get_report_day_from_time
from backend.ticket.models import ClusterOperateRecord

logger = logging.getLogger("root")

EXCLUDED_CLUSTER_TYPES: Set[str] = {ClusterType.TendisRedisInstance.value}
_DB_CHUNK_SIZE: int = 500


@dataclass(frozen=True)
class CandidateCluster:
    """Metadata needed to pack a cluster into a skew-check batch."""

    cluster_id: int
    cluster_domain: str
    cluster_type: str
    master_count: int = 0
    proxy_count: int = 0

    @property
    def instance_weight(self) -> int:
        return max(self.master_count, self.proxy_count, 1)


def _chunked(items: Sequence[int], size: int) -> Iterable[Sequence[int]]:
    for idx in range(0, len(items), size):
        yield items[idx : idx + size]


def resolve_eligible_cluster_types(configured_types: Optional[Sequence[str]] = None) -> List[str]:
    """Return Redis cluster types eligible for skew checks (always excluding ``RedisInstance``)."""
    raw_types = list(configured_types) if configured_types else [ct.value for ct in ClusterType.redis_cluster_types()]
    seen: Set[str] = set()
    eligible: List[str] = []
    for ct in raw_types:
        val = str(getattr(ct, "value", ct))
        if val in EXCLUDED_CLUSTER_TYPES or val in seen:
            continue
        seen.add(val)
        eligible.append(val)
    return eligible


def get_busy_cluster_ids(
    cluster_ids: Sequence[int],
    *,
    lookback_days: int,
    now: Optional[datetime] = None,
) -> Set[int]:
    """Return cluster IDs with an active or recent exclusive Redis operation ticket."""
    if not cluster_ids:
        return set()
    current_time = now or timezone.now()
    cutoff = current_time - timedelta(days=lookback_days)
    busy: Set[int] = set()
    for chunk in _chunked(list(cluster_ids), _DB_CHUNK_SIZE):
        busy.update(
            ClusterOperateRecord.objects.filter(
                cluster_id__in=chunk,
                ticket__ticket_type__in=REDIS_EXCLUSIVE_TICKET_TYPES,
            )
            .filter(Q(ticket__create_at__gte=cutoff) | Q(ticket__status__in=TICKET_RUNNING_STATUS_VALUES))
            .values_list("cluster_id", flat=True)
        )
    return busy


def prefetch_instance_counts(cluster_ids: Sequence[int]) -> Tuple[Dict[int, int], Dict[int, int]]:
    """Bulk-prefetch master and proxy instance counts per cluster_id."""
    if not cluster_ids:
        return {}, {}
    master_counts: Dict[int, int] = {}
    proxy_counts: Dict[int, int] = {}

    for chunk in _chunked(list(cluster_ids), _DB_CHUNK_SIZE):
        for row in (
            StorageInstance.objects.filter(
                cluster__id__in=chunk,
                instance_role=InstanceRole.REDIS_MASTER.value,
            )
            .values("cluster__id")
            .annotate(cnt=Count("id", distinct=True))
        ):
            master_counts[row["cluster__id"]] = int(row["cnt"])

        for row in (
            ProxyInstance.objects.filter(cluster__id__in=chunk)
            .values("cluster__id")
            .annotate(cnt=Count("id", distinct=True))
        ):
            proxy_counts[row["cluster__id"]] = int(row["cnt"])

    return master_counts, proxy_counts


def pack_cluster_batches(
    candidates: Sequence[CandidateCluster],
    *,
    report_day: int,
    max_clusters_per_batch: int,
    max_instances_per_batch: int,
) -> List[dict]:
    """Pack candidates into same-``cluster_type`` batches bounded by cluster & instance caps.

    Any single cluster whose ``instance_weight`` exceeds ``max_instances_per_batch``
    is placed in its own solo batch. Deterministic ``work_item_id`` format:
    ``skew:{report_day}:{cluster_type}:{batch_index}``.
    """
    if not candidates:
        return []

    by_type: Dict[str, List[CandidateCluster]] = defaultdict(list)
    for cand in candidates:
        by_type[cand.cluster_type].append(cand)

    work_items: List[dict] = []
    for cluster_type in sorted(by_type.keys()):
        group = sorted(by_type[cluster_type], key=lambda c: (-c.instance_weight, c.cluster_id))
        solo_batches: List[Tuple[List[CandidateCluster], int]] = []
        open_batches: List[Tuple[List[CandidateCluster], int]] = []

        for cand in group:
            weight = cand.instance_weight
            if weight > max_instances_per_batch:
                solo_batches.append(([cand], weight))
                continue

            placed = False
            for idx, (batch_list, batch_weight) in enumerate(open_batches):
                if len(batch_list) < max_clusters_per_batch and batch_weight + weight <= max_instances_per_batch:
                    batch_list.append(cand)
                    open_batches[idx] = (batch_list, batch_weight + weight)
                    placed = True
                    break
            if not placed:
                open_batches.append(([cand], weight))

        all_batches = solo_batches + open_batches
        for batch_index, (batch_list, batch_weight) in enumerate(all_batches):
            work_items.append(
                {
                    "work_item_id": f"skew:{report_day}:{cluster_type}:{batch_index}",
                    "report_day": report_day,
                    "cluster_type": cluster_type,
                    "cluster_ids": [c.cluster_id for c in batch_list],
                    "cluster_domains": [c.cluster_domain for c in batch_list],
                    "total_instances": batch_weight,
                }
            )

    return work_items


class RedisSkewClusterSelector:
    """Selects daily eligible Redis clusters and packs them into BKMonitor batches."""

    def __init__(self, config: RedisSkewCheckConfig):
        self.config = config

    def select_eligible_clusters(self, *, now: Optional[datetime] = None) -> List[CandidateCluster]:
        current_time = now or timezone.now()
        lookback_cutoff = current_time - timedelta(days=self.config.lookback_days)
        cluster_types = resolve_eligible_cluster_types(self.config.cluster_types)
        if not cluster_types:
            return []

        qs = Cluster.objects.filter(
            cluster_type__in=cluster_types,
            phase=ClusterPhase.ONLINE.value,
            create_at__lte=lookback_cutoff,
        )
        if self.config.ignore_cluster_domains:
            qs = qs.exclude(immute_domain__in=self.config.ignore_cluster_domains)

        rows = list(qs.order_by("id").values_list("id", "immute_domain", "cluster_type"))
        if not rows:
            return []

        all_ids = [row[0] for row in rows]
        busy_ids = get_busy_cluster_ids(all_ids, lookback_days=self.config.lookback_days, now=current_time)
        eligible_rows = [row for row in rows if row[0] not in busy_ids]
        if not eligible_rows:
            return []

        eligible_ids = [row[0] for row in eligible_rows]
        master_counts, proxy_counts = prefetch_instance_counts(eligible_ids)

        candidates = [
            CandidateCluster(
                cluster_id=cid,
                cluster_domain=domain,
                cluster_type=ctype,
                master_count=master_counts.get(cid, 0),
                proxy_count=proxy_counts.get(cid, 0),
            )
            for cid, domain, ctype in eligible_rows
        ]
        logger.info(
            "redis.skew_check: selected %d eligible clusters (filtered %d busy out of %d)",
            len(candidates),
            len(busy_ids),
            len(rows),
        )
        return candidates

    def select_batches(self, *, now: Optional[datetime] = None) -> List[dict]:
        current_time = now or timezone.now()
        report_day = get_report_day_from_time(current_time)
        candidates = self.select_eligible_clusters(now=current_time)
        batches = pack_cluster_batches(
            candidates,
            report_day=report_day,
            max_clusters_per_batch=self.config.max_clusters_per_batch,
            max_instances_per_batch=self.config.max_instances_per_batch,
        )
        logger.info(
            "redis.skew_check: packed %d eligible clusters into %d batches (report_day=%s)",
            len(candidates),
            len(batches),
            report_day,
        )
        return batches
