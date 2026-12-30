# -*- coding: utf-8 -*-
"""主从版版本升级 pair/IP 维度校验 helper 测试

这套规则被"原地升级"和"整机替换升级"共用: 两者都会做主从切换, 所以对
"同一 IP 对上的集群必须整体升级、且目标版本一致" 的要求完全相同。
"""
from types import SimpleNamespace

import pytest

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType, InstanceRole
from backend.db_package.models import DBVersion, Package
from backend.flow.utils.redis import redis_version_upgrade_validate as mod
from backend.tests.mock_data.db_package.v2 import create_redis_package

MASTER_IP = "1.1.1.1"
SLAVE_IP = "1.1.1.2"
TARGET_VERSION = "redis-6.2.14"
CURRENT_VERSION = "redis-5.0.9"


class _FakeQuery:
    def __init__(self, value):
        self.value = value

    def first(self):
        return self.value


class _FakeStorageInstance:
    def __init__(self, ip, receiver=None):
        self.machine = SimpleNamespace(ip=ip)
        self.ip_port = "{}:30000".format(ip)
        self.as_ejector = _FakeQuery(SimpleNamespace(receiver=receiver) if receiver else None)


class _FakeStorageInstanceSet:
    def __init__(self, master):
        self.master = master

    def filter(self, **kwargs):
        if kwargs.get("instance_role") == InstanceRole.REDIS_MASTER.value:
            return _FakeQuery(self.master)
        return _FakeQuery(None)


def _fake_cluster(cluster_id=1, master_ip=MASTER_IP, slave_ip=SLAVE_IP):
    cluster = SimpleNamespace(
        id=cluster_id,
        cluster_type=ClusterType.TendisRedisInstance,
        immute_domain="cache-{}.test.db".format(cluster_id),
    )
    cluster.storageinstance_set = _FakeStorageInstanceSet(
        _FakeStorageInstance(master_ip, receiver=_FakeStorageInstance(slave_ip))
    )
    return cluster


class _FakeStorageObjects:
    """(ip, role) -> cluster_ids, 模拟 StorageInstance.objects 的批量角色反查"""

    def __init__(self, ip_role_clusters):
        self.ip_role_clusters = ip_role_clusters
        self.filter_calls = 0

    def filter(self, **kwargs):
        self.filter_calls += 1
        ips = set(kwargs.get("machine__ip__in", []))
        roles = set(kwargs.get("instance_role__in", []))
        rows = [
            (ip, role, cid)
            for (ip, role), cids in self.ip_role_clusters.items()
            if ip in ips and role in roles
            for cid in cids
        ]
        return SimpleNamespace(values_list=lambda *args, **kw: rows)


@pytest.fixture
def db_versions(db):
    """version_name -> DBVersion, 供 pair 桶按 db_version_id 引用"""
    Package.objects.filter(db_type=DBType.Redis.value).delete()
    specs = [
        ("redis-6.2.14", "Redis-6", "6.2.14.0.0.0"),
        ("redis-7.0.0", "Redis-7", "7.0.0.0.0.0"),
        ("redis-7.2.4", "Redis-7", "7.2.4.0.0.0"),
        ("valkey-8.0.1", "Valkey-8", "8.0.1.0.0.0"),
    ]
    by_name = {}
    for name, series, full_version in specs:
        pkg = create_redis_package(
            f"{name}.tar.gz", series=series, full_version=full_version, phase="release", version_name=name
        )
        by_name[name] = DBVersion.objects.select_related("version_series__distribution").get(pk=pkg.db_version_id)
    return by_name


def _stub_db(monkeypatch, ip_role_clusters, current_version=CURRENT_VERSION):
    fake = _FakeStorageObjects(ip_role_clusters)
    monkeypatch.setattr(mod.StorageInstance, "objects", fake)
    monkeypatch.setattr(mod, "get_redis_version_by_ip", lambda *a, **kw: current_version)
    return fake


def _validate(pair_buckets, ip_index, cluster_meta, db_versions):
    mod.validate_pair_buckets(pair_buckets, ip_index, cluster_meta, {v.id: v for v in db_versions.values()})


def _register(clusters_and_ips, db_versions=None):
    pair_buckets, ip_index, cluster_meta = {}, {}, {}
    for cluster, target_version, ips in clusters_and_ips:
        mod.register_pair_entry(
            cluster=cluster,
            target_version=db_versions[target_version].id if db_versions else target_version,
            ips_in_item=set(ips),
            pair_buckets=pair_buckets,
            ip_index=ip_index,
            cluster_meta=cluster_meta,
        )
    return pair_buckets, ip_index, cluster_meta


