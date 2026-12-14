# -*- coding: utf-8 -*-
"""
mongos 故障发现：独立消费 HADB 切换队列，写 MongoAutofixCore 并出 PRE。
不走 Redis AutofixCore / ignore。
"""
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from django.core.cache import cache
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from backend.components.hadb.client import HADBApi
from backend.db_meta.api.cluster.apis import query_cluster_by_hosts_biz
from backend.db_meta.enums import ClusterType, MachineType
from backend.db_meta.models import Machine
from backend.db_services.mongodb.autofix import ctl
from backend.db_services.mongodb.autofix.discover import (
    _apply_zone_city_gates,
    _city_name,
    _filter_restart_shielded,
    _record_ignore,
)
from backend.db_services.mongodb.autofix.enums import MongoAutofixCtlItem
from backend.db_services.mongodb.autofix.gates import HostCandidate
from backend.db_services.mongodb.autofix.models import MongoAutofixCtl
from backend.db_services.mongodb.autofix.ticket_create import create_one_mongos_autofix_pre, find_handled_mongos_core
from backend.db_services.redis.autofix.enums import AutofixItem, DBHASwitchResult
from backend.db_services.redis.autofix.models import RedisAutofixCtl
from backend.exceptions import ApiRequestError, ApiResultError
from backend.ticket.models import Ticket

logger = logging.getLogger("root")

# 终态（failed 或仅部分端口 success）等待超时 5 分钟；非终态（doing 等）硬上限 30 分钟，防止 GM 崩溃永久卡游标
MONGOS_SWITCH_TERMINAL_WAIT_SECONDS = 300
MONGOS_SWITCH_OPEN_WAIT_SECONDS = 1800
_TERMINAL_SWITCH_STATUSES = {DBHASwitchResult.SUCC.value, DBHASwitchResult.FAIL.value}
_DISCOVER_MONGOS_LOCK_KEY = "mongo|autofix|discover_mongos|lock"
_DISCOVER_MONGOS_LOCK_TTL = 110
_MAX_WAITS_JSON_BYTES = 9000
_IGNORE_DEDUPE_MINUTES = 10


@dataclass
class MongoSwitchHost:
    """mongos DBHA 切换主机。显式带 bk_cloud_id，直连区 0 是合法值。"""

    bk_biz_id: int
    cluster_id: int
    cluster_type: str
    immute_domain: str
    instance_type: str
    cluster_ports: list
    bk_host_id: int
    ip: str
    switch_ports: list
    sw_min_id: int
    sw_max_id: int
    sw_result: dict
    ignore_fix: bool
    bk_cloud_id: int = 0
    sw_latest_time: Optional[datetime] = None


def is_mongos_switch_host(host: MongoSwitchHost) -> bool:
    if host.cluster_type != ClusterType.MongoShardedCluster.value:
        return False
    return str(host.instance_type or "").lower() == MachineType.MONGOS.value


def host_switch_all_success(host: MongoSwitchHost) -> bool:
    cluster_ports = set(host.cluster_ports or [])
    switch_ports = set(host.switch_ports or [])
    if not cluster_ports or not (cluster_ports <= switch_ports):
        return False
    succ_ports = set((host.sw_result or {}).get(DBHASwitchResult.SUCC.value) or [])
    return cluster_ports <= succ_ports


def next_mongos_dbha_cursor(switch_id: int, queues: list, mongos_hosts: List[MongoSwitchHost]) -> int:
    """非 mongos 日志不阻塞游标；未切完且未超时的 mongos 停在其 min uid。"""
    if not queues:
        return switch_id
    batch_max = max(int(item["uid"]) for item in queues)
    waiting = [
        h.sw_min_id for h in mongos_hosts if not host_switch_all_success(h) and not h.ignore_fix and h.sw_min_id
    ]
    if waiting:
        return min(waiting)
    return batch_max + 1


def _dbha_cursor_initialized() -> bool:
    return MongoAutofixCtl.objects.filter(ctl_name=MongoAutofixCtlItem.DBHA_ID.value).exists()


