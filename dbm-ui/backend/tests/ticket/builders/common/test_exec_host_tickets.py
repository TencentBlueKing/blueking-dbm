# -*- coding: utf-8 -*-
import copy
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from rest_framework.exceptions import ValidationError

from backend import env
from backend.db_dirty.models import MachineEvent
from backend.db_meta.constants import AppManagedStatus
from backend.db_meta.enums import AccessLayer, ClusterType, MachineType
from backend.db_meta.exceptions import DBMetaException
from backend.db_meta.models import AppCache, BKCity, LogicalCity, Machine
from backend.exec_host.allocator import ExecHostAllocator
from backend.exec_host.exceptions import ExecHostNotAvailableException
from backend.exec_host.lifecycle import (
    lock_exec_hosts_for_destroy,
    unlock_exec_hosts_after_destroy_failure,
    validate_exec_hosts_for_destroy,
)
from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostLeaseStatus, ExecHostStatus
from backend.flow.engine.controller.base import BaseController
from backend.flow.plugins.components.collections.common.exec_host.apply_register import collect_applied_exec_hosts
from backend.iam_app.dataclass import ActionEnum
from backend.iam_app.handlers.drf_perm.ticket import create_ticket_permission
from backend.tests.mock_data.components import cc
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.common.exec_host import (
    ExecHostApplyDetailSerializer,
    ExecHostApplyResourceParamBuilder,
    ExecHostDestroyDetailSerializer,
    ExecHostDestroyFlowParamBuilder,
)
from backend.ticket.builders.common.recycle import CalcRecycleApplyHostParamBuilder
from backend.ticket.constants import FlowType, TicketFlowStatus, TicketStatus, TicketType
from backend.ticket.flow_manager.manager import TicketFlowManager
from backend.ticket.flow_manager.resource import ResourceApplyFlow
from backend.ticket.handler import TicketHandler
from backend.ticket.models import Flow, Ticket, TicketFlowsConfig


def _create_host(**kwargs):
    defaults = {
        "name": "exec-host-127.0.0.1",
        "bk_biz_id": int(env.DBA_APP_BK_BIZ_ID),
        "bk_cloud_id": 0,
        "bk_host_id": 200101,
        "status": ExecHostStatus.RUNNING.value,
        "ip": "127.0.0.1",
        "max_slots": 4,
        "used_slots": 0,
    }
    defaults.update(kwargs)
    return ExecHost.objects.create(**defaults)


APPLY_CONTEXT = {"ticket_type": TicketType.EXEC_HOST_APPLY, "bk_biz_id": 3}
DESTROY_CONTEXT = {"ticket_type": TicketType.EXEC_HOST_DESTROY, "bk_biz_id": 3}


def _ensure_managed_biz():
    AppCache.objects.update_or_create(
        bk_biz_id=3,
        defaults={"bk_biz_name": "biz", "db_app_abbr": "biz", "status": AppManagedStatus.MANAGED.value},
    )


@pytest.mark.django_db
def test_apply_serializer_requires_resource_pool_spec():
    _ensure_managed_biz()
    serializer = ExecHostApplyDetailSerializer(
        data={"bk_cloud_id": 0, "resource_spec": {"exechost": {"spec_id": 1, "count": 2}}, "max_slots": 8},
        context=APPLY_CONTEXT,
    )
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["ip_source"] == "resource_pool"
    assert serializer.validated_data["resource_spec"]["exechost"]["count"] == 2
    assert serializer.validated_data["resource_type"] == "PUBLIC"


@pytest.mark.django_db
def test_apply_serializer_allows_platform_biz_without_managed_appcache():
    platform_biz = int(env.DBA_APP_BK_BIZ_ID)
    AppCache.objects.filter(bk_biz_id=platform_biz).delete()
    serializer = ExecHostApplyDetailSerializer(
        data={"bk_cloud_id": 0, "resource_spec": {"exechost": {"spec_id": 1, "count": 1}}},
        context={"ticket_type": TicketType.EXEC_HOST_APPLY, "bk_biz_id": platform_biz},
    )
    assert serializer.is_valid(), serializer.errors


@pytest.mark.django_db
def test_apply_serializer_rejects_manual_hosts():
    _ensure_managed_biz()
    serializer = ExecHostApplyDetailSerializer(
        data={
            "bk_cloud_id": 0,
            "ip_source": "manual_input",
            "resource_spec": {"exechost": {"hosts": [{"ip": "127.0.0.1"}]}},
        },
        context=APPLY_CONTEXT,
    )
    assert not serializer.is_valid()


@pytest.mark.django_db
def test_apply_serializer_rejects_missing_count():
    _ensure_managed_biz()
    serializer = ExecHostApplyDetailSerializer(
        data={"bk_cloud_id": 0, "resource_spec": {"exechost": {"spec_id": 1}}},
        context=APPLY_CONTEXT,
    )
    assert not serializer.is_valid()


@pytest.mark.django_db
def test_apply_resource_builder_fetch_params_shape():
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={
            "bk_cloud_id": 0,
            "ip_source": "resource_pool",
            "resource_spec": {"exechost": {"spec_id": 1, "count": 2}},
        },
    )
    builder = ExecHostApplyResourceParamBuilder(ticket)
    params = builder.get_params()
    assert params["resource_spec"]["exechost"]["count"] == 2
    assert params["bk_cloud_id"] == 0
    hosts = collect_applied_exec_hosts({"nodes": {"exechost": [{"ip": "127.0.0.1", "bk_host_id": 200101}]}})
    assert hosts[0]["ip"] == "127.0.0.1"
    flow = Flow.objects.create(ticket=ticket, flow_type=FlowType.RESOURCE_APPLY.value, details=params)
    apply_params = ResourceApplyFlow(flow).fetch_apply_params(params)
    assert apply_params
    assert apply_params[0]["bk_cloud_id"] == 0
    assert sum(item["count"] for item in apply_params) == 2
    assert params["resource_type"] == "PUBLIC"


@pytest.mark.django_db
def test_destroy_serializer_rejects_used_slots():
    host = _create_host(used_slots=1)
    serializer = ExecHostDestroyDetailSerializer(data={"exec_host_id": host.id}, context=DESTROY_CONTEXT)
    with pytest.raises(ValidationError):
        serializer.is_valid(raise_exception=True)


@pytest.mark.django_db
def test_destroy_serializer_rejects_active_lease():
    host = _create_host()
    ExecHostLease.objects.create(
        exec_host=host,
        root_id="aabbccddeeff00",
        cluster_id=1,
        status=ExecHostLeaseStatus.ACQUIRED.value,
    )
    serializer = ExecHostDestroyDetailSerializer(data={"exec_host_ids": [host.id]}, context=DESTROY_CONTEXT)
    with pytest.raises(ValidationError):
        serializer.is_valid(raise_exception=True)


@pytest.mark.django_db
def test_destroy_lock_blocks_concurrent_acquire():
    host = _create_host()
    lock_exec_hosts_for_destroy([host.id], updater="admin")
    host.refresh_from_db()
    assert host.status == ExecHostStatus.DESTROYING.value
    with pytest.raises(ExecHostNotAvailableException):
        ExecHostAllocator.acquire(
            bk_cloud_id=0,
            region="",
            root_id="11223344556677",
            exec_host_id=host.id,
        )


@pytest.mark.django_db
def test_destroy_unlock_restores_running_when_idle():
    host = _create_host(status=ExecHostStatus.DESTROYING.value)
    unlock_exec_hosts_after_destroy_failure(
        [host.id], updater="admin", prev_status={str(host.id): ExecHostStatus.RUNNING.value}
    )
    host.refresh_from_db()
    assert host.status == ExecHostStatus.RUNNING.value


