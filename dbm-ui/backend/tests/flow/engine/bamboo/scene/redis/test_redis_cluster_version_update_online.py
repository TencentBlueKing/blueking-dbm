# -*- coding: utf-8 -*-
from collections import defaultdict
from types import SimpleNamespace

import pytest

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType, InstanceRole
from backend.db_meta.enums.comm import RedisVerUpdateNodeType
from backend.db_package.models import Package
from backend.db_package.models.db_version import DBVersion
from backend.flow.consts import MediumEnum
from backend.flow.engine.bamboo.scene.redis import redis_cluster_version_update_online as mod
from backend.flow.engine.bamboo.scene.redis.redis_cluster_version_update_online import RedisClusterVersionUpdateOnline
from backend.flow.utils.redis import redis_version_upgrade_validate as validate_mod
from backend.flow.utils.redis.redis_package_resolver import RedisUpgradeTarget, RedisUpgradeTargetError
from backend.tests.mock_data.db_package.v2 import create_redis_package

TARGET_VERSION = "redis-6.2.14"
TARGET_DB_VERSION_ID = 42
OTHER_DB_VERSION_ID = 43
TARGET = RedisUpgradeTarget(TARGET_DB_VERSION_ID, TARGET_VERSION)
TARGET_MAJOR_VERSION = "Redis-6"
CURRENT_VERSION = "redis-5.0.9"
UNKNOWN_CLUSTER_IP = "not-in-cluster-ip"


@pytest.mark.parametrize(
    "current, targets, expected",
    [
        ("Redis-7", ["Valkey-7", "Redis-7"], "Valkey-7"),
        ("Redis-7", ["Redis-7", "Valkey-7"], "Valkey-7"),
        ("Valkey-7", ["Redis-7"], "Valkey-7"),
        ("Redis-6", ["Valkey-9"], "Valkey-9"),
        ("Redis-6", ["Redis-7"], "Redis-7"),
    ],
)
def test_get_newest_version_ranks_valkey_ahead_of_redis_at_equal_major(current, targets, expected):
    assert RedisClusterVersionUpdateOnline._get_newest_version(current, targets) == expected


@pytest.fixture
def db_versions(db):
    """version_name -> DBVersion, 预检校验用的真实版本管理V2版本"""
    Package.objects.filter(db_type=DBType.Redis.value).delete()
    specs = [
        ("redis-6.2.14", MediumEnum.Redis.value, "Redis-6", "6.2.14.0.0.0"),
        ("redis-7.2.4", MediumEnum.Redis.value, "Redis-7", "7.2.4.0.0.0"),
        ("valkey-8.0.1", MediumEnum.Redis.value, "Valkey-8", "8.0.1.0.0.0"),
        ("tendisplus-2.7.6", MediumEnum.TendisPlus.value, "Tendisplus-2.7", "2.7.6.0.0.0"),
        ("predixy-1.4.3", MediumEnum.Predixy.value, "Predixy-latest", "1.4.3.0.0.0"),
    ]
    by_name = {}
    for name, pkg_type, series, full_version in specs:
        pkg = create_redis_package(
            f"{name}.tar.gz",
            pkg_type=pkg_type,
            series=series,
            full_version=full_version,
            phase="release",
            version_name=name,
        )
        by_name[name] = DBVersion.objects.select_related("version_series__distribution").get(pk=pkg.db_version_id)
    return by_name


def _use_targets(flow, db_versions, *names):
    """把指定版本挂到 flow.target_db_versions, 返回各自 db_version_id"""
    flow.target_db_versions = {db_versions[n].id: db_versions[n] for n in names}
    return [db_versions[n].id for n in names]


class _FakeQuery:
    def __init__(self, value):
        self.value = value

    def first(self):
        return self.value


class _FakeStorageInstance:
    def __init__(self, ip, port, receiver=None):
        self.machine = SimpleNamespace(ip=ip)
        self.ip_port = "{}:{}".format(ip, port)
        self.as_ejector = _FakeQuery(SimpleNamespace(receiver=receiver) if receiver else None)


class _FakeStorageInstanceSet:
    def __init__(self, master):
        self.master = master

    def filter(self, **kwargs):
        if kwargs.get("instance_role") == InstanceRole.REDIS_MASTER.value:
            return _FakeQuery(self.master)
        return _FakeQuery(None)


class _FakeCluster:
    def __init__(
        self,
        cluster_id=1,
        cluster_type=ClusterType.TendisPredixyRedisCluster,
        domain=None,
        master_ip="1.1.1.1",
        slave_ip="1.1.1.2",
    ):
        self.id = cluster_id
        self.cluster_type = cluster_type
        self.immute_domain = domain or "cache-{}.test.db".format(cluster_id)
        self.bk_biz_id = 100
        self.major_version = "Redis-5"

        slave = _FakeStorageInstance(slave_ip, 30000)
        master = _FakeStorageInstance(master_ip, 30000, receiver=slave)
        self.storageinstance_set = _FakeStorageInstanceSet(master)


class _FakeStorageObjects:
    def __init__(self, cluster_ids_by_ip_role):
        self.cluster_ids_by_ip_role = cluster_ids_by_ip_role

    def filter(self, **kwargs):
        key = (kwargs["machine__ip"], kwargs["instance_role"])
        return _FakeValuesQuery(self.cluster_ids_by_ip_role.get(key, set()))


class _FakeValuesQuery:
    def __init__(self, values):
        self.values = list(values)

    def values_list(self, *args, **kwargs):
        return self.values


class _FakeGetFileList:
    calls = []

    def __init__(self, *args, **kwargs):
        pass

    def redis_cluster_version_update(self, version, upgrade_target=None):
        _FakeGetFileList.calls.append((version, upgrade_target))
        return []


class _FakeResolver:
    def __init__(self, *args, **kwargs):
        pass

    @staticmethod
    def series_name(target):
        _FakeResolver.series_calls.append(target)
        return TARGET_MAJOR_VERSION

    series_calls = []


class _RecorderBuilder:
    created = []
    proxy_atom_params = []

    def __init__(self, *args, **kwargs):
        self.acts = []
        self.parallel_acts = []
        self.sub_pipelines = []
        self.parallel_sub_pipelines = []
        self.sub_name = None
        self.ran = False
        self.run_pipeline_kwargs = {}
        _RecorderBuilder.created.append(self)

    def add_act(self, act_name, act_component_code, kwargs, **extra):
        self.acts.append(
            {
                "act_name": act_name,
                "act_component_code": act_component_code,
                "kwargs": kwargs,
                **extra,
            }
        )

    def add_parallel_acts(self, acts_list=None, **kwargs):
        self.parallel_acts.append(list(acts_list or kwargs.get("acts_list") or []))

    def add_sub_pipeline(self, sub_builder):
        self.sub_pipelines.append(sub_builder)

    def add_parallel_sub_pipeline(self, sub_flow_list=None, **kwargs):
        self.parallel_sub_pipelines.append(list(sub_flow_list or kwargs.get("sub_flow_list") or []))

    def build_sub_process(self, sub_name):
        self.sub_name = sub_name
        return {"sub_name": sub_name, "builder": self}

    def run_pipeline(self, *args, **kwargs):
        self.ran = True
        self.run_pipeline_kwargs = kwargs


def _new_flow(data=None):
    flow = object.__new__(RedisClusterVersionUpdateOnline)
    flow.root_id = "root-1"
    flow.data = data or _ticket_data()
    flow.cluster_cache = {}
    flow._cluster_objs = {}
    flow.cluster_versions_ips = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
    flow.instance_pair_buckets = {}
    flow.instance_ip_index = {}
    flow.instance_cluster_meta = {}
    flow.target_db_versions = {}
    flow.upgrade_targets = _AnyVersionTargets()
    return flow


class _AnyVersionTargets(dict):
    """跳过 precheck 的用例里, 任意 db_version_id 都视为已解析, 版本名为 TARGET_VERSION"""

    def __contains__(self, db_version_id):
        return True

    def __missing__(self, db_version_id):
        return RedisUpgradeTarget(db_version_id, TARGET_VERSION)


