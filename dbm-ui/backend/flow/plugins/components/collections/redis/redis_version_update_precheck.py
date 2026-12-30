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
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple, TypeVar

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component
from pipeline.core.flow.activity import Service

import backend.flow.utils.redis.redis_context_dataclass as flow_context
from backend.components import DRSApi
from backend.components.dbconfig.constants import LevelName
from backend.db_meta.enums import ClusterType, InstanceRole, InstanceStatus
from backend.db_meta.models import Cluster
from backend.db_package.models.db_version import DBVersion
from backend.db_services.redis.util import is_predixy_proxy_type, is_twemproxy_proxy_type
from backend.flow.consts import DEFAULT_REDIS_DBNUM, DEFAULT_TWEMPROXY_ADMIN_PORT_EXTRA
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.utils.base.payload_handler import PayloadHandler
from backend.flow.utils.redis.redis_act_playload import query_cluster_dbconf_map
from backend.flow.utils.redis.redis_context_dataclass import CommonContext
from backend.flow.utils.redis.redis_package_resolver import (
    REDIS_PROXY_PKG_TYPES,
    REDIS_STORAGE_PKG_TYPES,
    RedisUpgradePackageResolver,
    RedisUpgradeTargetError,
    db_version_pkg_type,
    load_version_num_map,
    validate_proxy_upgrade,
    validate_storage_upgrade,
    version_num_of,
)
from backend.flow.utils.redis.redis_proxy_util import (
    parse_online_predixy_version,
    parse_online_redis_version,
    parse_online_twemproxy_version,
)

logger = logging.getLogger("flow")

DEFAULT_PRECHECK_PASSWORD_BATCH_SIZE = 200
DEFAULT_PRECHECK_DRS_CHUNK_SIZE = 30
DEFAULT_PRECHECK_DRS_TIMEOUT = 15
DEFAULT_PRECHECK_DRS_RETRY_TIMES = 1
DEFAULT_PRECHECK_MAX_WORKERS = 8

_CMD_PING = "ping"
_CMD_INFO_SERVER = "INFO SERVER"
_CMD_INFO_PROXY = "info Proxy"
_CMD_STATS = "stats"
_CMD_CONFXX_DATABASES = "confxx get databases"

_T = TypeVar("_T")
_R = TypeVar("_R")


@dataclass(frozen=True)
class _InstanceSnap:
    ip: str
    port: int
    status: str
    role: str = ""

    @property
    def address(self) -> str:
        return f"{self.ip}:{self.port}"


@dataclass(frozen=True)
class _ClusterSnap:
    cluster_id: int
    immute_domain: str
    bk_biz_id: int
    bk_cloud_id: int
    cluster_type: str
    major_version: str
    proxies: Tuple[_InstanceSnap, ...]
    storages: Tuple[_InstanceSnap, ...]


@dataclass(frozen=True)
class _DrsChunkTask:
    rpc_kind: str  # "redis" | "twemproxy"
    bk_cloud_id: int
    cluster_id: int
    command: str
    password: str
    addresses: Tuple[str, ...]
    probe_role: str  # "proxy" | "storage" | "databases"


@dataclass
class _PrecheckContext:
    snaps: Dict[int, _ClusterSnap] = field(default_factory=dict)
    proxy_db_versions: Dict[int, DBVersion] = field(default_factory=dict)
    storage_db_versions: Dict[int, DBVersion] = field(default_factory=dict)
    version_num_map: Dict[str, int] = field(default_factory=dict)
    password_cache: Dict[int, Dict] = field(default_factory=dict)
    password_errors: Dict[int, str] = field(default_factory=dict)
    drs_results: Dict[Tuple[int, str, str], str] = field(default_factory=dict)
    drs_errors: Dict[Tuple[int, str, str], str] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)


