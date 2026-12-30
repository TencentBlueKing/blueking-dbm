# -*- coding: utf-8 -*-
from types import SimpleNamespace

import pytest

from backend.components import DBConfigApi, DRSApi
from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType, InstanceRole, InstanceStatus
from backend.db_meta.enums.comm import RedisVerUpdateNodeType
from backend.db_package.models import Package
from backend.db_package.models.db_version import DBVersion
from backend.flow.consts import MediumEnum
from backend.flow.engine.bamboo.scene.redis import redis_cluster_version_update_online as mod
from backend.flow.engine.bamboo.scene.redis.redis_cluster_version_update_online import RedisClusterVersionUpdateOnline
from backend.flow.engine.bamboo.scene.redis.redis_version_update import (
    ClusterMeta,
    PairPlan,
    PrecheckSpec,
    PrecheckTargetSpec,
    UpgradePlan,
    build_upgrade_plan,
)
from backend.flow.engine.bamboo.scene.redis.redis_version_update import cluster_builder as cluster_builder_mod
from backend.flow.engine.bamboo.scene.redis.redis_version_update import common as common_mod
from backend.flow.engine.bamboo.scene.redis.redis_version_update import flow as flow_mod
from backend.flow.engine.bamboo.scene.redis.redis_version_update import instance_builder as instance_builder_mod
from backend.flow.engine.bamboo.scene.redis.redis_version_update import planner as planner_mod
from backend.flow.engine.bamboo.scene.redis.redis_version_update import proxy_builder as proxy_builder_mod
from backend.flow.plugins.components.collections.redis.get_redis_payload import GetRedisActPayloadComponent
from backend.flow.plugins.components.collections.redis.redis_config import RedisConfigComponent
from backend.flow.plugins.components.collections.redis.redis_db_meta import RedisDBMetaComponent
from backend.flow.plugins.components.collections.redis.redis_update_version import RedisUpdateVersionComponent
from backend.flow.plugins.components.collections.redis.redis_version_update_precheck import (
    RedisVersionUpdatePrecheckComponent,
)
from backend.flow.utils.redis import redis_proxy_util as proxy_util_mod
from backend.flow.utils.redis.redis_act_playload import RedisActPayload
from backend.flow.utils.redis.redis_package_resolver import RedisUpgradeTarget, RedisUpgradeTargetError
from backend.flow.utils.redis.redis_proxy_util import PayloadHandler
from backend.tests.mock_data.db_package.v2 import create_redis_package

CT, IR, IS = ClusterType, InstanceRole, InstanceStatus
TARGET_VERSION = "redis-6.2.14"
TARGET_DB_VERSION_ID = 42
OTHER_DB_VERSION_ID = 43
TARGET = RedisUpgradeTarget(TARGET_DB_VERSION_ID, TARGET_VERSION)
TARGET_MAJOR_VERSION = "Redis-6"
UNKNOWN_CLUSTER_IP = "not-in-cluster-ip"

FORBIDDEN_PASSWORD_KEYS = {"password", "redis_password", "redis_proxy_password", "redis_proxy_admin_password"}
FORBIDDEN_INIT_TOPOLOGY_KEYS = {
    "master_ports",
    "slave_ports",
    "master_ip_to_slave_ip",
    "master_ins_to_slave_ins",
    "master_slave_ins_pairs",
    "redis_databases",
}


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
    """version_name -> DBVersion, 预检校验用的真实版本管理V2版本."""
    Package.objects.filter(db_type=DBType.Redis.value).delete()
    specs = [
        ("redis-6.2.14", MediumEnum.Redis.value, "Redis-6", "6.2.14.0.0.0"),
        ("redis-7.2.4", MediumEnum.Redis.value, "Redis-7", "7.2.4.0.0.0"),
        ("valkey-8.0.1", MediumEnum.Redis.value, "Valkey-8", "8.0.1.0.0.0"),
        ("tendisplus-2.7.6", MediumEnum.TendisPlus.value, "Tendisplus-2.7", "2.7.6.0.0.0"),
        ("tendisssd-1.2.15", MediumEnum.TendisSsd.value, "TendisSSD-1.2", "1.2.15.0.0.0"),
        ("predixy-1.4.3", MediumEnum.Predixy.value, "Predixy-latest", "1.4.3.0.0.0"),
        ("twemproxy-0.4.1-v36", MediumEnum.Twemproxy.value, "Twemproxy-latest", "0.4.1.36.0.0"),
    ]
    out = {}
    for name, pt, s, fv in specs:
        pkg = create_redis_package(
            f"{name}.tar.gz", pkg_type=pt, series=s, full_version=fv, phase="release", version_name=name
        )
        out[name] = DBVersion.objects.select_related("version_series__distribution").get(pk=pkg.db_version_id)
    return out


class _AnyVersionTargets(dict):
    def __contains__(self, _k):
        return True

    def __missing__(self, k):
        return RedisUpgradeTarget(k, TARGET_VERSION)


class _FakeGetFileList:
    init_count, backend_calls, proxy_calls = 0, [], []

    def __init__(self, *args, **kwargs):
        _FakeGetFileList.init_count += 1

    def redis_cluster_version_update(self, version, upgrade_target=None):
        _FakeGetFileList.backend_calls.append((version, upgrade_target))
        return [f"bkrepo/{version}/{upgrade_target.version_name if upgrade_target else 'default'}"]

    def redis_cluster_apply_proxy(self, cluster_type, upgrade_target=None):
        _FakeGetFileList.proxy_calls.append((cluster_type, upgrade_target))
        return [f"bkrepo/proxy/{cluster_type}/{upgrade_target.version_name if upgrade_target else 'default'}"]


class _FakeResolver:
    series_calls = []

    @staticmethod
    def series_name(target):
        _FakeResolver.series_calls.append(target)
        return TARGET_MAJOR_VERSION


class _RecorderBuilder:
    created, proxy_atom_params, makesync_calls = [], [], []

    def __init__(self, *args, **kwargs):
        self.acts, self.parallel_acts, self.sub_pipelines, self.parallel_sub_pipelines, self.events = (
            [],
            [],
            [],
            [],
            [],
        )
        self.sub_name, self.ran, self.run_pipeline_kwargs = None, False, {}
        _RecorderBuilder.created.append(self)

    def add_act(self, act_name, act_component_code, kwargs, **extra):
        self.acts.append({"act_name": act_name, "act_component_code": act_component_code, "kwargs": kwargs, **extra})
        self.events.append(("act", act_component_code, act_name))

    def add_parallel_acts(self, acts_list=None, **kwargs):
        items = list(acts_list or kwargs.get("acts_list") or [])
        self.parallel_acts.append(items)
        self.events.append(("parallel_acts", len(items)))

    def add_sub_pipeline(self, sub_builder):
        self.sub_pipelines.append(sub_builder)
        self.events.append(("sub_pipeline", sub_builder.get("sub_name") if isinstance(sub_builder, dict) else ""))

    def add_parallel_sub_pipeline(self, sub_flow_list=None, **kwargs):
        items = list(sub_flow_list or kwargs.get("sub_flow_list") or [])
        self.parallel_sub_pipelines.append(items)
        self.events.append(("parallel_sub_pipeline", len(items)))

    def build_sub_process(self, sub_name):
        self.sub_name = sub_name
        return {"sub_name": sub_name, "builder": self}

    def run_pipeline(self, *args, **kwargs):
        self.ran = True
        self.run_pipeline_kwargs = kwargs


def _ticket_data(infos=None):
    return {
        "uid": 1,
        "bk_biz_id": 100,
        "created_by": "tester",
        "ticket_type": "REDIS_VERSION_UPDATE_ONLINE",
        "infos": infos or [],
    }


def _tv(ips, vid):
    return [{"ip": ip, "db_version_id": vid} for ip in ips]


def _info_item(node_type=RedisVerUpdateNodeType.Backend.value, cluster_id=1, target_versions=None):
    tv = _tv(("1.1.1.2",), TARGET_DB_VERSION_ID) if target_versions is None else target_versions
    return {"cluster_id": cluster_id, "node_type": node_type, "target_versions": tv}


