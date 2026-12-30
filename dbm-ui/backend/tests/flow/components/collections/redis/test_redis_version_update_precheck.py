# -*- coding: utf-8 -*-
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType, InstanceRole, InstanceStatus
from backend.db_package.models import DBVersion, Package
from backend.flow.consts import DEFAULT_TWEMPROXY_ADMIN_PORT_EXTRA, MediumEnum
from backend.flow.plugins.components.collections.redis import redis_version_update_precheck as mod
from backend.flow.plugins.components.collections.redis.redis_version_update_precheck import (
    DEFAULT_PRECHECK_DRS_CHUNK_SIZE,
    DEFAULT_PRECHECK_DRS_RETRY_TIMES,
    DEFAULT_PRECHECK_DRS_TIMEOUT,
    DEFAULT_PRECHECK_MAX_WORKERS,
    DEFAULT_PRECHECK_PASSWORD_BATCH_SIZE,
    RedisVersionUpdatePrecheckComponent,
    RedisVersionUpdatePrecheckService,
    parse_confxx_databases,
    parse_positive_int,
)
from backend.flow.utils.redis.redis_context_dataclass import CommonContext
from backend.tests.mock_data.db_package.v2 import create_redis_package

CT, IR = ClusterType, InstanceRole
VALKEY_INFO = "redis_version:7.2.4\r\nserver_name:valkey\r\nvalkey_version:8.0.1\r\n"


class _FakeData:
    def __init__(self, kwargs, trans_data=None):
        self._inputs = {"kwargs": kwargs, "trans_data": trans_data or CommonContext(), "global_data": {}}
        self.outputs = {}

    def get_one_of_inputs(self, key):
        return self._inputs.get(key)


def _inst(ip, port, status=InstanceStatus.RUNNING.value, role=IR.REDIS_MASTER.value):
    return SimpleNamespace(machine=SimpleNamespace(ip=ip), port=port, status=status, instance_role=role)


def _pair_st(m_ip, s_ip, port=30000):
    return [_inst(m_ip, port), _inst(s_ip, port, role=IR.REDIS_SLAVE.value)]


def _tgt(cid, vid, ips):
    return {"cluster_id": cid, "db_version_id": vid, "ips": list(ips)}


def _cluster(cid, domain, cluster_type, *, proxies=(), storages=()):
    ct = cluster_type.value if hasattr(cluster_type, "value") else cluster_type
    return SimpleNamespace(
        id=cid,
        immute_domain=domain,
        bk_biz_id=100,
        bk_cloud_id=0,
        cluster_type=ct,
        major_version="Redis-6",
        proxyinstance_set=SimpleNamespace(all=lambda: list(proxies)),
        storageinstance_set=SimpleNamespace(all=lambda: list(storages)),
    )


def _rpc_ok(addrs, result):
    return [{"address": a, "result": result, "error_msg": ""} for a in addrs]


