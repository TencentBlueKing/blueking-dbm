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
import copy
import pathlib
from typing import List

from backend.configuration.constants import DBType
from backend.configuration.helpers import mysql_checksum_serial
from backend.db_meta.enums import AccessLayer, MachineType, TenDBClusterSpiderRole
from backend.db_meta.enums.version_phase import PkgSeries
from backend.db_meta.models import Cluster, Machine, ProxyInstance
from backend.db_package.models import Package, VersionSeries
from backend.db_proxy.reverse_api.common.impl import list_nginx_addrs
from backend.flow.consts import DBActuatorActionEnum, DBActuatorTypeEnum, MediumEnum, MysqlVersionToDBBackupForMap
from backend.flow.engine.bamboo.scene.mysql.deploy_peripheraltools.departs import (
    DeployPeripheralToolsDepart,
    remove_departs,
)
from backend.flow.utils.mysql.act_payload.base.payload_base import PayloadBase
from backend.flow.utils.mysql.act_payload.mixed.account_mixed.mysql_account_mixed import MySQLAccountMixed
from backend.flow.utils.mysql.act_payload.mixed.account_mixed.proxy_account_mixed import ProxyAccountMixed
from backend.flow.utils.mysql.dts.monitor_config import DTS_MACHINE_TYPES


