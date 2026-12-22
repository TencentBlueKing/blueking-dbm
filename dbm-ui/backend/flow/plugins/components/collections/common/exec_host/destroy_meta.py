# -*- coding: utf-8 -*-
"""将已锁定的 ExecHost 标记为 DESTROYED，并即时写入单据 recycle_hosts。"""

import logging

from django.db import transaction
from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component

from backend.db_meta.enums import MachineType
from backend.db_meta.exceptions import DBMetaException
from backend.db_meta.models import Machine
from backend.db_services.dbresource.handlers import ResourceHandler
from backend.db_services.ipchooser.constants import BkOsTypeCode
from backend.exec_host.api.decommission import decommission
from backend.exec_host.lifecycle import assert_exec_host_idle_for_destroy, collect_exec_host_ids
from backend.exec_host.models import ExecHost, ExecHostStatus
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.ticket.models import Ticket

logger = logging.getLogger("flow")

DESTROYED_HOSTS_DETAIL_KEY = "destroyed_exec_hosts"


def ticket_destroyed_exec_hosts(ticket):
    return list((ticket.details or {}).get(DESTROYED_HOSTS_DETAIL_KEY) or [])


def _os_type_from_name(os_name):
    if os_name and "win" in str(os_name).lower():
        return BkOsTypeCode.WINDOWS.value
    return BkOsTypeCode.LINUX.value


def _lookup_exec_host(item):
    exec_host_id = int(item.get("exec_host_id") or 0)
    if exec_host_id:
        exec_host = ExecHost.objects.filter(id=exec_host_id).first()
        if exec_host:
            return exec_host
    bk_host_id = int(item.get("bk_host_id") or 0)
    if bk_host_id:
        return ExecHost.objects.filter(bk_host_id=bk_host_id).order_by("-id").first()
    return None


def _lookup_machine(item, exec_host=None):
    bk_host_id = int(item.get("bk_host_id") or (exec_host.bk_host_id if exec_host else 0) or 0)
    if bk_host_id:
        machine = Machine.objects.filter(bk_host_id=bk_host_id).first()
        if machine:
            return machine
    ip = item.get("ip") or (exec_host.ip if exec_host else "")
    bk_cloud_id = item.get("bk_cloud_id")
    if bk_cloud_id is None and exec_host:
        bk_cloud_id = exec_host.bk_cloud_id
    if ip:
        return Machine.objects.filter(
            ip=ip, bk_cloud_id=int(bk_cloud_id or 0), machine_type=MachineType.EXEC_HOST.value
        ).first()
    return None


def snapshot_destroyed_exec_host(exec_host, bk_host_id=None):
    """销毁前快照回收所需字段；Machine 删除后仍可从 ExecHost 兜底。"""
    machine = _lookup_machine({"bk_host_id": bk_host_id or exec_host.bk_host_id}, exec_host)
    resolved_bk_host_id = int(bk_host_id or exec_host.bk_host_id or (machine.bk_host_id if machine else 0) or 0)
    os_name = ""
    if machine:
        os_name = machine.bk_os_name or ""
    return {
        "exec_host_id": int(exec_host.id),
        "bk_host_id": resolved_bk_host_id,
        "host_id": resolved_bk_host_id,
        "ip": exec_host.ip or (machine.ip if machine else "") or "",
        "bk_cloud_id": int(exec_host.bk_cloud_id or (machine.bk_cloud_id if machine else 0) or 0),
        "os_name": os_name,
        "os_type": _os_type_from_name(os_name),
        "bk_biz_id": int(exec_host.bk_biz_id or 0),
    }


def enrich_destroyed_exec_host(item):
    """兼容旧格式 destroyed_exec_hosts，按 ExecHost / Machine 补齐回收字段。"""
    item = dict(item or {})
    exec_host = _lookup_exec_host(item)
    machine = _lookup_machine(item, exec_host)
    bk_host_id = int(item.get("bk_host_id") or (exec_host.bk_host_id if exec_host else 0) or 0)
    if not bk_host_id and machine:
        bk_host_id = int(machine.bk_host_id or 0)
    ip = item.get("ip") or (exec_host.ip if exec_host else "") or (machine.ip if machine else "") or ""
    if item.get("bk_cloud_id") is not None:
        bk_cloud_id = int(item.get("bk_cloud_id") or 0)
    elif exec_host:
        bk_cloud_id = int(exec_host.bk_cloud_id or 0)
    elif machine:
        bk_cloud_id = int(machine.bk_cloud_id or 0)
    else:
        bk_cloud_id = 0
    os_name = item.get("os_name") or (machine.bk_os_name if machine else "") or ""
    os_type = item.get("os_type") or _os_type_from_name(os_name)
    return {
        "exec_host_id": int(item.get("exec_host_id") or (exec_host.id if exec_host else 0) or 0),
        "bk_host_id": bk_host_id,
        "host_id": int(item.get("host_id") or bk_host_id or 0),
        "ip": ip,
        "bk_cloud_id": bk_cloud_id,
        "os_name": os_name,
        "os_type": str(os_type),
        "bk_biz_id": int(item.get("bk_biz_id") or (exec_host.bk_biz_id if exec_host else 0) or 0),
    }