@pytest.mark.django_db
def test_destroy_unlock_restores_unavailable_when_idle():
    host = _create_host(
        ip="127.0.0.5",
        name="exec-host-127.0.0.5",
        bk_host_id=200105,
        status=ExecHostStatus.UNAVAILABLE.value,
    )
    _, prev_status = lock_exec_hosts_for_destroy([host.id], updater="admin")
    host.refresh_from_db()
    assert host.status == ExecHostStatus.DESTROYING.value
    assert prev_status[str(host.id)] == ExecHostStatus.UNAVAILABLE.value
    unlock_exec_hosts_after_destroy_failure([host.id], updater="admin", prev_status=prev_status)
    host.refresh_from_db()
    assert host.status == ExecHostStatus.UNAVAILABLE.value


@pytest.mark.django_db
def test_destroy_unlock_keeps_destroying_when_prev_status_missing():
    host = _create_host(status=ExecHostStatus.DESTROYING.value)
    unlock_exec_hosts_after_destroy_failure([host.id], updater="admin")
    host.refresh_from_db()
    assert host.status == ExecHostStatus.DESTROYING.value


@pytest.mark.django_db
def test_destroy_pre_callback_locks_and_failed_post_callback_unlocks():
    host = _create_host()
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_DESTROY,
        creator="admin",
        updater="admin",
        remark="destroy exec host",
        details={"exec_host_ids": [host.id]},
    )
    builder = ExecHostDestroyFlowParamBuilder(ticket)
    builder.pre_callback()
    host.refresh_from_db()
    ticket.refresh_from_db()
    assert host.status == ExecHostStatus.DESTROYING.value
    assert ticket.details["exec_host_prev_status"][str(host.id)] == ExecHostStatus.RUNNING.value
    with patch.object(ticket, "current_flow", return_value=SimpleNamespace(status=TicketFlowStatus.FAILED.value)):
        builder.post_callback()
    host.refresh_from_db()
    assert host.status == ExecHostStatus.DESTROYING.value


@pytest.mark.django_db
def test_destroy_failed_post_callback_restores_unavailable():
    host = _create_host(status=ExecHostStatus.UNAVAILABLE.value)
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_DESTROY,
        creator="admin",
        updater="admin",
        remark="destroy exec host",
        details={"exec_host_ids": [host.id]},
    )
    builder = ExecHostDestroyFlowParamBuilder(ticket)
    builder.pre_callback()
    host.refresh_from_db()
    ticket.refresh_from_db()
    assert host.status == ExecHostStatus.DESTROYING.value
    assert ticket.details["exec_host_prev_status"][str(host.id)] == ExecHostStatus.UNAVAILABLE.value
    with patch.object(ticket, "current_flow", return_value=SimpleNamespace(status=TicketFlowStatus.FAILED.value)):
        builder.post_callback()
    host.refresh_from_db()
    assert host.status == ExecHostStatus.DESTROYING.value


@pytest.mark.django_db
def test_destroy_pre_callback_retry_keeps_original_unavailable_status():
    host = _create_host(status=ExecHostStatus.UNAVAILABLE.value)
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_DESTROY,
        creator="admin",
        updater="admin",
        remark="destroy exec host",
        details={"exec_host_ids": [host.id]},
    )
    builder = ExecHostDestroyFlowParamBuilder(ticket)
    builder.pre_callback()
    builder.pre_callback()
    ticket.refresh_from_db()
    assert ticket.details["exec_host_prev_status"][str(host.id)] == ExecHostStatus.UNAVAILABLE.value
    with patch.object(ticket, "current_flow", return_value=SimpleNamespace(status=TicketFlowStatus.FAILED.value)):
        builder.post_callback()
    host.refresh_from_db()
    assert host.status == ExecHostStatus.DESTROYING.value
    with patch.object(ticket, "current_flow", return_value=SimpleNamespace(status=TicketFlowStatus.TERMINATED.value)):
        builder.post_callback()
    host.refresh_from_db()
    assert host.status == ExecHostStatus.UNAVAILABLE.value


@pytest.mark.django_db
def test_destroy_success_writes_destroyed_and_recycle_hosts():
    host = _create_host()
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_DESTROY,
        creator="admin",
        updater="admin",
        remark="destroy exec host",
        details={"exec_host_ids": [host.id]},
    )
    lock_exec_hosts_for_destroy([host.id], updater="admin")
    from backend.flow.plugins.components.collections.common.exec_host.destroy_meta import ExecHostDestroyMetaService

    service = ExecHostDestroyMetaService()
    data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {"exec_host_ids": [host.id], "uid": ticket.id, "created_by": "admin"},
            "global_data": {},
        }.get(key),
        outputs={},
    )
    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.decommission"
    ) as mock_decommission, patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.ResourceHandler.standardized_resource_host",
        return_value=[{"bk_host_id": 200101, "ip": "127.0.0.1", "bk_cloud_id": 0}],
    ):
        mock_decommission.side_effect = lambda exec_host_id, recycle_hosts, updater: ExecHost.objects.filter(
            id=exec_host_id
        ).update(status=ExecHostStatus.DESTROYED.value)
        assert service._execute(data, None) is True
    host.refresh_from_db()
    ticket.refresh_from_db()
    assert host.status == ExecHostStatus.DESTROYED.value
    assert ticket.details["recycle_hosts"][0]["bk_host_id"] == 200101
    mock_decommission.assert_called_once()


@pytest.mark.django_db
def test_destroy_skips_already_destroyed_and_does_not_write_recycle_hosts():
    host = _create_host(status=ExecHostStatus.DESTROYED.value)
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_DESTROY,
        creator="admin",
        updater="admin",
        remark="destroy exec host",
        details={"exec_host_ids": [host.id]},
    )
    from backend.flow.plugins.components.collections.common.exec_host.destroy_meta import ExecHostDestroyMetaService

    service = ExecHostDestroyMetaService()
    data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {"exec_host_ids": [host.id], "uid": ticket.id, "created_by": "admin"},
            "global_data": {},
        }.get(key),
        outputs={},
    )
    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.decommission"
    ) as mock_decommission, patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.ResourceHandler.standardized_resource_host"
    ) as mock_standardize:
        assert service._execute(data, None) is True
    ticket.refresh_from_db()
    mock_decommission.assert_not_called()
    mock_standardize.assert_not_called()
    assert not ticket.details.get("recycle_hosts")


@pytest.mark.django_db
def test_destroy_retry_skips_destroyed_and_keeps_single_recycle_hosts():
    host = _create_host()
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_DESTROY,
        creator="admin",
        updater="admin",
        remark="destroy exec host",
        details={"exec_host_ids": [host.id]},
    )
    lock_exec_hosts_for_destroy([host.id], updater="admin")
    from backend.flow.plugins.components.collections.common.exec_host.destroy_meta import ExecHostDestroyMetaService

    service = ExecHostDestroyMetaService()
    data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {"exec_host_ids": [host.id], "uid": ticket.id, "created_by": "admin"},
            "global_data": {},
        }.get(key),
        outputs={},
    )
    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.decommission"
    ) as mock_decommission, patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.ResourceHandler.standardized_resource_host",
        return_value=[{"bk_host_id": 200101, "ip": "127.0.0.1", "bk_cloud_id": 0}],
    ):
        mock_decommission.side_effect = lambda exec_host_id, recycle_hosts, updater: ExecHost.objects.filter(
            id=exec_host_id
        ).update(status=ExecHostStatus.DESTROYED.value)
        assert service._execute(data, None) is True
        assert service._execute(data, None) is True
    ticket.refresh_from_db()
    assert mock_decommission.call_count == 1
    assert len(ticket.details["recycle_hosts"]) == 1


@pytest.mark.django_db
def test_empty_recycle_hosts_skips_recycle_old_host_ticket():
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_DESTROY,
        creator="admin",
        updater="admin",
        remark="destroy exec host",
        details={"exec_host_ids": [1], "recycle_hosts": []},
    )
    with patch.object(Ticket, "create_ticket") as mock_create_ticket:
        Ticket.create_recycle_ticket(ticket.id, [], TicketType.RECYCLE_OLD_HOST)
    mock_create_ticket.assert_not_called()


