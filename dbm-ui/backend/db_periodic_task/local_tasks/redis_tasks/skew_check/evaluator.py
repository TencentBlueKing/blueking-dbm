# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Pure, stateless deterministic statistical evaluator for Redis skew inspection:
  1. Core skew operator (``compute_skew_stats``):
     - ``n <= 1``: not applicable.
     - ``n == 2``: ``max / max(min, eps)`` with absolute gap.
     - ``n >= 3``: robust ``median`` + ``MAD`` (``modified_z = 0.6745 * (max - med) / MAD``;
       when ``MAD == 0``, falls back to ``hot_ratio >= threshold``) plus ``P90/P10`` global spread.
       Single empty/cold shard leaves ``hot_ratio ≈ 1.0`` and ``gap ≈ 0`` -> never false-positives.
  2. ``evaluate_backend_data_skew``: steady-state (last 1h median) memory or disk (host df + RocksDB).
  3. ``evaluate_backend_load_skew``: 24h time-bucketed QPS, single-core instance CPU, host CPU, latency.
  4. ``evaluate_proxy_load_skew``: 24h time-bucketed connections, QPS, host/process CPU, latency.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from backend.db_periodic_task.local_tasks.redis_tasks.skew_check.config import RedisSkewCheckConfig
from backend.db_report.enums import ReportStateType

BYTES_PER_GB: float = float(1024**3)
_MODIFIED_Z_SCALE: float = 0.6745
# Minimum peer count for P90/P10 gradual-imbalance detection so a single cold shard
# cannot dominate linear-interpolated P10 on small clusters (n <= 5).
_GLOBAL_SPREAD_MIN_PEERS: int = 6
# Minimum P90 / median ratio required before P90/P10 gradual-imbalance can trigger,
# ensuring the upper tail itself is genuinely elevated rather than P10 dragged down.
_GLOBAL_SPREAD_MIN_P90_RATIO: float = 1.25
# Minimum hot_ratio above median required before global P90/P10 spread can trigger
# (WARNING vs ABNORMAL), preventing mild tail variance from escalating to ABNORMAL.
_GLOBAL_SPREAD_MIN_HOT_RATIO: float = 1.3
_GLOBAL_SPREAD_ABNORMAL_MIN_HOT_RATIO: float = 1.5
# Cap ratio string formatting so zero-baseline divisions do not display e.g. "10000.00x".
_MAX_DISPLAY_RATIO: float = 999.0

_SEVERITY_RANK: Dict[str, int] = {
    ReportStateType.NORMAL.value: 0,
    ReportStateType.WARNING.value: 1,
    ReportStateType.ABNORMAL.value: 2,
}

SeriesMap = Dict[str, List[List[float]]]


def _format_ratio(ratio: float) -> str:
    """Format skew ratio cleanly, capping extreme zero-baseline values at ``>999x``."""
    if not math.isfinite(ratio) or ratio > _MAX_DISPLAY_RATIO:
        return f">{int(_MAX_DISPLAY_RATIO)}x"
    return f"{ratio:.2f}x"


@dataclass(frozen=True)
class SkewStats:
    """Output of the core peer skew operator."""

    peer_count: int
    hot_entity: str
    max_val: float
    min_val: float
    baseline: float
    hot_ratio: float
    gap: float
    mad: float
    modified_z: Optional[float]
    p90_p10_ratio: float
    p90_ratio: float = 1.0

    def skew_trigger(
        self,
        *,
        ratio_threshold: float,
        mad_z_threshold: float,
        gap_threshold: float = 0.0,
        global_spread_threshold: Optional[float] = None,
        global_spread_min_hot_ratio: Optional[float] = None,
    ) -> Optional[str]:
        """Return ``'hot_outlier'``, ``'global_spread'``, or ``None``."""
        if self.peer_count < 2:
            return None
        if self.gap < gap_threshold:
            return None
        if self.peer_count == 2:
            return "hot_outlier" if self.hot_ratio >= ratio_threshold else None

        # n >= 3: robust hot-outlier test via median + MAD
        hot_outlier = False
        if self.hot_ratio >= ratio_threshold:
            if self.mad > 0:
                hot_outlier = self.modified_z is not None and self.modified_z >= mad_z_threshold
            else:
                hot_outlier = True

        if hot_outlier:
            return "hot_outlier"

        # Multi-shard gradual imbalance check via P90/P10:
        #   - require peer_count >= 6 so 1 cold shard cannot dominate interpolated P10
        #   - require p90 / median >= 1.25 so P90 itself is genuinely elevated
        #   - require severity-appropriate hot_ratio floor (1.3 WARNING / 1.5 ABNORMAL)
        if global_spread_threshold is not None and self.peer_count >= _GLOBAL_SPREAD_MIN_PEERS:
            min_hot_ratio = (
                global_spread_min_hot_ratio
                if global_spread_min_hot_ratio is not None
                else (
                    _GLOBAL_SPREAD_ABNORMAL_MIN_HOT_RATIO
                    if global_spread_threshold >= 3.0
                    else _GLOBAL_SPREAD_MIN_HOT_RATIO
                )
            )
            if (
                self.p90_p10_ratio >= global_spread_threshold
                and self.p90_ratio >= _GLOBAL_SPREAD_MIN_P90_RATIO
                and self.hot_ratio >= min_hot_ratio
            ):
                return "global_spread"

        return None

    def is_skewed(
        self,
        *,
        ratio_threshold: float,
        mad_z_threshold: float,
        gap_threshold: float = 0.0,
        global_spread_threshold: Optional[float] = None,
        global_spread_min_hot_ratio: Optional[float] = None,
    ) -> bool:
        """Whether the peer distribution exhibits hot-outlier or gradual global skew."""
        return (
            self.skew_trigger(
                ratio_threshold=ratio_threshold,
                mad_z_threshold=mad_z_threshold,
                gap_threshold=gap_threshold,
                global_spread_threshold=global_spread_threshold,
                global_spread_min_hot_ratio=global_spread_min_hot_ratio,
            )
            is not None
        )


