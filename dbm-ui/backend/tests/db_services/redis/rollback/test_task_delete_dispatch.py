# -*- coding: utf-8 -*-
from unittest.mock import MagicMock, patch

import pytest
from rest_framework.exceptions import ValidationError

import backend.ticket.builders.redis.redis_toolbox_datastruct_task_delete as builder_module
from backend.db_meta.enums import DestroyedStatus
from backend.flow.engine.bamboo.scene.redis.redis_data_structure_task_delete import RedisDataStructureTaskDeleteFlow
from backend.ticket.builders.redis.redis_toolbox_datastruct_task_delete import (
    RedisDataStructureTaskDeleteDetailSerializer,
)
from backend.ticket.constants import TicketType

BUILDER = "backend.ticket.builders.redis.redis_toolbox_datastruct_task_delete"
FLOW = "backend.flow.engine.bamboo.scene.redis.redis_data_structure_task_delete"


def _task(task_id=7, version="rollback", destroyed=DestroyedStatus.NOT_DESTROYED):
    task = MagicMock()
    task.id = task_id
    task.prod_cluster = "cache.example.db"
    task.prod_cluster_id = 8
    task.bk_cloud_id = 0
    task.related_rollback_bill_id = 100
    task.destroyed_status = destroyed
    task.rollback_version = version
    return task


BK_BIZ_ID = 3


def _validate(attr):
    serializer = RedisDataStructureTaskDeleteDetailSerializer.InfoSerializer(context={"bk_biz_id": BK_BIZ_ID})
    return serializer.validate(attr)


def test_task_id_alone_fills_the_rest_from_the_record():
    with patch(f"{BUILDER}.TbTendisRollbackTasks") as model:
        model.DoesNotExist = Exception
        model.objects.get.return_value = _task()
        attr = _validate({"task_id": 7})

    model.objects.get.assert_called_once_with(id=7, bk_biz_id=BK_BIZ_ID)
    assert attr == {
        "task_id": 7,
        "prod_cluster": "cache.example.db",
        "cluster_id": 8,
        "bk_cloud_id": 0,
        "related_rollback_bill_id": 100,
    }


def test_task_id_must_point_to_an_undestroyed_record():
    with patch(f"{BUILDER}.TbTendisRollbackTasks") as model:
        model.DoesNotExist = Exception
        model.objects.get.return_value = _task(destroyed=DestroyedStatus.DESTROYED)
        with pytest.raises(ValidationError):
            _validate({"task_id": 7})


def test_task_id_of_another_biz_is_rejected_as_missing():
    class DoesNotExist(Exception):
        pass

    with patch(f"{BUILDER}.TbTendisRollbackTasks") as model:
        model.DoesNotExist = DoesNotExist
        model.objects.get.side_effect = DoesNotExist
        with pytest.raises(ValidationError) as exc:
            _validate({"task_id": 7})

    model.objects.get.assert_called_once_with(id=7, bk_biz_id=BK_BIZ_ID)
    assert "不存在" in str(exc.value)


def _legacy_attr():
    return {"related_rollback_bill_id": "100", "cluster_id": 8, "bk_cloud_id": 0}


def _patch_legacy(records):
    cluster = MagicMock(immute_domain="cache.example.db")
    cluster_patch = patch(f"{BUILDER}.Cluster")
    task_patch = patch(f"{BUILDER}.TbTendisRollbackTasks")
    cluster_model = cluster_patch.start()
    task_model = task_patch.start()
    cluster_model.objects.get.return_value = cluster
    task_model.objects.filter.return_value.__getitem__.return_value = records
    return [cluster_patch, task_patch]


def test_legacy_params_resolving_to_one_record_get_a_task_id():
    patches = _patch_legacy([_task(task_id=5, version="datastructure")])
    try:
        attr = _validate(_legacy_attr())
    finally:
        for p in patches:
            p.stop()
    assert attr["task_id"] == 5
    assert attr["prod_cluster"] == "cache.example.db"


def test_legacy_params_only_match_records_of_the_ticket_biz():
    patches = _patch_legacy([])
    task_model = builder_module.TbTendisRollbackTasks
    try:
        with pytest.raises(ValidationError) as exc:
            _validate(_legacy_attr())
    finally:
        for p in patches:
            p.stop()
    assert task_model.objects.filter.call_args.kwargs["bk_biz_id"] == BK_BIZ_ID
    assert "没有找到未销毁的实例" in str(exc.value)


def test_legacy_params_matching_several_records_are_rejected():
    patches = _patch_legacy([_task(task_id=5), _task(task_id=6)])
    try:
        with pytest.raises(ValidationError) as exc:
            _validate(_legacy_attr())
    finally:
        for p in patches:
            p.stop()
    assert "task_id" in str(exc.value)


def test_legacy_params_must_be_complete_without_task_id():
    with pytest.raises(ValidationError) as exc:
        _validate({"related_rollback_bill_id": "100"})
    assert "cluster_id" in str(exc.value)


