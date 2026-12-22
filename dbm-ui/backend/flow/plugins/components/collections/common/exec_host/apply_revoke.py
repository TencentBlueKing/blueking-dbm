# -*- coding: utf-8 -*-
"""申领失败回退：清理已注册 ExecHost，并输出待退回主机。"""

import logging

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component

from backend.db_services.dbresource.handlers import ResourceHandler
from backend.exec_host.api.decommission import decommission
from backend.exec_host.models import ExecHost, ExecHostStatus
from backend.flow.engine.bamboo.scene.common.machine_os_init import RecycleOutputContext
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.plugins.components.collections.common.exec_host.apply_register import collect_applied_exec_hosts
from backend.flow.utils.base.flow_output import FlowOutputHandler

logger = logging.getLogger("flow")

_ACTIVE = (
    ExecHostStatus.DEPLOYING.value,
    ExecHostStatus.RUNNING.value,
    ExecHostStatus.UNAVAILABLE.value,
    ExecHostStatus.DESTROYING.value,
)


class ExecHostApplyRevokeService(BaseService):
    def _execute(self, data, parent_data) -> bool:
        global_data = data.get_one_of_inputs("global_data") or {}
        hosts = collect_applied_exec_hosts(global_data)
        creator = global_data.get("created_by") or ""
        recycle_hosts = []
        cleanup_failed = False
        for host in hosts:
            ip = host.get("ip")
            bk_cloud_id = host.get("bk_cloud_id", global_data.get("bk_cloud_id") or 0)
            exec_host = (
                ExecHost.objects.filter(ip=ip, bk_cloud_id=bk_cloud_id, status__in=_ACTIVE).order_by("-id").first()
            )
            if exec_host:
                try:
                    decommission(exec_host_id=exec_host.id, recycle_hosts=True, updater=creator)
                    self.log_info(_("revoke decommission ExecHost id={} ip={}").format(exec_host.id, ip))
                except Exception as err:  # pylint: disable=broad-except
                    cleanup_failed = True
                    self.log_error(_("revoke decommission ExecHost id={} failed: {}").format(exec_host.id, err))
            if host.get("bk_host_id"):
                recycle_hosts.append(
                    {
                        "ip": ip,
                        "bk_cloud_id": bk_cloud_id,
                        "bk_host_id": host["bk_host_id"],
                        "remark": host.get("remark") or _("ExecHost apply revoked"),
                    }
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