class PeripheralToolsPayload(PayloadBase, MySQLAccountMixed, ProxyAccountMixed):
    def __filter_departs(
        self, ip: str, departs: List[DeployPeripheralToolsDepart]
    ) -> List[DeployPeripheralToolsDepart]:
        m = Machine.objects.get(bk_cloud_id=self.bk_cloud_id, ip=ip)
        res = copy.deepcopy(departs)

        # 接入层进一步修饰 departs
        if m.access_layer == AccessLayer.PROXY:
            # 所有接入层都不用校验
            res = remove_departs(
                res, DeployPeripheralToolsDepart.MySQLTableChecksum, DeployPeripheralToolsDepart.MySQLRotateBinlog
            )

            # DTS 无 ProxyInstance / spider 扩展，不能走下面的 spider 备份裁剪
            if m.machine_type in DTS_MACHINE_TYPES:
                self.logger.info("{} departs: {}".format(ip, res))
                return res

            # tendbha proxy 不用备份, rotate
            if m.machine_type == MachineType.PROXY:
                res = remove_departs(res, DeployPeripheralToolsDepart.MySQLDBBackup)
            else:  # spider
                ins = ProxyInstance.objects.filter(machine=m).first()
                # 只需要 slave, spider master 备份
                if ins.tendbclusterspiderext.spider_role not in [
                    TenDBClusterSpiderRole.SPIDER_MASTER,
                    TenDBClusterSpiderRole.SPIDER_SLAVE,
                ]:
                    res = remove_departs(res, DeployPeripheralToolsDepart.MySQLDBBackup)

        if m.machine_type == MachineType.SINGLE:
            res = remove_departs(res, DeployPeripheralToolsDepart.MySQLTableChecksum)

        self.logger.info("{} departs: {}".format(ip, res))
        return res

    def gen_config(self, **kwargs):
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.GenPeripheralToolsConfig.value,
            "payload": {
                "extend": {
                    "ip": kwargs["ip"],
                    "bk_cloud_id": self.bk_cloud_id,
                    "ports": self.cluster["ports"],
                    "departs": self.__filter_departs(kwargs["ip"], self.cluster["departs"]),
                    "nginx_addrs": list_nginx_addrs(bk_cloud_id=self.bk_cloud_id),
                },
            },
        }

    def reload_config(self, **kwargs):
        p = self.gen_config(**kwargs)
        p["action"] = DBActuatorActionEnum.ReloadPeripheralToolsConfig.value
        return p

    def deploy_binary(self, **kwargs):
        departs = self.cluster["departs"]
        ip = kwargs["ip"]

        m = Machine.objects.get(ip=ip, bk_cloud_id=self.bk_cloud_id)
        depart_pkgs = {}

        if DeployPeripheralToolsDepart.MySQLDBBackup in departs:
            departs = remove_departs(departs, DeployPeripheralToolsDepart.MySQLDBBackup)
            dbbackup_override = self.cluster.get("dbbackup_pkg_override")
            if dbbackup_override:
                depart_pkgs[DeployPeripheralToolsDepart.MySQLDBBackup] = {
                    "pkg": dbbackup_override["pkg"],
                    "pkg_md5": dbbackup_override["pkg_md5"],
                }
            elif m.machine_type == MachineType.PROXY:
                pass
            else:
                if m.machine_type == MachineType.SPIDER:
                    dbbackup_pkg_type = MediumEnum.DbBackup
                else:
                    db_version = Cluster.objects.filter(storageinstance__machine__ip=ip).first().major_version
                    dbbackup_pkg_type = MysqlVersionToDBBackupForMap[db_version]

                db_backup_pkg = Package.get_latest_package_v2_release(pkg_type=dbbackup_pkg_type)
                # path like /mysql/dbbackup/latest/dbbackup-go-universal.tar.gz
                # path.basename may be different from pkg.name for dbbackup/dbbackup-txsql
                depart_pkgs[DeployPeripheralToolsDepart.MySQLDBBackup] = {
                    "pkg": pathlib.Path(db_backup_pkg.path).name,  # dbbackup_pkg.name,
                    "pkg_md5": db_backup_pkg.md5,
                }

        # 处理 mysql 数据校验组件介质包选择：按集群/业务灰度决定用 checksum-rs 还是 checksum-go
        if DeployPeripheralToolsDepart.MySQLTableChecksum in departs:
            departs = remove_departs(departs, DeployPeripheralToolsDepart.MySQLTableChecksum)

            # 默认使用 checksum-go
            checksum_serial = "checksum-go"
            # 查找当前 IP 关联的 MySQL 集群，用于判断该集群命中的校验版本
            clusters = Cluster.objects.filter(
                storageinstance__machine__ip=ip, storageinstance__machine__bk_cloud_id=self.bk_cloud_id
            ).distinct()

            # 任一关联集群命中 checksum-rs 则优先使用 checksum-rs
            for cluster_obj in clusters:
                serial = mysql_checksum_serial(
                    bk_biz_id=cluster_obj.bk_biz_id, cluster_id=cluster_obj.pk, immute_domain=cluster_obj.immute_domain
                )
                if serial == "checksum-rs":
                    checksum_serial = serial
                    break

            # 兼容存量：介质版本管理里还没同时维护 checksum-go/checksum-rs 两个系列时，回退到 latest 系列
            if (
                VersionSeries.objects.filter(
                    distribution__pkg_type=MediumEnum.MySQLChecksum,
                    distribution__db_type=DBType.MySQL,
                    name__in=["checksum-go", "checksum-rs"],
                )
                .distinct()
                .count()
                < 2
            ):
                checksum_serial = PkgSeries.LATEST

            # 按对应版本系列取最新 release 介质包
            checksum_pkg = Package.get_latest_package_v2_release(
                pkg_type=MediumEnum.MySQLChecksum, series=checksum_serial, db_type=DBType.MySQL
            )
            # 下发到目标机器的包名和 md5
            depart_pkgs[DeployPeripheralToolsDepart.MySQLTableChecksum] = {
                "pkg": pathlib.Path(checksum_pkg.path).name,
                "pkg_md5": checksum_pkg.md5,
            }

        for depart in departs:
            pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=depart)
            depart_pkgs[depart] = {
                "pkg": pkg.name,
                "pkg_md5": pkg.md5,
            }

        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.DeployPeripheralToolsBinary.value,
            "payload": {
                "extend": {
                    "ip": ip,
                    "bk_cloud_id": self.bk_cloud_id,
                    "nginx_addrs": list_nginx_addrs(bk_cloud_id=self.bk_cloud_id),
                    "departs": depart_pkgs,
                },
            },
        }

    def standardize_instance(self, **kwargs):
        ip = kwargs["ip"]
        m = Machine.objects.get(ip=ip, bk_cloud_id=self.bk_cloud_id)

        if m.machine_type == MachineType.PROXY:
            return {
                "db_type": DBActuatorTypeEnum.Proxy.value,
                "action": DBActuatorActionEnum.StandardizeTenDBHAProxy.value,
                "payload": {
                    "general": {"runtime_account": self.proxy_admin_account()},
                    "extend": {
                        "dbha_account": self.mysql_dbha_account(self.bk_cloud_id)["user"],
                        "port_list": self.cluster["ports"],
                        "ip": ip,
                    },
                },
            }
        else:
            if m.machine_type == MachineType.SPIDER:
                major_version = Cluster.objects.filter(proxyinstance__machine__ip=ip).first().major_version
            else:
                major_version = Cluster.objects.filter(storageinstance__machine__ip=ip).first().major_version

            pkg = Package.get_latest_package(version=major_version, pkg_type=MediumEnum.MySQL)

            return {
                "db_type": DBActuatorTypeEnum.MySQL.value,
                "action": DBActuatorActionEnum.StandardizeMySQLInstance.value,
                "payload": {
                    "general": {
                        "runtime_account": {
                            **self.mysql_static_account(),
                            **self.mysql_admin_account(self.ticket_data),
                        },
                    },
                    "extend": {
                        "pkg": pkg.name,
                        "pkg_md5": pkg.md5,
                        "ip": ip,
                        "ports": self.cluster["ports"],
                        "mysql_version": major_version,
                        "super_account": self.mysql_drs_account(self.bk_cloud_id),
                        "dbha_account": self.mysql_dbha_account(self.bk_cloud_id),
                        "webconsolers_account": self.mysql_webconsole_account(self.bk_cloud_id),
                        "partition_yw_account": self.mysql_partition_yw_account(),
                    },
                },
            }

    def init_common_config(self, **kwargs):
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.InitCommonConfig.value,
            "payload": {
                "extend": {
                    "nginx_addrs": list_nginx_addrs(bk_cloud_id=self.bk_cloud_id),
                    "bk_cloud_id": self.bk_cloud_id,
                }
            },
        }