def _skip_precheck(self):
    self.upgrade_targets = _AnyVersionTargets()


def _construct_flow_without_precheck(monkeypatch, data=None):
    monkeypatch.setattr(RedisClusterVersionUpdateOnline, "precheck", _skip_precheck)
    return RedisClusterVersionUpdateOnline(root_id="root-1", data=data or _ticket_data())


def _ticket_data(infos=None):
    return {
        "uid": 1,
        "bk_biz_id": 100,
        "created_by": "tester",
        "ticket_type": "REDIS_VERSION_UPDATE_ONLINE",
        "infos": infos or [],
    }


def _info_item(node_type=RedisVerUpdateNodeType.Backend.value, cluster_id=1, target_versions=None):
    return {
        "cluster_id": cluster_id,
        "node_type": node_type,
        "target_versions": target_versions
        if target_versions is not None
        else [{"ip": "1.1.1.2", "db_version_id": TARGET_DB_VERSION_ID}],
    }


def _cluster_meta(cluster_type, cluster_id=1, master_ip="1.1.1.1", slave_ip="1.1.1.2"):
    master_ports = [30000, 30001]
    slave_ports = [30000, 30001]
    return {
        "bk_biz_id": 100,
        "bk_cloud_id": 0,
        "cluster_id": cluster_id,
        "cluster_name": "cluster-{}".format(cluster_id),
        "immute_domain": "cache-{}.test.db".format(cluster_id),
        "cluster_type": cluster_type,
        "major_version": "Redis-5",
        "redis_password": "redis-pwd",
        "master_ports": {master_ip: master_ports},
        "slave_ports": {slave_ip: slave_ports},
        "master_ip_to_slave_ip": {master_ip: slave_ip},
        "master_ins_to_slave_ins": {
            "{}:{}".format(master_ip, port): "{}:{}".format(slave_ip, slave_ports[idx])
            for idx, port in enumerate(master_ports)
        },
        "master_slave_ins_pairs": [
            {
                "master": {"ip": master_ip, "port": port},
                "slave": {"ip": slave_ip, "port": slave_ports[idx]},
            }
            for idx, port in enumerate(master_ports)
        ],
    }


def _flatten_act_names():
    names = []
    for builder in _RecorderBuilder.created:
        names.extend(act["act_name"] for act in builder.acts)
        for acts in builder.parallel_acts:
            names.extend(act["act_name"] for act in acts)
    return names


def _install_recorder_build_stubs(monkeypatch, meta_by_id, host_ports=None):
    _RecorderBuilder.created = []
    _RecorderBuilder.proxy_atom_params = []
    host_ports = host_ports or {}

    def _fake_proxy_atom(_root_id, _ticket_data, _act_kwargs, param):
        _RecorderBuilder.proxy_atom_params.append(param)
        return {"atom": "proxy"}

    monkeypatch.setattr(mod, "Builder", _RecorderBuilder)
    monkeypatch.setattr(mod, "SubBuilder", _RecorderBuilder)
    monkeypatch.setattr(mod, "ClusterProxysUpgradeAtomJob", _fake_proxy_atom)
    monkeypatch.setattr(mod, "RedisMakeSyncAtomJob", lambda *args, **kwargs: {"atom": "sync"})
    _FakeGetFileList.calls = []
    monkeypatch.setattr(mod, "GetFileList", _FakeGetFileList)
    _FakeResolver.series_calls = []
    monkeypatch.setattr(mod, "RedisUpgradePackageResolver", _FakeResolver)
    monkeypatch.setattr(
        mod,
        "async_get_multi_cluster_info_by_cluster_ids",
        lambda cluster_ids: {cid: meta_by_id[cid] for cid in cluster_ids},
    )
    monkeypatch.setattr(
        mod,
        "get_cluster_info_by_ip",
        lambda ip: {"ports": host_ports.get(ip, [30000, 30001])},
    )
    monkeypatch.setattr(mod, "get_twemproxy_cluster_server_shards", lambda *args, **kwargs: {})
    monkeypatch.setattr(mod, "get_cache_backup_mode", lambda *args, **kwargs: "normal")
    monkeypatch.setattr(mod.nosqlcomm.other, "get_cluster_proxies", lambda *args, **kwargs: ["2.2.2.2:50000"])


@pytest.mark.parametrize(
    ("info_item", "expected"),
    [
        ({"cluster_id": 1}, [1]),
        ({"cluster_ids": [1, 2], "cluster_id": 3}, [1, 2]),
    ],
)
def test_get_cluster_ids_from_info_item_accepts_single_and_multi_cluster_inputs(info_item, expected):
    assert RedisClusterVersionUpdateOnline.get_cluster_ids_from_info_item(info_item) == expected


def test_index_info_item_rejects_unknown_node_type():
    flow = _new_flow()

    with pytest.raises(Exception, match="未知的结点类型"):
        flow._index_info_item(_info_item(node_type="Unknown"))


def test_index_info_item_rejects_empty_target_versions():
    flow = _new_flow()

    with pytest.raises(Exception, match="目标版本为空"):
        flow._index_info_item(_info_item(target_versions=[]))


def test_index_info_item_rejects_multiple_versions_for_redis_instance_backend():
    flow = _new_flow()
    flow._cluster_objs[1] = _FakeCluster(cluster_type=ClusterType.TendisRedisInstance)

    with pytest.raises(Exception, match="多个目标版本"):
        flow._index_info_item(
            _info_item(
                target_versions=[
                    {"ip": "1.1.1.1", "db_version_id": TARGET_DB_VERSION_ID},
                    {"ip": "1.1.1.2", "db_version_id": OTHER_DB_VERSION_ID},
                ]
            )
        )


def test_validate_proxy_buckets_rejects_target_of_other_pkg_type(monkeypatch, db_versions):
    flow = _new_flow()
    flow._cluster_objs[1] = _FakeCluster(cluster_type=ClusterType.TendisPredixyRedisCluster)
    (target_id,) = _use_targets(flow, db_versions, "redis-6.2.14")
    flow.cluster_versions_ips["Proxy"][1][target_id] = {"2.2.2.2"}
    monkeypatch.setattr(mod, "get_proxy_version_by_ip", lambda *args, **kwargs: "predixy-1.4.0")

    with pytest.raises(Exception, match="不是 predixy 介质版本"):
        flow._validate_proxy_buckets()


def test_validate_proxy_buckets_rejects_noop_upgrade(monkeypatch, db_versions):
    flow = _new_flow()
    flow._cluster_objs[1] = _FakeCluster(cluster_type=ClusterType.TendisPredixyRedisCluster)
    (target_id,) = _use_targets(flow, db_versions, "predixy-1.4.3")
    flow.cluster_versions_ips["Proxy"][1][target_id] = {"2.2.2.2", "2.2.2.3"}
    monkeypatch.setattr(mod, "get_proxy_version_by_ip", lambda *args, **kwargs: "predixy-1.4.3")

    with pytest.raises(Exception, match="所有proxy当前版本等于目标版本"):
        flow._validate_proxy_buckets()

    monkeypatch.setattr(mod, "get_proxy_version_by_ip", lambda *args, **kwargs: "predixy-1.4.0")
    flow._validate_proxy_buckets()


def test_validate_backend_buckets_rejects_multiple_target_versions():
    flow = _new_flow()
    flow._cluster_objs[1] = _FakeCluster(cluster_type=ClusterType.TendisPredixyRedisCluster)
    flow.cluster_versions_ips["Backend"][1][TARGET_DB_VERSION_ID] = {"1.1.1.2"}
    flow.cluster_versions_ips["Backend"][1][OTHER_DB_VERSION_ID] = {"1.1.1.1"}

    with pytest.raises(Exception, match="不允许在同一单据中升级到多个目标版本"):
        flow._validate_backend_buckets()