@pytest.mark.django_db
def test_apply_register_passes_max_slots_and_remark():
    from backend.flow.plugins.components.collections.common.exec_host.apply_register import (
        ExecHostApplyRegisterService,
    )

    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={"bk_cloud_id": 0},
    )
    fake_host = SimpleNamespace(id=88, ip="127.0.0.3")
    service = ExecHostApplyRegisterService()
    data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {
                "bk_biz_id": 99,
                "bk_cloud_id": 0,
                "max_slots": 6,
                "remark": "pool",
                "name_prefix": "exec-host",
                "created_by": "admin",
                "uid": ticket.id,
                "nodes": {"exechost": [{"ip": "127.0.0.3", "bk_cloud_id": 0, "bk_host_id": 200103}]},
            },
            "global_data": {},
        }.get(key),
        outputs=SimpleNamespace(),
    )
    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_register.create",
        return_value=fake_host,
    ) as mock_create:
        assert service._execute(data, None) is True
    mock_create.assert_called_once()
    assert mock_create.call_args.kwargs["bk_biz_id"] == int(env.DBA_APP_BK_BIZ_ID)
    assert mock_create.call_args.kwargs["max_slots"] == 6
    assert mock_create.call_args.kwargs["remark"] == "pool"
    assert mock_create.call_args.kwargs["ip"] == "127.0.0.3"
    assert mock_create.call_args.kwargs["spec_id"] == 0
    ticket.refresh_from_db()
    assert ticket.details["exec_host_ids"] == [88]


@pytest.mark.django_db
def test_apply_register_passes_spec_from_resource_host():
    from backend.flow.plugins.components.collections.common.exec_host.apply_register import (
        ExecHostApplyRegisterService,
        extract_host_spec,
    )

    host = {
        "ip": "127.0.0.13",
        "bk_cloud_id": 0,
        "bk_host_id": 200113,
        "spec": {"id": 83, "name": "S5.MEDIUM4", "cpu": 4, "mem": 8},
    }
    spec_id, spec_config = extract_host_spec(host, {"resource_spec": {"exechost": {"spec_id": 83}}})
    assert spec_id == 83
    assert spec_config["id"] == 83

    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={"bk_cloud_id": 0, "resource_spec": {"exechost": {"spec_id": 83, "count": 1}}},
    )
    fake_host = SimpleNamespace(id=89, ip="127.0.0.13")
    service = ExecHostApplyRegisterService()
    data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {
                "bk_biz_id": 3,
                "bk_cloud_id": 0,
                "max_slots": 4,
                "remark": "pool",
                "name_prefix": "exec-host",
                "created_by": "admin",
                "uid": ticket.id,
                "nodes": {"exechost": [host]},
                "resource_spec": {"exechost": {"spec_id": 83, "count": 1}},
            },
            "global_data": {},
        }.get(key),
        outputs=SimpleNamespace(),
    )
    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_register.create",
        return_value=fake_host,
    ) as mock_create:
        assert service._execute(data, None) is True
    assert mock_create.call_args.kwargs["spec_id"] == 83
    assert mock_create.call_args.kwargs["spec_config"]["id"] == 83


def _ensure_machine(ip, spec_id=0):
    logical, _ = LogicalCity.objects.get_or_create(id=1, defaults={"name": "南京"})
    city, _ = BKCity.objects.get_or_create(
        bk_idc_city_id=1,
        defaults={"logical_city": logical, "bk_idc_city_name": "南京"},
    )
    return Machine.objects.create(
        ip=ip,
        bk_biz_id=int(env.DBA_APP_BK_BIZ_ID),
        machine_type=MachineType.EXEC_HOST.value,
        bk_city=city,
        access_layer=AccessLayer.PROXY.value,
        bk_host_id=200200,
        bk_cloud_id=0,
        cluster_type=ClusterType.ExecHost.value,
        spec_id=spec_id,
        spec_config={},
    )


@pytest.mark.django_db
def test_apply_register_retry_backfills_machine_spec():
    from backend.flow.plugins.components.collections.common.exec_host.apply_register import (
        ExecHostApplyRegisterService,
    )

    existing = _create_host(ip="127.0.0.14", name="exec-host-127.0.0.14", bk_host_id=200114)
    machine = _ensure_machine("127.0.0.14")
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={"bk_cloud_id": 0, "exec_host_ids": [existing.id]},
    )
    service = ExecHostApplyRegisterService()
    data = _apply_register_data(
        ticket,
        [{"ip": "127.0.0.14", "bk_cloud_id": 0, "bk_host_id": 200114, "spec": {"id": 83, "cpu": 4}}],
    )
    with patch("backend.flow.plugins.components.collections.common.exec_host.apply_register.create") as mock_create:
        assert service._execute(data, None) is True
    mock_create.assert_not_called()
    machine.refresh_from_db()
    assert machine.spec_id == 83
    assert machine.spec_config["id"] == 83
    ticket.refresh_from_db()
    assert ticket.details["exec_host_ids"] == [existing.id]


@pytest.mark.django_db
def test_persist_machine_spec_does_not_overwrite_nonzero_spec():
    from backend.flow.plugins.components.collections.common.exec_host.apply_register import persist_machine_spec

    machine = _ensure_machine("127.0.0.15", spec_id=99)
    machine.spec_config = {"id": 99, "cpu": 2}
    machine.save(update_fields=["spec_config"])
    persist_machine_spec("127.0.0.15", 0, 83, {"id": 83, "cpu": 4})
    machine.refresh_from_db()
    assert machine.spec_id == 99
    assert machine.spec_config["id"] == 99


@pytest.mark.django_db
def test_apply_register_creates_new_row_after_destroy_same_bk_host_id():
    from backend.flow.plugins.components.collections.common.exec_host.apply_register import (
        ExecHostApplyRegisterService,
    )

    destroyed = _create_host(
        ip="127.0.0.16",
        name="exec-host-127.0.0.16",
        bk_host_id=200116,
        status=ExecHostStatus.DESTROYED.value,
        max_slots=2,
        used_slots=1,
        remark="stale",
    )
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={"bk_cloud_id": 0},
    )
    created = SimpleNamespace(id=destroyed.id + 1, ip="127.0.0.16")
    service = ExecHostApplyRegisterService()
    data = _apply_register_data(
        ticket,
        [{"ip": "127.0.0.16", "bk_cloud_id": 0, "bk_host_id": 200116, "spec": {"id": 83}}],
    )
    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_register.create",
        return_value=created,
    ) as mock_create:
        assert service._execute(data, None) is True
    mock_create.assert_called_once()
    assert mock_create.call_args.kwargs["ip"] == "127.0.0.16"
    assert mock_create.call_args.kwargs["name"] == "exec-host-127.0.0.16"
    ticket.refresh_from_db()
    assert ticket.details["exec_host_ids"] == [created.id]