def _stub_precheck_env(
    monkeypatch,
    clusters,
    *,
    redis_handler=None,
    twemproxy_handler=None,
    forbid_twemproxy=False,
    dbconf_fn=None,
    info_server="redis_version:6.2.14\r\n",
    info_proxy="Version:1.5.0\n",
    delay=0.0,
):
    """Stub main-thread-only ORM, batched passwords, tracked DRS probes & DBConfig."""
    main_tid = threading.get_ident()
    by_id = {c.id: c for c in clusters}

    def _filter(**kw):
        assert threading.get_ident() == main_tid, "ORM must only be called on the main thread"
        matched = [by_id[cid] for cid in sorted(set(kw.get("id__in") or ())) if cid in by_id]
        return SimpleNamespace(prefetch_related=lambda *a, **k: matched)

    monkeypatch.setattr(mod.Cluster.objects, "filter", _filter)
    pwd_mock = Mock(
        return_value={
            c.id: {
                "redis_password": f"sp{c.id}",
                "redis_proxy_password": f"pp{c.id}",
                "redis_proxy_admin_password": "",
            }
            for c in clusters
        }
    )
    monkeypatch.setattr(mod.PayloadHandler, "redis_batch_get_cluster_passwords", pwd_mock)

    state, lock, drs_calls = {"active": 0, "peak": 0}, threading.Lock(), []

    def _wrap(rpc_name, handler):
        def _rpc(params, timeout=None, retry_times=None):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
                drs_calls.append((rpc_name, params["command"], list(params["addresses"]), timeout, retry_times))
            try:
                if delay:
                    time.sleep(delay)
                return handler(params["command"], params["addresses"])
            finally:
                with lock:
                    state["active"] -= 1

        return _rpc

    def _default_redis(cmd, addrs):
        if redis_handler is not None:
            return redis_handler(cmd, addrs)
        return _rpc_ok(addrs, {"INFO SERVER": info_server, "info Proxy": info_proxy}.get(cmd, "PONG"))

    monkeypatch.setattr(mod.DRSApi, "redis_rpc", _wrap("redis", _default_redis))
    if forbid_twemproxy:
        monkeypatch.setattr(
            mod.DRSApi, "twemproxy_rpc", Mock(side_effect=AssertionError("twemproxy_rpc must not be called"))
        )
    elif twemproxy_handler is not None:
        monkeypatch.setattr(mod.DRSApi, "twemproxy_rpc", _wrap("twemproxy", twemproxy_handler))
    if dbconf_fn is not None:
        monkeypatch.setattr(mod, "query_cluster_dbconf_map", dbconf_fn)
    return SimpleNamespace(pwd_mock=pwd_mock, drs_calls=drs_calls, peak_workers=lambda: state["peak"])


def _run(cluster_ids, *, proxy_targets=(), storage_targets=(), db_check_ids=()):
    svc = RedisVersionUpdatePrecheckService()
    errors, infos = [], []
    svc.log_error, svc.log_info = errors.append, infos.append
    kwargs = {
        "cluster_ids": list(cluster_ids),
        "proxy_targets": list(proxy_targets),
        "storage_targets": list(storage_targets),
        "databases_check_cluster_ids": list(db_check_ids),
    }
    data = _FakeData(kwargs)
    return svc._execute(data, parent_data=None), data, errors


@pytest.fixture
def v2_versions(db):
    Package.objects.filter(db_type=DBType.Redis.value).delete()
    specs = {
        "redis-6.2.14": (MediumEnum.Redis.value, "Redis-6", "6.2.14.0.0.0"),
        "redis-7.2.4": (MediumEnum.Redis.value, "Redis-7", "7.2.4.0.0.0"),
        "redis-8.0.1": (MediumEnum.Redis.value, "Redis-8", "8.0.1.0.0.0"),
        "valkey-9.0.8": (MediumEnum.Redis.value, "Valkey-9", "9.0.8.0.0.0"),
        "predixy-1.6.0": (MediumEnum.Predixy.value, "Predixy-latest", "1.6.0.0.0.0"),
        "twemproxy-0.4.1-v36": (MediumEnum.Twemproxy.value, "Twemproxy-latest", "0.4.1.36.0.0"),
    }
    out = {}
    for name, (pt, series, fv) in specs.items():
        pkg = create_redis_package(
            f"{name}.tar.gz", pkg_type=pt, series=series, full_version=fv, phase="release", version_name=name
        )
        out[name] = DBVersion.objects.select_related("version_series__distribution").get(pk=pkg.db_version_id)
    return out


def test_component_registration_and_parse_helpers():
    assert RedisVersionUpdatePrecheckComponent.code == "redis_version_update_precheck"
    assert RedisVersionUpdatePrecheckComponent.bound_service is RedisVersionUpdatePrecheckService
    assert [parse_positive_int(v) for v in ("16", "{{databases}}", "", "0")] == [16, None, None, None]
    assert parse_confxx_databases("databases\n16\n") == 16
    assert parse_confxx_databases("DATABASES\r\n32\r\n") == 32
    assert parse_confxx_databases("ERR unknown command `confxx`") is None
    assert parse_confxx_databases("") is None