def test_validate_backend_has_no_modules_rejects_cluster_with_modules(monkeypatch):
    flow = _new_flow()
    flow._cluster_objs[1] = _FakeCluster(cluster_type=ClusterType.TendisPredixyRedisCluster)
    flow.cluster_versions_ips["Backend"][1][TARGET_DB_VERSION_ID] = {"1.1.1.2"}
    monkeypatch.setattr(
        mod.ClusterRedisModuleAssociate.objects,
        "filter",
        lambda **kwargs: SimpleNamespace(
            values=lambda *args: [{"cluster_id": 1, "module_names": ["redisbloom", "redisjson"]}]
        ),
    )

    with pytest.raises(Exception, match="已安装 redis module"):
        flow._validate_backend_has_no_modules()


def test_validate_backend_has_no_modules_allows_cluster_without_modules(monkeypatch):
    flow = _new_flow()
    flow._cluster_objs[1] = _FakeCluster(cluster_type=ClusterType.TendisPredixyRedisCluster)
    flow.cluster_versions_ips["Backend"][1][TARGET_DB_VERSION_ID] = {"1.1.1.2"}
    monkeypatch.setattr(
        mod.ClusterRedisModuleAssociate.objects,
        "filter",
        lambda **kwargs: SimpleNamespace(values=lambda *args: [{"cluster_id": 1, "module_names": []}]),
    )

    flow._validate_backend_has_no_modules()


def test_validate_backend_has_no_modules_rejects_redis_instance_pair_with_modules(monkeypatch):
    flow = _new_flow()
    flow._cluster_objs[2] = _FakeCluster(cluster_id=2, cluster_type=ClusterType.TendisRedisInstance)
    flow.instance_pair_buckets[("1.1.1.1", "1.1.1.2")] = {
        "cluster_ids": [2],
        "target_version": TARGET_DB_VERSION_ID,
        "upgrade_master": True,
    }
    monkeypatch.setattr(
        mod.ClusterRedisModuleAssociate.objects,
        "filter",
        lambda **kwargs: SimpleNamespace(values=lambda *args: [{"cluster_id": 2, "module_names": ["rediscell"]}]),
    )

    with pytest.raises(Exception, match="已安装 redis module"):
        flow._validate_backend_has_no_modules()


def test_validate_backend_target_pair_rejects_target_of_other_pkg_type(monkeypatch, db_versions):
    flow = _new_flow()
    cluster = _FakeCluster(cluster_type=ClusterType.TendisPredixyRedisCluster)
    (target_id,) = _use_targets(flow, db_versions, "tendisplus-2.7.6")
    monkeypatch.setattr(mod, "get_redis_version_by_ip", lambda *args, **kwargs: CURRENT_VERSION)

    with pytest.raises(Exception, match="不是 redis 介质版本"):
        flow._validate_backend_target_pair(cluster, target_id, {"1.1.1.2"})


def test_validate_backend_target_pair_rejects_downgrade(monkeypatch, db_versions):
    flow = _new_flow()
    flow.target_db_versions = {v.id: v for v in db_versions.values()}
    cluster = _FakeCluster(cluster_type=ClusterType.TendisPredixyRedisCluster)
    flow.cluster_cache[cluster.id] = _cluster_meta(cluster.cluster_type)
    monkeypatch.setattr(mod, "get_redis_version_by_ip", lambda *args, **kwargs: "redis-7.0.0")

    with pytest.raises(Exception, match="不支持降级"):
        flow._validate_backend_target_pair(cluster, db_versions["redis-6.2.14"].id, {"1.1.1.2"})


def test_validate_backend_target_pair_allows_redis_below_74_to_valkey(monkeypatch, db_versions):
    flow = _new_flow()
    flow.target_db_versions = {v.id: v for v in db_versions.values()}
    cluster = _FakeCluster(cluster_type=ClusterType.TendisPredixyRedisCluster)
    flow.cluster_cache[cluster.id] = _cluster_meta(cluster.cluster_type)
    monkeypatch.setattr(mod, "get_redis_version_by_ip", lambda *args, **kwargs: "redis-6.2.14")

    flow._validate_backend_target_pair(cluster, db_versions["valkey-8.0.1"].id, {"1.1.1.2"})


def test_validate_backend_target_pair_rejects_redis_74_to_valkey(monkeypatch, db_versions):
    flow = _new_flow()
    flow.target_db_versions = {v.id: v for v in db_versions.values()}
    cluster = _FakeCluster(cluster_type=ClusterType.TendisPredixyRedisCluster)
    flow.cluster_cache[cluster.id] = _cluster_meta(cluster.cluster_type)
    monkeypatch.setattr(mod, "get_redis_version_by_ip", lambda *args, **kwargs: "redis-7.4.7")

    with pytest.raises(Exception, match="请使用 DTS 数据迁移"):
        flow._validate_backend_target_pair(cluster, db_versions["valkey-8.0.1"].id, {"1.1.1.2"})


def test_validate_backend_target_pair_rejects_valkey_to_redis(monkeypatch, db_versions):
    flow = _new_flow()
    flow.target_db_versions = {v.id: v for v in db_versions.values()}
    cluster = _FakeCluster(cluster_type=ClusterType.TendisPredixyRedisCluster)
    flow.cluster_cache[cluster.id] = _cluster_meta(cluster.cluster_type)
    monkeypatch.setattr(mod, "get_redis_version_by_ip", lambda *args, **kwargs: "valkey-8.0.1")

    with pytest.raises(Exception, match="请使用 DTS 数据迁移"):
        flow._validate_backend_target_pair(cluster, db_versions["redis-7.2.4"].id, {"1.1.1.2"})


def test_validate_backend_target_pair_rejects_unknown_ip(monkeypatch, db_versions):
    flow = _new_flow()
    flow.target_db_versions = {v.id: v for v in db_versions.values()}
    cluster = _FakeCluster(cluster_type=ClusterType.TendisPredixyRedisCluster)
    flow.cluster_cache[cluster.id] = _cluster_meta(cluster.cluster_type)
    monkeypatch.setattr(mod, "get_redis_version_by_ip", lambda *args, **kwargs: CURRENT_VERSION)

    with pytest.raises(Exception, match="既不是master也不是slave"):
        flow._validate_backend_target_pair(cluster, db_versions["redis-6.2.14"].id, {UNKNOWN_CLUSTER_IP})


def test_validate_backend_target_pair_rejects_master_without_paired_slave(monkeypatch, db_versions):
    flow = _new_flow()
    flow.target_db_versions = {v.id: v for v in db_versions.values()}
    cluster = _FakeCluster(cluster_type=ClusterType.TendisPredixyRedisCluster)
    flow.cluster_cache[cluster.id] = _cluster_meta(cluster.cluster_type)
    monkeypatch.setattr(mod, "get_redis_version_by_ip", lambda *args, **kwargs: CURRENT_VERSION)

    with pytest.raises(Exception, match="必须同时将对应 Slave"):
        flow._validate_backend_target_pair(cluster, db_versions["redis-6.2.14"].id, {"1.1.1.1"})


def test_validate_backend_target_pair_accepts_master_and_slave(monkeypatch, db_versions):
    flow = _new_flow()
    flow.target_db_versions = {v.id: v for v in db_versions.values()}
    cluster = _FakeCluster(cluster_type=ClusterType.TendisPredixyRedisCluster)
    flow.cluster_cache[cluster.id] = _cluster_meta(cluster.cluster_type)
    monkeypatch.setattr(mod, "get_redis_version_by_ip", lambda *args, **kwargs: CURRENT_VERSION)

    flow._validate_backend_target_pair(cluster, db_versions["redis-6.2.14"].id, {"1.1.1.1", "1.1.1.2"})


def test_register_instance_info_item_rejects_unknown_pair_ip():
    flow = _new_flow()
    cluster = _FakeCluster(cluster_type=ClusterType.TendisRedisInstance)

    with pytest.raises(Exception, match="不属于该集群的主从对"):
        flow._register_instance_info_item(cluster, TARGET_DB_VERSION_ID, {"1.1.1.2", UNKNOWN_CLUSTER_IP})


def test_register_instance_info_item_rejects_missing_slave_ip():
    flow = _new_flow()
    cluster = _FakeCluster(cluster_type=ClusterType.TendisRedisInstance)

    with pytest.raises(Exception, match="必须包含 slave_ip"):
        flow._register_instance_info_item(cluster, TARGET_DB_VERSION_ID, {"1.1.1.1"})


