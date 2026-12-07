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

import heapq
import logging
import math
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

from django.db import connections
from django.utils.translation import gettext as _

from backend.components import DBConfigApi
from backend.components.dbconfig.constants import FormatType, LevelName
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster, Spec
from backend.db_services.redis.rollback.backup_presence import confirm_backup_tasks
from backend.db_services.redis.rollback.batches import (
    describe_records,
    is_split_round_complete,
    latest_round_per_shard,
    split_unsharded,
    unsharded_warning,
)
from backend.db_services.redis.rollback.binlogs import select_binlog_chain, select_kvstore_chains
from backend.db_services.redis.rollback.constants import (
    BACKUP_LOG_ROLLBACK_TIME_RANGE_DAYS,
    BINLOG_CLUSTER_TYPES,
    BINLOG_LOCATE_CONCURRENCY,
    CLUSTER_PROTOCOL_TYPES,
    CLUSTER_SLOT_TOTAL,
    CPU_PER_INSTANCE_HINT,
    IN_MEMORY_CLUSTER_TYPES,
    ROLLBACK_CLUSTER_TYPES,
    ROLLBACK_PLUS_WRITE_BUFFER_MB,
    SCOPE_CLUSTER,
    SCOPE_INSTANCES,
    SELECT_MODE_BY_IDENTIFY,
    SELECT_MODE_BY_TASK_ID,
    SELECT_MODE_BY_TIME,
    SSD_CLUSTER_TYPES,
    TENDISPLUS_TYPES,
    TWEMPROXY_SHARD_MIN,
    TWEMPROXY_SHARD_TOTAL,
    infer_select_mode,
)
from backend.db_services.redis.rollback.exceptions import RollbackPlanError
from backend.db_services.redis.rollback.issues import (
    ISSUE_BEFORE_FULL,
    ISSUE_FULL_MISSING,
    ISSUE_UNROUTABLE,
    IssueSummary,
    ShardIssue,
    issue_of,
)
from backend.db_services.redis.rollback.locator import BackupLocator
from backend.db_services.redis.rollback.shards import (
    ShardRef,
    ShardResolver,
    coverage_gaps,
    format_gap_slots,
    gap_ranges,
    overlapping_shards,
    parse_shard_value,
    source_is_current,
)
from backend.db_services.redis.util import is_twemproxy_proxy_type
from backend.flow.consts import DEFAULT_DB_MODULE_ID, DEFAULT_REDIS_START_PORT, ConfigTypeEnum
from backend.flow.engine.bamboo.scene.redis.redis_rollback.plan import (
    BinlogRef,
    DestHost,
    FullBackupRef,
    RollbackItem,
    RollbackPlan,
    load_memory,
    memory_budget,
)
from backend.utils.string import format_size
from backend.utils.time import datetime2str, str2datetime

logger = logging.getLogger("flow")


def _parse_dt(value) -> Optional[datetime]:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if not value:
        return None
    if isinstance(value, str):
        try:
            return str2datetime(value)
        except Exception:  # pylint: disable=broad-except
            text = value.replace("Z", "+00:00")
            try:
                dt = datetime.fromisoformat(text)
            except ValueError:
                return None
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
    return None


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _message_of(exc: RollbackPlanError, default: str = "") -> str:
    return str(getattr(exc, "message", None) or default or _("回档计划校验失败"))


def _gap_detail(gaps: Dict[str, Any]) -> str:
    """Missing indexes, per kvstore for Tendisplus."""
    if "kvstores" not in gaps:
        return str(gaps["missing"])
    return "; ".join(
        str(_("kvstore {} 缺失 {} 个: {}").format(kvstore, kvstore_gaps["missing_count"], kvstore_gaps["missing"]))
        for kvstore, kvstore_gaps in gaps["kvstores"].items()
    )


def balance_hosts(real: Sequence, placeholders: Sequence, host_count: int, size: Callable[[Any], int]) -> List[list]:
    """Real shards, already largest first, go to the least-loaded host so download and restore
    time is balanced; placeholders carry no data and only even out port counts.

    Packing and the ticket-time estimates share it, so an estimate describes the real layout.
    """
    buckets: List[list] = [[] for _ in range(host_count)]
    # (load, ports, index): ties go to the host with fewer ports, then the lower index.
    hosts = [(0, 0, index) for index in range(host_count)]
    for item in real:
        load, ports, index = heapq.heappop(hosts)
        buckets[index].append(item)
        heapq.heappush(hosts, (load + size(item), ports + 1, index))
    by_ports = [(len(bucket), index) for index, bucket in enumerate(buckets)]
    heapq.heapify(by_ports)
    for item in placeholders:
        ports, index = heapq.heappop(by_ports)
        buckets[index].append(item)
        heapq.heappush(by_ports, (ports + 1, index))
    return buckets


def host_count_error(host_count: int, restore_count: int) -> Optional[str]:
    """Ensures host count does not exceed shards to be restored.

    Ticket validation, precheck and packing all route here; the ticket serializer used to
    keep its own copy keyed on ``len(shards)``, which is empty on the whole-cluster path
    and therefore never fired.
    """
    if host_count <= 0:
        return str(_("临时机数量必须 > 0"))
    if host_count > restore_count:
        return str(_("主机数量({})不能大于待构造分片数({})").format(host_count, restore_count))
    return None


