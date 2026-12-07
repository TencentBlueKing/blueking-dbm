# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import base64
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.db_meta.enums import ClusterType, DataStructureStatus
from backend.db_meta.models import Cluster
from backend.db_services.redis.rollback.constants import ROLLBACK_VERSION, SELECT_MODE_BY_IDENTIFY
from backend.db_services.redis.rollback.credentials import rollback_temp_password
from backend.db_services.redis.rollback.models import TbTendisRollbackTasks
from backend.db_services.redis.rollback.shards import ShardRef
from backend.flow.consts import ConfigFileEnum, ConfigTypeEnum, MySQLPrivComponent, UserName
from backend.flow.engine.bamboo.scene.redis.redis_rollback.flow import RedisRollbackFlow
from backend.flow.engine.bamboo.scene.redis.redis_rollback.plan import (
    DestHost,
    FullBackupRef,
    RollbackItem,
    RollbackPlan,
)
from backend.flow.utils.base.payload_handler import PayloadHandler
from backend.flow.utils.redis.redis_act_playload import RedisActPayload
from backend.flow.utils.redis.redis_db_meta import RedisDBMeta
from backend.ticket.builders.redis.redis_rollback import RedisRollbackResourceParamBuilder


def _make_plan(
    cluster_id: int = 9901,
    immute_domain: str = "deleted.cache.example.db",
    cluster_type: str = ClusterType.TendisTwemproxyRedisInstance.value,
    db_version: str = "Redis-6",
    bk_cloud_region: str = "ap-shenzhen",
    bk_cloud_id: int = 0,
    bk_biz_id: int = 3,
) -> RollbackPlan:
    return RollbackPlan(
        cluster_id=cluster_id,
        immute_domain=immute_domain,
        cluster_type=cluster_type,
        tendis_type="RedisInstance",
        bk_cloud_id=bk_cloud_id,
        bk_biz_id=bk_biz_id,
        db_version=db_version,
        proxy_port=50000,
        select_mode=SELECT_MODE_BY_IDENTIFY,
        recover_at=datetime(2026, 1, 1, 1, 0, tzinfo=timezone.utc),
        backup_identify="20260101-01",
        bk_cloud_region=bk_cloud_region,
        items=[
            RollbackItem(
                shard=ShardRef(shard_value="0-419999", current_master="1.1.1.1:30000"),
                source_ip="1.1.1.1",
                source_port=30000,
                source_is_current=True,
                dest_ip="2.2.2.2",
                dest_port=30000,
                full_files=[
                    FullBackupRef(
                        task_id="t1",
                        file_name="full-1.1.1.1-30000.rdb",
                        size=1024,
                        source_ip="1.1.1.1",
                        source_port=30000,
                        shard_value="0-419999",
                        backup_identify="20260101-01",
                        backup_begin_time="2026-01-01 00:00:00",
                        backup_end_time="2026-01-01 01:00:00",
                        round_key="r1",
                    )
                ],
            )
        ],
        dest_hosts=[DestHost(ip="2.2.2.2", ports=[30000], task_ids=["t1"], download_bytes=1024, unpacked_bytes=2048)],
    )


