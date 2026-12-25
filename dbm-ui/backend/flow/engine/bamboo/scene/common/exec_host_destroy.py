# -*- coding: utf-8 -*-
"""执行机下架：元数据 DESTROYED 并写入 recycle_hosts。"""

from typing import Dict, Optional

from django.utils.translation import gettext as _

from backend.exec_host.lifecycle import collect_exec_host_ids
from backend.flow.engine.bamboo.scene.common.builder import Builder
from backend.flow.plugins.components.collections.common.exec_host.destroy_meta import ExecHostDestroyMetaComponent


class ExecHostDestroyFlow(object):
    def __init__(self, root_id: str, data: Optional[Dict]):
        self.root_id = root_id
        self.data = data or {}

    def run_flow(self):
        pipeline = Builder(root_id=self.root_id, data=self.data)
        pipeline.add_act(
            act_name=_("下架执行机"),
            act_component_code=ExecHostDestroyMetaComponent.code,
            kwargs={
                "exec_host_ids": collect_exec_host_ids(self.data),
                "created_by": self.data.get("created_by") or "",
                "uid": self.data.get("uid"),
            },
        )
        pipeline.run_pipeline()
