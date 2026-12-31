# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostLeaseStatus, ExecHostStatus
from backend.ticket.builders.mongodb.mongo_dts import (
    MongoDBDtsCleanupDetailSerializer,
    MongoDBDtsDetailSerializer,
    MongoDBDtsFlowBuilder,
    MongoDBDtsFlowParamBuilder,
)
from backend.ticket.constants import TicketType
from backend.ticket.models import Ticket


def test_dts_info_does_not_require_host_source():
    serializer = MongoDBDtsDetailSerializer.DtsInfoSerializer(data={"source_cluster_id": 1, "target_cluster_id": 2})
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data.get("exec_host_id") is None


def test_dts_cleanup_info_allows_missing_host_when_ticket_persisted():
    serializer = MongoDBDtsCleanupDetailSerializer.CleanupInfoSerializer(
        data={"source_cluster_id": 1, "target_cluster_id": 2, "source_root_id": "abcdef12345678"}
    )
    assert serializer.is_valid(), serializer.errors


def test_dts_builder_does_not_apply_resource_pool():
    assert MongoDBDtsFlowBuilder.resource_apply_builder is None
    assert MongoDBDtsFlowBuilder.resource_batch_apply_builder is None
    ticket = SimpleNamespace(details={"ip_source": "resource_pool", "infos": [{}]})
    builder = MongoDBDtsFlowBuilder(ticket)
    assert builder.need_resource_pool is False
    fields = MongoDBDtsDetailSerializer().fields
    assert "resource_spec" not in fields
    info_fields = MongoDBDtsDetailSerializer.DtsInfoSerializer().fields
    assert "resource_spec" not in info_fields
    assert "count" not in info_fields
    assert info_fields["exec_host_id"].required is False


@pytest.mark.django_db
def test_dts_post_callback_releases_lease():
    host = ExecHost.objects.create(
        name="exec-host-127.0.0.2",
        bk_biz_id=3,
        bk_cloud_id=0,
        status=ExecHostStatus.RUNNING.value,
        ip="127.0.0.2",
        max_slots=4,
        used_slots=1,
    )
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.MONGODB_DTS,
        creator="admin",
        updater="admin",
        remark="mongo dts",
        details={"infos": [{"source_cluster_id": 1, "target_cluster_id": 2}]},
    )
    ExecHostLease.objects.create(
        exec_host=host,
        root_id="dtsrootid00001",
        ticket_id=ticket.id,
        cluster_id=1,
        status=ExecHostLeaseStatus.ACQUIRED.value,
    )
    builder = MongoDBDtsFlowBuilder(ticket)
    with patch.object(ticket, "current_flow", return_value=SimpleNamespace(flow_obj_id="dtsrootid00001")):
        builder.post_callback()
    host.refresh_from_db()
    lease = ExecHostLease.objects.get(root_id="dtsrootid00001")
    assert lease.status == ExecHostLeaseStatus.RELEASED.value
    assert host.used_slots == 0
    assert MongoDBDtsFlowParamBuilder.controller.__name__ == "mongo_dts"
