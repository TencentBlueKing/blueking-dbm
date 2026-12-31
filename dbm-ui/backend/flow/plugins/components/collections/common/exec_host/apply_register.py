# -*- coding: utf-8 -*-
"""资源池新增成功后注册 ExecHost。"""

import logging

from django.db import transaction
from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component

from backend.db_meta.exceptions import DBMetaException
from backend.db_meta.models import Machine
from backend.exec_host.api.create import create
from backend.exec_host.models import ExecHost, ExecHostStatus
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.utils.exec_host.cmdb import platform_bk_biz_id
from backend.ticket.models import Ticket

logger = logging.getLogger("flow")

_RETRY_REUSABLE_STATUSES = (
    ExecHostStatus.DEPLOYING.value,
    ExecHostStatus.RUNNING.value,
)


def collect_applied_exec_hosts(ticket_data):
    nodes = (ticket_data or {}).get("nodes") or {}
    hosts = nodes.get("exechost") or nodes.get("exec_host") or []
    if isinstance(hosts, dict):
        hosts = [hosts]
    return [host for host in hosts if isinstance(host, dict) and host.get("ip")]


def find_existing_exec_host(ip, bk_cloud_id):
    return (
        ExecHost.objects.filter(ip=ip, bk_cloud_id=bk_cloud_id)
        .exclude(status=ExecHostStatus.DESTROYED.value)
        .order_by("-id")
        .first()
    )


def find_active_exec_host_conflict(ip, bk_cloud_id, bk_host_id=None):
    """查找同 (bk_cloud_id, ip) 或同 bk_host_id 的活跃执行机。"""
    existing = find_existing_exec_host(ip, bk_cloud_id)
    if existing:
        return existing
    if not bk_host_id:
        return None
    return (
        ExecHost.objects.filter(bk_host_id=bk_host_id)
        .exclude(status=ExecHostStatus.DESTROYED.value)
        .order_by("-id")
        .first()
    )


def ticket_owned_exec_host_ids(ticket_id):
    if not ticket_id:
        return set()
    ticket = Ticket.objects.filter(id=ticket_id).first()
    if not ticket:
        return set()
    return {int(host_id) for host_id in (ticket.details.get("exec_host_ids") or [])}


def persist_ticket_exec_host_ids(ticket_id, exec_host_ids):
    if not ticket_id:
        return
    with transaction.atomic():
        ticket = Ticket.objects.select_for_update().filter(id=ticket_id).first()
        if ticket:
            ticket.update_details(exec_host_ids=list(exec_host_ids))


def assert_applied_hosts_available(hosts, ticket_id=0, bk_cloud_id=0):
    """上架前拒绝已存在的活跃执行机；仅本单已登记记录允许同单重试。"""
    owned_ids = ticket_owned_exec_host_ids(ticket_id)
    for host in hosts:
        ip = host["ip"]
        host_cloud_id = int(host.get("bk_cloud_id", bk_cloud_id) or 0)
        existing = find_active_exec_host_conflict(ip, host_cloud_id, host.get("bk_host_id"))
        if not existing:
            continue
        if existing.id in owned_ids and existing.status in _RETRY_REUSABLE_STATUSES:
            continue
        raise DBMetaException(
            message=_("IP {} / bk_host_id {} 已有活跃执行机(id={}, name={}, status={})，禁止改写其环境与 CMDB 归属").format(
                ip, host.get("bk_host_id") or existing.bk_host_id, existing.id, existing.name, existing.status
            )
        )


def extract_host_spec(host, ticket_data=None):
    """从资源池返回主机或单据规格中提取 Machine.spec_id / spec_config。"""
    ticket_data = ticket_data or {}
    spec = host.get("spec") if isinstance(host.get("spec"), dict) else {}
    role_spec = ((ticket_data.get("resource_spec") or {}).get("exechost")) or {}
    spec_id = host.get("spec_id") or spec.get("id") or spec.get("spec_id") or role_spec.get("spec_id") or 0
    spec_config = host.get("spec_config") or spec or role_spec.get("spec_config") or {}
    if not isinstance(spec_config, dict):
        spec_config = {}
    return int(spec_id or 0), spec_config