def _flow():
    return RedisDataStructureTaskDeleteFlow(
        root_id="root-1",
        data={
            "uid": "uid-1",
            "bk_biz_id": 3,
            "ticket_type": TicketType.REDIS_DATA_STRUCTURE_TASK_DELETE.value,
            "infos": [
                {"task_id": 1, "related_rollback_bill_id": 100, "prod_cluster": "a.db", "rollback_version": "x"},
                {
                    "task_id": 2,
                    "related_rollback_bill_id": 100,
                    "prod_cluster": "b.db",
                    "rollback_version": "rollback",
                },
                {"related_rollback_bill_id": 200, "prod_cluster": "c.db"},
            ],
        },
    )


@patch(f"{FLOW}.Builder")
@patch(f"{FLOW}.RedisRollbackDestroyFlow")
@patch.object(RedisDataStructureTaskDeleteFlow, "build_cluster_task_delete")
@patch(f"{FLOW}.TbTendisRollbackTasks")
def test_flow_dispatches_by_the_stored_version(task_model, v1_build, v2_flow, builder):
    versions = {1: "rollback", 2: "datastructure"}
    task_model.objects.filter.side_effect = lambda id: MagicMock(
        values_list=MagicMock(return_value=MagicMock(first=MagicMock(return_value=versions[id])))
    )
    v1_build.side_effect = lambda info: "v1-" + info["prod_cluster"]
    v2_flow.return_value.build_cluster_destroy.side_effect = lambda info: "v2-" + info["prod_cluster"]

    _flow().redis_rollback_task_delete_flow()

    subs = builder.return_value.add_parallel_sub_pipeline.call_args.kwargs["sub_flow_list"]
    assert subs == ["v2-a.db", "v1-b.db", "v1-c.db"]
    queried = [call.kwargs["id"] for call in task_model.objects.filter.call_args_list]
    assert queried == [1, 2], "infos without task_id must not be looked up"


def _create_orphan_task(
    bk_biz_id=BK_BIZ_ID,
    prod_cluster_id=9801,
    prod_cluster="deleted.example.db",
    related_rollback_bill_id="8801",
    bk_cloud_id=0,
    temp_ip="2.2.2.2",
):
    from backend.db_services.redis.rollback.models import TbTendisRollbackTasks

    return TbTendisRollbackTasks.objects.create(
        related_rollback_bill_id=related_rollback_bill_id,
        bk_biz_id=bk_biz_id,
        bk_cloud_id=bk_cloud_id,
        prod_cluster_type="TwemproxyRedisInstance",
        prod_cluster_id=prod_cluster_id,
        prod_cluster=prod_cluster,
        prod_instance_range=["1.1.1.1:30000"],
        temp_cluster_type="TwemproxyRedisInstance",
        temp_instance_range=[f"{temp_ip}:30000"],
        temp_cluster_proxy=f"{temp_ip}:50000",
        prod_temp_instance_pairs=[["1.1.1.1:30000", f"{temp_ip}:30000"]],
        host_count=1,
        recovery_time_point="2026-01-01 01:00:00",
        status=1,
        destroyed_status=DestroyedStatus.NOT_DESTROYED,
        rollback_version="rollback",
    )


@pytest.mark.django_db
@pytest.mark.parametrize("use_task_id", [True, False])
def test_outer_serializer_allows_orphan_task_when_source_cluster_deleted(use_task_id):
    from backend.db_meta.models import Cluster

    cluster_id = 9801 if use_task_id else 9802
    bill_id = "8801" if use_task_id else "8802"
    task = _create_orphan_task(prod_cluster_id=cluster_id, related_rollback_bill_id=bill_id)
    assert not Cluster.objects.filter(id=cluster_id).exists()

    item = (
        {"task_id": task.id}
        if use_task_id
        else {"related_rollback_bill_id": bill_id, "cluster_id": cluster_id, "bk_cloud_id": 0}
    )
    serializer = RedisDataStructureTaskDeleteDetailSerializer(
        data={"infos": [item]},
        context={"bk_biz_id": BK_BIZ_ID, "ticket_type": TicketType.REDIS_DATA_STRUCTURE_TASK_DELETE.value},
    )
    assert serializer.is_valid(), serializer.errors
    info = serializer.validated_data["infos"][0]
    assert info["task_id"] == task.id
    assert info["cluster_id"] == cluster_id
    assert info["prod_cluster"] == "deleted.example.db"


@pytest.mark.django_db
def test_outer_serializer_rejects_cross_biz_when_source_cluster_deleted():
    task = _create_orphan_task(bk_biz_id=BK_BIZ_ID + 1, prod_cluster_id=9804, related_rollback_bill_id="8804")

    by_id = RedisDataStructureTaskDeleteDetailSerializer(
        data={"infos": [{"task_id": task.id}]},
        context={"bk_biz_id": BK_BIZ_ID, "ticket_type": TicketType.REDIS_DATA_STRUCTURE_TASK_DELETE.value},
    )
    assert not by_id.is_valid()

    by_legacy = RedisDataStructureTaskDeleteDetailSerializer(
        data={"infos": [{"related_rollback_bill_id": "8804", "cluster_id": 9804, "bk_cloud_id": 0}]},
        context={"bk_biz_id": BK_BIZ_ID, "ticket_type": TicketType.REDIS_DATA_STRUCTURE_TASK_DELETE.value},
    )
    assert not by_legacy.is_valid()
