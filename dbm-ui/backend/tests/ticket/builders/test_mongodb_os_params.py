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

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.db_package.exceptions import PackageNotExistException
from backend.db_package.models import Package
from backend.db_services.ipchooser.constants import BkOsType
from backend.flow.consts import MediumEnum
from backend.tests.mock_data import constant
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.mongodb.base import BaseMongoDBOperateResourceParamBuilder
from backend.ticket.builders.mongodb.mongo_restore import MongoDBRestoreResourceParamBuilder
from backend.ticket.constants import TicketType

pytestmark = pytest.mark.django_db

_AUDIT = {"creator": "admin", "updater": "admin"}


def _make_mongodb_package(
    version: str,
    permit_os: list,
    permit_os_type: str = BkOsType.LINUX.value,
    enable: bool = True,
) -> Package:
    raw = version.removeprefix("mongodb-")
    return Package.objects.create(
        name=f"mongodb-linux-x86_64-{raw}.tgz",
        version=f"mongodb-{raw}",
        pkg_type=MediumEnum.MongoDB.value,
        db_type=DBType.MongoDB.value,
        path=f"/pkg/mongodb-linux-x86_64-{raw}.tgz",
        size=1,
        md5="abc",
        enable=enable,
        permit_os=permit_os,
        permit_os_type=permit_os_type,
        **_AUDIT,
    )


def _make_cluster(name: str, cluster_type: str, major_version: str) -> Cluster:
    return Cluster.objects.create(
        name=name,
        bk_biz_id=constant.BK_BIZ_ID,
        cluster_type=cluster_type,
        major_version=major_version,
        immute_domain=f"{name}.mongodb.db",
        region="default",
        **_AUDIT,
    )


def _make_ticket(details: dict, bk_biz_id: int = constant.BK_BIZ_ID):
    return SimpleNamespace(
        id=1,
        bk_biz_id=bk_biz_id,
        creator="admin",
        ticket_type=TicketType.MONGODB_SHARD_APPLY,
        group=DBType.MongoDB.value,
        details=details,
    )


def _run_get_params(builder):
    with patch.object(builder, "validate_spec"):
        return builder.get_params()