def _seed_dbha_cursor() -> int:
    """首次从 Redis 自愈游标对齐，避免回放历史切换日志。"""
    seed = 0
    try:
        redis_ctl = RedisAutofixCtl.objects.filter(ctl_name=AutofixItem.DBHA_ID.value).first()
        if redis_ctl and redis_ctl.ctl_value:
            seed = int(redis_ctl.ctl_value)
    except Exception as exc:  # noqa: BLE001
        logger.warning("mongo mongos dbha seed from redis fail err=%s", exc)
        seed = 0
    ctl.set_ctl_value(MongoAutofixCtlItem.DBHA_ID.value, str(seed))
    logger.info("mongo mongos dbha cursor seeded=%s", seed)
    return seed


def _load_dbha_cursor() -> int:
    if not _dbha_cursor_initialized():
        return _seed_dbha_cursor()
    try:
        return int(ctl.get_ctl_value(MongoAutofixCtlItem.DBHA_ID.value) or 0)
    except (TypeError, ValueError):
        return 0


def _query_switch_queue(switch_id: int) -> list:
    try:
        queues = HADBApi.switch_queue(params={"name": "query_switch_queue_by_uid", "query_args": {"uid": switch_id}})
    except (ApiResultError, ApiRequestError, Exception) as error:  # pylint: disable=broad-except
        raise Exception("mongo mongos query switch logs fail: {}".format(error))
    return queues or []


def _host_cloud_id(host) -> int:
    cloud_id = getattr(host, "bk_cloud_id", 0)
    if cloud_id is None:
        return 0
    return int(cloud_id)


def _parse_switch_time(raw_value) -> Optional[datetime]:
    if not raw_value:
        return None
    if isinstance(raw_value, datetime):
        dt = raw_value
    elif isinstance(raw_value, str):
        dt = parse_datetime(raw_value.strip())
    else:
        return None
    if dt is None:
        return None
    if timezone.is_naive(dt):
        return timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def _extract_switch_inst_time(switch_inst: dict) -> Optional[datetime]:
    return _parse_switch_time(switch_inst.get("switch_start_time")) or _parse_switch_time(
        switch_inst.get("confirm_check_time")
    )


def _aggregate_switch_hosts(switch_queues: list) -> Dict[str, MongoSwitchHost]:
    switch_hosts: Dict[str, MongoSwitchHost] = {}
    port_latest_by_ip: Dict[str, Dict[int, Tuple[int, str]]] = {}
    for switch_inst in switch_queues:
        switch_ip, switch_id = switch_inst["ip"], int(switch_inst["uid"])
        if not switch_hosts.get(switch_ip):
            cluster = query_cluster_by_hosts_biz([switch_ip], int(switch_inst["app"]), int(switch_inst["cloud_id"]))
            if not cluster:
                logger.info("mongo mongos dbha ignore ip=%s, no cluster", switch_ip)
                continue
            one_cluster, all_ports = cluster[0], []
            for cls_obj in cluster:
                all_ports.extend(cls_obj["cs_ports"])
            cloud_id = one_cluster.get("bk_cloud_id")
            if cloud_id is None:
                cloud_id = int(switch_inst.get("cloud_id") or 0)
            switch_hosts[switch_ip] = MongoSwitchHost(
                bk_biz_id=one_cluster["bk_biz_id"],
                cluster_id=one_cluster["cluster_id"],
                immute_domain=";".join([cls_obj["cluster"] for cls_obj in cluster]),
                cluster_type=one_cluster["cluster_type"],
                instance_type=one_cluster["instance_role"],
                bk_host_id=one_cluster["bk_host_id"],
                cluster_ports=sorted(set(all_ports)),
                ip=switch_ip,
                switch_ports=[],
                sw_max_id=0,
                sw_min_id=0,
                ignore_fix=False,
                sw_result={},
                bk_cloud_id=int(cloud_id),
            )
            port_latest_by_ip[switch_ip] = {}
        current_host = switch_hosts[switch_ip]
        port = switch_inst["port"]
        status = switch_inst["status"]
        port_latest = port_latest_by_ip[switch_ip]
        prev = port_latest.get(port)
        if prev is None or switch_id >= prev[0]:
            port_latest[port] = (switch_id, status)
        inst_time = _extract_switch_inst_time(switch_inst)
        if switch_id > current_host.sw_max_id:
            current_host.sw_max_id = switch_id
        if inst_time is not None and (current_host.sw_latest_time is None or inst_time > current_host.sw_latest_time):
            current_host.sw_latest_time = inst_time
        if current_host.sw_min_id == 0 or switch_id < current_host.sw_min_id:
            current_host.sw_min_id = switch_id

    for switch_ip, current_host in switch_hosts.items():
        port_latest = port_latest_by_ip.get(switch_ip, {})
        current_host.switch_ports = sorted(port_latest.keys())
        sw_result: Dict[str, list] = {}
        for port in current_host.switch_ports:
            _, status = port_latest[port]
            sw_result.setdefault(status, []).append(port)
        current_host.sw_result = sw_result
    return switch_hosts


