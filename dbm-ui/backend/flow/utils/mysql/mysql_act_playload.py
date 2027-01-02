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
import json
import logging
import os
import uuid
from collections import defaultdict
from typing import List

from django.conf import settings
from django.utils.translation import gettext as _

from backend import env
from backend.configuration.constants import DBType
from backend.constants import IP_PORT_DIVIDER
from backend.core.consts import BK_PKG_INSTALL_PATH
from backend.core.encrypt.constants import AsymmetricCipherConfigType
from backend.core.encrypt.handlers import AsymmetricHandler
from backend.db_meta.api.db_module.version import get_layer_package_or_latest
from backend.db_meta.enums import AccessLayer, InstanceInnerRole, MachineType, TenDBClusterSpiderRole
from backend.db_meta.exceptions import DBMetaException
from backend.db_meta.models import Cluster, Machine, StorageInstanceTuple
from backend.db_package.models import Package
from backend.db_proxy.models import DBExtension
from backend.db_proxy.reverse_api.common.impl import list_nginx_addrs
from backend.db_services.mysql.sql_import.constants import BKREPO_DBCONSOLE_DUMPFILE_PATH, BKREPO_SQLFILE_PATH
from backend.flow.consts import (
    CHECKSUM_DB,
    ROLLBACK_DB_TAIL,
    STAGE_DB_HEADER,
    SYSTEM_DBS,
    TDBCTL_USER,
    CHECKSUM_TABlE_PREFIX,
    ConfigTypeEnum,
    DataSyncSource,
    DBActuatorActionEnum,
    DBActuatorTypeEnum,
    MediumEnum,
    MySQLBackupFileTagEnum,
    MySQLBackupTypeEnum,
    MysqlChangeMasterType,
    MysqlVersionToDBBackupForMap,
)
from backend.flow.engine.bamboo.scene.common.get_real_version import get_mysql_real_version, get_spider_real_version
from backend.flow.utils.base.bkrepo import get_bk_repo_url
from backend.flow.utils.base.payload_handler import PayloadHandler
from backend.flow.utils.mysql.act_payload.mysql.semantic_dump_schema import build_semantic_dump_schema_payload
from backend.flow.utils.mysql.mysql_bk_config import (
    get_mysql_config,
    get_mysql_version_and_charset,
    get_system_time_zone_in_bk_config,
)
from backend.flow.utils.mysql.proxy_act_payload import ProxyActPayload
from backend.flow.utils.tbinlogdumper.tbinlogdumper_act_payload import TBinlogDumperActPayload
from backend.ticket.constants import TicketType

logger = logging.getLogger("flow")


def _overlay_cluster_binlog_from_trans_data(cluster: dict, trans_data):
    """演练运行时查询结果写入 trans_data 后，前滚 payload 从此处回填。"""
    if not cluster or not trans_data or not isinstance(trans_data, dict):
        return
    for key in ("binlog_start_file", "binlog_start_pos", "binlog_files_list"):
        value = trans_data.get(key)
        if value not in (None, "", []):
            cluster[key] = value