class TestMongoDBTicketResourceOsParams:
    def test_shard_apply_fills_os_params_by_db_version(self):
        """分片集群部署：顶层 resource_spec 按 db_version（major.minor 选最高 patch）填充 os_type 与 os_names。"""
        _make_mongodb_package("8.0.4", ["tlinux-3.2"])
        _make_mongodb_package("8.0.12", ["tlinux-4", "tlinux-4.4"])

        builder_cls = BuilderFactory.registry[TicketType.MONGODB_SHARD_APPLY].resource_apply_builder
        ticket = _make_ticket(
            {
                "db_version": "mongodb-8.0",
                "disaster_tolerance_level": "NONE",
                "shard_machine_group": 2,
                "resource_spec": {
                    "mongos": {"spec_id": 1, "count": 2, "affinity": "NONE"},
                    "mongo_config": {"spec_id": 2, "count": 3, "affinity": "NONE"},
                    "mongodb": {"spec_id": 3, "count": 6, "affinity": "NONE"},
                },
            }
        )
        params = _run_get_params(builder_cls(ticket))

        for role in ("mongos", "mongo_config", "mongodb_nodes_0", "mongodb_nodes_1"):
            spec = params["resource_spec"][role]
            assert spec["os_type"] == BkOsType.LINUX.value
            assert spec["os_names"] == ["tlinux-4", "tlinux-4.4"]
            assert "os_names_exclude" not in spec

    def test_replicaset_apply_uses_top_level_db_version_for_infos(self):
        """副本集部署：infos 内无 db_version/cluster_id，应从顶层 db_version 解析介质包。"""
        _make_mongodb_package("7.0.14", ["tlinux-2.6", "tlinux-3.2"])

        builder_cls = BuilderFactory.registry[TicketType.MONGODB_REPLICASET_APPLY].resource_batch_apply_builder
        ticket = _make_ticket(
            {
                "db_version": "mongodb-7.0",
                "infos": [
                    {"resource_spec": {"mongo_machine_set": {"spec_id": 1, "count": 3, "affinity": "NONE"}}},
                    {"resource_spec": {"mongo_machine_set": {"spec_id": 1, "count": 3, "affinity": "NONE"}}},
                ],
            }
        )
        params = _run_get_params(builder_cls(ticket))

        for info in params["infos"]:
            spec = info["resource_spec"]["mongo_machine_set"]
            assert spec["os_type"] == BkOsType.LINUX.value
            assert spec["os_names"] == ["tlinux-2.6", "tlinux-3.2"]
            assert "os_names_exclude" not in spec

    def test_legacy_version_exact_match_and_no_exclude_logic(self):
        """7.0 精确全版本匹配（含 enable=False 存量包），且不再注入旧的 os_names_exclude。"""
        _make_mongodb_package("7.0.12", [], enable=False)
        cluster = _make_cluster("rs-70", ClusterType.MongoReplicaSet.value, "mongodb-7.0.12")

        builder_cls = BuilderFactory.registry[TicketType.MONGODB_REPLICASET_MIGRATE].resource_batch_apply_builder
        ticket = _make_ticket(
            {
                "infos": [
                    {
                        "cluster_ids": [cluster.id],
                        "resource_spec": {"mongodb": {"spec_id": 1, "count": 3}},
                    }
                ]
            }
        )
        params = _run_get_params(builder_cls(ticket))

        spec = params["infos"][0]["resource_spec"]["mongodb"]
        assert spec["os_type"] == BkOsType.LINUX.value
        assert "os_names" not in spec
        assert "os_names_exclude" not in spec

    def test_scale_updown_prefers_info_db_version_over_cluster_major_version(self):
        """容量变更：info.db_version 优先于 cluster.major_version。"""
        _make_mongodb_package("6.0.10", ["tlinux-2.6"])
        _make_mongodb_package("8.0.12", ["tlinux-4", "tlinux-4.4"])
        cluster = _make_cluster("shard-60", ClusterType.MongoShardedCluster.value, "mongodb-6.0.10")

        builder_cls = BuilderFactory.registry[TicketType.MONGODB_SCALE_UPDOWN].resource_batch_apply_builder
        ticket = _make_ticket(
            {
                "infos": [
                    {
                        "cluster_id": cluster.id,
                        "db_version": "mongodb-8.0.12",
                        "shards_num": 1,
                        "shard_machine_group": 1,
                        "shard_node_count": 3,
                        "resource_spec": {"mongodb": {"spec_id": 1, "count": 3}},
                    }
                ]
            }
        )
        params = _run_get_params(builder_cls(ticket))

        spec = params["infos"][0]["resource_spec"]["mongodb_nodes_0"]
        assert spec["os_type"] == BkOsType.LINUX.value
        assert spec["os_names"] == ["tlinux-4", "tlinux-4.4"]

    def test_add_mongos_uses_cluster_major_version(self):
        """扩容 mongos：infos 中按 cluster_id 查 cluster.major_version 解析介质包。"""
        _make_mongodb_package("8.0.12", ["tlinux-4"])
        cluster = _make_cluster("shard-80", ClusterType.MongoShardedCluster.value, "mongodb-8.0.12")

        builder_cls = BuilderFactory.registry[TicketType.MONGODB_ADD_MONGOS].resource_batch_apply_builder
        ticket = _make_ticket(
            {
                "infos": [
                    {
                        "cluster_id": cluster.id,
                        "role": "mongos",
                        "resource_spec": {"mongos": {"spec_id": 1, "count": 2}},
                    }
                ]
            }
        )
        params = _run_get_params(builder_cls(ticket))

        spec = params["infos"][0]["resource_spec"]["mongos"]
        assert spec["os_type"] == BkOsType.LINUX.value
        assert spec["os_names"] == ["tlinux-4"]

    def test_pitr_restore_fills_apply_details_os_params(self):
        """定点恢复：format 将 ticket_data 切换为 apply_details，分片与副本集模式均正确写入 OS 参数。"""
        _make_mongodb_package("8.0.12", ["tlinux-4"])

        # 分片模式：顶层 resource_spec
        shard_ticket = _make_ticket(
            {
                "cluster_type": ClusterType.MongoShardedCluster.value,
                "apply_details": {
                    "cluster_type": ClusterType.MongoShardedCluster.value,
                    "db_version": "mongodb-8.0.12",
                    "shard_machine_group": 1,
                    "resource_spec": {
                        "mongos": {"spec_id": 1, "count": 2},
                        "mongo_config": {"spec_id": 2, "count": 3},
                        "mongodb": {"spec_id": 3, "count": 1},
                    },
                },
            }
        )
        shard_params = _run_get_params(MongoDBRestoreResourceParamBuilder(shard_ticket))
        for role in ("mongos", "mongo_config", "mongodb_nodes_0"):
            assert shard_params["resource_spec"][role]["os_type"] == BkOsType.LINUX.value
            assert shard_params["resource_spec"][role]["os_names"] == ["tlinux-4"]

        # 副本集模式：infos + 顶层 db_version
        rs_ticket = _make_ticket(
            {
                "cluster_type": ClusterType.MongoReplicaSet.value,
                "apply_details": {
                    "cluster_type": ClusterType.MongoReplicaSet.value,
                    "db_version": "mongodb-8.0.12",
                    "infos": [{"resource_spec": {"mongodb": {"spec_id": 3, "count": 1}}}],
                },
            }
        )
        rs_params = _run_get_params(MongoDBRestoreResourceParamBuilder(rs_ticket))
        assert rs_params["infos"][0]["resource_spec"]["mongodb"]["os_type"] == BkOsType.LINUX.value
        assert rs_params["infos"][0]["resource_spec"]["mongodb"]["os_names"] == ["tlinux-4"]

    def test_empty_permit_os_type_does_not_inject_any_os_constraint(self):
        """介质包未设置 permit_os_type 与 permit_os 时不写入任何 OS 过滤字段。"""
        _make_mongodb_package("7.0.14", [], permit_os_type="")
        builder_cls = BuilderFactory.registry[TicketType.MONGODB_SHARD_APPLY].resource_apply_builder
        ticket = _make_ticket(
            {
                "db_version": "mongodb-7.0.14",
                "disaster_tolerance_level": "NONE",
                "shard_machine_group": 1,
                "resource_spec": {
                    "mongos": {"spec_id": 1, "count": 2, "affinity": "NONE"},
                    "mongo_config": {"spec_id": 2, "count": 3, "affinity": "NONE"},
                    "mongodb": {"spec_id": 3, "count": 3, "affinity": "NONE"},
                },
            }
        )
        params = _run_get_params(builder_cls(ticket))

        for role in ("mongos", "mongo_config", "mongodb_nodes_0"):
            assert "os_type" not in params["resource_spec"][role]
            assert "os_names" not in params["resource_spec"][role]

    def test_manual_hosts_role_is_skipped(self):
        """手动选机（含 hosts）角色不写入 os_type/os_names。"""
        _make_mongodb_package("8.0.12", ["tlinux-4"])
        cluster = _make_cluster("rs-manual", ClusterType.MongoReplicaSet.value, "mongodb-8.0.12")

        builder_cls = BuilderFactory.registry[TicketType.MONGODB_REPLICASET_MIGRATE].resource_batch_apply_builder
        ticket = _make_ticket(
            {
                "infos": [
                    {
                        "cluster_ids": [cluster.id],
                        "resource_spec": {"mongodb": {"hosts": [{"ip": "127.0.0.1"}]}},
                    }
                ]
            }
        )
        params = _run_get_params(builder_cls(ticket))

        spec = params["infos"][0]["resource_spec"]["mongodb"]
        assert "os_type" not in spec
        assert "os_names" not in spec

    def test_deinstall_without_resource_spec_is_noop(self):
        """无 resource_spec 的下架单据应安全跳过，不查包也不报错。"""
        for ticket_type in (TicketType.MONGODB_INSTANCE_DEINSTALL, TicketType.MONGODB_DEFERRED_DEINSTALL):
            builder_cls = BuilderFactory.registry[ticket_type].resource_apply_builder
            if builder_cls is None:
                continue
            ticket = _make_ticket({"infos": [{"ip": "127.0.0.1", "bk_cloud_id": 0}]})
            params = _run_get_params(builder_cls(ticket))
            assert "resource_spec" not in params["infos"][0]

    def test_raises_when_package_missing(self):
        """找不到对应 MongoDB 介质包时抛出 PackageNotExistException。"""
        builder_cls = BuilderFactory.registry[TicketType.MONGODB_SHARD_APPLY].resource_apply_builder
        ticket = _make_ticket(
            {
                "db_version": "mongodb-9.9",
                "disaster_tolerance_level": "NONE",
                "shard_machine_group": 1,
                "resource_spec": {
                    "mongos": {"spec_id": 1, "count": 2, "affinity": "NONE"},
                    "mongo_config": {"spec_id": 2, "count": 3, "affinity": "NONE"},
                    "mongodb": {"spec_id": 3, "count": 3, "affinity": "NONE"},
                },
            }
        )
        with pytest.raises(PackageNotExistException):
            _run_get_params(builder_cls(ticket))

    def test_all_mongodb_apply_tickets_accounted_for(self):
        """确保 MongoDB 所有已注册的资源申请单据除 MONGODB_DTS（mongoshake 执行机）外均继承基类并接入 OS 过滤。"""
        excluded = {TicketType.MONGODB_DTS}
        for ticket_type, builder_cls in BuilderFactory.registry.items():
            if getattr(builder_cls, "group", None) != DBType.MongoDB.value:
                continue
            res_builder = builder_cls.resource_apply_builder or builder_cls.resource_batch_apply_builder
            if not res_builder:
                continue
            if ticket_type in excluded:
                assert not issubclass(res_builder, BaseMongoDBOperateResourceParamBuilder)
            else:
                assert issubclass(
                    res_builder, BaseMongoDBOperateResourceParamBuilder
                ), f"{ticket_type} 未继承 BaseMongoDBOperateResourceParamBuilder"