def recycle_host_record(item):
    enriched = enrich_destroyed_exec_host(item)
    return {
        "bk_host_id": enriched["bk_host_id"],
        "host_id": enriched["host_id"],
        "ip": enriched["ip"],
        "bk_cloud_id": enriched["bk_cloud_id"],
        "os_name": enriched["os_name"],
        "os_type": enriched["os_type"],
        "bk_biz_id": enriched["bk_biz_id"],
    }


def is_recycle_host_complete(host):
    if not host:
        return False
    if not host.get("bk_host_id") or not host.get("ip"):
        return False
    if "bk_cloud_id" not in host or host.get("bk_cloud_id") is None:
        return False
    return bool(host.get("os_type"))


def recycle_hosts_cover_destroyed(ticket):
    destroyed = [enrich_destroyed_exec_host(item) for item in ticket_destroyed_exec_hosts(ticket)]
    needed = {int(item["bk_host_id"]) for item in destroyed if item.get("bk_host_id")}
    if not needed:
        return True
    existing = {
        int(host["bk_host_id"]): host for host in (ticket.details.get("recycle_hosts") or []) if host.get("bk_host_id")
    }
    for bk_host_id in needed:
        host = existing.get(bk_host_id)
        if not is_recycle_host_complete(host):
            return False
    return True


def persist_destroyed_exec_host(ticket_id, exec_host_id, bk_host_id, snapshot=None):
    if not ticket_id:
        return
    with transaction.atomic():
        ticket = Ticket.objects.select_for_update().filter(id=ticket_id).first()
        if not ticket:
            return
        destroyed = ticket_destroyed_exec_hosts(ticket)
        record = enrich_destroyed_exec_host(
            snapshot
            or {
                "exec_host_id": int(exec_host_id),
                "bk_host_id": int(bk_host_id or 0),
            }
        )
        replaced = False
        for index, item in enumerate(destroyed):
            if int(item.get("exec_host_id") or 0) == int(exec_host_id):
                destroyed[index] = {**item, **record}
                replaced = True
                break
        if not replaced:
            destroyed.append(record)
        ticket.update_details(**{DESTROYED_HOSTS_DETAIL_KEY: destroyed})


def rebuild_ticket_recycle_hosts(ticket_id):
    """根据本单已销毁主机列表补齐 recycle_hosts；标准化失败时向上抛出以便重试。"""
    if not ticket_id:
        return []
    ticket = Ticket.objects.filter(id=ticket_id).first()
    if not ticket:
        return []
    if recycle_hosts_cover_destroyed(ticket):
        return ticket.details.get("recycle_hosts") or []
    hosts = [
        recycle_host_record(item)
        for item in ticket_destroyed_exec_hosts(ticket)
        if item.get("bk_host_id") or item.get("exec_host_id")
    ]
    hosts = [host for host in hosts if host.get("bk_host_id")]
    if not hosts:
        return ticket.details.get("recycle_hosts") or []
    new_hosts = ResourceHandler.standardized_resource_host(hosts)
    with transaction.atomic():
        ticket = Ticket.objects.select_for_update().filter(id=ticket_id).first()
        if not ticket:
            return new_hosts
        existing = list(ticket.details.get("recycle_hosts") or [])
        merged_map = {int(host["bk_host_id"]): host for host in existing if host.get("bk_host_id")}
        for host in new_hosts:
            bk_host_id = int(host.get("bk_host_id") or 0)
            if not bk_host_id:
                continue
            current = merged_map.get(bk_host_id)
            if not current or not is_recycle_host_complete(current):
                merged_map[bk_host_id] = host
        merged = list(merged_map.values())
        ticket.update_details(recycle_hosts=merged)
    return merged