def test_batched_passwords_chunked_short_timeout_drs_and_worker_cap(monkeypatch, v2_versions):
    # 65 storages (10 targeted -> INFO SERVER, 55 untargeted -> 2 ping chunks of 30+25) + 2 proxies
    storages = [
        _inst(f"1.1.1.{i}", 30000, role=IR.REDIS_MASTER.value if i % 2 else IR.REDIS_SLAVE.value) for i in range(1, 66)
    ]
    proxies = [_inst("2.2.2.1", 50000), _inst("2.2.2.2", 50000)]
    cluster = _cluster(1, "cluster1.test.db", CT.TendisPredixyRedisCluster, proxies=proxies, storages=storages)
    env = _stub_precheck_env(monkeypatch, [cluster], delay=0.01)

    ok, _, errors = _run(
        [1],
        proxy_targets=[_tgt(1, v2_versions["predixy-1.6.0"].id, ["2.2.2.1"])],
        storage_targets=[_tgt(1, v2_versions["redis-7.2.4"].id, [f"1.1.1.{i}" for i in range(1, 11)])],
    )

    assert ok is True and errors == []
    env.pwd_mock.assert_called_once()
    assert env.pwd_mock.call_args.kwargs["chunk_size"] == DEFAULT_PRECHECK_PASSWORD_BATCH_SIZE
    assert env.peak_workers() <= DEFAULT_PRECHECK_MAX_WORKERS
    for _, _, addrs, timeout, retry_times in env.drs_calls:
        assert len(addrs) <= DEFAULT_PRECHECK_DRS_CHUNK_SIZE
        assert (timeout, retry_times) == (DEFAULT_PRECHECK_DRS_TIMEOUT, DEFAULT_PRECHECK_DRS_RETRY_TIMES)

    by_cmd = {}
    for _, cmd, addrs, _, _ in env.drs_calls:
        by_cmd.setdefault(cmd, []).extend(addrs)
    assert set(by_cmd["INFO SERVER"]) == {f"1.1.1.{i}:30000" for i in range(1, 11)}
    assert set(by_cmd["info Proxy"]) == {"2.2.2.1:50000"}
    assert "2.2.2.1:50000" not in by_cmd["ping"] and "2.2.2.2:50000" in by_cmd["ping"]
    assert not (set(by_cmd["INFO SERVER"]) & set(by_cmd["ping"]))


def test_tendis_redis_instance_skips_proxy_drs_and_writes_cluster_databases(monkeypatch, v2_versions):
    c_match = _cluster(10, "ins10.test.db", CT.TendisRedisInstance, storages=_pair_st("1.1.1.1", "1.1.1.2", 30000))
    c_ph = _cluster(11, "ins11.test.db", CT.TendisRedisInstance, storages=_pair_st("1.1.1.1", "1.1.1.2", 30001))

    def _redis(cmd, addrs):
        if cmd == "INFO SERVER":
            return _rpc_ok(addrs, "redis_version:6.2.14\r\n")
        if cmd == "confxx get databases":
            return [
                {"address": a, "result": f"databases\n{16 if a.endswith(':30000') else 32}", "error_msg": ""}
                for a in addrs
            ]
        return _rpc_ok(addrs, "PONG")

    env = _stub_precheck_env(
        monkeypatch,
        [c_match, c_ph],
        redis_handler=_redis,
        forbid_twemproxy=True,
        dbconf_fn=lambda **kw: {"databases": "16"}
        if kw["level_value"] == "ins10.test.db"
        else {"databases": "{{databases}}"},
    )
    tid = v2_versions["redis-7.2.4"].id
    ok, data, errors = _run(
        [10, 11],
        storage_targets=[_tgt(10, tid, ["1.1.1.1", "1.1.1.2"]), _tgt(11, tid, ["1.1.1.1", "1.1.1.2"])],
        db_check_ids=[10, 11],
    )

    assert ok is True, errors
    assert all(cmd not in ("info Proxy", "stats") and len(addrs) > 0 for _, cmd, addrs, _, _ in env.drs_calls)
    assert data.outputs["trans_data"].cluster_databases == {10: 16, 11: 32}