def persist_machine_spec(ip, bk_cloud_id, spec_id, spec_config):
    """仅在 Machine.spec_id 仍为 0 时回填规格，避免覆盖已有非 0 规格。"""
    if not spec_id:
        return
    Machine.objects.filter(ip=ip, bk_cloud_id=bk_cloud_id, spec_id=0).update(
        spec_id=spec_id, spec_config=spec_config or {}
    )


def is_same_apply_retry(exec_host, ticket_id):
    """仅同单据重试可复用本单已创建的活跃记录。"""
    return exec_host.id in ticket_owned_exec_host_ids(ticket_id) and exec_host.status in _RETRY_REUSABLE_STATUSES


class ExecHostApplyRegisterService(BaseService):
    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs") or {}
        global_data = data.get_one_of_inputs("global_data") or {}
        ticket_data = {**global_data, **kwargs}
        hosts = collect_applied_exec_hosts(ticket_data)
        if not hosts:
            self.log_error(_("资源申请结果中没有执行机主机"))
            return False

        # 无论新增单据来自哪个业务，注册元数据都与 CMDB 平台业务归属保持一致。
        bk_biz_id = platform_bk_biz_id()
        bk_cloud_id = int(ticket_data.get("bk_cloud_id") or 0)
        max_slots = int(ticket_data.get("max_slots") or 4)
        remark = ticket_data.get("remark") or ""
        name_prefix = (ticket_data.get("name_prefix") or "exec-host").strip() or "exec-host"
        creator = ticket_data.get("created_by") or ticket_data.get("creator") or ""
        ticket_id = int(ticket_data.get("uid") or ticket_data.get("ticket_id") or 0)
        created_ids = []
        try:
            with transaction.atomic():
                for host in hosts:
                    ip = host["ip"]
                    host_cloud_id = int(host.get("bk_cloud_id", bk_cloud_id))
                    name = "{}-{}".format(name_prefix, ip)
                    spec_id, spec_config = extract_host_spec(host, ticket_data)
                    existing = find_active_exec_host_conflict(ip, host_cloud_id, host.get("bk_host_id"))
                    if existing:
                        if is_same_apply_retry(existing, ticket_id):
                            persist_machine_spec(ip, host_cloud_id, spec_id, spec_config)
                            Machine.objects.filter(ip=ip, bk_cloud_id=host_cloud_id).update(bk_biz_id=bk_biz_id)
                            created_ids.append(existing.id)
                            persist_ticket_exec_host_ids(ticket_id, created_ids)
                            self.log_info(_("ExecHost register retry reused: id={} ip={}").format(existing.id, ip))
                            continue
                        raise DBMetaException(
                            message=_("IP {} 已有执行机(id={}, name={}, status={})，与本次新增冲突").format(
                                ip, existing.id, existing.name, existing.status
                            )
                        )
                    exec_host = create(
                        bk_biz_id=bk_biz_id,
                        bk_cloud_id=host_cloud_id,
                        name=name,
                        ip=ip,
                        creator=creator,
                        max_slots=max_slots,
                        remark=remark,
                        spec_id=spec_id,
                        spec_config=spec_config,
                    )
                    Machine.objects.filter(ip=ip, bk_cloud_id=host_cloud_id).update(bk_biz_id=bk_biz_id)
                    created_ids.append(exec_host.id)
                    persist_ticket_exec_host_ids(ticket_id, created_ids)
                    self.log_info(_("ExecHost registered: id={} ip={}").format(exec_host.id, ip))
        except Exception as err:  # pylint: disable=broad-except
            self.log_error(_("ExecHost batch register failed: {}").format(err))
            return False

        data.outputs.exec_host_ids = created_ids
        return True


class ExecHostApplyRegisterComponent(Component):
    name = __name__
    code = "exec_host_apply_register"
    bound_service = ExecHostApplyRegisterService
