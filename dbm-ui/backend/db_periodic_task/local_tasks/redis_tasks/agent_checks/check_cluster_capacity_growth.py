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
from collections import defaultdict
from dataclasses import replace
from typing import Iterable, Optional

from django.utils import timezone

from backend.components import DBConfigApi
from backend.components.dbconfig.constants import LevelName
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.db_monitor.constants import AlertLevelEnum, PolicyGlobalCode
from backend.db_monitor.handlers import get_policy_threshold
from backend.db_periodic_task.local_tasks.redis_tasks.agent_checks.config import (
    SKIP_REPORT_MSG_PREFIX,
    ClusterCapacityGrowthCheckConfig,
)
from backend.db_periodic_task.local_tasks.redis_tasks.agent_checks.redis_adapter import RedisAgentCheckTask
from backend.db_report.enums import ReportStateType
from backend.db_report.enums.redis_sub_type import RedisCheckSubType
from backend.db_report.repo.task_record_repo import get_report_day_from_time
from backend.dbm_aiagent.agent.constants import DBMAgentCode
from backend.dbm_aiagent.tasks.invoker import AgentRequest
from backend.dbm_aiagent.tasks.registry import ai_task
from backend.flow.consts import ConfigTypeEnum
from backend.flow.utils.redis.redis_report_utils import RedisReportWriter

logger = logging.getLogger("celery")

MAXMEMORY_POLICY_CONF_NAME = "maxmemory-policy"
MAXMEMORY_POLICY_NOEVICTION = "noeviction"
MAXMEMORY_POLICY_BATCH_SIZE = 20
DEFAULT_CAPACITY_THRESHOLD_PCT = 90.0
_UPWARD_THRESHOLD_METHODS = {"gte", "gt"}

# One code per alarm template. Shared codes would let a biz override of one
# architecture apply to the others, because parent/biz fallback ignores cluster_type.
CAPACITY_FATAL_POLICY_BY_CLUSTER_TYPE = {
    ClusterType.RedisInstance.value: PolicyGlobalCode.REDIS_SHARD_MEM_USAGE_INSTANCE.value,
    ClusterType.TendisTwemproxyRedisInstance.value: PolicyGlobalCode.REDIS_SHARD_MEM_USAGE_TWEMPROXY.value,
    ClusterType.TendisPredixyRedisCluster.value: PolicyGlobalCode.REDIS_SHARD_MEM_USAGE_PREDIXY.value,
    ClusterType.TwemproxyTendisSSDInstance.value: PolicyGlobalCode.REDIS_DISK_USAGE_SSD.value,
    ClusterType.TendisPredixyTendisplusCluster.value: PolicyGlobalCode.REDIS_DISK_USAGE_TENDISPLUS.value,
}


def _normalize_policy(raw) -> str:
    return str(raw or "").strip().lower()


def _batch_query_maxmemory_policies(clusters: Iterable) -> dict[str, str]:
    """Batch-fetch cluster-level maxmemory-policy, grouped by type+version.

    Response shape (db-config ``BatchGetConfigItemResp``)::

        content: { <level_value>: { <conf_name>: <conf_value>, ... }, ... }

    For cluster-level queries, ``level_value`` is the immute domain. The API does
    not inherit upper levels; missing domains yield an empty policy. Each call is
    capped at ``MAXMEMORY_POLICY_BATCH_SIZE`` domains. Any batch API failure
    raises so the producer can abort.
    """
    clusters = [cluster for cluster in clusters if cluster is not None]
    if not clusters:
        return {}

    groups: dict[tuple[str, str], list] = defaultdict(list)
    for cluster in clusters:
        groups[(cluster.cluster_type, cluster.major_version)].append(cluster)

    policies: dict[str, str] = {}
    for (cluster_type, major_version), group in groups.items():
        for offset in range(0, len(group), MAXMEMORY_POLICY_BATCH_SIZE):
            chunk = group[offset : offset + MAXMEMORY_POLICY_BATCH_SIZE]
            domains = [cluster.immute_domain for cluster in chunk]
            data = DBConfigApi.batch_get_conf_item(
                params={
                    "conf_file": major_version,
                    "conf_name": MAXMEMORY_POLICY_CONF_NAME,
                    "conf_type": ConfigTypeEnum.DBConf,
                    "level_name": LevelName.CLUSTER,
                    "level_values": domains,
                    "namespace": cluster_type,
                }
            )
            content = (data or {}).get("content") or {}
            for cluster in chunk:
                domain = cluster.immute_domain
                row = content.get(domain) if isinstance(content, dict) else None
                if isinstance(row, dict):
                    policies[domain] = _normalize_policy(row.get(MAXMEMORY_POLICY_CONF_NAME))
                else:
                    policies[domain] = ""
    return policies


def _eviction_skip_reason(policy: str) -> str:
    """Return a skip reason when eviction is enabled; empty string means keep for produce."""
    if not policy or policy == MAXMEMORY_POLICY_NOEVICTION:
        return ""
    return f"maxmemory-policy={policy} enables eviction"


def _write_eviction_skip_report(cluster, subtype, reason: str) -> None:
    report_day = get_report_day_from_time(timezone.now())
    RedisReportWriter().write_redis_report(
        cluster_id=cluster.id,
        subtype=subtype.value,
        cluster=cluster.immute_domain,
        cluster_type=cluster.cluster_type,
        bk_biz_id=cluster.bk_biz_id,
        bk_cloud_id=cluster.bk_cloud_id,
        report_day=report_day,
        creator="",
        state=ReportStateType.NORMAL.value,
        msg=f"{SKIP_REPORT_MSG_PREFIX} {reason}",
        shard="all",
        instance="all",
    )


