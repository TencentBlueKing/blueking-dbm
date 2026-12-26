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

import pytest

from backend.configuration.constants import DBType
from backend.db_meta.enums import AccessLayer, ClusterType, InstanceRole, MachineType
from backend.db_meta.enums.version_phase import VersionPhase
from backend.db_meta.models import BKCity, Cluster, Machine, ProxyInstance
from backend.db_package.exceptions import PackageNotExistException
from backend.db_package.models import DBVersion, Distribution, Package, VersionSeries
from backend.db_services.ipchooser.constants import BkOsType
from backend.db_services.version.constants import PredixyVersion, TwemproxyVersion
from backend.flow.consts import MediumEnum
from backend.tests.mock_data import constant
from backend.ticket.builders import BuilderFactory, ResourceApplyParamBuilder
from backend.ticket.constants import TicketType

pytestmark = pytest.mark.django_db

_AUDIT = {"creator": "admin", "updater": "admin"}


def _make_redis_package(
    pkg_type: str,
    series_name: str,
    full_version: str,
    version_name: str,
    permit_os: list,
    permit_os_type: str = BkOsType.LINUX.value,
) -> Package:
    dist, _ = Distribution.objects.get_or_create(
        name=f"dist-{pkg_type}",
        db_type=DBType.Redis.value,
        pkg_type=pkg_type,
        defaults={"engine": "", **_AUDIT},
    )
    series, _ = VersionSeries.objects.get_or_create(distribution=dist, name=series_name, defaults={**_AUDIT})
    db_version = DBVersion.objects.create(
        full_version=full_version,
        name=version_name,
        version_series=series,
        phase=VersionPhase.RELEASE.value,
        distribution_id=dist.id,
        enable=True,
        **_AUDIT,
    )
    return Package.objects.create(
        name=f"{version_name}.tar.gz",
        version=series_name,
        pkg_type=pkg_type,
        db_type=DBType.Redis.value,
        path=f"/tmp/{version_name}.tar.gz",
        size=1,
        md5="abc",
        enable=True,
        db_version=db_version,
        permit_os=permit_os,
        permit_os_type=permit_os_type,
        **_AUDIT,
    )


def _make_cluster(name: str, cluster_type: str, major_version: str = "Redis-6") -> Cluster:
    return Cluster.objects.create(
        name=name,
        bk_biz_id=constant.BK_BIZ_ID,
        cluster_type=cluster_type,
        major_version=major_version,
        immute_domain=f"{name}.redis.db",
        region="default",
        **_AUDIT,
    )


def _attach_proxy(cluster: Cluster, ip: str, bk_host_id: int, machine_type: str = MachineType.PREDIXY.value):
    machine = Machine.objects.create(
        ip=ip,
        bk_biz_id=constant.BK_BIZ_ID,
        bk_host_id=bk_host_id,
        machine_type=machine_type,
        access_layer=AccessLayer.PROXY.value,
        bk_city=BKCity.objects.first(),
    )
    proxy = ProxyInstance.objects.create(
        machine=machine,
        port=50000,
        cluster_type=cluster.cluster_type,
    )
    proxy.cluster.add(cluster)
    return proxy


def _make_redis_builder(details: dict = None) -> ResourceApplyParamBuilder:
    return ResourceApplyParamBuilder(SimpleNamespace(group=DBType.Redis.value, details=details or {}))


