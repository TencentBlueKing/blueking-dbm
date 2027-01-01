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
import random
import time
from typing import Any, Dict, List, Optional, Tuple

import requests
from django.core.cache import cache
from django.db import OperationalError, transaction

from backend.components import DBPrivManagerApi
from backend.configuration.models import DBAdministrator
from backend.db_meta.api.cluster_state import ClusterStateService
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster, ClusterDBHAExt, ClusterEntry, Machine, StorageInstance
from backend.exceptions import ApiError
from backend.flow.consts import MySQLPrivComponent, UserName
from backend.flow.utils.cc_manage import CcManage

logger = logging.getLogger("root")

# MySQL 瞬态锁冲突错误码及最多尝试次数：1205 Lock wait timeout exceeded（单次已耗时 ~50s），1213 Deadlock found（即时抛出）
DB_LOCK_MAX_ATTEMPTS = {1205: 2, 1213: 3}
DB_LOCK_RETRY_BASE_SECONDS = 0.5

# 仅对可重试的外部接口/网络瞬态异常重试，避免参数错误、权限错误等非瞬态异常无效阻塞
CC_RECYCLE_MAX_ATTEMPTS = 3
CC_RECYCLE_RETRY_BASE_SECONDS = 1.0
CC_RETRYABLE_EXCEPTIONS = (ApiError, requests.RequestException)

# DB 元数据先提交、CC 回收后执行；若 CC 失败后运维在页面重试节点，靠此 24h 待补偿记录自愈
PENDING_CC_CACHE_TTL = 24 * 60 * 60


def _cache_keys(bk_biz_id: int, cluster_id: Optional[int] = None, immute_domain: Optional[str] = None) -> List[str]:
    """待补偿 CC 记录的 key：按 cluster_id（mysql_single_destroy）与按 domain（by_domain / revoke）两个下架入口各一份。"""
    prefix = f"tendbsingle:decommission:pending_cc:{bk_biz_id}"
    keys = []
    if cluster_id is not None:
        keys.append(f"{prefix}:id:{cluster_id}")
    if immute_domain:
        keys.append(f"{prefix}:domain:{immute_domain}")
    return keys


def _save_pending_cc_cleanup(payload: Dict[str, Any]) -> None:
    """同时按 cluster_id 和 immute_domain 写入待补偿 CC 信息，适配不同下架入口的节点重试。"""
    for key in _cache_keys(payload["bk_biz_id"], payload["cluster_id"], payload.get("immute_domain")):
        cache.set(key, payload, timeout=PENDING_CC_CACHE_TTL)


def _clear_pending_cc_cleanup(bk_biz_id: int, cluster_id: int, immute_domain: str) -> None:
    """CC 回收与服务实例清理完成后删除双 key 补偿记录，保证后续重试幂等不重复调 CC。"""
    cache.delete_many(_cache_keys(bk_biz_id, cluster_id, immute_domain))


@transaction.atomic
def _decommission_meta_in_tx(cluster_id: int, machine_ids: List[int]) -> Tuple[List[int], List[int]]:
    """
    在短事务内完成 TenDBSingle 元数据清理（无外部 HTTP 调用；storage.delete 的 pre_delete 信号仍会写 Redis 幂等 SADD）。
    事务内第一条 SQL 即按 bk_host_id 升序锁定 Machine 行，并在删实例后使用 select_for_update() 当前读判断剩余实例，
    确保在 MySQL REPEATABLE READ 隔离级别下单机多集群并发下架严格串行、不残留孤儿 Machine。
    """
    # 1) 必须在任何普通 SELECT 之前先按 bk_host_id 升序锁住 Machine 行：
    #    - 防止单机多集群并发下架时先各自锁 StorageInstance 再互等 Machine 引发 AB-BA 死锁；
    #    - 避免在加锁前提前建立 RR Read View。
    locked_machines = {
        m.bk_host_id: m
        for m in Machine.objects.select_for_update().filter(bk_host_id__in=machine_ids).order_by("bk_host_id")
    }

    # 幂等保护：若集群已被并发或前一次重试删除，直接返回空列表
    cluster = Cluster.objects.filter(id=cluster_id).first()
    if cluster is None:
        return [], []

    storages = list(cluster.storageinstance_set.select_related("machine").all())
    # 兜底：若事务前与事务内之间有新增关联主机，补锁后再删除，避免漏锁
    extra_machine_ids = sorted({s.machine_id for s in storages if s.machine_id not in locked_machines})
    if extra_machine_ids:
        for m in Machine.objects.select_for_update().filter(bk_host_id__in=extra_machine_ids).order_by("bk_host_id"):
            locked_machines[m.bk_host_id] = m

    recycle_host_ids: List[int] = []
    pending_service_insts: List[Tuple[int, int]] = []

    for storage in storages:
        bk_host_id = storage.machine_id
        bk_instance_id = storage.bk_instance_id
        storage.delete(keep_parents=True)
        # RR 隔离级别下必须用 select_for_update() 当前读判断剩余实例，避免读到旧 Read View 导致漏删 Machine
        if not StorageInstance.objects.select_for_update().filter(machine_id=bk_host_id).exists():
            # pop 避免单集群在同机挂多个实例时重复删除同一 Machine
            machine = locked_machines.pop(bk_host_id, None)
            if machine is not None:
                machine.delete(keep_parents=True)
                recycle_host_ids.append(bk_host_id)
        else:
            pending_service_insts.append((bk_host_id, bk_instance_id))

    # 主机已进入待回收时，CC 转移模块会自动删除其服务实例，过滤掉避免重复调用 delete_service_instance
    recycle_host_id_set = set(recycle_host_ids)
    del_service_inst_ids = [
        inst_id for host_id, inst_id in pending_service_insts if host_id not in recycle_host_id_set
    ]

    for ce in ClusterEntry.objects.filter(cluster=cluster).all():
        ce.delete(keep_parents=True)

    # 删除dbha配置信息
    ClusterDBHAExt.objects.filter(cluster=cluster).delete()

    # 删除集群状态
    ClusterStateService.clear(cluster.id)

    # 删除集群在bkcc对应的模块
    # cc_manage.delete_cluster_modules(db_type=DBType.MySQL.value, cluster=cluster)
    cluster.delete(keep_parents=True)

    return recycle_host_ids, del_service_inst_ids