def test_get_master_slave_ips():
    assert mod.get_master_slave_ips(_fake_cluster()) == (MASTER_IP, SLAVE_IP)


def test_register_rejects_ip_outside_the_pair():
    with pytest.raises(Exception, match="不属于该集群的主从对"):
        _register([(_fake_cluster(), TARGET_VERSION, [SLAVE_IP, "2.2.2.2"])])


def test_register_requires_slave_ip():
    with pytest.raises(Exception, match="必须包含 slave_ip"):
        _register([(_fake_cluster(), TARGET_VERSION, [MASTER_IP])])


def test_register_merges_sibling_clusters_into_one_bucket():
    pair_buckets, ip_index, cluster_meta = _register(
        [
            (_fake_cluster(1), TARGET_VERSION, [SLAVE_IP]),
            (_fake_cluster(2), TARGET_VERSION, [SLAVE_IP]),
        ]
    )

    assert list(pair_buckets) == [(MASTER_IP, SLAVE_IP)]
    assert pair_buckets[(MASTER_IP, SLAVE_IP)]["cluster_ids"] == [1, 2]
    assert ip_index[MASTER_IP]["as_master_cluster_ids"] == {1, 2}
    assert ip_index[SLAVE_IP]["as_slave_cluster_ids"] == {1, 2}
    assert cluster_meta[1]["upgrade_master"] is False


def test_validate_noop_without_buckets():
    mod.validate_pair_buckets(pair_buckets={}, ip_index={}, cluster_meta={}, db_versions={})


def test_validate_finalizes_bucket(monkeypatch, db_versions):
    pair_buckets, ip_index, cluster_meta = _register(
        [(_fake_cluster(), TARGET_VERSION, [MASTER_IP, SLAVE_IP])], db_versions
    )
    _stub_db(
        monkeypatch,
        {
            (MASTER_IP, InstanceRole.REDIS_MASTER.value): {1},
            (SLAVE_IP, InstanceRole.REDIS_SLAVE.value): {1},
        },
    )

    _validate(pair_buckets, ip_index, cluster_meta, db_versions)

    bucket = pair_buckets[(MASTER_IP, SLAVE_IP)]
    assert bucket["target_version"] == db_versions[TARGET_VERSION].id
    assert bucket["upgrade_master"] is True
    assert "target_versions" not in bucket
    assert "upgrade_master_flags" not in bucket


def test_validate_rejects_missing_sibling_cluster(monkeypatch, db_versions):
    """漏提交兄弟集群会让同一台机器同时承载 master 和 slave 实例"""
    pair_buckets, ip_index, cluster_meta = _register([(_fake_cluster(1), TARGET_VERSION, [SLAVE_IP])], db_versions)
    _stub_db(
        monkeypatch,
        {
            (MASTER_IP, InstanceRole.REDIS_MASTER.value): {1, 2},
            (SLAVE_IP, InstanceRole.REDIS_SLAVE.value): {1},
        },
    )

    with pytest.raises(Exception, match="未加入本次升级"):
        _validate(pair_buckets, ip_index, cluster_meta, db_versions)


def test_validate_rejects_inconsistent_target_versions_on_one_ip(monkeypatch, db_versions):
    pair_buckets, ip_index, cluster_meta = _register(
        [
            (_fake_cluster(1), TARGET_VERSION, [SLAVE_IP]),
            (_fake_cluster(2), "redis-7.0.0", [SLAVE_IP]),
        ],
        db_versions,
    )
    _stub_db(monkeypatch, {})

    with pytest.raises(Exception, match="目标版本不一致"):
        _validate(pair_buckets, ip_index, cluster_meta, db_versions)


def test_validate_rejects_inconsistent_upgrade_scope(monkeypatch, db_versions):
    """同 pair 上一个集群只升 slave、另一个连 master 一起升, 切换动作会互相打断"""
    pair_buckets, ip_index, cluster_meta = _register(
        [
            (_fake_cluster(1), TARGET_VERSION, [SLAVE_IP]),
            (_fake_cluster(2), TARGET_VERSION, [MASTER_IP, SLAVE_IP]),
        ],
        db_versions,
    )
    _stub_db(
        monkeypatch,
        {
            (MASTER_IP, InstanceRole.REDIS_MASTER.value): {1, 2},
            (SLAVE_IP, InstanceRole.REDIS_SLAVE.value): {1, 2},
        },
    )

    with pytest.raises(Exception, match="升级范围不一致"):
        _validate(pair_buckets, ip_index, cluster_meta, db_versions)


