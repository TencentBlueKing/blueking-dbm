# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.utils.crypto import get_random_string
from rest_framework import serializers

from backend.db_meta.enums import AccessLayer, ClusterType, InstanceRole, InstanceStatus, MachineType
from backend.db_meta.models import BKCity, Cluster, LogicalCity, Machine, ProxyInstance, StorageInstance
from backend.flow.utils.mongodb.restart_target_resolver import InstanceRestartPayloadSerializer
from backend.ticket.builders.common.constants import OperaObjType
from backend.ticket.builders.mongodb.mongo_instance_reload import (
    MongoDBInstanceReloadApplyFlowBuilder,
    MongoDBInstanceReloadDetailSerializer,
    MongoDBInstanceReloadFlowParamBuilder,
)
from backend.ticket.constants import TicketType

pytestmark = pytest.mark.django_db

BK_BIZ_ID = 3
BK_CLOUD_ID = 2
MONGOS_HOST_ID = 91001
MONGOD_HOST_ID = 91002
MISSING_HOST_ID = 91999


@pytest.fixture
def mongodb_city():
    logic_city = LogicalCity.objects.create(name=get_random_string(6))
    city = BKCity.objects.create(
        bk_idc_city_id=int(get_random_string(6, allowed_chars="123456789")),
        bk_idc_city_name=get_random_string(6),
        logical_city=logic_city,
    )
    yield city
    city.delete()
    logic_city.delete()


@pytest.fixture
def mongodb_reload_meta(mongodb_city):
    cluster = Cluster.objects.create(
        name=get_random_string(6),
        alias=get_random_string(6),
        cluster_type=ClusterType.MongoShardedCluster,
        immute_domain=f"mongo.{get_random_string(6)}.db",
        bk_biz_id=BK_BIZ_ID,
        db_module_id=1,
        major_version="MongoDB-4.4",
        bk_cloud_id=BK_CLOUD_ID,
        region="test_region",
    )
    mongos_machine = Machine.objects.create(
        ip="1.1.1.1",
        bk_city=mongodb_city,
        bk_biz_id=BK_BIZ_ID,
        bk_host_id=MONGOS_HOST_ID,
        machine_type=MachineType.MONGOS,
        cluster_type=ClusterType.MongoShardedCluster,
        access_layer=AccessLayer.PROXY,
        bk_cloud_id=BK_CLOUD_ID,
    )
    mongod_machine = Machine.objects.create(
        ip="2.2.2.2",
        bk_city=mongodb_city,
        bk_biz_id=BK_BIZ_ID,
        bk_host_id=MONGOD_HOST_ID,
        machine_type=MachineType.MONGODB,
        cluster_type=ClusterType.MongoShardedCluster,
        access_layer=AccessLayer.STORAGE,
        bk_cloud_id=BK_CLOUD_ID,
    )
    mongos = ProxyInstance.objects.create(
        machine=mongos_machine,
        port=27017,
        cluster_type=ClusterType.MongoShardedCluster,
        bk_biz_id=BK_BIZ_ID,
        access_layer=AccessLayer.PROXY,
        machine_type=MachineType.MONGOS,
        status=InstanceStatus.RUNNING.value,
        version="MongoDB-4.4",
    )
    mongos.cluster.add(cluster)
    mongod = StorageInstance.objects.create(
        machine=mongod_machine,
        port=27018,
        cluster_type=ClusterType.MongoShardedCluster,
        bk_biz_id=BK_BIZ_ID,
        instance_role=InstanceRole.MONGO_M1,
        machine_type=MachineType.MONGODB,
        status=InstanceStatus.RUNNING.value,
        version="MongoDB-4.4",
    )
    mongod.cluster.add(cluster)
    yield {
        "cluster": cluster,
        "mongos_machine": mongos_machine,
        "mongod_machine": mongod_machine,
        "mongos": mongos,
        "mongod": mongod,
    }
    ProxyInstance.objects.filter(id=mongos.id).delete()
    StorageInstance.objects.filter(id=mongod.id).delete()
    Machine.objects.filter(bk_host_id__in=[MONGOS_HOST_ID, MONGOD_HOST_ID]).delete()
    cluster.delete()