def _priv_items(redis_pwd: str, proxy_pwd: str, admin_pwd: str) -> dict:
    encode = lambda v: base64.b64encode(v.encode("utf-8")).decode("utf-8")  # noqa: E731
    return {
        "items": [
            {
                "username": UserName.REDIS_DEFAULT.value,
                "component": MySQLPrivComponent.REDIS.value,
                "password": encode(redis_pwd),
            },
            {
                "username": UserName.REDIS_DEFAULT.value,
                "component": MySQLPrivComponent.REDIS_PROXY.value,
                "password": encode(proxy_pwd),
            },
            {
                "username": UserName.REDIS_DEFAULT.value,
                "component": MySQLPrivComponent.REDIS_PROXY_ADMIN.value,
                "password": encode(admin_pwd),
            },
        ]
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    "cluster_id,bk_cloud_region,bk_cloud_id,expected_location_spec",
    [
        (9902, "ap-shanghai", 2, {"bk_cloud_region": "ap-shanghai"}),
        (9903, "", 1, None),
    ],
)
def test_resource_param_builder_uses_plan_when_source_cluster_deleted(
    cluster_id, bk_cloud_region, bk_cloud_id, expected_location_spec
):
    plan = _make_plan(cluster_id=cluster_id, bk_cloud_region=bk_cloud_region, bk_cloud_id=bk_cloud_id, bk_biz_id=3)
    plan_id = plan.save()
    assert not Cluster.objects.filter(id=cluster_id).exists()

    ticket = SimpleNamespace(bk_biz_id=3, details={})
    builder = RedisRollbackResourceParamBuilder(ticket)
    builder.ticket_data = {
        "infos": [
            {
                "cluster_id": cluster_id,
                "plan_id": plan_id,
                "resource_spec": {"redis": {"spec_id": 1, "count": 1}},
            }
        ]
    }
    builder.format()

    info = builder.ticket_data["infos"][0]
    assert info["bk_cloud_id"] == bk_cloud_id
    assert info["bk_biz_id"] == 3
    assert info["resource_spec"]["redis"]["location_spec"] == expected_location_spec


@pytest.mark.django_db
def test_flow_builds_from_plan_when_source_cluster_deleted():
    plan = _make_plan(cluster_id=9904, bk_cloud_region="ap-shenzhen")
    plan_id = plan.save()
    assert not Cluster.objects.filter(id=9904).exists()

    info = {
        "cluster_id": 9904,
        "plan_id": plan_id,
        "redis": [{"ip": "2.2.2.2"}],
        "resource_spec": {"redis": {"id": 1, "spec_id": 1, "count": 1}},
    }
    flow = RedisRollbackFlow(
        root_id="root-deleted-cluster",
        data={"uid": 55, "bk_biz_id": 3, "created_by": "admin", "ticket_type": "REDIS_ROLLBACK", "infos": [info]},
    )

    file_list_mock = MagicMock()
    file_list_mock.redis_base.return_value = []
    file_list_mock.redis_cluster_apply_backend.return_value = []
    file_list_mock.redis_cluster_apply_proxy.return_value = []

    with patch(
        "backend.flow.engine.bamboo.scene.redis.redis_rollback.flow.confirm_backup_tasks", return_value={}
    ), patch(
        "backend.flow.engine.bamboo.scene.redis.redis_rollback.flow.GetFileList", return_value=file_list_mock
    ), patch(
        "backend.flow.engine.bamboo.scene.redis.redis_rollback.flow.PayloadHandler.redis_get_os_account",
        return_value={"os_user": "mysql", "os_password": "os"},
    ), patch(
        "backend.flow.engine.bamboo.scene.redis.redis_rollback.flow.AppCache.get_app_attr", return_value="app"
    ):
        sub_process = flow.build_cluster_rollback(info)

    assert sub_process is not None