def filter_produce_candidates(items: list[dict], subtype=RedisCheckSubType.ClusterCapacityGrowthRisk) -> list[dict]:
    """Producer-side prune: drop eviction-enabled clusters and write NORMAL skip reports.

    Call this before ``task.submit(items)``. Dispatch itself does not select items.
    A batch dbconfig query failure raises: the producer must hold its cursor /
    priority pass and retry next beat rather than mistake a transient API blip
    for "nothing to produce" and skip a full rotation (or a day of alarm checks).
    """
    if not items:
        return []

    cluster_ids = [item.get("cluster_id") for item in items if item.get("cluster_id") is not None]
    clusters_by_id = {cluster.id: cluster for cluster in Cluster.objects.filter(id__in=cluster_ids)}

    resolved: list[tuple[dict, Optional[object]]] = []
    for item in items:
        cluster = item.get("cluster") or clusters_by_id.get(item.get("cluster_id"))
        resolved.append((item, cluster))

    policies = _batch_query_maxmemory_policies(cluster for _, cluster in resolved if cluster is not None)

    kept: list[dict] = []
    for item, cluster in resolved:
        if cluster is None:
            kept.append(item)
            continue
        policy = policies.get(cluster.immute_domain, "")
        reason = _eviction_skip_reason(policy)
        if not reason:
            kept.append(item)
            continue
        try:
            _write_eviction_skip_report(cluster, subtype, reason)
        except Exception as exc:
            logger.warning(
                "redis.cluster_capacity_growth: skip report failed cluster_id=%s: %s",
                cluster.id,
                exc,
            )
        logger.info(
            "redis.cluster_capacity_growth: produce skip cluster_id=%s reason=%s",
            cluster.id,
            reason,
        )
    return kept


def _format_threshold_pct(pct: float) -> str:
    rounded = round(float(pct), 4)
    if abs(rounded - round(rounded)) < 1e-9:
        return str(int(round(rounded)))
    return f"{rounded:.4f}".rstrip("0").rstrip(".")


def _upward_threshold_pct(result, cluster_id) -> Optional[float]:
    """Smallest gte/gt fatal threshold in (0, 100], or None when the rule is unusable."""
    if not isinstance(result, dict):
        return None
    rules = result.get(cluster_id)
    if rules is None:
        rules = result.get(str(cluster_id))
    if not isinstance(rules, list):
        return None
    found: list[float] = []
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        for group in rule.get("config") or []:
            if not isinstance(group, list):
                continue
            for item in group:
                if not isinstance(item, dict):
                    continue
                if str(item.get("method") or "").lower() not in _UPWARD_THRESHOLD_METHODS:
                    continue
                try:
                    value = float(item["threshold"])
                except (KeyError, TypeError, ValueError):
                    continue
                if 0 < value <= 100:
                    found.append(value)
    if not found:
        return None
    return min(found)


def resolve_capacity_fatal_threshold_pct(cluster) -> float:
    """Fatal percent for this cluster. Missing, unusable, or failed lookups stay at 90."""
    if cluster is None:
        return DEFAULT_CAPACITY_THRESHOLD_PCT
    policy_code = CAPACITY_FATAL_POLICY_BY_CLUSTER_TYPE.get(getattr(cluster, "cluster_type", None))
    if not policy_code:
        logger.info(
            "redis.cluster_capacity_growth: no fatal policy cluster_id=%s cluster_type=%s, use %s",
            getattr(cluster, "id", None),
            getattr(cluster, "cluster_type", None),
            DEFAULT_CAPACITY_THRESHOLD_PCT,
        )
        return DEFAULT_CAPACITY_THRESHOLD_PCT
    try:
        result = get_policy_threshold(
            db_type="redis",
            policy_code=policy_code,
            bk_biz_id=cluster.bk_biz_id,
            cluster_id=str(cluster.id),
            alert_level=AlertLevelEnum.HIGH.value,
        )
    except Exception as exc:
        logger.warning(
            "redis.cluster_capacity_growth: fatal threshold lookup failed cluster_id=%s: %s",
            getattr(cluster, "id", None),
            exc,
        )
        return DEFAULT_CAPACITY_THRESHOLD_PCT
    pct = _upward_threshold_pct(result, cluster.id)
    if pct is None:
        logger.info(
            "redis.cluster_capacity_growth: no usable fatal threshold cluster_id=%s, use %s",
            cluster.id,
            DEFAULT_CAPACITY_THRESHOLD_PCT,
        )
        return DEFAULT_CAPACITY_THRESHOLD_PCT
    return pct


def _cluster_from_work_item(item):
    if isinstance(item, dict):
        cluster = item.get("cluster")
        if cluster is not None:
            return cluster
        cluster_id = item.get("cluster_id")
    else:
        cluster_id = item
    if cluster_id is None:
        return None
    return Cluster.objects.filter(id=cluster_id).first()


@ai_task(
    agent_code=DBMAgentCode.REDIS_CLUSTER_CAPACITY_GROWTH_CHECK,
    config_cls=ClusterCapacityGrowthCheckConfig,
    db_type="redis",
)
class CheckClusterCapacityGrowthTask(RedisAgentCheckTask):
    """Dispatcher for the Redis cluster capacity growth LLM check."""

    subtype = RedisCheckSubType.ClusterCapacityGrowthRisk
    prompt_template = "cluster_domains: [{cluster_domain}]"

    def build_request(self, item, *, overrides=None) -> AgentRequest:
        request = super().build_request(item, overrides=overrides)
        pct = resolve_capacity_fatal_threshold_pct(_cluster_from_work_item(item))
        return replace(request, content=f"{request.content}\ncapacity_threshold_pct: {_format_threshold_pct(pct)}")