@pytest.mark.django_db
def test_apply_register_reapply_after_destroy_inserts_new_row():
    from backend.flow.plugins.components.collections.common.exec_host.apply_register import (
        ExecHostApplyRegisterService,
    )

    logical, _ = LogicalCity.objects.get_or_create(id=1, defaults={"name": "南京"})
    BKCity.objects.get_or_create(
        bk_idc_city_id=cc.REGISTERED_CITY_ID,
        defaults={"logical_city": logical, "bk_idc_city_name": "南京"},
    )
    hosts = copy.deepcopy(cc.MOCK_LIST_HOSTS_WITHOU_BIZ_RETURN)
    for info in hosts["info"]:
        info["bk_cloud_id"] = 0
    destroyed = _create_host(
        ip="127.0.0.1",
        name="exec-host-127.0.0.1",
        bk_host_id=10001,
        status=ExecHostStatus.DESTROYED.value,
        max_slots=2,
        used_slots=1,
        remark="stale",
    )
    lease = ExecHostLease.objects.create(
        exec_host=destroyed,
        root_id="root-apply-10001",
        cluster_id=1,
        creator="admin",
        updater="admin",
    )
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={"bk_cloud_id": 0},
    )
    service = ExecHostApplyRegisterService()
    data = _apply_register_data(
        ticket,
        [{"ip": "127.0.0.1", "bk_cloud_id": 0, "bk_host_id": 10001, "spec": {"id": 83, "cpu": 4}}],
    )
    with patch(
        "backend.db_meta.api.machine.apis.CCApi",
        cc.CCApiMock(list_hosts_without_biz_return=hosts),
    ):
        assert service._execute(data, None) is True
    destroyed.refresh_from_db()
    lease.refresh_from_db()
    created = ExecHost.objects.exclude(id=destroyed.id).get(bk_host_id=10001)
    assert destroyed.status == ExecHostStatus.DESTROYED.value
    assert destroyed.used_slots == 1
    assert destroyed.remark == "stale"
    assert lease.exec_host_id == destroyed.id
    assert created.id != destroyed.id
    assert created.status == ExecHostStatus.RUNNING.value
    assert created.used_slots == 0
    assert created.max_slots == 4
    assert created.remark == "pool"
    assert created.name == "exec-host-127.0.0.1"
    assert created.bk_biz_id == int(env.DBA_APP_BK_BIZ_ID)
    assert ExecHost.objects.filter(bk_host_id=10001).count() == 2
    ticket.refresh_from_db()
    assert ticket.details["exec_host_ids"] == [created.id]
    machine = Machine.objects.get(ip="127.0.0.1", bk_cloud_id=0)
    assert machine.spec_id == 83
    assert machine.bk_biz_id == int(env.DBA_APP_BK_BIZ_ID)


def test_exec_host_ticket_registration_and_permission():
    apply_cls = BuilderFactory.get_builder_cls(TicketType.EXEC_HOST_APPLY)
    destroy_cls = BuilderFactory.get_builder_cls(TicketType.EXEC_HOST_DESTROY)
    assert TicketType.EXEC_HOST_APPLY in BuilderFactory.apply_ticket_type
    assert TicketType.EXEC_HOST_DESTROY in BuilderFactory.recycle_ticket_type
    assert apply_cls.resource_apply_builder is ExecHostApplyResourceParamBuilder
    assert destroy_cls.inner_flow_builder is ExecHostDestroyFlowParamBuilder
    assert BuilderFactory.get_ticket_iam_action(TicketType.EXEC_HOST_APPLY) == ActionEnum.PLATFORM_MANAGE
    assert BuilderFactory.get_ticket_iam_action(TicketType.EXEC_HOST_DESTROY) == ActionEnum.PLATFORM_MANAGE
    assert create_ticket_permission(TicketType.EXEC_HOST_APPLY)
    assert hasattr(BaseController.exec_host_apply, "revoke_flow")
    assert BaseController.exec_host_apply.revoke_flow_class.__name__ == "ExecHostApplyRevokeFlow"


@pytest.mark.django_db
def test_validate_missing_exec_host():
    with pytest.raises(DBMetaException):
        validate_exec_hosts_for_destroy([999999])


def _apply_register_data(ticket, nodes):
    return SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {
                "bk_biz_id": 3,
                "bk_cloud_id": 0,
                "max_slots": 4,
                "remark": "pool",
                "name_prefix": "exec-host",
                "created_by": "admin",
                "uid": ticket.id,
                "nodes": {"exechost": nodes},
            },
            "global_data": {},
        }.get(key),
        outputs=SimpleNamespace(),
    )


@pytest.mark.django_db
def test_apply_register_batch_rolls_back_on_midway_failure():
    from backend.flow.plugins.components.collections.common.exec_host.apply_register import (
        ExecHostApplyRegisterService,
    )

    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={"bk_cloud_id": 0},
    )
    service = ExecHostApplyRegisterService()
    data = _apply_register_data(
        ticket,
        [
            {"ip": "127.0.0.6", "bk_cloud_id": 0, "bk_host_id": 200106},
            {"ip": "127.0.0.7", "bk_cloud_id": 0, "bk_host_id": 200107},
        ],
    )

    def fake_create(**kwargs):
        if kwargs["ip"] == "127.0.0.7":
            raise DBMetaException(message="register failed")
        return ExecHost.objects.create(
            name=kwargs["name"],
            bk_biz_id=kwargs["bk_biz_id"],
            bk_cloud_id=kwargs["bk_cloud_id"],
            bk_host_id=200106,
            status=ExecHostStatus.RUNNING.value,
            ip=kwargs["ip"],
            max_slots=kwargs["max_slots"],
            remark=kwargs["remark"],
        )

    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_register.create",
        side_effect=fake_create,
    ):
        assert service._execute(data, None) is False
    assert not ExecHost.objects.filter(ip="127.0.0.6").exists()
    assert not ExecHost.objects.filter(ip="127.0.0.7").exists()
    ticket.refresh_from_db()
    assert "exec_host_ids" not in ticket.details


@pytest.mark.django_db
def test_apply_register_retry_reuses_same_apply_host():
    from backend.flow.plugins.components.collections.common.exec_host.apply_register import (
        ExecHostApplyRegisterService,
    )

    existing = _create_host(ip="127.0.0.8", name="exec-host-127.0.0.8", bk_host_id=200108)
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={"bk_cloud_id": 0, "exec_host_ids": [existing.id]},
    )
    service = ExecHostApplyRegisterService()
    data = _apply_register_data(ticket, [{"ip": "127.0.0.8", "bk_cloud_id": 0, "bk_host_id": 200108}])
    with patch("backend.flow.plugins.components.collections.common.exec_host.apply_register.create") as mock_create:
        assert service._execute(data, None) is True
    mock_create.assert_not_called()
    ticket.refresh_from_db()
    assert ticket.details["exec_host_ids"] == [existing.id]
    assert ExecHost.objects.filter(ip="127.0.0.8").count() == 1


@pytest.mark.django_db
def test_apply_register_retry_rejects_conflicting_host():
    from backend.flow.plugins.components.collections.common.exec_host.apply_register import (
        ExecHostApplyRegisterService,
    )

    _create_host(ip="127.0.0.9", name="other-exec-host", bk_host_id=200109)
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={"bk_cloud_id": 0},
    )
    service = ExecHostApplyRegisterService()
    data = _apply_register_data(ticket, [{"ip": "127.0.0.9", "bk_cloud_id": 0, "bk_host_id": 200109}])
    with patch("backend.flow.plugins.components.collections.common.exec_host.apply_register.create") as mock_create:
        assert service._execute(data, None) is False
    mock_create.assert_not_called()
    ticket.refresh_from_db()
    assert "exec_host_ids" not in ticket.details


@pytest.mark.django_db
def test_apply_revoke_returns_false_when_decommission_fails():
    from backend.flow.plugins.components.collections.common.exec_host.apply_revoke import ExecHostApplyRevokeService

    host = _create_host(ip="127.0.0.10", name="exec-host-127.0.0.10", bk_host_id=200110)
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={"bk_cloud_id": 0, "exec_host_ids": [host.id]},
    )
    service = ExecHostApplyRevokeService()
    data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {"source_ticket_id": ticket.id},
            "global_data": {
                "uid": ticket.id,
                "source_ticket_id": ticket.id,
                "created_by": "admin",
                "bk_cloud_id": 0,
                "root_id": "revoke-root",
                "nodes": {"exechost": [{"ip": "127.0.0.10", "bk_cloud_id": 0, "bk_host_id": 200110}]},
            },
        }.get(key),
        outputs={},
    )
    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_revoke.decommission",
        side_effect=DBMetaException(message="cleanup failed"),
    ), patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_revoke.ResourceHandler.standardized_resource_host",
        side_effect=lambda hosts: hosts,
    ), patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_revoke.FlowOutputHandler.insert_data"
    ):
        assert service._execute(data, None) is False
    host.refresh_from_db()
    assert host.status == ExecHostStatus.RUNNING.value