@dataclass
class SkewEvaluationResult:
    """Result of evaluating one skew dimension for a single cluster."""

    state: str
    applicable: bool
    hot_instance: str
    msg: str
    details: dict = field(default_factory=dict)


def _is_valid_number(val: object) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def compute_skew_stats(values_by_entity: Dict[str, float], *, eps: float = 1e-6) -> Optional[SkewStats]:
    """Compute robust skew statistics across peer entities.

    Returns ``None`` when fewer than 2 valid finite peer values are supplied.
    """
    valid: List[Tuple[str, float]] = [
        (entity, float(val)) for entity, val in values_by_entity.items() if _is_valid_number(val) and float(val) >= 0.0
    ]
    n = len(valid)
    if n < 2:
        return None

    # Deterministic tie-breaking by entity key when max values are equal
    hot_entity, max_val = max(valid, key=lambda pair: (pair[1], pair[0]))
    arr = np.array([v for _, v in valid], dtype=float)
    min_val = float(np.min(arr))

    if n == 2:
        baseline = min_val
        hot_ratio = max_val / max(baseline, eps)
        return SkewStats(
            peer_count=2,
            hot_entity=hot_entity,
            max_val=max_val,
            min_val=min_val,
            baseline=baseline,
            hot_ratio=hot_ratio,
            gap=max_val - baseline,
            mad=0.0,
            modified_z=None,
            p90_p10_ratio=hot_ratio,
            p90_ratio=hot_ratio,
        )

    med = float(np.median(arr))
    mad = float(np.median(np.abs(arr - med)))
    hot_ratio = max_val / max(med, eps)
    modified_z = (_MODIFIED_Z_SCALE * (max_val - med) / mad) if mad > 0.0 else None
    p90 = float(np.percentile(arr, 90))
    p10 = float(np.percentile(arr, 10))
    p90_p10_ratio = p90 / max(p10, eps)
    p90_ratio = p90 / max(med, eps)

    return SkewStats(
        peer_count=n,
        hot_entity=hot_entity,
        max_val=max_val,
        min_val=min_val,
        baseline=med,
        hot_ratio=hot_ratio,
        gap=max_val - med,
        mad=mad,
        modified_z=modified_z,
        p90_p10_ratio=p90_p10_ratio,
        p90_ratio=p90_ratio,
    )


def _extract_steady_values(
    series_map: SeriesMap,
    *,
    steady_window_seconds: int,
    now_ts: Optional[float] = None,
) -> Dict[str, float]:
    """Return steady-state median per entity over the last ``steady_window_seconds``."""
    if not series_map:
        return {}

    max_ts = now_ts
    if max_ts is None:
        all_ts = [
            float(pt[1])
            for pts in series_map.values()
            if pts
            for pt in pts
            if len(pt) >= 2 and _is_valid_number(pt[0]) and _is_valid_number(pt[1])
        ]
        if not all_ts:
            return {}
        max_ts = max(all_ts)

    cutoff = max_ts - steady_window_seconds
    result: Dict[str, float] = {}
    for entity, pts in series_map.items():
        if not pts:
            continue
        window_vals = [
            float(pt[0])
            for pt in pts
            if len(pt) >= 2 and _is_valid_number(pt[0]) and _is_valid_number(pt[1]) and float(pt[1]) >= cutoff
        ]
        if not window_vals:
            window_vals = [float(pt[0]) for pt in pts if len(pt) >= 1 and _is_valid_number(pt[0])]
        if window_vals:
            result[entity] = float(np.median(window_vals))
    return result


def _extract_ip_from_entity(entity: str) -> str:
    """Extract IP prefix from ``ip:port``, ``ip@mount``, or plain ``ip``."""
    base = entity.split("@", 1)[0]
    if ":" in base:
        return base.rsplit(":", 1)[0]
    return base