def collect_exec_host_destroy_recycle_hosts(ticket_id):
    """按数据库最新 destroyed_exec_hosts 补齐 recycle_hosts，标准化失败时仍回退到已销毁主机。"""
    if not ticket_id:
        return []
    ticket = Ticket.objects.filter(id=ticket_id).first()
    if not ticket:
        return []
    try:
        rebuild_ticket_recycle_hosts(ticket_id)
    except Exception as err:  # pylint: disable=broad-except
        logger.warning("rebuild recycle_hosts for destroy ticket %s failed: %s", ticket_id, err)
    ticket = Ticket.objects.filter(id=ticket_id).first()
    if not ticket:
        return []
    recycle_hosts = list(ticket.details.get("recycle_hosts") or [])
    merged_map = {int(host["bk_host_id"]): host for host in recycle_hosts if host.get("bk_host_id")}
    for item in ticket_destroyed_exec_hosts(ticket):
        fallback = recycle_host_record(item)
        bk_host_id = int(fallback.get("bk_host_id") or 0)
        if not bk_host_id:
            continue
        current = merged_map.get(bk_host_id)
        if not current or not is_recycle_host_complete(current):
            merged_map[bk_host_id] = {**(current or {}), **fallback}
    return list(merged_map.values())


class ExecHostDestroyMetaService(BaseService):
    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs") or {}
        global_data = data.get_one_of_inputs("global_data") or {}
        ticket_data = {**global_data, **kwargs}
        exec_host_ids = collect_exec_host_ids(ticket_data)
        if not exec_host_ids:
            self.log_error(_("执行机下架缺少 exec_host_ids"))
            return False

        creator = ticket_data.get("created_by") or ticket_data.get("creator") or ""
        ticket_id = int(ticket_data.get("uid") or ticket_data.get("ticket_id") or 0)
        try:
            for exec_host_id in exec_host_ids:
                recycled = self._decommission_if_needed(exec_host_id, creator, ticket_id)
                if recycled and ticket_id:
                    rebuild_ticket_recycle_hosts(ticket_id)
            if ticket_id:
                rebuild_ticket_recycle_hosts(ticket_id)
        except Exception as err:  # pylint: disable=broad-except
            self.log_error(_("ExecHost destroy meta failed: {}").format(err))
            return False
        return True

    def _decommission_if_needed(self, exec_host_id, creator, ticket_id):
        with transaction.atomic():
            exec_host = ExecHost.objects.select_for_update().filter(id=exec_host_id).first()
            if not exec_host:
                raise DBMetaException(message=_("执行机 id={} 不存在").format(exec_host_id))
            if exec_host.status == ExecHostStatus.DESTROYED.value:
                recorded_ids = set()
                if ticket_id:
                    ticket = Ticket.objects.filter(id=ticket_id).first()
                    if ticket:
                        recorded_ids = {
                            int(item.get("exec_host_id") or 0) for item in ticket_destroyed_exec_hosts(ticket)
                        }
                if exec_host_id in recorded_ids:
                    self.log_info(_("ExecHost already destroyed by this ticket: id={}").format(exec_host_id))
                    bk_host_id = self._exec_host_bk_host_id(exec_host)
                    return {"bk_host_id": bk_host_id} if bk_host_id else None
                # 非本单销毁的机器跳过，避免重复写入 recycle_hosts。
                self.log_info(_("ExecHost already destroyed: id={}").format(exec_host_id))
                return None
            if exec_host.status != ExecHostStatus.DESTROYING.value:
                raise DBMetaException(message=_("执行机 id={} 未进入下架中状态").format(exec_host_id))
            assert_exec_host_idle_for_destroy(exec_host)
            bk_host_id = self._exec_host_bk_host_id(exec_host)
            snapshot = snapshot_destroyed_exec_host(exec_host, bk_host_id=bk_host_id)
            decommission(exec_host_id=exec_host_id, recycle_hosts=True, updater=creator)
            persist_destroyed_exec_host(ticket_id, exec_host_id, bk_host_id, snapshot=snapshot)
            self.log_info(_("ExecHost decommissioned: id={}").format(exec_host_id))
            if bk_host_id:
                return {"bk_host_id": bk_host_id}
            return {"bk_host_id": 0}

    @staticmethod
    def _exec_host_bk_host_id(exec_host: ExecHost) -> int:
        if exec_host.bk_host_id:
            return int(exec_host.bk_host_id)
        machine = Machine.objects.filter(
            ip=exec_host.ip, bk_cloud_id=exec_host.bk_cloud_id, machine_type=MachineType.EXEC_HOST.value
        ).first()
        return machine.bk_host_id if machine else 0


class ExecHostDestroyMetaComponent(Component):
    name = __name__
    code = "exec_host_destroy_meta"
    bound_service = ExecHostDestroyMetaService