def test_validate_rejects_multiple_pair_partners(monkeypatch, db_versions):
    """一台机器出现在两种主从配对里, 拓扑不被支持"""
    pair_buckets, ip_index, cluster_meta = _register(
        [
            (_fake_cluster(1), TARGET_VERSION, [SLAVE_IP]),
            (_fake_cluster(2, master_ip=MASTER_IP, slave_ip="3.3.3.3"), TARGET_VERSION, ["3.3.3.3"]),
        ],
        db_versions,
    )
    _stub_db(monkeypatch, {})

    with pytest.raises(Exception, match="存在多种主从配对"):
        _validate(pair_buckets, ip_index, cluster_meta, db_versions)


def test_validate_rejects_target_of_other_pkg_type(monkeypatch, db_versions):
    tendisplus = create_redis_package(
        "tendisplus-2.7.6.tgz",
        pkg_type="tendisplus",
        series="Tendisplus-2.7",
        full_version="2.7.6.0.0.0",
        phase="release",
    ).db_version
    db_versions["tendisplus-2.7.6"] = tendisplus
    pair_buckets, ip_index, cluster_meta = _register([(_fake_cluster(), "tendisplus-2.7.6", [SLAVE_IP])], db_versions)
    _stub_db(
        monkeypatch,
        {
            (MASTER_IP, InstanceRole.REDIS_MASTER.value): {1},
            (SLAVE_IP, InstanceRole.REDIS_SLAVE.value): {1},
        },
    )

    with pytest.raises(Exception, match="不是 redis 介质版本"):
        _validate(pair_buckets, ip_index, cluster_meta, db_versions)


def test_validate_rejects_downgrade(monkeypatch, db_versions):
    pair_buckets, ip_index, cluster_meta = _register([(_fake_cluster(), TARGET_VERSION, [SLAVE_IP])], db_versions)
    _stub_db(
        monkeypatch,
        {
            (MASTER_IP, InstanceRole.REDIS_MASTER.value): {1},
            (SLAVE_IP, InstanceRole.REDIS_SLAVE.value): {1},
        },
        current_version="redis-7.0.0",
    )

    with pytest.raises(Exception, match="不支持降级"):
        _validate(pair_buckets, ip_index, cluster_meta, db_versions)


def test_validate_allows_redis_below_74_to_valkey(monkeypatch, db_versions):
    pair_buckets, ip_index, cluster_meta = _register([(_fake_cluster(), "valkey-8.0.1", [SLAVE_IP])], db_versions)
    _stub_db(
        monkeypatch,
        {
            (MASTER_IP, InstanceRole.REDIS_MASTER.value): {1},
            (SLAVE_IP, InstanceRole.REDIS_SLAVE.value): {1},
        },
        current_version="redis-6.2.14",
    )

    _validate(pair_buckets, ip_index, cluster_meta, db_versions)


def test_validate_rejects_redis_74_to_valkey(monkeypatch, db_versions):
    pair_buckets, ip_index, cluster_meta = _register([(_fake_cluster(), "valkey-8.0.1", [SLAVE_IP])], db_versions)
    _stub_db(
        monkeypatch,
        {
            (MASTER_IP, InstanceRole.REDIS_MASTER.value): {1},
            (SLAVE_IP, InstanceRole.REDIS_SLAVE.value): {1},
        },
        current_version="redis-7.4.7",
    )

    with pytest.raises(Exception, match="请使用 DTS 数据迁移"):
        _validate(pair_buckets, ip_index, cluster_meta, db_versions)


def test_validate_rejects_valkey_to_redis(monkeypatch, db_versions):
    pair_buckets, ip_index, cluster_meta = _register([(_fake_cluster(), "redis-7.2.4", [SLAVE_IP])], db_versions)
    _stub_db(
        monkeypatch,
        {
            (MASTER_IP, InstanceRole.REDIS_MASTER.value): {1},
            (SLAVE_IP, InstanceRole.REDIS_SLAVE.value): {1},
        },
        current_version="valkey-8.0.1",
    )

    with pytest.raises(Exception, match="请使用 DTS 数据迁移"):
        _validate(pair_buckets, ip_index, cluster_meta, db_versions)