def _evaluate_data_level(
    *,
    level_label: str,
    used_bytes_by_entity: Dict[str, float],
    total_bytes_by_entity: Dict[str, float],
    config: RedisSkewCheckConfig,
    fallback_host_util_by_ip: Optional[Dict[str, float]] = None,
) -> Optional[SkewEvaluationResult]:
    used_gb = {entity: val / BYTES_PER_GB for entity, val in used_bytes_by_entity.items() if val >= 0}
    stats = compute_skew_stats(used_gb, eps=1e-3)
    if stats is None:
        return None

    hot_entity = stats.hot_entity
    hot_used_gb = stats.max_val
    baseline_gb = stats.baseline

    util_pct: Optional[float] = None
    hot_total = total_bytes_by_entity.get(hot_entity)
    if hot_total is not None and hot_total > 0:
        util_pct = (used_bytes_by_entity[hot_entity] / hot_total) * 100.0
    elif fallback_host_util_by_ip:
        ip = _extract_ip_from_entity(hot_entity)
        if ip in fallback_host_util_by_ip:
            util_pct = fallback_host_util_by_ip[ip]

    details = {
        "level": level_label,
        "peer_count": stats.peer_count,
        "hot_entity": hot_entity,
        "hot_used_gb": round(hot_used_gb, 3),
        "baseline_gb": round(baseline_gb, 3),
        "hot_ratio": round(stats.hot_ratio, 3),
        "gap_gb": round(stats.gap, 3),
        "p90_p10_ratio": round(stats.p90_p10_ratio, 3),
        "util_pct": round(util_pct, 2) if util_pct is not None else None,
    }

    # Materiality / headroom gate
    if util_pct is not None:
        if util_pct < config.data_gate_min_util_pct and hot_used_gb < config.data_gate_min_used_gb:
            return SkewEvaluationResult(
                state=ReportStateType.NORMAL.value,
                applicable=True,
                hot_instance="all",
                msg=(f"{level_label}容量水位较低（最大节点 {hot_entity} 占用 {hot_used_gb:.2f}GB，" f"使用率 {util_pct:.1f}%），无数据倾斜风险"),
                details=details,
            )
    else:
        if hot_used_gb < config.data_gate_min_used_gb:
            return SkewEvaluationResult(
                state=ReportStateType.NORMAL.value,
                applicable=True,
                hot_instance="all",
                msg=f"{level_label}数据量较小（最大节点 {hot_entity} 占用 {hot_used_gb:.2f}GB），无数据倾斜风险",
                details=details,
            )

    abnormal_trigger = stats.skew_trigger(
        ratio_threshold=config.data_abnormal_ratio,
        mad_z_threshold=config.mad_z_threshold,
        gap_threshold=config.data_abnormal_gap_gb,
        global_spread_threshold=config.global_spread_p90_p10_abnormal,
        global_spread_min_hot_ratio=_GLOBAL_SPREAD_ABNORMAL_MIN_HOT_RATIO,
    )
    warning_trigger = stats.skew_trigger(
        ratio_threshold=config.data_warning_ratio,
        mad_z_threshold=config.mad_z_threshold,
        gap_threshold=config.data_warning_gap_gb,
        global_spread_threshold=config.global_spread_p90_p10_warning,
        global_spread_min_hot_ratio=_GLOBAL_SPREAD_MIN_HOT_RATIO,
    )

    state = ReportStateType.NORMAL.value
    active_trigger: Optional[str] = None
    if util_pct is not None:
        if abnormal_trigger is not None and util_pct >= config.data_abnormal_util_pct:
            state = ReportStateType.ABNORMAL.value
            active_trigger = abnormal_trigger
        elif warning_trigger is not None and util_pct >= config.data_warning_util_pct:
            state = ReportStateType.WARNING.value
            active_trigger = warning_trigger
    else:
        if warning_trigger is not None and hot_used_gb >= config.data_gate_min_used_gb:
            state = ReportStateType.WARNING.value
            active_trigger = warning_trigger

    details["trigger"] = active_trigger
    ratio_text = _format_ratio(stats.hot_ratio)
    p90_p10_text = _format_ratio(stats.p90_p10_ratio)
    util_text = f"，使用率 {util_pct:.1f}%" if util_pct is not None else ""
    if state == ReportStateType.NORMAL.value:
        if warning_trigger is not None or abnormal_trigger is not None:
            normal_lead = f"{level_label}存在轻度分布不均但未达告警水位"
        else:
            normal_lead = f"{level_label}分布均衡"
        msg = (
            f"{normal_lead}（最大节点 {hot_entity} 占用 {hot_used_gb:.2f}GB，"
            f"中位 {baseline_gb:.2f}GB，比值 {ratio_text}{util_text}）"
        )
        return SkewEvaluationResult(
            state=state,
            applicable=True,
            hot_instance="all",
            msg=msg,
            details=details,
        )

    severity_cn = "严重数据倾斜" if state == ReportStateType.ABNORMAL.value else "数据倾斜预警"
    spread_text = f"，P90/P10 {p90_p10_text}" if active_trigger == "global_spread" else ""
    msg = (
        f"{level_label}{severity_cn}：热点节点 {hot_entity} 占用 {hot_used_gb:.2f}GB"
        f"（中位基线 {baseline_gb:.2f}GB，倾斜比 {ratio_text}，差值 {stats.gap:.2f}GB{spread_text}{util_text}）"
    )
    return SkewEvaluationResult(
        state=state,
        applicable=True,
        hot_instance=hot_entity,
        msg=msg,
        details=details,
    )


def evaluate_backend_data_skew(
    *,
    is_disk_cluster: bool,
    instance_used_bytes: SeriesMap,
    instance_total_bytes: SeriesMap,
    host_used_bytes: SeriesMap,
    host_total_bytes: SeriesMap,
    config: Optional[RedisSkewCheckConfig] = None,
    now_ts: Optional[float] = None,
) -> SkewEvaluationResult:
    """Evaluate backend master data skew across instance and host levels.

    Memory clusters check instance memory and host-aggregated memory.
    Disk clusters (TendisSSD / TendisPlus) check host filesystem ``df`` usage
    and instance-level RocksDB data size (falling back cleanly to host disk
    when RocksDB series are unavailable).
    """
    cfg = config or RedisSkewCheckConfig()

    host_used_steady = _extract_steady_values(
        host_used_bytes, steady_window_seconds=cfg.data_steady_window_seconds, now_ts=now_ts
    )
    host_total_steady = _extract_steady_values(
        host_total_bytes, steady_window_seconds=cfg.data_steady_window_seconds, now_ts=now_ts
    )
    inst_used_steady = _extract_steady_values(
        instance_used_bytes, steady_window_seconds=cfg.data_steady_window_seconds, now_ts=now_ts
    )
    inst_total_steady = _extract_steady_values(
        instance_total_bytes, steady_window_seconds=cfg.data_steady_window_seconds, now_ts=now_ts
    )

    # For disk clusters, map each host IP to its worst filesystem utilization so
    # instance-level RocksDB skew can still incorporate physical disk headroom.
    host_util_by_ip: Dict[str, float] = {}
    if is_disk_cluster:
        for host_key, used_val in host_used_steady.items():
            total_val = host_total_steady.get(host_key)
            if total_val and total_val > 0:
                ip = _extract_ip_from_entity(host_key)
                pct = (used_val / total_val) * 100.0
                if ip not in host_util_by_ip or pct > host_util_by_ip[ip]:
                    host_util_by_ip[ip] = pct

    level_results: List[SkewEvaluationResult] = []
    inst_label = "实例级RocksDB" if is_disk_cluster else "实例级内存"
    host_label = "主机级磁盘" if is_disk_cluster else "主机级内存"

    inst_res = _evaluate_data_level(
        level_label=inst_label,
        used_bytes_by_entity=inst_used_steady,
        total_bytes_by_entity=inst_total_steady,
        config=cfg,
        fallback_host_util_by_ip=host_util_by_ip if is_disk_cluster else None,
    )
    if inst_res is not None:
        level_results.append(inst_res)

    host_res = _evaluate_data_level(
        level_label=host_label,
        used_bytes_by_entity=host_used_steady,
        total_bytes_by_entity=host_total_steady,
        config=cfg,
    )
    if host_res is not None:
        level_results.append(host_res)

    if not level_results:
        return SkewEvaluationResult(
            state=ReportStateType.NORMAL.value,
            applicable=False,
            hot_instance="all",
            msg="有效后端主分片或主机数不足 2 个，跳过数据倾斜检查",
            details={},
        )

    # Pick worst severity; on tie prefer higher hot_ratio
    worst = max(
        level_results,
        key=lambda r: (_SEVERITY_RANK[r.state], r.details.get("hot_ratio", 0.0)),
    )
    other_alerts = [r for r in level_results if r is not worst and r.state != ReportStateType.NORMAL.value]
    msg = worst.msg
    if other_alerts:
        msg = f"{worst.msg}；同时 {other_alerts[0].msg}"

    return SkewEvaluationResult(
        state=worst.state,
        applicable=True,
        hot_instance=worst.hot_instance,
        msg=msg,
        details={
            "primary": worst.details,
            "levels": [r.details for r in level_results],
        },
    )


