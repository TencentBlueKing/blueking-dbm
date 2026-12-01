# -*- coding: utf-8 -*-
from unittest.mock import MagicMock, patch

import pytest

from backend.db_meta.enums import ClusterType


def test_gate_e_disk_thresholds():
    from backend.flow.plugins.components.collections.redis.redis_rollback import RedisRollbackDiskPrecheckService

    svc = RedisRollbackDiskPrecheckService.__new__(RedisRollbackDiskPrecheckService)
    svc.log_info = lambda *a, **k: None
    svc.log_error = lambda *a, **k: None
    enough = {"mount_on": "/data", "used_ratio": 10, "avail": 1000, "used": 100, "total": 2000}
    assert svc._check("2.2.2.2", "备份", enough, 200) is True
    assert svc._check("2.2.2.2", "备份", {**enough, "avail": 100}, 200) is False
    assert svc._check("2.2.2.2", "备份", {**enough, "used_ratio": 86}, 10) is False
    assert svc._check("2.2.2.2", "备份", {**enough, "used": 1800, "total": 2000, "avail": 200}, 100) is False


def test_disk_needs_split_or_shared_filesystem():
    from backend.flow.plugins.components.collections.redis.redis_rollback import disk_needs

    backup = {"mount_on": "/data"}
    data = {"mount_on": "/data1"}
    split = disk_needs(backup, data, backup_bytes=100, data_bytes=300, same_fs=False)
    assert [(disk["mount_on"], need) for _, disk, need in split] == [("/data", 100), ("/data1", 300)]

    shared = disk_needs(backup, {"mount_on": "/data"}, backup_bytes=100, data_bytes=300, same_fs=True)
    assert [(disk["mount_on"], need) for _, disk, need in shared] == [("/data", 400)]


@pytest.mark.parametrize(
    "host_disk,data_mount,same",
    [
        ({"redis_backup_dir_dev": "2049", "redis_data_dir_dev": "2049"}, "/data1", True),
        ({"redis_backup_dir_dev": "2049", "redis_data_dir_dev": "2050"}, "/data", False),
        ({}, "/data", True),
        ({}, "/data1", False),
    ],
)
def test_same_filesystem_by_device_then_mount(host_disk, data_mount, same):
    from backend.flow.plugins.components.collections.redis.redis_rollback import same_filesystem

    assert same_filesystem(host_disk, {"mount_on": "/data"}, {"mount_on": data_mount}) is same


def test_download_uses_each_hosts_own_backup_dir():
    from types import SimpleNamespace
    from unittest.mock import patch

    from backend.flow.plugins.components.collections.redis import redis_rollback as rollback_components
    from backend.flow.utils.redis.redis_context_dataclass import RedisRollbackContext

    trans_data = RedisRollbackContext(
        disk_used={"2.2.2.2": {"backup_dir": "/data"}, "3.3.3.3": {"backup_dir": "/data1/"}},
        backup_dir="/wrong",
    )
    svc = rollback_components.RedisRollbackDownloadService.__new__(rollback_components.RedisRollbackDownloadService)
    svc.log_info = svc.log_error = svc.log_debug = lambda *a, **k: None

    dest_dirs = {}
    with patch.object(rollback_components.RedisBackupApi, "download", return_value={"bill_id": 1}) as download:
        for ip in ("2.2.2.2", "3.3.3.3", "4.4.4.4"):
            kwargs = {
                "bk_cloud_id": 0,
                "task_ids": ["t1"],
                "dest_ip": ip,
                "login_user": "mysql",
                "login_passwd": "x",
                "set_trans_data_dataclass": RedisRollbackContext.__name__,
            }
            inputs = {"kwargs": kwargs, "trans_data": trans_data}
            data = SimpleNamespace(get_one_of_inputs=inputs.get, outputs=SimpleNamespace())
            ok = svc._execute(data, None)
            dest_dirs[ip] = (ok, download.call_args.kwargs["params"]["dest_dir"] if ok else None)

    assert dest_dirs["2.2.2.2"] == (True, "/data/dbbak/recover_redis")
    assert dest_dirs["3.3.3.3"] == (True, "/data1/dbbak/recover_redis")
    assert dest_dirs["4.4.4.4"] == (False, None)


