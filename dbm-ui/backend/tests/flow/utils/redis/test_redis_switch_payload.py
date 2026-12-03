# -*- coding: utf-8 -*-
"""redis__switch_precheck_4_scene / redis__switch_4_scene payload 构造测试"""
import pytest

from backend.db_meta.enums import ClusterType
from backend.flow.utils.redis import redis_act_playload as mod
from backend.flow.utils.redis.redis_act_playload import RedisActPayload


@pytest.mark.parametrize("method_name", ["redis__switch_precheck_4_scene", "redis__switch_4_scene"])
@pytest.mark.parametrize(
    "cluster_type,passwd_map,want_proxy_pass,want_admin_pass",
    [
        (
            ClusterType.TendisPredixyTendisplusInstance.value,
            {
                "redis_proxy_password": "proxy-pwd",
                "redis_proxy_admin_password": "admin-pwd",
                "redis_password": "s-pwd",
            },
            "proxy-pwd",
            "admin-pwd",
        ),
        (
            ClusterType.TendisTwemproxyRedisInstance.value,
            {"redis_proxy_password": "twem-pwd", "redis_proxy_admin_password": None, "redis_password": "s-pwd"},
            "twem-pwd",
            "",
        ),
        (
            ClusterType.RedisInstance.value,
            {"redis_password": "s-pwd"},
            "<",
            "",
        ),
    ],
)
def test_switch_payload_proxy_admin_pass(
    monkeypatch, method_name, cluster_type, passwd_map, want_proxy_pass, want_admin_pass
):
    domain = "switch.test.db"
    monkeypatch.setattr(
        mod.nosqlcomm.other,
        "get_cluster_detail",
        lambda cluster_id: [
            {
                "bk_biz_id": 100,
                "immute_domain": domain,
                "cluster_type": cluster_type,
                "major_version": "Tendisplus-3.1",
                "twemproxy_status_set": ["1.1.1.1:50000:running"],
                "redis_master_set": ["1.1.1.1:30000 0-209999"],
            }
        ],
    )
    monkeypatch.setattr(mod.PayloadHandler, "redis_get_password_by_domain", staticmethod(lambda d: passwd_map))
    monkeypatch.setattr(mod, "get_cache_backup_mode", lambda bk_biz_id, cluster_id: "")

    builder = object.__new__(RedisActPayload)
    builder.ticket_data, builder.cluster, builder.bk_biz_id = {"bk_biz_id": 100}, {}, "100"
    result = getattr(builder, method_name)(
        params={
            "cluster_id": 42,
            "immute_domain": domain,
            "cluster_type": cluster_type,
            "switch_info": [{"master": {"ip": "1.1.1.1", "port": 30000}, "slave": {"ip": "2.2.2.2", "port": 30000}}],
            "switch_condition": {"is_check_sync": True, "can_write_before_switch": True},
        }
    )

    meta = result["payload"]["cluster_meta"]
    assert meta["proxy_pass"] == want_proxy_pass
    assert meta["proxy_admin_pass"] == want_admin_pass
    assert meta["storage_pass"] == "s-pwd"
