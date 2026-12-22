# -*- coding: utf-8 -*-
"""将已锁定的 ExecHost 标记为 DESTROYED，并写入单据 recycle_hosts。"""

import logging

from django.db import transaction
from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component

from backend.db_meta.enums import MachineType
from backend.db_meta.exceptions import DBMetaException
from backend.db_meta.models import Machine
from backend.db_services.dbresource.handlers import ResourceHandler
from backend.exec_host.api.decommission import decommission
from backend.exec_host.lifecycle import assert_exec_host_idle_for_destroy, collect_exec_host_ids
from backend.exec_host.models import ExecHost, ExecHostStatus
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.ticket.models import Ticket

logger = logging.getLogger("flow")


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
        recycle_hosts = []
        for exec_host_id in exec_host_ids:
            recycled = self._decommission_if_needed(exec_host_id, creator)
            if recycled:
                recycle_hosts.append(recycled)

        if ticket_id and recycle_hosts:
            self._add_ticket_recycle_hosts(ticket_id, recycle_hosts)
        return True

    def _decommission_if_needed(self, exec_host_id, creator):
        with transaction.atomic():
            exec_host = ExecHost.objects.select_for_update().filter(id=exec_host_id).first()
            if not exec_host:
                raise DBMetaException(message=_("执行机 id={} 不存在").format(exec_host_id))
            if exec_host.status == ExecHostStatus.DESTROYED.value:
                # 并发或重试下架已 DESTROYED 机器时跳过，避免重复写入 recycle_hosts。
                self.log_info(_("ExecHost already destroyed: id={}").format(exec_host_id))
                return None
            if exec_host.status != ExecHostStatus.DESTROYING.value:
                raise DBMetaException(message=_("执行机 id={} 未进入下架中状态").format(exec_host_id))
            assert_exec_host_idle_for_destroy(exec_host)
            bk_host_id = self._exec_host_bk_host_id(exec_host)
            decommission(exec_host_id=exec_host_id, recycle_hosts=True, updater=creator)
            self.log_info(_("ExecHost decommissioned: id={}").format(exec_host_id))
            if bk_host_id:
                return {"bk_host_id": bk_host_id}
            return None

    @staticmethod
    def _exec_host_bk_host_id(exec_host: ExecHost) -> int:
        if exec_host.bk_host_id:
            return int(exec_host.bk_host_id)
        machine = Machine.objects.filter(
            ip=exec_host.ip, bk_cloud_id=exec_host.bk_cloud_id, machine_type=MachineType.EXEC_HOST.value
        ).first()
        return machine.bk_host_id if machine else 0

    def _add_ticket_recycle_hosts(self, ticket_id: int, hosts: list):
        try:
            new_hosts = ResourceHandler.standardized_resource_host(hosts)
        except Exception as err:  # pylint: disable=broad-except
            self.log_error(_("ExecHost recycled but not added to ticket {} recycle_hosts: {}").format(ticket_id, err))
            return
        with transaction.atomic():
            ticket = Ticket.objects.select_for_update().filter(id=ticket_id).first()
            if not ticket:
                return
            existing = ticket.details.get("recycle_hosts") or []
            seen = {host["bk_host_id"] for host in existing}
            merged = list(existing)
            for host in new_hosts:
                if host["bk_host_id"] not in seen:
                    merged.append(host)
                    seen.add(host["bk_host_id"])
            ticket.update_details(recycle_hosts=merged)
        self.log_info(_("ExecHost recycle_hosts added to ticket {}").format(ticket_id))


class ExecHostDestroyMetaComponent(Component):
    name = __name__
    code = "exec_host_destroy_meta"
    bound_service = ExecHostDestroyMetaService