def _retry(fn, retry_on, max_attempts_of, base_seconds: float, what: str):
    """指数退避重试：仅对 retry_on 异常重试，次数由 max_attempts_of(exc) 决定；最终仍失败则原样上抛。"""
    attempt = 1
    while True:
        try:
            return fn()
        except retry_on as exc:
            max_attempts = max_attempts_of(exc)
            if attempt >= max_attempts:
                if max_attempts > 1:
                    logger.error("tendbsingle decommission %s failed after %s attempts: %s", what, max_attempts, exc)
                raise
            delay = base_seconds * (2 ** (attempt - 1)) + random.uniform(0, 0.5)
            logger.warning(
                "tendbsingle decommission %s failed (attempt=%s/%s), retry in %.2fs: %s",
                what,
                attempt,
                max_attempts,
                delay,
                exc,
            )
            time.sleep(delay)
            attempt += 1


def _decommission_meta_with_retry(cluster_id: int, machine_ids: List[int]) -> Tuple[List[int], List[int]]:
    """吸收高并发演练/定时任务偶发的 1205 锁等待超时与 1213 死锁，非锁冲突异常直接上抛。"""
    return _retry(
        lambda: _decommission_meta_in_tx(cluster_id, machine_ids),
        OperationalError,
        lambda exc: DB_LOCK_MAX_ATTEMPTS.get(exc.args[0] if exc.args else None, 1),
        DB_LOCK_RETRY_BASE_SECONDS,
        f"db lock conflict (cluster_id={cluster_id})",
    )


def _recycled_host_properties(bk_biz_id: int, cluster_type: str) -> Dict[str, Any]:
    """Machine 已删除后无法再从库里取 dbm_meta 和维护人，由下架路径显式给出要写到 CC 的属性。"""
    properties: Dict[str, Any] = {"dbm_meta": []}
    if not cluster_type:
        return properties
    db_type = ClusterType.cluster_type_to_db_type(cluster_type)
    biz_dba = DBAdministrator.get_biz_db_type_admins(bk_biz_id=bk_biz_id, db_type=db_type)
    if not biz_dba:
        return properties
    properties["operator"] = biz_dba[0]
    properties["bk_bak_operator"] = biz_dba[1] if len(biz_dba) > 1 else biz_dba[0]
    return properties


def _recycle_hosts_with_retry(cc_manage: CcManage, bk_host_ids: List[int], properties: Dict[str, Any]) -> None:
    """事务提交后回收 CC 主机：对偶发 CC/网络抖动做有限次退避重试，降低进入补偿路径的概率。"""
    _retry(
        lambda: cc_manage.recycle_host(bk_host_ids, properties=properties),
        CC_RETRYABLE_EXCEPTIONS,
        lambda exc: CC_RECYCLE_MAX_ATTEMPTS,
        CC_RECYCLE_RETRY_BASE_SECONDS,
        f"recycle_host (bk_host_ids={bk_host_ids})",
    )


def _resolve_candidate_payload(payload: Dict[str, Any]) -> None:
    """
    候选记录（事务提交后、精确记录写入前进程崩溃留下）：按库中现状推导出精确的待回收主机与待删服务实例。
    Machine 已不存在的候选主机需回收；主机仍在但 StorageInstance 已被删的实例需删服务实例。
    """
    host_ids = payload.get("candidate_host_ids") or []
    existing = set(Machine.objects.filter(bk_host_id__in=host_ids).values_list("bk_host_id", flat=True))
    recycle_host_ids = [h for h in host_ids if h not in existing]
    recycle_set = set(recycle_host_ids)
    del_service_inst_ids = [
        inst_id
        for host_id, inst_id in payload.get("candidate_instances") or []
        if host_id not in recycle_set and not StorageInstance.objects.filter(bk_instance_id=inst_id).exists()
    ]
    payload.update(precise=True, recycle_host_ids=recycle_host_ids, del_service_inst_ids=del_service_inst_ids)


