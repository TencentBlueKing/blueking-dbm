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
from unittest import mock

import pytest

from backend import env
from backend.configuration.constants import DBType
from backend.db_meta import api
from backend.db_meta.api.db_module.version import (
    PackageOs,
    check_deploy_package,
    describe_module_version,
    get_layer_package,
    get_layer_package_or_latest,
    get_module_layer_version,
    get_module_versions,
    storage_version_series,
    validate_components,
    version_package_os,
)
from backend.db_meta.dataclass import DBModuleComponentVersion
from backend.db_meta.enums import AccessLayer, ClusterType
from backend.db_meta.enums.machine_type import MachineType
from backend.db_meta.enums.version_phase import VersionPhase
from backend.db_meta.exceptions import DBModuleVersionException, DBModuleVersionNotSetException
from backend.db_meta.models import DBModule
from backend.db_package.models import DBVersion, Distribution, Package, VersionSeries
from backend.db_services.cmdb.serializers import CreateModuleSLZ
from backend.db_services.ipchooser.constants import BkOsType
from backend.flow.consts import MediumEnum
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileListV2
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload
from backend.tests.mock_data import constant

pytestmark = pytest.mark.django_db

_AUDIT = {"creator": "admin", "updater": "admin"}


def _make_version(pkg_type: str, series_name: str, full_version: str, permit_os, enable=True) -> DBVersion:
    dist = Distribution.objects.create(
        name=f"TXSQL-{full_version}",
        engine="",
        db_type=DBType.MySQL.value,
        pkg_type=pkg_type,
        **_AUDIT,
    )
    series = VersionSeries.objects.create(distribution=dist, name=series_name, **_AUDIT)
    version = DBVersion.objects.create(
        full_version=full_version,
        name=series_name,
        version_series=series,
        phase=VersionPhase.RELEASE.value,
        enable=enable,
        distribution_id=dist.id,
        **_AUDIT,
    )
    Package.objects.create(
        name=f"{pkg_type}-{full_version}.tar.gz",
        version=full_version,
        pkg_type=pkg_type,
        db_type=DBType.MySQL.value,
        path=f"/tmp/{full_version}",
        size=1,
        md5="abc",
        enable=True,
        db_version=version,
        permit_os=list(permit_os),
        permit_os_type=BkOsType.LINUX.value,
        **_AUDIT,
    )
    return version


def _layer(version: DBVersion, permit_os) -> dict:
    return {
        "db_version_id": version.id,
        "permit_os_type": BkOsType.LINUX.value,
        "permit_os": list(permit_os),
    }