@pytest.mark.parametrize(
    ("case", "ct", "role", "live_reply", "target_name", "expect_ok", "err_match"),
    [
        (
            "downgrade",
            CT.TendisPredixyRedisCluster,
            "storage",
            "redis_version:7.2.4\r\n",
            "redis-6.2.14",
            False,
            "不支持降级",
        ),
        (
            "r74_valkey",
            CT.TendisPredixyRedisCluster,
            "storage",
            "redis_version:7.4.7\r\n",
            "valkey-9.0.8",
            False,
            "DTS 数据迁移",
        ),
        ("valkey_redis", CT.TendisPredixyRedisCluster, "storage", VALKEY_INFO, "redis-8.0.1", False, "DTS 数据迁移"),
        ("r72_valkey", CT.TendisPredixyRedisCluster, "storage", "redis_version:7.2.4\r\n", "valkey-9.0.8", True, None),
        ("predixy_noop", CT.TendisPredixyRedisCluster, "proxy", "Version:1.6.0\n", "predixy-1.6.0", False, "无需执行"),
        (
            "twemproxy_noop",
            CT.TendisTwemproxyRedisInstance,
            "proxy",
            json.dumps({"version": "0.4.1-rc-v0.36"}),
            "twemproxy-0.4.1-v36",
            False,
            "无需执行",
        ),
    ],
)
def test_version_validation_rules(
    monkeypatch, v2_versions, case, ct, role, live_reply, target_name, expect_ok, err_match
):
    cluster = _cluster(1, f"{case}.test.db", ct, proxies=[_inst("2.2.2.1", 50000)], storages=[_inst("1.1.1.1", 30000)])
    is_twem = ct == CT.TendisTwemproxyRedisInstance
    env = _stub_precheck_env(
        monkeypatch,
        [cluster],
        info_server=live_reply if role == "storage" else "redis_version:6.2.14\r\n",
        info_proxy=live_reply if role == "proxy" else "Version:1.5.0\n",
        twemproxy_handler=(lambda _cmd, addrs: _rpc_ok(addrs, live_reply)) if is_twem else None,
    )
    tgt = _tgt(1, v2_versions[target_name].id, ["2.2.2.1" if role == "proxy" else "1.1.1.1"])
    ok, _, errors = _run(
        [1], proxy_targets=[tgt] if role == "proxy" else (), storage_targets=[tgt] if role == "storage" else ()
    )

    assert ok is expect_ok, errors
    if err_match:
        report = "\n".join(errors)
        assert err_match in report and f"{case}.test.db" in report
    if is_twem:
        admin_addr = f"2.2.2.1:{50000 + DEFAULT_TWEMPROXY_ADMIN_PORT_EXTRA}"
        assert [c for c in env.drs_calls if c[0] == "twemproxy"] == [
            ("twemproxy", "stats", [admin_addr], DEFAULT_PRECHECK_DRS_TIMEOUT, DEFAULT_PRECHECK_DRS_RETRY_TIMES)
        ]