def _cluster_meta(
    cluster_type,
    cluster_id=1,
    master_ip="1.1.1.1",
    slave_ip="1.1.1.2",
    ports=(30000, 30001),
    major_version="Redis-5",
    proxy_ips=("2.2.2.2", "2.2.2.3"),
    proxy_port=50000,
    server_shards=None,
):
    ct = cluster_type.value if hasattr(cluster_type, "value") else str(cluster_type)
    plist, is_ins = list(ports), ct == CT.TendisRedisInstance.value
    pairs = tuple({"master": {"ip": master_ip, "port": p}, "slave": {"ip": slave_ip, "port": p}} for p in plist)
    return ClusterMeta(
        cluster_id=cluster_id,
        bk_biz_id=100,
        bk_cloud_id=0,
        cluster_name=f"cluster-{cluster_id}",
        immute_domain=f"cache-{cluster_id}.test.db",
        cluster_type=ct,
        major_version=major_version,
        proxy_port=0 if is_ins else proxy_port,
        proxy_ips=() if is_ins else tuple(proxy_ips),
        master_ports={master_ip: plist},
        slave_ports={slave_ip: list(plist)},
        master_ip_to_slave_ip={master_ip: slave_ip},
        master_ins_to_slave_ins={f"{master_ip}:{p}": f"{slave_ip}:{p}" for p in plist},
        master_slave_ins_pairs=pairs,
        server_shards=server_shards or {},
    )


def _pair_plan(
    cluster_ids=(1,), *, upgrade_master=True, master_ip="1.1.1.1", slave_ip="1.1.1.2", ports=(30000, 30001)
):
    return PairPlan(
        master_ip=master_ip,
        slave_ip=slave_ip,
        cluster_ids=tuple(cluster_ids),
        target_version_id=TARGET_DB_VERSION_ID,
        upgrade_target=TARGET,
        upgrade_master=upgrade_master,
        master_ports_union=tuple(ports),
        slave_ports_union=tuple(ports),
    )


def _fake_orm_cluster(
    cluster_id=1,
    cluster_type=CT.TendisPredixyRedisCluster.value,
    master_ip="1.1.1.1",
    slave_ip="1.1.1.2",
    ports=(30000, 30001),
    proxy_ips=("2.2.2.2", "2.2.2.3"),
    proxy_port=50000,
    major_version="Redis-5",
    proxy_status=IS.RUNNING,
    storage_status=IS.RUNNING,
    has_slave=True,
):
    ct = cluster_type.value if hasattr(cluster_type, "value") else str(cluster_type)
    proxies = (
        []
        if ct == CT.TendisRedisInstance.value
        else [
            SimpleNamespace(
                id=cluster_id * 1000 + i,
                machine=SimpleNamespace(ip=ip),
                port=proxy_port,
                admin_port=proxy_port + 1000,
                status=proxy_status,
                ip_port=f"{ip}:{proxy_port}",
            )
            for i, ip in enumerate(proxy_ips, start=1)
        ]
    )
    storages, tuples = [], []
    for i, port in enumerate(ports, start=1):
        m_id, s_id = cluster_id * 10000 + i * 2 - 1, cluster_id * 10000 + i * 2
        m = SimpleNamespace(
            id=m_id,
            machine=SimpleNamespace(ip=master_ip),
            port=port,
            status=storage_status,
            instance_role=IR.REDIS_MASTER.value,
            ip_port=f"{master_ip}:{port}",
        )
        storages.append(m)
        if has_slave:
            s = SimpleNamespace(
                id=s_id,
                machine=SimpleNamespace(ip=slave_ip),
                port=port,
                status=storage_status,
                instance_role=IR.REDIS_SLAVE.value,
                ip_port=f"{slave_ip}:{port}",
            )
            storages.append(s)
            tuples.append(SimpleNamespace(ejector_id=m_id, receiver=s))
    cluster = SimpleNamespace(
        id=cluster_id,
        bk_biz_id=100,
        bk_cloud_id=0,
        name=f"cluster-{cluster_id}",
        immute_domain=f"cache-{cluster_id}.test.db",
        cluster_type=ct,
        major_version=major_version,
        proxyinstance_set=SimpleNamespace(all=lambda: list(proxies)),
        storageinstance_set=SimpleNamespace(all=lambda: list(storages)),
    )
    return cluster, tuples


def _stub_planner_orm(monkeypatch, clusters, tuples=(), modules=(), host_storage_rows=None, ssd_dtl_rows=()):
    by_id = {c.id: c for c in clusters}
    rows = (
        [(s.machine.ip, s.port, s.instance_role, c.id) for c in clusters for s in c.storageinstance_set.all()]
        if host_storage_rows is None
        else host_storage_rows
    )

    def _make_filter(method, items, key, getter):
        return lambda **kw: SimpleNamespace(
            **{method: lambda *a, **k: [x for x in items if getter(x) in set(kw.get(key, ()))]}
        )

    pm = planner_mod
    monkeypatch.setattr(
        pm.Cluster.objects,
        "filter",
        lambda **kw: SimpleNamespace(
            prefetch_related=lambda *a, **k: [by_id[i] for i in kw.get("id__in", ()) if i in by_id]
        ),
    )
    for model_cls, method, items, key, getter in (
        (pm.StorageInstanceTuple, "select_related", tuples, "ejector_id__in", lambda t: t.ejector_id),
        (pm.ClusterRedisModuleAssociate, "values", modules, "cluster_id__in", lambda m: m["cluster_id"]),
        (pm.StorageInstance, "values_list", rows, "machine__ip__in", lambda r: r[0]),
        (pm.NosqlStorageSetDtl, "select_related", ssd_dtl_rows, "cluster_id__in", lambda r: r.cluster_id),
    ):
        monkeypatch.setattr(model_cls.objects, "filter", _make_filter(method, items, key, getter))


def _forbid_all_remote_rpcs(monkeypatch):
    def _boom(*args, **kwargs):
        raise AssertionError(
            f"Remote RPC or build-time DRS/DBConfig/password call forbidden: args={args} kwargs={kwargs}"
        )

    for obj, attrs in (
        (DRSApi, ("redis_rpc", "twemproxy_rpc")),
        (DBConfigApi, ("query_conf_item",)),
        (
            PayloadHandler,
            ("redis_get_cluster_password", "redis_batch_get_cluster_passwords", "redis_get_password_by_cluster_id"),
        ),
        (
            proxy_util_mod,
            (
                "get_cluster_info_by_ip",
                "get_cluster_info_by_cluster_id",
                "get_proxy_version_by_ip",
                "get_redis_version_by_ip",
                "get_cache_backup_mode",
                "get_twemproxy_cluster_server_shards",
            ),
        ),
    ):
        for attr in attrs:
            monkeypatch.setattr(obj, attr, _boom)


def _install_recorder_build_stubs(monkeypatch, *, stub_proxy_atom=True):
    _RecorderBuilder.created, _RecorderBuilder.proxy_atom_params, _RecorderBuilder.makesync_calls = [], [], []
    _FakeGetFileList.init_count, _FakeGetFileList.backend_calls, _FakeGetFileList.proxy_calls = 0, [], []
    _FakeResolver.series_calls = []

    def _fake_proxy(_r, _d, _kw, param):
        _RecorderBuilder.proxy_atom_params.append(param)
        return {"atom": "proxy"}

    def _fake_sync(*_a, **kw):
        _RecorderBuilder.makesync_calls.append(kw)
        return {"atom": "sync"}

    patches = [
        (flow_mod, "Builder", _RecorderBuilder),
        (common_mod, "SubBuilder", _RecorderBuilder),
        (common_mod, "GetFileList", _FakeGetFileList),
        (proxy_builder_mod, "SubBuilder", _RecorderBuilder),
        (cluster_builder_mod, "SubBuilder", _RecorderBuilder),
        (cluster_builder_mod, "RedisMakeSyncAtomJob", _fake_sync),
        (cluster_builder_mod, "RedisUpgradePackageResolver", _FakeResolver),
        (instance_builder_mod, "SubBuilder", _RecorderBuilder),
        (instance_builder_mod, "RedisUpgradePackageResolver", _FakeResolver),
    ]
    if stub_proxy_atom:
        patches.append((proxy_builder_mod, "ClusterProxysUpgradeAtomJob", _fake_proxy))
    for target, attr, val in patches:
        monkeypatch.setattr(target, attr, val)