def test_password_by_cluster_meta_falls_back_to_dbconfig_without_cluster():
    with patch(
        "backend.flow.utils.base.payload_handler.DBPrivManagerApi.get_password",
        return_value={"items": []},
    ), patch(
        "backend.flow.utils.base.payload_handler.DBConfigApi.query_conf_item",
        side_effect=[
            {"content": {"password": "proxy-from-dbconfig", "predixy_admin_passwd": "admin-from-dbconfig"}},
            {"content": {"requirepass": "redis-from-dbconfig"}},
        ],
    ):
        passwords = PayloadHandler.redis_get_password_by_cluster_meta(
            cluster_id=9905,
            bk_cloud_id=0,
            bk_biz_id=3,
            immute_domain="deleted.cache.example.db",
            cluster_type=ClusterType.TendisTwemproxyRedisInstance.value,
            major_version="Redis-6",
        )

    assert passwords == {
        "redis_password": "redis-from-dbconfig",
        "redis_proxy_password": "proxy-from-dbconfig",
        "redis_proxy_admin_password": "admin-from-dbconfig",
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    "src_redis_pwd,src_proxy_pwd,src_admin_pwd,bill_id",
    [
        ("src-redis-secret", "src-proxy-secret", "src-admin-secret", 77),
        ("", "", "", 78),
    ],
)
def test_runtime_payloads_and_task_record_succeed_after_source_cluster_deleted(
    src_redis_pwd, src_proxy_pwd, src_admin_pwd, bill_id
):
    """End-to-end runtime check: restore, dbmon, proxy, and construction record all succeed with no live Cluster."""
    plan = _make_plan(
        cluster_id=9906,
        immute_domain="deleted.e2e.example.db",
        cluster_type=ClusterType.TendisTwemproxyRedisInstance.value,
        db_version="Redis-6",
        bk_cloud_region="ap-shenzhen",
    )
    plan_id = plan.save(ticket_id=bill_id)
    assert not Cluster.objects.filter(id=9906).exists()

    expected_redis_pwd = rollback_temp_password(src_redis_pwd, plan_id)
    expected_proxy_pwd = rollback_temp_password(src_proxy_pwd, plan_id)
    expected_admin_pwd = rollback_temp_password(src_admin_pwd, plan_id)

    pkg = SimpleNamespace(name="pkg.tar.gz", md5="abc123")
    builder = RedisActPayload.__new__(RedisActPayload)
    builder.bk_biz_id = "3"
    builder.namespace = plan.cluster_type
    builder.proxy_version = ConfigFileEnum.Twemproxy
    builder.tools_pkg = pkg
    builder.redis_modules_pkg = pkg
    builder.redis_pkg = pkg
    builder.cluster = {
        "cluster_id": plan.cluster_id,
        "bk_biz_id": plan.bk_biz_id,
        "bk_cloud_id": plan.bk_cloud_id,
        "immute_domain": plan.immute_domain,
        "domain_name": plan.immute_domain,
        "cluster_type": plan.cluster_type,
        "proxy_port": plan.proxy_port,
    }

    def _fake_dbconfig(params):
        if params["conf_type"] == ConfigTypeEnum.DBConf:
            return {"content": {"databases": "2", "loadmodule": "redisjson", "requirepass": ""}}
        if params["conf_type"] == ConfigTypeEnum.ProxyConf:
            return {"content": {"timeout": "0", "password": "", "redis_password": "", "predixy_admin_passwd": ""}}
        return {"content": {"cron": "0 5 * * *"}}

    priv_resp = _priv_items(src_redis_pwd, src_proxy_pwd, src_admin_pwd) if src_redis_pwd else {"items": []}

    with patch(
        "backend.flow.utils.base.payload_handler.DBPrivManagerApi.get_password",
        return_value=priv_resp,
    ), patch(
        "backend.flow.utils.base.payload_handler.DBConfigApi.query_conf_item",
        side_effect=_fake_dbconfig,
    ), patch(
        "backend.flow.utils.redis.redis_act_playload.DBConfigApi.query_conf_item",
        side_effect=_fake_dbconfig,
    ), patch(
        "backend.flow.utils.redis.redis_act_playload.get_redis_package_v2_release",
        return_value=pkg,
    ), patch(
        "backend.flow.utils.redis.redis_act_playload.get_redis_modules_detail",
        return_value=[{"major_version": "Redis-6", "module_name": "redisjson", "so_file": "rejson.so"}],
    ), patch(
        "backend.flow.utils.redis.redis_act_playload.list_nginx_addrs",
        return_value=["1.1.1.9:80"],
    ), patch(
        "backend.flow.utils.redis.redis_act_playload.get_dbmon_maxmemory_config_by_cluster_meta",
        return_value={"enable": True},
    ), patch(
        "backend.flow.utils.redis.redis_act_playload.RedisActPayload.get_bkdbmon_payload_header",
        return_value={
            "redis_fullbackup": {"cron": "0 1 * * *"},
            "redis_binlogbackup": {"cron": "0 2 * * *"},
            "redis_heartbeat": {"cron": "*/1 * * * *"},
            "redis_monitor": {"cron": "*/1 * * * *"},
            "redis_keylife": {"cron": "0 3 * * *"},
            "redis_maxmemory_set": {},
        },
    ):
        # 1. Restore payload
        restore = builder.redis_rollback_payload(
            ip="2.2.2.2",
            params={
                "plan_id": plan_id,
                "dest_ip": "2.2.2.2",
                "dest_dir": "",
                "immute_domain": plan.immute_domain,
                "cluster_type": plan.cluster_type,
                "db_version": plan.db_version,
            },
        )["payload"]
        assert restore["install"]["password"] == expected_redis_pwd
        assert restore["install"]["redis_conf_configs"]["requirepass"] == expected_redis_pwd
        assert restore["install"]["databases"] == 2
        assert restore["install"]["load_modules_detail"] == [
            {"major_version": "Redis-6", "module_name": "redisjson", "so_file": "rejson.so"}
        ]

        # 2. Dbmon payload
        dbmon = builder.redis_rollback_dbmon_payload(
            params={
                "servers": [
                    {
                        "bk_biz_id": str(plan.bk_biz_id),
                        "bk_cloud_id": plan.bk_cloud_id,
                        "cluster_domain": plan.immute_domain,
                        "cluster_type": plan.cluster_type,
                    }
                ]
            }
        )["payload"]
        assert dbmon["nginx_addrs"] == ["1.1.1.9:80"]
        assert dbmon["redis_maxmemory_set"] == {"enable": True}
        assert dbmon["redis_heartbeat"]["cron"] == "*/1 * * * *"
        for disabled_job in ("redis_fullbackup", "redis_binlogbackup", "redis_keylife", "redis_monitor"):
            assert dbmon[disabled_job]["cron"] == ""

        # 3. Twemproxy & Predixy payloads (v2 path)
        twem = builder.rollback_twemproxy_payload(
            ip="2.2.2.2",
            params={"servers": ["2.2.2.2:30000 admin 0-419999 1"], "temp_password_plan_id": plan_id},
        )["payload"]
        assert twem["redis_password"] == expected_redis_pwd
        assert twem["password"] == expected_proxy_pwd

        builder.proxy_version = ConfigFileEnum.Predixy
        predixy = builder.rollback_predixy_payload(
            ip="2.2.2.2",
            params={"servers": ["2.2.2.2:30000"], "temp_password_plan_id": plan_id},
        )["payload"]
        assert predixy["redispasswd"] == expected_redis_pwd
        assert predixy["predixypasswd"] == expected_proxy_pwd
        assert predixy["predixyadminpasswd"] == expected_admin_pwd

        # 4. Construction record write
        meta = RedisDBMeta(
            {"created_by": "admin", "uid": bill_id, "bk_biz_id": plan.bk_biz_id},
            {
                "domain_name": plan.immute_domain,
                "bk_cloud_id": plan.bk_cloud_id,
                "prod_cluster_type": plan.cluster_type,
                "prod_cluster": plan.immute_domain,
                "prod_cluster_id": plan.cluster_id,
                "specification": {},
                "prod_instance_range": ["1.1.1.1:30000"],
                "temp_cluster_type": plan.cluster_type,
                "temp_instance_range": ["2.2.2.2:30000"],
                "temp_cluster_proxy": "2.2.2.2:50000",
                "prod_temp_instance_pairs": [["1.1.1.1:30000", "2.2.2.2:30000"]],
                "host_count": 1,
                "recovery_time_point": "2026-01-01T01:00:00+00:00",
                "status": DataStructureStatus.COMPLETED,
                "rollback_version": ROLLBACK_VERSION,
                "rollback_mode": plan.select_mode,
                "backup_identify": plan.backup_identify,
                "rollback_detail": plan.to_rollback_detail(plan_id),
                "plan_id": plan_id,
            },
        )
        meta.data_construction_tasks_operate()

    record = TbTendisRollbackTasks.objects.get(related_rollback_bill_id=str(bill_id))
    assert base64.b64decode(record.temp_redis_password.strip("b'")).decode("utf-8") == expected_redis_pwd
    assert base64.b64decode(record.temp_proxy_password.strip("b'")).decode("utf-8") == expected_proxy_pwd
