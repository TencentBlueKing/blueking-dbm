# -*- coding: utf-8 -*-
"""新增失败回退：仅清理本单创建的 ExecHost，并输出待退回主机。"""

import logging

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component

from backend.db_meta.enums import MachineType
from backend.db_meta.exceptions import DBMetaException
from backend.db_meta.models import Machine
from backend.db_services.dbresource.handlers import ResourceHandler
from backend.exec_host.api.decommission import decommission
from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostLeaseStatus, ExecHostStatus
from backend.flow.engine.bamboo.scene.common.machine_os_init import RecycleOutputContext
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.plugins.components.collections.common.exec_host.apply_register import (
    collect_applied_exec_hosts,
    find_active_exec_host_conflict,
    ticket_owned_exec_host_ids,
)
from backend.flow.utils.base.flow_output import FlowOutputHandler
from backend.ticket.constants import TicketType
from backend.ticket.models import Ticket

logger = logging.getLogger("flow")


def _exec_host_busy_for_revoke(exec_host):
    if int(exec_host.used_slots or 0) > 0:
        return True
    return ExecHostLease.objects.filter(exec_host=exec_host, status=ExecHostLeaseStatus.ACQUIRED.value).exists()


def _first_int(*values):
    for value in values:
        if value in (None, ""):
            continue
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            continue
        if parsed:
            return parsed
    return 0


def resolve_source_apply_ticket_id(global_data, kwargs=None):
    """优先读取显式传入的原上架单 ID；缺失或单据不存在时直接失败。"""
    kwargs = kwargs or {}
    global_data = global_data or {}
    ticket_id = _first_int(
        kwargs.get("source_ticket_id"),
        global_data.get("source_ticket_id"),
        kwargs.get("parent_ticket"),
        global_data.get("parent_ticket"),
    )
    if not ticket_id:
        raise DBMetaException(message=_("apply_revoke 缺少原上架单 ID(source_ticket_id/parent_ticket)，停止回退"))
    ticket = Ticket.objects.filter(id=ticket_id).first()
    if not ticket:
        raise DBMetaException(message=_("apply_revoke 找不到原上架单 {}，停止回退").format(ticket_id))
    if ticket.ticket_type != TicketType.EXEC_HOST_APPLY:
        raise DBMetaException(
            message=_("apply_revoke 原单据 {} 类型为 {}，不是执行机上架单，停止回退").format(ticket_id, ticket.ticket_type)
        )
    return ticket_id


def _owned_exec_hosts(owned_ids):
    if not owned_ids:
        return []
    return list(ExecHost.objects.filter(id__in=owned_ids))


def _host_belongs_to_owned(host, owned_hosts, default_cloud_id=0):
    bk_host_id = int(host.get("bk_host_id") or 0)
    ip = host.get("ip")
    bk_cloud_id = int(host.get("bk_cloud_id", default_cloud_id) or 0)
    for exec_host in owned_hosts:
        if bk_host_id and int(exec_host.bk_host_id or 0) == bk_host_id:
            return True
        if exec_host.ip == ip and int(exec_host.bk_cloud_id or 0) == bk_cloud_id:
            return True
    return False


def _foreign_active_machine(bk_host_id, owned_bk_host_ids):
    if not bk_host_id:
        return False
    machine = Machine.objects.filter(bk_host_id=int(bk_host_id)).first()
    if not machine:
        return False
    if machine.machine_type != MachineType.EXEC_HOST.value:
        return False
    return int(bk_host_id) not in owned_bk_host_ids


def collect_recycle_hosts_for_apply_revoke(hosts, owned_ids, default_cloud_id=0):
    """排除其他单据的活跃执行机/Machine，避免把它们交给回收流程挪走。"""
    owned_hosts = _owned_exec_hosts(owned_ids)
    owned_bk_host_ids = {int(item.bk_host_id) for item in owned_hosts if item.bk_host_id}
    recycle_hosts = []
    for host in hosts:
        ip = host.get("ip")
        bk_cloud_id = int(host.get("bk_cloud_id", default_cloud_id) or 0)
        bk_host_id = host.get("bk_host_id")
        if not bk_host_id:
            continue
        conflict = find_active_exec_host_conflict(ip, bk_cloud_id, bk_host_id)
        if conflict and conflict.id not in owned_ids:
            logger.warning(
                "apply_revoke skip foreign active ExecHost id=%s ip=%s bk_host_id=%s",
                conflict.id,
                ip,
                bk_host_id,
            )
            continue
        if conflict and conflict.id in owned_ids and _exec_host_busy_for_revoke(conflict):
            logger.warning("apply_revoke skip busy owned ExecHost id=%s ip=%s", conflict.id, ip)
            continue
        if _foreign_active_machine(bk_host_id, owned_bk_host_ids) and not _host_belongs_to_owned(
            host, owned_hosts, default_cloud_id
        ):
            logger.warning("apply_revoke skip foreign active Machine bk_host_id=%s ip=%s", bk_host_id, ip)
            continue
        recycle_hosts.append(
            {
                "ip": ip,
                "bk_cloud_id": bk_cloud_id,
                "bk_host_id": bk_host_id,
                "remark": host.get("remark") or _("ExecHost apply revoked"),
            }
        )
    return recycle_hosts


class ExecHostApplyRevokeService(BaseService):
    def _execute(self, data, parent_data) -> bool:
        global_data = data.get_one_of_inputs("global_data") or {}
        kwargs = data.get_one_of_inputs("kwargs") or {}
        hosts = collect_applied_exec_hosts(global_data)
        creator = global_data.get("created_by") or ""
        try:
            ticket_id = resolve_source_apply_ticket_id(global_data, kwargs)
        except DBMetaException as err:
            self.log_error(str(err))
            return False
        owned_ids = ticket_owned_exec_host_ids(ticket_id)
        recycle_hosts = []
        cleanup_failed = False
        for exec_host_id in owned_ids:
            exec_host = ExecHost.objects.filter(id=exec_host_id).first()
            if not exec_host or exec_host.status == ExecHostStatus.DESTROYED.value:
                continue
            if _exec_host_busy_for_revoke(exec_host):
                cleanup_failed = True
                self.log_error(
                    _("revoke blocked: ExecHost id={} has active lease or used_slots={}, 请人工处理").format(
                        exec_host.id, exec_host.used_slots
                    )
                )
                continue
            try:
                decommission(exec_host_id=exec_host.id, recycle_hosts=True, updater=creator)
                self.log_info(_("revoke decommission ExecHost id={} ip={}").format(exec_host.id, exec_host.ip))
            except Exception as err:  # pylint: disable=broad-except
                cleanup_failed = True
                self.log_error(_("revoke decommission ExecHost id={} failed: {}").format(exec_host.id, err))

        recycle_hosts = collect_recycle_hosts_for_apply_revoke(
            hosts, owned_ids, default_cloud_id=global_data.get("bk_cloud_id") or 0
        )
        if recycle_hosts:
            try:
                recycle_hosts = ResourceHandler.standardized_resource_host(recycle_hosts)
            except Exception as err:  # pylint: disable=broad-except
                self.log_error(_("standardize recycle hosts failed: {}").format(err))
        FlowOutputHandler(RecycleOutputContext.ToResourceSerializer).insert_data(
            global_data.get("job_root_id") or global_data.get("root_id"), recycle_hosts
        )
        if cleanup_failed:
            self.log_error(_("revoke decommission ExecHost cleanup failed"))
            return False
        return True


class ExecHostApplyRevokeComponent(Component):
    name = __name__
    code = "exec_host_apply_revoke"
    bound_service = ExecHostApplyRevokeService