def _build_plan_direct(
    *, clusters, proxy_targets=None, backend_cluster_targets=None, instance_pairs=None, upgrade_targets=None
):
    pt, bt, ip_map = proxy_targets or {}, backend_cluster_targets or {}, instance_pairs or {}
    all_cids = list(dict.fromkeys([*pt, *bt, *(cid for p in ip_map.values() for cid in p.cluster_ids)]))
    proxy_specs = tuple(
        PrecheckTargetSpec(cid, vid, tuple(sorted(ips))) for cid, vm in pt.items() for vid, ips in vm.items()
    )
    storage_specs = [
        PrecheckTargetSpec(cid, vid, tuple(sorted(ips))) for cid, vm in bt.items() for vid, ips in vm.items()
    ]
    db_check_cids = []
    for p in ip_map.values():
        tips = (p.master_ip, p.slave_ip) if p.upgrade_master else (p.slave_ip,)
        for cid in p.cluster_ids:
            storage_specs.append(PrecheckTargetSpec(cid, p.target_version_id, tips))
            db_check_cids.append(cid)
    return UpgradePlan(
        clusters=clusters,
        target_db_versions={},
        upgrade_targets=_AnyVersionTargets() if upgrade_targets is None else upgrade_targets,
        proxy_targets={cid: {vid: tuple(sorted(ips)) for vid, ips in vm.items()} for cid, vm in pt.items()},
        backend_cluster_targets={cid: {vid: tuple(sorted(ips)) for vid, ips in vm.items()} for cid, vm in bt.items()},
        instance_pairs=ip_map,
        precheck_spec=PrecheckSpec(tuple(all_cids), proxy_specs, tuple(storage_specs), tuple(db_check_cids)),
    )


def _run_plan(monkeypatch, plan, data=None):
    monkeypatch.setattr(RedisClusterVersionUpdateOnline, "precheck", lambda self: setattr(self, "plan", plan))
    flow = RedisClusterVersionUpdateOnline(root_id="root-1", data=data or _ticket_data())
    flow.version_update_flow()
    return flow


def _all_acts():
    return [act for b in _RecorderBuilder.created for act in [*b.acts, *(a for acts in b.parallel_acts for a in acts)]]


def _flatten_act_names():
    return [act["act_name"] for act in _all_acts()]


def _find_acts(substr):
    return [act for act in _all_acts() if substr in act["act_name"]]


def _has_makesync_subflow():
    return any({"atom": "sync"} in sfs for b in _RecorderBuilder.created for sfs in b.parallel_sub_pipelines)


def _collect_dict_keys(obj, found=None):
    found = set() if found is None else found
    if isinstance(obj, dict):
        for k, v in obj.items():
            found.add(k)
            _collect_dict_keys(v, found)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _collect_dict_keys(item, found)
    return found


def _run_backend_flow(monkeypatch, cluster_type, ips, *, server_shards=None):
    _install_recorder_build_stubs(monkeypatch)
    _forbid_all_remote_rpcs(monkeypatch)
    meta = _cluster_meta(cluster_type, server_shards=server_shards)
    plan = _build_plan_direct(
        clusters={1: meta}, backend_cluster_targets={1: {TARGET_DB_VERSION_ID: tuple(sorted(ips))}}
    )
    return _run_plan(monkeypatch, plan)


# ---------------------------------------------------------------------------
# 1. Input parsing & build-time static planner validation (zero remote RPCs)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("info_item", "expected"),
    [({"cluster_id": 1}, [1]), ({"cluster_ids": [1, 2], "cluster_id": 3}, [1, 2])],
)
def test_get_cluster_ids_from_info_item_accepts_single_and_multi_cluster_inputs(info_item, expected):
    assert RedisClusterVersionUpdateOnline.get_cluster_ids_from_info_item(info_item) == expected


_R6, _R7 = "redis-6.2.14", "redis-7.2.4"
_UNAVAIL = IS.UNAVAILABLE
_INS = CT.TendisRedisInstance


@pytest.mark.parametrize(
    ("case", "ckw", "mod_names", "node_type", "targets", "err_match"),
    [
        ("unknown_node_type", None, (), "Unknown", [("1.1.1.2", _R6)], "未知的结点类型"),
        ("empty_target_versions", None, (), "Backend", [], "目标版本为空"),
        ("missing_cluster", "missing", (), "Backend", [("1.1.1.2", _R6)], "redis集群 99 不存在"),
        (
            "bad_proxy",
            {"cluster_id": 99, "proxy_status": _UNAVAIL},
            (),
            "Backend",
            [("1.1.1.2", _R6)],
            "状态非 running 的 proxy",
        ),
        (
            "bad_redis",
            {"cluster_id": 99, "storage_status": _UNAVAIL},
            (),
            "Backend",
            [("1.1.1.2", _R6)],
            "状态非 running 的 redis",
        ),
        ("missing_slave", {"cluster_id": 99, "has_slave": False}, (), "Backend", [("1.1.1.2", _R6)], "没有 slave"),
        ("unresolvable_target", {}, (), "Backend", [("1.1.1.2", 9)], "目标版本解析失败: db_version_id mismatch"),
        ("wrong_proxy_pkg", {}, (), "Proxy", [("2.2.2.2", "twemproxy-0.4.1-v36")], "不是 predixy 介质版本"),
        ("storage_pkg_on_proxy", {}, (), "Proxy", [("2.2.2.2", _R6)], "目标版本解析失败"),
        ("multi_ver_cluster", {}, (), "Backend", [("1.1.1.1", _R6), ("1.1.1.2", _R7)], "不允许在同一单据中升级到多个目标版本"),
        ("multi_ver_ins", {"cluster_type": _INS}, (), "Backend", [("1.1.1.1", _R6), ("1.1.1.2", _R7)], "多个目标版本"),
        ("cluster_modules", {}, ("redisbloom",), "Backend", [("1.1.1.2", _R6)], "已安装 redis module"),
        ("ins_modules", {"cluster_type": _INS}, ("rediscell",), "Backend", [("1.1.1.2", _R6)], "已安装 redis module"),
        ("backend_wrong_pkg", {}, (), "Backend", [("1.1.1.2", "tendisplus-2.7.6")], "不是 redis 介质版本"),
        ("backend_unknown_ip", {}, (), "Backend", [(UNKNOWN_CLUSTER_IP, _R6)], "既不是master也不是slave"),
        ("backend_master_only", {}, (), "Backend", [("1.1.1.1", _R6)], "必须同时将对应 Slave"),
    ],
)
def test_planner_rejects_invalid_single_cluster_requests(
    monkeypatch, db_versions, case, ckw, mod_names, node_type, targets, err_match
):
    _forbid_all_remote_rpcs(monkeypatch)
    cid = 99 if ckw == "missing" else (ckw.get("cluster_id", 1) if isinstance(ckw, dict) else 1)
    modules = ({"cluster_id": cid, "module_names": list(mod_names)},) if mod_names else ()
    if ckw == "missing":
        _stub_planner_orm(monkeypatch, clusters=[])
    elif isinstance(ckw, dict):
        c, t = _fake_orm_cluster(**ckw)
        _stub_planner_orm(monkeypatch, clusters=[c], tuples=t, modules=modules)
    if case == "unresolvable_target":
        monkeypatch.setattr(
            planner_mod,
            "resolve_ticket_upgrade_targets",
            lambda _infos: (_ for _ in ()).throw(RedisUpgradeTargetError("db_version_id mismatch")),
        )

    tv = [{"ip": ip, "db_version_id": db_versions[v].id if isinstance(v, str) else v} for ip, v in targets]
    data = _ticket_data([_info_item(node_type=node_type, cluster_id=cid, target_versions=tv)])
    with pytest.raises(Exception, match=err_match):
        if case == "unresolvable_target":
            RedisClusterVersionUpdateOnline(root_id="root-1", data=data)
        else:
            build_upgrade_plan(data)