def test_validate_instance_pair_buckets_rejects_one_ip_with_multiple_partners():
    flow = _new_flow()
    flow.instance_pair_buckets = {
        ("1.1.1.1", "1.1.1.2"): {
            "target_versions": {TARGET_DB_VERSION_ID},
            "cluster_ids": [1],
            "upgrade_master_flags": {False},
        }
    }
    flow.instance_ip_index = {
        "1.1.1.1": {
            "target_versions": {TARGET_DB_VERSION_ID},
            "cluster_ids": {1},
            "pair_partners": {"1.1.1.2", "1.1.1.3"},
            "as_master_cluster_ids": {1},
            "as_slave_cluster_ids": set(),
        }
    }

    with pytest.raises(Exception, match="存在多种主从配对"):
        flow._validate_instance_pair_buckets()


def test_validate_instance_pair_buckets_rejects_inconsistent_ip_target_versions():
    flow = _new_flow()
    flow.instance_pair_buckets = {
        ("1.1.1.1", "1.1.1.2"): {
            "target_versions": {TARGET_DB_VERSION_ID},
            "cluster_ids": [1],
            "upgrade_master_flags": {False},
        }
    }
    flow.instance_ip_index = {
        "1.1.1.1": {
            "target_versions": {TARGET_DB_VERSION_ID, OTHER_DB_VERSION_ID},
            "cluster_ids": {1},
            "pair_partners": {"1.1.1.2"},
            "as_master_cluster_ids": {1},
            "as_slave_cluster_ids": set(),
        }
    }

    flow.target_db_versions = {
        TARGET_DB_VERSION_ID: SimpleNamespace(name=TARGET_VERSION),
        OTHER_DB_VERSION_ID: SimpleNamespace(name="redis-7.0.0"),
    }

    with pytest.raises(Exception, match=r"目标版本不一致: \['redis-6.2.14', 'redis-7.0.0'\]"):
        flow._validate_instance_pair_buckets()


def test_validate_instance_pair_buckets_rejects_missing_sibling_clusters(monkeypatch):
    flow = _new_flow()
    flow.instance_pair_buckets = {
        ("1.1.1.1", "1.1.1.2"): {
            "target_versions": {TARGET_DB_VERSION_ID},
            "cluster_ids": [1],
            "upgrade_master_flags": {False},
        }
    }
    flow.instance_ip_index = {
        "1.1.1.1": {
            "target_versions": {TARGET_DB_VERSION_ID},
            "cluster_ids": {1},
            "pair_partners": {"1.1.1.2"},
            "as_master_cluster_ids": {1},
            "as_slave_cluster_ids": set(),
        },
        "1.1.1.2": {
            "target_versions": {TARGET_DB_VERSION_ID},
            "cluster_ids": {1},
            "pair_partners": {"1.1.1.1"},
            "as_master_cluster_ids": set(),
            "as_slave_cluster_ids": {1},
        },
    }
    flow.instance_cluster_meta[1] = {"cluster": _FakeCluster(cluster_type=ClusterType.TendisRedisInstance)}
    monkeypatch.setattr(
        validate_mod.StorageInstance,
        "objects",
        _FakeStorageObjects(
            {
                ("1.1.1.1", InstanceRole.REDIS_MASTER.value): {1, 2},
                ("1.1.1.2", InstanceRole.REDIS_SLAVE.value): {1},
            }
        ),
    )

    with pytest.raises(Exception, match="未加入本次升级"):
        flow._validate_instance_pair_buckets()


def test_validate_instance_pair_buckets_rejects_inconsistent_upgrade_scope(monkeypatch):
    flow = _new_flow()
    flow.instance_pair_buckets = {
        ("1.1.1.1", "1.1.1.2"): {
            "target_versions": {TARGET_DB_VERSION_ID},
            "cluster_ids": [1, 2],
            "upgrade_master_flags": {True, False},
        }
    }
    flow.instance_ip_index = _valid_instance_ip_index({1, 2})
    monkeypatch.setattr(validate_mod.StorageInstance, "objects", _instance_storage_objects({1, 2}))

    with pytest.raises(Exception, match="升级范围不一致"):
        flow._validate_instance_pair_buckets()


def _valid_instance_pair_flow_with(db_versions, name="redis-6.2.14", upgrade_master=False):
    flow = _valid_instance_pair_flow(target_version=db_versions[name].id, upgrade_master=upgrade_master)
    _use_targets(flow, db_versions, name)
    return flow


def test_validate_instance_pair_buckets_rejects_target_of_other_pkg_type(monkeypatch, db_versions):
    flow = _valid_instance_pair_flow_with(db_versions, "tendisplus-2.7.6")
    monkeypatch.setattr(validate_mod.StorageInstance, "objects", _instance_storage_objects({1}))
    monkeypatch.setattr(validate_mod, "get_redis_version_by_ip", lambda *args, **kwargs: CURRENT_VERSION)

    with pytest.raises(Exception, match="不是 redis 介质版本"):
        flow._validate_instance_pair_buckets()


def test_validate_instance_pair_buckets_rejects_downgrade(monkeypatch, db_versions):
    flow = _valid_instance_pair_flow_with(db_versions)
    monkeypatch.setattr(validate_mod.StorageInstance, "objects", _instance_storage_objects({1}))
    monkeypatch.setattr(validate_mod, "get_redis_version_by_ip", lambda *args, **kwargs: "redis-7.0.0")

    with pytest.raises(Exception, match="不支持降级"):
        flow._validate_instance_pair_buckets()


def test_validate_instance_pair_buckets_finalizes_valid_bucket(monkeypatch, db_versions):
    flow = _valid_instance_pair_flow_with(db_versions, upgrade_master=True)
    monkeypatch.setattr(validate_mod.StorageInstance, "objects", _instance_storage_objects({1}))
    monkeypatch.setattr(validate_mod, "get_redis_version_by_ip", lambda *args, **kwargs: CURRENT_VERSION)

    flow._validate_instance_pair_buckets()

    bucket = flow.instance_pair_buckets[("1.1.1.1", "1.1.1.2")]
    assert bucket["target_version"] == db_versions["redis-6.2.14"].id
    assert bucket["upgrade_master"] is True
    assert "target_versions" not in bucket
    assert "upgrade_master_flags" not in bucket


def _valid_instance_ip_index(cluster_ids):
    return {
        "1.1.1.1": {
            "target_versions": {TARGET_DB_VERSION_ID},
            "cluster_ids": set(cluster_ids),
            "pair_partners": {"1.1.1.2"},
            "as_master_cluster_ids": set(cluster_ids),
            "as_slave_cluster_ids": set(),
        },
        "1.1.1.2": {
            "target_versions": {TARGET_DB_VERSION_ID},
            "cluster_ids": set(cluster_ids),
            "pair_partners": {"1.1.1.1"},
            "as_master_cluster_ids": set(),
            "as_slave_cluster_ids": set(cluster_ids),
        },
    }


def _instance_storage_objects(cluster_ids):
    return _FakeStorageObjects(
        {
            ("1.1.1.1", InstanceRole.REDIS_MASTER.value): set(cluster_ids),
            ("1.1.1.2", InstanceRole.REDIS_SLAVE.value): set(cluster_ids),
        }
    )


def _valid_instance_pair_flow(target_version=TARGET_DB_VERSION_ID, upgrade_master=False):
    flow = _new_flow()
    flow.instance_pair_buckets = {
        ("1.1.1.1", "1.1.1.2"): {
            "target_versions": {target_version},
            "cluster_ids": [1],
            "upgrade_master_flags": {upgrade_master},
        }
    }
    flow.instance_ip_index = _valid_instance_ip_index({1})
    flow.instance_cluster_meta[1] = {"cluster": _FakeCluster(cluster_type=ClusterType.TendisRedisInstance)}
    return flow


