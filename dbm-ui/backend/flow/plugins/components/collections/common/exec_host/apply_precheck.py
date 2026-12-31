# -*- coding: utf-8 -*-
"""上架前校验：拒绝已存在的活跃执行机，避免 SA/CMDB 误改他单资源。"""

import logging

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component

from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.plugins.components.collections.common.exec_host.apply_register import (
    assert_applied_hosts_available,
    collect_applied_exec_hosts,
)

logger = logging.getLogger("flow")


class ExecHostApplyPrecheckService(BaseService):
    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs") or {}
        global_data = data.get_one_of_inputs("global_data") or {}
        ticket_data = {**global_data, **kwargs}
        hosts = collect_applied_exec_hosts(ticket_data)
        if not hosts:
            self.log_error(_("资源申请结果中没有执行机主机"))
            return False
        ticket_id = int(ticket_data.get("uid") or ticket_data.get("ticket_id") or 0)
        bk_cloud_id = int(ticket_data.get("bk_cloud_id") or 0)
        try:
            assert_applied_hosts_available(hosts, ticket_id=ticket_id, bk_cloud_id=bk_cloud_id)
        except Exception as err:  # pylint: disable=broad-except
            self.log_error(_("执行机上架前置冲突校验失败: {}").format(err))
            return False
        self.log_info(_("ExecHost apply precheck passed: hosts={}").format(len(hosts)))
        return True


class ExecHostApplyPrecheckComponent(Component):
    name = __name__
    code = "exec_host_apply_precheck"
    bound_service = ExecHostApplyPrecheckService
