from unittest.mock import patch

import pytest

from backend.ticket.handler import BuilderFactory, TicketHandler, _fixed_flow_configs
from backend.ticket.models import TicketFlowsConfig


class FixedBuilder:
    group = "redis"
    default_need_itsm = False
    default_need_manual_confirm = True
    default_expire_config = {}

    @property
    def need_itsm(self):
        """固定开启审批。"""
        return True

    @property
    def need_manual_confirm(self):
        return False


class DynamicBuilder(FixedBuilder):
    @property
    def need_itsm(self):
        if self.ticket.details.get("skip"):
            return False
        return True


def test_fixed_flow_configs():
    assert _fixed_flow_configs(FixedBuilder) == {"need_itsm": True, "need_manual_confirm": False}
    assert _fixed_flow_configs(DynamicBuilder) == {"need_manual_confirm": False}
    redis_check = BuilderFactory.registry["REDIS_DATACOPY_CHECK_REPAIR"]
    assert _fixed_flow_configs(redis_check) == {"need_manual_confirm": False}


@pytest.mark.django_db
def test_sync_fixed_flow_configs():
    registry = {"FIXED": FixedBuilder, "DYNAMIC": DynamicBuilder}
    with patch.object(BuilderFactory, "registry", registry):
        for biz, clusters in [(0, []), (1, []), (1, [123])]:
            TicketFlowsConfig.objects.create(
                ticket_type="DYNAMIC",
                group="redis",
                bk_biz_id=biz,
                cluster_ids=clusters,
                configs={"need_itsm": False, "need_manual_confirm": True, "extra": {"days": 3}},
            )
        TicketHandler.ticket_flow_config_init()
        created = TicketFlowsConfig.objects.get(ticket_type="FIXED")
        assert created.configs["need_itsm"] is True
        assert created.configs["need_manual_confirm"] is False
        rows = TicketFlowsConfig.objects.filter(ticket_type="DYNAMIC")
        assert rows.count() == 3
        for row in rows:
            assert row.configs == {"need_itsm": False, "need_manual_confirm": False, "extra": {"days": 3}}
        with patch.object(TicketFlowsConfig.objects, "bulk_update") as update:
            TicketHandler.ticket_flow_config_init()
            update.assert_not_called()
