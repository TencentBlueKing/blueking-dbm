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
from backend.db_meta.enums import ClusterType, MachineType
from backend.db_meta.enums.version_phase import VersionPhase
from backend.db_meta.models import Cluster, DBModule
from backend.db_package.models import DBVersion, Distribution, Package, VersionSeries
from backend.db_services.ipchooser.constants import BkOsType
from backend.flow.consts import MediumEnum
from backend.tests.mock_data import constant
from backend.ticket.builders import resolve_package_os_constraint
from backend.ticket.builders.sqlserver.base import (
    patch_sqlserver_cluster_os_constraint,
    patch_sqlserver_deploy_os_constraint,
)
from backend.ticket.exceptions import TicketResourceApplyException

pytestmark = pytest.mark.django_db

_AUDIT = {"creator": "admin", "updater": "admin"}


def _make_sqlserver_package(version: str, permit_os: list, permit_os_type: str = BkOsType.WINDOWS.value) -> DBVersion:
    dist = Distribution.objects.create(
        name=f"mssql-dist-{version}",
        engine="",
        db_type=DBType.Sqlserver.value,
        pkg_type=MediumEnum.Sqlserver.value,
        **_AUDIT,
    )
    series = VersionSeries.objects.create(distribution=dist, name=f"mssql-series-{version}", **_AUDIT)
    db_version = DBVersion.objects.create(
        full_version="1.0.0.0.0.1",
        name=f"mssql-{version}",
        version_series=series,
        phase=VersionPhase.RELEASE.value,
        distribution_id=dist.id,
        **_AUDIT,
    )
    Package.objects.create(
        name=f"sqlserver-{version}.tar.gz",
        version=version,
        pkg_type=MediumEnum.Sqlserver.value,
        db_type=DBType.Sqlserver.value,
        path=f"/tmp/{version}",
        size=1,
        md5="abc",
        enable=True,
        db_version=db_version,
        permit_os=permit_os,
        permit_os_type=permit_os_type,
        **_AUDIT,
    )
    return db_version


def _make_sqlserver_cluster(name: str, cluster_type: str, major_version: str = "MSSQL_Enterprise_2016") -> Cluster:
    module = DBModule.objects.create(
        bk_biz_id=constant.BK_BIZ_ID,
        db_module_name=name,
        alias_name=name,
        cluster_type=cluster_type,
        **_AUDIT,
    )
    return Cluster.objects.create(
        name=name,
        bk_biz_id=constant.BK_BIZ_ID,
        cluster_type=cluster_type,
        db_module_id=module.db_module_id,
        immute_domain=f"{name}.db",
        major_version=major_version,
        **_AUDIT,
    )


class TestSqlServerOsParams:
    """SQLServer 资源申请按版本包操作系统约束，存量数据保持原有申请行为"""

    def test_resolve_package_os_constraint(self):
        package = SimpleNamespace(
            permit_os_type=BkOsType.WINDOWS.value, permit_os=["WindowsServer2016", "WindowsServer2019"]
        )

        assert resolve_package_os_constraint(package) == {
            "os_type": BkOsType.WINDOWS.value,
            "os_names": ["WindowsServer2016", "WindowsServer2019"],
        }
        assert resolve_package_os_constraint(package, ["WindowsServer2019"])["os_names"] == ["WindowsServer2019"]
        assert resolve_package_os_constraint(SimpleNamespace(permit_os_type="", permit_os=[])) == {}
        with pytest.raises(TicketResourceApplyException):
            resolve_package_os_constraint(package, ["WindowsServer2022"])

    def test_deploy_follow_package_and_legacy_fallback(self):
        version = _make_sqlserver_package("MSSQL_Enterprise_2016", ["WindowsServer2016", "WindowsServer2019"])
        module = DBModule(
            bk_biz_id=constant.BK_BIZ_ID,
            db_module_name="mssql-follow",
            alias_name="mssql-follow",
            cluster_type=ClusterType.SqlserverSingle.value,
            **_AUDIT,
        )
        module.current_db_version = {
            MachineType.SQLSERVER_SINGLE.value: {
                "db_version_id": version.id,
                "permit_os_type": BkOsType.WINDOWS.value,
                "permit_os": [],
            }
        }
        module.save()
        resource_spec = {"backend": {"spec_id": 1, "count": 1}}

        patch_sqlserver_deploy_os_constraint(
            resource_spec, module.db_module_id, "MSSQL_Enterprise_2016", ["WindowsServer2016"]
        )
        assert resource_spec["backend"]["os_type"] == BkOsType.WINDOWS.value
        assert resource_spec["backend"]["os_names"] == ["WindowsServer2016", "WindowsServer2019"]

        # 存量模块未绑定版本，保持原有 system_version + Windows 行为
        legacy = DBModule.objects.create(
            bk_biz_id=constant.BK_BIZ_ID,
            db_module_name="mssql-legacy",
            alias_name="mssql-legacy",
            cluster_type=ClusterType.SqlserverSingle.value,
            **_AUDIT,
        )
        legacy_spec = {"backend": {"spec_id": 1, "count": 1}}
        patch_sqlserver_deploy_os_constraint(
            legacy_spec, legacy.db_module_id, "MSSQL_Enterprise_2016", ["WindowsServer2016"]
        )
        assert legacy_spec["backend"]["os_type"] == BkOsType.WINDOWS.value
        assert legacy_spec["backend"]["os_names"] == ["WindowsServer2016"]

    def test_cluster_os_constraint_and_legacy_fallback(self):
        # 有版本包时按包约束，不套模块指定范围
        _make_sqlserver_package("MSSQL_Enterprise_2016", ["WindowsServer2016", "WindowsServer2019"])
        cluster = _make_sqlserver_cluster("mssql-ha", ClusterType.SqlserverHA.value)
        info = {"resource_spec": {"sqlserver_ha": {"spec_id": 1, "count": 1}}}
        patch_sqlserver_cluster_os_constraint(
            info, cluster, {"db_version": "MSSQL_Enterprise_2016"}, ["WindowsServer2016"]
        )
        assert info["resource_spec"]["sqlserver_ha"]["os_type"] == BkOsType.WINDOWS.value
        assert info["resource_spec"]["sqlserver_ha"]["os_names"] == ["WindowsServer2016", "WindowsServer2019"]

        # 无版本包时回退原有行为
        legacy_cluster = _make_sqlserver_cluster(
            "mssql-legacy-ha", ClusterType.SqlserverHA.value, "MSSQL_Enterprise_2012"
        )
        legacy_info = {"resource_spec": {"sqlserver_ha": {"spec_id": 1, "count": 1}}}
        patch_sqlserver_cluster_os_constraint(legacy_info, legacy_cluster, {}, "WindowsServer2012")
        assert legacy_info["resource_spec"]["sqlserver_ha"]["os_type"] == BkOsType.WINDOWS.value
        assert legacy_info["resource_spec"]["sqlserver_ha"]["os_names"] == ["WindowsServer2012"]

    def test_manual_hosts_skip_package_lookup(self):
        cluster = _make_sqlserver_cluster("mssql-manual", ClusterType.SqlserverHA.value)
        info = {"resource_spec": {"sqlserver_ha": {"hosts": [{"ip": "127.0.0.1"}]}}}
        patch_sqlserver_cluster_os_constraint(info, cluster, {}, ["WindowsServer2016"])
        assert info["resource_spec"]["sqlserver_ha"] == {"hosts": [{"ip": "127.0.0.1"}]}
