# -*- coding: utf-8 -*-
import io
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.db_services.taskflow.views.redis import KeyOpsViewSet
from backend.flow.models import FlowTree
from backend.ticket.builders.redis.redis_value_extract import (
    RedisValueExtractFlowParamBuilder,
    persist_value_extract_key_counts,
    resolve_rule_key_count,
    result_files,
)
from backend.ticket.constants import TicketFlowStatus, TicketType
from backend.ticket.models import Ticket


def _ticket(**kwargs):
    defaults = {
        "ticket_type": TicketType.REDIS_VALUES_EXTRACT,
        "details": {"rules": [{"cluster_id": 1, "domain": "cache.test.db"}]},
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def test_result_files_excludes_key_count_sidecar():
    files = [
        {"name": "127.0.0.1.30000.values.json", "size": 10},
        {"name": "key_count.json", "size": 16},
    ]
    assert [item["name"] for item in result_files(files)] == ["127.0.0.1.30000.values.json"]


def test_resolve_rule_key_count_zero_from_details():
    ticket = _ticket(details={"rules": [{"cluster_id": 1, "domain": "cache.test.db", "key_count": 0}]})
    assert resolve_rule_key_count(ticket, {"cluster_id": 1}, None, "/redis/keyfiles/3/1.cache.test.db", []) == 0


def test_resolve_rule_key_count_missing_is_none():
    ticket = _ticket()
    storage = MagicMock()
    files = [{"name": "127.0.0.1.30000.values.json", "size": 10}]
    assert resolve_rule_key_count(ticket, {"cluster_id": 1}, storage, "/path", files) is None
    storage.open.assert_not_called()


def test_resolve_rule_key_count_from_sidecar_when_details_missing():
    ticket = _ticket()
    storage = MagicMock()
    storage.open.return_value.__enter__.return_value = io.BytesIO(json.dumps({"key_count": 3}).encode())
    files = [
        {"name": "127.0.0.1.30000.values.json", "size": 10},
        {"name": "key_count.json", "size": 16},
    ]
    assert resolve_rule_key_count(ticket, {"cluster_id": 1}, storage, "/path", files) == 3
    storage.open.assert_called_once()


@pytest.mark.django_db
def test_persist_value_extract_key_counts_writes_zero_and_skips_missing():
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.REDIS_VALUES_EXTRACT,
        creator="admin",
        updater="admin",
        remark="value extract",
        details={
            "rules": [
                {"cluster_id": 1, "domain": "cache.a.db"},
                {"cluster_id": 2, "domain": "cache.b.db"},
            ]
        },
    )
    storage = MagicMock()

    def listdir(path):
        if path.endswith("cache.a.db"):
            return [], [{"name": "key_count.json", "size": 16}]
        return [], [{"name": "127.0.0.2.30000.values.json", "size": 8}]

    storage.listdir.side_effect = listdir
    storage.open.return_value.__enter__.return_value = io.BytesIO(json.dumps({"key_count": 0}).encode())

    with patch("backend.ticket.builders.redis.redis_value_extract.get_storage", return_value=storage):
        persist_value_extract_key_counts(ticket)

    ticket.refresh_from_db()
    assert ticket.details["rules"][0]["key_count"] == 0
    assert "key_count" not in ticket.details["rules"][1]


@pytest.mark.django_db
def test_persist_value_extract_key_counts_listdir_error_does_not_raise():
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.REDIS_VALUES_EXTRACT,
        creator="admin",
        updater="admin",
        remark="value extract",
        details={"rules": [{"cluster_id": 1, "domain": "cache.a.db"}]},
    )
    storage = MagicMock()
    storage.listdir.side_effect = TimeoutError("bkrepo timeout")
    with patch("backend.ticket.builders.redis.redis_value_extract.get_storage", return_value=storage):
        persist_value_extract_key_counts(ticket)
    ticket.refresh_from_db()
    assert "key_count" not in ticket.details["rules"][0]


@pytest.mark.django_db
def test_post_callback_listdir_error_does_not_raise():
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.REDIS_VALUES_EXTRACT,
        creator="admin",
        updater="admin",
        remark="value extract",
        details={"rules": [{"cluster_id": 1, "domain": "cache.a.db"}]},
    )
    flow = SimpleNamespace(status=TicketFlowStatus.SUCCEEDED.value, flow_obj_id="rootvalueextract02")
    storage = MagicMock()
    storage.listdir.side_effect = TimeoutError("bkrepo timeout")
    builder = RedisValueExtractFlowParamBuilder(ticket)
    with patch.object(ticket, "current_flow", return_value=flow), patch(
        "backend.ticket.builders.redis.redis_value_extract.ExecHostAllocator.release_by_root_id"
    ) as mock_release, patch("backend.ticket.builders.redis.redis_value_extract.get_storage", return_value=storage):
        builder.post_callback()
    mock_release.assert_called_once_with("rootvalueextract02")
    ticket.refresh_from_db()
    assert "key_count" not in ticket.details["rules"][0]


@pytest.mark.django_db
def test_key_files_returns_key_count_and_hides_sidecar():
    ticket = Ticket.objects.create(
        bk_biz_id=3,
        ticket_type=TicketType.REDIS_VALUES_EXTRACT,
        creator="admin",
        updater="admin",
        remark="value extract",
        details={"rules": [{"cluster_id": 11, "domain": "cache.test.db", "key_count": 0}]},
    )
    FlowTree.objects.create(
        uid=str(ticket.id),
        tree={},
        bk_biz_id=3,
        ticket_type=TicketType.REDIS_VALUES_EXTRACT.value,
        root_id="rootvalueextract01",
        status="FINISHED",
    )
    storage = MagicMock()
    storage.listdir.return_value = (
        [],
        [
            {
                "name": "127.0.0.1.30000.values.json",
                "size": 20,
                "md5": "m",
                "fullPath": "/p/f",
                "createdDate": "t",
            },
            {"name": "key_count.json", "size": 16, "md5": "n", "fullPath": "/p/k", "createdDate": "t"},
        ],
    )
    view = KeyOpsViewSet()
    view.kwargs = {"root_id": "rootvalueextract01"}
    view.get_object = lambda: FlowTree.objects.get(root_id="rootvalueextract01")
    with patch("backend.db_services.taskflow.views.redis.get_storage", return_value=storage), patch(
        "backend.db_services.taskflow.views.redis.Cluster.objects.filter"
    ) as mock_cluster:
        mock_cluster.return_value.last.return_value = SimpleNamespace(id=11, alias="c1")
        response = view.key_files(None)
    assert response.data[0]["key_count"] == 0
    assert response.data[0]["size"] == 20
    assert [item["name"] for item in response.data[0]["files"]] == ["127.0.0.1.30000.values.json"]
    storage.open.assert_not_called()