class MysqlActPayload(PayloadHandler, ProxyActPayload, TBinlogDumperActPayload):
    """
    定义mysql不同执行类型，拼接不同的payload参数，对应不同的dict结构体。
    todo 后续要优化这块代码，因为类太大，建议按照场景拆分，然后继承，例如TBinlogDumperActPayload继承TBinlogDumper相关的方法
    todo 比如spider场景拆出来、公共部分的拆出来等
    """

    def get_sys_init_payload(self, **kwargs) -> dict:
        """
        拼接初始化机器的payload参数
        """
        return {
            "db_type": DBActuatorTypeEnum.Default.value,
            "action": DBActuatorActionEnum.Sysinit.value,
            "payload": {
                "user": self.account["os_mysql_user"],
                "pwd": self.account["os_mysql_pwd"],
                "nginx_addrs": list_nginx_addrs(bk_cloud_id=self.bk_cloud_id),
            },
        }

    def deal_with_upgrade_to_mysql57(self, cfg: dict) -> dict:
        del_keys = [
            "secure_auth",
            "innodb_additional_mem_pool_size",
            "innodb_create_use_gcs_real_format",
            "thread_concurrency",
            "storage_engine",
            "old_passwords",
            "innodb_file_io_threads",
        ]
        for key in del_keys:
            if key in cfg["mysqld"]:
                del cfg["mysqld"][key]

        # 需要rename key 的配置
        if "thread_cache" in cfg["mysqld"]:
            cfg["mysqld"]["thread_cache_size"] = cfg["mysqld"]["thread_cache"]
            del cfg["mysqld"]["thread_cache"]
        if "key_buffer" in cfg["mysqld"]:
            cfg["mysqld"]["key_buffer_size"] = cfg["mysqld"]["key_buffer"]
            del cfg["mysqld"]["key_buffer"]
        if "log_warnings" in cfg["mysqld"]:
            cfg["mysqld"]["log_error_verbosity"] = "1"
            del cfg["mysqld"]["log_warnings"]

        return cfg

    def deal_with_upgrade_to_mysql80(self, is_community: bool, cfg: dict) -> dict:
        """
        处理不同介质的之间的mysql配置
        """
        if "log_warnings" in cfg["mysqld"]:
            value = cfg["mysqld"]["log_warnings"]
            if value == "0":
                cfg["mysqld"]["log_error_verbosity"] = "1"
            elif value == "1":
                cfg["mysqld"]["log_error_verbosity"] = "2"
            else:
                cfg["mysqld"]["log_error_verbosity"] = "3"
            del cfg["mysqld"]["log_warnings"]
        # mysql8.0 无法识别这些参数
        for key in [
            "innodb_file_format",
            "query_cache_size",
            "query_cache_type",
            "show_compatibility_56",
            "query_response_time_stats",
            "userstat",
        ]:
            if key in cfg["mysqld"]:
                del cfg["mysqld"][key]
        if "thread_handling" in cfg["mysqld"]:
            val = cfg["mysqld"]["thread_handling"]
            # thread_handling = 2 是tmysql参数。社区版本和txsql 都不能识别
            if val == "1":
                cfg["mysqld"]["thread_handling"] = "no-threads"
            elif val == "2":
                cfg["mysqld"]["thread_handling"] = "one-thread-per-connection"
            elif val == "3":
                cfg["mysqld"]["thread_handling"] = "loaded-dynamically"

        # 这里应该是社区版本等非Tendb数据库的版本需要处理的参数
        # 介质管理暂未记录介质来源属性
        if is_community:
            for key in [
                "log_bin_compress",
                "relay_log_uncompress",
                "blob_compressed",
                "innodb_min_blob_compress_length",
                "innodb_table_drop_mode",
                "read_binlog_speed_limit",
                "datetime_precision_use_v1",
            ]:
                if key in cfg["mysqld"]:
                    loose_key = "loose_" + key
                    cfg["mysqld"][loose_key] = cfg["mysqld"][key]
                    del cfg["mysqld"][key]
        return cfg

    def deal_mysql_config(self, db_version: str, origin_configs: dict, init_configs: dict) -> dict:
        """
        处理不同介质的之间的mysql配置
        """
        cfg = copy.deepcopy(init_configs)
        cfg["mysqld"].update(origin_configs)
        if db_version >= "5.7.0":
            cfg = self.deal_with_upgrade_to_mysql57(cfg)
        is_community = False
        if db_version >= "8.0.0":
            # 这里应该是社区版本等非Tendb数据库的版本需要处理的参数
            # 介质管理暂未记录介质来源属性
            if db_version >= "8.0.30":
                is_community = True
            cfg = self.deal_with_upgrade_to_mysql80(is_community=is_community, cfg=cfg)

        return cfg

    def get_engine_from_mysql_config(self, mysql_configs: dict) -> str:
        for config in mysql_configs.values():
            if "default_storage_engine" in config["mysqld"]:
                return config["mysqld"]["default_storage_engine"]
            if "default-storage-engine" in config["mysqld"]:
                return config["mysqld"]["default-storage-engine"]
        return "innodb"

    def get_install_mysql_payload_with_module(self, **kwargs) -> dict:
        """
        集群部署专用：mysql 介质取模块存储层绑定的版本，其余同 get_install_mysql_payload
        """
        return self.get_install_mysql_payload(with_module=True, **kwargs)

    def get_install_mysql_payload(self, with_module: bool = False, **kwargs) -> dict:
        """
        拼接安装MySQL的payload参数, 分别兼容集群申请、集群实例重建、集群实例添加单据的获取方式
        由于集群实例重建或者添加单据是不知道 需要部署的版本号以及字符集，需要通过接口获取
        """
        logger.debug("cluster info ", self.cluster)
        init_mysql_config = {}
        engine = "innodb"
        if self.ticket_data.get("charset") and self.ticket_data.get("db_version"):
            # 如果单据传入有字符集和版本号，则以单据为主：
            charset, db_version = self.ticket_data.get("charset"), self.ticket_data.get("db_version")
        else:
            # 如果没有传入，则通过db_config获取
            charset, db_version = get_mysql_version_and_charset(
                bk_biz_id=self.ticket_data["bk_biz_id"],
                db_module_id=self.db_module_id,
                cluster_type=self.cluster_type,
            )

        # 获取操作系统所期望的时区配置
        expected_sys_time_zone = get_system_time_zone_in_bk_config(
            bk_biz_id=self.ticket_data["bk_biz_id"],
            db_module_id=self.db_module_id,
            cluster_type=self.cluster_type,
        )

        for cluster in self.ticket_data["clusters"]:
            init_mysql_config[cluster["mysql_port"]] = get_mysql_config(
                bk_biz_id=self.ticket_data["bk_biz_id"],
                db_module_id=self.db_module_id,
                cluster_type=self.cluster_type,
                immutable_domain=cluster["master"],
                db_version=db_version,
            )
        if with_module:
            mysql_pkg = get_layer_package_or_latest(
                self.db_module_id,
                AccessLayer.STORAGE,
                version=db_version,
                pkg_type=MediumEnum.MySQL,
                db_type=DBType.MySQL,
            )
        else:
            mysql_pkg = Package.get_latest_package(version=db_version, pkg_type=MediumEnum.MySQL)
        if self.cluster.get("pkg_id"):
            pkg_id = self.cluster["pkg_id"]
            if pkg_id > 0:
                mysql_pkg = Package.objects.get(id=pkg_id, pkg_type=MediumEnum.MySQL)
        version_no = get_mysql_real_version(mysql_pkg.name)
        install_mysql_ports = self.ticket_data.get("mysql_ports")
        mysql_config = {}
        if not isinstance(install_mysql_ports, list) or len(install_mysql_ports) == 0:
            logger.error(_("传入的安装mysql端口列表为空或者非法值，请联系系统管理员"))
            return {}
        # todo 指定实例的配置参数
        old_configs = self.cluster.get("old_instance_configs", {})
        logger.debug("source instance config:", old_configs)
        for port in install_mysql_ports:
            mysql_config[port] = copy.deepcopy(init_mysql_config[port])
            port_str = str(port)
            if port_str in old_configs.keys():
                mysql_config[port] = self.deal_mysql_config(
                    db_version=version_no, init_configs=mysql_config[port], origin_configs=old_configs[port_str]
                )
        logger.debug("install  config:", mysql_config)
        engine = self.get_engine_from_mysql_config(mysql_configs=mysql_config)
        logger.debug("engine is ", engine)
        drs_account, dbha_account = self.get_super_account()

        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.Deploy.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "pkg": mysql_pkg.name,
                    "pkg_md5": mysql_pkg.md5,
                    "mysql_version": version_no,
                    "charset": charset,
                    "engine": engine,
                    "inst_mem": 0,
                    "expected_sys_time_zone": expected_sys_time_zone,
                    "ports": self.ticket_data.get("mysql_ports", []),
                    "super_account": drs_account,
                    "dbha_account": dbha_account,
                    "webconsolers_account": self.get_webconsolers_account(),
                    "partition_yw_account": self.get_partition_yw_account(),
                    "mycnf_configs": copy.deepcopy(mysql_config),
                },
            },
        }

    def get_install_spider_payload_with_module(self, **kwargs) -> dict:
        """
        集群部署专用：spider 介质取模块接入层绑定的版本，其余同 get_install_spider_payload
        """
        return self.get_install_spider_payload(with_module=True, **kwargs)

    def get_install_spider_payload(self, with_module: bool = False, **kwargs):
        """
        拼接spider节点安装的payload
        """

        spider_charset = self.ticket_data["spider_charset"]
        spider_version = self.ticket_data["spider_version"]

        # 获取操作系统所期望的时区配置
        expected_sys_time_zone = get_system_time_zone_in_bk_config(
            bk_biz_id=self.ticket_data["bk_biz_id"],
            db_module_id=self.db_module_id,
            cluster_type=self.cluster_type,
        )

        # 如果指定安装包
        if self.cluster.get("pkg_id"):
            pkg_id = self.cluster["pkg_id"]
            spider_pkg = Package.objects.get(id=pkg_id, pkg_type=MediumEnum.Spider)
        elif with_module:
            spider_pkg = get_layer_package_or_latest(
                self.db_module_id,
                AccessLayer.PROXY,
                version=spider_version,
                pkg_type=MediumEnum.Spider,
                db_type=DBType.MySQL,
            )
        else:
            spider_pkg = Package.get_latest_package(version=spider_version, pkg_type=MediumEnum.Spider)
        version_no = get_spider_real_version(spider_pkg.name)

        install_spider_ports = self.ticket_data.get("spider_ports")
        spider_config = {}
        spider_auto_incr_mode_map = {}
        if not isinstance(install_spider_ports, list) or len(install_spider_ports) == 0:
            raise Exception(_("传入的安装spider端口列表为空或者非法值，请联系系统管理员"))

        for port in install_spider_ports:
            spider_config[port] = copy.deepcopy(
                get_mysql_config(
                    bk_biz_id=self.ticket_data["bk_biz_id"],
                    db_module_id=self.db_module_id,
                    cluster_type=self.cluster_type,
                    immutable_domain=self.cluster["immutable_domain"],
                    db_version=spider_version,
                    conf_type=ConfigTypeEnum.ProxyConf,
                )
            )
            spider_auto_incr_mode_map[port] = self.cluster["auto_incr_value"]

            # 如果有传入需要克隆的参数，则变更
            # 上层传入的 spider_copy_config 端口 key 类型不固定（可能为 int 或 string），这里需做双重兼容
            if self.cluster.get("spider_copy_config"):
                spider_copy_config = self.cluster["spider_copy_config"]
                copy_config = spider_copy_config.get(port) or spider_copy_config.get(str(port))
                if copy_config:
                    spider_config[port]["mysqld"].update(copy_config)

        drs_account, dbha_account = self.get_super_account()

        return {
            "db_type": DBActuatorTypeEnum.Spider.value,
            "action": DBActuatorActionEnum.Deploy.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "pkg": spider_pkg.name,
                    "pkg_md5": spider_pkg.md5,
                    "mysql_version": version_no,
                    "charset": spider_charset,
                    "inst_mem": 0,
                    "expected_sys_time_zone": expected_sys_time_zone,
                    "ports": self.ticket_data["spider_ports"],
                    "super_account": drs_account,
                    "dbha_account": dbha_account,
                    "webconsolers_account": self.get_webconsolers_account(),
                    "partition_yw_account": self.get_partition_yw_account(),
                    "mycnf_configs": copy.deepcopy(spider_config),
                    "spider_auto_incr_mode_map": spider_auto_incr_mode_map,
                },
            },
        }

    def get_install_slave_spider_payload(self, **kwargs):
        """
        拼接spider_slave 安装时需要的参数
        """
        content = self.get_install_spider_payload(**kwargs)
        # 允许 spider 本地 mysqld 可写
        # 保留 spider 不能写 remote
        slave_config = {"spider_read_only_mode": "1"}
        # 拼装spider_slave需要的只读参数
        for key in content["payload"]["extend"]["mycnf_configs"]:
            content["payload"]["extend"]["mycnf_configs"][key]["mysqld"].update(slave_config)
        return content

    def get_append_deploy_ctl_payload(self, **kwargs):
        """
        拼接spider-ctl节点添加单实例的payload
        """
        ctl_charset = self.cluster["ctl_charset"]

        ctl_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.tdbCtl)
        version_no = get_mysql_real_version(ctl_pkg.name)

        drs_account, dbha_account = self.get_super_account()
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.AppendDeploy.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "pkg": ctl_pkg.name,
                    "pkg_md5": ctl_pkg.md5,
                    "mysql_version": version_no,
                    "charset": ctl_charset,
                    "inst_mem": 0,
                    "ports": [self.cluster["ctl_port"]],
                    "super_account": drs_account,
                    "dbha_account": dbha_account,
                    "webconsolers_account": self.get_webconsolers_account(),
                    "partition_yw_account": self.get_partition_yw_account(),
                    "mycnf_configs": {
                        self.cluster["ctl_port"]: get_mysql_config(
                            bk_biz_id=self.ticket_data["bk_biz_id"],
                            db_module_id=self.db_module_id,
                            cluster_type=self.cluster_type,
                            immutable_domain=self.cluster["immutable_domain"],
                            db_version="Tdbctl",
                        )
                    },
                },
            },
        }

    def get_import_schema_to_tdbctl_payload(self, **kwargs):
        extend = {
            "host": kwargs["ip"],
            "port": self.cluster["ctl_port"],
            "backend_host": self.cluster["shard_0_host"],
            "backend_port": self.cluster["shard_0_port"],
            "spider_port": self.cluster["spider_port"],
            "use_mydumper": self.cluster["use_mydumper"],
            "stream": self.cluster["stream"],
            "drop_before": self.cluster["drop_before"],
            "threads": self.cluster["threads"],
            "tdbctl_user": self.cluster["tdbctl_user"],
            "tdbctl_pass": self.cluster["tdbctl_pass"],
        }
        if self.cluster.get("is_spider_layer_disaster_recover"):
            extend["is_spider_layer_disaster_recover"] = True
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.ImportSchemaToTdbctl.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": extend,
            },
        }

    def get_check_schema_payload(self, **kwargs):
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.CheckTdbctlWithSpiderSchema.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["ctl_port"],
                    "spider_port": self.cluster["spider_port"],
                },
            },
        }

    def get_check_router_payload(self, **kwargs):
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.CheckTdbctlWithSpiderRouter.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["ctl_port"],
                },
            },
        }

    def get_install_spider_ctl_payload(self, **kwargs):
        """
        拼接spider-ctl节点安装的payload, ctl是单机单实例, 所以代码兼容多实例传入
        """
        ctl_charset = self.ticket_data["ctl_charset"]

        # 获取操作系统所期望的时区配置
        expected_sys_time_zone = get_system_time_zone_in_bk_config(
            bk_biz_id=self.ticket_data["bk_biz_id"],
            db_module_id=self.db_module_id,
            cluster_type=self.cluster_type,
        )

        ctl_pkg = Package.get_latest_package(version=MediumEnum.Latest, pkg_type=MediumEnum.tdbCtl)
        version_no = get_mysql_real_version(ctl_pkg.name)

        drs_account, dbha_account = self.get_super_account()
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.Deploy.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "pkg": ctl_pkg.name,
                    "pkg_md5": ctl_pkg.md5,
                    "mysql_version": version_no,
                    "charset": ctl_charset,
                    "inst_mem": 0,
                    "expected_sys_time_zone": expected_sys_time_zone,
                    "ports": [self.ticket_data["ctl_port"]],
                    "super_account": drs_account,
                    "dbha_account": dbha_account,
                    "webconsolers_account": self.get_webconsolers_account(),
                    "partition_yw_account": self.get_partition_yw_account(),
                    "mycnf_configs": {
                        self.ticket_data["ctl_port"]: get_mysql_config(
                            bk_biz_id=self.ticket_data["bk_biz_id"],
                            db_module_id=self.db_module_id,
                            cluster_type=self.cluster_type,
                            immutable_domain=self.cluster["immutable_domain"],
                            db_version="Tdbctl",
                        )
                    },
                },
            },
        }

    def get_grant_mysql_repl_user_payload(self, **kwargs) -> dict:
        """
        拼接创建repl账号的payload参数(在master节点执行)
        """
        repl_host = (
            kwargs["trans_data"].get("new_slave_ip", self.cluster["new_slave_ip"])
            if kwargs.get("trans_data")
            else self.cluster["new_slave_ip"]
        )

        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.GrantRepl.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["mysql_port"],
                    "repl_hosts": [repl_host],
                },
            },
        }

    def get_grant_repl_for_migrate_cluster(self, **kwargs) -> dict:
        """
        拼接创建repl账号的payload参数(在master节点执行)
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.GrantRepl.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["mysql_port"],
                    "repl_hosts": [self.cluster["new_master_ip"]],
                },
            },
        }

    def get_change_slave_config_payload(self, **kwargs) -> dict:
        """
        拼接修改mysql slave 参数的payload参数
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.Deploy.value,
            "payload": {
                "extend": {
                    "tgt_instance": {
                        "host": self.cluster,
                        "port": 3306,
                        "user": "test",
                        "pwd": "test",
                        "socket": "/data1/mysqldata/3306/mysql.sock",
                        "charset": "",
                        "options": "",
                    }
                }
            },
        }

    def get_find_local_backup_payload(self, **kwargs) -> dict:
        """
        拼接获取本地备份文件的参数
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.GetBackupFile.value,
            "payload": {
                # "general":None,
                "extend": {
                    "backup_dirs": ["/data/dbbak", "/data1/dbbak"],
                    "tgt_instance": {"host": kwargs["ip"], "port": self.cluster["master_port"]},
                    "file_server": False,
                }
            },
        }

    def get_change_master_payload(self, **kwargs) -> dict:
        """
        拼接同步主从的payload参数(在slave节点执行), 获取master的位点信息的场景通过上下文获取
        todo mysql_port获取方案对于同已存储对内，因为同集群内的实例端口都一致,兼容旧的方式，后续考虑去取
        """
        default_port = self.cluster.get("mysql_port", 0)
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.ChangeMaster.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster.get("slave_port", default_port),
                    "master_host": kwargs["trans_data"].get("new_master_ip", self.cluster["new_master_ip"]),
                    "master_port": self.cluster.get("master_port", default_port),
                    "is_gtid": False,
                    "max_tolerate_delay": 0,
                    "force": self.ticket_data.get("change_master_force", False),
                    "bin_file": kwargs["trans_data"]["master_ip_sync_info"]["bin_file"],
                    "bin_position": kwargs["trans_data"]["master_ip_sync_info"]["bin_position"],
                },
            },
        }

    def get_change_master_payload_for_migrate_cluster(self, **kwargs) -> dict:
        """
        拼接同步主从的payload参数(在slave节点执行)
        """
        change_master_info = kwargs["trans_data"]["change_master_info"]
        payload = {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.ChangeMaster.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["mysql_port"],
                    "master_host": self.cluster["master_ip"],
                    "master_port": self.cluster["mysql_port"],
                    "is_gtid": False,
                    "max_tolerate_delay": 0,
                    "force": False,
                    "bin_file": change_master_info["master_log_file"],
                    "bin_position": change_master_info["master_log_pos"],
                    # 备份有 gtid 且主从都开启 gtid 时，dbactuator 优先用 gtid_purged + auto_position
                    "executed_gtid_set": change_master_info.get("executed_gtid_set", ""),
                },
            },
        }
        return payload

    def get_uninstall_mysql_payload(self, **kwargs) -> dict:
        """
        卸载mysql进程的payload参数
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.UnInstall.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "force": self.ticket_data["force"],
                    "ports": [self.cluster["backend_port"]],
                },
            },
        }

    def get_uninstall_spider_payload(self, **kwargs) -> dict:
        """
        卸载spider进程的payload参数
        """
        return {
            "db_type": DBActuatorTypeEnum.Spider.value,
            "action": DBActuatorActionEnum.UnInstall.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "force": self.ticket_data["force"],
                    "ports": [self.cluster["spider_port"]],
                },
            },
        }

    def get_uninstall_spider_ctl_payload(self, **kwargs) -> dict:
        """
        卸载spider-ctl进程的payload参数
        """
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.UnInstall.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "force": self.ticket_data["force"],
                    "ports": [self.cluster["spider_ctl_port"]],
                },
            },
        }

    def get_import_sqlfile_payload(self, **kwargs) -> dict:
        """
        return import sqlfile payload
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.ImportSQLFile.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "ports": [self.cluster["port"]],
                    "file_path": self.ticket_data["sql_path"],
                    "file_path_suffix": self.ticket_data["file_path_suffix"],
                    "file_base_dir": self.ticket_data["file_base_dir"],
                    "charset": self.ticket_data["charset"],
                    "execute_objects": self.ticket_data["execute_objects"],
                },
            },
        }

    def get_check_ddl_blocking_payload(self, **kwargs) -> dict:
        """
        return import sqlfile payload
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.CheckPlsExecSQLFile.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "ports": [self.cluster["port"]],
                    "file_path": self.ticket_data["sql_path"],
                    "file_path_suffix": self.ticket_data["file_path_suffix"],
                    "file_base_dir": self.ticket_data["file_base_dir"],
                    "charset": self.ticket_data["charset"],
                    "mnt_spider_instance": self.cluster.get("mnt_spider_instance", {}),
                    "execute_objects": self.ticket_data["execute_objects"],
                },
            },
        }

    def get_tendbcluster_online_ddl_payload(self, **kwargs) -> dict:
        """
        return import sqlfile payload
        """
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.DoOnlineDDL.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "ports": [self.cluster["port"]],
                    "file_path": self.ticket_data["sql_path"],
                    "file_path_suffix": self.ticket_data["file_path_suffix"],
                    "file_base_dir": self.ticket_data["file_base_dir"],
                    "charset": self.ticket_data["charset"],
                    "execute_objects": self.ticket_data["execute_objects"],
                    "bill_id": self.ticket_data.get("uid", 0),
                    "engine": self.cluster["engine"],
                },
            },
        }

    def get_clone_client_grant_payload(self, **kwargs):
        """
        克隆客户端的MySQL权限
        """
        if self.cluster.get("is_drop", False):
            # 代表是proxy替换，会清理proxy权限，则template_client_host为origin_proxy_ip
            template_client_host = self.cluster["origin_proxy_ip"]
        else:
            # 代表是proxy添加，不清理旧proxy权限， 则template_client_host为template_proxy_ip
            template_client_host = self.cluster["template_proxy_ip"]
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.CloneClientGrant.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["mysql_port"],
                    "template_client_host": template_client_host,
                    "target_client_host": self.cluster["target_proxy_ip"],
                    "is_drop": self.cluster.get("is_drop", False),
                    "origin_client_host": self.cluster.get("origin_proxy_ip", "1.1.1.1"),
                },
            },
        }

    def get_semantic_check_payload(self, **kwargs):
        """
        运行SQL语义检查
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.SemanticCheck.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["semantic_port"],
                    "schemafile": f"{BK_PKG_INSTALL_PATH}/{self.cluster['semantic_dump_schema_file_name']}",
                    "execute_objects": self.ticket_data["execute_objects"],
                    "remote_host": self.cluster["backend_ip"],
                    "remote_port": self.cluster["backend_port"],
                },
            },
        }

    def get_semantic_dump_schema_payload(self, **kwargs):
        """
        获取SQL语义测试时库表备份文件
        """
        return build_semantic_dump_schema_payload(
            bk_cloud_id=self.bk_cloud_id,
            ticket_data=self.ticket_data,
            cluster=self.cluster,
            ip=kwargs["ip"],
            runtime_account=self.account,
        )

    def get_dts_export_schema_payload(self, **kwargs) -> dict:
        """
        获取 dts 导出表结构的 payload

        复用 semantic-dumpschema 动作，for_dts_export=True 使产物只含纯 CREATE TABLE
        （无 DROP/routine/event），special_tbls 按库精确过滤表，Go 侧直传 bkrepo。
        """
        bk_cloud_id = self.bk_cloud_id
        db_cloud_token = AsymmetricHandler.encrypt(
            name=AsymmetricCipherConfigType.PROXYPASS.value, content=f"{bk_cloud_id}_dbactuator_token"
        )
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.SemanticDumpSchema.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "bk_cloud_id": bk_cloud_id,
                    "db_cloud_token": db_cloud_token,
                    "host": kwargs["ip"],
                    "port": self.cluster["port"],
                    "charset": self.cluster["charset"],
                    "dump_all": False,
                    # parse_need_dump_dbs 与源端现存库取交集，保证 special_tbls 的库都在 dump 范围内
                    "parse_need_dump_dbs": self.cluster["dump_dbs"],
                    "parse_create_dbs": [],
                    "execute_objects": [],
                    "just_dump_special_tbls": True,
                    "special_tbls": self.cluster["special_tbls"],
                    "for_dts_export": True,
                    "backup_file_name": self.cluster["backup_file_name"],
                    # cleanHistorySchemaFile 按 *{suffix}.sql* 清理 3 天前历史文件，
                    # suffix 取去掉 .sql 的文件名，精确匹配本流程产物且不误删其他文件
                    "backup_file_name_suffix": self.cluster["backup_file_name"].removesuffix(".sql"),
                    "backup_dir": BK_PKG_INSTALL_PATH,
                    "fileserver": {
                        "url": get_bk_repo_url(bk_cloud_id),
                        "bucket": settings.BKREPO_BUCKET,
                        "username": settings.BKREPO_USERNAME,
                        "password": settings.BKREPO_PASSWORD,
                        "project": settings.BKREPO_PROJECT,
                        "upload_path": self.cluster["upload_path"],
                    },
                },
            },
        }

    @staticmethod
    def get_clear_machine_crontab(**kwargs):
        """
        crontab 清理的payload
        """
        return {
            "db_type": DBActuatorTypeEnum.Default.value,
            "action": DBActuatorActionEnum.ClearCrontab.value,
            "payload": {},
        }

    def get_clean_mysql_payload(self, **kwargs):
        payload = {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.CleanMysql.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "stop_slave": self.cluster["stop_slave"],
                    "reset_slave": self.cluster["reset_slave"],
                    "restart": self.cluster["restart"],
                    "force": self.cluster["force"],
                    "drop_database": self.cluster["drop_database"],
                    "tgt_instance": {"host": self.cluster["new_slave_ip"], "port": self.cluster["new_slave_port"]},
                },
            },
        }
        return payload

    def get_set_backend_toward_slave_payload(self, **kwargs):
        """
        切换主从act的调用参数，act 逻辑包括：克隆权限、切换角色、设置proxy配置
        下发到slave（新的master机器）执行
        """
        cluster = Cluster.objects.get(id=self.cluster["id"])
        proxys = cluster.proxyinstance_set.all()
        proxy_instances = []
        for proxy in proxys:
            proxy_instances.append({"host": proxy.machine.ip, "port": proxy.port})

        slave_instances = []
        for slave_ip in self.cluster["other_slave_info"]:
            slave_instances.append({"host": slave_ip, "port": self.cluster["mysql_port"]})

        # 拼接切换时需要的临时切换账号，如果是主故障类型切换传空。
        switch_user = {
            "user": self.ticket_data.get("switch_account", None),
            "pwd": self.ticket_data.get("switch_pwd", None),
        }
        mysql_count = self.account
        proxy_count = self.proxy_account

        data = {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.SetBackendTowardSlave.value,
            "payload": {
                "general": {"runtime_account": {**mysql_count, **proxy_count}},
                "extend": {
                    "host": kwargs["ip"],
                    "slave_delay_check": self.ticket_data.get("is_check_delay", True),
                    "is_dead_master": self.ticket_data["is_dead_master"],
                    "grant_repl": self.ticket_data["grant_repl"],
                    "locked_switch": self.ticket_data["locked_switch"],
                    "cluster": {
                        "proxy_instances": proxy_instances,
                        "master_instance": {
                            "host": self.cluster["old_master_ip"],
                            "port": self.cluster["mysql_port"],
                            "switch_account": switch_user,
                        },
                        "alt_slave_instance": {
                            "host": self.cluster["new_master_ip"],
                            "port": self.cluster["mysql_port"],
                        },
                        "slave_instance": slave_instances,
                    },
                },
            },
        }

        if self.cluster.get("new_slave_ip"):
            # 如果cluster结构体参数有 new_slave_ip, 代表是做成对切换，new_slave_ip代表新slave机器
            data["payload"]["extend"]["cluster"]["alt_slave_instance"]["slave"] = {
                "host": self.cluster["new_slave_ip"],
                "port": self.cluster["mysql_port"],
                "switch_account": switch_user,
            }

        return data

    def get_rollback_data_restore_payload(self, **kwargs):
        """
        MYSQL 定点回档恢复备份介质
        """
        logger.info(self.cluster["backupinfo"])
        init_command = self.cluster.get("init_command", "")
        enable_binlog = self.cluster.get("enable_binlog", False)
        index_file = os.path.basename(self.cluster["backupinfo"]["index"]["file_name"])
        payload = {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.RestoreSlave.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "skip_after_load": self.cluster.get("skip_after_load", False),
                    "work_dir": self.cluster["file_target_path"],
                    "backup_dir": self.cluster["file_target_path"],
                    "backup_files": {
                        "index": [index_file],
                    },
                    "tgt_instance": {
                        "host": kwargs["ip"],
                        "port": self.cluster["rollback_port"],
                        "user": self.account["admin_user"],
                        "pwd": self.account["admin_pwd"],
                        "socket": None,
                        "charset": self.cluster["charset"],
                        "options": "",
                    },
                    "restore_opts": {
                        "databases": self.cluster["databases"],
                        "tables": self.cluster["tables"],
                        "ignore_databases": self.cluster["databases_ignore"],
                        "ignore_tables": self.cluster["tables_ignore"],
                        "recover_binlog": self.cluster["recover_binlog"],
                        "enable_binlog": enable_binlog,
                        "init_command": init_command,
                    },
                    "src_instance": {"host": "", "port": 0},
                    "change_master": self.cluster["change_master"],
                    "work_id": "",
                },
            },
        }
        return payload

    @staticmethod
    def format_shard_db_patterns(patterns: list, shard_id: int | None) -> list[str]:
        """按分片号拼接库匹配模式（如 db -> db_0），过滤空串；非分片场景保持原样。"""
        cleaned = [ele for ele in (patterns or []) if str(ele or "").strip()]
        if shard_id is None:
            return cleaned
        return [ele if ele.endswith("%") or ele == "*" else "{}_{}".format(ele, shard_id) for ele in cleaned]

    def sync_to_spider_checksum_payload(self, **kwargs) -> dict:
        """构造 SYNC_TO_SPIDER_CHECKSUM（DtsMode）下发给 db-actuator 的 checksum payload。"""
        shard_id = self.cluster.get("shard_id") if self.cluster else None
        if shard_id is None:
            shard_id = self.ticket_data.get("shard_id")
        db_patterns = self.format_shard_db_patterns(self.ticket_data.get("db_patterns", []), shard_id)
        ignore_dbs = self.format_shard_db_patterns(self.ticket_data.get("ignore_dbs", []), shard_id)
        cluster_id = self.ticket_data.get("cluster_id") or self.ticket_data["source_cluster_id"]
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.ChecksumGo.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "bk_biz_id": self.ticket_data["bk_biz_id"],
                    "cluster_id": cluster_id,
                    "immute_domain": self.ticket_data["immute_domain"],
                    "master_ip": self.cluster["source_ip"],
                    "master_port": self.cluster["source_port"],
                    "inner_role": self.cluster["source_inner_role"],
                    # DtsMode 下 dbactuator/mysql-table-checksum 不连接也不读取 slaves
                    "slaves": [],
                    "db_patterns": db_patterns,
                    "ignore_dbs": ignore_dbs,
                    "table_patterns": self.ticket_data["table_patterns"],
                    "ignore_tables": self.ticket_data["ignore_tables"],
                    "runtime_hour": self.ticket_data["runtime_hour"],
                    "replicate_table": f"{CHECKSUM_DB}.{self.ticket_data['repl_table']}",
                    "system_dbs": SYSTEM_DBS,
                    "stage_db_header": STAGE_DB_HEADER,
                    "rollback_db_tail": ROLLBACK_DB_TAIL,
                    "dts_mode": True,
                },
            },
        }

    def get_checksum_payload(self, **kwargs) -> dict:
        """
        数据校验
        """
        checksum_serial = self.ticket_data.get("checksum_serial", "checksum-go")

        db_patterns = []
        ignore_dbs = []
        ticket_type = getattr(self.ticket_data["ticket_type"], "value", self.ticket_data["ticket_type"])
        if ticket_type == TicketType.TENDBCLUSTER_CHECKSUM.value:
            shard_id = self.ticket_data["shard_id"]
            db_patterns = self.format_shard_db_patterns(self.ticket_data["db_patterns"], shard_id)
            ignore_dbs = self.format_shard_db_patterns(self.ticket_data["ignore_dbs"], shard_id)
        elif ticket_type in (TicketType.MYSQL_CHECKSUM.value, TicketType.MYSQL_DTS_CHECKSUM.value):
            # MYSQL_DTS_CHECKSUM 与普通 checksum 共用 flow：infos[] 已摊到 ticket_data
            db_patterns = self.ticket_data["db_patterns"]
            ignore_dbs = self.ticket_data["ignore_dbs"]

        res = {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "bk_biz_id": self.ticket_data["bk_biz_id"],
                    "cluster_id": self.ticket_data["cluster_id"],
                    "immute_domain": self.ticket_data["immute_domain"],
                    "master_ip": self.ticket_data["master"]["ip"],
                    "master_port": self.ticket_data["master"]["port"],
                    "inner_role": self.ticket_data["master"]["instance_inner_role"],
                    "slaves": self.ticket_data.get("slaves", []),
                    "db_patterns": db_patterns,
                    "ignore_dbs": ignore_dbs,
                    "table_patterns": self.ticket_data["table_patterns"],
                    "ignore_tables": self.ticket_data["ignore_tables"],
                    "runtime_hour": self.ticket_data["runtime_hour"],
                    "system_dbs": SYSTEM_DBS,
                    "stage_db_header": STAGE_DB_HEADER,
                    "rollback_db_tail": ROLLBACK_DB_TAIL,
                    # DTS 跨集群校验：目标无复制线程，actuator 跳过 SHOW SLAVE STATUS
                    "dts_mode": bool(self.ticket_data.get("dts_mode")),
                    "dts_master_addr": self.ticket_data.get("dts_master_addr", ""),
                },
            },
        }

        if checksum_serial == "checksum-go":
            res["action"] = DBActuatorActionEnum.ChecksumGo.value
            res["payload"]["extend"][
                "replicate_table"
            ] = f"{CHECKSUM_DB}.{CHECKSUM_TABlE_PREFIX}{self.ticket_data['uid']}"
        else:
            res["action"] = DBActuatorActionEnum.ChecksumRs.value
            res["payload"]["extend"]["workspace_db"] = CHECKSUM_DB

        return res

    def get_dts_cutover_payload(self, **kwargs) -> dict:
        """MySQL DTS 安全切换：在 dts-master 上执行 mysql dts-cutover。

        extend 载荷放在 kwargs['cluster']['dts_cutover']（由 cutover 子流程组装）。
        """
        extend = (self.cluster or {}).get("dts_cutover") or {}
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.DtsCutover.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": extend,
            },
        }

    def get_spider_dts_cutover_payload(self, **kwargs) -> dict:
        """TenDBCluster DTS 安全切换：在 dts-master 上执行 spider dts-cutover。

        extend 载荷放在 kwargs['cluster']['spider_dts_cutover']（由 spider/dts cutover_helper 组装）。
        """
        extend = (self.cluster or {}).get("spider_dts_cutover") or {}
        return {
            "db_type": DBActuatorTypeEnum.Spider.value,
            "action": DBActuatorActionEnum.DtsCutover.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": extend,
            },
        }

    def get_partition_payload(self, **kwargs) -> dict:
        """
        表分区
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.Partition.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "ip": self.cluster["ip"],
                    "file_path": os.path.join(BK_PKG_INSTALL_PATH, "partition", self.cluster["file_path"]),
                },
            },
        }

    def get_partition_cron_payload(self, **kwargs) -> dict:
        """
        表分区
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.Partition.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "ip": self.ticket_data["ip"],
                    "file_path": os.path.join(BK_PKG_INSTALL_PATH, "partition", self.ticket_data["file_name"]),
                },
            },
        }

    def get_pt_table_sync_payload(self, **kwargs) -> dict:
        """
        获取数据修复的payload
        """
        # 判断单据触发来源
        if self.ticket_data["trigger_type"] == DataSyncSource.ROUTINE.value:
            is_routine_trigger = True
        else:
            is_routine_trigger = False

        data = {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.PtTableSync.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": self.cluster["slave_ip"],
                    "port": int(self.cluster["slave_port"]),
                    "master_host": self.cluster["master_ip"],
                    "master_port": int(self.cluster["master_port"]),
                    "is_sync_non_innodb": self.cluster.get("is_sync_non_innodb", False),
                    "sync_user": self.cluster["sync_user"],
                    "sync_pass": self.cluster["sync_pass"],
                    "check_sum_table": self.cluster["check_sum_table"],
                    "is_routine_trigger": is_routine_trigger,
                },
            },
        }
        if is_routine_trigger:
            data["payload"]["extend"]["start_time"] = self.ticket_data["start_time"]
            data["payload"]["extend"]["end_time"] = self.ticket_data["end_time"]

        return data

    def get_mysql_flashback_payload(self, **kwargs) -> dict:
        """
        mysql flashback
        """
        databases = self.cluster["databases"]
        tables = self.cluster["tables"]

        return self.__flashback_payload(databases, tables, **kwargs)

    def get_spider_flashback_payload(self, **kwargs) -> dict:
        """
        tendbcluster flashback
        """
        shard_id = self.cluster["shard_id"]
        tables = self.cluster["tables"]
        databases = []
        for db in self.cluster["databases"]:
            if db == "*":
                databases.append("*")
            else:
                databases.append("{}_{}".format(db, shard_id))
        return self.__flashback_payload(databases, tables, **kwargs)

    def __flashback_payload(self, databases: List, tables: List, **kwargs) -> dict:
        payload = {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.GoFlashBackBinlog.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "tgt_instance": {
                        "host": kwargs["ip"],
                        "port": self.cluster["master_port"],
                        "user": self.account["admin_user"],
                        "pwd": self.account["admin_pwd"],
                        "socket": None,
                        "charset": None,
                        "options": "",
                    },
                    "recover_opt": {
                        "databases": databases,
                        "databases_ignore": [],
                        "tables": tables,
                        "tables_ignore": [],
                    },
                    # 原始binlog目录，默认为实例binlog目录
                    "binlog_dir": "",
                    # binlog列表，默认从本地查找符合时间范围的binlog
                    "binlog_files": None,
                    "work_dir": self.cluster["work_dir"],
                    # 闪回的目标时间点，对应 recover-binlog 的 start_time, 精确到秒
                    "target_time": self.cluster["start_time"],
                    "stop_time": self.cluster["end_time"],
                },
            },
        }
        # 如果指定了行级别的回档,需添加4个参数,使用GoFlashBackBinlog工具回档
        rows_filter = self.cluster.get("rows_filter", "").strip()
        if rows_filter != "":
            payload["action"] = DBActuatorActionEnum.GoFlashBackBinlog.value
            payload["payload"]["extend"]["recover_opt"]["rows_filter"] = rows_filter
            payload["payload"]["extend"]["recover_opt"]["conv_rows_update_to_write"] = self.cluster.get(
                "conv_rows_update_to_write", False
            )
            payload["payload"]["extend"]["recover_opt"]["direct_write_back"] = self.cluster.get(
                "direct_write_back", True
            )
        else:
            payload["payload"]["extend"]["recover_opt"]["filter_delete_rows_only"] = self.cluster.get(
                "filter_delete_rows_only", False
            )
            payload["payload"]["extend"]["recover_opt"]["direct_write_back"] = True
        return payload

    def get_mysql_edit_config_payload(self, **kwargs) -> dict:
        """
        mysql 配置修改
        """
        # -1 不重启 1 重启 2 由参数决定
        # 如果参数设置了重启、要指定哪些ip可以重启，否则认为不可重启
        if kwargs["ip"] in self.cluster["restart_ips"] and self.cluster["restart"] in (1, 2):
            restart = self.cluster["restart"]
        else:
            restart = -1
        payload = {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.MysqlEditConfig.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "items": self.cluster["items"],
                    # -1 不持久化 1 持久化 2 仅持久化但不修改运行时
                    "persistent": self.cluster["persistent"],
                    "restart": restart,
                    # "restart_ips": self.cluster["restart_ips"],
                    "tgt_instance": {
                        "host": kwargs["ip"],
                        "port": self.cluster["master_port"],
                        "user": self.account["admin_user"],
                        "pwd": self.account["admin_pwd"],
                        "socket": None,
                        "charset": "",
                        "options": "",
                    },
                },
            },
        }
        return payload

    def get_clear_surrounding_config_payload(self, **kwargs) -> dict:
        """
        拼接获取集群维度清理周边配置的payload，如例行校验、例行备份、rotate_binlog等
        clear_ports 是代表这次需要清理实例端口, 通过单据的cluster信息捕捉
        兼容单节点集群和主从集群的场景
        增加对DBHA v2的兼容：处理DBHA探针的配置

        入参:
          kwargs["ip"]: 目标机器 IP，用于反查 machine_type 决定 clear_ports
          kwargs["dbha_admin_endpoints"] (可选): DBHA v2 admin endpoints 字符串（多个用 ; 分隔）。
              未显式传入时，回落到 DBExtension.get_dbha_v2_admin_endpoints() 从 DB 实时拉取；
              拉取失败仅记录 warning 日志，不阻塞主流程（此时下发空串给 actuator）。

        返回:
          dict payload，其中 extend.dbha_admin_endpoints 供 actuator 侧清理 DBHA 探针配置使用。

        边界:
          - machine_type 不支持时抛异常
          - DBExtension 查询异常时降级为空串，避免阻塞清理主流程
        """
        ports = []
        machine = Machine.objects.get(ip=kwargs["ip"])
        if machine.machine_type == MachineType.PROXY.value:
            ports = (
                self.cluster["proxy_port"]
                if isinstance(self.cluster["proxy_port"], list)
                else [self.cluster["proxy_port"]]
            )
        elif machine.machine_type in (MachineType.BACKEND.value, MachineType.SINGLE.value):
            ports = (
                self.cluster["backend_port"]
                if isinstance(self.cluster["backend_port"], list)
                else [self.cluster["backend_port"]]
            )
        elif machine.machine_type == MachineType.REMOTE.value:
            ports = (
                self.cluster["remote_port"]
                if isinstance(self.cluster["remote_port"], list)
                else [self.cluster["remote_port"]]
            )
        elif machine.machine_type == MachineType.SPIDER.value:
            ports = (
                self.cluster["spider_port"]
                if isinstance(self.cluster["spider_port"], list)
                else [self.cluster["spider_port"]]
            )
        else:
            raise Exception(f"not support machine_type:{machine.machine_type}")

        # DBHA v2 admin endpoints: 优先使用调用方显式传入的值（便于测试/覆盖）；
        # 未传入时回落到 DBExtension 从 DB 实时拉取；异常不阻塞主流程，降级为空串。
        try:
            dbha_admin_endpoints = DBExtension.get_dbha_v2_admin_endpoints()
        except Exception as err:
            logger.warning(f"get_dbha_v2_admin_endpoints failed, fallback to empty: {err}")
            dbha_admin_endpoints = ""

        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.MysqlClearSurroundingConfig.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "clear_ports": ports,
                    "machine_type": machine.machine_type,
                    "clear_dbha_probe_config": env.ENABLE_DBHA_V2,
                    "dbha_admin_endpoints": dbha_admin_endpoints,
                },
            },
        }

    def get_grant_repl_for_ctl_payload(self, **kwargs) -> dict:
        """
        针对spider中控集群部署场景(一主多从，基于GTID)
        拼接创建repl账号的payload参数(在master节点执行)
        兼容资源池获取IP、手输IP的两类场景
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.GrantRepl.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["mysql_port"],
                    "repl_hosts": self.cluster["slaves"],
                },
            },
        }

    def get_change_master_for_gitd_payload(self, **kwargs) -> dict:
        """
        拼接同步主从的payload参数(在slave节点执行)。基于GTID场景
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.ChangeMaster.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["mysql_port"],
                    "master_host": self.cluster["master_ip"],
                    "master_port": self.cluster["mysql_port"],
                    "is_gtid": True,
                    "max_tolerate_delay": 0,
                    "force": self.ticket_data.get("change_master_force", False),
                    "bin_file": "test.log",
                    "bin_position": 107,
                },
            },
        }

    def get_init_spider_routing_payload(self, **kwargs):
        """
        拼接初始化spider集群节点关系的payload参数。
        """
        tdbctl_account = self.account
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.SpiderInitClusterRouting.value,
            "payload": {
                "general": {"runtime_account": tdbctl_account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.ticket_data["ctl_port"],
                    "mysql_instance_tuples": self.cluster["mysql_instance_tuples"],
                    "spider_instances": self.cluster["spider_instances"],
                    "ctl_instances": self.cluster["ctl_instances"],
                    "tdbctl_user": self.cluster["tdbctl_user"],
                    "tdbctl_pass": self.cluster["tdbctl_pass"],
                    "is_no_slave": self.cluster.get("is_no_slave", False),
                    "is_ctl_alone": self.cluster.get("is_ctl_alone", False),
                },
            },
        }

    def get_add_spider_routing_payload(self, **kwargs):
        """
        拼接给已有 tendb cluster 集群添加 spider 节点路由的 payload。
        对应 dbactuator 子命令: spiderctl add-spider-routing
        - exec_ip 必须是中控 primary 节点本机 (子命令本身会做 PreCheck)
        - tdbctl_pass 仅在 add_spider_role == spider_master 时必填,
          上游编排时统一从 self.cluster 透传过来。

        关于 runtime_account 中的凭证字段说明 (与 Go 侧 RuntimeAccountParam 一一对应,
        Go 侧 getCredByRole 按角色名取值):
          - tdbctl_user / tdbctl_pwd: 中控自身使用的账号, 由 read_ctl_pass_from_ctl_primary
            从中控 mysql.servers 共享密码读取, Go 侧 getCredByRole("tdbctl") 取此字段。
          - spider_user / spider_pwd: 中控反向连接被加入的 spider 节点时使用的账号,
            由调用方通过 kwargs["spider_pwd"] (即上游 param.spider_pass) 显式透传,
        本子命令场景下 spider 与 tdbctl 共用同一个 user 名称 = TDBCTL_USER, 且上游
        common_sub_flow.add_spider_masters_sub_flow / add_spider_slaves_sub_flow 中
        均以 spider_pass=tdbctl_pass 的方式透传, 故二者密码值实际一致, 但字段定位与
        Go 侧消费路径不同, 不可互相覆盖。
        """

        tdbctl_account = self.account | {
            "tdbctl_pwd": self.read_ctl_pass_from_ctl_primary(
                f'{kwargs["ip"]}{IP_PORT_DIVIDER}{kwargs["ctl_primary_port"]}', self.bk_cloud_id
            ),
            "tdbctl_user": TDBCTL_USER,
            "spider_user": TDBCTL_USER,
            "spider_pwd": kwargs["spider_pwd"],
        }
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.SpiderAddSpiderRouting.value,
            "payload": {
                "general": {"runtime_account": tdbctl_account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": kwargs["ctl_primary_port"],
                    "add_port": kwargs["add_port"],
                    "add_spiders": [i["ip"] for i in kwargs["add_spiders"]],
                    "add_spider_role": kwargs["add_spider_role"],
                },
            },
        }

    def get_init_tdbctl_routing_payload(self, **kwargs):
        """
        拼接初始化spider集群节点关系的payload参数。
        """
        tdbctl_account = self.account
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.SpiderInitClusterRouting.value,
            "payload": {
                "general": {"runtime_account": tdbctl_account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.ticket_data["ctl_port"],
                    "mysql_instance_tuples": self.cluster["mysql_instance_tuples"],
                    "spider_instances": self.cluster["spider_instances"],
                    "spider_slave_instances": self.cluster["spider_slave_instances"],
                    "mnt_spider_instances": self.cluster["mnt_spider_instances"],
                    "mnt_spider_slave_instances": self.cluster["mnt_spider_slave_instances"],
                    "ctl_instances": self.cluster["ctl_instances"],
                    "tdbctl_user": self.cluster["tdbctl_user"],
                    "tdbctl_pass": self.cluster["tdbctl_pass"],
                    "not_flush_all": True,
                    "only_init_ctl": self.cluster["only_init_ctl"],
                },
            },
        }

    def get_add_tmp_spider_node_payload(self, **kwargs):
        tdbctl_account = self.account
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.SpiderAddTmpNode.value,
            "payload": {
                "general": {"runtime_account": tdbctl_account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.ticket_data["ctl_port"],
                    "spider_instances": self.cluster["spider_instances"],
                },
            },
        }

    def get_restart_spider_payload(self, **kwargs):
        return {
            "db_type": DBActuatorTypeEnum.Spider.value,
            "action": DBActuatorActionEnum.RestartSpider.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["spider_port"],
                },
            },
        }

    def mysql_backup_demand_payload(self, **kwargs):
        cluster = self.cluster or {}
        port = cluster.get("port") or self.ticket_data["port"]
        if cluster.get("is_ctl"):
            port = port + 1000

        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.MySQLBackupDemand.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": cluster.get("ip") or self.ticket_data["ip"],
                    "port": port,
                    "role": self.ticket_data["role"],
                    "backup_type": self.ticket_data["backup_type"],
                    "backup_gsd": self.ticket_data["backup_gsd"],
                    "backup_id": self.ticket_data.get("backup_id", uuid.uuid1()).__str__(),
                    "bill_id": str(self.ticket_data["uid"]),
                    "custom_backup_dir": self.ticket_data.get("custom_backup_dir", ""),
                    "shard_id": self.ticket_data.get("shard_id", 0),
                    "backup_file_tag": self.ticket_data.get("file_tag", ""),
                    "db_patterns": self.ticket_data.get("db_patterns", ["*"]),
                    "ignore_dbs": self.ticket_data.get("ignore_dbs", []),
                    "table_patterns": self.ticket_data.get("table_patterns", ["*"]),
                    "ignore_tables": self.ticket_data.get("ignore_tables", []),
                },
            },
        }

    def mysql_backup_for_restore_payload(self, **kwargs):
        self.ticket_data["backup_id"] = self.ticket_data.get("backup_id_for_restore", uuid.uuid1()).__str__()
        backup_payload = self.mysql_backup_demand_payload(**kwargs)
        backup_payload["payload"]["extend"]["is_full_backup"] = "yes"
        return backup_payload

    def spider_priv_backup_demand_payload(self, **kwargs):
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.MySQLBackupDemand.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": self.cluster["host"],
                    "port": self.cluster["port"],
                    "backup_id": self.cluster["backup_id_for_restore"],
                    "role": TenDBClusterSpiderRole.SPIDER_MASTER.value,
                    "backup_type": MySQLBackupTypeEnum.LOGICAL.value,
                    "backup_gsd": ["grant"],
                    "bill_id": str(self.ticket_data["uid"]),
                    "custom_backup_dir": "",
                    "backup_file_tag": MySQLBackupFileTagEnum.DBFILE1M.value,
                    "db_patterns": ["*"],
                    "ignore_dbs": [],
                    "table_patterns": ["*"],
                    "ignore_tables": [],
                },
            },
        }

    def tendb_cluster_slave_spt_switch(self, **kwargs):
        cluster_id = self.cluster["cluster_id"]
        switch_tuples = self.cluster["switch_tuples"]
        c = Cluster.objects.get(id=cluster_id)
        shards = c.tendbclusterstorageset_set.filter()
        shard_map = defaultdict(int)
        for shard in shards:
            shard_map[shard.storage_instance_tuple.receiver.id] = shard.shard_id
            shard_map[shard.storage_instance_tuple.ejector.id] = shard.shard_id
        switch_paris = []
        for tuples in switch_tuples:
            objs = c.storageinstance_set.filter(machine__ip=tuples["master"]["ip"])
            for master in objs:
                slave = StorageInstanceTuple.objects.get(ejector=master).receiver
                switch_paris.append(
                    {
                        "shard_id": shard_map.get(int(master.id), -1),
                        "master": {"host": master.machine.ip, "port": master.port},
                        "slave": {"host": slave.machine.ip, "port": slave.port},
                    }
                )
        pos_info = kwargs["trans_data"]["masters_bin_pos_map"]
        logger.info(f"pos_info: {pos_info}")
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.TenDBClusterBackendSlaveSptSwitch.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": c.proxyinstance_set.first().admin_port,
                    "slave_delay_check": self.ticket_data["is_check_delay"],
                    "force": self.ticket_data["force"],
                    "switch_paris": switch_paris,
                    "pos_map_info": json.dumps(pos_info),
                    "batch_id": self.cluster["batch_id"],
                },
            },
        }

    def tendb_cluster_remote_switch(self, **kwargs):
        """
        定义拼接TenDB-Cluster集群的remote互切/主故障切换的payload参数
        """
        cluster_id = self.cluster["cluster_id"]
        switch_tuples = self.cluster["switch_tuples"]
        c = Cluster.objects.get(id=cluster_id)
        shards = c.tendbclusterstorageset_set.filter()
        shard_map = defaultdict(int)
        for shard in shards:
            shard_map[shard.storage_instance_tuple.receiver.id] = shard.shard_id
            shard_map[shard.storage_instance_tuple.ejector.id] = shard.shard_id
        switch_paris = []
        for tuples in switch_tuples:
            objs = c.storageinstance_set.filter(machine__ip=tuples["master"]["ip"])
            for master in objs:
                slave = StorageInstanceTuple.objects.get(ejector=master).receiver
                switch_paris.append(
                    {
                        "shard_id": shard_map.get(int(master.id), -1),
                        "master": {"host": master.machine.ip, "port": master.port},
                        "slave": {"host": slave.machine.ip, "port": slave.port},
                    }
                )

        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.TenDBClusterBackendSwitch.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": c.proxyinstance_set.first().admin_port,
                    "slave_delay_check": False,
                    "force": self.ticket_data["force"],
                    "switch_paris": switch_paris,
                    "batch_id": self.cluster["batch_id"],
                },
            },
        }

    def tendb_cluster_inst_failover_switch(self, **kwargs):
        """
        定义拼接TenDB-Cluster集群主库实例故障切换的payload参数
        switch_pairs 在流程构建时已按复制关系解析, 只包含单据指定的实例
        """
        switch_paris = [
            {
                "shard_id": pair["shard_id"],
                "master": {"host": pair["master"]["ip"], "port": pair["master"]["port"]},
                "slave": {"host": pair["slave"]["ip"], "port": pair["slave"]["port"]},
            }
            for pair in self.cluster["switch_pairs"]
        ]

        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.TenDBClusterBackendSwitch.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["ctl_port"],
                    "slave_delay_check": False,
                    "force": self.ticket_data["force"],
                    "switch_paris": switch_paris,
                    "batch_id": self.cluster["batch_id"],
                },
            },
        }

    def tendb_cluster_remote_migrate(self, **kwargs):
        """
        定义拼接TenDB-Cluster成对迁移的payload参数
        """
        cluster = Cluster.objects.get(id=self.ticket_data["cluster_id"])
        # 获取cluster的tdbctl的管理端口
        tdbctl_port = cluster.proxyinstance_set.first().admin_port
        tdbctl_account = self.account | {
            "tdbctl_pwd": self.read_ctl_pass_from_ctl_primary(
                f'{kwargs["ip"]}{IP_PORT_DIVIDER}{tdbctl_port}', cluster.bk_cloud_id
            ),
            "tdbctl_user": TDBCTL_USER,
        }
        migrate_cutover_pairs = []
        for info in self.ticket_data["migrate_tuples"]:
            migrate_cutover_pairs.append(
                {
                    "origin_master": {
                        "host": info["old_master"].split(":")[0],
                        "port": int(info["old_master"].split(":")[1]),
                    },
                    "dest_master": {
                        "host": info["new_master"].split(":")[0],
                        "port": int(info["new_master"].split(":")[1]),
                        "user": TDBCTL_USER,
                        "password": self.ticket_data["tdbctl_pass"],
                    },
                    "dest_slave": {
                        "host": info["new_slave"].split(":")[0],
                        "port": int(info["new_slave"].split(":")[1]),
                        "user": TDBCTL_USER,
                        "password": self.ticket_data["tdbctl_pass"],
                    },
                }
            )

        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.TenDBClusterMigrateCutOver.value,
            "payload": {
                "general": {"runtime_account": tdbctl_account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": tdbctl_port,
                    "slave_delay_check": self.ticket_data["slave_delay_check"],
                    "migrate_cutover_pairs": migrate_cutover_pairs,
                },
            },
        }

    def tendb_restore_remotedb_payload(self, **kwargs):
        """
        tendb 恢复remote实例
        """
        recover_grants = self.cluster.get("recover_grants", False)
        logger.info(self.cluster["backupinfo"])
        index_file = os.path.basename(self.cluster["backupinfo"]["index"]["file_name"])
        payload = {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.RestoreSlave.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "skip_after_load": self.cluster.get("skip_after_load", False),
                    "work_dir": self.cluster["file_target_path"],
                    "backup_dir": self.cluster["file_target_path"],
                    "backup_files": {
                        "index": [index_file],
                    },
                    "tgt_instance": {
                        "host": self.cluster["restore_ip"],
                        "port": self.cluster["restore_port"],
                        "user": self.account["admin_user"],
                        "pwd": self.account["admin_pwd"],
                        "socket": None,
                        "charset": self.cluster["charset"],
                        "options": "",
                    },
                    "restore_opts": {
                        "recover_binlog": self.cluster.get("recover_binlog", True),
                        "recover_grants": recover_grants,
                    },
                    "src_instance": {"host": self.cluster["source_ip"], "port": self.cluster["source_port"]},
                    "change_master": self.cluster["change_master"],
                    "work_id": "",
                },
            },
        }
        return payload

    def tendb_restore_dr_after_payload(self, **kwargs):
        recover_grants = self.cluster.get("recover_grants", False)
        logger.info(self.cluster["backupinfo"])
        index_file = os.path.basename(self.cluster["backupinfo"]["index"]["file_name"])
        payload = {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.RestoreDrAfter.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "backup_dir": self.cluster["file_target_path"],
                    "backup_files": {"index": [index_file]},
                    "tgt_instance": {
                        "host": self.cluster["restore_ip"],
                        "port": self.cluster["restore_port"],
                        "user": self.account["admin_user"],
                        "pwd": self.account["admin_pwd"],
                        "socket": None,
                        "charset": self.cluster["charset"],
                        "options": "",
                    },
                    "recover_grants": recover_grants,
                },
            },
        }
        return payload

    def tendb_restore_from_context_payload(self, **kwargs):
        self.cluster["backupinfo"] = kwargs["trans_data"]["backupinfo"]
        payload = self.tendb_restore_remotedb_payload()
        payload["payload"]["extend"]["src_instance"] = {}
        return payload

    def tendb_stop_remotedb_payload(self, **kwargs):
        """
        tendb 停止remote实例
        """
        payload = {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.StopMysqld.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "instances": [{"host": kwargs["ip"], "port": self.cluster["port"]}],
                    "force_shutdown": True,
                    "already_stopped_as_error": False,
                    "continue_on_other_instance_error": False,
                },
            },
        }
        return payload

    #      backup_info在flow上下问中
    def tendb_restore_priv_payload(self, **kwargs):
        """
        tendb 恢复权限
        """
        logger.info(self.cluster["sql_files"])
        payload = {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.FastExecuteSqlFile.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "socket": "",
                    "host": kwargs["ip"],
                    "port": self.cluster["port"],
                    "database": "information_schema",
                    "force": self.cluster["force"],
                    "file_dir": self.cluster["file_target_path"],
                    "sql_files": self.cluster["sql_files"],
                },
            },
        }
        return payload

    #  查询并权限恢复
    def tendb_restore_rollback_priv_payload(self, **kwargs):
        """
        tendb 回档时本地发起备份的恢复权限
        """
        file_list = kwargs["trans_data"]["backup_index_file"]["report_result"]["file_list"]
        sql_files = []
        for file in file_list:
            if file["file_type"] == "priv":
                sql_files.append(file["file_name"])
        if len(sql_files) == 0:
            raise Exception("backup priv file is empty")
        self.cluster["sql_files"] = sql_files
        self.cluster["file_target_path"] = kwargs["trans_data"]["backup_index_file"]["report_result"][
            "original_backup_dir"
        ]
        return self.tendb_restore_priv_payload(**kwargs)

    def tendb_grant_remotedb_repl_user(self, **kwargs) -> dict:
        """
        拼接创建repl账号的payload参数(在master节点执行)
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.GrantRepl.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": self.cluster["target_ip"],
                    "port": self.cluster["target_port"],
                    "repl_hosts": [self.cluster["repl_ip"]],
                    "super_privilege": self.cluster.get("super_privilege", False),
                },
            },
        }

    def tendb_remotedb_change_master(self, **kwargs) -> dict:
        """
        拼接同步主从的payload参数(在slave节点执行), 获取master的位点信息的场景通过上下文获取
        todo 后续可能支持多角度传入master的位点信息的拼接
        """
        executed_gtid_set = ""
        if self.cluster["change_master_type"] == MysqlChangeMasterType.MASTERSTATUS.value:
            bin_file = kwargs["trans_data"]["show_master_status_info"]["bin_file"]
            bin_position = int(kwargs["trans_data"]["show_master_status_info"]["bin_position"])
        else:
            bin_file = kwargs["trans_data"]["change_master_info"]["master_log_file"]
            bin_position = int(kwargs["trans_data"]["change_master_info"]["master_log_pos"])
            # 备份恢复的位点：有 gtid 且主从都开启 gtid 时，dbactuator 优先用 gtid_purged + auto_position
            executed_gtid_set = kwargs["trans_data"]["change_master_info"].get("executed_gtid_set", "")
        bin_file = bin_file.strip().strip("'")
        logger.info(
            "CHANGE MASTER TO MASTER_LOG_FILE='{}', MASTER_LOG_POS={}, executed_gtid_set='{}'".format(
                bin_file, bin_position, executed_gtid_set
            )
        )
        not_check_repl_status = self.cluster.get("not_check_repl_status", True)
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.ChangeMaster.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": self.cluster["repl_ip"],
                    "port": self.cluster["repl_port"],
                    "master_host": self.cluster["target_ip"],
                    "master_port": self.cluster["target_port"],
                    "is_gtid": False,
                    "max_tolerate_delay": 0,
                    "force": self.cluster.get("change_master_force", False),
                    "bin_file": bin_file,
                    "bin_position": bin_position,
                    "executed_gtid_set": executed_gtid_set,
                    "not_check_repl_status": not_check_repl_status,
                },
            },
        }

    @staticmethod
    def _get_backup_db_filter(backupinfo: dict) -> dict:
        """
        从全备记录的 extra_fields.backup_filter 解析出库级过滤条件
        返回 {} 表示全库备份(或无法识别)，binlog 前滚不需要按库过滤，走原有逻辑
        """
        extra_fields = (backupinfo or {}).get("extra_fields") or {}
        if not isinstance(extra_fields, dict):
            # 兼容 extra_fields 未反序列化的情况
            try:
                extra_fields = json.loads(extra_fields)
            except (TypeError, ValueError):
                return {}
        backup_filter = extra_fields.get("backup_filter", "")
        if not backup_filter:
            return {}
        try:
            obj_filter = json.loads(backup_filter)
        except (TypeError, ValueError):
            # 老版本备份的 backup_filter 存的是 regex，不是 json，按无过滤处理
            logger.warning("backup_filter is not json, ignore it: {}".format(backup_filter))
            return {}
        if not isinstance(obj_filter, dict):
            return {}
        databases = [db.strip() for db in (obj_filter.get("databases") or "").split(",") if db.strip()]
        exclude_databases = [db.strip() for db in (obj_filter.get("exclude_databases") or "").split(",") if db.strip()]
        # 备份阶段默认就会排除系统库，只排除了系统库等价于没有排除，按空处理
        if set(exclude_databases).issubset(set(SYSTEM_DBS)):
            exclude_databases = []
        if databases in ([], ["*"]) and not exclude_databases:
            return {}
        return {
            # databases=* 表示全部库，交给 exclude_databases 去排除
            "databases": [] if databases == ["*"] else databases,
            "exclude_databases": exclude_databases,
        }

    def tendb_recover_binlog_payload(self, **kwargs):
        """
        MYSQL 实例 前滚binglog
        """
        _overlay_cluster_binlog_from_trans_data(self.cluster, kwargs.get("trans_data"))
        logger.info(self.cluster)
        logger.info(
            "backup_time: {} ~ stop_time: {} ".format(self.cluster["backup_time"], self.cluster["rollback_time"])
        )
        backup_time = self.cluster["backup_time"]
        binlog_start_file = self.cluster["binlog_start_file"]
        binlog_start_pos = int(self.cluster["binlog_start_pos"])
        simple_binlog_files = False
        if len(self.cluster["binlog_files_list"]) > 1000:
            # 超过1000个日志,为了避免payload信息过长,只传首尾
            simple_binlog_files = True
            binlog_files_list = [self.cluster["binlog_start_file"], self.cluster["binlog_files_list"][0]]
        else:
            binlog_files_list = self.cluster["binlog_files_list"]
        tgt_instance = {
            "host": kwargs["ip"],
            "port": self.cluster["rollback_port"],
            "user": self.account["admin_user"],
            "pwd": self.account["admin_pwd"],
            "socket": None,
            "charset": self.cluster["charset"],
            "options": "",
        }
        # 全备的 index 文件，actuator 会读取其中的 backup_filter 得到库过滤条件，不管有没有过滤都传
        backup_index_file = ""
        index_info = self.cluster.get("backupinfo", {}).get("index", {}) or {}
        if index_info.get("file_name"):
            backup_index_file = os.path.join(
                self.cluster["file_target_path"], os.path.basename(index_info["file_name"])
            )
        else:
            logger.warning("backupinfo has no index file, binlog will apply without databases filter")
        # 全备只备份了部分库(databases/exclude_databases)时，binlog 前滚也要按库过滤。
        # 官方 mysqlbinlog 的库表过滤语法不完整，这种情况改用 gomysqlbinlog；其余情况保持原有逻辑不变
        db_filter = self._get_backup_db_filter(self.cluster.get("backupinfo", {}))
        if db_filter:
            logger.info("backup db filter {}, apply binlog with gomysqlbinlog".format(db_filter))
            return self.__goapply_binlog_payload(
                tgt_instance=tgt_instance,
                binlog_files_list=binlog_files_list,
                simple_binlog_files=simple_binlog_files,
                binlog_start_file=binlog_start_file,
                binlog_start_pos=binlog_start_pos,
                backup_index_file=backup_index_file,
            )
        payload = {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.RecoverBinlog.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "work_dir": self.cluster["file_target_path"],
                    "binlog_dir": self.cluster["file_target_path"],
                    "binlog_files": binlog_files_list,
                    "simple_binlog_files": simple_binlog_files,
                    "tgt_instance": tgt_instance,
                    "recover_opt": {
                        "start_time_bak": backup_time,
                        "stop_time": self.cluster["rollback_time"],
                        "idempotent_mode": True,
                        "not_write_binlog": True,
                        "mysql_client_opt": {"max_allowed_packet": 1073741824, "binary_mode": True},
                        "databases": self.cluster["databases"],
                        "tables": self.cluster["tables"],
                        "databases_ignore": self.cluster["databases_ignore"],
                        "tables_ignore": self.cluster["tables_ignore"],
                        "start_pos": binlog_start_pos,
                    },
                    "parse_only": False,
                    "binlog_start_file": binlog_start_file,
                    "backup_index_file": backup_index_file,
                },
            },
        }
        return payload

    def __goapply_binlog_payload(
        self,
        tgt_instance: dict,
        binlog_files_list: list,
        simple_binlog_files: bool,
        binlog_start_file: str,
        binlog_start_pos: int,
        backup_index_file: str,
    ) -> dict:
        """
        使用 gomysqlbinlog 前滚 binlog。
        库表过滤条件由 actuator 从 backup_index_file 的 backup_filter 中读取，
        gomysqlbinlog 支持完整的 --databases/--exclude-databases/--tables/--exclude-tables 语法
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.GoApplyBinlog.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "work_dir": self.cluster["file_target_path"],
                    "binlog_dir": self.cluster["file_target_path"],
                    "binlog_files": binlog_files_list,
                    "simple_binlog_files": simple_binlog_files,
                    "tgt_instance": tgt_instance,
                    "binlog_opt": {
                        "idempotent": True,
                        "disable_log_bin": True,
                        "skip_gtids": True,
                        "databases": self.cluster["databases"],
                        "tables": self.cluster["tables"],
                        "exclude_databases": self.cluster["databases_ignore"],
                        "exclude_tables": self.cluster["tables_ignore"],
                    },
                    "mysql_client_opt": {"max_allowed_packet": 1073741824, "binary_mode": True},
                    # 用 binlog_start_file + binlog_start_pos 定位起点，不使用 start_time
                    "stop_time": self.cluster["rollback_time"],
                    "binlog_start_file": binlog_start_file,
                    "binlog_start_pos": binlog_start_pos,
                    "parse_only": False,
                    "backup_index_file": backup_index_file,
                },
            },
        }

    def get_install_tmp_db_backup_payload(self, **kwargs):
        """
        数据恢复时安装临时备份程序。大部分信息可忽略不计
        """

        machine = Machine.objects.get(ip=kwargs["ip"], bk_cloud_id=int(self.bk_cloud_id))
        if machine.machine_type == MachineType.SPIDER.value:
            proxy = machine.proxyinstance_set.select_related("tendbclusterspiderext").first()
            spider_ext = getattr(proxy, "tendbclusterspiderext", None) if proxy else None
            if spider_ext is not None:
                role = spider_ext.spider_role
            else:
                # 冷装/元数据尚未写入 ProxyInstance 时仍可能需解压 dbbackup（如 mydumper 路径）
                role = TenDBClusterSpiderRole.SPIDER_MASTER.value
        elif machine.machine_type in [MachineType.REMOTE.value, MachineType.BACKEND.value, MachineType.SINGLE.value]:
            # 原来的代码是下面把 role 写死了这个值, 所以保留原逻辑
            role = InstanceInnerRole.MASTER.value
        else:
            raise DBMetaException(message=_("不支持的机器类型: {}".format(machine.machine_type)))

        # 获取backup程序包的名称
        if self.cluster.get("db_backup_pkg_type"):
            db_backup_pkg_type = self.cluster["db_backup_pkg_type"]

        elif machine.machine_type != MachineType.SPIDER.value:
            db_backup_pkg_type = MysqlVersionToDBBackupForMap[self.ticket_data["db_version"]]
        else:
            logger.warning("db_backup_pkg_type is null, default dbbackup")
            db_backup_pkg_type = MediumEnum.DbBackup

        db_backup_pkg = Package.get_latest_package_v2_release(pkg_type=db_backup_pkg_type)

        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.DeployDbbackup.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "pkg": db_backup_pkg.name,
                    "pkg_md5": db_backup_pkg.md5,
                    "host": kwargs["ip"],
                    "ports": [0],
                    "bk_cloud_id": int(self.bk_cloud_id),
                    "bk_biz_id": int(self.ticket_data["bk_biz_id"]),
                    "role": role,  # InstanceInnerRole.MASTER.value,
                    "configs": {},
                    "options": {},
                    "cluster_address": {},
                    "cluster_id": {},
                    "cluster_type": machine.cluster_type,  # ClusterType.TenDBHA,
                    "exec_user": self.ticket_data["created_by"],
                    "shard_value": {},
                    "untar_only": True,
                },
            },
        }

    def mysql_mkdir_dir(self, **kwargs) -> dict:
        """
        mkdir for backup
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.OsCmd.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "cmds": [
                        {"cmd_name": "mkdir", "cmd_args": ["-p", self.cluster["file_target_path"]]},
                        {"cmd_name": "chown", "cmd_args": ["mysql.mysql", self.cluster["file_target_path"]]},
                    ],
                    "work_dir": "",
                },
            },
        }

    def get_open_area_dump_schema_payload(self, **kwargs):
        """
        开区导出表结构
        @param kwargs:
        @return:
        """
        fileserver = {}
        db_cloud_token = AsymmetricHandler.encrypt(
            name=AsymmetricCipherConfigType.PROXYPASS.value, content=f"{self.bk_cloud_id}_dbactuator_token"
        )
        upload_sql_path = BKREPO_SQLFILE_PATH.format(biz=self.ticket_data["bk_biz_id"])
        if self.cluster["is_upload_bkrepo"]:
            fileserver.update(
                {
                    "url": get_bk_repo_url(self.bk_cloud_id),
                    "bucket": settings.BKREPO_BUCKET,
                    "username": settings.BKREPO_USERNAME,
                    "password": settings.BKREPO_PASSWORD,
                    "project": settings.BKREPO_PROJECT,
                    "upload_path": upload_sql_path,
                }
            )

        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,  # spider集群也用mysql类型
            "action": DBActuatorActionEnum.MysqlOpenAreaDumpSchema.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["port"],
                    "charset": "default",
                    "root_id": self.cluster["root_id"],
                    "bk_cloud_id": self.bk_cloud_id,
                    "db_cloud_token": db_cloud_token,
                    "dump_dir_name": f"{self.cluster['root_id']}_schema",
                    "fileserver": fileserver,
                    "open_area_param": self.cluster["open_area_param"],
                },
            },
        }

    def get_open_area_import_schema_payload(self, **kwargs):
        """
        开区导入表结构
        @param kwargs:
        @return:
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,  # spider集群也用mysql类型
            "action": DBActuatorActionEnum.MysqlOpenAreaImportSchema.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["port"],
                    "charset": "default",
                    "root_id": self.cluster["root_id"],
                    "bk_cloud_id": self.bk_cloud_id,
                    "dump_dir_name": f"{self.cluster['root_id']}_schema",
                    "open_area_param": self.cluster["open_area_param"],
                },
            },
        }

    def get_open_area_dump_data_payload(self, **kwargs):
        """
        开区导出表数据
        @param kwargs:
        @return:
        """
        fileserver = {}
        db_cloud_token = AsymmetricHandler.encrypt(
            name=AsymmetricCipherConfigType.PROXYPASS.value, content=f"{self.bk_cloud_id}_dbactuator_token"
        )
        upload_sql_path = BKREPO_SQLFILE_PATH.format(biz=self.ticket_data["bk_biz_id"])
        if self.cluster["is_upload_bkrepo"]:
            fileserver.update(
                {
                    "url": get_bk_repo_url(self.bk_cloud_id),
                    "bucket": settings.BKREPO_BUCKET,
                    "username": settings.BKREPO_USERNAME,
                    "password": settings.BKREPO_PASSWORD,
                    "project": settings.BKREPO_PROJECT,
                    "upload_path": upload_sql_path,
                }
            )
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,  # spider集群也用mysql类型
            "action": DBActuatorActionEnum.MysqlOpenAreaDumpData.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["port"],
                    "charset": "default",
                    "root_id": self.cluster["root_id"],
                    "bk_cloud_id": self.bk_cloud_id,
                    "db_cloud_token": db_cloud_token,
                    "dump_dir_name": f"{self.cluster['root_id']}_data",
                    "fileserver": fileserver,
                    "open_area_param": [],
                    "info_file": True,
                },
            },
        }

    def get_open_area_import_data_payload(self, **kwargs):
        """
        开区导入表数据
        @param kwargs:
        @return:
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,  # spider集群也用mysql类型
            "action": DBActuatorActionEnum.MysqlOpenAreaImportData.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["port"],
                    "charset": "default",
                    "root_id": self.cluster["root_id"],
                    "bk_cloud_id": self.bk_cloud_id,
                    "dump_dir_name": f"{self.cluster['root_id']}_data",
                    "open_area_param": self.cluster["open_area_param"],
                },
            },
        }

    def enable_tokudb_payload(self, **kwargs):
        """
        enable Tokudb engine for mysql instance
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.EnableTokudb.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "ports": self.ticket_data.get("mysql_ports", []),
                },
            },
        }

    def get_mysql_upgrade_payload(self, **kwargs) -> dict:
        """
        local upgrade mysql proxy
        """
        mysql_pkg = Package.objects.get(id=self.cluster["pkg_id"], pkg_type=MediumEnum.MySQL)
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.Upgrade.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "ports": self.cluster["ports"],
                    "force": self.ticket_data["force"],
                    "pkg": mysql_pkg.name,
                    "pkg_md5": mysql_pkg.md5,
                    "run": self.cluster["run"],
                },
            },
        }

    def get_tdbctl_restart_payload(self, **kwargs) -> dict:
        """
        MySQL升级操作的通用payload构建方法

        @param action_enum: DBActuatorActionEnum中的升级操作类型
        @param include_ports: 是否包含端口参数（机器级别操作如relink不需要端口）
        @param kwargs: 其他参数
        @return: 构建好的payload
        """
        db_pkg = Package.objects.get(id=self.cluster["pkg_id"])
        extend_params = {
            "host": kwargs["ip"],
            "port": self.cluster["port"],
            "pkg": db_pkg.name,
            "pkg_md5": db_pkg.md5,
            "is_tdbctl": True,
        }
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.UpgradeRestart.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": extend_params,
            },
        }

    def _get_mysql_upgrade_base_payload(self, action_enum, include_ports: bool = True, **kwargs) -> dict:
        """
        MySQL升级操作的通用payload构建方法

        @param action_enum: DBActuatorActionEnum中的升级操作类型
        @param include_ports: 是否包含端口参数（机器级别操作如relink不需要端口）
        @param kwargs: 其他参数
        @return: 构建好的payload
        """
        db_pkg = Package.objects.get(id=self.cluster["pkg_id"])

        extend_params = {
            "host": kwargs["ip"],
            "pkg": db_pkg.name,
            "pkg_md5": db_pkg.md5,
        }

        # 实例级别操作需要端口，机器级别操作(如relink)不需要
        if include_ports:
            extend_params["port"] = self.cluster["port"]

        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": action_enum.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": extend_params,
            },
        }

    def get_mysql_upgrade_check_payload(self, **kwargs) -> dict:
        """
        MySQL升级检查 (upgrade-check)
        """
        mysql_pkg = Package.objects.get(id=self.cluster["pkg_id"], pkg_type=MediumEnum.MySQL)

        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.UpgradeCheck.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "ports": self.cluster["ports"],
                    "pkg": mysql_pkg.name,
                    "pkg_md5": mysql_pkg.md5,
                },
            },
        }

    def get_mysql_upgrade_prepare_payload(self, **kwargs) -> dict:
        """
        MySQL升级准备 (upgrade-prepare)
        """
        return self._get_mysql_upgrade_base_payload(DBActuatorActionEnum.UpgradePrepare, **kwargs)

    def get_mysql_upgrade_exec_payload(self, **kwargs) -> dict:
        """
        MySQL升级执行 (upgrade-exec)
        """
        return self._get_mysql_upgrade_base_payload(DBActuatorActionEnum.UpgradeExec, **kwargs)

    def get_mysql_upgrade_start_payload(self, **kwargs) -> dict:
        """
        MySQL升级启动 (upgrade-start)
        """
        return self._get_mysql_upgrade_base_payload(DBActuatorActionEnum.UpgradeStart, **kwargs)

    def get_mysql_upgrade_restart_payload(self, **kwargs) -> dict:
        """
        MySQL升级重启 (upgrade-restart)
        """
        return self._get_mysql_upgrade_base_payload(DBActuatorActionEnum.UpgradeRestart, **kwargs)

    def get_mysql_upgrade_relink_payload(self, **kwargs) -> dict:
        """
        MySQL升级重新链接 (upgrade-relink)
        机器级别操作，不依赖具体端口
        """
        return self._get_mysql_upgrade_base_payload(DBActuatorActionEnum.UpgradeRelink, include_ports=False, **kwargs)

    def get_tdbctl_upgrade_relink_payload(self, **kwargs) -> dict:
        """
        tdbctl升级重新链接 (upgrade-relink-tdbctl)
        机器级别操作，不依赖具体端口
        """
        return self._get_mysql_upgrade_base_payload(
            DBActuatorActionEnum.UpgradeRelinkTdbctl, include_ports=False, **kwargs
        )

    def get_mysql_master_slave_switch_payload(self, **kwargs) -> dict:
        """
        MySQL主从切换 (master-slave-switch)
        用于TenDBCluster升级时的主从角色切换
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.ChangeMaster.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "switch_pairs": self.cluster.get("switch_pairs", []),
                    "force": self.cluster.get("force", False),
                },
            },
        }

    def get_data_migrate_dump_payload(self, **kwargs):
        """
        数据迁移导出库表结构与数据
        @param kwargs:
        @return:
        """
        fileserver = {}
        db_cloud_token = AsymmetricHandler.encrypt(
            name=AsymmetricCipherConfigType.PROXYPASS.value, content=f"{self.bk_cloud_id}_dbactuator_token"
        )
        upload_sql_path = BKREPO_SQLFILE_PATH.format(biz=self.ticket_data["bk_biz_id"])
        fileserver.update(
            {
                "url": get_bk_repo_url(self.bk_cloud_id),
                "bucket": settings.BKREPO_BUCKET,
                "username": settings.BKREPO_USERNAME,
                "password": settings.BKREPO_PASSWORD,
                "project": settings.BKREPO_PROJECT,
                "upload_path": upload_sql_path,
            }
        )

        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.MysqlDataMigrateDump.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["port"],
                    "charset": "default",
                    "root_id": self.cluster["root_id"],
                    "bk_cloud_id": self.bk_cloud_id,
                    "db_cloud_token": db_cloud_token,
                    "work_dir": self.cluster["work_dir"],
                    "dump_dir_name": self.cluster["dump_dir_name"],
                    "fileserver": fileserver,
                    "db_list": self.cluster["db_list"],
                    "data_schema_grant": self.cluster["data_schema_grant"],
                },
            },
        }

    def get_data_migrate_import_payload(self, **kwargs):
        """
        数据迁移导入库表结构与数据
        @param kwargs:
        @return:
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.MysqlDataMigrateImport.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["port"],
                    "charset": "default",
                    "root_id": self.cluster["root_id"],
                    "bk_cloud_id": self.bk_cloud_id,
                    "work_dir": self.cluster["work_dir"],
                    "import_dir_name": self.cluster["import_dir_name"],
                    "index_file_name": kwargs["trans_data"]["file_list_info"]["file_name_list"][0],
                },
            },
        }

    def get_dbconsole_schema_payload(self, **kwargs):
        """
        获取dbconsole备份payload
        """
        # 获取db_cloud_token
        bk_cloud_id = self.bk_cloud_id
        db_cloud_token = AsymmetricHandler.encrypt(
            name=AsymmetricCipherConfigType.PROXYPASS.value, content=f"{bk_cloud_id}_dbactuator_token"
        )
        if self.cluster.get("dump_center"):
            self.account["admin_user"] = self.cluster["random_account"]
            self.account["admin_pwd"] = self.cluster["random_password"]
        export_mode = self.ticket_data.get("export_mode") or "table"
        result_format = self.ticket_data.get("result_format") or "txt"
        sql_filename = self.ticket_data.get("sql_filename") or ""
        sql_local_path = ""
        if export_mode == "sql" and sql_filename:
            sql_local_path = os.path.join(self.cluster.get("sql_local_dir") or "", sql_filename)
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.MysqlDumpData.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": self.cluster["ip"],
                    "port": self.cluster["port"],
                    "charset": self.ticket_data.get("charset") or "default",
                    "dump_detail": {
                        "databases": self.ticket_data.get("databases") or [],
                        "tables": self.ticket_data.get("tables") or [],
                        "tables_ignore": self.ticket_data.get("tables_ignore") or [],
                        "where": self.ticket_data.get("where"),
                        "dump_data": self.ticket_data.get("dump_data", False),
                        "dump_schema": self.ticket_data.get("dump_schema", False),
                    },
                    "zip_file_name": f"{self.cluster['dbconsole_dump_file_name']}.zip",
                    "one_db_one_file": False,
                    "export_mode": export_mode,
                    "result_format": result_format,
                    "sql_local_path": sql_local_path,
                    "sql_sha256": self.ticket_data.get("sql_sha256") or "",
                    "cluster_type": self.cluster.get("cluster_type") or "",
                    "mysql_version": self.cluster.get("major_version") or "",
                    "upload_detail": {
                        "bk_cloud_id": bk_cloud_id,
                        "db_cloud_token": db_cloud_token,
                        "backup_file_name": f"{self.cluster['dbconsole_dump_file_name']}",
                        "backup_dir": BK_PKG_INSTALL_PATH,
                        "fileserver": {
                            "url": get_bk_repo_url(bk_cloud_id),
                            "bucket": settings.BKREPO_BUCKET,
                            "username": settings.BKREPO_USERNAME,
                            "password": settings.BKREPO_PASSWORD,
                            "project": settings.BKREPO_PROJECT,
                            "upload_path": BKREPO_DBCONSOLE_DUMPFILE_PATH.format(biz=self.ticket_data["bk_biz_id"]),
                        },
                    },
                },
            },
        }

    def get_change_mycnf_payload(self, **kwargs) -> dict:
        """
        return sync change mysql my.cnf payload
        """
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.MysqlChangeMycnf.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "ports": self.cluster["ports"],
                    "items": self.cluster["items"],
                    "persistent": 1,
                    "restart": 2,
                },
            },
        }

    def rename_create_to_db_via_ctl(self, **kwargs) -> dict:
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.CreateToDBViaCtl.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": self.ticket_data["ctl_primary"].split(IP_PORT_DIVIDER)[0],
                    "port": int(self.ticket_data["ctl_primary"].split(IP_PORT_DIVIDER)[1]),
                    "requests": self.ticket_data["requests"],
                },
            },
        }

    def rename_pre_drop_to_on_remote(self, **kwargs) -> dict:
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.RenamePreDropToOnRemote.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": self.cluster["ip"],
                    "port_shard_id_map": self.cluster["port_shard_id_map"],
                    "requests": self.ticket_data["requests"],
                },
            },
        }

    def rename_on_mysql(self, **kwargs) -> dict:
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.RenameOnMySQL.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": self.cluster["ip"],
                    "port_shard_id_map": self.cluster["port_shard_id_map"],
                    "requests": self.ticket_data["requests"],
                    "has_shard": False,
                },
            },
        }

    def rename_on_remote(self, **kwargs) -> dict:
        p = self.rename_on_mysql(**kwargs)
        p["payload"]["extend"]["has_shard"] = True
        return p

    def rename_drop_from_via_ctl(self, **kwargs) -> dict:
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.RenameDropFromViaCtl.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": self.ticket_data["ctl_primary"].split(IP_PORT_DIVIDER)[0],
                    "port": int(self.ticket_data["ctl_primary"].split(IP_PORT_DIVIDER)[1]),
                    "requests": self.ticket_data["requests"],
                },
            },
        }

    def rename_check_dbs_in_using(self, **kwargs) -> dict:
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.RenameCheckDBsInUsing.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": self.cluster["ip"],
                    "port": int(self.cluster["port"]),
                    "dbs": self.cluster["dbs"],
                },
            },
        }

    def truncate_create_stage_via_ctl(self, **kwargs) -> dict:
        """
        在中控创建清档备份库表
        """
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.CreateStageViaCtl.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": self.ticket_data["ctl_primary"].split(IP_PORT_DIVIDER)[0],
                    "port": int(self.ticket_data["ctl_primary"].split(IP_PORT_DIVIDER)[1]),
                    "flow_timestr": self.ticket_data["flow_timestr"],
                    "stage_db_header": STAGE_DB_HEADER,
                    "rollback_db_tail": ROLLBACK_DB_TAIL,
                    "db_patterns": self.ticket_data["db_patterns"],
                    "ignore_dbs": self.ticket_data["ignore_dbs"],
                    "table_patterns": self.ticket_data["table_patterns"],
                    "ignore_tables": self.ticket_data["ignore_tables"],
                    "system_dbs": SYSTEM_DBS,
                    "truncate_data_type": self.ticket_data["truncate_data_type"],
                },
            },
        }

    def truncate_check_dbs_in_using(self, **kwargs) -> dict:
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.TruncateCheckDBsInUsing.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": self.cluster["ip"],
                    "port": int(self.cluster["port"]),
                    "stage_db_header": STAGE_DB_HEADER,
                    "rollback_db_tail": ROLLBACK_DB_TAIL,
                    "db_patterns": self.ticket_data["db_patterns"],
                    "ignore_dbs": self.ticket_data["ignore_dbs"],
                    "table_patterns": self.ticket_data["table_patterns"],
                    "ignore_tables": self.ticket_data["ignore_tables"],
                    "system_dbs": SYSTEM_DBS,
                },
            },
        }

    def truncate_on_mysql(self, **kwargs) -> dict:
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.TruncateOnMySQL.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": self.cluster["ip"],
                    "port_shard_id_map": self.cluster["port_shard_id_map"],
                    "flow_timestr": self.ticket_data["flow_timestr"],
                    "stage_db_header": STAGE_DB_HEADER,
                    "rollback_db_tail": ROLLBACK_DB_TAIL,
                    "db_patterns": self.ticket_data["db_patterns"],
                    "ignore_dbs": self.ticket_data["ignore_dbs"],
                    "table_patterns": self.ticket_data["table_patterns"],
                    "ignore_tables": self.ticket_data["ignore_tables"],
                    "system_dbs": SYSTEM_DBS,
                    "has_shard": False,
                    "truncate_data_type": self.ticket_data["truncate_data_type"],
                },
            },
        }

    def truncate_on_remote(self, **kwargs) -> dict:
        p = self.truncate_on_mysql(**kwargs)
        p["payload"]["extend"]["has_shard"] = True
        return p

    def truncate_on_ctl(self, **kwargs) -> dict:
        p = self.truncate_create_stage_via_ctl(**kwargs)
        p["action"] = DBActuatorActionEnum.TruncateOnCtl.value
        return p

    def truncate_pre_drop_stage_on_remote(self, **kwargs) -> dict:
        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.TruncatePreDropStageOnRemote.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": self.cluster["ip"],
                    "port_shard_id_map": self.cluster["port_shard_id_map"],
                    "flow_timestr": self.ticket_data["flow_timestr"],
                    "stage_db_header": STAGE_DB_HEADER,
                    "rollback_db_tail": ROLLBACK_DB_TAIL,
                    "db_patterns": self.ticket_data["db_patterns"],
                    "ignore_dbs": self.ticket_data["ignore_dbs"],
                    "table_patterns": self.ticket_data["table_patterns"],
                    "ignore_tables": self.ticket_data["ignore_tables"],
                    "system_dbs": SYSTEM_DBS,
                },
            },
        }

    def mysql_change_server_id(self, **kwargs):
        payload = {
            "db_type": DBActuatorTypeEnum.MySQL.value,
            "action": DBActuatorActionEnum.ChangeServerId.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": [
                    {
                        "host": self.cluster["new_slave_ip"],
                        "port": self.cluster["new_slave_port"],
                    }
                ],
            },
        }
        return payload

    def get_spider_upgrade_payload(self, **kwargs) -> dict:
        """
        local upgrade mysql proxy
        """
        pkg = Package.objects.get(id=self.cluster["pkg_id"], pkg_type=MediumEnum.Spider)
        return {
            "db_type": DBActuatorTypeEnum.Spider.value,
            "action": DBActuatorActionEnum.Upgrade.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "ports": self.cluster["proxy_ports"],
                    "force": self.cluster["force_upgrade"],
                    "pkg": pkg.name,
                    "pkg_md5": pkg.md5,
                },
            },
        }

    def get_spider_schema_check_payload(self, **kwargs) -> dict:
        """
        spider集群表结构检查
        """
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.ClusterSchemaCheck.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["port"],
                    "check_all": self.cluster.get("check_all", False),
                    "inconsistency_throws_err": self.cluster.get("inconsistency_throws_err", False),
                    "check_objects": self.cluster.get("check_objects", []),
                },
            },
        }

    def get_spider_schema_repair_payload(self, **kwargs) -> dict:
        """
        spider集群表结构修复
        """
        return {
            "db_type": DBActuatorTypeEnum.SpiderCtl.value,
            "action": DBActuatorActionEnum.ClusterSchemaRepair.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "host": kwargs["ip"],
                    "port": self.cluster["port"],
                    "auto_fix": self.cluster.get("auto_fix", False),
                    "db": self.cluster.get("db", ""),
                    "tables": self.cluster.get("tables", []),
                    "dry_run": self.cluster.get("dry_run", False),
                },
            },
        }

    def get_partition_v2_payload(self, **kwargs) -> dict:

        force = self.ticket_data.get("force", False)
        partial_force = self.ticket_data.get("partial_force", False)
        interval_check = self.ticket_data.get("interval_check", False)

        return {
            "db_type": DBActuatorTypeEnum.MySQL.value,  # spider集群也用mysql类型
            "action": DBActuatorActionEnum.MysqlPartitionV2.value,
            "payload": {
                "general": {"runtime_account": self.account},
                "extend": {
                    "cluster": self.cluster,
                    "configs": self.ticket_data["configs"],
                    "force": force,
                    "partial_force": partial_force,
                    "interval_check": interval_check,
                },
            },
        }

    def get_restore_proxy_whitelist_from_backend_payload(self, **kwargs) -> dict:
        """
        从 Master 恢复 Proxy 白名单的 payload

        用于救援流程，在 Master 节点上执行，从 infodba_schema.proxy_user_list 表获取白名单
        （为空时自动回退到 mysql.user 推算 user@%），并通过远程连接应用到新上架的 Proxy 实例。
        单次调用支持批量恢复多个目标 Proxy。

        执行节点：MySQL Master（Proxy 账号支持远程连接，MySQL 账号仅本地连接）

        @param kwargs: 需要包含 cluster_id 与 target_proxies（列表，元素 {"host","port"}）
        """
        from backend.db_meta.enums import InstanceRole
        from backend.flow.engine.bamboo.scene.mysql.common.exceptions import ProxyFlowFailedException

        cluster_id = kwargs.get("cluster_id")
        target_proxies = kwargs.get("target_proxies") or []

        if not target_proxies:
            raise ProxyFlowFailedException(message=_("恢复 Proxy 白名单 payload 缺少 target_proxies 参数"))

        cluster = Cluster.objects.get(id=cluster_id)

        master = cluster.storageinstance_set.filter(instance_role=InstanceRole.BACKEND_MASTER).first()
        if not master:
            from backend.db_meta.exceptions import MasterInstanceNotExistException

            raise MasterInstanceNotExistException(message=_("集群 {} 没有 Master 实例").format(cluster_id))

        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorActionEnum.RestoreProxyWhitelist.value,
            "payload": {
                "general": {
                    "runtime_account": {
                        **self.account,
                        **self.proxy_account,
                    }
                },
                "extend": {
                    "master_host": master.machine.ip,
                    "master_port": master.port,
                    "target_proxies": [{"host": p["host"], "port": int(p["port"])} for p in target_proxies],
                },
            },
        }