@pytest.mark.parametrize(
    "cluster_type",
    [
        ClusterType.TendisPredixyRedisCluster,
        ClusterType.TendisPredixyTendisplusCluster,
        ClusterType.TendisTwemproxyRedisInstance,
        ClusterType.TwemproxyTendisSSDInstance,
        ClusterType.TendisTwemproxyTendisplusIns,
        ClusterType.TendisPredixyTendisplusInstance,
    ],
)
def test_proxy_upgrade_flow_builds_for_proxy_supported_cluster_types(monkeypatch, cluster_type):
    meta_by_id = {1: _cluster_meta(cluster_type)}
    _install_recorder_build_stubs(monkeypatch, meta_by_id)
    flow = _construct_flow_without_precheck(monkeypatch)
    flow.cluster_versions_ips["Proxy"][1][TARGET_DB_VERSION_ID] = {"2.2.2.2", "2.2.2.3"}

    flow.version_update_flow()

    assert _RecorderBuilder.created[0].ran is True
    assert _RecorderBuilder.created[0].parallel_sub_pipelines
    names = _flatten_act_names()
    assert any("update_proxy" in name for name in names)
    assert _RecorderBuilder.proxy_atom_params
    shield = _RecorderBuilder.proxy_atom_params[0]["alarm_shield"]
    unshield = _RecorderBuilder.proxy_atom_params[0]["disable_alarm_shield"]
    assert shield["act_name"].startswith("屏蔽集群告警-")
    assert unshield["act_name"].startswith("解除集群告警屏蔽-")
    dims = {item["name"]: item["values"] for item in shield["kwargs"]["dimensions"]}
    assert set(dims["bk_target_ip"]) == {"2.2.2.2", "2.2.2.3"}
    assert dims["cluster_domain"] == ["cache-1.test.db"]


@pytest.mark.parametrize(
    "cluster_type",
    [
        ClusterType.RedisCluster,
        ClusterType.TendisPredixyRedisCluster,
        ClusterType.TendisPredixyTendisplusCluster,
    ],
)
def test_backend_flow_builds_redis_cluster_protocol_switch_branch(monkeypatch, cluster_type):
    meta_by_id = {1: _cluster_meta(cluster_type)}
    _install_recorder_build_stubs(monkeypatch, meta_by_id)
    flow = _construct_flow_without_precheck(monkeypatch)
    flow.cluster_versions_ips["Backend"][1][TARGET_DB_VERSION_ID] = {"1.1.1.1", "1.1.1.2"}

    flow.version_update_flow()

    names = _flatten_act_names()
    assert _RecorderBuilder.created[0].ran is True
    assert any("cluster failover" in name for name in names)
    assert not any("暂停bkdbmon" in name for name in names)
    assert any(name.startswith("屏蔽集群告警-") for name in names)
    assert any("Backend数据更新收尾" == builder.sub_name for builder in _RecorderBuilder.created)


@pytest.mark.parametrize(
    "cluster_type",
    [
        ClusterType.TendisTwemproxyRedisInstance,
        ClusterType.TwemproxyTendisSSDInstance,
        ClusterType.TendisTwemproxyTendisplusIns,
        ClusterType.TendisPredixyTendisplusInstance,
    ],
)
def test_backend_flow_builds_twemproxy_switch_branch(monkeypatch, cluster_type):
    meta_by_id = {1: _cluster_meta(cluster_type)}
    _install_recorder_build_stubs(monkeypatch, meta_by_id)
    flow = _construct_flow_without_precheck(monkeypatch)
    flow.cluster_versions_ips["Backend"][1][TARGET_DB_VERSION_ID] = {"1.1.1.1", "1.1.1.2"}

    flow.version_update_flow()

    names = _flatten_act_names()
    assert _RecorderBuilder.created[0].ran is True
    assert any("主从切换" in name for name in names)
    if cluster_type == ClusterType.TendisPredixyTendisplusInstance:
        assert not any("检查切换状态" in name for name in names)
    assert not any("暂停bkdbmon" in name for name in names)
    assert any("1.1.1.1-重装bkdbmon" == name for name in names)
    assert any("1.1.1.2-重装bkdbmon" == name for name in names)
    assert any(name.startswith("屏蔽集群告警-") for name in names)
    assert any(name.startswith("解除集群告警屏蔽-") for name in names)
    assert not any("删除slaveof配置" in name for name in names)
    assert any("Backend数据更新收尾" == builder.sub_name for builder in _RecorderBuilder.created)


@pytest.mark.parametrize(
    "cluster_type",
    [
        ClusterType.TendisRedisCluster,
        ClusterType.TendisTendisSSDInstance,
        ClusterType.TendisTendisplusInsance,
        ClusterType.TendisTendisplusCluster,
    ],
)
def test_backend_flow_builds_slave_only_for_remaining_storage_supported_types(monkeypatch, cluster_type):
    meta_by_id = {1: _cluster_meta(cluster_type)}
    _install_recorder_build_stubs(monkeypatch, meta_by_id)
    flow = _construct_flow_without_precheck(monkeypatch)
    flow.cluster_versions_ips["Backend"][1][TARGET_DB_VERSION_ID] = {"1.1.1.2"}

    flow.version_update_flow()

    names = _flatten_act_names()
    assert _RecorderBuilder.created[0].ran is True
    assert any("old_slave:1.1.1.2 版本升级" == name for name in names)
    assert not any("cluster failover" in name or "主从切换" in name for name in names)


@pytest.mark.parametrize("upgrade_master", [False, True])
def test_redis_instance_pair_flow_builds_slave_only_and_master_upgrade_variants(monkeypatch, upgrade_master):
    meta_by_id = {1: _cluster_meta(ClusterType.TendisRedisInstance)}
    _install_recorder_build_stubs(
        monkeypatch,
        meta_by_id,
        host_ports={"1.1.1.1": [30000, 30001], "1.1.1.2": [30000, 30001]},
    )
    flow = _construct_flow_without_precheck(monkeypatch)
    flow.instance_pair_buckets = {
        ("1.1.1.1", "1.1.1.2"): {
            "cluster_ids": [1],
            "target_version": TARGET_DB_VERSION_ID,
            "upgrade_master": upgrade_master,
        }
    }

    flow.version_update_flow()

    names = _flatten_act_names()
    assert _RecorderBuilder.created[0].ran is True
    assert any("old_slave:1.1.1.2 版本升级至 Redis-6" == name for name in names)
    assert not any("暂停bkdbmon" in name for name in names)
    assert any(name.startswith("屏蔽集群告警-") for name in names)
    assert any(name.startswith("解除集群告警屏蔽-") for name in names)
    if upgrade_master:
        assert any("1.1.1.1-重装bkdbmon" == name for name in names)
        assert any("1.1.1.2-重装bkdbmon" == name for name in names)
        assert any("域名指向修改" in name for name in names)
        assert any("new_slave(1.1.1.1)-版本升级至 Redis-6" == name for name in names)
    else:
        assert not any("1.1.1.1-重装bkdbmon" == name for name in names)
        assert any("1.1.1.2-重装bkdbmon" == name for name in names)
        assert not any("域名指向修改" in name for name in names)


def _find_acts(name_substr):
    """按 act_name 子串收集所有 act (含并行 act)"""
    found = []
    for builder in _RecorderBuilder.created:
        for act in builder.acts:
            if name_substr in act["act_name"]:
                found.append(act)
        for acts in builder.parallel_acts:
            found.extend(act for act in acts if name_substr in act["act_name"])
    return found


def _has_makesync_subflow():
    """建同步子流程是否被挂上 (RedisMakeSyncAtomJob 在测试里被打桩成 {"atom": "sync"})"""
    for builder in _RecorderBuilder.created:
        for sub_flows in builder.parallel_sub_pipelines:
            if {"atom": "sync"} in sub_flows:
                return True
    return False


def _run_backend_flow(monkeypatch, cluster_type, ips):
    meta_by_id = {1: _cluster_meta(cluster_type)}
    _install_recorder_build_stubs(monkeypatch, meta_by_id)
    flow = _construct_flow_without_precheck(monkeypatch)
    flow.cluster_versions_ips["Backend"][1][TARGET_DB_VERSION_ID] = set(ips)
    flow.version_update_flow()
    return flow