@pytest.mark.parametrize(
    "cluster_type", [CT.TendisTwemproxyTendisplusIns, CT.TendisTendisplusInsance, CT.TendisTendisSSDInstance]
)
def test_planner_rejects_unsupported_backend_cluster_types(monkeypatch, cluster_type, db_versions):
    _forbid_all_remote_rpcs(monkeypatch)
    c, t = _fake_orm_cluster(cluster_id=1, cluster_type=cluster_type.value)
    _stub_planner_orm(monkeypatch, clusters=[c], tuples=t)
    tid = db_versions["tendisplus-2.7.6"].id
    for ips in (("1.1.1.1", "1.1.1.2"), ("1.1.1.2",)):
        with pytest.raises(Exception, match="暂不支持在线版本升级"):
            build_upgrade_plan(_ticket_data([_info_item(target_versions=_tv(ips, tid))]))


def test_planner_accepts_valid_targets_indexes_proxy_allows_empty_modules_and_valkey(monkeypatch, db_versions):
    _forbid_all_remote_rpcs(monkeypatch)
    c, t = _fake_orm_cluster(cluster_id=1, cluster_type=CT.TendisPredixyRedisCluster.value)
    _stub_planner_orm(monkeypatch, clusters=[c], tuples=t, modules=[{"cluster_id": 1, "module_names": []}])

    predixy_ver = db_versions["predixy-1.4.3"]
    proxy_info = {"cluster_id": 1, "node_type": "Proxy", "target_versions": _tv(("2.2.2.2",), str(predixy_ver.id))}
    flow = RedisClusterVersionUpdateOnline(root_id="root-1", data=_ticket_data([proxy_info]))
    assert flow.target_db_versions == {predixy_ver.id: predixy_ver}
    assert flow.upgrade_targets == {predixy_ver.id: RedisUpgradeTarget(predixy_ver.id, "predixy-1.4.3")}
    assert flow.plan.proxy_targets[1] == {predixy_ver.id: ("2.2.2.2",)}

    valkey_id = db_versions["valkey-8.0.1"].id
    plan = build_upgrade_plan(_ticket_data([_info_item(target_versions=_tv(("1.1.1.1", "1.1.1.2"), valkey_id))]))
    assert plan.backend_cluster_targets[1] == {valkey_id: ("1.1.1.1", "1.1.1.2")}
    assert plan.precheck_spec.databases_check_cluster_ids == ()


def test_planner_instance_pair_rules_and_host_port_completeness(monkeypatch, db_versions):
    _forbid_all_remote_rpcs(monkeypatch)
    tid, tid2, tp_id = (
        db_versions["redis-6.2.14"].id,
        db_versions["redis-7.2.4"].id,
        db_versions["tendisplus-2.7.6"].id,
    )
    c1, t1 = _fake_orm_cluster(1, CT.TendisRedisInstance, ports=(30000,))
    c2, t2 = _fake_orm_cluster(2, CT.TendisRedisInstance, ports=(30001,))
    c3, t3 = _fake_orm_cluster(3, CT.TendisRedisInstance, master_ip="1.1.1.1", slave_ip="1.1.1.3", ports=(30002,))
    both, slave_only = _tv(("1.1.1.1", "1.1.1.2"), tid), _tv(("1.1.1.2",), tid)
    orphan_rows = [
        ("1.1.1.1", 30000, IR.REDIS_MASTER.value, 1),
        ("1.1.1.1", 30001, IR.REDIS_MASTER.value, 2),
        ("1.1.1.1", 30099, IR.REDIS_MASTER.value, None),
        ("1.1.1.2", 30000, IR.REDIS_SLAVE.value, 1),
        ("1.1.1.2", 30001, IR.REDIS_SLAVE.value, 2),
    ]

    def _i(cid, tv):
        return _info_item(cluster_id=cid, target_versions=tv)

    rejection_cases = [
        ([c1], t1, None, [_i(1, _tv(("1.1.1.2", UNKNOWN_CLUSTER_IP), tid))], "不属于该集群的主从对"),
        ([c1], t1, None, [_i(1, _tv(("1.1.1.1",), tid))], "必须包含 slave_ip"),
        ([c1], t1, None, [_i(1, _tv(("1.1.1.2",), tp_id))], "不是 redis 介质版本"),
        ([c1, c3], t1 + t3, None, [_i(1, slave_only), _i(3, _tv(("1.1.1.3",), tid))], "存在多种主从配对"),
        ([c1, c2], t1 + t2, None, [_i(1, slave_only), _i(2, _tv(("1.1.1.2",), tid2))], "目标版本不一致"),
        ([c1, c2], t1 + t2, None, [_i(1, slave_only)], "未加入本次升级"),
        ([c1, c2], t1 + t2, None, [_i(1, both), _i(2, slave_only)], "升级范围不一致"),
        ([c1, c2], t1 + t2, orphan_rows, [_i(1, both), _i(2, both)], "master_ip 1.1.1.1 上实际端口.*不一致"),
    ]
    for clusters, tuples, host_rows, infos, err_match in rejection_cases:
        _stub_planner_orm(monkeypatch, clusters=clusters, tuples=tuples, host_storage_rows=host_rows)
        with pytest.raises(Exception, match=err_match):
            build_upgrade_plan(_ticket_data(infos))

    _stub_planner_orm(monkeypatch, clusters=[c1, c2], tuples=t1 + t2)
    pair_infos = [_info_item(cluster_id=1, target_versions=both), _info_item(cluster_id=2, target_versions=both)]
    plan = build_upgrade_plan(_ticket_data(pair_infos))
    pair = plan.instance_pairs[("1.1.1.1", "1.1.1.2")]
    assert (pair.cluster_ids, pair.target_version_id, pair.upgrade_master) == ((1, 2), tid, True)
    assert pair.master_ports_union == (30000, 30001) and pair.slave_ports_union == (30000, 30001)
    assert plan.precheck_spec.databases_check_cluster_ids == (1, 2)


# ---------------------------------------------------------------------------
# 2. Architecture & sub-flow DAG invariants
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cluster_type",
    [
        CT.TendisPredixyRedisCluster,
        CT.TendisPredixyTendisplusCluster,
        CT.TendisTwemproxyRedisInstance,
        CT.TwemproxyTendisSSDInstance,
        CT.TendisTwemproxyTendisplusIns,
        CT.TendisPredixyTendisplusInstance,
    ],
)
def test_proxy_upgrade_flow_builds_for_proxy_supported_cluster_types(monkeypatch, cluster_type):
    _install_recorder_build_stubs(monkeypatch)
    _forbid_all_remote_rpcs(monkeypatch)
    meta = _cluster_meta(cluster_type)
    plan = _build_plan_direct(clusters={1: meta}, proxy_targets={1: {TARGET_DB_VERSION_ID: ("2.2.2.2", "2.2.2.3")}})
    _run_plan(monkeypatch, plan)

    root_builder = _RecorderBuilder.created[0]
    assert root_builder.ran is True and root_builder.parallel_sub_pipelines
    names = _flatten_act_names()
    assert any("update_proxy" in n for n in names) and not any("自动提交Redis备份单据" in n for n in names)

    param = _RecorderBuilder.proxy_atom_params[0]
    assert param["upgrade_target"] == TARGET.to_dict() and "target_version" not in param
    assert param["cluster_info"] == meta.to_proxy_atom_cluster_info() and param["file_list"]
    shield, unshield = param["alarm_shield"], param["disable_alarm_shield"]
    assert shield["act_name"].startswith("屏蔽集群告警-") and unshield["act_name"].startswith("解除集群告警屏蔽-")
    dims = {item["name"]: item["values"] for item in shield["kwargs"]["dimensions"]}
    assert set(dims["bk_target_ip"]) == {"2.2.2.2", "2.2.2.3"} and dims["cluster_domain"] == ["cache-1.test.db"]


@pytest.mark.parametrize(
    "cluster_type", [CT.RedisCluster, CT.TendisPredixyRedisCluster, CT.TendisPredixyTendisplusCluster]
)
def test_backend_flow_builds_redis_cluster_protocol_switch_branch(monkeypatch, cluster_type):
    _run_backend_flow(monkeypatch, cluster_type, ["1.1.1.1", "1.1.1.2"])
    names = _flatten_act_names()
    assert _RecorderBuilder.created[0].ran is True
    assert any("cluster failover" in n for n in names) and not any("暂停bkdbmon" in n for n in names)
    assert any(n.startswith("屏蔽集群告警-") for n in names)
    assert any(b.sub_name == "Backend数据更新收尾" for b in _RecorderBuilder.created)

    failover_cluster = _find_acts("cluster failover")[0]["kwargs"]["cluster"]
    assert failover_cluster["cluster_id"] == 1 and failover_cluster["bk_biz_id"] == 100
    assert "redis_password" not in failover_cluster and "cache_backup_mode" not in failover_cluster


