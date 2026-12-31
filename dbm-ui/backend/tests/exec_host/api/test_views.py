# -*- coding: utf-8 -*-
from unittest.mock import patch

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostStatus

pytestmark = pytest.mark.django_db

AUDIT = {"creator": "admin", "updater": "admin"}
BATCH_REGISTER_URL = "/apis/dbextension/exechost/batch_register/"
LIST_URL = "/apis/dbextension/exechost/"
IMPORT_URL = "/apis/dbextension/exechost/import_from_extension/"


@pytest.fixture(autouse=True)
def set_empty_middleware():
    with patch.object(settings, "MIDDLEWARE", []):
        yield


@pytest.fixture
def api_client():
    user = get_user_model().objects.create(username="admin", is_superuser=True)
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _host(**kwargs):
    defaults = {
        "bk_cloud_id": 0,
        "bk_host_id": 11,
        "ip": "127.0.0.11",
        "region": "default",
        "status": ExecHostStatus.RUNNING.value,
        "max_slots": 4,
        "used_slots": 0,
        **AUDIT,
    }
    defaults.update(kwargs)
    return ExecHost.objects.create(**defaults)


def test_batch_register_accepts_hosts_without_audit_fields(api_client):
    payload = {"hosts": [{"bk_host_id": 21, "ip": "127.0.0.21", "bk_cloud_id": 0, "region": "default"}]}
    meta = {
        "bk_host_id": 21,
        "ip": "127.0.0.21",
        "bk_cloud_id": 0,
        "region": "default",
        "bk_sub_zone": "",
        "bk_sub_zone_id": 0,
    }
    with patch("backend.exec_host.views.resolve_host_meta", return_value=meta):
        response = api_client.post(BATCH_REGISTER_URL, payload, format="json")
    assert response.status_code == 200
    assert response.data[0]["ip"] == "127.0.0.21"
    host = ExecHost.objects.get(bk_host_id=21)
    assert host.ip == "127.0.0.21"
    assert host.creator == "admin"
    assert host.updater == "admin"


def test_batch_register_does_not_require_creator_or_updater(api_client):
    meta = {
        "bk_host_id": 22,
        "ip": "127.0.0.22",
        "bk_cloud_id": 0,
        "region": "default",
        "bk_sub_zone": "",
        "bk_sub_zone_id": 0,
    }
    with patch("backend.exec_host.views.resolve_host_meta", return_value=meta):
        response = api_client.post(
            BATCH_REGISTER_URL,
            {"hosts": [{"bk_host_id": 22, "ip": "127.0.0.22", "bk_cloud_id": 0, "region": "default"}]},
            format="json",
        )
    assert response.status_code == 200
    assert response.data[0]["ip"] == "127.0.0.22"
    body = str(response.data)
    assert "creator" in body


def _meta(bk_host_id, ip):
    return {
        "bk_host_id": bk_host_id,
        "ip": ip,
        "bk_cloud_id": 0,
        "region": "default",
        "bk_sub_zone": "",
        "bk_sub_zone_id": 0,
    }


def test_batch_register_reregister_preserves_status_slots_and_remark(api_client):
    host = _host(
        bk_host_id=51,
        ip="127.0.0.51",
        status=ExecHostStatus.UNAVAILABLE.value,
        max_slots=8,
        used_slots=1,
        remark="keep-me",
    )
    with patch("backend.exec_host.views.resolve_host_meta", return_value=_meta(51, "127.0.0.51")):
        response = api_client.post(
            BATCH_REGISTER_URL,
            {"hosts": [{"bk_host_id": 51, "ip": "127.0.0.51", "bk_cloud_id": 0, "region": "default"}]},
            format="json",
        )
    assert response.status_code == 200
    host.refresh_from_db()
    assert host.status == ExecHostStatus.UNAVAILABLE.value
    assert host.max_slots == 8
    assert host.remark == "keep-me"
    assert host.used_slots == 1


def test_batch_register_rejects_max_slots_below_used(api_client):
    host = _host(bk_host_id=52, ip="127.0.0.52", max_slots=4, used_slots=2, remark="busy")
    with patch("backend.exec_host.views.resolve_host_meta", return_value=_meta(52, "127.0.0.52")):
        response = api_client.post(
            BATCH_REGISTER_URL,
            {"hosts": [{"bk_host_id": 52, "ip": "127.0.0.52", "bk_cloud_id": 0, "max_slots": 1}]},
            format="json",
        )
    payload = response.json()
    assert payload.get("result") is False or response.status_code == 400
    assert "max_slots" in str(payload)
    host.refresh_from_db()
    assert host.max_slots == 4
    assert host.used_slots == 2
    assert host.remark == "busy"


