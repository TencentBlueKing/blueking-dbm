# -*- coding: utf-8 -*-
"""申领成功后将执行机转移到平台业务 CMDB 模块。"""

import logging

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component

from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.plugins.components.collections.common.exec_host.apply_register import collect_applied_exec_hosts
from backend.flow.utils.exec_host.cmdb import transfer_exec_hosts_to_platform_module

logger = logging.getLogger("flow")


def collect_applied_exec_host_ids(ticket_data):
    host_ids = []
    for host in collect_applied_exec_hosts(ticket_data):
        bk_host_id = host.get("bk_host_id")
        if bk_host_id:
            host_ids.append(int(bk_host_id))
    return list(dict.fromkeys(host_ids))


class ExecHostApplyTransferService(BaseService):
    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs") or {}
        global_data = data.get_one_of_inputs("global_data") or {}
        ticket_data = {**global_data, **kwargs}
        hosts = collect_applied_exec_hosts(ticket_data)
        if not hosts:
            self.log_error(_("资源申请结果中没有执行机主机"))
            return False

        bk_host_ids = collect_applied_exec_host_ids(ticket_data)
        if len(bk_host_ids) != len(hosts):
            self.log_error(_("执行机申领结果缺少 bk_host_id，无法转移 CMDB 模块"))
            return False

        try:
            bk_biz_id, bk_module_id = transfer_exec_hosts_to_platform_module(bk_host_ids)
        except Exception as err:  # pylint: disable=broad-except
            self.log_error(_("执行机转移到平台业务模块失败: {}").format(err))
            return False

        data.outputs.bk_biz_id = bk_biz_id
        data.outputs.bk_module_id = bk_module_id
        data.outputs.bk_host_ids = bk_host_ids
        self.log_info(
            _("ExecHost transferred to platform module: biz={} module={} hosts={}").format(
                bk_biz_id, bk_module_id, bk_host_ids
            )
        )
        return True


class ExecHostApplyTransferComponent(Component):
    name = __name__
    code = "exec_host_apply_transfer"
    bound_service = ExecHostApplyTransferService