@pytest.mark.parametrize(
    "cluster_type",
    [
        CT.TendisTwemproxyRedisInstance,
        CT.TwemproxyTendisSSDInstance,
        CT.TendisTwemproxyTendisplusIns,
        CT.TendisPredixyTendisplusInstance,
    ],
)
def test_backend_flow_builds_twemproxy_switch_branch(monkeypatch, cluster_type):
    _run_backend_flow(monkeypatch, cluster_type, ["1.1.1.1", "1.1.1.2"])
    names = _flatten_act_names()
    assert _RecorderBuilder.created[0].ran is True
    assert any("主从切换" in n for n in names)
    assert any("检查切换状态" in n for n in names) is (cluster_type != CT.TendisPredixyTendisplusInstance)
    assert not any("暂停bkdbmon" in n for n in names) and not any("删除slaveof配置" in n for n in names)
    assert {"1.1.1.1-重装bkdbmon", "1.1.1.2-重装bkdbmon"}.issubset(names)
    assert any(n.startswith("屏蔽集群告警-") for n in names) and any(n.startswith("解除集群告警屏蔽-") for n in names)
    assert any(b.sub_name == "Backend数据更新收尾" for b in _RecorderBuilder.created)


@pytest.mark.parametrize(
    "cluster_type",
    [CT.TendisRedisCluster, CT.TendisTendisSSDInstance, CT.TendisTendisplusInsance, CT.TendisTendisplusCluster],
)
def test_backend_flow_builds_slave_only_for_remaining_storage_supported_types(monkeypatch, cluster_type):
    _run_backend_flow(monkeypatch, cluster_type, ["1.1.1.2"])
    names = _flatten_act_names()
    assert _RecorderBuilder.created[0].ran is True
    assert "old_slave:1.1.1.2 版本升级" in names
    assert not any("cluster failover" in n or "主从切换" in n for n in names)


@pytest.mark.parametrize("upgrade_master", [False, True])
def test_redis_instance_pair_flow_builds_slave_only_and_master_upgrade_variants(monkeypatch, upgrade_master):
    _install_recorder_build_stubs(monkeypatch)
    _forbid_all_remote_rpcs(monkeypatch)
    meta = _cluster_meta(CT.TendisRedisInstance)
    pair = _pair_plan(upgrade_master=upgrade_master)
    _run_plan(monkeypatch, _build_plan_direct(clusters={1: meta}, instance_pairs={("1.1.1.1", "1.1.1.2"): pair}))

    names = _flatten_act_names()
    assert _RecorderBuilder.created[0].ran is True
    assert "old_slave:1.1.1.2 版本升级至 Redis-6" in names and not any("暂停bkdbmon" in n for n in names)
    assert any(n.startswith("屏蔽集群告警-") for n in names) and any(n.startswith("解除集群告警屏蔽-") for n in names)
    assert "1.1.1.2-重装bkdbmon" in names
    assert ("1.1.1.1-重装bkdbmon" in names) is upgrade_master
    assert any("域名指向修改" in n for n in names) is upgrade_master
    if upgrade_master:
        assert "new_slave(1.1.1.1)-版本升级至 Redis-6" in names
        for act in _find_acts("提升前的切换检查") + _find_acts("提升为master"):
            assert act["kwargs"]["exec_ip"] == "1.1.1.2"


def test_backend_subflow_shields_alarm_before_upgrade_and_keeps_dbmon_reinstall(monkeypatch):
    _run_backend_flow(monkeypatch, CT.TendisTwemproxyRedisInstance, ["1.1.1.1", "1.1.1.2"])

    assert isinstance(_RecorderBuilder.created[0].run_pipeline_kwargs.get("init_trans_data_class"), mod.CommonContext)
    backend_builder = next(b for b in _RecorderBuilder.created if "Backend升级" in (b.sub_name or ""))
    act_names = [a["act_name"] for a in backend_builder.acts]
    assert act_names[0] == "初始化配置" and act_names[1].startswith("屏蔽集群告警-") and act_names[-1].startswith("解除集群告警屏蔽-")
    assert not any("暂停bkdbmon" in n for n in _flatten_act_names())

    shield = next(a for a in backend_builder.acts if a["act_name"].startswith("屏蔽集群告警-"))
    assert shield["kwargs"]["duration_seconds"] == mod._VERSION_UPDATE_ALARM_SHIELD_SECONDS
    dims = {item["name"]: item["values"] for item in shield["kwargs"]["dimensions"]}
    assert dims == {"bk_target_ip": ["1.1.1.1", "1.1.1.2"], "cluster_domain": ["cache-1.test.db"], "appid": [100]}
    dbmon_names = {a["act_name"] for acts in backend_builder.parallel_acts for a in acts}
    assert {"1.1.1.1-重装bkdbmon", "1.1.1.2-重装bkdbmon"}.issubset(dbmon_names)


@pytest.mark.parametrize(
    ("cluster_type", "expect_discard"),
    [
        (CT.TendisTwemproxyRedisInstance, True),
        (CT.TendisPredixyRedisCluster, True),
        (CT.TwemproxyTendisSSDInstance, False),
        (CT.TendisPredixyTendisplusCluster, False),
        (CT.TendisPredixyTendisplusInstance, False),
    ],
)
def test_slave_upgrade_act_starts_empty_only_for_cache(monkeypatch, cluster_type, expect_discard):
    _run_backend_flow(monkeypatch, cluster_type, ["1.1.1.2"])
    ck = _find_acts("old_slave:1.1.1.2 版本升级")[0]["kwargs"]["cluster"]
    assert ck.get("discard_local_data_on_restart", False) is expect_discard and "sync_masters" not in ck
    if expect_discard:
        assert ck["sync_wait_timeout_seconds"] == mod._SYNC_WAIT_TIMEOUT_SECONDS
    else:
        assert "sync_wait_timeout_seconds" not in ck


@pytest.mark.parametrize(
    (
        "cluster_type",
        "act_substr",
        "expect_sync_masters",
        "expect_discard",
        "expect_flush",
        "expect_makesync",
        "check_timeout",
    ),
    [
        (CT.TendisTwemproxyRedisInstance, "new slave:1.1.1.1 版本升级", True, True, False, False, False),
        (CT.TwemproxyTendisSSDInstance, "new slave:1.1.1.1 版本升级", False, False, True, True, False),
        (CT.TendisPredixyTendisplusInstance, "new slave:1.1.1.1 版本升级", True, False, False, False, True),
        (CT.TendisPredixyRedisCluster, "new slave:1.1.1.1 版本升级", True, True, None, False, False),
        (CT.TendisRedisInstance, "new_slave(1.1.1.1)-版本升级至", True, True, False, False, False),
    ],
)
def test_old_master_upgrade_sync_and_flush_behavior(
    monkeypatch,
    cluster_type,
    act_substr,
    expect_sync_masters,
    expect_discard,
    expect_flush,
    expect_makesync,
    check_timeout,
):
    shards = {"1.1.1.2": {"1.1.1.2:30000": "0-209999", "1.1.1.2:30001": "210000-419999"}} if expect_makesync else None
    if cluster_type == CT.TendisRedisInstance:
        _install_recorder_build_stubs(monkeypatch)
        _forbid_all_remote_rpcs(monkeypatch)
        meta = _cluster_meta(CT.TendisRedisInstance)
        _run_plan(
            monkeypatch, _build_plan_direct(clusters={1: meta}, instance_pairs={("1.1.1.1", "1.1.1.2"): _pair_plan()})
        )
    else:
        _run_backend_flow(monkeypatch, cluster_type, ["1.1.1.1", "1.1.1.2"], server_shards=shards)

    ck = _find_acts(act_substr)[0]["kwargs"]["cluster"]
    if expect_sync_masters:
        assert ck["sync_masters"] == {"30000": "1.1.1.2:30000", "30001": "1.1.1.2:30001"}
    else:
        assert "sync_masters" not in ck
    assert ck.get("discard_local_data_on_restart", False) is expect_discard
    if expect_flush is not None:
        assert ck["flush_after_upgrade"] is expect_flush
    if check_timeout:
        assert ck["sync_wait_timeout_seconds"] == mod._SYNC_WAIT_TIMEOUT_SECONDS
    assert _has_makesync_subflow() is expect_makesync
    if expect_makesync:
        assert len(_RecorderBuilder.makesync_calls) == 1
        sync_param = _RecorderBuilder.makesync_calls[0]["params"]
        assert sync_param["cache_backup_mode"] == "" and sync_param["server_shards"] == shards["1.1.1.2"]
    elif cluster_type == CT.TendisTwemproxyRedisInstance:
        assert not any("删除slaveof配置" in n for n in _flatten_act_names())


