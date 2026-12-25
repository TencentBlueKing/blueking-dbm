# -*- coding: utf-8 -*-
import pytest

from backend.configuration.models import BizSettings
from backend.db_services.dbresource.constants import RESOURCE_POOL_PUBLIC_TYPE
from backend.flow.engine.bamboo.scene.common.machine_os_init import resolve_recycle_resource_type
from backend.ticket.builders import RecycleCleanMachineParamBuilder
from backend.ticket.builders.common.recycle import (
    MachineIdleCheckParamBuilder,
    RecycleHostDetailSerializer,
    RecycleHostParamBuilder,
    RecycleOldHostFlowBuilder,
)
from backend.ticket.constants import TicketType
from backend.ticket.models import Ticket


def _recycle_ticket(**details):
    payload = {
        "group": "common",
        "cluster_type": "common",
        "parent_ticket": 405,
        "parent_ticket_type": TicketType.EXEC_HOST_DESTROY,
        "recycle_hosts": [
            {
                "ip": "127.0.0.12",
                "bk_cloud_id": 0,
                "bk_host_id": 200112,
                "os_name": "linux",
                "os_type": "1",
            }
        ],
        "immediate_recycle": True,
    }
    payload.update(details)
    return Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.RECYCLE_OLD_HOST,
        creator="admin",
        updater="admin",
        remark="recycle exec host",
        details=payload,
        group="common",
    )


def test_recycle_serializer_accepts_common_group():
    serializer = RecycleHostDetailSerializer(
        data={
            "recycle_hosts": [{"ip": "127.0.0.12", "bk_host_id": 200112, "bk_cloud_id": 0}],
            "group": "common",
            "parent_ticket": 405,
        }
    )
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["group"] == "common"


def test_resolve_recycle_resource_type_maps_common_to_public():
    assert resolve_recycle_resource_type("common") == RESOURCE_POOL_PUBLIC_TYPE
    assert resolve_recycle_resource_type("") == RESOURCE_POOL_PUBLIC_TYPE
    assert resolve_recycle_resource_type("mysql") == "mysql"


@pytest.mark.django_db
def test_recycle_clean_builder_keeps_common_db_type():
    ticket = _recycle_ticket()
    builder = RecycleCleanMachineParamBuilder(ticket)
    params = builder.get_params()
    assert params["ticket_data"]["db_type"] == "common"
    assert params["ticket_data"]["group"] == "common"
    assert params["controller_info"]["func_name"] == "mysql_machine_clear_scene"
    assert params["ticket_data"]["hosts"][0]["ip"] == "127.0.0.12"


@pytest.mark.django_db
def test_recycle_idle_and_pool_builders_keep_common_group():
    ticket = _recycle_ticket()
    idle = MachineIdleCheckParamBuilder(ticket).get_params()["ticket_data"]
    pool = RecycleHostParamBuilder(ticket).get_params()["ticket_data"]
    assert idle["db_type"] == "common"
    assert idle["sa_check_ips"] == ["127.0.0.12"]
    assert pool["db_type"] == "common"
    assert pool["group"] == "common"


@pytest.mark.django_db
def test_recycle_old_host_common_hosting_lookup_does_not_raise():
    ticket = _recycle_ticket()
    builder = RecycleOldHostFlowBuilder(ticket)
    assert builder.check_independent_recycle() in (True, False)
    hosting_biz = BizSettings.get_exact_hosting_biz(ticket.bk_biz_id, "common")
    assert isinstance(hosting_biz, int)