class TestDBModuleComponentVersion:
    def test_create_ha_follow_and_fixed(self):
        backend = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.1", ["tlinux-3.2"])
        proxy = _make_version(MediumEnum.MySQLProxy.value, "Proxy-2.x", "2.1.0.0.0.1", ["tlinux-3.2", "tlinux-4"])
        created = api.db_module.create(
            bk_biz_id=constant.BK_BIZ_ID,
            name="order-service",
            cluster_type=ClusterType.TenDBHA.value,
            creator="admin",
            db_versions={
                MachineType.BACKEND.value: _layer(backend, []),
                MachineType.PROXY.value: _layer(proxy, ["tlinux-3.2"]),
            },
        )
        module = DBModule.objects.get(db_module_id=created["db_module_id"])
        assert module.current_db_version[MachineType.BACKEND.value].follow_package is True
        assert module.current_db_version[MachineType.PROXY.value].permit_os == ("tlinux-3.2",)
        info = created["db_version_info"]
        assert info[MachineType.BACKEND.value]["effective_permit_os"] == ["tlinux-3.2"]
        assert info[MachineType.BACKEND.value]["distribution"] == "TXSQL-8.0.32.0.0.1"
        assert info[MachineType.PROXY.value]["effective_permit_os"] == ["tlinux-3.2"]
        assert info[MachineType.PROXY.value]["follow_package"] is False

        Package.objects.filter(db_version=backend).update(permit_os=["tlinux-3.2", "tlinux-4"])
        refreshed = describe_module_version(module)
        assert refreshed[MachineType.BACKEND.value]["effective_permit_os"] == ["tlinux-3.2", "tlinux-4"]
        assert refreshed[MachineType.PROXY.value]["effective_permit_os"] == ["tlinux-3.2"]

        Package.objects.filter(db_version=backend).update(enable=False)
        disabled_package = describe_module_version(module)
        assert disabled_package[MachineType.BACKEND.value]["effective_permit_os"] == ["tlinux-3.2", "tlinux-4"]

        Package.objects.filter(db_version=backend).update(db_version=None)
        no_package = describe_module_version(module)
        assert no_package[MachineType.BACKEND.value]["effective_permit_os"] is None

    def test_only_first_package_counts(self):
        mysql = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.10", ["tlinux-3.2"])
        Package.objects.create(
            name="mysql-extra.tar.gz",
            version="8.0.32.0.0.10-extra",
            pkg_type=MediumEnum.MySQL.value,
            db_type=DBType.MySQL.value,
            path="/tmp/extra",
            size=1,
            md5="def",
            enable=True,
            db_version=mysql,
            permit_os=["tlinux-4"],
            permit_os_type=BkOsType.LINUX.value,
            **_AUDIT,
        )
        assert version_package_os([mysql.id]) == {mysql.id: PackageOs(BkOsType.LINUX.value, ["tlinux-3.2"], True)}
        with pytest.raises(DBModuleVersionException):
            validate_components(
                {MachineType.SINGLE.value: DBModuleComponentVersion.from_dict(_layer(mysql, ["tlinux-4"]))}
            )

    def test_get_module_layer_version(self):
        backend = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.7", ["tlinux-3.2"])
        proxy = _make_version(MediumEnum.MySQLProxy.value, "Proxy-2.x", "2.1.0.0.0.7", ["tlinux-3.2", "tlinux-4"])
        created = api.db_module.create(
            bk_biz_id=constant.BK_BIZ_ID,
            name="os-query",
            cluster_type=ClusterType.TenDBHA.value,
            creator="admin",
            db_versions={
                MachineType.BACKEND.value: _layer(backend, []),
                MachineType.PROXY.value: _layer(proxy, ["tlinux-4"]),
            },
        )
        module = DBModule.objects.get(db_module_id=created["db_module_id"])

        assert set(get_module_versions(module)) == {MachineType.BACKEND.value, MachineType.PROXY.value}

        proxy_layer = get_module_layer_version(module, AccessLayer.PROXY)
        assert proxy_layer.component == MachineType.PROXY.value
        assert proxy_layer.binding.permit_os_type == BkOsType.LINUX.value
        assert proxy_layer.effective_permit_os == ["tlinux-4"]
        assert proxy_layer.version.full_version == "2.1.0.0.0.7"
        assert proxy_layer.source == "module"

        storage_layer = get_module_layer_version(module, AccessLayer.STORAGE)
        assert storage_layer.effective_permit_os == ["tlinux-3.2"]
        assert storage_layer.version.version_series == "MySQL-8.0"

        Package.objects.filter(db_version=backend).update(permit_os=[])
        assert get_module_layer_version(module, AccessLayer.STORAGE).effective_permit_os == []

        Package.objects.filter(db_version=backend).update(enable=False)
        assert get_module_layer_version(module, AccessLayer.STORAGE).effective_permit_os == []

        Package.objects.filter(db_version=backend).update(db_version=None)
        assert get_module_layer_version(module, AccessLayer.STORAGE).effective_permit_os is None

        legacy = DBModule.objects.create(
            bk_biz_id=constant.BK_BIZ_ID,
            db_module_name="legacy-os",
            cluster_type=ClusterType.TenDBHA.value,
            alias_name="legacy-os",
            **_AUDIT,
        )
        assert get_module_layer_version(legacy, AccessLayer.PROXY) is None

    def test_update_os_keeps_version_id(self):
        backend = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.2", ["tlinux-3.2", "tlinux-4"])
        another = _make_version(MediumEnum.MySQL.value, "MySQL-5.7", "5.7.36.0.0.2", ["tlinux-2.2"])
        proxy = _make_version(MediumEnum.MySQLProxy.value, "Proxy-2.x", "2.1.0.0.0.2", ["tlinux-3.2"])
        created = api.db_module.create(
            bk_biz_id=constant.BK_BIZ_ID,
            name="payment",
            cluster_type=ClusterType.TenDBHA.value,
            creator="admin",
            db_versions={
                MachineType.BACKEND.value: _layer(backend, []),
                MachineType.PROXY.value: _layer(proxy, []),
            },
        )
        module = DBModule.objects.get(db_module_id=created["db_module_id"])
        ignored = api.db_module.update_permit_os(
            constant.BK_BIZ_ID,
            module.db_module_id,
            {MachineType.BACKEND.value: _layer(another, [])},
        )
        assert ignored["db_version_info"][MachineType.BACKEND.value]["db_version_id"] == backend.id

        updated = api.db_module.update_permit_os(
            constant.BK_BIZ_ID,
            module.db_module_id,
            {MachineType.BACKEND.value: {"permit_os_type": BkOsType.LINUX.value, "permit_os": ["tlinux-4"]}},
        )
        assert updated["db_version_info"][MachineType.BACKEND.value]["permit_os"] == ["tlinux-4"]
        assert updated["db_version_info"][MachineType.BACKEND.value]["db_version_id"] == backend.id
        module.refresh_from_db()
        assert module.current_db_version[MachineType.PROXY.value].db_version_id == proxy.id

    def test_update_os_allows_disabled_binding(self):
        backend = _make_version(MediumEnum.MySQL.value, "MySQL-5.7", "5.7.20.0.0.16", ["tlinux-3.2", "tlinux-4"])
        proxy = _make_version(MediumEnum.MySQLProxy.value, "Proxy-2.x", "2.1.0.0.0.16", ["tlinux-3.2"])
        created = api.db_module.create(
            bk_biz_id=constant.BK_BIZ_ID,
            name="legacy-disabled",
            cluster_type=ClusterType.TenDBHA.value,
            creator="admin",
            db_versions={
                MachineType.BACKEND.value: _layer(backend, []),
                MachineType.PROXY.value: _layer(proxy, []),
            },
        )
        DBVersion.objects.filter(id=backend.id).update(enable=False)
        Package.objects.filter(db_version=backend).update(enable=False)

        updated = api.db_module.update_permit_os(
            constant.BK_BIZ_ID,
            created["db_module_id"],
            {MachineType.BACKEND.value: {"permit_os_type": BkOsType.LINUX.value, "permit_os": ["tlinux-4"]}},
        )
        assert updated["db_version_info"][MachineType.BACKEND.value]["permit_os"] == ["tlinux-4"]

        with pytest.raises(DBModuleVersionException):
            api.db_module.update_permit_os(
                constant.BK_BIZ_ID,
                created["db_module_id"],
                {MachineType.BACKEND.value: {"permit_os_type": BkOsType.LINUX.value, "permit_os": ["windows-2019"]}},
            )

    def test_reject_wrong_pkg_disabled_version_and_os(self):
        mysql = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.3", ["tlinux-3.2"])
        proxy = _make_version(MediumEnum.MySQLProxy.value, "Proxy-2.x", "2.1.0.0.0.3", ["tlinux-3.2"])
        disabled = _make_version(MediumEnum.MySQL.value, "MySQL-5.6", "5.6.24.0.0.3", ["tlinux-1.2"], enable=False)
        invalid_layers = [
            _layer(proxy, []),
            _layer(disabled, []),
            _layer(mysql, ["windows-2019"]),
            {"db_version_id": mysql.id, "permit_os_type": BkOsType.WINDOWS.value, "permit_os": []},
        ]
        for raw in invalid_layers:
            with pytest.raises(DBModuleVersionException):
                validate_components({MachineType.BACKEND.value: DBModuleComponentVersion.from_dict(raw)})

    def test_setter_rejects_unknown_component(self):
        mysql = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.6", ["tlinux-3.2"])
        module = DBModule.objects.create(
            bk_biz_id=constant.BK_BIZ_ID,
            db_module_name="legacy",
            cluster_type=ClusterType.TenDBCluster.value,
            alias_name="legacy",
            **_AUDIT,
        )
        with pytest.raises(DBModuleVersionException):
            module.current_db_version = {"tdbctl": _layer(mysql, [])}

        redis_module = DBModule.objects.create(
            bk_biz_id=constant.BK_BIZ_ID,
            db_module_name="redis-mod",
            cluster_type=ClusterType.TendisPredixyRedisCluster.value,
            alias_name="redis-mod",
            **_AUDIT,
        )
        with pytest.raises(DBModuleVersionException):
            redis_module.current_db_version = {MachineType.PREDIXY.value: _layer(mysql, [])}

    def test_unrestricted_package_os_allows_any_specified_os(self):
        mysql = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.8", [])
        validate_components(
            {MachineType.SINGLE.value: DBModuleComponentVersion.from_dict(_layer(mysql, ["a", "b", "c"]))}
        )

    def test_reject_follow_when_version_has_no_package(self):
        mysql = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.5", ["tlinux-3.2"])
        components = {MachineType.SINGLE.value: DBModuleComponentVersion.from_dict(_layer(mysql, []))}

        Package.objects.filter(db_version=mysql).update(enable=False)
        with pytest.raises(DBModuleVersionException):
            validate_components(components)
        validate_components(components, allow_disabled=True)

        Package.objects.filter(db_version=mysql).update(db_version=None)
        with pytest.raises(DBModuleVersionException):
            validate_components(components, allow_disabled=True)

    def test_target_version_does_not_overwrite_current(self):
        mysql = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.4", ["tlinux-3.2"])
        module = DBModule.objects.create(
            bk_biz_id=constant.BK_BIZ_ID,
            db_module_name="single-mod",
            cluster_type=ClusterType.TenDBSingle.value,
            alias_name="single-mod",
            **_AUDIT,
        )
        module.target_db_version = {MachineType.SINGLE.value: _layer(mysql, [])}
        module.save()
        module.refresh_from_db()
        assert module.current_db_version_info_dict == {}
        assert module.target_db_version[MachineType.SINGLE.value].db_version_id == mysql.id

    def test_create_serializer_requires_layers(self):
        serializer = CreateModuleSLZ(data={"db_module_name": "web", "cluster_type": ClusterType.TenDBSingle.value})
        assert serializer.is_valid() is False

    def test_storage_version_series_uses_storage_layer(self):
        backend = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.9", ["tlinux-3.2"])
        proxy = _make_version(MediumEnum.MySQLProxy.value, "Proxy-2.x", "2.1.0.0.0.9", ["tlinux-3.2"])
        created = api.db_module.create(
            bk_biz_id=constant.BK_BIZ_ID,
            name="series-ha",
            cluster_type=ClusterType.TenDBHA.value,
            creator="admin",
            db_versions={
                MachineType.BACKEND.value: _layer(backend, []),
                MachineType.PROXY.value: _layer(proxy, []),
            },
        )
        ha_module = DBModule.objects.get(db_module_id=created["db_module_id"])
        bare_module = DBModule.objects.create(
            bk_biz_id=constant.BK_BIZ_ID,
            db_module_name="series-bare",
            cluster_type=ClusterType.TenDBHA.value,
            alias_name="series-bare",
            **_AUDIT,
        )
        series = storage_version_series([ha_module, bare_module])
        assert series[ha_module.db_module_id] == "MySQL-8.0"
        assert series[bare_module.db_module_id] == ""