def host_switch_timeout_eligible(host: MongoSwitchHost) -> bool:
    """所有已见端口都处于终态（success/failed）且并非整机成功时返回 True。"""
    if host_switch_all_success(host):
        return False
    statuses = set((host.sw_result or {}).keys())
    if not statuses:
        return False
    return statuses <= _TERMINAL_SWITCH_STATUSES


def switch_wait_action(host: MongoSwitchHost, start: Optional[float], logged: bool, now: float) -> str:
    """决定等待记录的流转动作。计时起点按 (ip, sw_min_id) 固定，不因状态来回变化或新 uid 重置。

    clear: 已整机成功，清掉等待记录。
    start: 首次看到该 (ip, sw_min_id)，记录起点。
    hold: 继续等待（终态 <= 300s；doing 等非终态 <= 1800s）。
    timeout_new: 终态超时且尚未记 ignore。
    timeout_open_new: 非终态（如 doing）超过硬上限且尚未记 ignore。
    timeout_logged: 已超时且已记 ignore。
    """
    if host_switch_all_success(host):
        return "clear"
    if start is None:
        return "start"
    is_terminal = host_switch_timeout_eligible(host)
    threshold = MONGOS_SWITCH_TERMINAL_WAIT_SECONDS if is_terminal else MONGOS_SWITCH_OPEN_WAIT_SECONDS
    if (now - start) <= threshold:
        return "hold"
    if logged:
        return "timeout_logged"
    return "timeout_new" if is_terminal else "timeout_open_new"


def _wait_entry_key(ip: str, sw_min_id: int) -> str:
    return f"{ip}|{int(sw_min_id)}"


def _parse_wait_entry_key(key: str) -> Tuple[str, int]:
    ip, sep, uid_text = str(key).rpartition("|")
    if not sep:
        return "", 0
    try:
        return ip, int(uid_text)
    except (TypeError, ValueError):
        return ip, 0


def _load_switch_waits() -> Dict[str, dict]:
    raw = ctl.get_ctl_value(MongoAutofixCtlItem.DBHA_WAITS.value, default="")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("mongo mongos dbha waits json corrupted, reset")
        return {}
    if not isinstance(data, dict):
        return {}
    cleaned: Dict[str, dict] = {}
    for key, val in data.items():
        if isinstance(val, dict) and "start" in val:
            try:
                cleaned[str(key)] = {"start": float(val["start"]), "logged": bool(val.get("logged", False))}
            except (TypeError, ValueError):
                continue
    return cleaned