def _execute_pending_cc_cleanup(payload: Dict[str, Any]) -> None:
    if not payload.get("precise", True):
        _resolve_candidate_payload(payload)
    cc_manage = CcManage(payload["bk_biz_id"], payload["cluster_type"])
    recycle_host_ids = payload.get("recycle_host_ids") or []
    del_service_inst_ids = payload.get("del_service_inst_ids") or []

    if recycle_host_ids:
        properties = _recycled_host_properties(payload["bk_biz_id"], payload.get("cluster_type") or "")
        _recycle_hosts_with_retry(cc_manage, recycle_host_ids, properties)

    # 保持逐实例调用语义，避免单个不存在的 bk_instance_id 导致整批服务实例清理被异常吞掉
    for bk_instance_id in del_service_inst_ids:
        cc_manage.delete_service_instance(bk_instance_ids=[bk_instance_id])

    _clear_pending_cc_cleanup(payload["bk_biz_id"], payload["cluster_id"], payload.get("immute_domain", ""))


def compensate_pending_cc_cleanup(
    bk_biz_id: int, cluster_id: Optional[int] = None, immute_domain: Optional[str] = None
) -> bool:
    """
    当 DB 元数据已提交删除、但后续 CC 回收失败并在节点重试时触发补偿执行。
    返回 True 表示存在待补偿记录并已完成补跑，False 表示无待补偿记录（幂等完成）。
    """
    payload = None
    for key in _cache_keys(bk_biz_id, cluster_id, immute_domain):
        payload = cache.get(key)
        if payload:
            break
    if not payload:
        return False

    logger.info(
        "compensate tendbsingle decommission pending CC cleanup: cluster_id=%s, domain=%s, recycle_host_ids=%s",
        payload.get("cluster_id"),
        payload.get("immute_domain"),
        payload.get("recycle_host_ids"),
    )
    _execute_pending_cc_cleanup(payload)
    return True


def decommission(cluster: Cluster):
    """
    下架 TenDBSingle 集群元数据，拆分为「事务外清密码 -> 短事务删元数据 -> 事务外回收 CC」三段，
    解决原实现持 InnoDB 锁等待外部 HTTP 导致并发下频繁触发 1205 Lock wait timeout 的问题。
    """
    storages = list(cluster.storageinstance_set.select_related("machine").all())
    # 提前收集待锁定的 bk_host_id，确保事务内第一条 SQL 即加 Machine 行锁
    machine_ids = sorted({s.machine_id for s in storages})

    # 1. 事务外提前删除存储在密码服务的密码元信息，避免在 DB 事务中等待外部 HTTP 请求
    for storage in storages:
        DBPrivManagerApi.delete_password(
            {
                "instances": [{"ip": storage.machine.ip, "port": storage.port, "bk_cloud_id": cluster.bk_cloud_id}],
                "users": [{"username": UserName.ADMIN.value, "component": MySQLPrivComponent.MYSQL.value}],
            }
        )

    # 2. 事务前先写「候选」待补偿记录：事务内才能确定哪些主机会被回收，
    #    若提交后、写精确记录前进程崩溃，补偿时按库中现状推导（见 _resolve_candidate_payload）
    payload = {
        "bk_biz_id": cluster.bk_biz_id,
        "cluster_id": cluster.id,
        "immute_domain": cluster.immute_domain,
        "cluster_type": cluster.cluster_type,
        "precise": False,
        "candidate_host_ids": machine_ids,
        "candidate_instances": [(s.machine_id, s.bk_instance_id) for s in storages],
    }
    _save_pending_cc_cleanup(payload)

    # 3. 短事务内完成元数据清理（无外部 HTTP 调用），缩短 InnoDB 持锁时间
    try:
        recycle_host_ids, del_service_inst_ids = _decommission_meta_with_retry(cluster.id, machine_ids)
    except Exception:
        # 事务已回滚、集群仍在，重跑即可，候选记录作废
        _clear_pending_cc_cleanup(cluster.bk_biz_id, cluster.id, cluster.immute_domain)
        raise

    # 4. 事务提交后覆盖为精确记录，再执行 CC 回收主机或逐个删除服务实例
    if recycle_host_ids or del_service_inst_ids:
        payload.update(precise=True, recycle_host_ids=recycle_host_ids, del_service_inst_ids=del_service_inst_ids)
        _save_pending_cc_cleanup(payload)
        _execute_pending_cc_cleanup(payload)
    else:
        _clear_pending_cc_cleanup(cluster.bk_biz_id, cluster.id, cluster.immute_domain)