def test_backend_subflow_shields_alarm_before_upgrade_and_keeps_dbmon_reinstall(monkeypatch):
    _run_backend_flow(monkeypatch, ClusterType.TendisTwemproxyRedisInstance, ["1.1.1.1", "1.1.1.2"])

    assert isinstance(_RecorderBuilder.created[0].run_pipeline_kwargs.get("init_trans_data_class"), mod.CommonContext)
    backend_builder = next(b for b in _RecorderBuilder.created if b.sub_name and "Backend升级" in (b.sub_name or ""))
    act_names = [act["act_name"] for act in backend_builder.acts]
    assert act_names[0] == "初始化配置"
    assert act_names[1].startswith("屏蔽集群告警-")
    assert act_names[-1].startswith("解除集群告警屏蔽-")
    assert not any("暂停bkdbmon" in name for name in _flatten_act_names())

    shield = next(act for act in backend_builder.acts if act["act_name"].startswith("屏蔽集群告警-"))
    assert shield["kwargs"]["duration_seconds"] == mod._VERSION_UPDATE_ALARM_SHIELD_SECONDS
    dims = {item["name"]: item["values"] for item in shield["kwargs"]["dimensions"]}
    assert dims["bk_target_ip"] == ["1.1.1.1", "1.1.1.2"]
    assert dims["cluster_domain"] == ["cache-1.test.db"]
    assert dims["appid"] == [100]

    dbmon_names = [act["act_name"] for acts in backend_builder.parallel_acts for act in acts]
    assert "1.1.1.1-重装bkdbmon" in dbmon_names
    assert "1.1.1.2-重装bkdbmon" in dbmon_names


@pytest.mark.parametrize(
    ("cluster_type", "expect_discard"),
    [
        (ClusterType.TendisTwemproxyRedisInstance, True),
        (ClusterType.TendisPredixyRedisCluster, True),
        # TendisSSD 的从库只能靠"主库全备 + dr_restore"重建, 本地数据挪走就回不来了
        (ClusterType.TwemproxyTendisSSDInstance, False),
        # Tendisplus 数据本就在磁盘上, 重启不需要加载进内存
        (ClusterType.TendisPredixyTendisplusCluster, False),
        (ClusterType.TendisPredixyTendisplusInstance, False),
    ],
)
def test_slave_upgrade_act_starts_empty_only_for_cache(monkeypatch, cluster_type, expect_discard):
    _run_backend_flow(monkeypatch, cluster_type, ["1.1.1.2"])

    cluster_kwargs = _find_acts("old_slave:1.1.1.2 版本升级")[0]["kwargs"]["cluster"]
    assert cluster_kwargs.get("discard_local_data_on_restart", False) is expect_discard
    if expect_discard:
        assert cluster_kwargs["sync_wait_timeout_seconds"] == mod._SYNC_WAIT_TIMEOUT_SECONDS
    else:
        assert "sync_wait_timeout_seconds" not in cluster_kwargs
    # 主库没变, 配置里已有的 replicaof 会被原样带到新版本配置里
    assert "sync_masters" not in cluster_kwargs


def test_twemproxy_cache_old_master_upgrade_establishes_sync_itself(monkeypatch):
    _run_backend_flow(monkeypatch, ClusterType.TendisTwemproxyRedisInstance, ["1.1.1.1", "1.1.1.2"])

    cluster_kwargs = _find_acts("new slave:1.1.1.1 版本升级")[0]["kwargs"]["cluster"]
    assert cluster_kwargs["sync_masters"] == {"30000": "1.1.1.2:30000", "30001": "1.1.1.2:30001"}
    assert cluster_kwargs["discard_local_data_on_restart"] is True
    # 起来就是新主的从库, 数据由全量同步补回, 没有要 flush 的东西
    assert cluster_kwargs["flush_after_upgrade"] is False
    assert not _has_makesync_subflow(), "cache 不该再有独立的建立主从关系子流程"
    assert not any("删除slaveof配置" in name for name in _flatten_act_names())


def test_twemproxy_tendisssd_old_master_keeps_makesync(monkeypatch):
    _run_backend_flow(monkeypatch, ClusterType.TwemproxyTendisSSDInstance, ["1.1.1.1", "1.1.1.2"])

    cluster_kwargs = _find_acts("new slave:1.1.1.1 版本升级")[0]["kwargs"]["cluster"]
    assert "sync_masters" not in cluster_kwargs
    assert cluster_kwargs["flush_after_upgrade"] is True
    assert _has_makesync_subflow(), "TendisSSD 仍要靠建同步子流程重建从库"


def test_predixy_tendisplus_instance_old_master_upgrade_attaches_via_sync_masters(monkeypatch):
    _run_backend_flow(monkeypatch, ClusterType.TendisPredixyTendisplusInstance, ["1.1.1.1", "1.1.1.2"])

    cluster_kwargs = _find_acts("new slave:1.1.1.1 版本升级")[0]["kwargs"]["cluster"]
    assert cluster_kwargs["sync_masters"] == {"30000": "1.1.1.2:30000", "30001": "1.1.1.2:30001"}
    assert cluster_kwargs.get("discard_local_data_on_restart", False) is False
    assert cluster_kwargs["flush_after_upgrade"] is False
    assert cluster_kwargs["sync_wait_timeout_seconds"] == mod._SYNC_WAIT_TIMEOUT_SECONDS
    assert not _has_makesync_subflow(), "PredixyTendisplusInstance 由升级原子任务内部完成 cleanall+SLAVEOF 挂载"


def test_redis_cluster_protocol_master_upgrade_carries_expected_master(monkeypatch):
    # cluster failover 之后 old_master 已经是 new_master 的从库, 这里给出期望供拉起后校验
    _run_backend_flow(monkeypatch, ClusterType.TendisPredixyRedisCluster, ["1.1.1.1", "1.1.1.2"])

    cluster_kwargs = _find_acts("new slave:1.1.1.1 版本升级")[0]["kwargs"]["cluster"]
    assert cluster_kwargs["sync_masters"] == {"30000": "1.1.1.2:30000", "30001": "1.1.1.2:30001"}
    assert cluster_kwargs["discard_local_data_on_restart"] is True


def test_instance_pair_master_upgrade_establishes_sync_itself(monkeypatch):
    meta_by_id = {1: _cluster_meta(ClusterType.TendisRedisInstance)}
    _install_recorder_build_stubs(
        monkeypatch, meta_by_id, host_ports={"1.1.1.1": [30000, 30001], "1.1.1.2": [30000, 30001]}
    )
    flow = _construct_flow_without_precheck(monkeypatch)
    flow.instance_pair_buckets = {
        ("1.1.1.1", "1.1.1.2"): {"cluster_ids": [1], "target_version": TARGET_DB_VERSION_ID, "upgrade_master": True}
    }

    flow.version_update_flow()

    cluster_kwargs = _find_acts("new_slave(1.1.1.1)-版本升级至")[0]["kwargs"]["cluster"]
    assert cluster_kwargs["sync_masters"] == {"30000": "1.1.1.2:30000", "30001": "1.1.1.2:30001"}
    assert cluster_kwargs["discard_local_data_on_restart"] is True
    assert cluster_kwargs["flush_after_upgrade"] is False
    assert not _has_makesync_subflow()


@pytest.mark.parametrize(
    "cluster_type",
    [
        ClusterType.TendisTwemproxyTendisplusIns,
        ClusterType.TendisTendisplusInsance,
        ClusterType.TendisTendisSSDInstance,
    ],
)
def test_validate_backend_target_pair_rejects_unsupported_cluster_types(monkeypatch, cluster_type, db_versions):
    flow = _new_flow()
    flow.target_db_versions = {v.id: v for v in db_versions.values()}
    cluster = _FakeCluster(cluster_type=cluster_type)
    flow.cluster_cache[cluster.id] = _cluster_meta(cluster.cluster_type)
    monkeypatch.setattr(mod, "get_redis_version_by_ip", lambda *args, **kwargs: "tendisplus-2.7.5-rocksdb-v8.5.3")
    target_id = db_versions["tendisplus-2.7.6"].id

    # 不存在或未支持的架构, 无论升 master 还是仅升 slave 均直接拒绝
    with pytest.raises(Exception, match="暂不支持在线版本升级"):
        flow._validate_backend_target_pair(cluster, target_id, {"1.1.1.1", "1.1.1.2"})

    with pytest.raises(Exception, match="暂不支持在线版本升级"):
        flow._validate_backend_target_pair(cluster, target_id, {"1.1.1.2"})