@dataclass
class ShardEval:
    """One shard's evaluation. Empty ``issues`` means it can be built."""

    shard_value: str
    ref: ShardRef
    round_files: List[dict] = field(default_factory=list)
    source_ip: str = ""
    source_port: int = 0
    source_is_current: bool = False
    in_current_topology: bool = False
    is_placeholder: bool = False
    binlogs: List[dict] = field(default_factory=list)
    binlog_gaps: Optional[Dict[str, Any]] = None
    issues: List[ShardIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues

    @property
    def errors(self) -> List[str]:
        return [issue.message for issue in self.issues]

    def fail(self, code: str, message, **data) -> None:
        self.issues.append(ShardIssue(code, str(message), data))

    @property
    def task_ids(self) -> List[str]:
        if self.is_placeholder or not self.round_files:
            return []
        return [str(f.get("task_id") or "") for f in self.round_files] + [b["task_id"] for b in self.binlogs]

    @property
    def download_bytes(self) -> int:
        return sum(int(f.get("size") or 0) for f in self.round_files) + sum(int(b["size"] or 0) for b in self.binlogs)

    @property
    def memory_bytes(self) -> int:
        return load_memory((f.get("file_name") or "", int(f.get("size") or 0)) for f in self.round_files)


@dataclass
class PlanEval:
    """Result of one evaluation pass: what precheck renders and what build assembles."""

    select_mode: str = ""
    recover_at: Optional[datetime] = None
    backup_identify: str = ""
    batch_records: List[dict] = field(default_factory=list)
    shards: List[ShardEval] = field(default_factory=list)
    # Unselected shards in batch: started as empty instances to cover slots.
    placeholders: List[ShardEval] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    shard_keyed: bool = True

    @property
    def ok(self) -> bool:
        return not self.errors and all(shard.ok for shard in self.shards)

    @property
    def any_shard_failed(self) -> bool:
        return any(not shard.ok for shard in self.shards)

    def summary(self) -> IssueSummary:
        return IssueSummary.of(self.shards, self.recover_at)

    @property
    def messages(self) -> List[str]:
        """Shard failures summarized first, as only the first line reaches the user; then request-level errors."""
        return self.summary().lines() + list(self.errors)

    @property
    def restore_count(self) -> int:
        """Shards that actually receive data. Placeholders only hold a slot range."""
        return len([shard for shard in self.shards if shard.ok])

    @property
    def binlog_nonconsecutive(self) -> bool:
        return any(shard.binlog_gaps for shard in self.shards if shard.ok)


class RollbackPlanner:
    """Evaluate a rollback request once, then render it as a precheck report or a plan.

    ``precheck`` and ``build`` differ only in how they present the same evaluation: the first
    lists every failing shard for the UI, the second raises one exception for ticket
    validation. Keeping two implementations of these rules is what let them disagree — a
    partial selection used to warn about uncovered slots in precheck while build silently
    filled them with placeholders.
    """

    def __init__(self, cluster: Cluster, info: dict):
        self.cluster = cluster
        self.info = info
        self.resolver = ShardResolver(cluster)
        self.locator = BackupLocator(cluster)
        self.allow_binlog_nonconsecutive = bool(info.get("allow_binlog_nonconsecutive"))
        # Set once binlogs are located; a plan restoring the full backup only never reads it.
        self._known_kvstore_count = 0

    # --- rendering ---------------------------------------------------------------------

    def build(self, dest_ips: Optional[Sequence[str]] = None, pack: bool = True) -> RollbackPlan:
        """Assemble the plan, or raise with every problem found."""
        evaluation = self._evaluate()
        if not evaluation.ok:
            message = "; ".join(evaluation.messages)
            details = [issue.message for shard in evaluation.shards for issue in shard.issues]
            if details:
                message += str(_("。明细: {}")).format("; ".join(details))
            raise RollbackPlanError(context={"message": message})

        items = [self._to_item(shard) for shard in evaluation.shards]
        items.extend(self._to_item(shard) for shard in evaluation.placeholders)

        batch_shards = {record["shard_value"] for record in split_unsharded(evaluation.batch_records)[0]}
        selected_shards = {shard.shard_value for shard in evaluation.shards}
        topology_changed = any(not item.source_is_current for item in items) or any(
            not item.shard.current_master for item in items
        )

        plan = RollbackPlan(
            cluster_id=self.cluster.id,
            immute_domain=self.cluster.immute_domain,
            cluster_type=self.cluster.cluster_type,
            tendis_type=self._tendis_type(),
            bk_cloud_id=self.cluster.bk_cloud_id,
            bk_biz_id=self.cluster.bk_biz_id,
            db_version=self.cluster.major_version,
            proxy_port=self._proxy_port(),
            scope=SCOPE_CLUSTER if selected_shards >= batch_shards else SCOPE_INSTANCES,
            select_mode=evaluation.select_mode,
            recover_at=evaluation.recover_at,
            backup_identify=evaluation.backup_identify,
            locator_source=self.locator.locator_source,
            shard_keyed=evaluation.shard_keyed,
            topology_changed=topology_changed,
            items=items,
            allow_binlog_nonconsecutive=self.allow_binlog_nonconsecutive,
            warnings=list(evaluation.warnings),
            max_concurrency=int(self.info.get("max_concurrency") or 0),
            bk_cloud_region=getattr(self.cluster, "bk_cloud_region", "") or "",
        )
        if self._plus:
            plan.write_buffer_mb = ROLLBACK_PLUS_WRITE_BUFFER_MB
            plan.kvstore_count = self._known_kvstore_count
        if pack:
            dest_ips = list(dest_ips or [])
            if not dest_ips:
                dest_ips = [host["ip"] for host in self.info.get("redis") or [] if host.get("ip")]
            self.pack_dest_hosts(plan, dest_ips, self._host_count(dest_ips))
        return plan

    def precheck(self, pack: bool = False) -> Dict[str, Any]:
        """Report every failing shard instead of stopping at the first one.

        Never raises: business problems go into ``errors``, unexpected failures are logged. The UI
        shows only ``errors[0]``, so shard failures lead it as a summary; ``error_groups`` holds
        each shard's full message and data.
        """
        result: Dict[str, Any] = {
            "exist": False,
            "errors": [],
            "error_groups": [],
            "warnings": [],
            "shards": [],
            "binlog_nonconsecutive": False,
            "estimate": {"capacity": None, "stages": []},
        }
        try:
            evaluation = self._evaluate()
            capacity = self._capacity(evaluation)
        except Exception:  # pylint: disable=broad-except
            logger.exception("redis rollback precheck failed cluster_id=%s", self.cluster.id)
            result["errors"].append(str(_("回档预检失败，请联系管理员")))
            return result

        result["errors"] = evaluation.messages
        result["error_groups"] = evaluation.summary().error_groups()
        result["warnings"] = list(evaluation.warnings)
        if capacity:
            result["estimate"]["capacity"] = capacity
            if capacity["cpu_per_instance"] < CPU_PER_INSTANCE_HINT:
                result["warnings"].append(
                    str(
                        _(
                            "{host_count} 台主机、每台 {cpu} 核，负载最重的主机有 {instances} 个实例，每实例 {per} 核，不足 {hint} 核，解压与恢复可能排队"
                        ).format(
                            host_count=capacity["host_count"],
                            cpu=capacity["cpu_per_host"],
                            instances=capacity["max_instances_per_host"],
                            per=capacity["cpu_per_instance"],
                            hint=CPU_PER_INSTANCE_HINT,
                        )
                    )
                )
        result["shards"] = [self._shard_detail(shard) for shard in evaluation.shards]
        result["binlog_nonconsecutive"] = evaluation.binlog_nonconsecutive
        result["exist"] = evaluation.ok
        if not result["exist"]:
            logger.warning(
                "redis rollback precheck cluster_id=%s errors=%s shard_errors=%s",
                self.cluster.id,
                result["errors"],
                [message for shard in evaluation.shards for message in shard.errors],
            )
        return result

    @staticmethod
    def _shard_detail(shard: ShardEval) -> Dict[str, Any]:
        return {
            "shard_value": shard.shard_value,
            "ok": shard.ok,
            "file_names": [f.get("file_name") or "" for f in shard.round_files],
            "size": sum(int(f.get("size") or 0) for f in shard.round_files),
            "source_ip": shard.source_ip,
            "source_port": shard.source_port,
            "source_is_current": shard.source_is_current,
            "in_current_topology": shard.in_current_topology,
            "task_ids": shard.task_ids,
            "binlog_gaps": shard.binlog_gaps,
        }

    @staticmethod
    def _to_item(shard: ShardEval) -> RollbackItem:
        return RollbackItem(
            shard=shard.ref,
            source_ip=shard.source_ip,
            source_port=shard.source_port,
            source_is_current=shard.source_is_current,
            dest_ip="",
            dest_port=0,
            full_files=[
                FullBackupRef(
                    task_id=str(f.get("task_id") or ""),
                    file_name=f.get("file_name") or "",
                    size=int(f.get("size") or 0),
                    source_ip=f.get("source_ip") or "",
                    source_port=int(f.get("server_port") or 0),
                    shard_value=shard.shard_value,
                    backup_identify=f.get("backup_identify") or "",
                    backup_begin_time=f.get("backup_begin_time") or f.get("file_last_mtime") or "",
                    backup_end_time=f.get("backup_end_time") or f.get("uptime") or "",
                    round_key=f.get("round_key") or "",
                )
                for f in shard.round_files
            ],
            binlog_files=[
                BinlogRef(
                    task_id=b["task_id"],
                    file_name=b["file_name"],
                    size=b["size"],
                    source_ip=b["source_ip"],
                    source_port=b["source_port"],
                    index=b["index"],
                    kvstore=b.get("kvstore") or 0,
                )
                for b in shard.binlogs
            ],
            binlog_gaps=shard.binlog_gaps,
            is_placeholder=shard.is_placeholder,
        )

    # --- the single evaluation pass ------------------------------------------------------

    def _evaluate(self) -> PlanEval:
        """Run every gate once, accumulating problems rather than raising on the first."""
        evaluation = PlanEval()
        if self.cluster.cluster_type not in ROLLBACK_CLUSTER_TYPES:
            evaluation.errors.append(
                str(
                    _("集群 {} 类型 {} 暂不支持，请改用 REDIS_DATA_STRUCTURE 单据").format(
                        self.cluster.immute_domain, self.cluster.cluster_type
                    )
                )
            )
            return evaluation

        try:
            evaluation.select_mode = infer_select_mode(self.info)
            explicit_recover_at = self._explicit_recover_at()
            (
                evaluation.batch_records,
                evaluation.recover_at,
                evaluation.backup_identify,
            ) = self._select_records(evaluation.select_mode, explicit_recover_at)
            shard_values = self._shard_selections()
        except RollbackPlanError as exc:
            evaluation.errors.append(_message_of(exc))
            return evaluation

        shard_values = shard_values or self._whole_batch_shards(evaluation)
        if not shard_values:
            return evaluation

        by_shard: Dict[str, List[dict]] = defaultdict(list)
        for record in evaluation.batch_records:
            by_shard[record.get("shard_value") or ""].append(record)
        # from_backup_records reads db_meta; resolve the whole batch once instead of per shard
        ref_by_shard = {ref.shard_value: ref for ref in self.resolver.from_backup_records(evaluation.batch_records)}
        current_by_shard = {ref.shard_value: ref for ref in self.resolver.from_db_meta() if ref.shard_value}
        # Proxy segments and cluster slots are both built from shard_value, so it has to parse.
        needs_routing = is_twemproxy_proxy_type(self.cluster.cluster_type) or self._slotted
        # Empty shard_values means whole-batch restore; a non-empty list is an explicit pick.
        pick_mode = bool(self.info.get("shard_values"))
        locked = self._locked_rounds()

        for shard_value in shard_values:
            shard = self._evaluate_shard(shard_value, locked, by_shard, ref_by_shard, current_by_shard, needs_routing)
            evaluation.shards.append(shard)
            if not shard.in_current_topology:
                evaluation.warnings.append(str(_("分片 {} 已不在当前拓扑，将按该批次当时的分片构造").format(shard.shard_value)))
            if not shard.ref.resolvable:
                evaluation.shard_keyed = False
                evaluation.warnings.append(
                    str(shard.ref.warning or _("分片 {} 无法按 shard_value 解析，降级为 ip:port 匹配").format(shard.shard_value))
                )

        batch_placeholders, gap_placeholders = self._evaluate_placeholders(
            evaluation, ref_by_shard, current_by_shard, needs_routing, pick_mode
        )
        evaluation.placeholders = batch_placeholders + gap_placeholders
        if batch_placeholders:
            if self._slotted:
                message = _("未勾选的分片 {} 将只拉起空实例，保证临时集群 slot 覆盖完整")
            else:
                message = _("未勾选的分片 {} 将只拉起空实例，保证临时 Proxy 路由完整")
            evaluation.warnings.append(str(message.format([shard.shard_value for shard in batch_placeholders])))
        if gap_placeholders:
            evaluation.warnings.append(
                str(_("批次缺失分片 {} 将只拉起空实例占位，临时集群不含该区间数据").format([shard.shard_value for shard in gap_placeholders]))
            )

        if evaluation.select_mode != SELECT_MODE_BY_TIME:
            self._resolve_recover_at(evaluation, explicit_recover_at)
        # Without a target time the batch restores as a plain snapshot; binlogs after it may not be uploaded yet.
        if self._replays_binlog and explicit_recover_at:
            self._check_binlog_chains(evaluation)
        self._confirm_backup_presence(evaluation)
        self._check_layout(evaluation, needs_routing, pick_mode)
        self._check_host_count(evaluation)
        self._check_memory(evaluation)
        return evaluation

    def _evaluate_shard(
        self,
        shard_value: str,
        locked: Dict[str, str],
        by_shard: Dict[str, List[dict]],
        ref_by_shard: Dict[str, ShardRef],
        current_by_shard: dict,
        needs_routing: bool,
    ) -> ShardEval:
        current = current_by_shard.get(shard_value)
        shard = ShardEval(
            shard_value=shard_value,
            ref=ref_by_shard.get(shard_value) or ShardRef(shard_value=shard_value, resolvable=False),
            in_current_topology=current is not None,
        )
        shard_records = by_shard.get(shard_value) or []
        if not shard_records:
            shard.fail(ISSUE_FULL_MISSING, _("该批次内分片 {} 没有成功全备").format(shard_value), reason=_("批次内没有成功全备"))
            return shard

        if locked:
            round_key = locked.get(shard_value, "")
            round_files = [r for r in shard_records if (r.get("round_key") or r.get("file_name")) == round_key]
            if not round_files:
                shard.fail(
                    ISSUE_FULL_MISSING,
                    _("分片 {} 提单时选定的全备 {} 已找不到").format(shard_value, round_key or "-"),
                    reason=_("提单时选定的全备已找不到"),
                )
                return shard
        else:
            round_files = latest_round_per_shard(shard_records)[shard_value]

        shard.round_files = round_files
        if not is_split_round_complete(round_files):
            shard.fail(ISSUE_FULL_MISSING, _("分片 {} 分卷不齐全").format(shard_value), reason=_("全备分卷不齐全"))
        identifies = {f.get("backup_identify") for f in round_files if f.get("backup_identify")}
        if len(identifies) > 1:
            shard.fail(
                ISSUE_FULL_MISSING,
                _("分片 {} 一轮全备跨 identify: {}").format(shard_value, sorted(identifies)),
                reason=_("一轮全备跨批次"),
            )
        if needs_routing and not parse_shard_value(shard_value).parseable:
            if self._slotted:
                shard.fail(
                    ISSUE_UNROUTABLE,
                    _("分片 {} 的 shard_value 无法解析为 slot，无法恢复临时集群的 slot").format(shard_value),
                    reason=_("shard_value 无法解析为 slot"),
                )
            else:
                shard.fail(
                    ISSUE_UNROUTABLE,
                    _("分片 {} 的 shard_value 无法解析，无法生成临时 Proxy 路由").format(shard_value),
                    reason=_("shard_value 无法解析，无法生成临时 Proxy 路由"),
                )

        shard.source_ip = round_files[0].get("source_ip") or ""
        shard.source_port = int(round_files[0].get("server_port") or 0)
        shard.source_is_current = source_is_current(round_files[0], current)
        return shard

    def _route_space(self) -> tuple:
        """``(total, start)`` of the routing space placeholders and layout checks must cover."""
        if self._slotted:
            return CLUSTER_SLOT_TOTAL, 0
        return TWEMPROXY_SHARD_TOTAL, TWEMPROXY_SHARD_MIN

    def _evaluate_placeholders(
        self,
        evaluation: PlanEval,
        ref_by_shard: Dict[str, ShardRef],
        current_by_shard: dict,
        needs_routing: bool,
        pick_mode: bool,
    ) -> tuple:
        """Unselected batch shards, plus gap ranges when the batch itself is incomplete.

        Partial rollback would otherwise leave the temp Proxy with segments pointing nowhere,
        making the product unreachable for keys hashing into those slots. A cluster-protocol
        temp cluster needs them to own their slots, or it never covers all 16384. Twemproxy
        likewise needs every segment so the temp Proxy can start. Gap synthesis only runs in
        pick mode when every selected shard passed: whole-batch restores must fail on gaps, and
        a failed selected shard must not be silently replaced by an empty placeholder.
        """
        selected = {shard.shard_value for shard in evaluation.shards}
        missing: Dict[str, dict] = OrderedDict()
        for record in evaluation.batch_records:
            shard_value = record.get("shard_value") or ""
            if not shard_value or shard_value in selected or shard_value in missing:
                continue
            missing[shard_value] = record
        batch_placeholders = [
            ShardEval(
                shard_value=shard_value,
                ref=ref_by_shard.get(shard_value) or ShardRef(shard_value=shard_value, resolvable=False),
                source_ip=record.get("source_ip") or "",
                source_port=int(record.get("server_port") or 0),
                in_current_topology=shard_value in current_by_shard,
                is_placeholder=True,
            )
            for shard_value, record in missing.items()
        ]
        gap_placeholders: List[ShardEval] = []
        if pick_mode and needs_routing and not evaluation.any_shard_failed:
            layout = [shard.shard_value for shard in evaluation.shards if shard.ok]
            layout.extend(shard.shard_value for shard in batch_placeholders)
            total, start = self._route_space()
            for gap_start, gap_end in gap_ranges(coverage_gaps(layout, total=total, start=start)):
                # Always ``start-end`` so Twemproxy's ``a-b`` server line and Cluster slots both parse.
                shard_value = "{}-{}".format(gap_start, gap_end)
                current = current_by_shard.get(shard_value)
                gap_placeholders.append(
                    ShardEval(
                        shard_value=shard_value,
                        ref=ref_by_shard.get(shard_value)
                        or current
                        or ShardRef(shard_value=shard_value, resolvable=True),
                        source_ip="",
                        source_port=0,
                        in_current_topology=current is not None,
                        is_placeholder=True,
                    )
                )
        return batch_placeholders, gap_placeholders

    def _check_binlog_chains(self, evaluation: PlanEval) -> None:
        """Each restored shard needs an unbroken binlog chain from its own source instance.

        Binlogs are fetched a few shards at a time, as each shard costs a report_db query and a
        BKLog search; the chains are then checked in shard order so messages come out stable.
        """
        if evaluation.recover_at is None:
            return
        recover_at = evaluation.recover_at
        pending = []
        for shard in evaluation.shards:
            if not shard.ok:
                continue
            starts = [_parse_dt(f.get("backup_begin_time") or f.get("file_last_mtime")) for f in shard.round_files]
            starts = [start for start in starts if start]
            if not starts:
                shard.fail(ISSUE_FULL_MISSING, _("分片 {} 无法确定全备开始时间").format(shard.shard_value), reason=_("无法确定全备开始时间"))
                continue
            # A snapshot already holds every write up to its end, so it cannot be wound back to an earlier time.
            ends = [
                _parse_dt(f.get("backup_end_time") or f.get("uptime"))
                or _parse_dt(f.get("backup_begin_time") or f.get("file_last_mtime"))
                for f in shard.round_files
            ]
            full_end = max(end for end in ends if end)
            if recover_at < full_end:
                shard.fail(
                    ISSUE_BEFORE_FULL,
                    _("分片 {} 回档时刻 {} 早于该分片全备完成时间 {}，请选择不早于全备完成时间的时刻").format(
                        shard.shard_value, datetime2str(recover_at), datetime2str(full_end)
                    ),
                    full_end=full_end,
                )
                continue
            pending.append((shard, min(starts)))
        if not pending:
            return
        kvstore_count = 0
        if self._plus:
            try:
                kvstore_count = self._kvstore_count()
            except RollbackPlanError as exc:
                evaluation.errors.append(_message_of(exc))
                return

        def _fetch(job):
            shard, full_start = job
            try:
                return self.locator.locate_binlogs(shard.source_ip, shard.source_port, full_start, recover_at)
            finally:
                # Connections are per thread: close the ones this worker opened before it goes away.
                connections.close_all()

        with ThreadPoolExecutor(max_workers=min(BINLOG_LOCATE_CONCURRENCY, len(pending))) as pool:
            fetched = list(pool.map(_fetch, pending))

        for (shard, full_start), binlogs in zip(pending, fetched):
            if self._plus:
                chain, gaps, problems = select_kvstore_chains(
                    binlogs, kvstore_count, full_start, recover_at, self.allow_binlog_nonconsecutive
                )
            else:
                problems = []
                try:
                    chain, gaps = select_binlog_chain(
                        binlogs, full_start, recover_at, self.allow_binlog_nonconsecutive
                    )
                except RollbackPlanError as exc:
                    problems = [issue_of(exc)]
            if problems:
                for problem in problems:
                    problem.message = str(
                        _("分片 {} ({}:{}): {}").format(shard.shard_value, shard.source_ip, shard.source_port, problem)
                    )
                shard.issues.extend(problems)
                continue
            shard.binlogs, shard.binlog_gaps = chain, gaps
            if gaps:
                evaluation.warnings.append(
                    str(
                        _("分片 {} ({}:{}) binlog 缺失 {} 个，已按 allow_binlog_nonconsecutive 放行，临时集群将缺少这段写入: {}").format(
                            shard.shard_value,
                            shard.source_ip,
                            shard.source_port,
                            gaps["missing_count"],
                            _gap_detail(gaps),
                        )
                    )
                )

    def _confirm_backup_presence(self, evaluation: PlanEval) -> None:
        """Ask the backup system whether the planned files can still be downloaded.

        precheck, ticket validation and flow construction all arrive here through
        ``_evaluate``. Placeholders have no files and are not asked about.
        """
        task_ids_by_shard = {
            shard.shard_value: shard.task_ids for shard in evaluation.shards if shard.ok and shard.task_ids
        }
        try:
            problems = confirm_backup_tasks(task_ids_by_shard)
        except RollbackPlanError as exc:
            evaluation.errors.append(_message_of(exc, str(_("无法向备份系统确认文件仍在"))))
            return
        for shard in evaluation.shards:
            shard.issues.extend(problems.get(shard.shard_value) or [])

    def _check_layout(self, evaluation: PlanEval, needs_routing: bool, pick_mode: bool) -> None:
        """Overlap is fatal; uncovered routing space fails whole-batch restores.

        Placeholders (unselected batch shards and synthesized gap ranges) count towards
        coverage so a pick-mode restore can still form a temp cluster / Proxy. Whole-batch
        restores must cover every slot or segment; remaining gaps there are an error that
        points the caller at pick mode. Pick mode with a failed selected shard skips gap
        checks so a missing backup is not restated as a layout hole.
        """
        covered = [shard.shard_value for shard in evaluation.shards if shard.ok]
        covered.extend(shard.shard_value for shard in evaluation.placeholders)
        conflicts = overlapping_shards(covered)
        if conflicts:
            pairs = ", ".join("{} / {}".format(left, right) for left, right in conflicts)
            evaluation.errors.append(str(_("所选分片存在重叠: {}").format(pairs)))
            return
        if not needs_routing:
            return
        if pick_mode and evaluation.any_shard_failed:
            return
        total, start = self._route_space()
        layout = [shard.shard_value for shard in evaluation.shards + evaluation.placeholders]
        gaps = coverage_gaps(layout, total=total, start=start)
        if not gaps:
            return
        if pick_mode:
            # Placeholders should already have closed every hole; leftover gaps are unexpected.
            evaluation.errors.append(str(_("指定分片构造后仍未覆盖全部路由区间，缺失: {}").format(format_gap_slots(gaps))))
            return
        evaluation.errors.append(
            str(
                _("批次 {} 的分片布局未覆盖全部 {} 个 slot，临时集群无法组建，缺失: {}。" "若只需恢复已有分片，请切换为指定分片构造").format(
                    evaluation.backup_identify or "-", total, format_gap_slots(gaps)
                )
            )
        )

    def _check_host_count(self, evaluation: PlanEval) -> None:
        host_count = self._host_count([])
        # precheck may run before a resource spec exists; packing enforces it later. A failed shard
        # lowers restore_count, so the comparison would only restate that failure.
        if not host_count or evaluation.any_shard_failed:
            return
        message = host_count_error(host_count, evaluation.restore_count)
        if message:
            evaluation.errors.append(message)

    @staticmethod
    def _real_shards(evaluation: PlanEval) -> List[ShardEval]:
        """Shards that receive data, in the order packing assigns them."""
        return sorted(
            (shard for shard in evaluation.shards if shard.ok),
            key=lambda shard: (-shard.download_bytes, shard.source_ip, shard.source_port),
        )

    def _simulate(self, evaluation: PlanEval, host_count: int) -> List[List[ShardEval]]:
        """Packing without IPs, real shards only."""
        return balance_hosts(self._real_shards(evaluation), [], host_count, lambda shard: shard.download_bytes)

    def _spec(self) -> Optional[Spec]:
        """Tickets and precheck send ``spec_id``; the flow sees the pool-expanded spec keyed by ``id``."""
        resource_spec = (self.info.get("resource_spec") or {}).get("redis") or {}
        spec_id = resource_spec.get("spec_id") or resource_spec.get("id")
        if not spec_id:
            return None
        return Spec.objects.filter(spec_id=spec_id).first()

    def _check_memory(self, evaluation: PlanEval) -> None:
        """Cache and RedisCluster only: the busiest host must hold its shards in memory. SSD and
        Tendisplus data stays on disk.

        The spec's lower memory bound is the only one the resource pool guarantees; a spec matched
        by device class may differ, which the precheck on the real host settles.
        """
        if (
            self.cluster.cluster_type not in IN_MEMORY_CLUSTER_TYPES
            or evaluation.errors
            or evaluation.any_shard_failed
        ):
            return
        host_count = self._host_count([])
        spec = self._spec()
        mem_gb = float((spec.mem or {}).get("min") or 0) if spec else 0
        real = self._real_shards(evaluation)
        if not host_count or not mem_gb or not real or host_count > len(real):
            return

        limit = memory_budget(int(mem_gb * 1024**3))
        downloads = [shard.download_bytes for shard in real]
        memory = [shard.memory_bytes for shard in real]

        def busiest(count: int) -> int:
            buckets = balance_hosts(range(len(real)), [], count, downloads.__getitem__)
            return max(sum(memory[i] for i in bucket) for bucket in buckets)

        need = busiest(host_count)
        if need <= limit:
            return
        if max(memory) > limit:
            hint = _("单分片已超过规格内存，请换更大内存的规格")
        else:
            hint = _("至少需要 {} 台").format(self._fewest_hosts(busiest, limit, host_count, sum(memory), len(real)))
        evaluation.errors.append(
            str(_("按规格内存 {}G 估算，{} 台主机中负载最重的一台需要约 {} 内存，{}").format(mem_gb, host_count, format_size(need), hint))
        )

    @staticmethod
    def _fewest_hosts(busiest: Callable[[int], int], limit: int, host_count: int, total: int, shards: int) -> int:
        """A host count whose busiest host fits ``limit``, when every shard fits on its own.

        One shard per host always fits, and no fewer than ``total / limit`` hosts can. Packing
        balances download bytes rather than memory, so the busiest host does not strictly shrink
        with more hosts and the search may land a host above the least count, never on one that
        does not fit.
        """
        low, high = max(host_count + 1, math.ceil(total / limit)), shards
        while low < high:
            middle = (low + high) // 2
            if busiest(middle) <= limit:
                high = middle
            else:
                low = middle + 1
        return low

    def _capacity(self, evaluation: PlanEval) -> Optional[Dict[str, Any]]:
        host_count = self._host_count([])
        spec = self._spec()
        cpu = int((spec.cpu or {}).get("min") or 0) if spec else 0
        real = self._real_shards(evaluation)
        if not host_count or not cpu or not real:
            return None
        instances = max(len(bucket) for bucket in self._simulate(evaluation, min(host_count, len(real))))
        return {
            "host_count": host_count,
            "cpu_per_host": cpu,
            "max_instances_per_host": instances,
            "cpu_per_instance": round(cpu / instances, 2),
        }

    def _resolve_recover_at(self, evaluation: PlanEval, explicit: Optional[datetime]) -> None:
        """by_identify / by_task_id take the target time from the rounds actually chosen.

        A caller-supplied time only moves the target for clusters that replay binlogs; a Cache
        cluster restores the snapshot as it is, and the task record must say when that was.
        """
        if explicit and self._replays_binlog:
            evaluation.recover_at = explicit
            return
        if explicit:
            evaluation.warnings.append(str(_("Cache 集群无 binlog，已忽略 recovery_time_point，按所选全备完成时间构造")))
        records = [f for shard in evaluation.shards for f in shard.round_files]
        if not records:
            return
        try:
            evaluation.recover_at = self._recover_at_from_records(records)
        except RollbackPlanError as exc:
            evaluation.errors.append(_message_of(exc))

    # --- inputs ---------------------------------------------------------------------------

    def _shard_selections(self) -> List[str]:
        """Selected shard_values. Empty means the whole batch."""
        shard_values: List[str] = []
        for shard_value in self.info.get("shard_values") or []:
            if not shard_value:
                raise RollbackPlanError(context={"message": _("勾选项缺少 shard_value")})
            if shard_value in shard_values:
                raise RollbackPlanError(context={"message": _("分片 {} 重复勾选").format(shard_value)})
            shard_values.append(shard_value)
        return shard_values

    def _locked_rounds(self) -> Dict[str, str]:
        """``shard_value -> round_key`` written by ticket validation; absent in precheck and at submission.

        When present, the flow restores exactly those rounds so a round landing in the same
        batch after submission cannot change what gets restored.
        """
        return {entry["shard_value"]: entry["round_key"] for entry in self.info.get("locked_rounds") or []}

    @staticmethod
    def _whole_batch_shards(evaluation: PlanEval) -> List[str]:
        sharded, unsharded = split_unsharded(evaluation.batch_records)
        shard_values = sorted({record["shard_value"] for record in sharded})
        if not shard_values:
            message = _("该批次没有可构造的分片")
            if unsharded:
                message = _("该批次没有可构造的分片，已忽略无 shard_value 的备份记录: {}").format(describe_records(unsharded))
            evaluation.errors.append(str(message))
        elif unsharded:
            evaluation.warnings.append(unsharded_warning(unsharded))
        return shard_values

    @property
    def _replays_binlog(self) -> bool:
        return self.cluster.cluster_type in BINLOG_CLUSTER_TYPES

    @property
    def _plus(self) -> bool:
        return self.cluster.cluster_type in TENDISPLUS_TYPES

    @property
    def _slotted(self) -> bool:
        return self.cluster.cluster_type in CLUSTER_PROTOCOL_TYPES

    def _tendis_type(self) -> str:
        if self.cluster.cluster_type in SSD_CLUSTER_TYPES:
            return ClusterType.TendisSSDInstance.value
        if self._plus:
            return ClusterType.TendisplusInstance.value
        return ClusterType.RedisInstance.value

    def _kvstore_count(self) -> int:
        """kvstorecount of the temp instances: they are installed with the cluster's own config."""
        try:
            content = DBConfigApi.query_conf_item(
                params={
                    "bk_biz_id": str(self.cluster.bk_biz_id),
                    "level_name": LevelName.CLUSTER,
                    "level_value": self.cluster.immute_domain,
                    "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
                    "conf_file": self.cluster.major_version,
                    "conf_type": ConfigTypeEnum.DBConf,
                    "namespace": self.cluster.cluster_type,
                    "format": FormatType.MAP,
                }
            )["content"]
            count = int(content["kvstorecount"])
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("redis rollback kvstorecount of %s unavailable: %s", self.cluster.immute_domain, exc)
            raise RollbackPlanError(
                context={"message": _("无法获取集群 {} 的 kvstorecount: {}").format(self.cluster.immute_domain, exc)}
            )
        if count <= 0:
            raise RollbackPlanError(
                context={"message": _("集群 {} 的 kvstorecount 为 {}").format(self.cluster.immute_domain, count)}
            )
        self._known_kvstore_count = count
        return count

    def _explicit_recover_at(self) -> Optional[datetime]:
        value = self.info.get("recovery_time_point")
        if not value:
            return None
        if isinstance(value, datetime):
            return _as_utc(value)
        try:
            return _as_utc(str2datetime(value))
        except Exception:  # pylint: disable=broad-except
            raise RollbackPlanError(context={"message": _("recovery_time_point 不是带时区的合法时间: {}").format(value)})

    def _select_records(self, select_mode: str, explicit_recover_at: Optional[datetime] = None):
        if select_mode == SELECT_MODE_BY_IDENTIFY:
            identify = self.info.get("backup_identify")
            if not identify:
                raise RollbackPlanError(context={"message": _("by_identify 模式必须提供 backup_identify")})
            records = self.locator.locate_full_by_identify(identify)
            if not records:
                raise RollbackPlanError(context={"message": _("找不到 backup_identify={} 的成功全备").format(identify)})
            recover_at = explicit_recover_at or self._recover_at_from_records(records)
            return records, recover_at, identify

        if select_mode == SELECT_MODE_BY_TASK_ID:
            task_ids = list(self.info.get("backup_task_ids") or [])
            if not task_ids:
                raise RollbackPlanError(context={"message": _("by_task_id 模式必须提供 backup_task_ids")})
            if self.info.get("backup_identify"):
                raise RollbackPlanError(context={"message": _("backup_task_ids 与 backup_identify 互斥")})
            records = self.locator.locate_full_by_task_ids(task_ids)
            found = {r["task_id"] for r in records}
            missing = [tid for tid in task_ids if str(tid) not in found]
            if missing:
                raise RollbackPlanError(context={"message": _("task_id 不属于本集群或未找到: {}").format(missing)})
            identifies = {r.get("backup_identify") for r in records if r.get("backup_identify")}
            if len(identifies) > 1:
                raise RollbackPlanError(context={"message": _("by_task_id 跨 identify: {}").format(sorted(identifies))})
            recover_at = explicit_recover_at or self._recover_at_from_records(records)
            return records, recover_at, next(iter(identifies), "")

        recover_at = explicit_recover_at
        if not recover_at:
            raise RollbackPlanError(context={"message": _("by_time 模式必须提供 recovery_time_point")})
        records = self.locator.list_full_in_window(
            start_time=recover_at - timedelta(days=BACKUP_LOG_ROLLBACK_TIME_RANGE_DAYS), end_time=recover_at
        )
        return records, recover_at, ""

    @staticmethod
    def _recover_at_from_records(records: Sequence[dict]) -> datetime:
        ends = [_parse_dt(r.get("backup_end_time") or r.get("uptime")) for r in records]
        ends = [e for e in ends if e]
        if not ends:
            raise RollbackPlanError(context={"message": _("无法从全备记录推导 recover_at")})
        return max(ends)

    # --- packing --------------------------------------------------------------------------

    def _host_count(self, dest_ips: Sequence[str]) -> int:
        if dest_ips:
            return len(dest_ips)
        resource_spec = (self.info.get("resource_spec") or {}).get("redis") or {}
        return int(resource_spec.get("count") or 0)

    @staticmethod
    def pack_dest_hosts(plan: RollbackPlan, dest_ips: Sequence[str], host_count: int):
        restore_count = sum(1 for item in plan.items if not item.is_placeholder)
        message = host_count_error(host_count, restore_count)
        if message:
            raise RollbackPlanError(context={"message": message})
        if not dest_ips:
            # Ticket-time validation: packing feasibility only.
            return

        real = sorted(
            (item for item in plan.items if not item.is_placeholder),
            key=lambda it: (-it.download_bytes, it.source_ip, it.source_port),
        )
        placeholders = [item for item in plan.items if item.is_placeholder]
        buckets = balance_hosts(real, placeholders, len(dest_ips), lambda item: item.download_bytes)
        is_cache = plan.cluster_type in IN_MEMORY_CLUSTER_TYPES

        items: List[RollbackItem] = []
        dest_hosts: List[DestHost] = []
        for ip, chunk in zip(dest_ips, buckets):
            chunk.sort(key=lambda it: (it.is_placeholder, it.source_ip, it.source_port, it.shard.shard_value))
            ports = [DEFAULT_REDIS_START_PORT + offset for offset in range(len(chunk))]
            task_ids: List[str] = []
            for item, port in zip(chunk, ports):
                item.dest_ip = ip
                item.dest_port = port
                task_ids.extend(item.task_ids)
            download_bytes = sum(item.download_bytes for item in chunk)
            dest_hosts.append(
                DestHost(
                    ip=ip,
                    ports=ports,
                    task_ids=task_ids,
                    download_bytes=download_bytes,
                    unpacked_bytes=sum(item.unpacked_bytes for item in chunk),
                    memory_bytes=sum(item.memory_bytes for item in chunk) if is_cache else 0,
                )
            )
            items.extend(chunk)
        plan.items = items
        plan.dest_hosts = dest_hosts

    def _proxy_port(self) -> int:
        proxy = self.cluster.proxyinstance_set.first()
        if proxy:
            return proxy.port
        return DEFAULT_REDIS_START_PORT