def test_databases_mismatch_and_unreachable_instance_aggregated_and_retryable(monkeypatch, v2_versions):
    c_unreach = _cluster(
        1,
        "unreach.test.db",
        CT.TendisPredixyRedisCluster,
        proxies=[_inst("2.2.2.1", 50000)],
        storages=[_inst("1.1.1.1", 30000)],
    )
    c_mismatch = _cluster(2, "mismatch.test.db", CT.TendisRedisInstance, storages=_pair_st("1.1.1.2", "1.1.1.3"))
    fail_mode = {"active": True}

    def _redis(cmd, addrs):
        reply = {"INFO SERVER": "redis_version:6.2.14\r\n", "confxx get databases": "databases\n16"}.get(cmd, "PONG")
        return [
            {"address": a, "result": "", "error_msg": "dial tcp timeout"}
            if fail_mode["active"] and a == "1.1.1.1:30000"
            else {"address": a, "result": reply, "error_msg": ""}
            for a in addrs
        ]

    _stub_precheck_env(
        monkeypatch,
        [c_unreach, c_mismatch],
        redis_handler=_redis,
        dbconf_fn=lambda **kw: {"databases": "32" if fail_mode["active"] else "16"},
    )
    tid = v2_versions["redis-7.2.4"].id
    targets = [_tgt(1, tid, ["1.1.1.1"]), _tgt(2, tid, ["1.1.1.2", "1.1.1.3"])]

    ok1, _, errors1 = _run([1, 2], storage_targets=targets, db_check_ids=[2])
    assert ok1 is False
    report = "\n".join(errors1)
    assert "unreach.test.db" in report and "dial tcp timeout" in report
    assert "mismatch.test.db" in report and "DRS=16 dbconfig=32" in report

    fail_mode["active"] = False
    ok2, data2, errors2 = _run([1, 2], storage_targets=targets, db_check_ids=[2])
    assert ok2 is True, errors2
    assert data2.outputs["trans_data"].cluster_databases == {2: 16}


def test_multi_cluster_errors_aggregated_and_worker_cap_under_load(monkeypatch, v2_versions):
    # 16 clusters -> 16+ concurrent DRS chunks; peak workers stay <= 8 and all errors aggregated
    clusters = [
        _cluster(cid, f"c{cid}.test.db", CT.TendisRedisInstance, storages=_pair_st(f"1.1.1.{cid}", f"1.1.2.{cid}"))
        for cid in range(1, 17)
    ]

    def _redis(cmd, addrs):
        if cmd == "INFO SERVER":
            if "1.1.1.1:30000" in addrs:
                raise TimeoutError("drs read timed out")
            if "1.1.1.2:30000" in addrs:
                return _rpc_ok(addrs, VALKEY_INFO)
            if "1.1.1.3:30000" in addrs:
                return _rpc_ok(addrs, "redis_version:8.0.1\r\n")
            return _rpc_ok(addrs, "redis_version:6.2.14\r\n")
        return _rpc_ok(addrs, "PONG")

    env = _stub_precheck_env(monkeypatch, clusters, redis_handler=_redis, delay=0.01)
    v7, v8 = v2_versions["redis-7.2.4"].id, v2_versions["redis-8.0.1"].id
    ok, _, errors = _run(
        range(1, 17),
        storage_targets=[_tgt(cid, v7 if cid == 3 else v8, [f"1.1.1.{cid}", f"1.1.2.{cid}"]) for cid in range(1, 17)],
    )

    assert env.peak_workers() <= DEFAULT_PRECHECK_MAX_WORKERS and ok is False
    report = "\n".join(errors)
    assert "c1.test.db" in report and "drs read timed out" in report
    assert "c2.test.db" in report and "DTS 数据迁移" in report
    assert "c3.test.db" in report and "不支持降级" in report


def test_non_running_metadata_and_missing_cluster_aggregated(monkeypatch, v2_versions):
    bad_storages = [
        _inst("1.1.1.1", 30000, status=InstanceStatus.UNAVAILABLE.value),
        _inst("1.1.1.2", 30000, role=IR.REDIS_SLAVE.value),
    ]
    _stub_precheck_env(monkeypatch, [_cluster(1, "bad.test.db", CT.TendisRedisInstance, storages=bad_storages)])
    ok, _, errors = _run(
        [1, 999], storage_targets=[_tgt(1, v2_versions["redis-7.2.4"].id, ["1.1.1.2"])], db_check_ids=[1]
    )

    assert ok is False
    report = "\n".join(errors)
    assert "集群 999 不存在" in report
    assert "状态非 running 的 redis" in report
    assert "未找到运行中的 master 实例" in report
