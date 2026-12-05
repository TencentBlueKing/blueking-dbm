# -*- coding: utf-8 -*-
"""redis__switch_precheck_4_scene / redis__switch_4_scene payload 构造测试"""
import pytest

from backend.db_meta.enums import ClusterType
from backend.flow.utils.redis import redis_act_playload as mod
from backend.flow.utils.redis.redis_act_playload import RedisActPayload


def _new_payload_builder():
    builder = object.__new__(RedisActPayload)
    builder.ticket_data = {"bk_biz_id": 100, "ticket_type": "REDIS_VERSION_UPDATE_ONLINE"}
    builder.cluster = {}
    builder.bk_biz_id = "100"
    return builder


def _mock_cluster_meta(cluster_type: str, domain: str):
    return {
        "bk_biz_id": 100,
        "immute_domain": domain,
        "cluster_type": cluster_type,
        "major_version": "Tendisplus-3.1",
        "twemproxy_status_set": ["1.1.1.1:50000:running", "2.2.2.2:50000:running"],
        "redis_master_set": ["1.1.1.1:30000 0-209999"],
    }


def _mock_switch_params(cluster_type: str, domain: str):
    return {
        "cluster_id": 42,
        "immute_domain": domain,
        "cluster_type": cluster_type,
        "switch_info": [{"master": {"ip": "1.1.1.1", "port": 30000}, "slave": {"ip": "2.2.2.2", "port": 30000}}],
        "switch_condition": {"is_check_sync": True, "can_write_before_switch": True},
    }


@pytest.mark.parametrize("method_name", ["redis__switch_precheck_4_scene", "redis__switch_4_scene"])
def test_switch_payload_passes_proxy_admin_pass_for_predixy_tendisplus_instance(monkeypatch, method_name):
    domain = "predixy-tp-inst.test.db"
    cluster_type = ClusterType.TendisPredixyTendisplusInstance.value
    monkeypatch.setattr(
        mod.nosqlcomm.other, "get_cluster_detail", lambda cluster_id: [_mock_cluster_meta(cluster_type, domain)]
    )
    monkeypatch.setattr(
        mod.PayloadHandler,
        "redis_get_password_by_domain",
        staticmethod(
            lambda d: {
                "redis_proxy_password": "proxy-user-pwd",
                "redis_proxy_admin_password": "proxy-admin-pwd",
                "redis_password": "storage-pwd",
            }
        ),
    )
    monkeypatch.setattr(mod, "get_cache_backup_mode", lambda bk_biz_id, cluster_id: "")

    builder = _new_payload_builder()
    result = getattr(builder, method_name)(params=_mock_switch_params(cluster_type, domain))

    cluster_meta = result["payload"]["cluster_meta"]
    assert cluster_meta["cluster_type"] == cluster_type
    assert cluster_meta["proxy_pass"] == "proxy-user-pwd"
    assert cluster_meta["proxy_admin_pass"] == "proxy-admin-pwd"
    assert cluster_meta["storage_pass"] == "storage-pwd"
    assert cluster_meta["twemproxy_status_set"] == ["1.1.1.1:50000:running", "2.2.2.2:50000:running"]


@pytest.mark.parametrize("method_name", ["redis__switch_precheck_4_scene", "redis__switch_4_scene"])
@pytest.mark.parametrize("admin_val", [None, ""])
def test_switch_payload_twemproxy_defaults_empty_proxy_admin_pass(monkeypatch, method_name, admin_val):
    domain = "twemproxy-cache.test.db"
    cluster_type = ClusterType.TendisTwemproxyRedisInstance.value
    monkeypatch.setattr(
        mod.nosqlcomm.other, "get_cluster_detail", lambda cluster_id: [_mock_cluster_meta(cluster_type, domain)]
    )
    passwd_map = {"redis_proxy_password": "twem-pwd", "redis_password": "storage-pwd"}
    if admin_val is not None:
        passwd_map["redis_proxy_admin_password"] = admin_val
    else:
        passwd_map["redis_proxy_admin_password"] = None
    monkeypatch.setattr(mod.PayloadHandler, "redis_get_password_by_domain", staticmethod(lambda d: passwd_map))
    monkeypatch.setattr(mod, "get_cache_backup_mode", lambda bk_biz_id, cluster_id: "")

    builder = _new_payload_builder()
    result = getattr(builder, method_name)(params=_mock_switch_params(cluster_type, domain))

    cluster_meta = result["payload"]["cluster_meta"]
    assert cluster_meta["proxy_pass"] == "twem-pwd"
    assert cluster_meta["proxy_admin_pass"] == ""
    assert cluster_meta["storage_pass"] == "storage-pwd"


@pytest.mark.parametrize("method_name", ["redis__switch_precheck_4_scene", "redis__switch_4_scene"])
def test_switch_payload_redis_instance_keeps_defaults(monkeypatch, method_name):
    domain = "redis-inst.test.db"
    cluster_type = ClusterType.RedisInstance.value
    monkeypatch.setattr(
        mod.nosqlcomm.other, "get_cluster_detail", lambda cluster_id: [_mock_cluster_meta(cluster_type, domain)]
    )
    monkeypatch.setattr(
        mod.PayloadHandler,
        "redis_get_password_by_domain",
        staticmethod(lambda d: {"redis_password": "storage-pwd"}),
    )
    monkeypatch.setattr(mod, "get_cache_backup_mode", lambda bk_biz_id, cluster_id: "")

    builder = _new_payload_builder()
    result = getattr(builder, method_name)(params=_mock_switch_params(cluster_type, domain))

    cluster_meta = result["payload"]["cluster_meta"]
    assert cluster_meta["proxy_pass"] == "<"
    assert cluster_meta["proxy_admin_pass"] == ""
    assert cluster_meta["storage_pass"] == "storage-pwd"
