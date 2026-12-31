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

from typing import Optional

from backend import env
from backend.components.constants import SSLEnum
from backend.configuration.constants import DBType
from backend.db_meta.api.db_module.version import get_layer_package_or_latest
from backend.db_meta.enums import AccessLayer
from backend.db_meta.enums.version_phase import PkgSeries
from backend.db_package.exceptions import PackageNotExistException
from backend.db_package.models import Package, VersionSeries
from backend.db_services.redis.util import is_predixy_proxy_type
from backend.db_services.version.constants import PredixyVersion, TwemproxyVersion
from backend.flow.consts import CLOUD_SSL_PATH, MediumEnum, MysqlVersionToDBBackupForMap
from backend.flow.utils.redis.redis_package_resolver import RedisUpgradePackageResolver, RedisUpgradeTarget
from backend.flow.utils.redis.redis_util import get_latest_redis_package_by_version, get_redis_package_v2_release


class GetFileList(object):
    """
    定义获取文件列表的对象，调用时通过任务类型、节点属性、来判断应该下发什么文件
    定义新场景时，可以根据
    """

    def __init__(self, db_type: str = DBType.MySQL):
        """
        @param db_type: db类型，默认是MySQL，如果是Redis这actuator包不一样
        """
        # Mongo/Redis 周边介质走 V2（series=latest）；其他 DB 暂保留 V1
        if str(db_type) == DBType.MongoDB.value:
            from backend.flow.utils.mongodb.version_utils import get_mongodb_package_v2_release

            self.actuator_pkg = get_mongodb_package_v2_release(MediumEnum.DBActuator.value)
        elif str(db_type) == DBType.Redis.value:
            self.actuator_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.DBActuator)
        else:
            self.actuator_pkg = Package.get_latest_package(
                version=MediumEnum.Latest, pkg_type=MediumEnum.DBActuator, db_type=db_type
            )

    def get_db_actuator_download_info(self) -> tuple:
        """
        最新的db_actuator介质包路径和MD5值
        """
        return (
            f"{env.BKREPO_ENDPOINT_URL}/generic/{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            self.actuator_pkg.md5,
        )

    def get_db_actuator_package(self):
        """
        最新的db_actuator介质包路径
        """
        return [f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}"]

    def redis_keystat_package(self) -> list:
        """redis-keystat 工具包（key-splitter / rdb / redis-cli）"""
        pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisKeystat)
        return [f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{pkg.path}"]

    def get_db_dba_toolkit_package(self):
        """
        最新的dba_toolkit包
        """
        dba_toolkit = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLToolKit)
        return [f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{dba_toolkit.path}"]

    @staticmethod
    def get_mysql_surrounding_apps_package(
        is_install_backup: bool = True,
        is_install_monitor: bool = True,
        is_install_toolkit: bool = True,
        is_install_checksum: bool = True,
        db_backup_pkg_type: MediumEnum = None,
    ):
        """
        mysql的备份介质包和数据校验介质包，提供切换后重建用的
        @param is_install_backup 是否要下发备份程序的介质包
        @param is_install_monitor 是否要下发监控程序的介质包
        @param is_install_toolkit 是否要下发dba-toolkit的介质包
        @param db_backup_pkg_type 下发备份程序的介质包类型
        """
        rotate_binlog = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLRotateBinlog)
        mysql_crond_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLCrond)
        pkg_list = [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{rotate_binlog.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_crond_pkg.path}",
        ]

        if is_install_checksum:
            checksum_series = VersionSeries.objects.filter(
                distribution__db_type=DBType.MySQL, distribution__pkg_type=MediumEnum.MySQLChecksum
            ).exclude(name=PkgSeries.LATEST)
            checksum_pkgs = [
                Package.get_latest_package_v2_release(
                    pkg_type=MediumEnum.MySQLChecksum, series=cs.name, db_type=DBType.MySQL
                )
                for cs in checksum_series
            ]
            pkg_list.extend([f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{cp.path}" for cp in checksum_pkgs])

        if is_install_toolkit:
            # 下发dba-toolkit的介质包
            dba_toolkit_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLToolKit)
            pkg_list.append(f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{dba_toolkit_pkg.path}")
        if is_install_monitor:
            # 下发监控程序的介质包
            mysql_monitor_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLMonitor)
            pkg_list.append(f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_monitor_pkg.path}")

        if is_install_backup:
            # 下发备份程序的介质包
            if db_backup_pkg_type:
                # 如果直接传db_backup_pkg_type，则以它为准
                db_backup_pkg = Package.get_latest_package_v2_release(pkg_type=db_backup_pkg_type)
                pkg_list.append(f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{db_backup_pkg.path}")
                return pkg_list

            elif env.MYSQL_BACKUP_PKG_MAP_ENABLE:
                # 内部环境，追加内部版本介质包
                txsql_db_backup_pkg = Package.get_latest_package_v2_release(pkg_type=MediumEnum.DbBackupTXSQL)
                pkg_list.append(f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{txsql_db_backup_pkg.path}")
            else:
                pass

            # 默认情况下
            db_backup_pkg = Package.get_latest_package_v2_release(pkg_type=MediumEnum.DbBackup)
            pkg_list.append(f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{db_backup_pkg.path}")

        return pkg_list

    def mysql_install_package(self, db_version: str) -> list:
        """
        mysql安装需要的安装包
        """
        if env.MYSQL_BACKUP_PKG_MAP_ENABLE:
            db_backup_pkg_type = MysqlVersionToDBBackupForMap[db_version]
        else:
            db_backup_pkg_type = MediumEnum.DbBackup

        mysql_pkg = Package.get_latest_package(version=db_version, pkg_type=MediumEnum.MySQL)
        db_backup_pkg = Package.get_latest_package_v2_release(pkg_type=db_backup_pkg_type)
        checksum_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLChecksum)
        dba_toolkit = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLToolKit)
        rotate_binlog = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLRotateBinlog)
        mysql_crond_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLCrond)
        mysql_monitor_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLMonitor)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{db_backup_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{checksum_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{dba_toolkit.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{rotate_binlog.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_crond_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_monitor_pkg.path}",
        ]

    # MYSQL_RESTORE_SLAVE
    def mysql_restore_slave(self, db_version: str) -> list:
        """
        重建mysql slave 需要的pkg列表
        """
        if env.MYSQL_BACKUP_PKG_MAP_ENABLE:
            db_backup_pkg_type = MysqlVersionToDBBackupForMap[db_version]
        else:
            db_backup_pkg_type = MediumEnum.DbBackup

        mysql_pkg = Package.get_latest_package(version=db_version, pkg_type=MediumEnum.MySQL)
        db_backup_pkg = Package.get_latest_package_v2_release(pkg_type=db_backup_pkg_type)
        mysql_crond_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLCrond)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{db_backup_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_crond_pkg.path}",
        ]

    def mysql_proxy_install_package(self) -> list:
        """
        mysql_proxy安装需要的安装包列表
        """
        proxy_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLProxy)
        mysql_crond_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLCrond)
        mysql_monitor_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLMonitor)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{proxy_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_crond_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_monitor_pkg.path}",
        ]

    def mysql_proxy_upgrade_package(self, pkg_id: str) -> list:
        """
        mysql_proxy 升级需要的安装包列表
        """
        proxy_pkg = Package.objects.get(id=pkg_id, pkg_type=MediumEnum.MySQLProxy)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{proxy_pkg.path}",
        ]

    def spider_upgrade_package(self, pkg_id: int) -> list:
        """
        spider 升级需要的安装包列表
        """
        spider_pkg = Package.objects.get(id=pkg_id, pkg_type=MediumEnum.Spider)
        tdbctl_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.tdbCtl, db_type=DBType.MySQL
        )
        mysql_crond_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLCrond, db_type=DBType.MySQL
        )
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{spider_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{tdbctl_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_crond_pkg.path}",
        ]

    def mysql_upgrade_package(self, pkg_id: int, db_version: str) -> list:
        """
        mysql 升级需要的安装包列表
        """
        mysql_pkg = Package.objects.get(id=pkg_id, pkg_type=MediumEnum.MySQL)
        if db_version == "":
            db_version = mysql_pkg.version
        if env.MYSQL_BACKUP_PKG_MAP_ENABLE:
            db_backup_pkg_type = MysqlVersionToDBBackupForMap[db_version]
        else:
            db_backup_pkg_type = MediumEnum.DbBackup
        db_backup_pkg = Package.get_latest_package_v2_release(pkg_type=db_backup_pkg_type)
        checksum_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLChecksum)
        dba_toolkit = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLToolKit)
        rotate_binlog = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLRotateBinlog)
        mysql_crond_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLCrond)
        mysql_monitor_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLMonitor)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{db_backup_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{checksum_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{dba_toolkit.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{rotate_binlog.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_crond_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_monitor_pkg.path}",
        ]

    def riak_install_package(self, db_version: str) -> list:
        """
        riak安装需要的安装包列表
        """
        riak_pkg = Package.get_latest_package(version=db_version, pkg_type=MediumEnum.Riak, db_type=DBType.Riak)
        mysql_crond_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLCrond)
        riak_monitor_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.RiakMonitor, db_type=DBType.Riak.value
        )
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{riak_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_crond_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{riak_monitor_pkg.path}",
        ]

    def redis_cluster_apply_proxy(self, cluster_type, upgrade_target: Optional[RedisUpgradeTarget] = None) -> list:
        """
        部署redis,所有节点需要的proxy pkg包
        """
        version = TwemproxyVersion.TwemproxyLatest
        pkg_type = MediumEnum.Twemproxy
        if is_predixy_proxy_type(cluster_type):
            version = PredixyVersion.PredixyLatest
            pkg_type = MediumEnum.Predixy

        if upgrade_target:
            # 升级指定目标版本: 不限定版本阶段与 *-latest 系列
            proxy_pkg = RedisUpgradePackageResolver([pkg_type]).package(upgrade_target)
        else:
            proxy_pkg = get_redis_package_v2_release(pkg_type=pkg_type, series=version.value)
        bkdbmon_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.DbMon)
        redis_tool_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisTools)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{proxy_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redis_tool_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{bkdbmon_pkg.path}",
        ]

    def redis_cluster_apply_backend(self, db_version: str) -> list:
        """
        部署redis,所有节点需要的redis pkg包
        """
        redis_pkg = get_latest_redis_package_by_version(db_version)
        redis_tool_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisTools)
        bkdbmon_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.DbMon)
        ret = [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redis_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redis_tool_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{bkdbmon_pkg.path}",
        ]
        if db_version.startswith(("Redis-", "Valkey-")):
            # 如果是 cache Redis,则下发 redis modules 介质
            redismodules_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisModules)
            ret.append(f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redismodules_pkg.path}")
        return ret

    def redis_cluster_version_update(
        self, db_version: str, upgrade_target: Optional[RedisUpgradeTarget] = None
    ) -> list:
        """
        redis集群版本升级
        """
        redis_pkg = get_latest_redis_package_by_version(db_version, upgrade_target=upgrade_target)
        bkdbmon_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.DbMon)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redis_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{bkdbmon_pkg.path}",
        ]

    def redis_actuator_backend(self) -> list:
        """
        下发redis actuator
        """
        return [f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}"]

    def redis_dbmon(self) -> list:
        """
        安装 或者重装 dbmon
        """
        bkdbmon_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.DbMon)
        redis_tool_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisTools)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redis_tool_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{bkdbmon_pkg.path}",
        ]

    def redis_actuator(
        self,
    ) -> list:
        """
        Redis actuator 包
        """
        redis_tool_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisTools)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redis_tool_pkg.path}",
        ]

    def tendisplus_apply_proxy(self) -> list:
        proxy_pkg = get_redis_package_v2_release(
            pkg_type=MediumEnum.Predixy, series=PredixyVersion.PredixyLatest.value
        )
        bkdbmon_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.DbMon)
        redis_tool_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisTools)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{proxy_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redis_tool_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{bkdbmon_pkg.path}",
        ]

    def tendisplus_apply_backend(self, db_version: str) -> list:
        redis_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.TendisPlus, series=db_version)
        redis_tool_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisTools)
        bkdbmon_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.DbMon)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redis_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redis_tool_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{bkdbmon_pkg.path}",
        ]

    def mysql_import_sqlfile(self, path: str, filelist: list) -> list:
        """
        返回执行导入SQL需要下发分的文件
        """
        fileaddrs = []
        for filename in filelist:
            fileaddrs.append(f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{path}/{filename}")
        # fileaddrs.append(f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}")
        return fileaddrs

    def es_apply(self, db_version: str, install_plugin_list: list) -> list:
        # 部署es所有节点需要的pkg列表
        es_pkg = Package.get_latest_package(version=db_version, pkg_type=MediumEnum.Es, db_type=DBType.Es)
        file_list = [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{es_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
        ]

        for plugin in install_plugin_list:
            plugin_pkg = Package.get_latest_package(version=plugin, pkg_type=MediumEnum.EsPlugin, db_type=DBType.Es)
            file_list.append(f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{plugin_pkg.path}")

        return file_list

    def es_scale_up(self, db_version: str, install_plugin_list: list) -> list:
        # 扩容es所有节点需要的pkg列表
        es_pkg = Package.get_latest_package(version=db_version, pkg_type=MediumEnum.Es, db_type=DBType.Es)
        file_list = [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{es_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
        ]
        for plugin in install_plugin_list:
            plugin_pkg = Package.get_latest_package(version=plugin, pkg_type=MediumEnum.EsPlugin, db_type=DBType.Es)
            file_list.append(f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{plugin_pkg.path}")

        return file_list

    def es_disable(self) -> list:
        # 禁用集群只需要actuator
        return self.get_db_actuator_package()

    def es_enable(self) -> list:
        # 启用集群只需要actuator
        return self.get_db_actuator_package()

    def es_reboot(self) -> list:
        # 重启实例只需要actuator
        return self.get_db_actuator_package()

    def es_destroy(self) -> list:
        # 销毁集群只需要actuator
        return self.get_db_actuator_package()

    def es_shrink(self) -> list:
        # 缩容集群只需要actuator
        return self.get_db_actuator_package()

    def kafka_apply(self, db_version: str) -> list:
        # 部署kafka集群，所有节点需要的pkg列表
        kafka_pkg = Package.get_latest_package(version=db_version, pkg_type=MediumEnum.Kafka, db_type=DBType.Kafka)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{kafka_pkg.path}",
        ]

    def reboot(self) -> list:
        # 重启实例只需要actuator
        return self.get_db_actuator_package()

    def influxdb_apply(self, db_version: str) -> list:
        # 部署kafka集群，所有节点需要的pkg列表
        influxdb_pkg = Package.get_latest_package(
            version=db_version, pkg_type=MediumEnum.Influxdb, db_type=DBType.InfluxDB
        )
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{influxdb_pkg.path}",
        ]

    def kafka_dbactuator(self) -> list:
        """
        只拉取kafka actuator
        """
        return self.get_db_actuator_package()

    def redis_base(self) -> list:
        """
        redis单据基础包：act + tool工具包 + dbmon
        """
        redis_tool_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisTools)
        bkdbmon_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.DbMon)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redis_tool_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{bkdbmon_pkg.path}",
        ]

    @classmethod
    def redis_load_module(cls) -> list:
        """
        redis load module, actuator + redis_modules
        """
        redis_actuator_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.DBActuator)
        redis_modules_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisModules)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redis_actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redis_modules_pkg.path}",
        ]

    @classmethod
    def redis_add_dts_server(self) -> list:
        """
        redis add dts_server
        """
        redis_actuator_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.DBActuator)
        redis_dts_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisDts)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redis_actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{redis_dts_pkg.path}",
        ]

    def redis_remove_dts_server(self) -> list:
        """
        redis remove dts_server
        """
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
        ]

    def hdfs_apply(self, db_version: str) -> list:
        # 部署hdfs集群需要的pkg列表
        hdfs_pkg = Package.get_latest_package(version=db_version, pkg_type=MediumEnum.Hdfs, db_type=DBType.Hdfs)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{hdfs_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
        ]

    def hdfs_actuator(self) -> list:
        # 执行hdfs actor需要的文件列表
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
        ]

    @classmethod
    def nginx_apply(cls, version: str = MediumEnum.Latest) -> list:
        # 部署云区域nginx服务的文件列表
        nginx_pkg = Package.get_latest_package(version=version, pkg_type=MediumEnum.CloudNginx, db_type=DBType.Cloud)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{nginx_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{CLOUD_SSL_PATH}/{SSLEnum.SERVER_CRT}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{CLOUD_SSL_PATH}/{SSLEnum.SERVER_KEY}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{CLOUD_SSL_PATH}/{SSLEnum.CLIENT_CRT}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{CLOUD_SSL_PATH}/{SSLEnum.CLIENT_KEY}",
        ]

    @classmethod
    def dns_apply(cls) -> list:
        # 部署云区域nginx服务的文件列表
        dns_bind_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.CloudDNSBind, db_type=DBType.Cloud
        )
        dns_pull_crond_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.CloudDNSPullCrond, db_type=DBType.Cloud
        )
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{dns_bind_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{dns_pull_crond_pkg.path}",
        ]

    @classmethod
    def dbha_apply(cls) -> list:
        # 部署云区域dbha服务的文件列表
        dbha_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.CloudDBHA, db_type=DBType.Cloud
        )
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{dbha_pkg.path}",
        ]

    @classmethod
    def drs_apply(cls) -> list:
        # 部署云区域drs服务的文件列表
        drs_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.CloudDRS, db_type=DBType.Cloud
        )
        tmysqlparse_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.CloudDRSTymsqlParse, db_type=DBType.Cloud
        )
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{drs_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{tmysqlparse_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{CLOUD_SSL_PATH}/{SSLEnum.SERVER_CRT}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{CLOUD_SSL_PATH}/{SSLEnum.SERVER_KEY}",
        ]

    def pulsar_apply(self, db_version: str) -> list:
        # 部署es所有节点需要的pkg列表
        pulsar_pkg = Package.get_latest_package(version=db_version, pkg_type=MediumEnum.Pulsar, db_type=DBType.Pulsar)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{pulsar_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
        ]

    def pulsar_actuator(self) -> list:
        # 执行pulsar actor需要的文件列表
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
        ]

    def spider_master_install_package(self, spider_version: str) -> list:
        """
        部署spider master节点时需要的介质包
        spider master 和 spider ctl 混合部署一起，所以下发两个介质包
        """
        spider_master_pkg = Package.get_latest_package(
            version=spider_version, pkg_type=MediumEnum.Spider, db_type=DBType.MySQL
        )
        tdbctl_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.tdbCtl, db_type=DBType.MySQL
        )
        mysql_crond_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLCrond, db_type=DBType.MySQL
        )
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{spider_master_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{tdbctl_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_crond_pkg.path}",
        ]

    def spider_slave_install_package(self, spider_version: str) -> list:
        """
        部署spider slave节点需要的介质包
        """
        spider_slave_pkg = Package.get_latest_package(
            version=spider_version, pkg_type=MediumEnum.Spider, db_type=DBType.MySQL
        )
        mysql_crond_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLCrond, db_type=DBType.MySQL
        )
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{spider_slave_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_crond_pkg.path}",
        ]

    def tdbctl_install_package(self) -> list:
        tdbctl_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.tdbCtl, db_type=DBType.MySQL
        )
        db_backup_pkg = Package.get_latest_package_v2_release(pkg_type=MediumEnum.DbBackup)

        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{db_backup_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{tdbctl_pkg.path}",
        ]

    def tdbctl_upgrade_package(self, pkg_id: int) -> list:
        """
        tdbctl 升级需要的安装包列表
        """
        tdbctl_pkg = Package.objects.get(id=pkg_id, pkg_type=MediumEnum.tdbCtl, db_type=DBType.MySQL)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{tdbctl_pkg.path}",
        ]

    @staticmethod
    def get_spider_apps_package():
        """
        spider 安装周边程序所需要下载介质包列表
        """
        db_backup_pkg = Package.get_latest_package_v2_release(pkg_type=MediumEnum.DbBackup)
        mysql_monitor_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLMonitor)
        dba_toolkit = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLToolKit)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{dba_toolkit.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{db_backup_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_monitor_pkg.path}",
        ]

    def get_tbinlogdumper_package(self):
        """
        获取tbinlogdumper安装的
        """
        tbinlogdumper_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.TBinlogDumper, db_type=DBType.MySQL
        )
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{tbinlogdumper_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
        ]

    def doris_apply(self, db_version: str) -> list:
        # 部署doris所有节点需要的pkg列表
        doris_pkg = Package.get_latest_package(version=db_version, pkg_type=MediumEnum.Doris, db_type=DBType.Doris)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{doris_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
        ]

    def doris_actuator(self) -> list:
        # 执行doris actor需要的文件列表
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
        ]

    def get_sqlserver_package(self, db_version: str):
        """
        获取Sqlserver的安装包
        """
        sqlserver_pkg = Package.get_latest_package(
            version=db_version, pkg_type=MediumEnum.Sqlserver, db_type=DBType.Sqlserver
        )
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{sqlserver_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
        ]

    def mongodb_pkg(self, db_version: str, include_dbtools: bool = False) -> list:
        """
        部署mongodb,需要的pkg包
        include_dbtools: 仅在安装 mongod 介质下发时附带 dbtools (mongotools.tar.gz)
        """
        from backend.flow.utils.mongodb.version_utils import get_mongodb_package_v2_release, lookup_mongodb_package

        mongodb_pkg = lookup_mongodb_package(db_version)
        if mongodb_pkg is None:
            raise PackageNotExistException(version=db_version, pkg_type=MediumEnum.MongoDB, db_type=DBType.MongoDB)
        file_list = [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mongodb_pkg.path}",
        ]
        if include_dbtools:
            dbtools_pkg = get_mongodb_package_v2_release(MediumEnum.DBTools.value)
            file_list.append(f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{dbtools_pkg.path}")
        return file_list

    def mongodb_actuator_pkg(self) -> list:
        """
        mongodb的actuator包
        """

        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
        ]

    def vm_apply(self, db_version: str) -> list:
        """
        vm的介质包跟dbactuator
        """
        vm_pkg = Package.get_latest_package(version=db_version, pkg_type=MediumEnum.Vm, db_type=DBType.Vm)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{vm_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
        ]

    def vm_actuator(self) -> list:
        """
        vm的dbactuator包
        """
        return self.get_db_actuator_package()

    def oracle_actuator_pkg(self) -> list:
        """
        oracle的actuator包
        """

        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
        ]

    def oracle_install_package(self, db_version: str, patch_versions: list) -> list:
        """
        oracle安装需要的安装包列表
        """

        oracle_pkg = Package.get_latest_package(version=db_version, pkg_type=MediumEnum.Oracle, db_type=DBType.Oracle)
        oracle_patch_pkgs = []
        for patch_version in patch_versions:
            oracle_patch_pkg = Package.get_latest_package(
                version=patch_version, pkg_type=MediumEnum.Patch, db_type=DBType.Oracle
            )
            oracle_patch_pkgs.append(oracle_patch_pkg)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{oracle_pkg.path}",
            *[
                f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{oracle_patch_pkg.path}"
                for oracle_patch_pkg in oracle_patch_pkgs
            ],
        ]

    def oracle_file(self, path: str, filelist: list) -> list:
        """
        返回执行需要下发分的文件
        """
        fileaddrs = []
        for filename in filelist:
            fileaddrs.append(f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{path}/{filename}")
        return fileaddrs

    def get_tlinux4_dependencies_package(self) -> list:
        """
        tlinux4依赖包，可能返回多个rpm依赖包
        @return: 返回包信息列表，每个元素为 (包名, 下载URL) 元组
        """
        tlinux4_dependencies_pkgs = Package.objects.filter(
            pkg_type=MediumEnum.TLinux4Dependencies, db_type=DBType.MySQL, enable=True
        ).order_by("-update_at")

        non_perl_pkgs = []
        perl_pkgs = []
        for pkg in tlinux4_dependencies_pkgs:
            pkg_info = (
                pkg.name,
                f"{env.BKREPO_ENDPOINT_URL}/generic/{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{pkg.path}",
            )
            # perl相关依赖包 依赖其他的包，需要后安装
            if "perl" in pkg.name.lower():
                perl_pkgs.append(pkg_info)
            else:
                non_perl_pkgs.append(pkg_info)
        return non_perl_pkgs + perl_pkgs

    @classmethod
    def get_dbha_v2_probe_package(cls) -> tuple:
        """
        获取最新的 dbha-v2-probe 探针介质包
        返回 (file_list, pkg_name) 元组：
        - file_list: 用于 TransFileComponent 下发的文件路径列表
        - pkg_name: 包文件名，用于 shell 脚本中动态解压（自动适配版本更新）
        """
        probe_pkg = Package.get_latest_package_by_semver(
            pkg_type=MediumEnum.DBHAV2Probe,
            db_type=DBType.Cloud,
        )
        return (
            [f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{probe_pkg.path}"],
            probe_pkg.name,
        )


class GetFileListV2(GetFileList):
    """
    按模块绑定的版本选择介质包，后续逐步替换 GetFileList 中按版本系列取最新介质的方法。
    存量模块对应层还没绑定版本时，按传入的版本系列取最新介质；绑定了版本但版本下没有介质包时抛 DBModuleVersionException。
    """

    def mysql_install_package_with_module(self, db_module_id: int, fallback_version: str) -> list:
        """
        mysql安装需要的安装包，mysql 介质取模块存储层绑定的版本
        """
        mysql_pkg = get_layer_package_or_latest(
            db_module_id,
            AccessLayer.STORAGE,
            version=fallback_version,
            pkg_type=MediumEnum.MySQL,
            db_type=DBType.MySQL,
        )
        if env.MYSQL_BACKUP_PKG_MAP_ENABLE:
            db_backup_pkg_type = MysqlVersionToDBBackupForMap[mysql_pkg.version]
        else:
            db_backup_pkg_type = MediumEnum.DbBackup

        db_backup_pkg = Package.get_latest_package_v2_release(pkg_type=db_backup_pkg_type)
        checksum_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLChecksum)
        dba_toolkit = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLToolKit)
        rotate_binlog = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLRotateBinlog)
        mysql_crond_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLCrond)
        mysql_monitor_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLMonitor)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{db_backup_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{checksum_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{dba_toolkit.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{rotate_binlog.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_crond_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_monitor_pkg.path}",
        ]

    def mysql_proxy_install_package_with_module(self, db_module_id: int) -> list:
        """
        mysql_proxy安装需要的安装包列表，proxy 介质取模块接入层绑定的版本
        """
        proxy_pkg = get_layer_package_or_latest(
            db_module_id,
            AccessLayer.PROXY,
            version=MediumEnum.Latest,
            pkg_type=MediumEnum.MySQLProxy,
            db_type=DBType.MySQL,
        )
        mysql_crond_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLCrond)
        mysql_monitor_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLMonitor)
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{proxy_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_crond_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_monitor_pkg.path}",
        ]

    def spider_master_install_package_with_module(self, db_module_id: int, fallback_version: str) -> list:
        """
        部署spider master节点时需要的介质包，spider 介质取模块接入层绑定的版本
        spider master 和 spider ctl 混合部署一起，所以下发两个介质包，tdbctl 不受模块版本约束
        """
        spider_master_pkg = get_layer_package_or_latest(
            db_module_id,
            AccessLayer.PROXY,
            version=fallback_version,
            pkg_type=MediumEnum.Spider,
            db_type=DBType.MySQL,
        )
        tdbctl_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.tdbCtl, db_type=DBType.MySQL
        )
        mysql_crond_pkg = Package.get_latest_package(
            version=MediumEnum.Latest, pkg_type=MediumEnum.MySQLCrond, db_type=DBType.MySQL
        )
        return [
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{self.actuator_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{spider_master_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{tdbctl_pkg.path}",
            f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}/{mysql_crond_pkg.path}",
        ]