@pytest.mark.django_db
def test_apply_precheck_rejects_active_host_before_register():
    from backend.flow.plugins.components.collections.common.exec_host.apply_precheck import (
        ExecHostApplyPrecheckService,
    )

    _create_host(ip="127.0.0.31", name="exec-host-127.0.0.31", bk_host_id=200131)
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={"bk_cloud_id": 0},
    )
    service = ExecHostApplyPrecheckService()
    data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {"bk_cloud_id": 0, "uid": ticket.id},
            "global_data": {
                "uid": ticket.id,
                "bk_cloud_id": 0,
                "nodes": {"exechost": [{"ip": "127.0.0.31", "bk_cloud_id": 0, "bk_host_id": 200131}]},
            },
        }.get(key),
        outputs=SimpleNamespace(),
    )
    assert service._execute(data, None) is False


@pytest.mark.django_db
def test_apply_register_retry_rejects_other_ticket_host():
    from backend.flow.plugins.components.collections.common.exec_host.apply_register import (
        ExecHostApplyRegisterService,
    )

    existing = _create_host(ip="127.0.0.32", name="exec-host-127.0.0.32", bk_host_id=200132)
    owner = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="owner apply",
        details={"bk_cloud_id": 0, "exec_host_ids": [existing.id]},
    )
    other = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="other apply",
        details={"bk_cloud_id": 0},
    )
    service = ExecHostApplyRegisterService()
    data = _apply_register_data(other, [{"ip": "127.0.0.32", "bk_cloud_id": 0, "bk_host_id": 200132}])
    with patch("backend.flow.plugins.components.collections.common.exec_host.apply_register.create") as mock_create:
        assert service._execute(data, None) is False
    mock_create.assert_not_called()
    existing.refresh_from_db()
    assert existing.status == ExecHostStatus.RUNNING.value
    owner.refresh_from_db()
    assert owner.details["exec_host_ids"] == [existing.id]


@pytest.mark.django_db
def test_apply_revoke_does_not_delete_other_ticket_host():
    from backend.flow.plugins.components.collections.common.exec_host.apply_revoke import ExecHostApplyRevokeService

    other_host = _create_host(ip="127.0.0.33", name="exec-host-127.0.0.33", bk_host_id=200133)
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={"bk_cloud_id": 0, "exec_host_ids": []},
    )
    service = ExecHostApplyRevokeService()
    data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {"source_ticket_id": ticket.id},
            "global_data": {
                "uid": ticket.id,
                "source_ticket_id": ticket.id,
                "created_by": "admin",
                "bk_cloud_id": 0,
                "root_id": "revoke-root-other",
                "nodes": {"exechost": [{"ip": "127.0.0.33", "bk_cloud_id": 0, "bk_host_id": 200133}]},
            },
        }.get(key),
        outputs={},
    )
    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_revoke.decommission"
    ) as mock_decommission, patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_revoke.ResourceHandler.standardized_resource_host",
        side_effect=lambda hosts: hosts,
    ), patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_revoke.FlowOutputHandler.insert_data"
    ) as mock_insert:
        assert service._execute(data, None) is True
    mock_decommission.assert_not_called()
    other_host.refresh_from_db()
    assert other_host.status == ExecHostStatus.RUNNING.value
    assert mock_insert.call_args.args[1] == []


@pytest.mark.django_db
def test_apply_revoke_blocks_when_owned_host_has_active_lease():
    from backend.flow.plugins.components.collections.common.exec_host.apply_revoke import ExecHostApplyRevokeService

    host = _create_host(ip="127.0.0.34", name="exec-host-127.0.0.34", bk_host_id=200134)
    ExecHostLease.objects.create(
        exec_host=host,
        root_id="aabbccddeeff34",
        cluster_id=1,
        status=ExecHostLeaseStatus.ACQUIRED.value,
        creator="admin",
        updater="admin",
    )
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={"bk_cloud_id": 0, "exec_host_ids": [host.id]},
    )
    service = ExecHostApplyRevokeService()
    data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {"source_ticket_id": ticket.id},
            "global_data": {
                "uid": ticket.id,
                "source_ticket_id": ticket.id,
                "created_by": "admin",
                "bk_cloud_id": 0,
                "root_id": "revoke-root-lease",
                "nodes": {"exechost": [{"ip": "127.0.0.34", "bk_cloud_id": 0, "bk_host_id": 200134}]},
            },
        }.get(key),
        outputs={},
    )
    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_revoke.decommission"
    ) as mock_decommission, patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_revoke.ResourceHandler.standardized_resource_host",
        side_effect=lambda hosts: hosts,
    ), patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_revoke.FlowOutputHandler.insert_data"
    ):
        assert service._execute(data, None) is False
    mock_decommission.assert_not_called()
    host.refresh_from_db()
    assert host.status == ExecHostStatus.RUNNING.value


@pytest.mark.django_db
def test_destroy_midway_failure_persists_recycle_hosts_and_retry_succeeds():
    host1 = _create_host(ip="127.0.0.35", name="exec-host-127.0.0.35", bk_host_id=200135)
    host2 = _create_host(ip="127.0.0.36", name="exec-host-127.0.0.36", bk_host_id=200136)
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_DESTROY,
        creator="admin",
        updater="admin",
        remark="destroy exec host",
        details={"exec_host_ids": [host1.id, host2.id]},
    )
    builder = ExecHostDestroyFlowParamBuilder(ticket)
    builder.pre_callback()
    from backend.flow.plugins.components.collections.common.exec_host.destroy_meta import ExecHostDestroyMetaService

    service = ExecHostDestroyMetaService()
    data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {"exec_host_ids": [host1.id, host2.id], "uid": ticket.id, "created_by": "admin"},
            "global_data": {},
        }.get(key),
        outputs={},
    )

    def fake_decommission(exec_host_id, recycle_hosts, updater):
        if exec_host_id == host2.id and not getattr(fake_decommission, "retried", False):
            raise DBMetaException(message="destroy host2 failed")
        ExecHost.objects.filter(id=exec_host_id).update(status=ExecHostStatus.DESTROYED.value)

    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.decommission",
        side_effect=fake_decommission,
    ), patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.ResourceHandler.standardized_resource_host",
        side_effect=lambda hosts: [
            {"bk_host_id": host["bk_host_id"], "ip": "127.0.0.35", "bk_cloud_id": 0} for host in hosts
        ],
    ):
        assert service._execute(data, None) is False
        ticket.refresh_from_db()
        host1.refresh_from_db()
        host2.refresh_from_db()
        assert host1.status == ExecHostStatus.DESTROYED.value
        assert host2.status == ExecHostStatus.DESTROYING.value
        assert [item["bk_host_id"] for item in ticket.details["recycle_hosts"]] == [200135]
        with patch.object(ticket, "current_flow", return_value=SimpleNamespace(status=TicketFlowStatus.FAILED.value)):
            builder.post_callback()
        host2.refresh_from_db()
        assert host2.status == ExecHostStatus.DESTROYING.value
        fake_decommission.retried = True
        assert service._execute(data, None) is True
    ticket.refresh_from_db()
    host2.refresh_from_db()
    assert host2.status == ExecHostStatus.DESTROYED.value
    assert sorted(item["bk_host_id"] for item in ticket.details["recycle_hosts"]) == [200135, 200136]


