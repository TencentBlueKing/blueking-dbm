# -*- coding: utf-8 -*-
"""执行机新增：初始化已申请主机并注册 ExecHost。"""

from typing import Dict, Optional

from django.utils.translation import gettext as _

from backend.flow.engine.bamboo.scene.common.bigdata_common_sub_flow import make_sa_init_act
from backend.flow.engine.bamboo.scene.common.builder import Builder
from backend.flow.plugins.components.collections.common.exec_host.apply_precheck import ExecHostApplyPrecheckComponent
from backend.flow.plugins.components.collections.common.exec_host.apply_register import (
    ExecHostApplyRegisterComponent,
    collect_applied_exec_hosts,
)
from backend.flow.plugins.components.collections.common.exec_host.apply_transfer import ExecHostApplyTransferComponent
from backend.flow.utils.exec_host.cmdb import platform_bk_biz_id


class ExecHostApplyFlow(object):
    def __init__(self, root_id: str, data: Optional[Dict]):
        self.root_id = root_id
        self.data = data or {}

    def run_flow(self):
        pipeline = Builder(root_id=self.root_id, data=self.data)
        hosts = collect_applied_exec_hosts(self.data)
        ips = [host["ip"] for host in hosts]
        pipeline.add_act(
            act_name=_("校验执行机上架冲突"),
            act_component_code=ExecHostApplyPrecheckComponent.code,
            kwargs={
                "bk_cloud_id": self.data.get("bk_cloud_id"),
                "uid": self.data.get("uid"),
                "nodes": self.data.get("nodes") or {},
            },
        )
        sa_init = make_sa_init_act(ips=ips, bk_biz_id=self.data.get("bk_biz_id") or platform_bk_biz_id())
        if sa_init:
            pipeline.add_act(**sa_init)
        pipeline.add_act(
            act_name=_("转移执行机到平台业务模块"),
            act_component_code=ExecHostApplyTransferComponent.code,
            kwargs={
                "nodes": self.data.get("nodes") or {},
                "bk_cloud_id": self.data.get("bk_cloud_id"),
            },
        )
        pipeline.add_act(
            act_name=_("注册执行机"),
            act_component_code=ExecHostApplyRegisterComponent.code,
            kwargs={
                "bk_biz_id": platform_bk_biz_id(),
                "bk_cloud_id": self.data.get("bk_cloud_id"),
                "max_slots": self.data.get("max_slots") or 4,
                "remark": self.data.get("remark") or "",
                "name_prefix": self.data.get("name_prefix") or "exec-host",
                "created_by": self.data.get("created_by") or "",
                "uid": self.data.get("uid"),
                "nodes": self.data.get("nodes") or {},
                "resource_spec": self.data.get("resource_spec") or {},
            },
        )
        pipeline.run_pipeline()
