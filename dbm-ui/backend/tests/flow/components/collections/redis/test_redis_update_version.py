# -*- coding: utf-8 -*-
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.db_meta.enums import ClusterType, InstanceStatus
from backend.flow.consts import DEFAULT_TWEMPROXY_ADMIN_PORT_EXTRA
from backend.flow.plugins.components.collections.redis import redis_update_version as mod
from backend.flow.plugins.components.collections.redis.redis_update_version import (
    DEFAULT_UPDATE_VERSION_DRS_CHUNK_SIZE,
    DEFAULT_UPDATE_VERSION_DRS_RETRY_TIMES,
    DEFAULT_UPDATE_VERSION_DRS_TIMEOUT,
    RedisUpdateVersionService,
)


class _FakeData:
    def __init__(self, cluster_kwargs):
        self._inputs = {"kwargs": {"cluster": cluster_kwargs}, "global_data": {}}

    def get_one_of_inputs(self, key):
        return self._inputs.get(key)


def _inst(ip, port, status=InstanceStatus.RUNNING):
    return SimpleNamespace(
        machine=SimpleNamespace(ip=ip),
        port=port,
        status=status,
        version="old",
        save=Mock(side_effect=AssertionError("bulk_update should be used instead of per-instance save()")),
    )


def _cluster(cid, domain, cluster_type, *, bk_biz_id=100, bk_cloud_id=0, proxies=(), storages=()):
    return SimpleNamespace(
        id=cid,
        bk_biz_id=bk_biz_id,
        bk_cloud_id=bk_cloud_id,
        immute_domain=domain,
        cluster_type=cluster_type,
        proxyinstance_set=SimpleNamespace(all=lambda: list(proxies)),
        storageinstance_set=SimpleNamespace(all=lambda: list(storages)),
    )


def _stub_cluster_qs(monkeypatch, clusters):
    by_id = {c.id: c for c in clusters}
    by_domain = {c.immute_domain: c for c in clusters}

    class _QS:
        def filter(self, **kw):
            ids = set(kw.get("id__in") or [])
            return [by_id[cid] for cid in sorted(ids) if cid in by_id]

        def get(self, **kw):
            if "id" in kw:
                return by_id[kw["id"]]
            return by_domain[kw["immute_domain"]]

    monkeypatch.setattr(mod.Cluster.objects, "prefetch_related", lambda *a, **kw: _QS())


def _run(cluster_kwargs):
    svc = RedisUpdateVersionService()
    svc.log_info = lambda msg: None
    return svc._execute(_FakeData(cluster_kwargs), parent_data=None)


def test_batch_cluster_ids_batches_passwords_chunks_drs_and_uses_bulk_update(monkeypatch):
    # Cluster 1 has 35 running storages (2 DRS chunks: 30 + 5) + 1 non-running (skipped)
    c1_storages = [_inst(f"1.1.1.{i}", 30000) for i in range(1, 36)] + [
        _inst("1.1.1.99", 30000, status=InstanceStatus.UNAVAILABLE)
    ]
    c2_storages = [_inst("1.1.2.1", 30000), _inst("1.1.2.2", 30000)]
    c1 = _cluster(1, "c1.test.db", ClusterType.TendisRedisInstance.value, storages=c1_storages)
    c2 = _cluster(2, "c2.test.db", ClusterType.TendisRedisInstance.value, storages=c2_storages)
    _stub_cluster_qs(monkeypatch, [c1, c2])

    pwd_mock = Mock(return_value={1: {"redis_password": "p1"}, 2: {"redis_password": "p2"}})
    monkeypatch.setattr(mod.PayloadHandler, "redis_batch_get_cluster_passwords", pwd_mock)

    drs_calls = []

    def fake_redis_rpc(params, timeout=None, retry_times=None):
        drs_calls.append((params["command"], list(params["addresses"]), timeout, retry_times))
        return [
            {
                "address": a,
                "result": (
                    "redis_version:7.2.4\r\nserver_name:valkey\r\nvalkey_version:9.0.8\r\n"
                    if a.startswith("1.1.2.")
                    else "redis_version:7.2.5\r\n"
                ),
                "error_msg": "",
            }
            for a in params["addresses"]
        ]

    monkeypatch.setattr(mod.DRSApi, "redis_rpc", fake_redis_rpc)
    bulk_storage = Mock()
    bulk_proxy = Mock()
    monkeypatch.setattr(mod.StorageInstance.objects, "bulk_update", bulk_storage)
    monkeypatch.setattr(mod.ProxyInstance.objects, "bulk_update", bulk_proxy)

    ok = _run({"cluster_ids": [1, 2], "bk_biz_id": 100, "update_storage": True})

    assert ok is True
    pwd_mock.assert_called_once()
    assert len(drs_calls) == 3  # 30 + 5 for c1, 2 for c2
    for cmd, addrs, timeout, retry_times in drs_calls:
        assert cmd == "INFO SERVER"
        assert len(addrs) <= DEFAULT_UPDATE_VERSION_DRS_CHUNK_SIZE
        assert timeout == DEFAULT_UPDATE_VERSION_DRS_TIMEOUT
        assert retry_times == DEFAULT_UPDATE_VERSION_DRS_RETRY_TIMES

    bulk_proxy.assert_not_called()
    bulk_storage.assert_called_once()
    updated_objs, fields = bulk_storage.call_args.args
    assert fields == ["version"]
    assert len(updated_objs) == 37  # 35 running on c1 + 2 running on c2
    assert all(s.version == "redis-7.2.5" for s in c1_storages[:35])
    assert c1_storages[-1].version == "old"
    assert all(s.version == "valkey-9.0.8" for s in c2_storages)