@pytest.mark.django_db
def test_destroy_standardize_error_fails_node_for_retry():
    host = _create_host(ip="127.0.0.37", name="exec-host-127.0.0.37", bk_host_id=200137)
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_DESTROY,
        creator="admin",
        updater="admin",
        remark="destroy exec host",
        details={"exec_host_ids": [host.id]},
    )
    lock_exec_hosts_for_destroy([host.id], updater="admin")
    from backend.flow.plugins.components.collections.common.exec_host.destroy_meta import ExecHostDestroyMetaService

    service = ExecHostDestroyMetaService()
    data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {"exec_host_ids": [host.id], "uid": ticket.id, "created_by": "admin"},
            "global_data": {},
        }.get(key),
        outputs={},
    )
    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.decommission"
    ) as mock_decommission, patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.ResourceHandler.standardized_resource_host",
        side_effect=DBMetaException(message="standardize failed"),
    ):
        mock_decommission.side_effect = lambda exec_host_id, recycle_hosts, updater: ExecHost.objects.filter(
            id=exec_host_id
        ).update(status=ExecHostStatus.DESTROYED.value)
        assert service._execute(data, None) is False
    ticket.refresh_from_db()
    destroyed = ticket.details["destroyed_exec_hosts"][0]
    assert destroyed["bk_host_id"] == 200137
    assert destroyed["ip"] == "127.0.0.37"
    assert destroyed["bk_cloud_id"] == 0
    assert not ticket.details.get("recycle_hosts")


@pytest.mark.django_db
def test_destroy_terminate_restores_remaining_and_recycles_destroyed():
    host1 = _create_host(ip="127.0.0.38", name="exec-host-127.0.0.38", bk_host_id=200138)
    host2 = _create_host(ip="127.0.0.39", name="exec-host-127.0.0.39", bk_host_id=200139)
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_DESTROY,
        creator="admin",
        updater="admin",
        remark="destroy exec host",
        details={"exec_host_ids": [host1.id, host2.id]},
    )
    builder = ExecHostDestroyFlowParamBuilder(ticket)
    builder.pre_callback()
    from backend.flow.plugins.components.collections.common.exec_host.destroy_meta import ExecHostDestroyMetaService

    service = ExecHostDestroyMetaService()
    data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {"exec_host_ids": [host1.id], "uid": ticket.id, "created_by": "admin"},
            "global_data": {},
        }.get(key),
        outputs={},
    )
    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.decommission"
    ) as mock_decommission, patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.ResourceHandler.standardized_resource_host",
        return_value=[{"bk_host_id": 200138, "ip": "127.0.0.38", "bk_cloud_id": 0}],
    ):
        mock_decommission.side_effect = lambda exec_host_id, recycle_hosts, updater: ExecHost.objects.filter(
            id=exec_host_id
        ).update(status=ExecHostStatus.DESTROYED.value)
        assert service._execute(data, None) is True
        with patch.object(
            ticket, "current_flow", return_value=SimpleNamespace(status=TicketFlowStatus.TERMINATED.value)
        ):
            builder.post_callback()
    host1.refresh_from_db()
    host2.refresh_from_db()
    ticket.refresh_from_db()
    assert host1.status == ExecHostStatus.DESTROYED.value
    assert host2.status == ExecHostStatus.RUNNING.value
    assert ticket.details["recycle_hosts"][0]["bk_host_id"] == 200138

    from backend.ticket.flow_manager.manager import TicketFlowManager

    manager = TicketFlowManager(ticket)
    with patch("backend.ticket.flow_manager.manager.create_recycle_ticket.apply_async") as mock_recycle, patch(
        "backend.ticket.flow_manager.manager.notify.send_msg.apply_async"
    ), patch("backend.ticket.flow_manager.manager.add_ticket_audit_event.apply_async"):
        manager.ticket_status_trigger("RUNNING", "TERMINATED")
    mock_recycle.assert_called_once()
    recycle_args = mock_recycle.call_args.kwargs.get("args") or mock_recycle.call_args.args[0]
    assert recycle_args[1][0]["bk_host_id"] == 200138


@pytest.mark.django_db
def test_apply_serializer_defaults_resource_type_public():
    _ensure_managed_biz()
    serializer = ExecHostApplyDetailSerializer(
        data={"bk_cloud_id": 0, "resource_spec": {"exechost": {"spec_id": 1, "count": 1}}},
        context=APPLY_CONTEXT,
    )
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["resource_type"] == "PUBLIC"


@pytest.mark.django_db
def test_apply_serializer_accepts_mongodb_resource_type():
    _ensure_managed_biz()
    serializer = ExecHostApplyDetailSerializer(
        data={
            "bk_cloud_id": 0,
            "resource_spec": {"exechost": {"spec_id": 1, "count": 1}},
            "resource_type": "mongodb",
        },
        context=APPLY_CONTEXT,
    )
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["resource_type"] == "mongodb"


@pytest.mark.django_db
def test_apply_serializer_rejects_invalid_resource_type():
    _ensure_managed_biz()
    serializer = ExecHostApplyDetailSerializer(
        data={
            "bk_cloud_id": 0,
            "resource_spec": {"exechost": {"spec_id": 1, "count": 1}},
            "resource_type": "common",
        },
        context=APPLY_CONTEXT,
    )
    assert not serializer.is_valid()


def _capture_apply_resource_type(ticket, ticket_data):
    flow = Flow.objects.create(ticket=ticket, flow_type=FlowType.RESOURCE_APPLY.value, details=ticket_data)
    Flow.objects.create(
        ticket=ticket, flow_type=FlowType.INNER_FLOW.value, flow_obj_id="inner-flow", status=TicketFlowStatus.PENDING
    )
    captured = {}

    def fake_apply(params, raw=True):
        captured.update(params)
        return {"code": 0, "request_id": "req-1", "data": []}

    with patch("backend.ticket.flow_manager.resource.DBResourceApi.resource_apply", side_effect=fake_apply), patch(
        "backend.ticket.flow_manager.resource.MachineEvent.host_event_trigger"
    ):
        ResourceApplyFlow(flow).apply_resource(ticket_data)
    return captured


@pytest.mark.django_db
def test_exec_host_apply_resource_params_default_public():
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        group="common",
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={
            "bk_biz_id": 3,
            "bk_cloud_id": 0,
            "resource_spec": {"exechost": {"spec_id": 1, "count": 1}},
        },
    )
    ticket_data = ExecHostApplyResourceParamBuilder(ticket).get_params()
    captured = _capture_apply_resource_type(ticket, ticket_data)
    assert captured["resource_type"] == "PUBLIC"
    assert captured["for_biz_id"] == ticket.bk_biz_id


@pytest.mark.django_db
def test_exec_host_apply_resource_params_explicit_mongodb():
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        group="common",
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={
            "bk_biz_id": 3,
            "bk_cloud_id": 0,
            "resource_type": "mongodb",
            "resource_spec": {"exechost": {"spec_id": 1, "count": 1}},
        },
    )
    ticket_data = ExecHostApplyResourceParamBuilder(ticket).get_params()
    assert ticket_data["resource_type"] == "mongodb"
    assert _capture_apply_resource_type(ticket, ticket_data)["resource_type"] == "mongodb"


@pytest.mark.django_db
def test_other_ticket_resource_params_still_use_ticket_group():
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.MYSQL_SINGLE_APPLY,
        group="mysql",
        creator="admin",
        updater="admin",
        remark="mysql apply",
        details={
            "bk_biz_id": 3,
            "bk_cloud_id": 0,
            "resource_type": "PUBLIC",
            "resource_spec": {"backend": {"spec_id": 1, "count": 1}},
        },
    )
    assert _capture_apply_resource_type(ticket, ticket.details)["resource_type"] == "mysql"


