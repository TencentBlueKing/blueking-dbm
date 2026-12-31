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
from backend.db_meta.enums import AccessLayer, ClusterType, InstanceInnerRole, InstanceRole, MachineType
from backend.db_meta.models import Cluster, Machine, StorageInstance
from backend.db_package.exceptions import PackageNotExistException
from backend.db_package.models import Package
from backend.db_services.ipchooser.constants import BkOsType
from backend.tests.mock_data import constant
from backend.ticket.builders import BuilderFactory
from backend.ticket.constants import TicketType

pytestmark = pytest.mark.django_db

_AUDIT = {"creator": "admin", "updater": "admin"}

ORACLE_APPLY_TICKETS = (TicketType.ORACLE_ADD_SLAVE, TicketType.ORACLE_REPLACE_HOST)


def _make_oracle_package(
    version: str,
    permit_os: list,
    permit_os_type: str = BkOsType.LINUX.value,
) -> Package:
    return Package.objects.create(
        name=f"oracle-{version}.tar.gz",
        version=version,
        pkg_type=DBType.Oracle.value,
        db_type=DBType.Oracle.value,
        path=f"/pkg/oracle-{version}.tar.gz",
        size=1,
        md5="abc",
        enable=True,
        permit_os=permit_os,
        permit_os_type=permit_os_type,
        **_AUDIT,
    )


_HOST_SEQ = 2000


def _make_oracle_cluster(name: str, major_version: str) -> Cluster:
    global _HOST_SEQ
    _HOST_SEQ += 1
    cluster = Cluster.objects.create(
        name=name,
        bk_biz_id=constant.BK_BIZ_ID,
        cluster_type=ClusterType.OraclePrimaryStandby.value,
        major_version=major_version,
        immute_domain=f"{name}.oracle.db",
        region="default",
        **_AUDIT,
    )
    machine = Machine.objects.create(
        ip=f"127.0.{_HOST_SEQ // 256}.{_HOST_SEQ % 256}",
        bk_biz_id=constant.BK_BIZ_ID,
        db_module_id=0,
        access_layer=AccessLayer.STORAGE.value,
        machine_type=MachineType.ORACLE.value,
        cluster_type=ClusterType.OraclePrimaryStandby.value,
        bk_host_id=_HOST_SEQ,
        bk_city_id=0,
        bk_sub_zone_id=1,
        bk_sub_zone="zone-1",
        bk_rack_id=1,
        bk_svr_device_cls_name="S5",
        **_AUDIT,
    )
    instance = StorageInstance.objects.create(
        machine=machine,
        port=1521,
        bk_biz_id=constant.BK_BIZ_ID,
        db_module_id=0,
        access_layer=AccessLayer.STORAGE.value,
        machine_type=MachineType.ORACLE.value,
        cluster_type=ClusterType.OraclePrimaryStandby.value,
        instance_role=InstanceRole.PRIMARY.value,
        instance_inner_role=InstanceInnerRole.PRIMARY.value,
        **_AUDIT,
    )
    instance.cluster.add(cluster)
    return cluster


def _make_oracle_info(cluster_id: int, oracle_spec: dict) -> dict:
    return {
        "cluster_id": cluster_id,
        "old_node": {"ip": "127.0.0.1"},
        "resource_spec": {"oracle": oracle_spec},
    }