def _proxy_plan(cluster_type):
    from types import SimpleNamespace

    from backend.db_services.redis.rollback.shards import ShardRef

    items = [
        SimpleNamespace(dest_ip="2.2.2.2", dest_port=30000, shard=ShardRef("0-209999"), is_placeholder=False),
        SimpleNamespace(dest_ip="3.3.3.3", dest_port=30000, shard=ShardRef("210000-419999"), is_placeholder=True),
    ]
    return SimpleNamespace(cluster_type=cluster_type, items=items)


def test_proxy_servers_cover_every_plan_item_including_placeholders():
    from backend.flow.engine.bamboo.scene.redis.redis_rollback.flow import RedisRollbackFlow

    func, servers = RedisRollbackFlow._proxy_servers(_proxy_plan(ClusterType.TendisTwemproxyRedisInstance.value))
    assert func == "rollback_twemproxy_payload"
    assert servers == ["2.2.2.2:30000 admin 0-209999 1", "3.3.3.3:30000 admin 210000-419999 1"]

    func, servers = RedisRollbackFlow._proxy_servers(_proxy_plan(ClusterType.TwemproxyTendisSSDInstance.value))
    assert func == "rollback_twemproxy_payload"

    func, servers = RedisRollbackFlow._proxy_servers(_proxy_plan(ClusterType.TendisPredixyRedisCluster.value))
    assert func == "rollback_predixy_payload"
    assert servers == ["2.2.2.2:30000", "3.3.3.3:30000"]

    with pytest.raises(NotImplementedError):
        RedisRollbackFlow._proxy_servers(_proxy_plan(ClusterType.TendisRedisInstance.value))


def test_construction_meta_skips_empty_source_without_emitting_colon_zero():
    """Synthetic gap placeholders must not write ``:0`` into construction-record fields."""
    from types import SimpleNamespace

    from backend.db_services.redis.rollback.shards import ShardRef
    from backend.flow.engine.bamboo.scene.redis.redis_rollback.flow import RedisRollbackFlow

    items = [
        SimpleNamespace(
            dest_ip="2.2.2.2",
            dest_port=30000,
            source_ip="1.1.1.1",
            source_port=30000,
            shard=ShardRef("0-5460", current_master="1.1.1.1:30000"),
        ),
        SimpleNamespace(
            dest_ip="2.2.2.2",
            dest_port=30001,
            source_ip="1.1.1.2",
            source_port=30001,
            shard=ShardRef("5461-10922"),
        ),
        SimpleNamespace(
            dest_ip="2.2.2.2",
            dest_port=30002,
            source_ip="",
            source_port=0,
            shard=ShardRef("10923-16383"),
        ),
    ]

    prod_range, pairs = RedisRollbackFlow._construction_source_meta(items)

    assert prod_range == ["1.1.1.1:30000", "1.1.1.2:30001"]
    assert pairs == [
        ["1.1.1.1:30000", "2.2.2.2:30000"],
        ["1.1.1.2:30001", "2.2.2.2:30001"],
        ["", "2.2.2.2:30002"],
    ]
    assert ":0" not in prod_range and all(":0" not in pair[0] and ":0" not in pair[1] for pair in pairs)


def test_old_proxy_payload_names_resolve_to_the_renamed_functions():
    from backend.flow.utils.redis.redis_act_playload import RedisActPayload

    assert getattr(RedisActPayload, "add_twemproxy_payload") is RedisActPayload.rollback_twemproxy_payload
    assert getattr(RedisActPayload, "add_predixy_payload") is RedisActPayload.rollback_predixy_payload