@pytest.mark.django_db
def test_ticket_flow_config_init_creates_exec_host_configs():
    TicketFlowsConfig.objects.filter(
        ticket_type__in=[TicketType.EXEC_HOST_APPLY, TicketType.EXEC_HOST_DESTROY]
    ).delete()
    TicketHandler.ticket_flow_config_init()
    apply_cfg = TicketFlowsConfig.objects.get(bk_biz_id=0, ticket_type=TicketType.EXEC_HOST_APPLY)
    destroy_cfg = TicketFlowsConfig.objects.get(bk_biz_id=0, ticket_type=TicketType.EXEC_HOST_DESTROY)
    assert apply_cfg.group == "common"
    assert destroy_cfg.group == "common"
    assert apply_cfg.configs["need_itsm"] is False
    assert destroy_cfg.configs["need_manual_confirm"] is False


@pytest.mark.django_db
def test_exec_host_ticket_flow_config_migration_creates_defaults():
    from importlib import import_module

    from django.apps import apps

    migration = import_module("backend.ticket.migrations.0022_init_exec_host_ticket_flow_configs")
    TicketFlowsConfig.objects.filter(
        ticket_type__in=[TicketType.EXEC_HOST_APPLY, TicketType.EXEC_HOST_DESTROY]
    ).delete()
    migration.init_exec_host_ticket_flow_configs(apps, None)
    assert TicketFlowsConfig.objects.filter(bk_biz_id=0, ticket_type=TicketType.EXEC_HOST_APPLY).exists()
    assert TicketFlowsConfig.objects.filter(bk_biz_id=0, ticket_type=TicketType.EXEC_HOST_DESTROY).exists()


def _terminated_apply_inner_flow(ticket, hosts):
    return Flow.objects.create(
        ticket=ticket,
        flow_type=FlowType.INNER_FLOW.value,
        flow_obj_id="apply-inner-{}".format(ticket.id),
        status=TicketFlowStatus.TERMINATED.value,
        details={
            "ticket_data": {
                "uid": ticket.id,
                "created_by": ticket.creator,
                "bk_cloud_id": 0,
                "bk_biz_id": ticket.bk_biz_id,
                "nodes": {"exechost": hosts},
            },
            "controller_info": {
                "func_name": "exec_host_apply",
                "class_name": "BaseController",
                "module": "backend.flow.engine.controller.base",
            },
        },
    )


def _recycle_apply_ticket(parent_ticket):
    return Ticket.objects.create(
        bk_biz_id=parent_ticket.bk_biz_id,
        ticket_type=TicketType.RECYCLE_APPLY_HOST,
        creator="admin",
        updater="admin",
        remark="recycle apply host",
        group="common",
        details={
            "parent_ticket": parent_ticket.id,
            "parent_ticket_type": TicketType.EXEC_HOST_APPLY,
            "group": "common",
            "recycle_hosts": [],
        },
    )


def _run_apply_revoke_with_ticket_data(ticket_data, decommission_side_effect=None):
    from backend.flow.plugins.components.collections.common.exec_host.apply_revoke import ExecHostApplyRevokeService

    service = ExecHostApplyRevokeService()
    data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {
                "source_ticket_id": ticket_data.get("source_ticket_id") or ticket_data.get("parent_ticket"),
                "parent_ticket": ticket_data.get("parent_ticket"),
            },
            "global_data": ticket_data,
        }.get(key),
        outputs={},
    )
    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_revoke.ResourceHandler.standardized_resource_host",
        side_effect=lambda hosts: hosts,
    ), patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_revoke.FlowOutputHandler.insert_data"
    ) as mock_insert:
        if decommission_side_effect is None:
            result = service._execute(data, None)
        else:
            with patch(
                "backend.flow.plugins.components.collections.common.exec_host.apply_revoke.decommission",
                side_effect=decommission_side_effect,
            ):
                result = service._execute(data, None)
    recycle_hosts = mock_insert.call_args.args[1] if mock_insert.call_args else []
    return result, recycle_hosts


@pytest.mark.django_db
def test_apply_revoke_uses_source_ticket_id_after_recycle_uid_overwrite():
    host = _create_host(ip="127.0.0.40", name="exec-host-127.0.0.40", bk_host_id=200140)
    apply_ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={"bk_cloud_id": 0, "exec_host_ids": [host.id]},
    )
    hosts = [{"ip": "127.0.0.40", "bk_cloud_id": 0, "bk_host_id": 200140}]
    _terminated_apply_inner_flow(apply_ticket, hosts)
    recycle_ticket = _recycle_apply_ticket(apply_ticket)
    ticket_data = CalcRecycleApplyHostParamBuilder(recycle_ticket).get_params()["ticket_data"]
    assert ticket_data["uid"] == recycle_ticket.id
    assert ticket_data["source_ticket_id"] == apply_ticket.id
    assert ticket_data["parent_ticket"] == apply_ticket.id

    def fake_decommission(exec_host_id, recycle_hosts, updater):
        ExecHost.objects.filter(id=exec_host_id).update(status=ExecHostStatus.DESTROYED.value)

    result, recycle_hosts = _run_apply_revoke_with_ticket_data(ticket_data, decommission_side_effect=fake_decommission)
    host.refresh_from_db()
    assert result is True
    assert host.status == ExecHostStatus.DESTROYED.value
    assert [item["bk_host_id"] for item in recycle_hosts] == [200140]


@pytest.mark.django_db
def test_apply_revoke_builder_path_blocks_active_lease():
    host = _create_host(ip="127.0.0.41", name="exec-host-127.0.0.41", bk_host_id=200141)
    ExecHostLease.objects.create(
        exec_host=host,
        root_id="aabbccddeeff41",
        cluster_id=1,
        status=ExecHostLeaseStatus.ACQUIRED.value,
        creator="admin",
        updater="admin",
    )
    apply_ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="apply exec host",
        details={"bk_cloud_id": 0, "exec_host_ids": [host.id]},
    )
    hosts = [{"ip": "127.0.0.41", "bk_cloud_id": 0, "bk_host_id": 200141}]
    _terminated_apply_inner_flow(apply_ticket, hosts)
    recycle_ticket = _recycle_apply_ticket(apply_ticket)
    ticket_data = CalcRecycleApplyHostParamBuilder(recycle_ticket).get_params()["ticket_data"]
    assert ticket_data["uid"] == recycle_ticket.id
    result, recycle_hosts = _run_apply_revoke_with_ticket_data(ticket_data)
    host.refresh_from_db()
    assert result is False
    assert host.status == ExecHostStatus.RUNNING.value
    assert recycle_hosts == []


@pytest.mark.django_db
def test_apply_revoke_missing_source_ticket_fails_closed():
    from backend.flow.plugins.components.collections.common.exec_host.apply_revoke import ExecHostApplyRevokeService

    recycle_ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.RECYCLE_APPLY_HOST,
        creator="admin",
        updater="admin",
        remark="recycle apply host",
        details={"recycle_hosts": []},
    )
    service = ExecHostApplyRevokeService()
    data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "global_data": {
                "uid": recycle_ticket.id,
                "created_by": "admin",
                "bk_cloud_id": 0,
                "root_id": "revoke-root-missing",
                "nodes": {"exechost": [{"ip": "127.0.0.42", "bk_cloud_id": 0, "bk_host_id": 200142}]},
            }
        }.get(key),
        outputs={},
    )
    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.apply_revoke.FlowOutputHandler.insert_data"
    ) as mock_insert:
        assert service._execute(data, None) is False
    mock_insert.assert_not_called()