def test_batch_register_rolls_back_on_mid_batch_failure(api_client):
    def fake_resolve(bk_host_id=None, ip=None, bk_cloud_id=None):
        if bk_host_id == 53:
            return _meta(53, "127.0.0.53")
        raise RuntimeError("resolve failed")

    with patch("backend.exec_host.views.resolve_host_meta", side_effect=fake_resolve):
        response = api_client.post(
            BATCH_REGISTER_URL,
            {
                "hosts": [
                    {"bk_host_id": 53, "ip": "127.0.0.53", "bk_cloud_id": 0, "region": "default"},
                    {"bk_host_id": 54, "ip": "127.0.0.54", "bk_cloud_id": 0, "region": "default"},
                ]
            },
            format="json",
        )
    payload = response.json()
    assert payload.get("result") is False or response.status_code >= 400
    assert "resolve failed" in str(payload)
    assert not ExecHost.objects.filter(bk_host_id=53).exists()
    assert not ExecHost.objects.filter(ip="127.0.0.53").exists()
    assert not ExecHost.objects.filter(bk_host_id=54).exists()


def test_batch_register_inserts_new_row_after_destroy(api_client):
    host = _host(
        bk_host_id=55,
        ip="127.0.0.55",
        name="old-name",
        status=ExecHostStatus.DESTROYED.value,
        max_slots=2,
        used_slots=1,
        remark="stale",
    )
    lease = ExecHostLease.objects.create(
        exec_host=host,
        root_id="root-batch-55",
        cluster_id=55,
        creator="admin",
        updater="admin",
    )
    with patch("backend.exec_host.views.resolve_host_meta", return_value=_meta(55, "127.0.0.55")):
        response = api_client.post(
            BATCH_REGISTER_URL,
            {
                "hosts": [
                    {
                        "bk_host_id": 55,
                        "ip": "127.0.0.55",
                        "bk_cloud_id": 0,
                        "region": "default",
                        "max_slots": 6,
                        "remark": "fresh",
                    }
                ]
            },
            format="json",
        )
    assert response.status_code == 200
    host.refresh_from_db()
    lease.refresh_from_db()
    created = ExecHost.objects.exclude(id=host.id).get(bk_host_id=55)
    assert host.status == ExecHostStatus.DESTROYED.value
    assert host.remark == "stale"
    assert host.used_slots == 1
    assert lease.exec_host_id == host.id
    assert created.id != host.id
    assert created.status == ExecHostStatus.RUNNING.value
    assert created.used_slots == 0
    assert created.max_slots == 6
    assert created.remark == "fresh"
    assert created.ip == "127.0.0.55"
    assert ExecHost.objects.filter(bk_host_id=55).count() == 2


def test_batch_register_updates_active_host(api_client):
    host = _host(bk_host_id=56, ip="127.0.0.56", max_slots=4, used_slots=0, remark="old")
    with patch("backend.exec_host.views.resolve_host_meta", return_value=_meta(56, "127.0.0.56")):
        response = api_client.post(
            BATCH_REGISTER_URL,
            {
                "hosts": [
                    {
                        "bk_host_id": 56,
                        "ip": "127.0.0.56",
                        "bk_cloud_id": 0,
                        "region": "default",
                        "max_slots": 8,
                        "remark": "updated",
                    }
                ]
            },
            format="json",
        )
    assert response.status_code == 200
    host.refresh_from_db()
    assert host.max_slots == 8
    assert host.remark == "updated"
    assert ExecHost.objects.filter(bk_host_id=56).count() == 1


def test_batch_register_rejects_empty_hosts(api_client):
    response = api_client.post(BATCH_REGISTER_URL, {"hosts": []}, format="json")
    payload = response.json()
    body = str(payload)
    assert payload.get("result") is False
    assert "hosts" in body
    assert "creator" not in body
    assert "updater" not in body


def test_list_exechost(api_client):
    _host()
    response = api_client.get(LIST_URL)
    assert response.status_code == 200
    assert any(item["ip"] == "127.0.0.11" for item in response.data)


def test_partial_update_exechost(api_client):
    host = _host()
    response = api_client.patch(f"{LIST_URL}{host.id}/", {"max_slots": 8, "remark": "pool"}, format="json")
    assert response.status_code == 200
    host.refresh_from_db()
    assert host.max_slots == 8
    assert host.remark == "pool"
    assert host.updater == "admin"


def test_partial_update_rejects_max_slots_below_used(api_client):
    host = _host(max_slots=4, used_slots=2)
    response = api_client.patch(f"{LIST_URL}{host.id}/", {"max_slots": 1}, format="json")
    assert response.status_code == 400
    host.refresh_from_db()
    assert host.max_slots == 4
    assert "max_slots" in str(response.data)


def test_leases_lists_host_leases(api_client):
    host = _host()
    ExecHostLease.objects.create(exec_host=host, root_id="root-lease", cluster_id=1, **AUDIT)
    response = api_client.get(f"{LIST_URL}{host.id}/leases/")
    assert response.status_code == 200
    assert response.data[0]["root_id"] == "root-lease"
    assert response.data[0]["exec_ip"] == "127.0.0.11"


def test_import_from_extension(api_client):
    with patch(
        "backend.exec_host.register.import_centers_from_db_extension",
        return_value={"created": [], "skipped": []},
    ) as mocked:
        response = api_client.post(IMPORT_URL, {}, format="json")
    assert response.status_code == 200
    mocked.assert_called_once_with(username="admin")