class TestDeployPackage:
    @staticmethod
    def _create_ha_module(name: str, backend: DBVersion, proxy: DBVersion) -> int:
        created = api.db_module.create(
            bk_biz_id=constant.BK_BIZ_ID,
            name=name,
            cluster_type=ClusterType.TenDBHA.value,
            creator="admin",
            db_versions={
                MachineType.BACKEND.value: _layer(backend, []),
                MachineType.PROXY.value: _layer(proxy, []),
            },
        )
        return created["db_module_id"]

    @staticmethod
    def _create_legacy_module(name: str, cluster_type: str = ClusterType.TenDBHA.value) -> int:
        legacy = DBModule.objects.create(
            bk_biz_id=constant.BK_BIZ_ID,
            db_module_name=name,
            cluster_type=cluster_type,
            alias_name=name,
            **_AUDIT,
        )
        return legacy.db_module_id

    def test_get_layer_package(self):
        backend = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.11", ["tlinux-3.2"])
        proxy = _make_version(MediumEnum.MySQLProxy.value, "Proxy-2.x", "2.1.0.0.0.11", ["tlinux-3.2"])
        db_module_id = self._create_ha_module("deploy-pkg", backend, proxy)

        assert get_layer_package(db_module_id, AccessLayer.STORAGE) == Package.objects.get(db_version=backend)
        assert get_layer_package(db_module_id, AccessLayer.PROXY) == Package.objects.get(db_version=proxy)

        Package.objects.filter(db_version=proxy).update(enable=False)
        assert get_layer_package(db_module_id, AccessLayer.PROXY) == Package.objects.get(db_version=proxy)

        Package.objects.filter(db_version=proxy).update(db_version=None)
        with pytest.raises(DBModuleVersionException):
            get_layer_package(db_module_id, AccessLayer.PROXY)

        legacy_id = self._create_legacy_module("deploy-pkg-legacy")
        with pytest.raises(DBModuleVersionNotSetException):
            get_layer_package(legacy_id, AccessLayer.STORAGE)

    def test_get_layer_package_or_latest(self):
        backend = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.15", ["tlinux-3.2"])
        proxy = _make_version(MediumEnum.MySQLProxy.value, "Proxy-2.x", "2.1.0.0.0.15", ["tlinux-3.2"])
        db_module_id = self._create_ha_module("deploy-pkg-or-latest", backend, proxy)
        legacy_id = self._create_legacy_module("deploy-pkg-or-latest-legacy")
        mysql_latest = {"version": "MySQL-5.7", "pkg_type": MediumEnum.MySQL, "db_type": DBType.MySQL}
        proxy_latest = {"version": MediumEnum.Latest, "pkg_type": MediumEnum.MySQLProxy, "db_type": DBType.MySQL}

        latest_pkg = SimpleNamespace(name="latest.tar.gz")
        with mock.patch.object(Package, "get_latest_package", return_value=latest_pkg) as get_latest:
            bound_pkg = get_layer_package_or_latest(db_module_id, AccessLayer.STORAGE, **mysql_latest)
            get_latest.assert_not_called()

            assert get_layer_package_or_latest(legacy_id, AccessLayer.STORAGE, **mysql_latest) is latest_pkg
            get_latest.assert_called_with(**mysql_latest)

            # 没给兜底参数时不兜底
            get_latest.reset_mock()
            with pytest.raises(DBModuleVersionNotSetException):
                get_layer_package_or_latest(legacy_id, AccessLayer.STORAGE)
            with pytest.raises(DBModuleVersionNotSetException):
                get_layer_package_or_latest(legacy_id, AccessLayer.STORAGE, version="MySQL-5.7")
            with pytest.raises(DBModuleVersionNotSetException):
                get_layer_package_or_latest(
                    legacy_id, AccessLayer.STORAGE, version="MySQL-5.7", pkg_type=MediumEnum.MySQL
                )
            get_latest.assert_not_called()

            # 绑定了版本但版本下没有介质包时不兜底
            Package.objects.filter(db_version=proxy).update(db_version=None)
            with pytest.raises(DBModuleVersionException):
                get_layer_package_or_latest(db_module_id, AccessLayer.PROXY, **proxy_latest)

        assert bound_pkg == Package.objects.get(db_version=backend)

    def test_check_deploy_package(self):
        backend = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.12", ["tlinux-3.2"])
        proxy = _make_version(MediumEnum.MySQLProxy.value, "Proxy-2.x", "2.1.0.0.0.12", ["tlinux-3.2"])
        Package.objects.filter(db_version=backend).update(version="MySQL-8.0")
        db_module_id = self._create_ha_module("deploy-check", backend, proxy)

        check_deploy_package(db_module_id, AccessLayer.STORAGE, "MySQL-8.0")
        check_deploy_package(db_module_id, AccessLayer.PROXY)
        with pytest.raises(DBModuleVersionException):
            check_deploy_package(db_module_id, AccessLayer.STORAGE, "MySQL-5.7")

        Package.objects.filter(db_version=proxy).update(enable=False)
        check_deploy_package(db_module_id, AccessLayer.PROXY)

        Package.objects.filter(db_version=proxy).update(db_version=None)
        with pytest.raises(DBModuleVersionException):
            check_deploy_package(db_module_id, AccessLayer.PROXY)

        legacy_id = self._create_legacy_module("deploy-check-legacy")
        check_deploy_package(legacy_id, AccessLayer.STORAGE, "MySQL-5.7")
        check_deploy_package(legacy_id, AccessLayer.PROXY)

    def test_file_list_with_module(self):
        backend = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.13", ["tlinux-3.2"])
        proxy = _make_version(MediumEnum.MySQLProxy.value, "Proxy-2.x", "2.1.0.0.0.13", ["tlinux-3.2"])
        ha_module_id = self._create_ha_module("deploy-files", backend, proxy)

        remote = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.14", ["tlinux-3.2"])
        spider = _make_version(MediumEnum.Spider.value, "Spider-3", "3.8.0.0.0.14", ["tlinux-3.2"])
        cluster_module = api.db_module.create(
            bk_biz_id=constant.BK_BIZ_ID,
            name="deploy-files-cluster",
            cluster_type=ClusterType.TenDBCluster.value,
            creator="admin",
            db_versions={
                MachineType.REMOTE.value: _layer(remote, []),
                MachineType.SPIDER.value: _layer(spider, []),
            },
        )

        latest_pkg = SimpleNamespace(path="latest/pkg.tar.gz")
        with mock.patch.object(Package, "get_latest_package", return_value=latest_pkg), mock.patch.object(
            Package, "get_latest_package_v2_release", return_value=latest_pkg
        ), mock.patch.object(env, "MYSQL_BACKUP_PKG_MAP_ENABLE", False):
            file_list = GetFileListV2()
            mysql_files = file_list.mysql_install_package_with_module(ha_module_id, "MySQL-5.7")
            proxy_files = file_list.mysql_proxy_install_package_with_module(ha_module_id)
            spider_files = file_list.spider_master_install_package_with_module(
                cluster_module["db_module_id"], "Spider-1"
            )

            legacy_id = self._create_legacy_module("deploy-files-legacy")
            legacy_mysql_files = file_list.mysql_install_package_with_module(legacy_id, "MySQL-5.7")
            legacy_proxy_files = file_list.mysql_proxy_install_package_with_module(legacy_id)

        assert mysql_files[0].endswith(Package.objects.get(db_version=backend).path)
        assert proxy_files[1].endswith(Package.objects.get(db_version=proxy).path)
        assert spider_files[1].endswith(Package.objects.get(db_version=spider).path)
        assert legacy_mysql_files[0].endswith(latest_pkg.path)
        assert legacy_proxy_files[1].endswith(latest_pkg.path)

    def test_proxy_deploy_payload(self):
        backend = _make_version(MediumEnum.MySQL.value, "MySQL-8.0", "8.0.32.0.0.15", ["tlinux-3.2"])
        proxy = _make_version(MediumEnum.MySQLProxy.value, "Proxy-2.x", "2.1.0.0.0.15", ["tlinux-3.2"])
        payload = MysqlActPayload.__new__(MysqlActPayload)
        payload.db_module_id = self._create_ha_module("deploy-proxy-payload", backend, proxy)
        payload.proxy_account = {}
        payload.ticket_data = {}

        latest_pkg = SimpleNamespace(name="mysql-proxy-latest.tar.gz", md5="latest")
        with mock.patch.object(Package, "get_latest_package", return_value=latest_pkg), mock.patch.object(
            MysqlActPayload, "_ProxyActPayload__get_proxy_config", return_value={}
        ):
            with_module = payload.get_install_proxy_for_deploy_payload_with_module(ip="127.0.0.1")
            without_module = payload.get_install_proxy_for_deploy_payload(ip="127.0.0.1")

        assert with_module["payload"]["extend"]["pkg"] == Package.objects.get(db_version=proxy).name
        assert without_module["payload"]["extend"]["pkg"] == latest_pkg.name