class TestOracleTicketResourceOsParams:
    @pytest.mark.parametrize("ticket_type", ORACLE_APPLY_TICKETS)
    def test_fills_os_params_by_cluster_major_version(self, ticket_type):
        """未传顶层 db_version 时，按 cluster.major_version 解析 Oracle 介质包写入 os_type 与 os_names。"""
        _make_oracle_package("19c", ["tlinux-3.2", "tlinux-4"])
        cluster = _make_oracle_cluster(f"ora-{ticket_type.lower()}", "19c")

        builder_cls = BuilderFactory.registry[ticket_type].resource_batch_apply_builder
        builder = builder_cls(
            SimpleNamespace(
                group=DBType.Oracle.value,
                details={"infos": [_make_oracle_info(cluster.id, {"spec_id": 1, "count": 1})]},
            )
        )
        builder.format()

        spec = builder.ticket_data["infos"][0]["resource_spec"]["oracle"]
        assert spec["os_type"] == BkOsType.LINUX.value
        assert spec["os_names"] == ["tlinux-3.2", "tlinux-4"]

    @pytest.mark.parametrize("ticket_type", ORACLE_APPLY_TICKETS)
    def test_top_level_db_version_overrides_cluster_major_version(self, ticket_type):
        """顶层传入 db_version 时优先使用顶层 db_version。"""
        _make_oracle_package("12c", ["tlinux-2.6"])
        _make_oracle_package("19c", ["tlinux-4"])
        cluster = _make_oracle_cluster(f"ora-ver-{ticket_type.lower()}", "12c")

        builder_cls = BuilderFactory.registry[ticket_type].resource_batch_apply_builder
        builder = builder_cls(
            SimpleNamespace(
                group=DBType.Oracle.value,
                details={
                    "db_version": "19c",
                    "infos": [_make_oracle_info(cluster.id, {"spec_id": 1, "count": 1})],
                },
            )
        )
        builder.format()

        spec = builder.ticket_data["infos"][0]["resource_spec"]["oracle"]
        assert spec["os_type"] == BkOsType.LINUX.value
        assert spec["os_names"] == ["tlinux-4"]

    def test_no_os_restriction_when_package_leaves_os_fields_empty(self):
        """当 Oracle 介质包未配置 permit_os_type 和 permit_os 时，不写入任何 OS 过滤条件。"""
        _make_oracle_package("19c", [], permit_os_type="")
        cluster = _make_oracle_cluster("ora-no-limit", "19c")

        builder_cls = BuilderFactory.registry[TicketType.ORACLE_ADD_SLAVE].resource_batch_apply_builder
        builder = builder_cls(
            SimpleNamespace(
                group=DBType.Oracle.value,
                details={"infos": [_make_oracle_info(cluster.id, {"spec_id": 1, "count": 1})]},
            )
        )
        builder.format()

        spec = builder.ticket_data["infos"][0]["resource_spec"]["oracle"]
        assert "os_type" not in spec
        assert "os_names" not in spec

    def test_unrestricted_os_names_only_sets_os_type(self):
        """仅配置 permit_os_type、permit_os 为空时，仅写 os_type 不写 os_names。"""
        _make_oracle_package("19c", [], permit_os_type=BkOsType.LINUX.value)
        cluster = _make_oracle_cluster("ora-os-type-only", "19c")

        builder_cls = BuilderFactory.registry[TicketType.ORACLE_ADD_SLAVE].resource_batch_apply_builder
        builder = builder_cls(
            SimpleNamespace(
                group=DBType.Oracle.value,
                details={"infos": [_make_oracle_info(cluster.id, {"spec_id": 1, "count": 1})]},
            )
        )
        builder.format()

        spec = builder.ticket_data["infos"][0]["resource_spec"]["oracle"]
        assert spec["os_type"] == BkOsType.LINUX.value
        assert "os_names" not in spec

    def test_manual_hosts_role_is_skipped(self):
        """手动选机（含 hosts）角色跳过不写 OS 条件。"""
        _make_oracle_package("19c", ["tlinux-4"])
        cluster = _make_oracle_cluster("ora-manual", "19c")

        builder_cls = BuilderFactory.registry[TicketType.ORACLE_REPLACE_HOST].resource_batch_apply_builder
        builder = builder_cls(
            SimpleNamespace(
                group=DBType.Oracle.value,
                details={"infos": [_make_oracle_info(cluster.id, {"hosts": [{"ip": "127.0.0.1"}]})]},
            )
        )
        builder.format()

        spec = builder.ticket_data["infos"][0]["resource_spec"]["oracle"]
        assert "os_type" not in spec
        assert "os_names" not in spec

    def test_raises_when_package_missing(self):
        """缺少对应 Oracle 介质包时抛出 PackageNotExistException。"""
        cluster = _make_oracle_cluster("ora-missing", "99c")

        builder_cls = BuilderFactory.registry[TicketType.ORACLE_ADD_SLAVE].resource_batch_apply_builder
        builder = builder_cls(
            SimpleNamespace(
                group=DBType.Oracle.value,
                details={"infos": [_make_oracle_info(cluster.id, {"spec_id": 1, "count": 1})]},
            )
        )
        with pytest.raises(PackageNotExistException):
            builder.format()

    def test_all_oracle_apply_tickets_accounted_for(self):
        """确保 Oracle 所有已注册的资源申请单据均已纳入覆盖列表。"""
        registered = {
            ticket_type
            for ticket_type, builder_cls in BuilderFactory.registry.items()
            if getattr(builder_cls, "group", None) == DBType.Oracle.value
            and (builder_cls.resource_apply_builder or builder_cls.resource_batch_apply_builder)
        }
        assert registered == set(ORACLE_APPLY_TICKETS)
