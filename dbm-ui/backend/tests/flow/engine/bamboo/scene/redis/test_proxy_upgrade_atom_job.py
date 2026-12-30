# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import Mock

from backend.db_meta.enums import ClusterType
from backend.flow.engine.bamboo.scene.redis.atom_jobs import proxy_upgrade as mod
from backend.flow.utils.redis.redis_context_dataclass import ActKwargs, CommonContext


class _RecordingSubBuilder:
    def __init__(self, root_id, data):
        self.root_id = root_id
        self.data = data
        self.acts = []

    def add_act(self, act_name, act_component_code, kwargs=None, **extra):
        self.acts.append({"act_name": act_name, "act_component_code": act_component_code, "kwargs": kwargs or {}})

    def add_parallel_acts(self, acts_list):
        self.acts.extend(acts_list)

    def build_sub_process(self, sub_name):
        return {"sub_name": sub_name, "acts": self.acts}


def _make_sub_kwargs():
    kw = ActKwargs()
    kw.set_trans_data_dataclass = CommonContext.__name__
    kw.is_update_trans_data = True
    return kw


def test_proxy_upgrade_atom_job_with_preloaded_cluster_info_skips_orm_drs_and_plaintext_password(monkeypatch):
    monkeypatch.setattr(mod, "SubBuilder", _RecordingSubBuilder)
    monkeypatch.setattr(
        mod.Cluster.objects,
        "get",
        Mock(side_effect=AssertionError("Cluster.objects.get must not be called when cluster_info is preloaded")),
    )
    monkeypatch.setattr(
        mod,
        "get_cluster_info_by_id",
        Mock(side_effect=AssertionError("get_cluster_info_by_id must not be called when cluster_info is preloaded")),
    )
    monkeypatch.setattr(
        mod,
        "GetFileList",
        Mock(side_effect=AssertionError("GetFileList must not be called when file_list is provided")),
    )

    caller_sub_kwargs = _make_sub_kwargs()
    caller_sub_kwargs.bk_cloud_id = 0
    caller_sub_kwargs.cluster = {"sentinel": "unchanged"}
    caller_sub_kwargs.extend_attr = ["keep-me"]

    result = mod.ClusterProxysUpgradeAtomJob(
        root_id="root-1",
        ticket_data={"uid": "1", "bk_biz_id": 100},
        sub_kwargs=caller_sub_kwargs,
        param={
            "cluster_domain": "predixy.test.db",
            "target_ips": {"2.2.2.2", "2.2.2.1"},
            "upgrade_target": {"db_version_id": 12, "version_name": "predixy-1.6.0"},
            "cluster_info": {
                "cluster_id": 88,
                "bk_biz_id": 100,
                "bk_cloud_id": 3,
                "cluster_type": ClusterType.TendisPredixyRedisCluster.value,
                "cluster_port": 50000,
            },
            "file_list": ["/pkg/dbactuator.tar.gz", "/pkg/predixy-1.6.0.tar.gz"],
        },
    )

    # Caller's sub_kwargs must not be mutated in-place.
    assert caller_sub_kwargs.bk_cloud_id == 0
    assert caller_sub_kwargs.cluster == {"sentinel": "unchanged"}
    assert caller_sub_kwargs.file_list == []
    assert caller_sub_kwargs.exec_ip is None
    assert caller_sub_kwargs.get_redis_payload_func is None

    assert result["sub_name"].endswith("predixy-1.6.0")
    exec_acts = [a for a in result["acts"] if a["act_component_code"] == mod.ExecuteDBActuatorScriptComponent.code]
    assert [a["kwargs"]["exec_ip"] for a in exec_acts] == ["2.2.2.1", "2.2.2.2"]
    for act in exec_acts:
        cluster_kw = act["kwargs"]["cluster"]
        assert cluster_kw["cluster_id"] == 88
        assert cluster_kw["port"] == 50000
        assert "password" not in cluster_kw
        assert act["kwargs"]["bk_cloud_id"] == 3
        assert act["kwargs"]["extend_attr"] == ["keep-me"]
        assert act["kwargs"]["set_trans_data_dataclass"] == CommonContext.__name__


def test_proxy_upgrade_atom_job_legacy_caller_preserves_password_and_lookup(monkeypatch):
    monkeypatch.setattr(mod, "SubBuilder", _RecordingSubBuilder)
    fake_proxy = SimpleNamespace(machine=SimpleNamespace(ip="2.2.2.9"))
    fake_cluster = SimpleNamespace(
        id=99,
        bk_biz_id=100,
        bk_cloud_id=0,
        cluster_type=ClusterType.TendisTwemproxyRedisInstance.value,
        proxyinstance_set=SimpleNamespace(filter=lambda **kw: [fake_proxy]),
    )
    monkeypatch.setattr(mod.Cluster.objects, "get", lambda **kw: fake_cluster)
    monkeypatch.setattr(
        mod,
        "get_cluster_info_by_id",
        lambda bk_biz_id, cluster_id: {"cluster_port": 50001, "cluster_password": "legacy-secret"},
    )
    monkeypatch.setattr(
        mod,
        "GetFileList",
        lambda db_type: SimpleNamespace(
            redis_cluster_apply_proxy=lambda ct, target: ["/pkg/dbactuator.tar.gz", "/pkg/twemproxy.tar.gz"]
        ),
    )

    result = mod.ClusterProxysUpgradeAtomJob(
        root_id="root-2",
        ticket_data={"uid": "2", "bk_biz_id": 100},
        sub_kwargs=_make_sub_kwargs(),
        param={
            "cluster_domain": "twem.test.db",
            "upgrade_target": {"db_version_id": 15, "version_name": "twemproxy-0.4.1-v36"},
        },
    )

    exec_acts = [a for a in result["acts"] if a["act_component_code"] == mod.ExecuteDBActuatorScriptComponent.code]
    assert len(exec_acts) == 1
    assert exec_acts[0]["kwargs"]["exec_ip"] == "2.2.2.9"
    assert exec_acts[0]["kwargs"]["cluster"]["password"] == "legacy-secret"
    assert exec_acts[0]["kwargs"]["cluster"]["port"] == 50001