# ---------------------------------------------------------------------------
# 3. Config-regeneration & V2 package memoization invariants
# ---------------------------------------------------------------------------


def test_build_conf_redispatch_infos_picks_ports_omits_databases_and_skips_missing_host():
    c1 = _cluster_meta(CT.TendisRedisInstance, cluster_id=1, ports=(30000,))
    c2 = _cluster_meta(CT.TendisRedisInstance, cluster_id=2, ports=(30001,))
    infos = mod._build_conf_redispatch_infos([c1, c2], "1.1.1.2", "slave_ports", TARGET_MAJOR_VERSION)
    assert [i["ports"] for i in infos] == [[30000], [30001]]
    assert [i["immute_domain"] for i in infos] == ["cache-1.test.db", "cache-2.test.db"]
    assert all("databases" not in i and i["current_version"] == "Redis-5" for i in infos)
    assert all(i["target_version"] == TARGET_MAJOR_VERSION for i in infos)
    twem = _cluster_meta(CT.TendisTwemproxyRedisInstance)
    assert mod._build_conf_redispatch_infos([twem], "1.1.1.9", "slave_ports", TARGET_MAJOR_VERSION) == []


def test_slave_upgrade_act_carries_conf_redispatch_infos(monkeypatch):
    _run_backend_flow(monkeypatch, CT.TendisRedisCluster, ["1.1.1.2"])
    ck = _find_acts("old_slave:1.1.1.2 版本升级")[0]["kwargs"]["cluster"]
    infos = ck["conf_redispatch_infos"]
    assert [i["ports"] for i in infos] == [[30000, 30001]]
    assert infos[0]["immute_domain"] == "cache-1.test.db" and infos[0]["target_version"] == TARGET_MAJOR_VERSION
    assert "databases" not in infos[0] and ck["db_version"] == TARGET_MAJOR_VERSION
    assert ck["upgrade_target"] == TARGET.to_dict()


def test_backend_media_and_upgrade_acts_carry_upgrade_target_and_memoize_file_list(monkeypatch):
    _install_recorder_build_stubs(monkeypatch)
    _forbid_all_remote_rpcs(monkeypatch)
    m1 = _cluster_meta(CT.TendisPredixyRedisCluster, cluster_id=1, master_ip="1.1.1.1", slave_ip="1.1.1.2")
    m2 = _cluster_meta(CT.TendisPredixyRedisCluster, cluster_id=2, master_ip="1.1.2.1", slave_ip="1.1.2.2")
    targets = {
        1: {TARGET_DB_VERSION_ID: ("1.1.1.1", "1.1.1.2")},
        2: {TARGET_DB_VERSION_ID: ("1.1.2.1", "1.1.2.2")},
    }
    _run_plan(monkeypatch, _build_plan_direct(clusters={1: m1, 2: m2}, backend_cluster_targets=targets))

    assert _FakeGetFileList.init_count == 1 and _FakeGetFileList.backend_calls == [(TARGET_MAJOR_VERSION, TARGET)]
    upgrade_acts = [
        a for a in _find_acts("版本升级") if a["act_component_code"] != RedisVersionUpdatePrecheckComponent.code
    ]
    assert len(upgrade_acts) == 4
    for act in upgrade_acts:
        ck = act["kwargs"]["cluster"]
        assert ck["db_version"] == TARGET_MAJOR_VERSION and ck["upgrade_target"] == TARGET.to_dict()
        assert "pkg_name_prefix" not in ck


def test_instance_pair_upgrade_acts_carry_per_cluster_conf_redispatch_infos(monkeypatch):
    _install_recorder_build_stubs(monkeypatch)
    _forbid_all_remote_rpcs(monkeypatch)
    c1 = _cluster_meta(CT.TendisRedisInstance, cluster_id=1, ports=(30000,))
    c2 = _cluster_meta(CT.TendisRedisInstance, cluster_id=2, ports=(30001,))
    plan = _build_plan_direct(clusters={1: c1, 2: c2}, instance_pairs={("1.1.1.1", "1.1.1.2"): _pair_plan((1, 2))})
    _run_plan(monkeypatch, plan)

    slave_infos = _find_acts("old_slave:1.1.1.2 版本升级至")[0]["kwargs"]["cluster"]["conf_redispatch_infos"]
    master_infos = _find_acts("new_slave(1.1.1.1)-版本升级至")[0]["kwargs"]["cluster"]["conf_redispatch_infos"]
    expected = {"cache-1.test.db": [30000], "cache-2.test.db": [30001]}
    assert {i["immute_domain"]: i["ports"] for i in slave_infos} == expected
    assert {i["immute_domain"]: i["ports"] for i in master_infos} == expected
    assert all("databases" not in i for i in slave_infos + master_infos)
    assert _FakeGetFileList.backend_calls == [(TARGET_MAJOR_VERSION, TARGET)]


# ---------------------------------------------------------------------------
# 4. Optimization invariants: zero RPC, single precheck first, no secrets/blobs,
#    collapsed pair tails, real Builder smoke & 100-IP / 75-cluster ORM scale
# ---------------------------------------------------------------------------


def test_full_flow_construction_zero_rpc_summary_precheck_first_and_no_secrets(monkeypatch, db_versions):
    from backend.flow.engine.bamboo.scene.redis.atom_jobs import proxy_upgrade as proxy_atom_mod

    _install_recorder_build_stubs(monkeypatch, stub_proxy_atom=False)
    monkeypatch.setattr(proxy_atom_mod, "SubBuilder", _RecorderBuilder)
    _forbid_all_remote_rpcs(monkeypatch)

    c_rc, t1 = _fake_orm_cluster(
        1, CT.TendisPredixyRedisCluster, "1.1.1.1", "1.1.1.2", proxy_ips=("2.2.1.1", "2.2.1.2")
    )
    c_ssd, t2 = _fake_orm_cluster(
        2, CT.TwemproxyTendisSSDInstance, "1.1.2.1", "1.1.2.2", proxy_ips=("2.2.2.1",), major_version="TendisSSD-1.2"
    )
    c_ins1, t3 = _fake_orm_cluster(3, CT.TendisRedisInstance, "1.1.3.1", "1.1.3.2", ports=(30000,))
    c_ins2, t4 = _fake_orm_cluster(4, CT.TendisRedisInstance, "1.1.3.1", "1.1.3.2", ports=(30001,))
    ssd_dtl = [
        SimpleNamespace(
            cluster_id=2, instance=SimpleNamespace(machine=SimpleNamespace(ip="1.1.2.1"), port=p), seg_range=rng
        )
        for p, rng in ((30000, "0-209999"), (30001, "210000-419999"))
    ]
    _stub_planner_orm(
        monkeypatch, clusters=[c_rc, c_ssd, c_ins1, c_ins2], tuples=t1 + t2 + t3 + t4, ssd_dtl_rows=ssd_dtl
    )

    r_id, ssd_id = db_versions["redis-6.2.14"].id, db_versions["tendisssd-1.2.15"].id
    infos = [
        {
            "cluster_id": 1,
            "node_type": "Proxy",
            "target_versions": _tv(("2.2.1.1", "2.2.1.2"), db_versions["predixy-1.4.3"].id),
        },
        {"cluster_id": 1, "node_type": "Backend", "target_versions": _tv(("1.1.1.1", "1.1.1.2"), r_id)},
        {"cluster_id": 2, "node_type": "Backend", "target_versions": _tv(("1.1.2.1", "1.1.2.2"), ssd_id)},
        {"cluster_ids": [3, 4], "node_type": "Backend", "target_versions": _tv(("1.1.3.1", "1.1.3.2"), r_id)},
    ]
    RedisClusterVersionUpdateOnline(root_id="root-full", data=_ticket_data(infos)).version_update_flow()

    root_builder = _RecorderBuilder.created[0]
    assert root_builder.events[0][:2] == ("act", RedisVersionUpdatePrecheckComponent.code)
    assert root_builder.events[1] == ("parallel_sub_pipeline", 1)  # Proxy branch
    assert root_builder.events[2] == ("parallel_sub_pipeline", 3)  # Backend: rc + ssd + pair(3,4)
    assert root_builder.events[3][0] == "act"  # Auto backup ticket

    precheck_acts = [a for a in _all_acts() if a["act_component_code"] == RedisVersionUpdatePrecheckComponent.code]
    assert len(precheck_acts) == 1
    pkw = precheck_acts[0]["kwargs"]
    assert set(pkw["cluster_ids"]) == {1, 2, 3, 4} and pkw["databases_check_cluster_ids"] == [3, 4]
    assert len(pkw["proxy_targets"]) == 1 and len(pkw["storage_targets"]) == 4

    for act in _all_acts():
        leaked = _collect_dict_keys(act["kwargs"]) & FORBIDDEN_PASSWORD_KEYS
        assert not leaked, f"Leaked credential keys {leaked} in act {act['act_name']}"
        if act["act_component_code"] == GetRedisActPayloadComponent.code:
            bloated = set(act["kwargs"].get("cluster", {}).keys()) & FORBIDDEN_INIT_TOPOLOGY_KEYS
            assert not bloated, f"Bloated topology keys {bloated} in init act {act['act_name']}"