class TestPatchRedisOsHelper:
    def test_storage_and_proxy_os_params(self):
        _make_redis_package(MediumEnum.Redis.value, "Redis-7", "7.2.5.0.0.0", "redis-7.2.5", ["tlinux-4"])
        _make_redis_package(
            MediumEnum.Predixy.value,
            PredixyVersion.PredixyLatest.value,
            "1.4.0.0.0.0",
            "predixy-1.4.0",
            ["tlinux-3.2", "tlinux-4"],
        )
        resource_spec = {"backend_group": {"spec_id": 1, "count": 1}, "proxy": {"spec_id": 2, "count": 2}}
        builder = _make_redis_builder()

        builder.patch_package_os_params(resource_spec, "backend_group", AccessLayer.STORAGE, db_version="Redis-7")
        builder.patch_package_os_params(
            resource_spec, "proxy", AccessLayer.PROXY, cluster_type=ClusterType.TendisPredixyRedisCluster.value
        )

        assert resource_spec["backend_group"]["os_type"] == BkOsType.LINUX.value
        assert resource_spec["backend_group"]["os_names"] == ["tlinux-4"]
        assert resource_spec["proxy"]["os_type"] == BkOsType.LINUX.value
        assert resource_spec["proxy"]["os_names"] == ["tlinux-3.2", "tlinux-4"]

    def test_minor_version_name_normalized_to_series(self):
        _make_redis_package(MediumEnum.Redis.value, "Redis-6", "6.2.14.0.0.0", "redis-6.2.14", ["tlinux-3.2"])
        resource_spec = {"backend_group": {"spec_id": 1, "count": 1}}

        _make_redis_builder().patch_package_os_params(
            resource_spec, "backend_group", AccessLayer.STORAGE, db_version="redis-6.2.14"
        )

        assert resource_spec["backend_group"]["os_type"] == BkOsType.LINUX.value
        assert resource_spec["backend_group"]["os_names"] == ["tlinux-3.2"]

    def test_raises_when_package_missing(self):
        resource_spec = {"backend_group": {"spec_id": 1, "count": 1}, "proxy": {"spec_id": 2, "count": 2}}
        builder = _make_redis_builder()

        with pytest.raises(PackageNotExistException):
            builder.patch_package_os_params(resource_spec, "backend_group", AccessLayer.STORAGE, db_version="Redis-99")
        with pytest.raises(PackageNotExistException):
            builder.patch_package_os_params(
                resource_spec, "proxy", AccessLayer.PROXY, cluster_type=ClusterType.TendisPredixyRedisCluster.value
            )

    def test_unrestricted_os_only_sets_os_type(self):
        _make_redis_package(MediumEnum.Redis.value, "Redis-6", "6.2.7.0.0.0", "redis-6.2.7", [])
        resource_spec = {"backend_group": {"spec_id": 1, "count": 1}}

        _make_redis_builder().patch_package_os_params(
            resource_spec, "backend_group", AccessLayer.STORAGE, db_version="Redis-6"
        )

        assert resource_spec["backend_group"]["os_type"] == BkOsType.LINUX.value
        assert "os_names" not in resource_spec["backend_group"]

    def test_infos_fallback_to_cluster_major_version(self):
        _make_redis_package(MediumEnum.Redis.value, "Redis-6", "6.2.14.0.0.0", "redis-6.2.14", ["tlinux-3.2"])
        _make_redis_package(MediumEnum.Redis.value, "Redis-7", "7.2.5.0.0.0", "redis-7.2.5", ["tlinux-4"])
        cluster = _make_cluster("redis-fallback", ClusterType.TendisPredixyRedisCluster.value, "Redis-6")
        infos = [
            {"cluster_id": cluster.id, "resource_spec": {"backend_group": {"spec_id": 1, "count": 1}}},
            {
                "cluster_id": cluster.id,
                "db_version": ["redis-6.2.14"],
                "resource_spec": {"backend_group": {"spec_id": 1, "count": 1}},
            },
            {
                "cluster_id": cluster.id,
                "db_version": "Redis-7",
                "resource_spec": {"backend_group": {"spec_id": 1, "count": 1}},
            },
        ]

        builder = _make_redis_builder({"infos": infos})
        builder.patch_info_package_os_params("backend_group", AccessLayer.STORAGE)

        patched = builder.ticket_data["infos"]
        assert patched[0]["resource_spec"]["backend_group"]["os_names"] == ["tlinux-3.2"]
        assert patched[1]["resource_spec"]["backend_group"]["os_names"] == ["tlinux-3.2"]
        assert patched[2]["resource_spec"]["backend_group"]["os_names"] == ["tlinux-4"]

    def test_skip_manual_hosts_and_no_proxy_cluster_type(self):
        _make_redis_package(MediumEnum.Redis.value, "Redis-6", "6.2.7.0.0.0", "redis-6.2.7", ["tlinux-3.2"])
        _make_redis_package(
            MediumEnum.Twemproxy.value,
            TwemproxyVersion.TwemproxyLatest.value,
            "0.4.1.0.0.0",
            "twemproxy-0.4.1",
            ["tlinux-3.2"],
        )
        resource_spec = {
            "backend_group": {"hosts": [{"ip": "127.0.0.1"}]},
            "proxy": {"spec_id": 2, "count": 2},
        }
        builder = _make_redis_builder()

        builder.patch_package_os_params(resource_spec, "backend_group", AccessLayer.STORAGE, db_version="Redis-6")
        builder.patch_package_os_params(
            resource_spec, "proxy", AccessLayer.PROXY, cluster_type=ClusterType.TendisRedisInstance.value
        )

        assert resource_spec == {
            "backend_group": {"hosts": [{"ip": "127.0.0.1"}]},
            "proxy": {"spec_id": 2, "count": 2},
        }