def _builder(details):
    ticket = SimpleNamespace(
        id=10001,
        ticket_type=TicketType.MONGODB_INSTANCE_RELOAD,
        creator="tester",
        bk_biz_id=BK_BIZ_ID,
        details=details,
    )
    return MongoDBInstanceReloadFlowParamBuilder(ticket)


def test_format_machine_ticket_data_fills_mongos_bk_cloud_id(mongodb_reload_meta):
    builder = _builder(
        {
            "target_select_mode": OperaObjType.MACHINE,
            "infos": [{"bk_host_id": MONGOS_HOST_ID, "ip": "1.1.1.1"}],
        }
    )
    builder.format_ticket_data()
    info = builder.ticket_data["infos"][0]
    assert info["bk_cloud_id"] == BK_CLOUD_ID
    assert info["ip"] == "1.1.1.1"
    assert info["role"] == MachineType.MONGOS.value
    assert info["db_version"] == "MongoDB-4.4"

    serializer = InstanceRestartPayloadSerializer(
        data={
            "uid": 10001,
            "created_by": "tester",
            "bk_biz_id": BK_BIZ_ID,
            "infos": builder.ticket_data["infos"],
        }
    )
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["bk_cloud_id"] == BK_CLOUD_ID


def test_format_machine_ticket_data_fills_mongod_bk_cloud_id(mongodb_reload_meta):
    builder = _builder(
        {
            "target_select_mode": OperaObjType.MACHINE,
            "infos": [{"bk_host_id": MONGOD_HOST_ID, "ip": "2.2.2.2"}],
        }
    )
    builder.format_ticket_data()
    info = builder.ticket_data["infos"][0]
    assert info["bk_cloud_id"] == BK_CLOUD_ID
    assert info["role"] == MachineType.MONGODB.value


def test_format_instance_ticket_data_fills_mongos(mongodb_reload_meta):
    cluster = mongodb_reload_meta["cluster"]
    mongos = mongodb_reload_meta["mongos"]
    builder = _builder(
        {
            "target_select_mode": OperaObjType.INSTANCE,
            "infos": [
                {
                    "cluster_id": cluster.id,
                    "bk_host_id": MONGOS_HOST_ID,
                    "instance_id": mongos.id,
                    "port": 27017,
                }
            ],
        }
    )
    builder.format_ticket_data()
    info = builder.ticket_data["infos"][0]
    assert info["bk_cloud_id"] == BK_CLOUD_ID
    assert info["ip"] == "1.1.1.1"
    assert info["role"] == MachineType.MONGOS.value


def test_format_machine_ticket_data_missing_host_raises(mongodb_reload_meta):
    builder = _builder(
        {
            "target_select_mode": OperaObjType.MACHINE,
            "infos": [{"bk_host_id": MISSING_HOST_ID, "ip": "3.3.3.3"}],
        }
    )
    with pytest.raises(serializers.ValidationError, match="未找到 MongoDB 实例"):
        builder.format_ticket_data()


def test_reload_serializer_rejects_missing_mongos_host(mongodb_reload_meta):
    serializer = MongoDBInstanceReloadDetailSerializer(
        context={"bk_biz_id": BK_BIZ_ID},
        data={
            "target_select_mode": OperaObjType.MACHINE,
            "infos": [{"bk_host_id": MISSING_HOST_ID, "ip": "3.3.3.3"}],
        },
    )
    assert not serializer.is_valid()
    assert "infos" in serializer.errors


def test_reload_serializer_accepts_mongos_machine(mongodb_reload_meta):
    serializer = MongoDBInstanceReloadDetailSerializer(
        context={"bk_biz_id": BK_BIZ_ID},
        data={
            "target_select_mode": OperaObjType.MACHINE,
            "infos": [{"bk_host_id": MONGOS_HOST_ID, "ip": "1.1.1.1"}],
        },
    )
    assert serializer.is_valid(), serializer.errors
    assert "mongos_restart_concurrency" not in serializer.validated_data
    assert "serial_restart_mongos" not in serializer.validated_data