def _bucketize_series(series_map: Optional[SeriesMap], step_seconds: int) -> Dict[int, Dict[str, float]]:
    """Align raw ``{entity: [[val, ts], ...]}`` series onto ``step_seconds`` time buckets."""
    if not series_map:
        return {}
    raw_buckets: Dict[int, Dict[str, List[float]]] = defaultdict(lambda: defaultdict(list))
    for entity, pts in series_map.items():
        if not pts:
            continue
        for pt in pts:
            if len(pt) < 2 or not _is_valid_number(pt[0]) or not _is_valid_number(pt[1]):
                continue
            val = float(pt[0])
            if val < 0.0:
                continue
            bucket_ts = int(float(pt[1]) // step_seconds) * step_seconds
            raw_buckets[bucket_ts][entity].append(val)

    aligned: Dict[int, Dict[str, float]] = {}
    for bucket_ts, entity_vals in raw_buckets.items():
        aligned[bucket_ts] = {entity: float(np.mean(vals)) for entity, vals in entity_vals.items()}
    return aligned


@dataclass
class _MetricBucketAccumulator:
    name: str
    label: str
    unit: str
    skewed_buckets: int = 0
    hot_outlier_buckets: int = 0
    severe_buckets: int = 0
    severe_hot_outlier_buckets: int = 0
    hot_entity_counts: Counter = field(default_factory=Counter)
    hot_vals: List[float] = field(default_factory=list)
    baselines: List[float] = field(default_factory=list)
    ratios: List[float] = field(default_factory=list)
    p90_p10_ratios: List[float] = field(default_factory=list)
    severe_hot_entity_counts: Counter = field(default_factory=Counter)
    severe_hot_vals: List[float] = field(default_factory=list)
    severe_baselines: List[float] = field(default_factory=list)
    severe_ratios: List[float] = field(default_factory=list)
    severe_p90_p10_ratios: List[float] = field(default_factory=list)

    def record_skewed(
        self,
        stats: SkewStats,
        *,
        is_severe: bool,
        trigger: str = "hot_outlier",
        severe_trigger: Optional[str] = None,
    ) -> None:
        self.skewed_buckets += 1
        if trigger == "hot_outlier":
            self.hot_outlier_buckets += 1
        self.hot_entity_counts[stats.hot_entity] += 1
        self.hot_vals.append(stats.max_val)
        self.baselines.append(stats.baseline)
        self.ratios.append(stats.hot_ratio)
        self.p90_p10_ratios.append(stats.p90_p10_ratio)
        if is_severe:
            self.severe_buckets += 1
            if (severe_trigger or trigger) == "hot_outlier":
                self.severe_hot_outlier_buckets += 1
            self.severe_hot_entity_counts[stats.hot_entity] += 1
            self.severe_hot_vals.append(stats.max_val)
            self.severe_baselines.append(stats.baseline)
            self.severe_ratios.append(stats.hot_ratio)
            self.severe_p90_p10_ratios.append(stats.p90_p10_ratio)


def _format_metric_value(val: float, unit: str) -> str:
    if unit == "%":
        return f"{val:.1f}%"
    if unit == "us":
        return f"{val:.0f}us"
    return f"{val:.0f}{unit}" if unit else f"{val:.0f}"


def _finalize_bucketed_load_result(
    *,
    domain_label: str,
    accumulators: List[_MetricBucketAccumulator],
    active_buckets: int,
    step_seconds: int,
    min_skewed_buckets: int,
    warning_bucket_ratio: float,
    abnormal_bucket_ratio: float,
    has_peer_data: bool,
    not_applicable_msg: str,
) -> SkewEvaluationResult:
    if not has_peer_data:
        return SkewEvaluationResult(
            state=ReportStateType.NORMAL.value,
            applicable=False,
            hot_instance="all",
            msg=not_applicable_msg,
            details={"active_buckets": 0},
        )

    if active_buckets == 0:
        return SkewEvaluationResult(
            state=ReportStateType.NORMAL.value,
            applicable=True,
            hot_instance="all",
            msg=f"24h 内{domain_label}处于低负载状态，无负载倾斜",
            details={"active_buckets": 0},
        )

    findings: List[Tuple[str, float, str, str, dict]] = []
    for acc in accumulators:
        skewed_ratio = acc.skewed_buckets / active_buckets
        severe_ratio = acc.severe_buckets / active_buckets

        if acc.severe_buckets >= min_skewed_buckets and severe_ratio >= abnormal_bucket_ratio:
            state = ReportStateType.ABNORMAL.value
            hot_entity = acc.severe_hot_entity_counts.most_common(1)[0][0]
            med_val = float(np.median(acc.severe_hot_vals))
            med_base = float(np.median(acc.severe_baselines))
            med_ratio = float(np.median(acc.severe_ratios))
            med_p90_p10 = float(np.median(acc.severe_p90_p10_ratios))
            sustained_buckets = acc.severe_buckets
            sustained_share = severe_ratio
            driven_by_global_spread = (
                acc.severe_hot_outlier_buckets < min_skewed_buckets
                or (acc.severe_hot_outlier_buckets / active_buckets) < abnormal_bucket_ratio
            )
        elif acc.skewed_buckets >= min_skewed_buckets and skewed_ratio >= warning_bucket_ratio:
            state = ReportStateType.WARNING.value
            hot_entity = acc.hot_entity_counts.most_common(1)[0][0]
            med_val = float(np.median(acc.hot_vals))
            med_base = float(np.median(acc.baselines))
            med_ratio = float(np.median(acc.ratios))
            med_p90_p10 = float(np.median(acc.p90_p10_ratios))
            sustained_buckets = acc.skewed_buckets
            sustained_share = skewed_ratio
            driven_by_global_spread = (
                acc.hot_outlier_buckets < min_skewed_buckets
                or (acc.hot_outlier_buckets / active_buckets) < warning_bucket_ratio
            )
        else:
            continue

        sustained_minutes = max(1, (sustained_buckets * step_seconds) // 60)
        severity_cn = "严重倾斜" if state == ReportStateType.ABNORMAL.value else "倾斜预警"
        spread_text = f"，P90/P10 {_format_ratio(med_p90_p10)}" if driven_by_global_spread else ""
        msg_part = (
            f"{acc.label}{severity_cn}：热点节点 {hot_entity} 典型值 {_format_metric_value(med_val, acc.unit)}"
            f"（中位基线 {_format_metric_value(med_base, acc.unit)}，倾斜比 {_format_ratio(med_ratio)}{spread_text}，"
            f"持续 {sustained_minutes} 分钟 / 占活跃时段 {sustained_share * 100:.1f}%）"
        )
        detail = {
            "metric": acc.name,
            "state": state,
            "hot_entity": hot_entity,
            "median_hot_value": round(med_val, 2),
            "median_baseline": round(med_base, 2),
            "median_ratio": round(med_ratio, 3),
            "median_p90_p10_ratio": round(med_p90_p10, 3),
            "trigger": "global_spread" if driven_by_global_spread else "hot_outlier",
            "skewed_buckets": sustained_buckets,
            "active_buckets": active_buckets,
            "skewed_bucket_ratio": round(sustained_share, 4),
            "sustained_minutes": sustained_minutes,
        }
        findings.append((state, sustained_share, hot_entity, msg_part, detail))

    if not findings:
        return SkewEvaluationResult(
            state=ReportStateType.NORMAL.value,
            applicable=True,
            hot_instance="all",
            msg=f"{domain_label}负载分布均衡（24h 活跃时间片 {active_buckets} 个，未触发持续倾斜）",
            details={"active_buckets": active_buckets},
        )

    findings.sort(key=lambda item: (_SEVERITY_RANK[item[0]], item[1]), reverse=True)
    worst_state, _, worst_entity, primary_msg, primary_detail = findings[0]
    if len(findings) > 1:
        extra = "；".join(item[3] for item in findings[1:3])
        full_msg = f"{primary_msg}；另见 {extra}"
    else:
        full_msg = primary_msg

    return SkewEvaluationResult(
        state=worst_state,
        applicable=True,
        hot_instance=worst_entity,
        msg=full_msg,
        details={
            "active_buckets": active_buckets,
            "primary": primary_detail,
            "findings": [item[4] for item in findings],
        },
    )


def evaluate_backend_load_skew(
    *,
    qps: SeriesMap,
    instance_cpu: SeriesMap,
    host_cpu: SeriesMap,
    host_latency: SeriesMap,
    host_qps: Optional[SeriesMap] = None,
    config: Optional[RedisSkewCheckConfig] = None,
) -> SkewEvaluationResult:
    """Evaluate backend master load skew over 24h time buckets.

    Checks QPS (instance & optional host-aggregated), single-core ``instance_cpu_usage``,
    host ``cpu_usage``, and ``host_latency``. Slave instances are never evaluated.
    """
    cfg = config or RedisSkewCheckConfig()
    step = cfg.query_step_seconds

    qps_b = _bucketize_series(qps, step)
    host_qps_b = _bucketize_series(host_qps, step)
    inst_cpu_b = _bucketize_series(instance_cpu, step)
    host_cpu_b = _bucketize_series(host_cpu, step)
    latency_b = _bucketize_series(host_latency, step)

    all_buckets = sorted(set(qps_b) | set(host_qps_b) | set(inst_cpu_b) | set(host_cpu_b) | set(latency_b))

    # Determine if any metric actually has >= 2 peers with valid datapoints in at least one bucket
    has_peer_data = any(
        len(bucket) >= 2
        for bucket_map in (qps_b, host_qps_b, inst_cpu_b, host_cpu_b, latency_b)
        for bucket in bucket_map.values()
    )
    if not has_peer_data or not all_buckets:
        return SkewEvaluationResult(
            state=ReportStateType.NORMAL.value,
            applicable=False,
            hot_instance="all",
            msg="有效后端主分片或主机数不足 2 个，跳过后端负载倾斜检查",
            details={"active_buckets": 0},
        )

    acc_inst_cpu = _MetricBucketAccumulator("instance_cpu_usage", "实例单核CPU", "%")
    acc_host_cpu = _MetricBucketAccumulator("host_cpu_usage", "主机CPU", "%")
    acc_qps = _MetricBucketAccumulator("qps", "分片QPS", "")
    acc_host_qps = _MetricBucketAccumulator("host_qps", "主机QPS", "")
    acc_latency = _MetricBucketAccumulator("host_latency", "实例延迟", "us")

    active_buckets = 0
    for ts in all_buckets:
        b_qps = qps_b.get(ts, {})
        b_host_qps = host_qps_b.get(ts, {})
        b_inst_cpu = inst_cpu_b.get(ts, {})
        b_host_cpu = host_cpu_b.get(ts, {})
        b_latency = latency_b.get(ts, {})

        max_inst_cpu = max(b_inst_cpu.values(), default=0.0)
        max_host_cpu = max(b_host_cpu.values(), default=0.0)
        max_qps = max(max(b_qps.values(), default=0.0), max(b_host_qps.values(), default=0.0))
        max_latency = max(b_latency.values(), default=0.0)

        # Idle bucket noise floor
        if (
            max_inst_cpu < cfg.backend_load_idle_instance_cpu_pct
            and max_host_cpu < cfg.backend_load_idle_host_cpu_pct
            and max_qps < cfg.backend_load_idle_qps
        ):
            continue

        active_buckets += 1
        bucket_high_pressure = (
            max_inst_cpu >= cfg.backend_load_abnormal_instance_cpu_pct
            or max_host_cpu >= cfg.backend_load_abnormal_host_cpu_pct
            or max_latency >= cfg.backend_load_abnormal_latency_us
        )

        # 1. Single-core instance CPU
        stats = compute_skew_stats(b_inst_cpu, eps=1.0)
        if stats is not None and stats.max_val >= cfg.backend_load_instance_cpu_min_pct:
            trigger = stats.skew_trigger(
                ratio_threshold=cfg.backend_load_instance_cpu_ratio,
                mad_z_threshold=cfg.mad_z_threshold,
                gap_threshold=cfg.backend_load_instance_cpu_gap_pct,
                global_spread_threshold=cfg.global_spread_p90_p10_warning,
                global_spread_min_hot_ratio=_GLOBAL_SPREAD_MIN_HOT_RATIO,
            )
            if trigger is not None:
                severe_trigger = (
                    stats.skew_trigger(
                        ratio_threshold=cfg.backend_load_abnormal_ratio,
                        mad_z_threshold=cfg.mad_z_threshold,
                        gap_threshold=cfg.backend_load_instance_cpu_gap_pct,
                        global_spread_threshold=cfg.global_spread_p90_p10_abnormal,
                        global_spread_min_hot_ratio=_GLOBAL_SPREAD_ABNORMAL_MIN_HOT_RATIO,
                    )
                    if stats.max_val >= cfg.backend_load_abnormal_instance_cpu_pct
                    else None
                )
                acc_inst_cpu.record_skewed(
                    stats,
                    is_severe=severe_trigger is not None,
                    trigger=trigger,
                    severe_trigger=severe_trigger,
                )

        # 2. Host multi-core CPU
        stats = compute_skew_stats(b_host_cpu, eps=1.0)
        if stats is not None and stats.max_val >= cfg.backend_load_host_cpu_min_pct:
            trigger = stats.skew_trigger(
                ratio_threshold=cfg.backend_load_host_cpu_ratio,
                mad_z_threshold=cfg.mad_z_threshold,
                gap_threshold=cfg.backend_load_host_cpu_gap_pct,
                global_spread_threshold=cfg.global_spread_p90_p10_warning,
                global_spread_min_hot_ratio=_GLOBAL_SPREAD_MIN_HOT_RATIO,
            )
            if trigger is not None:
                severe_trigger = (
                    stats.skew_trigger(
                        ratio_threshold=cfg.backend_load_abnormal_ratio,
                        mad_z_threshold=cfg.mad_z_threshold,
                        gap_threshold=cfg.backend_load_host_cpu_gap_pct,
                        global_spread_threshold=cfg.global_spread_p90_p10_abnormal,
                        global_spread_min_hot_ratio=_GLOBAL_SPREAD_ABNORMAL_MIN_HOT_RATIO,
                    )
                    if stats.max_val >= cfg.backend_load_abnormal_host_cpu_pct
                    else None
                )
                acc_host_cpu.record_skewed(
                    stats,
                    is_severe=severe_trigger is not None,
                    trigger=trigger,
                    severe_trigger=severe_trigger,
                )

        # 3. Instance QPS
        stats = compute_skew_stats(b_qps, eps=1.0)
        if stats is not None:
            trigger = stats.skew_trigger(
                ratio_threshold=cfg.backend_load_qps_ratio,
                mad_z_threshold=cfg.mad_z_threshold,
                gap_threshold=cfg.backend_load_qps_gap,
                global_spread_threshold=cfg.global_spread_p90_p10_warning,
                global_spread_min_hot_ratio=_GLOBAL_SPREAD_MIN_HOT_RATIO,
            )
            if trigger is not None:
                severe_trigger = (
                    stats.skew_trigger(
                        ratio_threshold=cfg.backend_load_abnormal_ratio,
                        mad_z_threshold=cfg.mad_z_threshold,
                        gap_threshold=cfg.backend_load_qps_gap,
                        global_spread_threshold=cfg.global_spread_p90_p10_abnormal,
                        global_spread_min_hot_ratio=_GLOBAL_SPREAD_ABNORMAL_MIN_HOT_RATIO,
                    )
                    if bucket_high_pressure
                    else None
                )
                acc_qps.record_skewed(
                    stats,
                    is_severe=severe_trigger is not None,
                    trigger=trigger,
                    severe_trigger=severe_trigger,
                )

        # 4. Host-aggregated QPS (optional, when >= 2 hosts)
        stats = compute_skew_stats(b_host_qps, eps=1.0)
        if stats is not None:
            trigger = stats.skew_trigger(
                ratio_threshold=cfg.backend_load_qps_ratio,
                mad_z_threshold=cfg.mad_z_threshold,
                gap_threshold=cfg.backend_load_qps_gap,
                global_spread_threshold=cfg.global_spread_p90_p10_warning,
                global_spread_min_hot_ratio=_GLOBAL_SPREAD_MIN_HOT_RATIO,
            )
            if trigger is not None:
                severe_trigger = (
                    stats.skew_trigger(
                        ratio_threshold=cfg.backend_load_abnormal_ratio,
                        mad_z_threshold=cfg.mad_z_threshold,
                        gap_threshold=cfg.backend_load_qps_gap,
                        global_spread_threshold=cfg.global_spread_p90_p10_abnormal,
                        global_spread_min_hot_ratio=_GLOBAL_SPREAD_ABNORMAL_MIN_HOT_RATIO,
                    )
                    if bucket_high_pressure
                    else None
                )
                acc_host_qps.record_skewed(
                    stats,
                    is_severe=severe_trigger is not None,
                    trigger=trigger,
                    severe_trigger=severe_trigger,
                )

        # 5. Host latency (us)
        stats = compute_skew_stats(b_latency, eps=1.0)
        if stats is not None and stats.max_val > cfg.backend_load_latency_min_us:
            trigger = stats.skew_trigger(
                ratio_threshold=cfg.backend_load_latency_ratio,
                mad_z_threshold=cfg.mad_z_threshold,
                gap_threshold=0.0,
                global_spread_threshold=cfg.global_spread_p90_p10_warning,
                global_spread_min_hot_ratio=_GLOBAL_SPREAD_MIN_HOT_RATIO,
            )
            if trigger is not None:
                severe_trigger = (
                    stats.skew_trigger(
                        ratio_threshold=cfg.backend_load_abnormal_ratio,
                        mad_z_threshold=cfg.mad_z_threshold,
                        gap_threshold=0.0,
                        global_spread_threshold=cfg.global_spread_p90_p10_abnormal,
                        global_spread_min_hot_ratio=_GLOBAL_SPREAD_ABNORMAL_MIN_HOT_RATIO,
                    )
                    if stats.max_val >= cfg.backend_load_abnormal_latency_us
                    else None
                )
                acc_latency.record_skewed(
                    stats,
                    is_severe=severe_trigger is not None,
                    trigger=trigger,
                    severe_trigger=severe_trigger,
                )

    return _finalize_bucketed_load_result(
        domain_label="后端主分片",
        accumulators=[acc_inst_cpu, acc_host_cpu, acc_qps, acc_host_qps, acc_latency],
        active_buckets=active_buckets,
        step_seconds=step,
        min_skewed_buckets=cfg.backend_load_min_skewed_buckets,
        warning_bucket_ratio=cfg.backend_load_warning_bucket_ratio,
        abnormal_bucket_ratio=cfg.backend_load_abnormal_bucket_ratio,
        has_peer_data=has_peer_data,
        not_applicable_msg="有效后端主分片或主机数不足 2 个，跳过后端负载倾斜检查",
    )


def evaluate_proxy_load_skew(
    *,
    connections: SeriesMap,
    qps: SeriesMap,
    host_cpu: SeriesMap,
    host_latency: SeriesMap,
    instance_cpu: Optional[SeriesMap] = None,
    config: Optional[RedisSkewCheckConfig] = None,
) -> SkewEvaluationResult:
    """Evaluate proxy load skew over 24h time buckets across >= 2 proxies.

    ``instance_cpu`` is provided for Twemproxy clusters and omitted / empty for Predixy clusters.
    """
    cfg = config or RedisSkewCheckConfig()
    step = cfg.query_step_seconds

    conn_b = _bucketize_series(connections, step)
    qps_b = _bucketize_series(qps, step)
    host_cpu_b = _bucketize_series(host_cpu, step)
    inst_cpu_b = _bucketize_series(instance_cpu, step)
    latency_b = _bucketize_series(host_latency, step)

    all_buckets = sorted(set(conn_b) | set(qps_b) | set(host_cpu_b) | set(inst_cpu_b) | set(latency_b))

    has_peer_data = any(
        len(bucket) >= 2
        for bucket_map in (conn_b, qps_b, host_cpu_b, inst_cpu_b, latency_b)
        for bucket in bucket_map.values()
    )
    if not has_peer_data or not all_buckets:
        return SkewEvaluationResult(
            state=ReportStateType.NORMAL.value,
            applicable=False,
            hot_instance="all",
            msg="有效 Proxy 数量不足 2 个，跳过 Proxy 负载倾斜检查",
            details={"active_buckets": 0},
        )

    acc_conn = _MetricBucketAccumulator("connections", "Proxy连接数", "")
    acc_qps = _MetricBucketAccumulator("qps", "Proxy QPS", "")
    acc_inst_cpu = _MetricBucketAccumulator("instance_cpu_usage", "Proxy进程CPU", "%")
    acc_host_cpu = _MetricBucketAccumulator("host_cpu_usage", "Proxy主机CPU", "%")
    acc_latency = _MetricBucketAccumulator("host_latency", "Proxy延迟", "us")

    active_buckets = 0
    for ts in all_buckets:
        b_conn = conn_b.get(ts, {})
        b_qps = qps_b.get(ts, {})
        b_host_cpu = host_cpu_b.get(ts, {})
        b_inst_cpu = inst_cpu_b.get(ts, {})
        b_latency = latency_b.get(ts, {})

        max_cpu = max(max(b_host_cpu.values(), default=0.0), max(b_inst_cpu.values(), default=0.0))
        max_qps = max(b_qps.values(), default=0.0)
        max_conn = max(b_conn.values(), default=0.0)
        max_latency = max(b_latency.values(), default=0.0)

        if (
            max_cpu < cfg.proxy_load_idle_cpu_pct
            and max_qps < cfg.proxy_load_idle_qps
            and max_conn < cfg.proxy_load_idle_connections
        ):
            continue

        active_buckets += 1
        bucket_high_pressure = (
            max_cpu >= cfg.proxy_load_abnormal_cpu_pct or max_latency >= cfg.proxy_load_abnormal_latency_us
        )

        # 1. Connections
        stats = compute_skew_stats(b_conn, eps=1.0)
        if stats is not None:
            trigger = stats.skew_trigger(
                ratio_threshold=cfg.proxy_load_connections_ratio,
                mad_z_threshold=cfg.mad_z_threshold,
                gap_threshold=cfg.proxy_load_connections_gap,
                global_spread_threshold=cfg.global_spread_p90_p10_warning,
                global_spread_min_hot_ratio=_GLOBAL_SPREAD_MIN_HOT_RATIO,
            )
            if trigger is not None:
                severe_trigger = (
                    stats.skew_trigger(
                        ratio_threshold=cfg.proxy_load_abnormal_ratio,
                        mad_z_threshold=cfg.mad_z_threshold,
                        gap_threshold=cfg.proxy_load_connections_gap,
                        global_spread_threshold=cfg.global_spread_p90_p10_abnormal,
                        global_spread_min_hot_ratio=_GLOBAL_SPREAD_ABNORMAL_MIN_HOT_RATIO,
                    )
                    if bucket_high_pressure
                    else None
                )
                acc_conn.record_skewed(
                    stats,
                    is_severe=severe_trigger is not None,
                    trigger=trigger,
                    severe_trigger=severe_trigger,
                )

        # 2. QPS
        stats = compute_skew_stats(b_qps, eps=1.0)
        if stats is not None:
            trigger = stats.skew_trigger(
                ratio_threshold=cfg.proxy_load_qps_ratio,
                mad_z_threshold=cfg.mad_z_threshold,
                gap_threshold=cfg.proxy_load_qps_gap,
                global_spread_threshold=cfg.global_spread_p90_p10_warning,
                global_spread_min_hot_ratio=_GLOBAL_SPREAD_MIN_HOT_RATIO,
            )
            if trigger is not None:
                severe_trigger = (
                    stats.skew_trigger(
                        ratio_threshold=cfg.proxy_load_abnormal_ratio,
                        mad_z_threshold=cfg.mad_z_threshold,
                        gap_threshold=cfg.proxy_load_qps_gap,
                        global_spread_threshold=cfg.global_spread_p90_p10_abnormal,
                        global_spread_min_hot_ratio=_GLOBAL_SPREAD_ABNORMAL_MIN_HOT_RATIO,
                    )
                    if bucket_high_pressure
                    else None
                )
                acc_qps.record_skewed(
                    stats,
                    is_severe=severe_trigger is not None,
                    trigger=trigger,
                    severe_trigger=severe_trigger,
                )

        # 3. Twemproxy process CPU (when present)
        stats = compute_skew_stats(b_inst_cpu, eps=1.0)
        if stats is not None and stats.max_val >= cfg.proxy_load_cpu_min_pct:
            trigger = stats.skew_trigger(
                ratio_threshold=cfg.proxy_load_cpu_ratio,
                mad_z_threshold=cfg.mad_z_threshold,
                gap_threshold=cfg.proxy_load_cpu_gap_pct,
                global_spread_threshold=cfg.global_spread_p90_p10_warning,
                global_spread_min_hot_ratio=_GLOBAL_SPREAD_MIN_HOT_RATIO,
            )
            if trigger is not None:
                severe_trigger = (
                    stats.skew_trigger(
                        ratio_threshold=cfg.proxy_load_abnormal_ratio,
                        mad_z_threshold=cfg.mad_z_threshold,
                        gap_threshold=cfg.proxy_load_cpu_gap_pct,
                        global_spread_threshold=cfg.global_spread_p90_p10_abnormal,
                        global_spread_min_hot_ratio=_GLOBAL_SPREAD_ABNORMAL_MIN_HOT_RATIO,
                    )
                    if stats.max_val >= cfg.proxy_load_abnormal_cpu_pct
                    else None
                )
                acc_inst_cpu.record_skewed(
                    stats,
                    is_severe=severe_trigger is not None,
                    trigger=trigger,
                    severe_trigger=severe_trigger,
                )

        # 4. Proxy host CPU
        stats = compute_skew_stats(b_host_cpu, eps=1.0)
        if stats is not None and stats.max_val >= cfg.proxy_load_cpu_min_pct:
            trigger = stats.skew_trigger(
                ratio_threshold=cfg.proxy_load_cpu_ratio,
                mad_z_threshold=cfg.mad_z_threshold,
                gap_threshold=cfg.proxy_load_cpu_gap_pct,
                global_spread_threshold=cfg.global_spread_p90_p10_warning,
                global_spread_min_hot_ratio=_GLOBAL_SPREAD_MIN_HOT_RATIO,
            )
            if trigger is not None:
                severe_trigger = (
                    stats.skew_trigger(
                        ratio_threshold=cfg.proxy_load_abnormal_ratio,
                        mad_z_threshold=cfg.mad_z_threshold,
                        gap_threshold=cfg.proxy_load_cpu_gap_pct,
                        global_spread_threshold=cfg.global_spread_p90_p10_abnormal,
                        global_spread_min_hot_ratio=_GLOBAL_SPREAD_ABNORMAL_MIN_HOT_RATIO,
                    )
                    if stats.max_val >= cfg.proxy_load_abnormal_cpu_pct
                    else None
                )
                acc_host_cpu.record_skewed(
                    stats,
                    is_severe=severe_trigger is not None,
                    trigger=trigger,
                    severe_trigger=severe_trigger,
                )

        # 5. Proxy latency (us)
        stats = compute_skew_stats(b_latency, eps=1.0)
        if stats is not None and stats.max_val > cfg.proxy_load_latency_min_us:
            trigger = stats.skew_trigger(
                ratio_threshold=cfg.proxy_load_latency_ratio,
                mad_z_threshold=cfg.mad_z_threshold,
                gap_threshold=0.0,
                global_spread_threshold=cfg.global_spread_p90_p10_warning,
                global_spread_min_hot_ratio=_GLOBAL_SPREAD_MIN_HOT_RATIO,
            )
            if trigger is not None:
                severe_trigger = (
                    stats.skew_trigger(
                        ratio_threshold=cfg.proxy_load_abnormal_ratio,
                        mad_z_threshold=cfg.mad_z_threshold,
                        gap_threshold=0.0,
                        global_spread_threshold=cfg.global_spread_p90_p10_abnormal,
                        global_spread_min_hot_ratio=_GLOBAL_SPREAD_ABNORMAL_MIN_HOT_RATIO,
                    )
                    if stats.max_val >= cfg.proxy_load_abnormal_latency_us
                    else None
                )
                acc_latency.record_skewed(
                    stats,
                    is_severe=severe_trigger is not None,
                    trigger=trigger,
                    severe_trigger=severe_trigger,
                )

    return _finalize_bucketed_load_result(
        domain_label="Proxy",
        accumulators=[acc_conn, acc_qps, acc_inst_cpu, acc_host_cpu, acc_latency],
        active_buckets=active_buckets,
        step_seconds=step,
        min_skewed_buckets=cfg.proxy_load_min_skewed_buckets,
        warning_bucket_ratio=cfg.proxy_load_warning_bucket_ratio,
        abnormal_bucket_ratio=cfg.proxy_load_abnormal_bucket_ratio,
        has_peer_data=has_peer_data,
        not_applicable_msg="有效 Proxy 数量不足 2 个，跳过 Proxy 负载倾斜检查",
    )
