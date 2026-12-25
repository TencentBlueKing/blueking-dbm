# -*- coding: utf-8 -*-
import pytest

from backend.exec_host.allocator import ExecHostAllocator
from backend.exec_host.exceptions import ExecHostNotAvailableException
from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostRegionGroup, ExecHostStatus

pytestmark = pytest.mark.django_db

AUDIT = {"creator": "admin", "updater": "admin"}


def _host(**kwargs):
    defaults = {
        "bk_cloud_id": 0,
        "bk_host_id": 1,
        "ip": "127.0.0.1",
        "region": "深圳",
        "bk_sub_zone_id": 11,
        "status": ExecHostStatus.RUNNING.value,
        "max_slots": 1,
        "used_slots": 0,
        **AUDIT,
    }
    defaults.update(kwargs)
    return ExecHost.objects.create(**defaults)


def test_same_zone_preferred():
    _host(bk_host_id=1, ip="127.0.0.1", region="深圳", bk_sub_zone_id=11)
    _host(bk_host_id=2, ip="127.0.0.2", region="深圳", bk_sub_zone_id=22)
    host = ExecHostAllocator.acquire(0, "深圳", "root-a", cluster_id=1, bk_sub_zone_id=22)
    assert host.ip == "127.0.0.2"


def test_same_region_preferred_over_shared():
    ExecHostRegionGroup.objects.create(name="华南", regions=["深圳", "广州"], **AUDIT)
    _host(bk_host_id=1, ip="127.0.0.1", region="广州", bk_sub_zone_id=1)
    _host(bk_host_id=2, ip="127.0.0.2", region="深圳", bk_sub_zone_id=2)
    host = ExecHostAllocator.acquire(0, "深圳", "root-b", cluster_id=1)
    assert host.ip == "127.0.0.2"


def test_shared_region_group_allows_neighbor():
    ExecHostRegionGroup.objects.create(name="华南", regions=["深圳", "广州"], **AUDIT)
    _host(bk_host_id=1, ip="127.0.0.1", region="广州")
    host = ExecHostAllocator.acquire(0, "深圳", "root-c", cluster_id=1)
    assert host.region == "广州"


def test_unshared_region_rejected():
    _host(bk_host_id=1, ip="127.0.0.1", region="上海")
    with pytest.raises(ExecHostNotAvailableException):
        ExecHostAllocator.acquire(0, "深圳", "root-d", cluster_id=1)


def test_slots_full_rejected():
    _host(bk_host_id=1, ip="127.0.0.1", region="深圳", max_slots=1, used_slots=1)
    with pytest.raises(ExecHostNotAvailableException):
        ExecHostAllocator.acquire(0, "深圳", "root-e", cluster_id=1)


def test_acquire_idempotent_and_release():
    _host(bk_host_id=1, ip="127.0.0.1", region="深圳", max_slots=2)
    h1 = ExecHostAllocator.acquire(0, "深圳", "root-f", cluster_id=9)
    h2 = ExecHostAllocator.acquire(0, "深圳", "root-f", cluster_id=9)
    assert h1.id == h2.id
    h1.refresh_from_db()
    assert h1.used_slots == 1
    ExecHostAllocator.release_by_root_id("root-f")
    h1.refresh_from_db()
    assert h1.used_slots == 0
    assert ExecHostLease.objects.get(root_id="root-f").status == "released"
    ExecHostAllocator.reacquire_by_root_id("root-f")
    h1.refresh_from_db()
    assert h1.used_slots == 1


def test_pin_exec_host_id():
    _host(bk_host_id=1, ip="127.0.0.1", region="深圳")
    pinned = _host(bk_host_id=2, ip="127.0.0.2", region="广州")
    host = ExecHostAllocator.acquire(0, "深圳", "root-pin", cluster_id=1, exec_host_id=pinned.id)
    assert host.id == pinned.id
    pinned.refresh_from_db()
    assert pinned.used_slots == 1