def test_reload_serializer_mongos_restart_concurrency(mongodb_reload_meta):
    data = {
        "target_select_mode": OperaObjType.MACHINE,
        "infos": [{"bk_host_id": MONGOS_HOST_ID, "ip": "1.1.1.1"}],
    }
    serializer = MongoDBInstanceReloadDetailSerializer(
        context={"bk_biz_id": BK_BIZ_ID}, data={**data, "mongos_restart_concurrency": 3, "serial_restart_mongos": True}
    )
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["mongos_restart_concurrency"] == 3
    assert serializer.validated_data["serial_restart_mongos"] is True

    invalid = MongoDBInstanceReloadDetailSerializer(
        data={**data, "mongos_restart_concurrency": 0}, context={"bk_biz_id": BK_BIZ_ID}
    )
    assert not invalid.is_valid()
    assert "mongos_restart_concurrency" in invalid.errors


def test_reload_serializer_accepts_mongos_instance(mongodb_reload_meta):
    cluster = mongodb_reload_meta["cluster"]
    mongos = mongodb_reload_meta["mongos"]
    serializer = MongoDBInstanceReloadDetailSerializer(
        context={"bk_biz_id": BK_BIZ_ID},
        data={
            "target_select_mode": OperaObjType.INSTANCE,
            "infos": [
                {
                    "cluster_id": cluster.id,
                    "bk_host_id": MONGOS_HOST_ID,
                    "instance_id": mongos.id,
                    "port": 27017,
                }
            ],
        },
    )
    assert serializer.is_valid(), serializer.errors


def _serializer(mode, infos, bk_biz_id=BK_BIZ_ID):
    return MongoDBInstanceReloadDetailSerializer(
        data={"target_select_mode": mode, "infos": infos},
        context={"bk_biz_id": bk_biz_id, "ticket_type": TicketType.MONGODB_INSTANCE_RELOAD},
    )


def _instance_info(instance, cluster_id):
    return {
        "cluster_id": cluster_id,
        "bk_host_id": instance.machine.bk_host_id,
        "instance_id": instance.id,
        "port": instance.port,
    }


def test_format_cluster_ticket_data_with_mongos_only(mongodb_reload_meta):
    cluster = mongodb_reload_meta["cluster"]
    StorageInstance.objects.filter(id=mongodb_reload_meta["mongod"].id).delete()
    builder = _builder({"target_select_mode": OperaObjType.CLUSTER, "infos": [{"cluster_id": cluster.id}]})
    builder.format_ticket_data()
    info = builder.ticket_data["infos"][0]
    assert info["bk_cloud_id"] == BK_CLOUD_ID
    assert info["role"] == MachineType.MONGOS.value
    assert _serializer(OperaObjType.CLUSTER, [{"cluster_id": cluster.id}]).is_valid()


def test_reload_serializer_rejects_empty_infos():
    serializer = _serializer(OperaObjType.INSTANCE, [])
    assert not serializer.is_valid()
    assert "infos" in serializer.errors


def test_reload_serializer_rejects_other_biz_targets(mongodb_reload_meta):
    cluster = mongodb_reload_meta["cluster"]
    cases = [
        (OperaObjType.MACHINE, {"bk_host_id": MONGOS_HOST_ID, "ip": "1.1.1.1"}),
        (OperaObjType.INSTANCE, _instance_info(mongodb_reload_meta["mongos"], cluster.id)),
        (OperaObjType.CLUSTER, {"cluster_id": cluster.id}),
    ]
    for mode, info in cases:
        accepted = _serializer(mode, [info])
        assert accepted.is_valid(), accepted.errors
        rejected = _serializer(mode, [info], bk_biz_id=BK_BIZ_ID + 1)
        assert not rejected.is_valid()
        assert "infos" in rejected.errors