def test_flow_installs_inside_recover_act_and_uses_dedicated_cc_module():
    """Installation and restore complete within the recover act, followed by meta and CC transfer."""
    import inspect

    from backend.flow.engine.bamboo.scene.redis.redis_rollback import flow as rollback_flow

    source = inspect.getsource(rollback_flow.RedisRollbackFlow.build_cluster_rollback)
    assert "RedisBatchInstallAtomJob" not in source
    assert "redis_rollback_host_transfer" not in source
    # Rollback restore reuses generic actuator component instead of a redundant subclass.
    assert "RedisRollbackActuatorComponent" not in source

    recover_at = source.index("RedisActPayload.redis_rollback_payload.__name__")
    meta_at = source.index("RedisDBMeta.redis_install.__name__")
    cc_at = source.index("RedisDBMeta.redis_rollback_cc_transfer.__name__")
    assert recover_at < meta_at < cc_at


def test_actuator_component_runs_with_rollback_context():
    """The shared actuator component must not assume every context has tendis_backup_info."""
    import json
    from types import SimpleNamespace
    from unittest.mock import patch

    from backend.flow.plugins.components.collections.redis import exec_actuator_script
    from backend.flow.utils.redis.redis_context_dataclass import RedisRollbackContext
    from backend.utils.string import base64_decode

    payload_builder = MagicMock()
    payload_builder.redis_rollback_payload.return_value = {
        "db_type": "dbactuator_redis",
        "action": "redis_rollback",
        "payload": {"dest_ip": "2.2.2.2"},
    }
    trans_data = RedisRollbackContext(redis_act_payload=payload_builder)
    inputs = {
        "kwargs": {
            "root_id": "r1",
            "node_id": "n1",
            "node_name": "recover",
            "set_trans_data_dataclass": RedisRollbackContext.__name__,
            "get_trans_data_ip_var": None,
            "exec_ip": "2.2.2.2",
            "bk_cloud_id": 0,
            "get_redis_payload_func": "redis_rollback_payload",
            "cluster": {},
            "is_update_trans_data": False,
        },
        "global_data": {"uid": 1},
        "trans_data": trans_data,
    }
    data = SimpleNamespace(get_one_of_inputs=inputs.get, outputs=SimpleNamespace())

    svc = exec_actuator_script.ExecuteDBActuatorScriptService.__new__(
        exec_actuator_script.ExecuteDBActuatorScriptService
    )
    svc._runtime_attrs = {"version": "v1"}
    svc.log_info = svc.log_error = lambda *a, **k: None

    with patch.object(exec_actuator_script, "FlowNode"), patch.object(
        exec_actuator_script.JobApi, "fast_execute_script", return_value={"job_instance_id": 1}
    ) as fast_execute:
        assert svc._execute(data, None) is True

    script = base64_decode(fast_execute.call_args.args[0]["script_content"])
    payload = json.loads(base64_decode(script.split("--payload ")[1].split()[0]))
    assert payload == {"dest_ip": "2.2.2.2"}


def _rollback_payload(payload_builder, instances):
    from backend.flow.engine.bamboo.scene.redis.redis_rollback.plan import RollbackPlan
    from backend.flow.utils.redis.redis_act_playload import RedisActPayload

    plan = MagicMock(recover_at=None, max_concurrency=0)
    plan.actuator_instances.return_value = instances
    with patch.object(RollbackPlan, "load", return_value=plan):
        return RedisActPayload.redis_rollback_payload(
            payload_builder,
            ip="2.2.2.2",
            params={
                "plan_id": 7,
                "dest_ip": "2.2.2.2",
                "immute_domain": "cache.example.db",
                "cluster_type": ClusterType.TendisTwemproxyRedisInstance.value,
                "db_version": "Redis-6",
            },
        )


