from unittest.mock import patch

import pytest

from backend.ticket.builders import BuilderFactory
from backend.ticket.handler import TicketHandler, _fixed_flow_configs
from backend.ticket.models import TicketFlowsConfig


def test_registered_switches():
    def switches(name):
        return _fixed_flow_configs(BuilderFactory.registry[name])

    assert switches("REDIS_DATACOPY_CHECK_REPAIR") == {"need_manual_confirm": False}
    assert switches("REDIS_BACKUP_AUTO") == {"need_itsm": False, "need_manual_confirm": True}
    # 即使运行时根据单据参数决定是否确认，配置表仍按不可编辑开关的默认值同步。
    assert switches("MYSQL_CHECKSUM") == {"need_itsm": True, "need_manual_confirm": True}


class FixedBuilder:
    group = "redis"
    editable_need_itsm = False
    editable_need_manual_confirm = False
    default_need_itsm = True
    default_need_manual_confirm = False
    default_expire_config = {}


@pytest.mark.parametrize("editable_itsm", [False, True])
@pytest.mark.parametrize("editable_confirm", [False, True])
@pytest.mark.django_db
def test_sync_fixed_flow_configs(editable_itsm, editable_confirm):
    class ExistingBuilder(FixedBuilder):
        editable_need_itsm = editable_itsm
        editable_need_manual_confirm = editable_confirm

    with patch.object(BuilderFactory, "registry", {"NEW": FixedBuilder, "EXISTING": ExistingBuilder}):
        for biz, clusters in [(0, []), (1, []), (1, [123])]:
            TicketFlowsConfig.objects.create(
                ticket_type="EXISTING",
                group="redis",
                bk_biz_id=biz,
                cluster_ids=clusters,
                configs={"need_itsm": False, "need_manual_confirm": True, "extra": {"days": 3}},
            )
        TicketHandler.ticket_flow_config_init()
        created = TicketFlowsConfig.objects.get(ticket_type="NEW")
        assert created.configs["need_itsm"] is True
        assert created.configs["need_manual_confirm"] is False
        rows = TicketFlowsConfig.objects.filter(ticket_type="EXISTING")
        assert rows.count() == 3
        for row in rows:
            assert row.configs == {
                "need_itsm": False if editable_itsm else FixedBuilder.default_need_itsm,
                "need_manual_confirm": True if editable_confirm else FixedBuilder.default_need_manual_confirm,
                "extra": {"days": 3},
            }
        with patch.object(TicketFlowsConfig.objects, "bulk_update") as update:
            TicketHandler.ticket_flow_config_init()
            update.assert_not_called()