def _cap_switch_waits(waits: Dict[str, dict], max_bytes: int = _MAX_WAITS_JSON_BYTES) -> Dict[str, dict]:
    """将等待状态 JSON 裁剪到上限以内，优先保留 sw_min_id 最小 / 最老的条目，避免钉住游标的主机丢失计时起点。"""
    encoded = json.dumps(waits, separators=(",", ":"), sort_keys=True)
    if len(encoded) <= max_bytes:
        return dict(waits)
    ordered = sorted(
        waits.items(),
        key=lambda item: (_parse_wait_entry_key(item[0])[1], float(item[1].get("start", 0.0)), item[0]),
    )
    trimmed: Dict[str, dict] = {}
    for key, val in ordered:
        candidate = {**trimmed, key: val}
        if len(json.dumps(candidate, separators=(",", ":"), sort_keys=True)) > max_bytes:
            break
        trimmed[key] = val
    return trimmed


def _prune_switch_waits(
    waits: Dict[str, dict], next_id: int, max_bytes: int = _MAX_WAITS_JSON_BYTES
) -> Dict[str, dict]:
    """清理游标已越过（sw_min_id < next_id）的等待条目，并控制总大小不超过字段上限。"""
    kept: Dict[str, dict] = {}
    for key, val in waits.items():
        ip, min_uid = _parse_wait_entry_key(key)
        if not ip or min_uid <= 0 or min_uid < next_id:
            continue
        kept[key] = val
    return _cap_switch_waits(kept, max_bytes=max_bytes)


def _save_switch_waits(waits: Dict[str, dict], max_bytes: int = _MAX_WAITS_JSON_BYTES) -> str:
    capped = _cap_switch_waits(waits, max_bytes=max_bytes)
    payload = json.dumps(capped, separators=(",", ":"), sort_keys=True)
    ctl.set_ctl_value(MongoAutofixCtlItem.DBHA_WAITS.value, payload)
    return payload


def _clear_ip_waits(waits: Dict[str, dict], ip: str) -> None:
    for key in list(waits.keys()):
        entry_ip, _ = _parse_wait_entry_key(key)
        if entry_ip == ip:
            waits.pop(key, None)


def _timeout_ignore_detail(host: MongoSwitchHost, action: str) -> Tuple[str, str]:
    if action == "timeout_open_new":
        return "wait_timeout_open", "open_switch_timeout"
    statuses = set((host.sw_result or {}).keys())
    if statuses == {DBHASwitchResult.SUCC.value}:
        return "wait_timeout", "partial_switch"
    return "wait_timeout", "terminal_failed"