class TestRedisTicketResourceOsParams:
    @pytest.fixture(autouse=True)
    def setup_packages(self):
        _make_redis_package(
            MediumEnum.Redis.value, "Redis-6", "6.2.14.0.0.0", "redis-6.2.14", ["tlinux-3.2", "tlinux-4"]
        )
        _make_redis_package(
            MediumEnum.TendisPlus.value, "Tendisplus-2.7", "2.7.0.0.0.0", "tendisplus-2.7.0", ["tlinux-4"]
        )
        _make_redis_package(
            MediumEnum.Predixy.value,
            PredixyVersion.PredixyLatest.value,
            "1.4.0.0.0.0",
            "predixy-1.4.0",
            ["tlinux-4"],
        )
        _make_redis_package(
            MediumEnum.Twemproxy.value,
            TwemproxyVersion.TwemproxyLatest.value,
            "0.4.1.0.0.0",
            "twemproxy-0.4.1",
            ["tlinux-3.2"],
        )

    def test_cluster_apply(self):
        details = {
            "cluster_type": ClusterType.TendisPredixyRedisCluster.value,
            "db_version": "Redis-6",
            "resource_spec": {
                "backend_group": {"spec_id": 1, "count": 2},
                "proxy": {"spec_id": 2, "count": 2},
            },
        }
        builder_cls = BuilderFactory.registry[TicketType.REDIS_CLUSTER_APPLY].resource_apply_builder
        builder = builder_cls(SimpleNamespace(group=DBType.Redis.value, details=details))
        builder.format()

        assert builder.ticket_data["resource_spec"]["backend_group"]["os_names"] == ["tlinux-3.2", "tlinux-4"]
        assert builder.ticket_data["resource_spec"]["proxy"]["os_names"] == ["tlinux-4"]

    def test_instance_apply_and_append_apply(self):
        builder_cls = BuilderFactory.registry[TicketType.REDIS_INS_APPLY].resource_apply_builder

        new_details = {
            "cluster_type": ClusterType.TendisRedisInstance.value,
            "db_version": "Redis-6",
            "append_apply": False,
            "resource_spec": {"backend_group": {"spec_id": 1, "count": 1}},
        }
        builder = builder_cls(SimpleNamespace(group=DBType.Redis.value, details=new_details))
        builder.format()
        assert builder.ticket_data["resource_spec"]["backend_group"]["os_names"] == ["tlinux-3.2", "tlinux-4"]

        append_details = {"cluster_type": ClusterType.TendisRedisInstance.value, "append_apply": True}
        append_builder = builder_cls(SimpleNamespace(group=DBType.Redis.value, details=append_details))
        append_builder.format()
        assert "resource_spec" not in append_builder.ticket_data

    def test_type_update_uses_target_cluster_type_for_proxy(self):
        cluster = _make_cluster("type-update", ClusterType.TendisTwemproxyRedisInstance.value, "Redis-6")
        details = {
            "infos": [
                {
                    "src_cluster": cluster.id,
                    "target_cluster_type": ClusterType.TendisPredixyTendisplusCluster.value,
                    "db_version": "Tendisplus-2.7",
                    "resource_spec": {
                        "backend_group": {"spec_id": 1, "count": 1},
                        "proxy": {"spec_id": 2, "count": 2},
                    },
                }
            ]
        }
        builder_cls = BuilderFactory.registry[TicketType.REDIS_CLUSTER_TYPE_UPDATE].resource_batch_apply_builder
        builder = builder_cls(SimpleNamespace(group=DBType.Redis.value, details=details))
        builder.format()

        spec = builder.ticket_data["infos"][0]["resource_spec"]
        assert spec["backend_group"]["os_names"] == ["tlinux-4"]
        assert spec["proxy"]["os_names"] == ["tlinux-4"]

    def test_shard_update(self):
        cluster = _make_cluster("shard-update", ClusterType.TendisTwemproxyRedisInstance.value, "Redis-6")
        details = {
            "infos": [
                {
                    "src_cluster": cluster.id,
                    "db_version": "Redis-6",
                    "resource_spec": {
                        "backend_group": {"spec_id": 1, "count": 1},
                        "proxy": {"spec_id": 2, "count": 2},
                    },
                }
            ]
        }
        builder_cls = BuilderFactory.registry[TicketType.REDIS_CLUSTER_SHARD_NUM_UPDATE].resource_batch_apply_builder
        builder = builder_cls(SimpleNamespace(group=DBType.Redis.value, details=details))
        builder.format()

        spec = builder.ticket_data["infos"][0]["resource_spec"]
        assert spec["backend_group"]["os_names"] == ["tlinux-3.2", "tlinux-4"]
        assert spec["proxy"]["os_names"] == ["tlinux-3.2"]

    @pytest.mark.parametrize(
        "ticket_type, db_version",
        [
            (TicketType.REDIS_SCALE_UPDOWN, "Redis-6"),
            (TicketType.REDIS_SCALE_UPDOWN, "redis-6.2.14"),
            (TicketType.REDIS_SHARD_ADD, "redis-6.2.14"),
            (TicketType.REDIS_SINGLE_INS_MIGRATE, "Redis-6"),
        ],
    )
    def test_info_storage_db_version_tickets(self, ticket_type, db_version):
        cluster = _make_cluster(f"storage-{ticket_type}", ClusterType.TendisRedisInstance.value, "Redis-6")
        info = {
            "cluster_id": cluster.id,
            "db_version": db_version,
            "resource_spec": {"backend_group": {"spec_id": 1, "count": 1}},
        }
        builder_cls = BuilderFactory.registry[ticket_type].resource_batch_apply_builder
        builder = builder_cls(SimpleNamespace(group=DBType.Redis.value, details={"infos": [info]}))
        builder.format()

        spec = builder.ticket_data["infos"][0]["resource_spec"]["backend_group"]
        assert spec["os_type"] == BkOsType.LINUX.value
        assert spec["os_names"] == ["tlinux-3.2", "tlinux-4"]

    def test_cluster_ins_migrate_uses_cluster_major_version(self):
        cluster = _make_cluster(
            "cluster-ins-migrate", ClusterType.TendisPredixyTendisplusCluster.value, "Tendisplus-2.7"
        )
        info = {
            "cluster_id": cluster.id,
            "db_version": ["Redis-6"],
            "resource_spec": {"backend_group": {"spec_id": 1, "count": 1}},
        }
        builder_cls = BuilderFactory.registry[TicketType.REDIS_CLUSTER_INS_MIGRATE].resource_batch_apply_builder
        builder = builder_cls(SimpleNamespace(group=DBType.Redis.value, details={"infos": [info]}))
        builder.format()

        spec = builder.ticket_data["infos"][0]["resource_spec"]["backend_group"]
        assert spec["os_names"] == ["tlinux-4"]

    def test_proxy_scale_up(self):
        cluster = _make_cluster("proxy-scale", ClusterType.TendisTwemproxyRedisInstance.value, "Redis-6")
        info = {
            "cluster_id": cluster.id,
            "resource_spec": {"proxy": {"spec_id": 2, "count": 2}},
        }
        builder_cls = BuilderFactory.registry[TicketType.REDIS_PROXY_SCALE_UP].resource_batch_apply_builder
        builder = builder_cls(SimpleNamespace(group=DBType.Redis.value, details={"infos": [info]}))
        builder.format()

        assert builder.ticket_data["infos"][0]["resource_spec"]["proxy"]["os_names"] == ["tlinux-3.2"]

    def test_add_slave(self):
        cluster = _make_cluster("add-slave", ClusterType.TendisPredixyRedisCluster.value, "Redis-6")
        info = {
            "cluster_ids": [cluster.id],
            "pairs": [{"redis_slave": {"ip": "127.0.0.10"}}],
            "resource_spec": {"redis_slave_127.0.0.10": {"spec_id": 1, "count": 1}},
        }
        builder_cls = BuilderFactory.registry[TicketType.REDIS_CLUSTER_ADD_SLAVE].resource_batch_apply_builder
        builder = builder_cls(SimpleNamespace(group=DBType.Redis.value, details={"infos": [info]}))
        builder.format()

        spec = builder.ticket_data["infos"][0]["resource_spec"]["redis_slave_127.0.0.10"]
        assert spec["os_names"] == ["tlinux-3.2", "tlinux-4"]

    @pytest.mark.parametrize("ticket_type", [TicketType.REDIS_CLUSTER_CUTOFF, TicketType.REDIS_CLUSTER_AUTOFIX])
    def test_cutoff_and_autofix(self, ticket_type):
        cluster = _make_cluster(f"cutoff-{ticket_type}", ClusterType.TendisPredixyRedisCluster.value, "Redis-6")
        _attach_proxy(cluster, "127.0.0.20", 2001)
        infos = [
            {
                "cluster_ids": [cluster.id],
                "switch_role": InstanceRole.REDIS_MASTER.value,
                "resource_spec": {"backend_group": {"spec_id": 1, "count": 1}},
            },
            {
                "cluster_ids": [cluster.id],
                "switch_role": InstanceRole.REDIS_SLAVE.value,
                "redis_slave": [{"ip": "127.0.0.21"}],
                "resource_spec": {"redis_slave_127.0.0.21": {"spec_id": 1, "count": 1}},
            },
            {
                "cluster_ids": [cluster.id],
                "switch_role": InstanceRole.REDIS_PROXY.value,
                "proxy": [{"ip": "127.0.0.20", "bk_host_id": 2001}],
                "resource_spec": {"new_proxy": {"spec_id": 2, "count": 1}},
            },
        ]
        builder_cls = BuilderFactory.registry[ticket_type].resource_batch_apply_builder
        builder = builder_cls(SimpleNamespace(group=DBType.Redis.value, details={"infos": infos}))
        builder.format()

        patched = builder.ticket_data["infos"]
        assert patched[0]["resource_spec"]["backend_group"]["os_names"] == ["tlinux-3.2", "tlinux-4"]
        assert patched[1]["resource_spec"]["redis_slave_127.0.0.21"]["os_names"] == ["tlinux-3.2", "tlinux-4"]
        assert patched[2]["resource_spec"]["new_proxy"]["os_names"] == ["tlinux-4"]

    def test_all_redis_apply_tickets_accounted_for(self):
        """确保所有已注册的 Redis 资源申请单据均已纳入 OS 约束或明确豁免，避免新增单据漏接。"""
        covered = {
            TicketType.REDIS_CLUSTER_APPLY,
            TicketType.REDIS_INS_APPLY,
            TicketType.REDIS_CLUSTER_TYPE_UPDATE,
            TicketType.REDIS_CLUSTER_SHARD_NUM_UPDATE,
            TicketType.REDIS_SCALE_UPDOWN,
            TicketType.REDIS_SHARD_ADD,
            TicketType.REDIS_SINGLE_INS_MIGRATE,
            TicketType.REDIS_CLUSTER_INS_MIGRATE,
            TicketType.REDIS_PROXY_SCALE_UP,
            TicketType.REDIS_CLUSTER_ADD_SLAVE,
            TicketType.REDIS_CLUSTER_CUTOFF,
            TicketType.REDIS_CLUSTER_AUTOFIX,
        }
        # 定点构造和备份恢复暂不接入 OS 过滤
        exempted = {
            TicketType.REDIS_DATA_STRUCTURE,
            TicketType.REDIS_ROLLBACK,
        }
        registered_redis_apply = {
            ticket_type
            for ticket_type, builder_cls in BuilderFactory.registry.items()
            if getattr(builder_cls, "group", None) == DBType.Redis.value
            and (builder_cls.resource_apply_builder or builder_cls.resource_batch_apply_builder)
            and ticket_type not in {TicketType.REDIS_CLUSTER_DATA_COPY, TicketType.REDIS_DATACOPY_CHECK_REPAIR}
        }
        assert registered_redis_apply == covered | exempted