def test_single_cluster_id_and_domain_name_legacy_modes_for_predixy_and_twemproxy(monkeypatch):
    p_predixy = [_inst("2.2.2.1", 50000), _inst("2.2.2.2", 50000)]
    p_twem = [_inst("2.2.3.1", 50001)]
    c_predixy = _cluster(10, "predixy.test.db", ClusterType.TendisPredixyRedisCluster.value, proxies=p_predixy)
    c_twem = _cluster(11, "twem.test.db", ClusterType.TendisTwemproxyRedisInstance.value, proxies=p_twem)
    _stub_cluster_qs(monkeypatch, [c_predixy, c_twem])

    pwd_mock = Mock(return_value={10: {"redis_proxy_password": "ppwd"}})
    monkeypatch.setattr(mod.PayloadHandler, "redis_batch_get_cluster_passwords", pwd_mock)
    monkeypatch.setattr(
        mod.DRSApi,
        "redis_rpc",
        lambda params, timeout=None, retry_times=None: [
            {"address": a, "result": "Version:1.6.0\n", "error_msg": ""} for a in params["addresses"]
        ],
    )
    twem_calls = []

    def fake_twem_rpc(params, timeout=None, retry_times=None):
        twem_calls.append((params["addresses"], timeout, retry_times))
        return [
            {"address": a, "result": json.dumps({"version": "0.4.1-rc-v0.36"}), "error_msg": ""}
            for a in params["addresses"]
        ]

    monkeypatch.setattr(mod.DRSApi, "twemproxy_rpc", fake_twem_rpc)
    bulk_proxy = Mock()
    monkeypatch.setattr(mod.ProxyInstance.objects, "bulk_update", bulk_proxy)

    # Legacy cluster_id mode (Predixy)
    assert _run({"cluster_id": 10, "bk_biz_id": 100, "update_proxy": True}) is True
    assert all(p.version == "predixy-1.6.0" for p in p_predixy)
    pwd_mock.assert_called_once()

    # Legacy domain_name mode (Twemproxy: no password lookup required)
    pwd_mock.reset_mock()
    assert _run({"domain_name": "twem.test.db", "bk_biz_id": 100, "update_proxy": True}) is True
    assert p_twem[0].version == "twemproxy-0.4.1-v36"
    pwd_mock.assert_not_called()
    assert twem_calls == [
        (
            [f"2.2.3.1:{50001 + DEFAULT_TWEMPROXY_ADMIN_PORT_EXTRA}"],
            DEFAULT_UPDATE_VERSION_DRS_TIMEOUT,
            DEFAULT_UPDATE_VERSION_DRS_RETRY_TIMES,
        )
    ]
    assert bulk_proxy.call_count == 2


def test_drs_error_msg_raises_instead_of_silently_clearing_version(monkeypatch):
    c = _cluster(1, "err.test.db", ClusterType.TendisRedisInstance.value, storages=[_inst("1.1.1.1", 30000)])
    _stub_cluster_qs(monkeypatch, [c])
    monkeypatch.setattr(
        mod.PayloadHandler, "redis_batch_get_cluster_passwords", Mock(return_value={1: {"redis_password": "p"}})
    )
    monkeypatch.setattr(
        mod.DRSApi,
        "redis_rpc",
        lambda params, timeout=None, retry_times=None: [
            {"address": "1.1.1.1:30000", "result": "", "error_msg": "connection refused"}
        ],
    )

    with pytest.raises(Exception, match="connection refused"):
        _run({"cluster_ids": [1], "bk_biz_id": 100, "update_storage": True})