def test_build_conf_redispatch_infos_picks_ports_of_each_cluster_on_the_host():
    cluster_one = _cluster_meta(ClusterType.TendisRedisInstance, cluster_id=1)
    cluster_two = _cluster_meta(ClusterType.TendisRedisInstance, cluster_id=2)
    # 主从版一台机器上的端口分属不同集群: 每个集群只拿自己在这台机器上的端口
    cluster_one["slave_ports"] = {"1.1.1.2": [30000]}
    cluster_two["slave_ports"] = {"1.1.1.2": [30001]}
    cluster_one["redis_databases"] = 2
    cluster_two["redis_databases"] = 4

    infos = mod._build_conf_redispatch_infos(
        [cluster_one, cluster_two], "1.1.1.2", "slave_ports", TARGET_MAJOR_VERSION
    )

    assert [info["ports"] for info in infos] == [[30000], [30001]]
    assert [info["immute_domain"] for info in infos] == ["cache-1.test.db", "cache-2.test.db"]
    assert [info["databases"] for info in infos] == [2, 4]
    # current_version 取集群当前版本, dbconfig 迁移在流程尾部, 此时还没变
    assert all(info["current_version"] == "Redis-5" for info in infos)
    assert all(info["target_version"] == TARGET_MAJOR_VERSION for info in infos)


def test_build_conf_redispatch_infos_skips_clusters_without_ports_on_the_host():
    cluster_meta = _cluster_meta(ClusterType.TendisTwemproxyRedisInstance)

    assert mod._build_conf_redispatch_infos([cluster_meta], "1.1.1.9", "slave_ports", TARGET_MAJOR_VERSION) == []


def test_slave_upgrade_act_carries_conf_redispatch_infos(monkeypatch):
    meta_by_id = {1: _cluster_meta(ClusterType.TendisRedisCluster)}
    _install_recorder_build_stubs(monkeypatch, meta_by_id)
    flow = _construct_flow_without_precheck(monkeypatch)
    flow.cluster_versions_ips["Backend"][1][TARGET_DB_VERSION_ID] = {"1.1.1.2"}

    flow.version_update_flow()

    acts = _find_acts("old_slave:1.1.1.2 版本升级")
    assert acts, "slave upgrade act not built"
    infos = acts[0]["kwargs"]["cluster"]["conf_redispatch_infos"]
    assert [info["ports"] for info in infos] == [[30000, 30001]]
    assert infos[0]["immute_domain"] == "cache-1.test.db"
    assert infos[0]["target_version"] == TARGET_MAJOR_VERSION
    assert acts[0]["kwargs"]["cluster"]["db_version"] == TARGET_MAJOR_VERSION
    assert acts[0]["kwargs"]["cluster"]["upgrade_target"] == TARGET.to_dict()


def test_backend_media_and_upgrade_acts_carry_upgrade_target(monkeypatch):
    _run_backend_flow(monkeypatch, ClusterType.TendisPredixyRedisCluster, ["1.1.1.1", "1.1.1.2"])

    assert _FakeResolver.series_calls == [TARGET]
    assert _FakeGetFileList.calls == [(TARGET_MAJOR_VERSION, TARGET)]
    upgrade_acts = _find_acts("版本升级")
    assert upgrade_acts
    for act in upgrade_acts:
        cluster_kwargs = act["kwargs"]["cluster"]
        assert cluster_kwargs["db_version"] == TARGET_MAJOR_VERSION
        assert cluster_kwargs["upgrade_target"] == TARGET.to_dict()
        assert "pkg_name_prefix" not in cluster_kwargs


def test_proxy_flow_passes_upgrade_target_to_atom_job(monkeypatch):
    _install_recorder_build_stubs(monkeypatch, {1: _cluster_meta(ClusterType.TendisPredixyRedisCluster)})
    flow = _construct_flow_without_precheck(monkeypatch)
    flow.cluster_versions_ips["Proxy"][1][TARGET_DB_VERSION_ID] = {"2.2.2.2"}

    flow.version_update_flow()

    assert _RecorderBuilder.proxy_atom_params[0]["upgrade_target"] == TARGET.to_dict()
    assert "target_version" not in _RecorderBuilder.proxy_atom_params[0]


_FAKE_TARGET_DB_VERSION = SimpleNamespace(id=TARGET_DB_VERSION_ID, name=TARGET_VERSION)


def test_precheck_rejects_unresolvable_target(monkeypatch):
    for name in (
        "_index_info_item",
        "_prefetch_cluster_cache",
        "_validate_backend_databases_consistent",
        "_validate_proxy_buckets",
        "_validate_backend_has_no_modules",
        "_validate_backend_buckets",
        "_validate_instance_pair_buckets",
    ):
        monkeypatch.setattr(RedisClusterVersionUpdateOnline, name, lambda self, *args, **kwargs: None)
    monkeypatch.setattr(mod, "async_multi_clusters_precheck", lambda cluster_ids: None)

    def reject(infos):
        raise RedisUpgradeTargetError("db_version_id mismatch")

    monkeypatch.setattr(mod, "resolve_ticket_upgrade_targets", reject)
    infos = [{"cluster_id": 1, "node_type": "Backend", "target_versions": [{"ip": "1.1.1.1", "db_version_id": 9}]}]

    with pytest.raises(Exception, match="目标版本解析失败: db_version_id mismatch"):
        RedisClusterVersionUpdateOnline(root_id="root-1", data=_ticket_data(infos))


def test_precheck_indexes_targets_after_version_write_back(monkeypatch):
    for name in (
        "_prefetch_cluster_cache",
        "_validate_backend_databases_consistent",
        "_validate_proxy_buckets",
        "_validate_backend_has_no_modules",
        "_validate_backend_buckets",
        "_validate_instance_pair_buckets",
    ):
        monkeypatch.setattr(RedisClusterVersionUpdateOnline, name, lambda self, *args, **kwargs: None)
    monkeypatch.setattr(mod, "async_multi_clusters_precheck", lambda cluster_ids: None)

    def write_back(infos):
        for info in infos:
            for entry in info["target_versions"]:
                entry["db_version_id"] = int(entry["db_version_id"])
                entry["version_name"] = TARGET_VERSION
        return {TARGET_DB_VERSION_ID: _FAKE_TARGET_DB_VERSION}

    monkeypatch.setattr(mod, "resolve_ticket_upgrade_targets", write_back)
    infos = [{"cluster_id": 1, "node_type": "Proxy", "target_versions": [{"ip": "2.2.2.2", "db_version_id": "42"}]}]

    flow = RedisClusterVersionUpdateOnline(root_id="root-1", data=_ticket_data(infos))

    assert flow.cluster_versions_ips["Proxy"][1] == {TARGET_DB_VERSION_ID: {"2.2.2.2"}}


def test_precheck_stores_resolved_targets(monkeypatch):
    for name in (
        "_index_info_item",
        "_prefetch_cluster_cache",
        "_validate_backend_databases_consistent",
        "_validate_proxy_buckets",
        "_validate_backend_has_no_modules",
        "_validate_backend_buckets",
        "_validate_instance_pair_buckets",
    ):
        monkeypatch.setattr(RedisClusterVersionUpdateOnline, name, lambda self, *args, **kwargs: None)
    monkeypatch.setattr(mod, "async_multi_clusters_precheck", lambda cluster_ids: None)
    monkeypatch.setattr(
        mod, "resolve_ticket_upgrade_targets", lambda infos: {TARGET_DB_VERSION_ID: _FAKE_TARGET_DB_VERSION}
    )

    flow = RedisClusterVersionUpdateOnline(root_id="root-1", data=_ticket_data([]))

    assert flow.target_db_versions == {TARGET_DB_VERSION_ID: _FAKE_TARGET_DB_VERSION}
    assert flow.upgrade_targets == {TARGET_DB_VERSION_ID: TARGET}