def _acquire_discover_lock() -> Tuple[bool, Optional[str]]:
    """返回 (是否继续执行, 持有者 token)。cache 异常时降级放行但不阻断发现。"""
    token = uuid.uuid4().hex
    try:
        acquired = bool(cache.add(_DISCOVER_MONGOS_LOCK_KEY, token, timeout=_DISCOVER_MONGOS_LOCK_TTL))
        return acquired, (token if acquired else None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("mongo mongos dbha lock acquire fail, proceed without lock err=%s", exc)
        return True, None


def _release_discover_lock(lock_token: Optional[str]) -> None:
    if not lock_token:
        return
    try:
        if cache.get(_DISCOVER_MONGOS_LOCK_KEY) == lock_token:
            cache.delete(_DISCOVER_MONGOS_LOCK_KEY)
    except Exception as exc:  # noqa: BLE001
        logger.warning("mongo mongos dbha lock release fail err=%s", exc)


def _primary_domain(immute_domain: str) -> str:
    return (immute_domain or "").split(";")[0].strip()


def _host_to_candidate(host: MongoSwitchHost) -> HostCandidate:
    machine = None
    if host.bk_host_id:
        machine = (
            Machine.objects.filter(bk_host_id=host.bk_host_id)
            .select_related("bk_city", "bk_city__logical_city")
            .first()
        )
    if machine is None:
        machine = (
            Machine.objects.filter(ip=host.ip, bk_biz_id=host.bk_biz_id)
            .select_related("bk_city", "bk_city__logical_city")
            .first()
        )
    cand = HostCandidate(
        ip=host.ip,
        bk_host_id=host.bk_host_id,
        bk_sub_zone_id=(machine.bk_sub_zone_id if machine else 0) or 0,
        bk_city=_city_name(machine) if machine else "",
        cluster_ids=[host.cluster_id] if host.cluster_id else [],
        names={f"{host.ip}:{port}" for port in (host.cluster_ports or [])} or {host.ip},
    )
    return cand


def _filter_already_handled_mongos(hosts: List[MongoSwitchHost]) -> List[MongoSwitchHost]:
    """在园区/城市熔断与白名单之前剔除已有活跃 Core 或已处理该 sw_max_id 的主机，防止误熔断与忽略表膨胀。"""
    unhandled: List[MongoSwitchHost] = []
    for host in hosts:
        handled = find_handled_mongos_core(
            host.ip,
            sw_max_id=host.sw_max_id,
            sw_latest_time=host.sw_latest_time,
        )
        if handled:
            logger.info(
                "mongo mongos dbha skip handled before gates ip=%s sw_max_id=%s core_id=%s status=%s reason=%s",
                host.ip,
                host.sw_max_id,
                handled["core_id"],
                handled["deal_status"],
                handled["reason"],
            )
            continue
        unhandled.append(host)
    return unhandled


def apply_mongos_mongo_ignore(hosts: List[MongoSwitchHost]) -> List[MongoSwitchHost]:
    """套 Mongo 自愈 ignore：白名单 / 园区城市熔断 / 重启单据屏蔽。不走 Redis ignore。"""
    passed: List[MongoSwitchHost] = []
    candidates: List[HostCandidate] = []
    host_by_key = {}
    for host in hosts:
        domain = _primary_domain(host.immute_domain)
        if not ctl.is_whitelist_allowed(host.bk_biz_id, domain):
            _record_ignore(
                bk_cloud_id=_host_cloud_id(host),
                bk_biz_id=host.bk_biz_id,
                cluster_id=host.cluster_id,
                cluster_type=host.cluster_type,
                immute_domain=domain,
                bk_host_id=host.bk_host_id,
                ip=host.ip,
                ignore_msg="not_in_whitelist",
                dedupe_minutes=_IGNORE_DEDUPE_MINUTES,
            )
            logger.info("mongo mongos ignore whitelist ip=%s domain=%s", host.ip, domain)
            continue
        cand = _host_to_candidate(host)
        host_by_key[(cand.ip, cand.bk_host_id)] = host
        candidates.append(cand)

    if not candidates:
        return []
    candidates = _apply_zone_city_gates(candidates, dedupe_minutes=_IGNORE_DEDUPE_MINUTES)
    candidates = _filter_restart_shielded(candidates, dedupe_minutes=_IGNORE_DEDUPE_MINUTES)
    for cand in candidates:
        host = host_by_key.get((cand.ip, cand.bk_host_id))
        if host:
            passed.append(host)
    return passed


def discover_mongos_dbha_faults() -> List[Ticket]:
    """
    消费 HADB 切换队列中的 mongos，整机切成功后出 PRE。
    ignore 用 Mongo 自愈闸门（白名单 / 园区城市 / 重启屏蔽），不用 Redis ignore。
    """
    if not ctl.is_autofix_enabled():
        logger.info("mongo autofix disabled, skip mongos dbha discover")
        return []

    can_run, lock_token = _acquire_discover_lock()
    if not can_run:
        logger.info("mongo mongos dbha discover skipped, previous run still holds lock")
        return []

    try:
        if not _dbha_cursor_initialized():
            _seed_dbha_cursor()
            logger.info("mongo mongos dbha cursor seeded, skip this round")
            return []

        switch_id = _load_dbha_cursor()
        queues = _query_switch_queue(switch_id)
        if not queues:
            return []

        hosts = _aggregate_switch_hosts(queues)
        mongos_hosts = [h for h in hosts.values() if is_mongos_switch_host(h)]

        waits = _load_switch_waits()
        initial_waits = json.dumps(waits, separators=(",", ":"), sort_keys=True)
        now_ts = time.time()

        tickets: List[Optional[Ticket]] = []
        ready: List[MongoSwitchHost] = []
        for host in mongos_hosts:
            entry_key = _wait_entry_key(host.ip, host.sw_min_id)
            entry = waits.get(entry_key)
            start = entry["start"] if entry else None
            logged = entry["logged"] if entry else False
            action = switch_wait_action(host, start, logged, now_ts)
            if action == "clear":
                _clear_ip_waits(waits, host.ip)
                ready.append(host)
                continue
            if action == "start":
                waits[entry_key] = {"start": now_ts, "logged": False}
            elif action in ("timeout_new", "timeout_open_new"):
                host.ignore_fix = True
                waits[entry_key] = {"start": start, "logged": True}
                ignore_msg, reason = _timeout_ignore_detail(host, action)
                _record_ignore(
                    bk_cloud_id=_host_cloud_id(host),
                    bk_biz_id=host.bk_biz_id,
                    cluster_id=host.cluster_id,
                    cluster_type=host.cluster_type,
                    immute_domain=_primary_domain(host.immute_domain),
                    bk_host_id=host.bk_host_id,
                    ip=host.ip,
                    ignore_msg=ignore_msg,
                    extra={
                        "reason": reason,
                        "cluster_ports": host.cluster_ports,
                        "switch_ports": host.switch_ports,
                        "sw_result": host.sw_result,
                        "sw_min_id": host.sw_min_id,
                        "sw_max_id": host.sw_max_id,
                    },
                    dedupe_minutes=_IGNORE_DEDUPE_MINUTES,
                )
                logger.info(
                    "mongo mongos dbha wait timeout, skip ip=%s msg=%s reason=%s ports=%s result=%s "
                    "sw_min_id=%s sw_max_id=%s",
                    host.ip,
                    ignore_msg,
                    reason,
                    host.switch_ports,
                    host.sw_result,
                    host.sw_min_id,
                    host.sw_max_id,
                )
                continue
            elif action == "timeout_logged":
                host.ignore_fix = True
                continue
            logger.info(
                "mongo mongos dbha wait switch ip=%s ports=%s result=%s sw_min_id=%s sw_max_id=%s",
                host.ip,
                host.switch_ports,
                host.sw_result,
                host.sw_min_id,
                host.sw_max_id,
            )

        next_id = next_mongos_dbha_cursor(switch_id, queues, mongos_hosts)
        # 在出单前先按上限裁剪并保存等待起点，避免中途单据异常丢失计时起点或超长写库报错
        capped_pre_waits = _cap_switch_waits(waits)
        pre_save_payload = json.dumps(capped_pre_waits, separators=(",", ":"), sort_keys=True)
        if pre_save_payload != initial_waits:
            initial_waits = _save_switch_waits(capped_pre_waits)

        ready = _filter_already_handled_mongos(ready)
        ready = apply_mongos_mongo_ignore(ready)
        for host in ready:
            ticket = create_one_mongos_autofix_pre(
                ip=host.ip,
                bk_host_id=host.bk_host_id,
                bk_biz_id=host.bk_biz_id,
                bk_cloud_id=_host_cloud_id(host),
                cluster_id=host.cluster_id,
                cluster_type=host.cluster_type,
                immute_domain=_primary_domain(host.immute_domain),
                sw_max_id=host.sw_max_id,
                sw_latest_time=host.sw_latest_time,
            )
            if ticket:
                tickets.append(ticket)

        # 出单完成后按新游标清理已越过的等待记录并推进游标
        pruned_waits = _prune_switch_waits(waits, next_id)
        if json.dumps(pruned_waits, separators=(",", ":"), sort_keys=True) != initial_waits:
            _save_switch_waits(pruned_waits)
        ctl.set_ctl_value(MongoAutofixCtlItem.DBHA_ID.value, str(next_id))
        created = [t for t in tickets if t]
        logger.info("mongo mongos dbha discover created=%s next_id=%s", len(created), next_id)
        return created
    finally:
        _release_discover_lock(lock_token)