@pytest.mark.django_db
def test_precheck_conflict_terminate_does_not_recycle_foreign_active_host():
    from backend.flow.plugins.components.collections.common.exec_host.apply_precheck import (
        ExecHostApplyPrecheckService,
    )

    other_host = _create_host(ip="127.0.0.43", name="exec-host-127.0.0.43", bk_host_id=200143)
    owner = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="owner apply",
        details={"bk_cloud_id": 0, "exec_host_ids": [other_host.id]},
    )
    apply_ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_APPLY,
        creator="admin",
        updater="admin",
        remark="conflict apply",
        details={"bk_cloud_id": 0},
    )
    hosts = [{"ip": "127.0.0.43", "bk_cloud_id": 0, "bk_host_id": 200143}]
    precheck = ExecHostApplyPrecheckService()
    precheck_data = SimpleNamespace(
        get_one_of_inputs=lambda key: {
            "kwargs": {"bk_cloud_id": 0, "uid": apply_ticket.id},
            "global_data": {"uid": apply_ticket.id, "bk_cloud_id": 0, "nodes": {"exechost": hosts}},
        }.get(key),
        outputs=SimpleNamespace(),
    )
    assert precheck._execute(precheck_data, None) is False

    apply_ticket.status = TicketStatus.TERMINATED
    apply_ticket.save(update_fields=["status"])
    _terminated_apply_inner_flow(apply_ticket, hosts)
    recycle_ticket = _recycle_apply_ticket(apply_ticket)
    ticket_data = CalcRecycleApplyHostParamBuilder(recycle_ticket).get_params()["ticket_data"]
    result, recycle_hosts = _run_apply_revoke_with_ticket_data(ticket_data)
    other_host.refresh_from_db()
    owner.refresh_from_db()
    assert result is True
    assert other_host.status == ExecHostStatus.RUNNING.value
    assert owner.details["exec_host_ids"] == [other_host.id]
    assert recycle_hosts == []


@pytest.mark.django_db
def test_destroy_terminate_signal_before_post_callback_still_recycles_destroyed_host():
    host = _create_host(ip="127.0.0.44", name="exec-host-127.0.0.44", bk_host_id=200144)
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_DESTROY,
        creator="admin",
        updater="admin",
        remark="destroy exec host",
        status=TicketStatus.RUNNING,
        details={
            "exec_host_ids": [host.id],
            "destroyed_exec_hosts": [{"exec_host_id": host.id, "bk_host_id": 200144}],
        },
    )
    ExecHost.objects.filter(id=host.id).update(status=ExecHostStatus.DESTROYED.value)
    TicketHandler.ticket_flow_config_init()
    flow = Flow.objects.create(
        ticket=ticket,
        flow_type=FlowType.INNER_FLOW.value,
        flow_obj_id="destroy-inner-{}".format(ticket.id),
        status=TicketFlowStatus.RUNNING.value,
        details={"ticket_data": {"uid": ticket.id}, "controller_info": {}},
    )

    def run_recycle_now(*args, **kwargs):
        from backend.ticket.tasks.ticket_tasks import create_recycle_ticket as create_recycle_ticket_task

        payload = kwargs.get("args") or (args[0] if args else None)
        create_recycle_ticket_task(*payload)

    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.ResourceHandler.standardized_resource_host",
        side_effect=DBMetaException(message="standardize failed"),
    ), patch(
        "backend.ticket.flow_manager.manager.create_recycle_ticket.apply_async", side_effect=run_recycle_now
    ), patch(
        "backend.ticket.flow_manager.manager.notify.send_msg.apply_async"
    ), patch(
        "backend.ticket.flow_manager.manager.add_ticket_audit_event.apply_async"
    ), patch.object(
        TicketFlowManager, "run_next_flow"
    ), patch(
        "backend.configuration.models.dba.DBAdministrator.get_dba_for_db_type", return_value=(["dba"], [], [])
    ):
        flow.status = TicketFlowStatus.TERMINATED.value
        flow.save(update_fields=["status"])

    ticket.refresh_from_db()
    recycle_ticket = Ticket.objects.filter(ticket_type=TicketType.RECYCLE_OLD_HOST).order_by("-id").first()
    assert ticket.status == TicketStatus.TERMINATED
    assert recycle_ticket is not None
    assert recycle_ticket.details["parent_ticket"] == ticket.id
    recycle_host = recycle_ticket.details["recycle_hosts"][0]
    assert recycle_host["bk_host_id"] == 200144
    assert recycle_host["ip"] == "127.0.0.44"
    assert recycle_host["bk_cloud_id"] == 0
    event = MachineEvent.objects.filter(ticket=recycle_ticket, bk_host_id=200144).first()
    assert event is not None
    assert event.ip == "127.0.0.44"
    assert (
        Ticket.objects.filter(ticket_type=TicketType.RECYCLE_OLD_HOST, details__parent_ticket=ticket.id).count() == 1
    )


@pytest.mark.django_db
def test_destroy_fallback_recycle_ticket_creates_machine_event_without_cmdb():
    from backend.ticket.builders.common.recycle import RecycleOldHostFlowBuilder

    host = _create_host(ip="127.0.0.45", name="exec-host-127.0.0.45", bk_host_id=200145)
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_DESTROY,
        creator="admin",
        updater="admin",
        remark="destroy exec host",
        details={
            "exec_host_ids": [host.id],
            "destroyed_exec_hosts": [{"exec_host_id": host.id, "bk_host_id": 200145}],
        },
    )
    ExecHost.objects.filter(id=host.id).update(status=ExecHostStatus.DESTROYED.value)
    TicketHandler.ticket_flow_config_init()

    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.ResourceHandler.standardized_resource_host",
        side_effect=DBMetaException(message="standardize failed"),
    ), patch.object(TicketFlowManager, "run_next_flow"), patch(
        "backend.configuration.models.dba.DBAdministrator.get_dba_for_db_type", return_value=(["dba"], [], [])
    ):
        Ticket.create_recycle_ticket(ticket.id, [], TicketType.RECYCLE_OLD_HOST)

    recycle_ticket = Ticket.objects.filter(
        ticket_type=TicketType.RECYCLE_OLD_HOST, details__parent_ticket=ticket.id
    ).first()
    assert recycle_ticket is not None
    recycle_host = recycle_ticket.details["recycle_hosts"][0]
    assert recycle_host["bk_host_id"] == 200145
    assert recycle_host["ip"] == "127.0.0.45"
    assert recycle_host["bk_cloud_id"] == 0
    RecycleOldHostFlowBuilder(recycle_ticket).patch_ticket_detail()
    event = MachineEvent.objects.filter(ticket=recycle_ticket, bk_host_id=200145).first()
    assert event is not None
    assert event.ip == "127.0.0.45"
    assert event.bk_host_id == 200145


@pytest.mark.django_db
def test_rebuild_ticket_recycle_hosts_reuses_complete_records():
    from backend.flow.plugins.components.collections.common.exec_host.destroy_meta import rebuild_ticket_recycle_hosts

    host = _create_host(ip="127.0.0.46", name="exec-host-127.0.0.46", bk_host_id=200146)
    recycle_hosts = [
        {
            "bk_host_id": 200146,
            "host_id": 200146,
            "ip": "127.0.0.46",
            "bk_cloud_id": 0,
            "os_name": "linux",
            "os_type": "1",
        }
    ]
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.EXEC_HOST_DESTROY,
        creator="admin",
        updater="admin",
        remark="destroy exec host",
        details={
            "exec_host_ids": [host.id],
            "destroyed_exec_hosts": [
                {
                    "exec_host_id": host.id,
                    "bk_host_id": 200146,
                    "ip": "127.0.0.46",
                    "bk_cloud_id": 0,
                    "os_type": "1",
                }
            ],
            "recycle_hosts": recycle_hosts,
        },
    )
    with patch(
        "backend.flow.plugins.components.collections.common.exec_host.destroy_meta.ResourceHandler.standardized_resource_host"
    ) as mock_standardize:
        result = rebuild_ticket_recycle_hosts(ticket.id)
    mock_standardize.assert_not_called()
    assert result[0]["ip"] == "127.0.0.46"
    assert result[0]["bk_host_id"] == 200146
    ticket.refresh_from_db()
    assert ticket.details["recycle_hosts"][0]["bk_cloud_id"] == 0