def test_reload_serializer_rejects_non_mongo_targets(mongodb_reload_meta):
    Cluster.objects.filter(id=mongodb_reload_meta["cluster"].id).update(cluster_type=ClusterType.TenDBHA)
    serializer = _serializer(OperaObjType.MACHINE, [{"bk_host_id": MONGOS_HOST_ID, "ip": "1.1.1.1"}])
    assert not serializer.is_valid()
    assert "infos" in serializer.errors


def test_reload_serializer_rejects_mismatched_instance_ids(mongodb_reload_meta):
    info = _instance_info(mongodb_reload_meta["mongos"], mongodb_reload_meta["cluster"].id)
    for field in ("cluster_id", "instance_id"):
        serializer = _serializer(OperaObjType.INSTANCE, [{**info, field: info[field] + 1000}])
        assert not serializer.is_valid()
        assert "infos" in serializer.errors


def test_patch_instance_details_includes_mongos(mongodb_reload_meta):
    cluster_id = mongodb_reload_meta["cluster"].id
    mongos = mongodb_reload_meta["mongos"]
    mongod = mongodb_reload_meta["mongod"]
    # Give the storage instance the same primary key as the proxy to cover id collisions.
    storage_pk = mongod.pk
    StorageInstance.objects.filter(pk=storage_pk).delete()
    mongod.pk = mongos.pk
    mongod.save(force_insert=True)
    mongod.cluster.add(cluster_id)
    try:
        ticket = SimpleNamespace(
            bk_biz_id=BK_BIZ_ID,
            details={
                "target_select_mode": OperaObjType.INSTANCE,
                "infos": [_instance_info(mongos, cluster_id), _instance_info(mongod, cluster_id)],
            },
        )
        MongoDBInstanceReloadApplyFlowBuilder(ticket).patch_instance_details()
        by_host_port = ticket.details["instances_by_host_port"]
        assert by_host_port[f"{MONGOS_HOST_ID}:27017"]["ip"] == "1.1.1.1"
        assert by_host_port[f"{MONGOD_HOST_ID}:27018"]["ip"] == "2.2.2.2"
        assert mongos.id in ticket.details["instances"]
    finally:
        StorageInstance.objects.filter(pk=mongod.pk).delete()


def test_autofix_reload_targets_only_listed_mongos_ports(mongodb_reload_meta):
    from backend.db_services.mongodb.autofix import mongodb_autofix_ticket as autofix

    cluster = mongodb_reload_meta["cluster"]
    mongos = mongodb_reload_meta["mongos"]
    other = ProxyInstance.objects.create(
        machine=mongos.machine,
        port=27019,
        cluster_type=ClusterType.MongoShardedCluster,
        bk_biz_id=BK_BIZ_ID,
        access_layer=AccessLayer.PROXY,
        machine_type=MachineType.MONGOS,
        status=InstanceStatus.RUNNING.value,
        version="MongoDB-4.4",
    )
    other.cluster.add(cluster)
    core = SimpleNamespace(
        id=1,
        bk_biz_id=BK_BIZ_ID,
        bk_cloud_id=BK_CLOUD_ID,
        ip="1.1.1.1",
        bk_host_id=MONGOS_HOST_ID,
        ports=[27017],
        cluster_id=cluster.id,
        immute_domain=cluster.immute_domain,
        pre_ticket_id=0,
    )
    try:
        with (
            patch.object(autofix, "_apply_followup_approval_flags"),
            patch.object(autofix.Ticket, "create_ticket", return_value=SimpleNamespace(id=1)) as create_ticket,
            patch.object(autofix.notify.send_msg, "apply_async"),
        ):
            autofix.create_mongo_reload_ticket(core, creator="tester")
            details = create_ticket.call_args.kwargs["details"]
            assert details["target_select_mode"] == OperaObjType.INSTANCE.value
            assert details["serial_restart_mongos"] is True
            assert [(info["instance_id"], info["port"]) for info in details["infos"]] == [(mongos.id, 27017)]

            builder = _builder(details)
            builder.format_ticket_data()
            assert builder.ticket_data["infos"][0]["bk_cloud_id"] == BK_CLOUD_ID

            core.bk_host_id = 0
            autofix.create_mongo_reload_ticket(core, creator="tester")
            assert create_ticket.call_args.kwargs["details"]["infos"][0]["bk_host_id"] == MONGOS_HOST_ID

            core.bk_host_id = MONGOS_HOST_ID
            core.ports = [27017, 27019]
            autofix.create_mongo_reload_ticket(core, creator="tester")
            assert [info["port"] for info in create_ticket.call_args.kwargs["details"]["infos"]] == [27017, 27019]

            core.ports = [27017, 27999]
            assert autofix.create_mongo_reload_ticket(core, creator="tester") is None
            assert create_ticket.call_count == 3

            second_cluster = Cluster.objects.get(id=cluster.id)
            second_cluster.pk = None
            second_cluster.name = get_random_string(6)
            second_cluster.immute_domain = f"mongo.{get_random_string(6)}.db"
            second_cluster.save()
            try:
                mongos.cluster.add(second_cluster)
                core.ports = [27017]
                core.cluster_id = second_cluster.id
                autofix.create_mongo_reload_ticket(core, creator="tester")
                assert create_ticket.call_args.kwargs["details"]["infos"][0]["cluster_id"] == second_cluster.id
            finally:
                mongos.cluster.remove(second_cluster)
                second_cluster.delete()
    finally:
        ProxyInstance.objects.filter(id=other.id).delete()