def test_instance_pair_collapses_tail_dbconfig_and_version_refresh_but_keeps_per_cluster_switches(monkeypatch):
    _install_recorder_build_stubs(monkeypatch)
    _forbid_all_remote_rpcs(monkeypatch)
    cids = tuple(range(1, 11))
    clusters = {cid: _cluster_meta(CT.TendisRedisInstance, cluster_id=cid, ports=(30000 + cid,)) for cid in cids}
    pair = _pair_plan(cluster_ids=cids, ports=tuple(30000 + cid for cid in cids))
    _run_plan(monkeypatch, _build_plan_direct(clusters=clusters, instance_pairs={("1.1.1.1", "1.1.1.2"): pair}))

    assert len(_find_acts("提升前的切换检查")) == 10 and len(_find_acts("提升为master")) == 10

    tail = next(b for b in _RecorderBuilder.created if b.sub_name == "数据更新收尾")
    assert len(tail.acts) == 1 and tail.acts[0]["act_component_code"] == RedisDBMetaComponent.code
    assert tail.acts[0]["kwargs"]["cluster"]["cluster_ids"] == list(cids)
    assert len(tail.parallel_acts) == 1 and len(tail.parallel_acts[0]) == 3

    by_code = {a["act_component_code"]: a for a in tail.parallel_acts[0]}
    assert by_code[RedisDBMetaComponent.code]["kwargs"]["cluster"]["cluster_ids"] == list(cids)
    dbconf_kw = by_code[RedisConfigComponent.code]["kwargs"]
    assert dbconf_kw["get_redis_payload_func"] == RedisActPayload.redis_clusters_version_update_dbconfig.__name__
    assert len(dbconf_kw["cluster"]["clusters"]) == 10
    assert by_code[RedisUpdateVersionComponent.code]["kwargs"]["cluster"]["cluster_ids"] == list(cids)
    assert by_code[RedisUpdateVersionComponent.code]["kwargs"]["cluster"]["update_storage"] is True


def test_instance_pair_slave_only_and_same_major_version_tail_compaction(monkeypatch):
    _forbid_all_remote_rpcs(monkeypatch)
    cids = (1, 2, 3, 4, 5)
    clusters = {
        cid: _cluster_meta(CT.TendisRedisInstance, cid, ports=(30000 + cid,), major_version=TARGET_MAJOR_VERSION)
        for cid in cids
    }

    # Case 1: upgrade_master=False on 5 siblings -> single batch RedisUpdateVersionComponent
    _install_recorder_build_stubs(monkeypatch)
    pair1 = _pair_plan(cids, upgrade_master=False, ports=())
    _run_plan(monkeypatch, _build_plan_direct(clusters=clusters, instance_pairs={("1.1.1.1", "1.1.1.2"): pair1}))
    tail1 = next(b for b in _RecorderBuilder.created if b.sub_name == "数据更新收尾")
    assert len(tail1.acts) == 1 and tail1.acts[0]["act_component_code"] == RedisUpdateVersionComponent.code
    assert tail1.acts[0]["kwargs"]["cluster"]["cluster_ids"] == list(cids)

    # Case 2: upgrade_master=True when major_version == target_major_version -> 0 RedisConfigComponent acts
    _install_recorder_build_stubs(monkeypatch)
    pair2 = _pair_plan(cids, upgrade_master=True, ports=())
    _run_plan(monkeypatch, _build_plan_direct(clusters=clusters, instance_pairs={("1.1.1.1", "1.1.1.2"): pair2}))
    tail2 = next(b for b in _RecorderBuilder.created if b.sub_name == "数据更新收尾")
    assert not any(a["act_component_code"] == RedisConfigComponent.code for acts in tail2.parallel_acts for a in acts)


def test_real_builder_smoke_validates_precheck_trans_data_and_parallel_subpipelines(monkeypatch):
    from backend.flow.engine.bamboo.scene.common import builder as common_builder
    from backend.tests.mock_data.components.engine_run_pipeline import EngineApiMock

    _forbid_all_remote_rpcs(monkeypatch)
    monkeypatch.setattr(common_mod, "GetFileList", _FakeGetFileList)
    monkeypatch.setattr(cluster_builder_mod, "RedisUpgradePackageResolver", _FakeResolver)
    monkeypatch.setattr(instance_builder_mod, "RedisUpgradePackageResolver", _FakeResolver)
    for model_obj, attr in (
        (common_builder.FlowNode.objects, "create"),
        (common_builder.FlowNode.objects, "bulk_create"),
        (common_builder.FlowTree.objects, "create"),
    ):
        monkeypatch.setattr(model_obj, attr, lambda *a, **kw: None)

    captured_pipeline = {}
    orig_run = EngineApiMock.run_pipeline

    def _capture_run(*a, **kw):
        captured_pipeline["pipeline"] = kw.get("pipeline")
        return orig_run(*a, **kw)

    monkeypatch.setattr(common_builder.api, "run_pipeline", _capture_run)
    EngineApiMock.was_called, EngineApiMock.last_result, EngineApiMock.last_exception = False, None, None

    c_rc = _cluster_meta(CT.TendisPredixyRedisCluster, cluster_id=1)
    c_ins = _cluster_meta(
        CT.TendisRedisInstance, cluster_id=2, master_ip="1.1.2.1", slave_ip="1.1.2.2", ports=(30000,)
    )
    pair = _pair_plan((2,), master_ip="1.1.2.1", slave_ip="1.1.2.2", ports=(30000,))
    _run_plan(
        monkeypatch,
        _build_plan_direct(
            clusters={1: c_rc, 2: c_ins},
            proxy_targets={1: {OTHER_DB_VERSION_ID: ("2.2.2.2",)}},
            backend_cluster_targets={1: {TARGET_DB_VERSION_ID: ("1.1.1.2",)}},
            instance_pairs={("1.1.2.1", "1.1.2.2"): pair},
        ),
    )

    assert (
        EngineApiMock.was_called is True and EngineApiMock.last_result.result is True
    ), EngineApiMock.last_result.message
    pipeline = captured_pipeline["pipeline"]
    precheck_nodes = [
        nid
        for nid, act in pipeline["activities"].items()
        if act["type"] == "ServiceActivity" and act["component"]["code"] == RedisVersionUpdatePrecheckComponent.code
    ]
    assert len(precheck_nodes) == 1
    assert any(
        src["source_act"] == precheck_nodes[0] for src in pipeline["data"]["inputs"]["${trans_data}"]["source_act"]
    )
    subprocs = [act for act in pipeline["activities"].values() if act["type"] == "SubProcess"]
    assert len(subprocs) >= 3 and all(sp["params"]["${trans_data}"]["value"] == "${trans_data}" for sp in subprocs)