def test_rollback_payload_installs_empty_instances_too():
    """Placeholder instances without backup files must still be installed to occupy ports."""
    from backend.flow.utils.redis.redis_act_playload import RedisActPayload

    payload_builder = RedisActPayload.__new__(RedisActPayload)
    payload_builder.bk_biz_id = "3"
    payload_builder._build_rollback_install_payload = MagicMock(
        return_value={"ports": [30000, 30001], "password": "src", "redis_conf_configs": {}}
    )

    payload = _rollback_payload(
        payload_builder,
        [
            {"source_ip": "1.1.1.1", "source_port": 30000, "dest_port": 30000, "full_files": ["a"]},
            {"source_ip": "1.1.1.2", "source_port": 30001, "dest_port": 30001, "full_files": []},
        ],
    )

    _, dest_ip, ports = payload_builder._build_rollback_install_payload.call_args.args
    assert ports == [30000, 30001]
    assert dest_ip == "2.2.2.2"
    assert payload["payload"]["install"]["ports"] == [30000, 30001]
    assert [inst["dest_port"] for inst in payload["payload"]["instances"]] == [30000, 30001]


def test_rollback_dbmon_keeps_only_heartbeat_and_maxmemory():
    from backend.flow.utils.redis.redis_act_playload import RedisActPayload

    jobs = ("redis_fullbackup", "redis_binlogbackup", "redis_keylife", "redis_monitor", "redis_heartbeat")
    payload_builder = RedisActPayload.__new__(RedisActPayload)
    payload_builder.bk_biz_id = "3"
    payload_builder.namespace = ClusterType.TendisTwemproxyRedisInstance.value
    payload_builder.tools_pkg = MagicMock()
    payload_builder.cluster = {}
    payload_builder.get_bkdbmon_payload_header = MagicMock(
        return_value={
            **{job: {"cron": "@every 1m"} for job in jobs},
            "redis_maxmemory_set": {"enable": True, "cron": "@every 10s"},
        }
    )

    payload = payload_builder.redis_rollback_dbmon_payload(ip="2.2.2.2", params={"servers": []})["payload"]
    assert [payload[job]["cron"] for job in jobs] == ["", "", "", "", "@every 1m"]
    assert payload["redis_maxmemory_set"] == {"enable": True, "cron": "@every 10s"}


def test_media_is_transferred_once_with_proxy_files_on_proxy_host():
    import inspect
    from types import SimpleNamespace
    from unittest.mock import patch

    from backend.flow.engine.bamboo.scene.redis.redis_rollback import flow as rollback_flow
    from backend.flow.utils.redis.redis_context_dataclass import ActKwargs

    file_list = MagicMock()
    file_list.redis_cluster_apply_backend.return_value = ["actuator", "redis", "tools", "dbmon"]
    file_list.redis_cluster_apply_proxy.return_value = ["actuator", "twemproxy", "tools", "dbmon"]
    dest_ips = ["2.2.2.2", "3.3.3.3"]

    def files_by_ip(cluster_type):
        plan = SimpleNamespace(db_version="Redis-6", cluster_type=cluster_type)
        with patch.object(rollback_flow, "GetFileList", return_value=file_list):
            acts = rollback_flow.RedisRollbackFlow._trans_file_acts(plan, ActKwargs(), dest_ips)
        return {act["kwargs"]["exec_ip"]: act["kwargs"]["file_list"] for act in acts}

    assert files_by_ip(ClusterType.TendisTwemproxyRedisInstance.value) == {
        "2.2.2.2": ["actuator", "redis", "tools", "dbmon", "twemproxy"],
        "3.3.3.3": ["actuator", "redis", "tools", "dbmon"],
    }
    backend_only = ["actuator", "redis", "tools", "dbmon"]
    assert files_by_ip(ClusterType.TendisRedisInstance.value) == {ip: backend_only for ip in dest_ips}
    assert "TransFileComponent" not in inspect.getsource(rollback_flow.RedisRollbackFlow._deploy_proxy)
