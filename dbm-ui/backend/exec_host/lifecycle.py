# -*- coding: utf-8 -*-
"""ExecHost 下架前的空闲校验与并发占槽保护。"""

from django.db import transaction
from django.utils.translation import gettext as _

from backend.db_meta.exceptions import DBMetaException
from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostLeaseStatus, ExecHostStatus

_DESTROYABLE_STATUSES = (
    ExecHostStatus.RUNNING.value,
    ExecHostStatus.UNAVAILABLE.value,
    ExecHostStatus.DESTROYING.value,
)
_RESTORABLE_STATUSES = (
    ExecHostStatus.RUNNING.value,
    ExecHostStatus.UNAVAILABLE.value,
)
PREV_STATUS_DETAIL_KEY = "exec_host_prev_status"


def collect_exec_host_ids(details):
    ids = []
    if details.get("exec_host_id"):
        ids.append(int(details["exec_host_id"]))
    for item in details.get("exec_host_ids") or []:
        ids.append(int(item))
    # 保序去重
    seen = set()
    ordered = []
    for host_id in ids:
        if host_id not in seen:
            seen.add(host_id)
            ordered.append(host_id)
    return ordered


def normalize_prev_status_map(prev_status):
    normalized = {}
    for host_id, status in (prev_status or {}).items():
        if status:
            normalized[str(host_id)] = status
    return normalized


def merge_exec_host_prev_status(existing, recorded):
    """重试锁定时保留首次记录的原状态，避免被 destroying 覆盖。"""
    merged = normalize_prev_status_map(existing)
    for host_id, status in normalize_prev_status_map(recorded).items():
        if host_id not in merged and status in _RESTORABLE_STATUSES:
            merged[host_id] = status
    return merged


def assert_exec_host_idle_for_destroy(exec_host: ExecHost):
    if exec_host.status == ExecHostStatus.DESTROYED.value:
        raise DBMetaException(message=_("执行机 id={} 已下架").format(exec_host.id))
    if exec_host.status not in _DESTROYABLE_STATUSES:
        raise DBMetaException(message=_("执行机 id={} 当前状态 {} 不可下架").format(exec_host.id, exec_host.status))
    if int(exec_host.used_slots or 0) > 0:
        raise DBMetaException(message=_("执行机 id={} 仍有占用槽位 used_slots={}").format(exec_host.id, exec_host.used_slots))
    if ExecHostLease.objects.filter(exec_host=exec_host, status=ExecHostLeaseStatus.ACQUIRED.value).exists():
        raise DBMetaException(message=_("执行机 id={} 仍有活跃租约，禁止下架").format(exec_host.id))


def validate_exec_hosts_for_destroy(exec_host_ids):
    if not exec_host_ids:
        raise DBMetaException(message=_("请指定要下架的执行机"))
    hosts = list(ExecHost.objects.filter(id__in=exec_host_ids))
    found = {host.id: host for host in hosts}
    missing = [host_id for host_id in exec_host_ids if host_id not in found]
    if missing:
        raise DBMetaException(message=_("执行机不存在: {}").format(",".join(map(str, missing))))
    for host_id in exec_host_ids:
        host = found[host_id]
        if host.status == ExecHostStatus.DESTROYING.value:
            # 提单阶段不允许对已在下架中的机器重复提单；执行阶段允许重入。
            raise DBMetaException(message=_("执行机 id={} 正在下架中").format(host.id))
        assert_exec_host_idle_for_destroy(host)
    return hosts


def lock_exec_hosts_for_destroy(exec_host_ids, updater=""):
    """原子将目标执行机切到 destroying，阻止新任务占槽。

    返回 (locked_hosts, prev_status)。prev_status 仅记录本次从 running / unavailable
    切入 destroying 的原状态；已是 destroying / destroyed 的机器不覆盖历史记录。
    """
    if not exec_host_ids:
        raise DBMetaException(message=_("请指定要下架的执行机"))
    locked = []
    prev_status = {}
    with transaction.atomic():
        hosts = list(ExecHost.objects.select_for_update().filter(id__in=exec_host_ids).order_by("id"))
        found = {host.id: host for host in hosts}
        missing = [host_id for host_id in exec_host_ids if host_id not in found]
        if missing:
            raise DBMetaException(message=_("执行机不存在: {}").format(",".join(map(str, missing))))
        for host_id in exec_host_ids:
            host = found[host_id]
            if host.status == ExecHostStatus.DESTROYED.value:
                locked.append(host)
                continue
            assert_exec_host_idle_for_destroy(host)
            if host.status != ExecHostStatus.DESTROYING.value:
                prev_status[str(host.id)] = host.status
                host.status = ExecHostStatus.DESTROYING.value
                host.updater = updater or host.updater
                host.save(update_fields=["status", "updater", "update_at"])
            locked.append(host)
    return locked, prev_status


def unlock_exec_hosts_after_destroy_failure(exec_host_ids, updater="", prev_status=None):
    """下架失败且机器仍空闲时，按记录的原状态回滚。

    缺失原状态时保持 destroying，避免把原本 unavailable 的执行机误恢复为 running。
    """
    if not exec_host_ids:
        return
    recorded = normalize_prev_status_map(prev_status)
    with transaction.atomic():
        hosts = list(ExecHost.objects.select_for_update().filter(id__in=exec_host_ids))
        for host in hosts:
            if host.status != ExecHostStatus.DESTROYING.value:
                continue
            busy = (
                int(host.used_slots or 0) > 0
                or ExecHostLease.objects.filter(exec_host=host, status=ExecHostLeaseStatus.ACQUIRED.value).exists()
            )
            if busy:
                continue
            restore_status = recorded.get(str(host.id))
            if restore_status not in _RESTORABLE_STATUSES:
                continue
            host.status = restore_status
            host.updater = updater or host.updater
            host.save(update_fields=["status", "updater", "update_at"])