def test_instance_pair_upgrade_acts_carry_per_cluster_conf_redispatch_infos(monkeypatch):
    cluster_one = _cluster_meta(ClusterType.TendisRedisInstance, cluster_id=1)
    cluster_two = _cluster_meta(ClusterType.TendisRedisInstance, cluster_id=2)
    for cluster_meta, port in ((cluster_one, 30000), (cluster_two, 30001)):
        cluster_meta["master_ports"] = {"1.1.1.1": [port]}
        cluster_meta["slave_ports"] = {"1.1.1.2": [port]}
    meta_by_id = {1: cluster_one, 2: cluster_two}
    _install_recorder_build_stubs(
        monkeypatch, meta_by_id, host_ports={"1.1.1.1": [30000, 30001], "1.1.1.2": [30000, 30001]}
    )
    flow = _construct_flow_without_precheck(monkeypatch)
    flow.instance_pair_buckets = {
        ("1.1.1.1", "1.1.1.2"): {
            "cluster_ids": [1, 2],
            "target_version": TARGET_DB_VERSION_ID,
            "upgrade_master": True,
        }
    }

    flow.version_update_flow()

    slave_infos = _find_acts("old_slave:1.1.1.2 版本升级至")[0]["kwargs"]["cluster"]["conf_redispatch_infos"]
    master_infos = _find_acts("new_slave(1.1.1.1)-版本升级至")[0]["kwargs"]["cluster"]["conf_redispatch_infos"]
    # 一台机器上两个集群各自一份配置来源, 不能混成一份
    assert {info["immute_domain"]: info["ports"] for info in slave_infos} == {
        "cache-1.test.db": [30000],
        "cache-2.test.db": [30001],
    }
    assert {info["immute_domain"]: info["ports"] for info in master_infos} == {
        "cache-1.test.db": [30000],
        "cache-2.test.db": [30001],
    }
    assert _FakeGetFileList.calls == [(TARGET_MAJOR_VERSION, TARGET)]
    slave_cluster = _find_acts("old_slave:1.1.1.2 版本升级至")[0]["kwargs"]["cluster"]
    master_cluster = _find_acts("new_slave(1.1.1.1)-版本升级至")[0]["kwargs"]["cluster"]
    assert slave_cluster["upgrade_target"] == TARGET.to_dict()
    assert master_cluster["upgrade_target"] == TARGET.to_dict()
    assert slave_cluster["db_version"] == TARGET_MAJOR_VERSION
    assert master_cluster["db_version"] == TARGET_MAJOR_VERSION


def test_real_builder_smoke_validates_representative_proxy_and_backend_pipeline(monkeypatch):
    from backend.flow.engine.bamboo.scene.common import builder as common_builder
    from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
    from backend.tests.mock_data.components.engine_run_pipeline import EngineApiMock

    meta_by_id = {1: _cluster_meta(ClusterType.TendisPredixyRedisCluster)}

    def empty_sub_process(name):
        sub_builder = SubBuilder(root_id="root-1", data=_ticket_data())
        sub_builder.add_act(
            act_name="{} noop".format(name),
            act_component_code=mod.EmptyNodeComponent.code,
            kwargs={},
        )
        return sub_builder.build_sub_process(name)

    monkeypatch.setattr(RedisClusterVersionUpdateOnline, "precheck", _skip_precheck)
    monkeypatch.setattr(mod, "ClusterProxysUpgradeAtomJob", lambda *args, **kwargs: empty_sub_process("proxy-upgrade"))
    monkeypatch.setattr(
        mod,
        "GetFileList",
        lambda *args, **kwargs: SimpleNamespace(redis_cluster_version_update=lambda version, **kw: []),
    )
    monkeypatch.setattr(mod, "RedisUpgradePackageResolver", _FakeResolver)
    monkeypatch.setattr(
        mod,
        "async_get_multi_cluster_info_by_cluster_ids",
        lambda cluster_ids: {cid: meta_by_id[cid] for cid in cluster_ids},
    )
    monkeypatch.setattr(mod, "get_redis_version_by_ip", lambda *args, **kwargs: CURRENT_VERSION)
    monkeypatch.setattr(mod, "get_proxy_version_by_ip", lambda *args, **kwargs: "predixy-1.3.0")
    monkeypatch.setattr(common_builder.FlowTree.objects, "create", lambda **kwargs: None)
    monkeypatch.setattr(common_builder.api, "run_pipeline", EngineApiMock.run_pipeline)
    EngineApiMock.was_called = False
    EngineApiMock.last_result = None
    EngineApiMock.last_exception = None

    flow = RedisClusterVersionUpdateOnline(root_id="root-1", data=_ticket_data())
    flow.cluster_versions_ips["Proxy"][1][OTHER_DB_VERSION_ID] = {"2.2.2.2"}
    flow.cluster_versions_ips["Backend"][1][TARGET_DB_VERSION_ID] = {"1.1.1.2"}

    flow.version_update_flow()

    assert EngineApiMock.was_called is True
    assert EngineApiMock.last_result.result is True, EngineApiMock.last_result.message


def _flow_for_databases_precheck(cluster_type=ClusterType.TendisRedisInstance, redis_databases=2):
    flow = _new_flow()
    cluster = _FakeCluster(cluster_type=cluster_type)
    flow._cluster_objs[cluster.id] = cluster
    flow.cluster_versions_ips[RedisVerUpdateNodeType.Backend.value][cluster.id][TARGET_DB_VERSION_ID].add("1.1.1.2")
    meta = _cluster_meta(cluster.cluster_type)
    meta["redis_databases"] = redis_databases
    flow.cluster_cache[cluster.id] = meta
    return flow, cluster


def test_validate_backend_databases_consistent_ok(monkeypatch):
    flow, _cluster = _flow_for_databases_precheck()
    monkeypatch.setattr(mod, "query_cluster_dbconf_map", lambda **kwargs: {"databases": "2"})
    flow._validate_backend_databases_consistent()


def test_validate_backend_databases_mismatch_fails(monkeypatch):
    flow, _cluster = _flow_for_databases_precheck(redis_databases=16)
    monkeypatch.setattr(mod, "query_cluster_dbconf_map", lambda **kwargs: {"databases": "2"})
    with pytest.raises(Exception, match="databases 不一致"):
        flow._validate_backend_databases_consistent()


def test_validate_backend_databases_placeholder_skips_on_redis_instance(monkeypatch):
    """主从版 dbconfig 若仍是 plat 占位, 不能 int(), 跟磁盘/DRS 走."""
    flow, _cluster = _flow_for_databases_precheck()
    monkeypatch.setattr(mod, "query_cluster_dbconf_map", lambda **kwargs: {"databases": "{{databases}}"})
    flow._validate_backend_databases_consistent()


def test_validate_backend_databases_missing_dbconfig_key_skips(monkeypatch):
    flow, _cluster = _flow_for_databases_precheck()
    monkeypatch.setattr(mod, "query_cluster_dbconf_map", lambda **kwargs: {"maxmemory": "0"})
    flow._validate_backend_databases_consistent()


def test_validate_backend_databases_skips_non_redis_instance(monkeypatch):
    """Twemproxy / Predixy 不比对 databases, 即使 CLUSTER 写成整数也不拦."""
    flow, _cluster = _flow_for_databases_precheck(
        cluster_type=ClusterType.TendisTwemproxyRedisInstance, redis_databases=16
    )

    def _should_not_query(**kwargs):
        raise AssertionError("non-RedisInstance should not query databases")

    monkeypatch.setattr(mod, "query_cluster_dbconf_map", _should_not_query)
    flow._validate_backend_databases_consistent()


def test_validate_backend_databases_skips_tendisplus(monkeypatch):
    flow, _cluster = _flow_for_databases_precheck(cluster_type=ClusterType.TendisPredixyTendisplusCluster)

    def _should_not_query(**kwargs):
        raise AssertionError("tendisplus should not query databases")

    monkeypatch.setattr(mod, "query_cluster_dbconf_map", _should_not_query)
    flow._validate_backend_databases_consistent()