def test_scale_100_ip_mixed_ticket_zero_rpc_and_bounded_orm_queries(monkeypatch, db_versions):
    """100-IP mixed ticket (20 multi-cluster TendisRedisInstance pairs = 40 IPs / 60 clusters,
    10 PredixyRedisCluster = 40 IPs, 5 TwemproxyRedisInstance = 20 IPs) against real Django ORM rows.
    """
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from backend.db_meta.models import (
        BKCity,
        Cluster,
        LogicalCity,
        Machine,
        ProxyInstance,
        StorageInstance,
        StorageInstanceTuple,
    )
    from backend.flow.engine.bamboo.scene.redis.atom_jobs import proxy_upgrade as proxy_atom_mod

    _install_recorder_build_stubs(monkeypatch, stub_proxy_atom=False)
    monkeypatch.setattr(proxy_atom_mod, "SubBuilder", _RecorderBuilder)
    _forbid_all_remote_rpcs(monkeypatch)

    bk_city = BKCity.objects.first() or BKCity.objects.create(
        bk_idc_city_id=99001,
        bk_idc_city_name="test-city",
        logical_city=LogicalCity.objects.first() or LogicalCity.objects.create(name="test-logical-city"),
    )
    machines, clusters_to_create, storages_to_create, proxies_to_create = [], [], [], []
    storage_links, proxy_links, tuple_links, infos = [], [], [], []
    host_id = [500000]

    def _add_machines(ips, ct):
        for ip in ips:
            host_id[0] += 1
            machines.append(
                Machine(ip=ip, bk_biz_id=100, bk_cloud_id=0, bk_host_id=host_id[0], bk_city=bk_city, cluster_type=ct)
            )

    def _add_cluster(name, domain, ct):
        clusters_to_create.append(
            Cluster(
                bk_biz_id=100, bk_cloud_id=0, name=name, immute_domain=domain, cluster_type=ct, major_version="Redis-5"
            )
        )

    # 1) 20 TendisRedisInstance pairs (40 IPs, 3 siblings each -> 60 clusters)
    ins_ct = CT.TendisRedisInstance.value
    ins_pairs = []
    for p in range(1, 21):
        m_ip, s_ip = f"10.1.{p}.1", f"10.1.{p}.2"
        _add_machines((m_ip, s_ip), ins_ct)
        sibs = [(f"ins-p{p}-s{s}.test.db", 30000 + s) for s in range(3)]
        for domain, _ in sibs:
            _add_cluster(domain.split(".")[0], domain, ins_ct)
        ins_pairs.append((m_ip, s_ip, sibs))

    # 2) 10 PredixyRedisCluster (40 IPs) + 5 TwemproxyRedisInstance (20 IPs)
    proxy_cluster_specs = []
    for prefix, subnet, count, ct, pver in (
        ("predixy", 2, 10, CT.TendisPredixyRedisCluster.value, db_versions["predixy-1.4.3"].id),
        ("twem", 3, 5, CT.TendisTwemproxyRedisInstance.value, db_versions["twemproxy-0.4.1-v36"].id),
    ):
        for i in range(1, count + 1):
            p1, p2, m_ip, s_ip = (f"10.{subnet}.{i}.{k}" for k in (1, 2, 3, 4))
            _add_machines((p1, p2, m_ip, s_ip), ct)
            domain = f"{prefix}-{i}.test.db"
            _add_cluster(f"{prefix}-{i}", domain, ct)
            proxy_cluster_specs.append((domain, ct, pver, (p1, p2), m_ip, s_ip))

    assert len(machines) == 100
    Machine.objects.bulk_create(machines)
    machine_by_ip = {m.ip: m for m in Machine.objects.filter(ip__in=[m.ip for m in machines])}
    Cluster.objects.bulk_create(clusters_to_create)
    domains = [c.immute_domain for c in clusters_to_create]
    cluster_by_domain = {c.immute_domain: c for c in Cluster.objects.filter(immute_domain__in=domains)}

    running = IS.RUNNING.value

    def _add_storage_pair(m_ip, s_ip, port, ct, cid):
        for role, ip in ((IR.REDIS_MASTER.value, m_ip), (IR.REDIS_SLAVE.value, s_ip)):
            storages_to_create.append(
                StorageInstance(
                    machine=machine_by_ip[ip],
                    port=port,
                    bk_biz_id=100,
                    cluster_type=ct,
                    instance_role=role,
                    status=running,
                )
            )
            storage_links.append((ip, port, cid))
        tuple_links.append(((m_ip, port), (s_ip, port)))

    redis_ver_id = db_versions["redis-6.2.14"].id
    for m_ip, s_ip, sibs in ins_pairs:
        cids = [cluster_by_domain[d].id for d, _ in sibs]
        for (domain, port), cid in zip(sibs, cids):
            _add_storage_pair(m_ip, s_ip, port, ins_ct, cid)
        infos.append({"cluster_ids": cids, "node_type": "Backend", "target_versions": _tv((m_ip, s_ip), redis_ver_id)})

    for domain, ct, pver, (p1, p2), m_ip, s_ip in proxy_cluster_specs:
        cid = cluster_by_domain[domain].id
        for pip in (p1, p2):
            proxies_to_create.append(
                ProxyInstance(
                    machine=machine_by_ip[pip],
                    port=50000,
                    admin_port=51000,
                    bk_biz_id=100,
                    cluster_type=ct,
                    status=running,
                )
            )
            proxy_links.append((pip, 50000, cid))
        _add_storage_pair(m_ip, s_ip, 30000, ct, cid)
        infos.append({"cluster_id": cid, "node_type": "Proxy", "target_versions": _tv((p1, p2), pver)})
        infos.append({"cluster_id": cid, "node_type": "Backend", "target_versions": _tv((m_ip, s_ip), redis_ver_id)})

    StorageInstance.objects.bulk_create(storages_to_create)
    ProxyInstance.objects.bulk_create(proxies_to_create)
    s_qs = StorageInstance.objects.filter(machine__ip__in=machine_by_ip).select_related("machine")
    p_qs = ProxyInstance.objects.filter(machine__ip__in=machine_by_ip).select_related("machine")
    s_by_key = {(s.machine.ip, s.port): s for s in s_qs}
    p_by_key = {(p.machine.ip, p.port): p for p in p_qs}
    SThrough, PThrough = StorageInstance.cluster.through, ProxyInstance.cluster.through
    SThrough.objects.bulk_create(
        [SThrough(storageinstance_id=s_by_key[(ip, port)].id, cluster_id=cid) for ip, port, cid in storage_links]
    )
    PThrough.objects.bulk_create(
        [PThrough(proxyinstance_id=p_by_key[(ip, port)].id, cluster_id=cid) for ip, port, cid in proxy_links]
    )
    StorageInstanceTuple.objects.bulk_create(
        [StorageInstanceTuple(ejector=s_by_key[mk], receiver=s_by_key[sk]) for mk, sk in tuple_links]
    )

    with CaptureQueriesContext(connection) as captured_queries:
        RedisClusterVersionUpdateOnline(root_id="root-100ip", data=_ticket_data(infos)).version_update_flow()

    assert len(captured_queries) <= 15, f"Expected <=15 SQL queries for 100-IP ticket, got {len(captured_queries)}"
    assert _FakeGetFileList.init_count == 1
    root_builder = _RecorderBuilder.created[0]
    assert root_builder.events[0][1] == RedisVersionUpdatePrecheckComponent.code
    assert root_builder.events[1] == ("parallel_sub_pipeline", 15)  # 10 Predixy + 5 Twemproxy proxies
    assert root_builder.events[2] == ("parallel_sub_pipeline", 35)  # 15 clusters + 20 TendisRedisInstance pairs
    pkw = root_builder.acts[0]["kwargs"]
    assert len(pkw["cluster_ids"]) == 75 and len(pkw["databases_check_cluster_ids"]) == 60
    assert len([b for b in _RecorderBuilder.created if b.sub_name == "数据更新收尾"]) == 20
    assert len(_find_acts("提升前的切换检查")) == 60 and len(_find_acts("提升为master")) == 60
    for act in _all_acts():
        leaked = _collect_dict_keys(act["kwargs"]) & FORBIDDEN_PASSWORD_KEYS
        assert not leaked, f"Leaked credential keys {leaked} in act {act['act_name']}"
