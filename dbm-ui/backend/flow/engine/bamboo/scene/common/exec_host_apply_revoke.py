# -*- coding: utf-8 -*-
"""执行机新增失败后的主机退回。"""

from django.utils.translation import gettext as _

from backend.flow.engine.bamboo.scene.common.builder import Builder
from backend.flow.engine.revoke.base import RevokeFlowBase
from backend.flow.plugins.components.collections.common.exec_host.apply_revoke import ExecHostApplyRevokeComponent


class ExecHostApplyRevokeFlow(RevokeFlowBase):
    def revoke_flow(self):
        pipeline = Builder(root_id=self.root_id, data=self.data)
        pipeline.add_act(
            act_name=_("退回执行机新增主机"),
            act_component_code=ExecHostApplyRevokeComponent.code,
            kwargs={
                "source_ticket_id": self.data.get("source_ticket_id") or self.data.get("parent_ticket"),
                "parent_ticket": self.data.get("parent_ticket"),
            },
        )
        pipeline.run_pipeline()