def parse_positive_int(raw) -> Optional[int]:
    """dbconfig / DRS 的 databases 转正整数. plat 模板 `{{databases}}` 这类占位返回 None."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or "{{" in text:
        return None
    try:
        val = int(text)
    except (TypeError, ValueError):
        return None
    return val if val > 0 else None


def parse_confxx_databases(raw_result: str) -> Optional[int]:
    """解析 `confxx get databases` 返回的 databases 正整数值."""
    if not raw_result:
        return None
    lines = [line.strip() for line in str(raw_result).splitlines() if line.strip()]
    if not lines or lines[0].upper().startswith(("ERR", "-ERR", "NOAUTH", "-NOAUTH")):
        return None
    for idx, line in enumerate(lines):
        if line.lower() == "databases" and idx + 1 < len(lines):
            return parse_positive_int(lines[idx + 1])
    return parse_positive_int(lines[1] if len(lines) >= 2 else lines[0])


def _chunks(items: List[str], size: int) -> Iterable[List[str]]:
    step = max(int(size or DEFAULT_PRECHECK_DRS_CHUNK_SIZE), 1)
    for start in range(0, len(items), step):
        yield items[start : start + step]


def _map_bounded(fn: Callable[[_T], _R], items: Sequence[_T], max_workers: int) -> List[_R]:
    """Run `fn` directly when len<=1, else via a bounded ThreadPoolExecutor."""
    if not items:
        return []
    if len(items) == 1:
        return [fn(items[0])]
    with ThreadPoolExecutor(max_workers=min(max_workers, len(items))) as executor:
        return [future.result() for future in as_completed([executor.submit(fn, item) for item in items])]


def _group_running_by_ip(instances: Iterable[_InstanceSnap]) -> Dict[str, List[_InstanceSnap]]:
    grouped: Dict[str, List[_InstanceSnap]] = defaultdict(list)
    for inst in instances:
        if inst.status == InstanceStatus.RUNNING.value:
            grouped[inst.ip].append(inst)
    return grouped


def _index_target_ips(targets: List[Dict]) -> Dict[int, Set[str]]:
    ips_by_cid: Dict[int, Set[str]] = defaultdict(set)
    for item in targets:
        ips_by_cid[int(item["cluster_id"])].update(item.get("ips") or [])
    return ips_by_cid


def _get_trans_data(data, kwargs: Dict):
    trans_data = data.get_one_of_inputs("trans_data")
    if trans_data is None or trans_data == "${trans_data}":
        dataclass_name = kwargs.get("set_trans_data_dataclass") or CommonContext.__name__
        trans_data = getattr(flow_context, dataclass_name)()
    return trans_data


def _execute_drs_chunk(
    task: _DrsChunkTask, timeout: int, retry_times: int
) -> Tuple[_DrsChunkTask, Dict[str, str], Dict[str, str]]:
    """在 worker 线程内执行单个短超时 DRS chunk, 不触碰 Django ORM."""
    rpc_fn = DRSApi.twemproxy_rpc if task.rpc_kind == "twemproxy" else DRSApi.redis_rpc
    results: Dict[str, str] = {}
    errors: Dict[str, str] = {}
    try:
        resp = rpc_fn(
            {
                "addresses": list(task.addresses),
                "db_num": DEFAULT_REDIS_DBNUM,
                "password": task.password,
                "command": task.command,
                "bk_cloud_id": task.bk_cloud_id,
            },
            timeout=timeout,
            retry_times=retry_times,
        )
    except Exception as exc:
        return task, results, {addr: str(exc) for addr in task.addresses}

    seen: Set[str] = set()
    for item in resp or []:
        addr = item.get("address")
        if not addr:
            continue
        seen.add(addr)
        err_msg = item.get("error_msg") or ""
        raw_res = item.get("result")
        if err_msg:
            errors[addr] = str(err_msg)
        elif raw_res is None or str(raw_res).strip() == "":
            errors[addr] = "empty_result"
        elif str(raw_res).strip().upper().startswith(("ERR ", "-ERR", "NOAUTH", "-NOAUTH")):
            errors[addr] = str(raw_res).strip()
        else:
            results[addr] = str(raw_res)

    for addr in task.addresses:
        if addr not in seen:
            errors[addr] = "missing_response"
    return task, results, errors


def _query_dbconf_databases(snap: _ClusterSnap) -> Tuple[int, Optional[str], Optional[str]]:
    """在 worker 线程内查询单集群 DBConfig databases 项, 不触碰 Django ORM."""
    try:
        conf_map = query_cluster_dbconf_map(
            bk_biz_id=snap.bk_biz_id,
            level_name=LevelName.CLUSTER,
            level_value=snap.immute_domain,
            cluster_type=snap.cluster_type,
            conf_file=snap.major_version,
        )
        return snap.cluster_id, conf_map.get("databases"), None
    except Exception as exc:
        return snap.cluster_id, None, str(exc)


class RedisVersionUpdatePrecheckService(BaseService):
    """Redis 在线版本升级汇总运行态预检节点 (主线程 ORM 预加载 + 批量密码 + 有界并发分片 DRS/DBConfig)."""

    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs") or {}
        trans_data = _get_trans_data(data, kwargs)

        proxy_targets: List[Dict] = list(kwargs.get("proxy_targets") or [])
        storage_targets: List[Dict] = list(kwargs.get("storage_targets") or [])
        databases_check_cluster_ids = sorted({int(cid) for cid in (kwargs.get("databases_check_cluster_ids") or [])})
        targeted_proxy_ips = _index_target_ips(proxy_targets)
        targeted_storage_ips = _index_target_ips(storage_targets)

        all_cluster_ids = (
            {int(cid) for cid in (kwargs.get("cluster_ids") or [])}
            | set(targeted_proxy_ips)
            | set(targeted_storage_ips)
            | set(databases_check_cluster_ids)
        )
        if not all_cluster_ids:
            self.log_info(_("汇总运行态预检无需检查任何集群, 直接放行"))
            data.outputs["trans_data"] = trans_data
            return True

        password_batch_size = int(kwargs.get("password_batch_size") or DEFAULT_PRECHECK_PASSWORD_BATCH_SIZE)
        drs_chunk_size = int(kwargs.get("drs_chunk_size") or DEFAULT_PRECHECK_DRS_CHUNK_SIZE)
        drs_timeout = int(kwargs.get("drs_timeout") or DEFAULT_PRECHECK_DRS_TIMEOUT)
        drs_retry_times = int(kwargs.get("drs_retry_times") or DEFAULT_PRECHECK_DRS_RETRY_TIMES)
        max_workers = max(int(kwargs.get("max_workers") or DEFAULT_PRECHECK_MAX_WORKERS), 1)

        ctx = _PrecheckContext()

        # 1. 主线程批量 ORM 预加载 (worker 线程绝不访问 ORM)
        loaded_clusters = self._preload_metadata(ctx, sorted(all_cluster_ids), proxy_targets, storage_targets)

        # 2. 单次批量拉取全部集群密码
        ctx.password_cache = PayloadHandler.redis_batch_get_cluster_passwords(
            loaded_clusters, chunk_size=password_batch_size, errors_out=ctx.password_errors
        )
        for cid, err in sorted(ctx.password_errors.items()):
            domain = ctx.snaps[cid].immute_domain if cid in ctx.snaps else str(cid)
            ctx.errors.append(_("集群 {} 获取密码失败: {}").format(domain, err))

        # 3. 汇总分片 DRS 探测任务 (合并连通性与版本探测; TendisRedisInstance 跳过 proxy DRS)
        drs_tasks, db_probe_addrs = self._build_drs_tasks(
            ctx, targeted_proxy_ips, targeted_storage_ips, set(databases_check_cluster_ids), drs_chunk_size
        )

        # 4. 有界线程池执行短超时分片 DRS 探测
        self._run_drs_tasks(ctx, drs_tasks, drs_timeout, drs_retry_times, max_workers)
        self._collect_drs_errors(ctx)

        # 5. 校验存储层跨引擎 / 降级 与 接入层无变更
        self._validate_storage_versions(ctx, storage_targets)
        self._validate_proxy_versions(ctx, proxy_targets)

        # 6. 有界并发检查 TendisRedisInstance DBConfig `databases` 一致性并收集 cluster_databases
        cluster_databases = self._validate_and_collect_databases(
            ctx, databases_check_cluster_ids, db_probe_addrs, max_workers
        )

        if ctx.errors:
            self.log_error(
                _("汇总运行态预检失败, 共发现 {} 项异常:\n{}").format(len(ctx.errors), "\n".join(f"  - {msg}" for msg in ctx.errors))
            )
            return False

        if trans_data.cluster_databases is None:
            trans_data.cluster_databases = {}
        trans_data.cluster_databases.update(cluster_databases)
        data.outputs["trans_data"] = trans_data
        self.log_info(
            _("汇总运行态预检通过: 校验集群数={}, DRS分片数={}, 采集databases集群数={}").format(
                len(ctx.snaps), len(drs_tasks), len(cluster_databases)
            )
        )
        return True

    @staticmethod
    def _preload_metadata(
        ctx: _PrecheckContext, all_cluster_ids: List[int], proxy_targets: List[Dict], storage_targets: List[Dict]
    ) -> List[Cluster]:
        loaded_clusters = list(
            Cluster.objects.filter(id__in=all_cluster_ids).prefetch_related(
                "proxyinstance_set__machine", "storageinstance_set__machine"
            )
        )
        clusters_by_id = {c.id: c for c in loaded_clusters}
        for cid in all_cluster_ids:
            cluster = clusters_by_id.get(cid)
            if cluster is None:
                ctx.errors.append(_("集群 {} 不存在").format(cid))
                continue
            proxies = tuple(
                sorted(
                    (_InstanceSnap(p.machine.ip, p.port, p.status) for p in cluster.proxyinstance_set.all()),
                    key=lambda inst: (inst.ip, inst.port),
                )
            )
            storages = tuple(
                sorted(
                    (
                        _InstanceSnap(s.machine.ip, s.port, s.status, s.instance_role)
                        for s in cluster.storageinstance_set.all()
                    ),
                    key=lambda inst: (inst.ip, inst.port),
                )
            )
            ctx.snaps[cid] = _ClusterSnap(
                cluster.id,
                cluster.immute_domain,
                cluster.bk_biz_id,
                cluster.bk_cloud_id,
                cluster.cluster_type,
                cluster.major_version,
                proxies,
                storages,
            )

        def _load_versions(targets: List[Dict], pkg_types, label: str) -> Dict[int, DBVersion]:
            vids = sorted({int(item["db_version_id"]) for item in targets})
            if not vids:
                return {}
            loaded = RedisUpgradePackageResolver(pkg_types).db_versions_by_ids(vids)
            for vid in vids:
                if vid not in loaded:
                    ctx.errors.append(_("{} 目标版本 db_version_id={} 不存在或缺少可用介质").format(label, vid))
            return loaded

        ctx.proxy_db_versions = _load_versions(proxy_targets, REDIS_PROXY_PKG_TYPES, "Proxy")
        ctx.storage_db_versions = _load_versions(storage_targets, REDIS_STORAGE_PKG_TYPES, "Storage")
        if proxy_targets or storage_targets:
            ctx.version_num_map = load_version_num_map()
        return loaded_clusters

    @staticmethod
    def _append_proxy_drs_tasks(
        emit: Callable,
        snap: _ClusterSnap,
        running_proxies: List[_InstanceSnap],
        targeted_proxy_ips: Set[str],
        proxy_pwd: str,
        has_pwd_err: bool,
    ):
        if snap.cluster_type == ClusterType.TendisRedisInstance.value or not running_proxies:
            return
        targeted = [p for p in running_proxies if p.ip in targeted_proxy_ips]
        untargeted = [p for p in running_proxies if p.ip not in targeted_proxy_ips]
        if is_predixy_proxy_type(snap.cluster_type):
            if not has_pwd_err:
                emit(_CMD_INFO_PROXY, [p.address for p in targeted], "proxy", password=proxy_pwd)
                emit(_CMD_PING, [p.address for p in untargeted], "proxy", password=proxy_pwd)
            return
        if is_twemproxy_proxy_type(snap.cluster_type):
            stats_addrs = [f"{p.ip}:{p.port + DEFAULT_TWEMPROXY_ADMIN_PORT_EXTRA}" for p in targeted]
            emit(_CMD_STATS, stats_addrs, "proxy", rpc_kind="twemproxy")
            if not has_pwd_err:
                emit(_CMD_PING, [p.address for p in untargeted], "proxy", password=proxy_pwd)
            return
        if not has_pwd_err:
            emit(_CMD_PING, [p.address for p in running_proxies], "proxy", password=proxy_pwd)

    def _build_drs_tasks(
        self,
        ctx: _PrecheckContext,
        targeted_proxy_ips_by_cluster: Dict[int, Set[str]],
        targeted_storage_ips_by_cluster: Dict[int, Set[str]],
        databases_check_cluster_ids: Set[int],
        drs_chunk_size: int,
    ) -> Tuple[List[_DrsChunkTask], Dict[int, str]]:
        tasks: List[_DrsChunkTask] = []
        db_probe_addr_by_cluster: Dict[int, str] = {}

        for cid, snap in sorted(ctx.snaps.items()):
            running_proxies = [p for p in snap.proxies if p.status == InstanceStatus.RUNNING.value]
            running_storages = [s for s in snap.storages if s.status == InstanceStatus.RUNNING.value]
            if len(running_proxies) < len(snap.proxies):
                ctx.errors.append(
                    _("redis集群 {} 存在 {} 个状态非 running 的 proxy").format(
                        snap.immute_domain, len(snap.proxies) - len(running_proxies)
                    )
                )
            if len(running_storages) < len(snap.storages):
                ctx.errors.append(
                    _("redis集群 {} 存在 {} 个状态非 running 的 redis").format(
                        snap.immute_domain, len(snap.storages) - len(running_storages)
                    )
                )

            targeted_proxy_ips = targeted_proxy_ips_by_cluster.get(cid, set())
            targeted_storage_ips = targeted_storage_ips_by_cluster.get(cid, set())
            for ip in sorted(targeted_proxy_ips - {p.ip for p in running_proxies}):
                ctx.errors.append(_("Redis集群 {} 中没有找到IP为 {} 且运行中的Proxy机器").format(snap.immute_domain, ip))
            for ip in sorted(targeted_storage_ips - {s.ip for s in running_storages}):
                ctx.errors.append(_("redis集群 {} 中没有找到IP为 {} 且运行中的Backend机器").format(snap.immute_domain, ip))

            def emit(cmd: str, addrs: List[str], probe_role: str, rpc_kind: str = "redis", password: str = ""):
                for chunk in _chunks(addrs, drs_chunk_size):
                    tasks.append(
                        _DrsChunkTask(rpc_kind, snap.bk_cloud_id, cid, cmd, password, tuple(chunk), probe_role)
                    )

            has_pwd_err = cid in ctx.password_errors
            pwds = ctx.password_cache.get(cid) or {}
            self._append_proxy_drs_tasks(
                emit, snap, running_proxies, targeted_proxy_ips, pwds.get("redis_proxy_password", ""), has_pwd_err
            )

            redis_pwd = pwds.get("redis_password", "")
            if running_storages and not has_pwd_err:
                targeted_s = [s.address for s in running_storages if s.ip in targeted_storage_ips]
                untargeted_s = [s.address for s in running_storages if s.ip not in targeted_storage_ips]
                emit(_CMD_INFO_SERVER, targeted_s, "storage", password=redis_pwd)
                emit(_CMD_PING, untargeted_s, "storage", password=redis_pwd)

            if cid in databases_check_cluster_ids and snap.cluster_type == ClusterType.TendisRedisInstance.value:
                running_masters = [s for s in running_storages if s.role == InstanceRole.REDIS_MASTER.value]
                if not running_masters:
                    ctx.errors.append(_("集群 {} 未找到运行中的 master 实例, 无法探测 databases").format(snap.immute_domain))
                elif not has_pwd_err:
                    db_probe_addr_by_cluster[cid] = running_masters[0].address
                    emit(_CMD_CONFXX_DATABASES, [running_masters[0].address], "databases", password=redis_pwd)

        return tasks, db_probe_addr_by_cluster

    @staticmethod
    def _run_drs_tasks(
        ctx: _PrecheckContext, tasks: List[_DrsChunkTask], timeout: int, retry_times: int, max_workers: int
    ):
        """并发执行分片 DRS 任务, key=(cluster_id, command, address)."""
        for task, res, errs in _map_bounded(
            lambda t: _execute_drs_chunk(t, timeout=timeout, retry_times=retry_times), tasks, max_workers
        ):
            for addr, val in res.items():
                ctx.drs_results[(task.cluster_id, task.command, addr)] = val
            for addr, msg in errs.items():
                ctx.drs_errors[(task.cluster_id, task.command, addr)] = msg

    @staticmethod
    def _collect_drs_errors(ctx: _PrecheckContext):
        for (cid, cmd, addr), msg in sorted(ctx.drs_errors.items()):
            domain = ctx.snaps[cid].immute_domain if cid in ctx.snaps else str(cid)
            ctx.errors.append(_("集群 {} 实例 {} DRS 执行 '{}' 失败: {}").format(domain, addr, cmd, msg))

    @staticmethod
    def _validate_storage_versions(ctx: _PrecheckContext, storage_targets: List[Dict]):
        for item in storage_targets:
            cid, db_version_id = int(item["cluster_id"]), int(item["db_version_id"])
            snap, db_version = ctx.snaps.get(cid), ctx.storage_db_versions.get(db_version_id)
            if snap is None or db_version is None or cid in ctx.password_errors:
                continue

            vnum = version_num_of(db_version_pkg_type(db_version), version_num_map=ctx.version_num_map)
            running_by_ip = _group_running_by_ip(snap.storages)
            for ip in sorted(set(item.get("ips") or [])):
                versions_seen: List[str] = []
                for inst in running_by_ip.get(ip) or ():
                    key = (cid, _CMD_INFO_SERVER, inst.address)
                    if key in ctx.drs_errors or key not in ctx.drs_results:
                        continue
                    ver = parse_online_redis_version(ctx.drs_results[key])
                    if not ver:
                        ctx.errors.append(_("集群 {} storage 实例 {} 无法解析运行版本").format(snap.immute_domain, inst.address))
                        continue
                    if ver not in versions_seen:
                        versions_seen.append(ver)
                for ver in versions_seen:
                    try:
                        validate_storage_upgrade(
                            db_version, snap.cluster_type, snap.immute_domain, {ip: ver}, version_num=vnum
                        )
                    except RedisUpgradeTargetError as exc:
                        ctx.errors.append(str(exc))

    @staticmethod
    def _validate_proxy_versions(ctx: _PrecheckContext, proxy_targets: List[Dict]):
        for item in proxy_targets:
            cid, db_version_id = int(item["cluster_id"]), int(item["db_version_id"])
            snap, db_version = ctx.snaps.get(cid), ctx.proxy_db_versions.get(db_version_id)
            if snap is None or db_version is None:
                continue
            is_predixy, is_twemproxy = is_predixy_proxy_type(snap.cluster_type), is_twemproxy_proxy_type(
                snap.cluster_type
            )
            if is_predixy and cid in ctx.password_errors:
                continue

            vnum = version_num_of(db_version_pkg_type(db_version), version_num_map=ctx.version_num_map)
            running_by_ip = _group_running_by_ip(snap.proxies)
            ip_versions: Dict[str, str] = {}
            all_parsed = True
            for ip in sorted(set(item.get("ips") or [])):
                instances = running_by_ip.get(ip) or []
                if not instances or not (is_predixy or is_twemproxy):
                    all_parsed = False
                    continue
                inst = instances[0]
                if is_predixy:
                    key, parser = (cid, _CMD_INFO_PROXY, inst.address), parse_online_predixy_version
                else:
                    admin_addr = f"{inst.ip}:{inst.port + DEFAULT_TWEMPROXY_ADMIN_PORT_EXTRA}"
                    key, parser = (cid, _CMD_STATS, admin_addr), parse_online_twemproxy_version

                if key in ctx.drs_errors or key not in ctx.drs_results:
                    all_parsed = False
                    continue
                try:
                    ver = parser(ctx.drs_results[key])
                except Exception:
                    ver = ""
                if not ver:
                    ctx.errors.append(_("集群 {} proxy 实例 {} 无法解析运行版本").format(snap.immute_domain, key[2]))
                    all_parsed = False
                    continue
                ip_versions[ip] = ver

            if all_parsed and ip_versions:
                try:
                    validate_proxy_upgrade(
                        db_version, snap.cluster_type, snap.immute_domain, ip_versions, version_num=vnum
                    )
                except RedisUpgradeTargetError as exc:
                    ctx.errors.append(str(exc))

    @staticmethod
    def _validate_and_collect_databases(
        ctx: _PrecheckContext,
        databases_check_cluster_ids: List[int],
        db_probe_addr_by_cluster: Dict[int, str],
        max_workers: int,
    ) -> Dict[int, int]:
        target_snaps = [
            ctx.snaps[cid]
            for cid in databases_check_cluster_ids
            if cid in ctx.snaps and ctx.snaps[cid].cluster_type == ClusterType.TendisRedisInstance.value
        ]
        if not target_snaps:
            return {}

        dbconf_by_cluster = {
            cid: (raw_val, err)
            for cid, raw_val, err in _map_bounded(_query_dbconf_databases, target_snaps, max_workers)
        }
        cluster_databases: Dict[int, int] = {}
        for snap in target_snaps:
            cid = snap.cluster_id
            raw_dbconf, dbconf_err = dbconf_by_cluster.get(cid, (None, None))
            if dbconf_err:
                ctx.errors.append(_("集群 {} 查询 DBConfig databases 失败: {}").format(snap.immute_domain, dbconf_err))
                continue

            dbconf_val = parse_positive_int(raw_dbconf)
            probe_addr = db_probe_addr_by_cluster.get(cid)
            if cid in ctx.password_errors or not probe_addr:
                continue
            key = (cid, _CMD_CONFXX_DATABASES, probe_addr)
            if key in ctx.drs_errors:
                continue
            raw_drs = ctx.drs_results.get(key, "")
            drs_val = parse_confxx_databases(raw_drs)

            if dbconf_val is None:
                if drs_val is not None:
                    cluster_databases[cid] = drs_val
                continue
            if drs_val is None:
                ctx.errors.append(
                    _("集群 {} DRS redis_databases 缺失或无法转 int({}), dbconfig={}").format(
                        snap.immute_domain, raw_drs, dbconf_val
                    )
                )
            elif drs_val != dbconf_val:
                ctx.errors.append(
                    _("集群 {} databases 不一致: DRS={} dbconfig={}").format(snap.immute_domain, drs_val, dbconf_val)
                )
            else:
                cluster_databases[cid] = drs_val

        return cluster_databases

    def inputs_format(self) -> List:
        return [
            Service.InputItem(name="kwargs", key="kwargs", type="dict", required=True),
            Service.InputItem(name="global_data", key="global_data", type="dict", required=True),
        ]


class RedisVersionUpdatePrecheckComponent(Component):
    name = __name__
    code = "redis_version_update_precheck"
    bound_service = RedisVersionUpdatePrecheckService