def test_reload_serializer_requires_biz_context(mongodb_reload_meta):
    serializer = MongoDBInstanceReloadDetailSerializer(
        data={"target_select_mode": OperaObjType.MACHINE, "infos": [{"bk_host_id": MONGOS_HOST_ID, "ip": "1.1.1.1"}]}
    )
    assert not serializer.is_valid()
    assert "infos" in serializer.errors


def test_reload_serializer_rejects_mixed_clouds(mongodb_reload_meta):
    cluster = mongodb_reload_meta["cluster"]
    mongod = mongodb_reload_meta["mongod"]
    other_cluster = Cluster.objects.get(id=cluster.id)
    other_cluster.pk = None
    other_cluster.name = get_random_string(6)
    other_cluster.immute_domain = f"mongo.{get_random_string(6)}.db"
    other_cluster.bk_cloud_id = BK_CLOUD_ID + 1
    other_cluster.save()
    mongod.cluster.set([other_cluster])
    try:
        cases = [
            (
                OperaObjType.MACHINE,
                [{"bk_host_id": MONGOS_HOST_ID, "ip": "1.1.1.1"}, {"bk_host_id": MONGOD_HOST_ID, "ip": "2.2.2.2"}],
            ),
            (
                OperaObjType.INSTANCE,
                [_instance_info(mongodb_reload_meta["mongos"], cluster.id), _instance_info(mongod, other_cluster.id)],
            ),
            (OperaObjType.CLUSTER, [{"cluster_id": cluster.id}, {"cluster_id": other_cluster.id}]),
        ]
        for mode, infos in cases:
            serializer = _serializer(mode, infos)
            assert not serializer.is_valid()
            assert "同一云区域" in str(serializer.errors["infos"])
    finally:
        mongod.cluster.set([cluster])
        other_cluster.delete()


def test_autofix_reload_marks_core_failed_without_ticket():
    from unittest.mock import MagicMock

    from backend.db_services.mongodb.autofix import ticket_create
    from backend.db_services.mongodb.autofix.enums import MongoAutofixStatus

    core = MagicMock(bk_biz_id=BK_BIZ_ID)
    with (
        patch.object(ticket_create, "_mongodb_dba", return_value="admin"),
        patch.object(ticket_create, "_create_mongo_reload_ticket", return_value=None),
        patch.object(ticket_create, "write_autofix_log") as write_log,
    ):
        assert ticket_create.create_mongo_reload_ticket(core) is None
    assert core.deal_status == MongoAutofixStatus.FAIL.value
    core.save.assert_called_once()
    write_log.assert_called_once()