def test_validate_rule3_uses_single_bulk_query_across_multiple_pairs(monkeypatch, db_versions):
    pair_buckets, ip_index, cluster_meta = _register(
        [
            (_fake_cluster(1, "1.1.1.1", "1.1.1.2"), TARGET_VERSION, ["1.1.1.1", "1.1.1.2"]),
            (_fake_cluster(2, "1.1.1.3", "1.1.1.4"), TARGET_VERSION, ["1.1.1.4"]),
        ],
        db_versions,
    )
    fake_objects = _stub_db(
        monkeypatch,
        {
            ("1.1.1.1", InstanceRole.REDIS_MASTER.value): {1},
            ("1.1.1.2", InstanceRole.REDIS_SLAVE.value): {1},
            ("1.1.1.3", InstanceRole.REDIS_MASTER.value): {2},
            ("1.1.1.4", InstanceRole.REDIS_SLAVE.value): {2},
        },
    )

    _validate(pair_buckets, ip_index, cluster_meta, db_versions)

    assert fake_objects.filter_calls == 1


def test_validate_reuses_preloaded_host_role_clusters_and_skips_online_drs(monkeypatch, db_versions):
    pair_buckets, ip_index, cluster_meta = _register(
        [(_fake_cluster(1), TARGET_VERSION, [MASTER_IP, SLAVE_IP])], db_versions
    )
    fake_objects = _FakeStorageObjects({})
    monkeypatch.setattr(mod.StorageInstance, "objects", fake_objects)

    def _forbid_drs(*a, **kw):
        raise AssertionError("get_redis_version_by_ip must not be called when check_online_versions=False")

    monkeypatch.setattr(mod, "get_redis_version_by_ip", _forbid_drs)

    preloaded = {
        (MASTER_IP, InstanceRole.REDIS_MASTER.value): {1},
        (SLAVE_IP, InstanceRole.REDIS_SLAVE.value): {1},
    }
    mod.validate_pair_buckets(
        pair_buckets,
        ip_index,
        cluster_meta,
        {v.id: v for v in db_versions.values()},
        host_role_clusters=preloaded,
        check_online_versions=False,
    )

    assert fake_objects.filter_calls == 0
    assert pair_buckets[(MASTER_IP, SLAVE_IP)]["target_version"] == db_versions[TARGET_VERSION].id
    assert pair_buckets[(MASTER_IP, SLAVE_IP)]["upgrade_master"] is True


def test_validate_check_online_versions_false_still_rejects_wrong_pkg_type_and_missing_sibling(
    monkeypatch, db_versions
):
    tendisplus = create_redis_package(
        "tendisplus-2.7.6.tgz",
        pkg_type="tendisplus",
        series="Tendisplus-2.7",
        full_version="2.7.6.0.0.0",
        phase="release",
    ).db_version
    db_versions["tendisplus-2.7.6"] = tendisplus
    monkeypatch.setattr(
        mod,
        "get_redis_version_by_ip",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("DRS should not run")),
    )

    # Rule 3 still catches missing sibling using preloaded host_role_clusters
    pb1, idx1, cm1 = _register([(_fake_cluster(1), TARGET_VERSION, [SLAVE_IP])], db_versions)
    with pytest.raises(Exception, match="未加入本次升级"):
        mod.validate_pair_buckets(
            pb1,
            idx1,
            cm1,
            {v.id: v for v in db_versions.values()},
            host_role_clusters={
                (MASTER_IP, InstanceRole.REDIS_MASTER.value): {1, 2},
                (SLAVE_IP, InstanceRole.REDIS_SLAVE.value): {1},
            },
            check_online_versions=False,
        )

    # Static pkg_type check still rejects wrong package type without DRS
    pb2, idx2, cm2 = _register([(_fake_cluster(1), "tendisplus-2.7.6", [SLAVE_IP])], db_versions)
    with pytest.raises(Exception, match="不是 redis 介质版本"):
        mod.validate_pair_buckets(
            pb2,
            idx2,
            cm2,
            {v.id: v for v in db_versions.values()},
            host_role_clusters={
                (MASTER_IP, InstanceRole.REDIS_MASTER.value): {1},
                (SLAVE_IP, InstanceRole.REDIS_SLAVE.value): {1},
            },
            check_online_versions=False,
        )
