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
import logging.config
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

from django.conf import settings
from django.utils.translation import gettext as _

from backend import env
from backend.components import DBConfigApi
from backend.components.dbconfig.constants import FormatType, LevelName, OpType, ReqType
from backend.configuration.constants import PLAT_BIZ_ID
from backend.configuration.models.system import SystemSettings
from backend.constants import BACKUP_SYS_STATUS, IP_PORT_DIVIDER
from backend.db_meta import api as metaApi
from backend.db_meta.api.cluster import nosqlcomm
from backend.db_meta.api.cluster.apis import query_cluster_by_hosts
from backend.db_meta.enums import InstanceRole, InstanceStatus
from backend.db_meta.enums.cluster_type import ClusterType
from backend.db_meta.models import AppCache, Cluster, StorageInstance
from backend.db_package.models import Package
from backend.db_proxy.reverse_api.common.impl import list_nginx_addrs
from backend.db_services.redis.maxmemory_set.util import (
    get_dbmon_maxmemory_config_by_bkbizid,
    get_dbmon_maxmemory_config_by_cluster_ids,
    get_dbmon_maxmemory_config_by_cluster_meta,
)
from backend.db_services.redis.redis_dts.models.tb_tendis_dts_switch_backup import TbTendisDtsSwitchBackup
from backend.db_services.redis.redis_modules.models.redis_module_support import ClusterRedisModuleAssociate
from backend.db_services.redis.redis_modules.util import get_cluster_redis_modules_detail, get_redis_modules_detail
from backend.db_services.redis.rollback.credentials import rollback_temp_password, with_temp_passwords
from backend.db_services.redis.util import (
    cal_proxy_servers,
    is_predixy_proxy_type,
    is_redis_instance_type,
    is_tendisplus_instance_type,
    is_tendisssd_instance_type,
    is_twemproxy_proxy_type,
)
from backend.db_services.version.constants import PredixyVersion, RedisVersion, TwemproxyVersion
from backend.flow.consts import (
    DEFAULT_CONFIG_CONFIRM,
    DEFAULT_DB_MODULE_ID,
    DEFAULT_REDIS_START_PORT,
    ConfigDefaultEnum,
    ConfigFileEnum,
    ConfigTypeEnum,
    DBActuatorTypeEnum,
    DirEnum,
    MediumEnum,
    NameSpaceEnum,
    RedisActuatorActionEnum,
)
from backend.flow.engine.bamboo.scene.redis.redis_rollback.plan import RollbackPlan, rollback_manifest
from backend.flow.utils.base.payload_handler import PayloadHandler
from backend.flow.utils.redis.redis_package_resolver import RedisUpgradePackageResolver, RedisUpgradeTarget
from backend.flow.utils.redis.redis_proxy_util import (
    get_cache_backup_mode,
    get_twemproxy_cluster_server_shards,
    set_backup_mode,
)
from backend.flow.utils.redis.redis_util import get_latest_redis_package_by_version, get_redis_package_v2_release
from backend.ticket.constants import TicketType

logger = logging.getLogger("flow")
apply_list = [
    TicketType.REDIS_SINGLE_APPLY.value,
    TicketType.REDIS_INS_APPLY.value,
    TicketType.REDIS_CLUSTER_APPLY.value,
    TicketType.REDIS_CLUSTER_SHARD_NUM_UPDATE.value,
    TicketType.REDIS_CLUSTER_TYPE_UPDATE.value,
]
global_list = [TicketType.REDIS_KEYS_DELETE.value]
proxy_scale_list = [
    TicketType.REDIS_PROXY_SCALE_UP.value,
    TicketType.REDIS_PROXY_SCALE_DOWN.value,
]
redis_scale_list = [TicketType.REDIS_SCALE_UPDOWN.value, TicketType.REDIS_SLOTS_MIGRATE.value]
cutoff_list = [
    TicketType.REDIS_CLUSTER_CUTOFF.value,
    TicketType.REDIS_CLUSTER_ADD_SLAVE.value,
]
migrate_list = [TicketType.REDIS_TENDIS_META_MITRATE.value]
tool_list = [
    TicketType.REDIS_DATA_STRUCTURE.value,
    TicketType.REDIS_DATA_STRUCTURE_TASK_DELETE.value,
    TicketType.REDIS_ROLLBACK.value,
]
twemproxy_cluster_type_list = [
    ClusterType.TendisTwemproxyRedisInstance.value,
    ClusterType.TwemproxyTendisSSDInstance.value,
    ClusterType.TendisTwemproxyTendisplusIns.value,
]
predixy_cluster_type_list = [
    ClusterType.TendisPredixyTendisplusCluster.value,
    ClusterType.TendisPredixyTendisplusInstance.value,
    ClusterType.TendisPredixyRedisCluster.value,
]
cache_cluster_type_list = [
    ClusterType.RedisCluster.value,
    ClusterType.TendisPredixyRedisCluster.value,
    ClusterType.TendisTwemproxyRedisInstance.value,
    ClusterType.TendisRedisInstance.value,
    ClusterType.TendisRedisCluster.value,
]


def snapshot_redis_tools_pkg() -> dict:
    """查当前 latest RedisTools，返回可写入 global_data 的快照。"""
    tools = get_redis_package_v2_release(pkg_type=MediumEnum.RedisTools)
    return {"pkg": tools.name, "pkg_md5": tools.md5, "path": tools.path}


def ensure_redis_tools_pkg_snapshot(ticket_data: dict | None) -> dict | None:
    """流程启动时冻结 RedisTools；已有快照（父流程传入）则不覆盖。

    只有会跑 dbtools 强校验 md5 的 actuator 原子任务（redis_dts_datacheck/datarepair、
    redis_keyspattern、redis_keysdelete_files）的流程才需要调用；其余流程走
    DbToolsMediaPkg.Install()，md5 不一致不会失败，冻结没有意义。
    """
    if ticket_data is None:
        return ticket_data
    snap = ticket_data.get("redis_tools_pkg") or {}
    if snap.get("pkg") and snap.get("pkg_md5"):
        return ticket_data
    ticket_data["redis_tools_pkg"] = snapshot_redis_tools_pkg()
    return ticket_data


def resolve_redis_tools_pkg(ticket_data: dict | None):
    """流程冻结的 RedisTools 优先；无快照时再查 latest。"""
    snapshot = (ticket_data or {}).get("redis_tools_pkg") or {}
    pkg = snapshot.get("pkg")
    pkg_md5 = snapshot.get("pkg_md5")
    if pkg and pkg_md5:
        return SimpleNamespace(name=pkg, md5=pkg_md5, path=snapshot.get("path") or "")
    return get_redis_package_v2_release(pkg_type=MediumEnum.RedisTools)


def query_cluster_dbconf_map(
    bk_biz_id: int,
    level_name: str,
    level_value: str | None,
    cluster_type: str,
    conf_file: str,
) -> Dict[str, str]:
    """查 dbconfig MAP, 不实例化 RedisActPayload(其 __init__ 会拉介质包)."""
    params = {
        "bk_biz_id": str(bk_biz_id),
        "level_name": level_name,
        "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
        "conf_file": conf_file,
        "conf_type": ConfigTypeEnum.DBConf,
        "namespace": cluster_type,
        "format": FormatType.MAP,
    }
    if level_value is not None:
        params["level_value"] = str(level_value)
    resp = DBConfigApi.query_conf_item(params=params)
    content = (resp or {}).get("content") or {}
    if not isinstance(content, dict):
        return {}
    return {str(k): "" if v is None else str(v) for k, v in content.items()}


class RedisActPayload(object):
    """
    定义redis不同执行类型，拼接不同的payload参数，对应不同的dict结构体。
    """

    def __init__(self, ticket_data: dict, cluster: dict):
        """
        @param ticket_data 单据信息(全局信息，global_data)
        @param cluster 需要操作的集群信息(cluster+trans_data)
        """
        self.redis_pkg = None
        self.proxy_pkg = None
        self.namespace = None
        self.proxy_version = None
        self.init_proxy_config = None
        self.ticket_data = ticket_data
        self.cluster = cluster
        self.bk_biz_id = str(self.ticket_data["bk_biz_id"])
        self.tools_pkg = resolve_redis_tools_pkg(self.ticket_data)
        self.redis_modules_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisModules)

        self.__init_dbconfig_params()
        if self.ticket_data["ticket_type"] in apply_list + cutoff_list + tool_list + migrate_list:
            # self.account = self.__get_define_config(NameSpaceEnum.Common, ConfigFileEnum.OS, ConfigTypeEnum.OSConf)
            db_version = ""
            if "db_version" in self.cluster:
                db_version = self.cluster["db_version"]
            elif "db_version" in self.ticket_data:
                db_version = self.ticket_data["db_version"]
            if db_version != "":
                self.init_redis_config = self.__get_define_config(self.namespace, db_version, ConfigTypeEnum.DBConf)
                self.init_proxy_config = self.__get_define_config(
                    self.namespace, self.proxy_version, ConfigTypeEnum.ProxyConf
                )
        if self.ticket_data["ticket_type"] in global_list:
            self.global_config = self.__get_define_config(
                NameSpaceEnum.Common, ConfigFileEnum.Redis, ConfigTypeEnum.ActConf
            )
        if self.ticket_data["ticket_type"] in redis_scale_list + proxy_scale_list:
            pass
            # self.account = self.__get_define_config(NameSpaceEnum.Common, ConfigFileEnum.OS, ConfigTypeEnum.OSConf)

    def __init_dbconfig_params(self) -> Any:
        if "cluster_type" in self.cluster:
            self.namespace = self.cluster["cluster_type"]
        elif "cluster_type" in self.ticket_data:
            self.namespace = self.ticket_data["cluster_type"]

        if is_twemproxy_proxy_type(self.namespace):
            self.proxy_version = ConfigFileEnum.Twemproxy
        elif is_predixy_proxy_type(self.namespace):
            self.proxy_version = ConfigFileEnum.Predixy

    def __get_define_config(self, namespace: str, conf_file: str, conf_type: str) -> Any:
        if conf_file is None:
            return
        """获取一些全局的参数配置"""
        data = DBConfigApi.query_conf_item(
            params={
                "bk_biz_id": self.bk_biz_id,
                "level_name": LevelName.APP,
                "level_value": self.bk_biz_id,
                "conf_file": conf_file,
                "conf_type": conf_type,
                "namespace": namespace,
                "format": FormatType.MAP,
            }
        )
        return data["content"]

    @staticmethod
    def __get_fileserver():
        """获取制品库下载信息"""
        return {
            "url": settings.BKREPO_ENDPOINT_URL,
            "bucket": settings.BKREPO_BUCKET,
            "password": settings.BKREPO_PASSWORD,
            "username": settings.BKREPO_USERNAME,
            "project": settings.BKREPO_PROJECT,
        }

    @staticmethod
    def get_common_config(
        bk_biz_id: str, namespace: str, conf_file: str, conf_type: str, cluster_domain: str = None
    ) -> Any:
        """
        获取一些common的参数配置
        :param cluster_domain: 集群域名。传入时按集群级别(LevelName.CLUSTER)查询，
            dbconfig会自动返回该集群的有效配置(集群级别有覆盖则用覆盖值，否则继承业务/平台级别默认值)；
            不传时按业务级别(LevelName.APP)查询。
        """
        if cluster_domain:
            level_name, level_value = LevelName.CLUSTER, cluster_domain
        else:
            level_name, level_value = LevelName.APP, bk_biz_id
        data = DBConfigApi.query_conf_item(
            params={
                "bk_biz_id": bk_biz_id,
                "level_name": level_name,
                "level_value": level_value,
                "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
                "conf_file": conf_file,
                "conf_type": conf_type,
                "namespace": namespace,
                "format": FormatType.MAP,
            }
        )
        return data["content"]

    def set_redis_config(self, cluster_map: dict) -> Any:
        conf_items = []
        for conf_name, conf_value in cluster_map["conf"].items():
            conf_items.append({"conf_name": conf_name, "conf_value": conf_value, "op_type": OpType.UPDATE})
        data = DBConfigApi.upsert_conf_item(
            {
                "conf_file_info": {
                    "conf_file": cluster_map["db_version"],
                    "conf_type": ConfigTypeEnum.DBConf,
                    "namespace": self.namespace,
                },
                "conf_items": conf_items,
                "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
                "confirm": DEFAULT_CONFIG_CONFIRM,
                "req_type": ReqType.SAVE_AND_PUBLISH,
                "bk_biz_id": self.bk_biz_id,
                "level_name": LevelName.CLUSTER,
                "level_value": cluster_map["domain_name"],
            }
        )
        # 备份相关的配置，需要单独写进去。只有cache类型的的集群，才会去修改fullbackup的参数
        if self.namespace in cache_cluster_type_list:
            if "backup_config" in cluster_map:
                if "cache_backup_mode" in cluster_map["backup_config"]:
                    set_backup_mode(
                        cluster_map["domain_name"],
                        self.bk_biz_id,
                        self.namespace,
                        cluster_map["backup_config"]["cache_backup_mode"],
                    )
        # 如果是主从模式，这个地方就需要回写密码配置
        if self.namespace == ClusterType.TendisRedisInstance.value:
            PayloadHandler.redis_save_password_by_domain(
                immute_domain=cluster_map["domain_name"],
                redis_password=cluster_map["pwd_conf"]["redis_pwd"],
                redis_proxy_password=cluster_map["pwd_conf"]["redis_pwd"],
                redis_proxy_admin_password=cluster_map["pwd_conf"]["redis_pwd"],
            )

        return data

    def delete_redis_config(self, cluster_map: dict):
        conf_items = [
            {"conf_name": conf_name, "op_type": OpType.REMOVE} for conf_name, _ in cluster_map["conf"].items()
        ]
        data = DBConfigApi.upsert_conf_item(
            {
                "conf_file_info": {
                    "conf_file": self.cluster["db_version"],
                    "conf_type": ConfigTypeEnum.DBConf,
                    "namespace": self.namespace,
                },
                "conf_items": conf_items,
                "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
                "confirm": DEFAULT_CONFIG_CONFIRM,
                "req_type": ReqType.SAVE_AND_PUBLISH,
                "bk_biz_id": self.bk_biz_id,
                "level_name": LevelName.CLUSTER,
                "level_value": self.cluster["domain_name"],
            }
        )
        return data

    @staticmethod
    def get_dbconfig_for_swap(
        bill_id: int,
        src_cluster_addr: str,
        dst_cluster_addr: str,
        bk_biz_id: str,
        cluster_domain: str,
        cluster_version: str,
        cluster_type: str,
        conf_type: str,
        data_type: str,
    ) -> dict:
        # 先从表中获取,如果获取不到,则从dbconfig中获取
        try:
            row = TbTendisDtsSwitchBackup.objects.get(
                bill_id=bill_id, src_cluster=src_cluster_addr, dst_cluster=dst_cluster_addr, data_type=data_type
            )
            if row.data:
                return json.loads(row.data)
        except TbTendisDtsSwitchBackup.DoesNotExist:
            pass
        # 从dbconfig中获取,然后保存到表中,便于重试
        resp = DBConfigApi.query_conf_item(
            params={
                "bk_biz_id": str(bk_biz_id),
                "level_name": LevelName.CLUSTER,
                "level_value": cluster_domain,
                "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
                "conf_file": cluster_version,
                "conf_type": conf_type,
                "namespace": cluster_type,
                "format": FormatType.MAP,
            }
        )
        row = TbTendisDtsSwitchBackup()
        row.bill_id = bill_id
        row.src_cluster = src_cluster_addr
        row.dst_cluster = dst_cluster_addr
        row.data_type = data_type
        row.data = json.dumps(resp)
        row.save()
        return resp

    @staticmethod
    def redis_conf_names_by_cluster_type(
        cluster_type: str,
        cluster_version: str,
        target_cluster_type: str = None,
        target_version: str = None,
    ) -> list[str] | None:
        """
        fix:
            1、如果类型变更，ssd->cache，只继承特地item
            2、如果类型不变，且为版本降级，只继承特地item
            3、如果类型不变，且为版本升级，需要继承低版本所有item

        Args:
            cluster_type: 源集群类型
            cluster_version: 源集群版本
            target_cluster_type: 目标集群类型（可选，用于判断类型是否变更）
            target_version: 目标版本（可选，用于判断版本升级/降级）

        Returns:
            配置项名称列表。如果返回 None，表示需要继承所有配置项（版本升级场景）
        """
        from backend.flow.utils.redis.redis_util import version_ge

        # 判断是否为版本升级场景. 同 major(相等)也走全量 plat schema, 不能掉进只继承
        # maxmemory/databases 的降级分支, 否则 actuator 会用空壳配置覆盖 redis.conf.
        is_version_upgrade = bool(target_version) and version_ge(target_version, cluster_version)

        # 判断类型是否变更
        type_changed = target_cluster_type and target_cluster_type != cluster_type

        # 场景3：类型不变且版本升级，返回None表示需要继承所有配置项
        if not type_changed and is_version_upgrade:
            return None, target_version

        # 场景1和2：类型变更或版本降级，只继承特定配置项
        conf_names: list = []
        if (
            is_redis_instance_type(cluster_type) and cluster_version != RedisVersion.Redis20
        ) or is_tendisplus_instance_type(cluster_type):
            conf_names.append("cluster-enabled")
        if is_redis_instance_type(cluster_type) or is_tendisssd_instance_type(cluster_type):
            conf_names.append("maxmemory")
        # 只有主从版会改 databases; Predixy/Twemproxy 等 plat 常是 {{databases}}, 不能当客制项继承
        if cluster_type == ClusterType.TendisRedisInstance:
            conf_names.append("databases")
        return conf_names, None

    # Redis 5.0+ 将 slave-* 配置项重命名为 replica-*（新增配置项名不在此列，因为新老版本都识别新名）
    _REDIS_5_LEGACY_CONF_NAME_MAP = {
        "slave-lazy-flush": "replica-lazy-flush",
    }

    # Valkey-8.0 相比 Redis-7.4，将部分 slave-*/ziplist-* 遗留配置项重命名为 replica-*/listpack-*
    # 迁移/升级到 Valkey 时，若源端仍使用旧名，需要转换为 Valkey 认识的新名，否则配置会丢失
    # 注：该映射与源版本无关，只要 conf_name 命中即替换，因此 Redis-4/5/6/7.x 等更早版本
    # 直接跨版本升级到 Valkey-8/Valkey-9 时同样适用（这些旧配置名从 Redis-4 起就未变过）
    _VALKEY_8_LEGACY_CONF_NAME_MAP = {
        "slave-priority": "replica-priority",
        "slave-read-only": "replica-read-only",
        "slave-serve-stale-data": "replica-serve-stale-data",
        "slave-lazy-flush": "replica-lazy-flush",
        "cluster-slave-no-failover": "cluster-replica-no-failover",
        "cluster-slave-validity-factor": "cluster-replica-validity-factor",
        "hash-max-ziplist-entries": "hash-max-listpack-entries",
        "hash-max-ziplist-value": "hash-max-listpack-value",
        "list-max-ziplist-size": "list-max-listpack-size",
        "zset-max-ziplist-entries": "zset-max-listpack-entries",
        "zset-max-ziplist-value": "zset-max-listpack-value",
    }

    # Valkey-9.0 相比 Valkey-8.0，新增 commandlog-* 配置项替代原 slowlog-* 配置项
    # （官方 valkey.conf 说明：slowlog-log-slower-than/slowlog-max-len 仍支持但已 deprecated，
    #  推荐使用 commandlog-execution-slower-than/commandlog-slow-execution-max-len）
    # 迁移/升级到 Valkey-9+ 时，若源端仍使用旧名，需要转换为 Valkey-9 推荐的新名，否则配置会丢失
    # 注：判断条件只依赖 target_version，与源版本无关，故 Redis-4 等更早版本直接升级到
    # Valkey-9 时，会先命中 _VALKEY_8_LEGACY_CONF_NAME_MAP（slave-*/ziplist-*），
    # 再命中本映射（slowlog-*），两者不冲突，可叠加生效
    _VALKEY_9_LEGACY_CONF_NAME_MAP = {
        "slowlog-log-slower-than": "commandlog-execution-slower-than",
        "slowlog-max-len": "commandlog-slow-execution-max-len",
    }

    def _replace_legacy_conf_name(self, conf_name: str, target_version: str = None) -> str:
        """
        替换旧版本配置项名称为新版本配置项名称

        Args:
            conf_name: 配置项名称
            target_version: 目标版本（可选）

        Returns:
            替换后的配置项名称
        """
        from backend.flow.utils.redis.redis_util import version_ge

        if not target_version:
            return conf_name

        # 目标为 Valkey：将 Redis 遗留的 slave-*/ziplist-* 配置项名替换为 Valkey 的 replica-*/listpack-* 新名
        if target_version.startswith("Valkey") and conf_name in self._VALKEY_8_LEGACY_CONF_NAME_MAP:
            return self._VALKEY_8_LEGACY_CONF_NAME_MAP[conf_name]

        # 目标为 Valkey-9+：将 slowlog-* 配置项重命名为 commandlog-* 新名
        if (
            target_version.startswith("Valkey")
            and version_ge(target_version, "9")
            and conf_name in self._VALKEY_9_LEGACY_CONF_NAME_MAP
        ):
            return self._VALKEY_9_LEGACY_CONF_NAME_MAP[conf_name]

        # 目标为 Redis 5.0+：将 slave-* 配置项重命名为 replica-*
        if (
            target_version.startswith("Redis")
            and version_ge(target_version, "5")
            and conf_name in self._REDIS_5_LEGACY_CONF_NAME_MAP
        ):
            return self._REDIS_5_LEGACY_CONF_NAME_MAP[conf_name]

        return conf_name

    def dts_swap_redis_config(self, cluster_map: dict):
        """交换源集群和目标集群的redis配置"""
        logger.info(_("开始交换源集群和目标集群的redis配置"))

        bill_id = cluster_map["bill_id"]
        src_cluster_addr = cluster_map["src_cluster_domain"] + IP_PORT_DIVIDER + str(cluster_map["src_cluster_port"])
        dst_cluster_addr = cluster_map["dst_cluster_domain"] + IP_PORT_DIVIDER + str(cluster_map["dst_cluster_port"])
        bk_biz_id = cluster_map["bk_biz_id"]
        conf_type = ConfigTypeEnum.DBConf

        logger.info(_("获取源集群:{} redis配置").format(cluster_map["src_cluster_domain"]))
        data_type = "src_dbconf"
        src_resp = self.get_dbconfig_for_swap(
            bill_id,
            src_cluster_addr,
            dst_cluster_addr,
            bk_biz_id,
            cluster_map["src_cluster_domain"],
            cluster_map["src_cluster_version"],
            cluster_map["src_cluster_type"],
            conf_type,
            data_type,
        )

        src_conf_result = self.redis_conf_names_by_cluster_type(
            cluster_map["src_cluster_type"],
            cluster_map["src_cluster_version"],
            target_cluster_type=cluster_map["dst_cluster_type"],
            target_version=cluster_map["dst_cluster_version"],
        )
        # 返回值为元组 (conf_names, target_version_for_rename)
        src_conf_names, src_target_version = (
            src_conf_result if isinstance(src_conf_result, tuple) else (src_conf_result, None)
        )
        # 如果返回None，表示需要继承所有配置项
        if src_conf_names is None:
            src_conf_names = list(src_resp["content"].keys())
        src_conf_items = []
        for conf_name in src_conf_names:
            if conf_name in src_resp["content"]:
                # 场景3下，如果目标版本>=5，需要将slave-lazy-flush替换为replica-lazy-flush
                new_conf_name = self._replace_legacy_conf_name(conf_name, src_target_version)
                src_conf_items.append(
                    {
                        "conf_name": new_conf_name,
                        "conf_value": src_resp["content"][conf_name],
                        "op_type": OpType.UPDATE,
                    }
                )

        logger.info(_("获取目标集群:{} redis配置").format(cluster_map["dst_cluster_domain"]))
        data_type = "dst_dbconf"
        dst_resp = self.get_dbconfig_for_swap(
            bill_id,
            src_cluster_addr,
            dst_cluster_addr,
            bk_biz_id,
            cluster_map["dst_cluster_domain"],
            cluster_map["dst_cluster_version"],
            cluster_map["dst_cluster_type"],
            conf_type,
            data_type,
        )

        dst_conf_result = self.redis_conf_names_by_cluster_type(
            cluster_map["dst_cluster_type"],
            cluster_map["dst_cluster_version"],
            target_cluster_type=cluster_map["src_cluster_type"],
            target_version=cluster_map["src_cluster_version"],
        )
        # 返回值为元组 (conf_names, target_version_for_rename)
        dst_conf_names, dst_target_version = (
            dst_conf_result if isinstance(dst_conf_result, tuple) else (dst_conf_result, None)
        )
        # 如果返回None，表示需要继承所有配置项
        if dst_conf_names is None:
            dst_conf_names = list(dst_resp["content"].keys())
        dst_conf_items = []
        for conf_name in dst_conf_names:
            if conf_name in dst_resp["content"]:
                # 场景3下，如果目标版本>=5，需要将slave-lazy-flush替换为replica-lazy-flush
                new_conf_name = self._replace_legacy_conf_name(conf_name, dst_target_version)
                dst_conf_items.append(
                    {
                        "conf_name": new_conf_name,
                        "conf_value": dst_resp["content"][conf_name],
                        "op_type": OpType.UPDATE,
                    }
                )

        upsert_param = {
            "conf_file_info": {
                "conf_file": "",  # 需要替换成真实值
                "conf_type": ConfigTypeEnum.DBConf,
                "namespace": "",  # 需要替换成真实值
            },
            "conf_items": [],  # 需要替换成真实值
            "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
            "confirm": DEFAULT_CONFIG_CONFIRM,
            "req_type": ReqType.SAVE_AND_PUBLISH,
            "bk_biz_id": str(cluster_map["bk_biz_id"]),
            "level_name": LevelName.CLUSTER,
            "level_value": "",  # 需要替换成真实值
        }

        if cluster_map["src_cluster_type"] != cluster_map["dst_cluster_type"]:
            # 源集群、目标集群类型有变化, 先删除原有的配置,再更新配置,避免残留
            src_remove_items = [{"conf_name": conf_name, "op_type": OpType.REMOVE} for conf_name in src_conf_names]
            upsert_param["conf_file_info"]["namespace"] = cluster_map["src_cluster_type"]
            upsert_param["conf_file_info"]["conf_file"] = cluster_map["src_cluster_version"]
            upsert_param["conf_items"] = src_remove_items
            upsert_param["level_value"] = cluster_map["src_cluster_domain"]
            logger.info(_("删除源集群:{} redis配置,upsert_param:{}".format(cluster_map["src_cluster_domain"], upsert_param)))
            DBConfigApi.upsert_conf_item(upsert_param)

            dst_remove_items = [{"conf_name": conf_name, "op_type": OpType.REMOVE} for conf_name in dst_conf_names]
            upsert_param["conf_file_info"]["namespace"] = cluster_map["dst_cluster_type"]
            upsert_param["conf_file_info"]["conf_file"] = cluster_map["dst_cluster_version"]
            upsert_param["conf_items"] = dst_remove_items
            upsert_param["level_value"] = cluster_map["dst_cluster_domain"]
            logger.info(_("删除目标集群:{} redis配置,upsert_param:{}").format(cluster_map["dst_cluster_domain"], upsert_param))
            DBConfigApi.upsert_conf_item(upsert_param)
            time.sleep(2)
        # 源集群 写入目标集群的配置,除了 dst_conf_items 以外,其他conf_items基本用默认值
        upsert_param["conf_file_info"]["namespace"] = cluster_map["dst_cluster_type"]
        upsert_param["conf_file_info"]["conf_file"] = cluster_map["dst_cluster_version"]
        upsert_param["conf_items"] = dst_conf_items
        upsert_param["level_value"] = cluster_map["src_cluster_domain"]
        logger.info(_("更新源集群redis配置 为 目标集群的配置,upsert_param:{}".format(upsert_param)))
        DBConfigApi.upsert_conf_item(upsert_param)
        # 目标集群 写入源集群的配置,除了 src_conf_items 以外,其他conf_items基本用默认值
        upsert_param["conf_file_info"]["namespace"] = cluster_map["src_cluster_type"]
        upsert_param["conf_file_info"]["conf_file"] = cluster_map["src_cluster_version"]
        upsert_param["conf_items"] = src_conf_items
        upsert_param["level_value"] = cluster_map["dst_cluster_domain"]
        logger.info(_("更新目标集群redis配置 为 源集群的配置,upsert_param:{}".format(upsert_param)))
        DBConfigApi.upsert_conf_item(upsert_param)

        # 交换源集群和目标集群的redis 密码,proxy密码不会变化
        src_passwd_ret = PayloadHandler.redis_get_password_by_domain(cluster_map["src_cluster_domain"])
        dst_passwd_ret = PayloadHandler.redis_get_password_by_domain(cluster_map["dst_cluster_domain"])
        PayloadHandler.redis_save_password_by_domain(
            immute_domain=cluster_map["src_cluster_domain"],
            redis_password=dst_passwd_ret.get("redis_password"),
        )
        PayloadHandler.redis_save_password_by_domain(
            immute_domain=cluster_map["dst_cluster_domain"],
            redis_password=src_passwd_ret.get("redis_password"),
        )

    def delete_proxy_config(self, cluster_map: dict):
        conf_items = [
            {"conf_name": conf_name, "op_type": OpType.REMOVE} for conf_name, _ in cluster_map["conf"].items()
        ]
        data = DBConfigApi.upsert_conf_item(
            {
                "conf_file_info": {
                    "conf_file": self.proxy_version,
                    "conf_type": ConfigTypeEnum.ProxyConf,
                    "namespace": self.namespace,
                },
                "conf_items": conf_items,
                "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
                "confirm": DEFAULT_CONFIG_CONFIRM,
                "req_type": ReqType.SAVE_AND_PUBLISH,
                "bk_biz_id": self.bk_biz_id,
                "level_name": LevelName.CLUSTER,
                "level_value": self.cluster["domain_name"],
            }
        )
        return data

    def __get_cluster_config(self, bk_biz_id: int, domain_name: str, db_version: str, conf_type: str) -> Any:
        """
        获取已部署的实例配置
        """
        passwd_ret = PayloadHandler.redis_get_password_by_domain(domain_name)
        data = DBConfigApi.query_conf_item(
            params={
                "bk_biz_id": str(bk_biz_id),
                "level_name": LevelName.CLUSTER,
                "level_value": domain_name,
                "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
                "conf_file": db_version,
                "conf_type": conf_type,
                "namespace": self.namespace,
                "format": FormatType.MAP,
            }
        )
        if conf_type == ConfigTypeEnum.ProxyConf.value:
            data["content"]["redis_password"] = passwd_ret.get("redis_password")
            data["content"]["password"] = passwd_ret.get("redis_proxy_password")
            data["content"]["redis_proxy_admin_password"] = passwd_ret.get("redis_proxy_admin_password")
        elif conf_type == ConfigTypeEnum.DBConf.value:
            data["content"]["requirepass"] = passwd_ret.get("redis_password")

        return data["content"]

    @staticmethod
    def __get_cluster_config_by_plan(plan: RollbackPlan, conf_file: str, conf_type: str) -> Any:
        """Fetch source cluster DBConfig and passwords from plan metadata without querying db_meta.Cluster."""
        passwd_ret = PayloadHandler.redis_get_password_by_cluster_meta(
            cluster_id=plan.cluster_id,
            bk_cloud_id=plan.bk_cloud_id,
            bk_biz_id=plan.bk_biz_id,
            immute_domain=plan.immute_domain,
            cluster_type=plan.cluster_type,
            major_version=plan.db_version,
        )
        data = DBConfigApi.query_conf_item(
            params={
                "bk_biz_id": str(plan.bk_biz_id),
                "level_name": LevelName.CLUSTER,
                "level_value": plan.immute_domain,
                "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
                "conf_file": conf_file,
                "conf_type": conf_type,
                "namespace": plan.cluster_type,
                "format": FormatType.MAP,
            }
        )
        content = (data or {}).get("content") or {}
        if conf_type == ConfigTypeEnum.ProxyConf.value:
            content["redis_password"] = passwd_ret.get("redis_password") or ""
            content["password"] = passwd_ret.get("redis_proxy_password") or ""
            content["redis_proxy_admin_password"] = passwd_ret.get("redis_proxy_admin_password") or ""
        elif conf_type == ConfigTypeEnum.DBConf.value:
            content["requirepass"] = passwd_ret.get("redis_password") or ""

        return content

    def update_cluster_password(self, cluster_map: dict) -> Any:
        # 密码随机化
        PayloadHandler.redis_save_password_by_domain(
            immute_domain=cluster_map["domain_name"],
            redis_password=cluster_map["pwd_conf"]["redis_pwd"],
            redis_proxy_password=cluster_map["pwd_conf"]["proxy_pwd"],
            redis_proxy_admin_password=cluster_map["pwd_conf"]["proxy_admin_pwd"],
        )

    def set_proxy_config(self, cluster_map: dict) -> Any:
        """
        集群初始化的时候twemproxy没做变动，直接写入集群就OK
        """
        # 密码随机化
        PayloadHandler.redis_save_password_by_domain(
            immute_domain=cluster_map["domain_name"],
            redis_password=cluster_map["pwd_conf"]["redis_pwd"],
            redis_proxy_password=cluster_map["pwd_conf"]["proxy_pwd"],
            redis_proxy_admin_password=cluster_map["pwd_conf"]["proxy_admin_pwd"],
        )

        conf_items = []
        for conf_name, conf_value in cluster_map["conf"].items():
            conf_items.append({"conf_name": conf_name, "conf_value": conf_value, "op_type": OpType.UPDATE})
        data = DBConfigApi.upsert_conf_item(
            {
                "conf_file_info": {
                    "conf_file": self.proxy_version,
                    "conf_type": ConfigTypeEnum.ProxyConf,
                    "namespace": self.namespace,
                },
                "conf_items": conf_items,
                "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
                "confirm": DEFAULT_CONFIG_CONFIRM,
                "req_type": ReqType.SAVE_AND_PUBLISH,
                "bk_biz_id": self.bk_biz_id,
                "level_name": LevelName.CLUSTER,
                "level_value": cluster_map["domain_name"],
            }
        )
        return data

    def dts_swap_proxy_config(self, cluster_map: dict) -> Any:
        """
        交换源集群和目标集群 dbconfig 中的proxy版本信息,有可能 twemproxy集群 切换到 predixy集群
        """
        src_proxy_conf_names = ["port"]
        dst_proxy_conf_names = ["port"]

        # 如果类型相同, 需要处理的就是 twemproxy hash_tag:
        # - 都是twemproxy类型且 hash_tag 不同，需要交换一下，其他的端口这些都不用管;
        # - 都是predixy类型完全没有需要变化的，如果实在要变化，也应该是目的集群跟着原集群的变;
        # 如果类型不同, 主要处理的就是集群类型、proxy版本这些，同时保留port不变:
        # - twemproxy 变成 predixy类型，先删除 twemproxy的配置，然后插入predixy配置;
        # - predixy 变成 twemproxy 类型，先删除predixy 配置，然后插入twemproxy的配置, twemproxy hash_tag默认开启满足预期;
        logger.info(_("交换源集群和目标集群 dbconfig 中的proxy版本信息"))

        bill_id = cluster_map["bill_id"]
        src_cluster_addr = cluster_map["src_cluster_domain"] + IP_PORT_DIVIDER + str(cluster_map["src_cluster_port"])
        dst_cluster_addr = cluster_map["dst_cluster_domain"] + IP_PORT_DIVIDER + str(cluster_map["dst_cluster_port"])
        bk_biz_id = str(cluster_map["bk_biz_id"])
        conf_type = ConfigTypeEnum.ProxyConf

        logger.info(_("获取源集群:{} proxy配置").format(cluster_map["src_cluster_domain"]))
        data_type = "src_proxyconf"
        src_resp = self.get_dbconfig_for_swap(
            bill_id,
            src_cluster_addr,
            dst_cluster_addr,
            bk_biz_id,
            cluster_map["src_cluster_domain"],
            cluster_map["src_proxy_version"],
            cluster_map["src_cluster_type"],
            conf_type,
            data_type,
        )
        logger.info(_("获取目标集群:{} proxy配置").format(cluster_map["dst_cluster_domain"]))
        data_type = "dst_proxyconf"
        dst_resp = self.get_dbconfig_for_swap(
            bill_id,
            src_cluster_addr,
            dst_cluster_addr,
            bk_biz_id,
            cluster_map["dst_cluster_domain"],
            cluster_map["dst_proxy_version"],
            cluster_map["dst_cluster_type"],
            conf_type,
            data_type,
        )
        # src_conf_upsert_items 目前赋值的是源集群中不能更改的项,如port不能变
        src_conf_upsert_items = []
        for conf_name in src_proxy_conf_names:
            src_conf_upsert_items.append(
                {"conf_name": conf_name, "conf_value": src_resp["content"][conf_name], "op_type": OpType.UPDATE}
            )
        # dst_conf_upsert_items 目前赋值的是目的集群中不能更改的项,如port不能变
        dst_conf_upsert_items = []
        for conf_name in dst_proxy_conf_names:
            dst_conf_upsert_items.append(
                {"conf_name": conf_name, "conf_value": dst_resp["content"][conf_name], "op_type": OpType.UPDATE}
            )
        # 如果集群类型相同
        if cluster_map["src_cluster_type"] == cluster_map["dst_cluster_type"]:
            # 如果都是predixy类型的集群,直接返回
            if is_predixy_proxy_type(cluster_map["src_cluster_type"]):
                return
            elif is_twemproxy_proxy_type(cluster_map["src_cluster_type"]):
                # 如果都是twemproxy类型且 hash_tag 相同,直接返回
                if src_resp["content"]["hash_tag"] == dst_resp["content"]["hash_tag"]:
                    return
        # 如果都是twemproxy类型集群 且 hash_tag 不同,则需要交换一下
        if is_twemproxy_proxy_type(cluster_map["src_cluster_type"]) and is_twemproxy_proxy_type(
            cluster_map["dst_cluster_type"]
        ):
            if src_resp["content"]["hash_tag"] != dst_resp["content"]["hash_tag"]:
                src_conf_upsert_items.append(
                    {"conf_name": "hash_tag", "conf_value": dst_resp["content"]["hash_tag"], "op_type": OpType.UPDATE}
                )
                dst_conf_upsert_items.append(
                    {"conf_name": "hash_tag", "conf_value": src_resp["content"]["hash_tag"], "op_type": OpType.UPDATE}
                )

        logger.info(_("src_conf_upsert_items==>{}".format(src_conf_upsert_items)))
        logger.info(_("dst_conf_upsert_items==>{}".format(dst_conf_upsert_items)))

        upsert_param = {
            "conf_file_info": {
                "conf_file": "",  # 需要替换成真实值
                "conf_type": ConfigTypeEnum.ProxyConf,
                "namespace": "",  # 需要替换成真实值
            },
            "conf_items": [],  # 需要替换成真实值
            "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
            "confirm": DEFAULT_CONFIG_CONFIRM,
            "req_type": ReqType.SAVE_AND_PUBLISH,
            "bk_biz_id": str(cluster_map["bk_biz_id"]),
            "level_name": LevelName.CLUSTER,
            "level_value": "",  # 需要替换成真实值
        }

        if cluster_map["src_cluster_type"] != cluster_map["dst_cluster_type"]:
            # 如果集群类型不同,才需要删除原有dbconfig中proxy配置
            remove_items = []
            for conf_name in src_proxy_conf_names:
                remove_items.append({"conf_name": conf_name, "op_type": OpType.REMOVE})
            # 删除源集群的proxy配置
            src_remove_param = copy.deepcopy(upsert_param)
            src_remove_param["conf_file_info"]["conf_file"] = cluster_map["src_proxy_version"]
            src_remove_param["conf_file_info"]["namespace"] = cluster_map["src_cluster_type"]
            src_remove_param["conf_items"] = remove_items
            src_remove_param["level_value"] = cluster_map["src_cluster_domain"]
            logger.info(
                _("删除源集群:{} proxy配置,src_remove_param:{}").format(cluster_map["src_cluster_domain"], src_remove_param)
            )
            DBConfigApi.upsert_conf_item(src_remove_param)

            remove_items = []
            for conf_name in dst_proxy_conf_names:
                remove_items.append({"conf_name": conf_name, "op_type": OpType.REMOVE})
            # 删除目标集群的proxy配置
            dst_remove_param = copy.deepcopy(upsert_param)
            dst_remove_param["conf_file_info"]["conf_file"] = cluster_map["dst_proxy_version"]
            dst_remove_param["conf_file_info"]["namespace"] = cluster_map["dst_cluster_type"]
            dst_remove_param["conf_items"] = remove_items
            dst_remove_param["level_value"] = cluster_map["dst_cluster_domain"]
            logger.info(
                _("删除目标集群:{} proxy配置,dst_remove_param:{}").format(cluster_map["dst_cluster_domain"], dst_remove_param)
            )
            DBConfigApi.upsert_conf_item(dst_remove_param)

        # 更新源集群的proxy版本、集群类型等信息
        src_upsert_param = copy.deepcopy(upsert_param)
        src_upsert_param["conf_file_info"]["conf_file"] = cluster_map["dst_proxy_version"]
        src_upsert_param["conf_file_info"]["namespace"] = cluster_map["dst_cluster_type"]
        src_upsert_param["conf_items"] = src_conf_upsert_items
        src_upsert_param["level_value"] = cluster_map["src_cluster_domain"]
        logger.info(
            _("更新源集群:{} dbconfig 中proxy版本等信息,src_upsert_param:{}").format(
                cluster_map["src_cluster_domain"], src_upsert_param
            )
        )
        DBConfigApi.upsert_conf_item(src_upsert_param)

        # 更新目的集群的proxy版本、集群类型等信息
        dst_upsert_param = copy.deepcopy(upsert_param)
        dst_upsert_param["conf_file_info"]["conf_file"] = cluster_map["src_proxy_version"]
        dst_upsert_param["conf_file_info"]["namespace"] = cluster_map["src_cluster_type"]
        dst_upsert_param["conf_items"] = dst_conf_upsert_items
        dst_upsert_param["level_value"] = cluster_map["dst_cluster_domain"]
        logger.info(
            _("更新目标集群:{} dbconfig 中proxy版本等信息,dst_upsert_param:{}").format(
                cluster_map["dst_cluster_domain"], dst_upsert_param
            )
        )
        DBConfigApi.upsert_conf_item(dst_upsert_param)

    def get_sys_init_payload(self, **kwargs) -> dict:
        """
        初始化机器
        """
        redis_os_account = PayloadHandler.redis_get_os_account()
        return {
            "db_type": DBActuatorTypeEnum.Default.value,
            "action": RedisActuatorActionEnum.Sysinit.value,
            "payload": {"user": redis_os_account["os_user"], "password": redis_os_account["os_password"]},
        }

    # proxy重启， proxy 复用
    def proxy_reuse_payload(self, **kwargs) -> dict:
        params, payload, proxy_version = (
            kwargs["params"],
            {},
            ConfigFileEnum.Predixy.value,
        )
        cluster = Cluster.objects.get(id=params["cluster_id"])
        self.bk_biz_id, self.namespace = str(cluster.bk_biz_id), cluster.cluster_type
        if is_twemproxy_proxy_type(cluster.cluster_type):
            proxy_version = ConfigFileEnum.Twemproxy.value
        proxy_config = self.__get_cluster_config(
            bk_biz_id=cluster.bk_biz_id,
            domain_name=cluster.immute_domain,
            db_version=proxy_version,
            conf_type=ConfigTypeEnum.ProxyConf.value,
        )

        cluster_info = metaApi.cluster.nosqlcomm.other.get_cluster_detail(cluster_id=cluster.id)[0]
        servers = cal_proxy_servers(
            cluster.cluster_type, cluster.name, cluster_info["redis_master_set"], cluster_info["redis_slave_set"]
        )

        # 从dbconfig中获取load_modules
        module_rows = get_cluster_redis_modules_detail(cluster_id=cluster.id)
        load_modules = [module_row["module_name"] for module_row in module_rows]

        payload.update(
            {
                "ip": params["proxy_ip"],
                "port": params["proxy_port"],
                "reuse": params.get("proxy_reuse", False),
                "cluster_type": cluster.cluster_type,
                "password": proxy_config["password"],
                "redis_password": proxy_config["redis_password"],
                "twemproxy_confies": {},
                "predixy_confies": {},
            }
        )
        logger.info("cluster: {}, reuse proxy: {} ;payload: {}".format(cluster.immute_domain, params, payload))

        if cluster.cluster_type in [
            ClusterType.TendisTwemproxyRedisInstance.value,
            ClusterType.TwemproxyTendisSSDInstance.value,
        ]:
            payload["twemproxy_confies"] = {
                "conf_configs": proxy_config,
                "servers": servers,
            }
        else:
            payload["predixy_confies"] = {
                "predixyadminpasswd": proxy_config.get("redis_proxy_admin_password", proxy_config["password"]),
                "servers": servers,
                "load_modules": load_modules,
                "dbconfig": proxy_config,
            }

        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.PROXY_REUSE.value,
            "payload": payload,
        }

    def get_install_predixy_payload(self, **kwargs) -> dict:
        self.proxy_pkg = get_redis_package_v2_release(
            pkg_type=MediumEnum.Predixy, series=PredixyVersion.PredixyLatest.value
        )
        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorTypeEnum.Predixy.value + "_" + RedisActuatorActionEnum.Install.value,
            "payload": {
                "dbconfig": self.init_proxy_config,
                "mediapkg": {
                    "pkg": self.proxy_pkg.name,
                    "pkg_md5": self.proxy_pkg.md5,
                },
            },
        }

    def __get_proxy_servers(self, **kwargs) -> list:
        # self.cluster is frozen at "初始化配置"; servers set on later nodes only arrive via params.
        params = kwargs.get("params") or {}
        if "servers" in params:
            return params["servers"]
        return self.cluster["servers"]

    def _get_rollback_proxy_config(self, **kwargs) -> dict:
        """Resolve proxy config for rollback temp clusters.

        v2 passes ``temp_password_plan_id`` so config and passwords are read via RollbackPlan metadata
        (no live db_meta.Cluster lookup) and derived into temp passwords; v1 keeps its original domain lookup.
        """
        plan_id = (kwargs.get("params") or {}).get("temp_password_plan_id")
        if plan_id:
            plan = RollbackPlan.load(plan_id)
            proxy_config = self.__get_cluster_config_by_plan(plan, self.proxy_version, ConfigTypeEnum.ProxyConf)
            return with_temp_passwords(proxy_config, plan_id)
        return self.__get_cluster_config(
            self.cluster["bk_biz_id"], self.cluster["domain_name"], self.proxy_version, ConfigTypeEnum.ProxyConf
        )

    def rollback_predixy_payload(self, **kwargs) -> dict:
        """Installs predixy for a rollback temp cluster (v1 REDIS_DATA_STRUCTURE, v2 REDIS_ROLLBACK).

        Port and passwords come from the source cluster's config; `servers` is passed by the calling
        node via `params`. Proxy scale-out uses `get_install_predixy_payload` instead.
        """
        self.proxy_pkg = get_redis_package_v2_release(
            pkg_type=MediumEnum.Predixy, series=PredixyVersion.PredixyLatest.value
        )
        proxy_config = self._get_rollback_proxy_config(**kwargs)

        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorTypeEnum.Predixy.value + "_" + RedisActuatorActionEnum.Install.value,
            "payload": {
                "ip": kwargs["ip"],
                "port": self.cluster["proxy_port"],
                "predixypasswd": proxy_config.get("password") or "",
                "predixyadminpasswd": proxy_config.get("redis_proxy_admin_password")
                or proxy_config.get("password")
                or "",
                "redispasswd": proxy_config.get("redis_password") or "",
                "servers": self.__get_proxy_servers(**kwargs),
                "dbconfig": proxy_config,
                "mediapkg": {
                    "pkg": self.proxy_pkg.name,
                    "pkg_md5": self.proxy_pkg.md5,
                },
            },
        }

    def get_install_twemproxy_payload(self, **kwargs) -> dict:
        """
        初始化twemproxy
        """
        self.proxy_pkg = get_redis_package_v2_release(
            pkg_type=MediumEnum.Twemproxy, series=TwemproxyVersion.TwemproxyLatest.value
        )

        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorTypeEnum.Twemproxy.value + "_" + RedisActuatorActionEnum.Install.value,
            "payload": {
                "pkg": self.proxy_pkg.name,
                "pkg_md5": self.proxy_pkg.md5,
                "data_dirs": ConfigDefaultEnum.DATA_DIRS,
                "conf_configs": self.init_proxy_config,
            },
        }

    def rollback_twemproxy_payload(self, **kwargs) -> dict:
        """Installs twemproxy for a rollback temp cluster (v1 REDIS_DATA_STRUCTURE, v2 REDIS_ROLLBACK).

        Port and passwords come from the source cluster's config; `servers` is passed by the calling
        node via `params`. Proxy scale-out uses `get_install_twemproxy_payload` instead.
        """
        self.proxy_pkg = get_redis_package_v2_release(
            pkg_type=MediumEnum.Twemproxy, series=TwemproxyVersion.TwemproxyLatest.value
        )
        proxy_config = self._get_rollback_proxy_config(**kwargs)

        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorTypeEnum.Twemproxy.value + "_" + RedisActuatorActionEnum.Install.value,
            "payload": {
                "pkg": self.proxy_pkg.name,
                "pkg_md5": self.proxy_pkg.md5,
                "redis_password": proxy_config.get("redis_password") or "",
                "password": proxy_config.get("password") or "",
                "port": self.cluster["proxy_port"],
                "data_dirs": ConfigDefaultEnum.DATA_DIRS,
                "db_type": self.cluster["cluster_type"],
                "conf_configs": proxy_config,
                # 以下为流程中需要补充的参数
                "ip": kwargs["ip"],
                "servers": self.__get_proxy_servers(**kwargs),
            },
        }

    # In-flight tickets resolve payload functions by their stored name; drop after one release.
    add_twemproxy_payload = rollback_twemproxy_payload
    add_predixy_payload = rollback_predixy_payload

    def get_install_redis_payload(self, **kwargs) -> dict:
        """
        安装redisredis
        """
        self.__get_redis_pkg(self.ticket_data["cluster_type"], self.ticket_data["db_version"])
        redis_conf = copy.deepcopy(self.init_redis_config)
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.Install.value,
            "payload": {
                "dbtoolspkg": {"pkg": self.tools_pkg.name, "pkg_md5": self.tools_pkg.md5},
                "pkg": self.redis_pkg.name,
                "pkg_md5": self.redis_pkg.md5,
                "password": self.ticket_data["redis_pwd"],
                "databases": self.ticket_data["databases"],
                "db_type": self.ticket_data["cluster_type"],
                "maxmemory": self.ticket_data["maxmemory"],
                "data_dirs": ConfigDefaultEnum.DATA_DIRS,
                "ports": [],
                "redis_conf_configs": redis_conf,
                "inst_num": self.ticket_data["shard_num"] // self.ticket_data["group_num"],
                # 以下为流程中需要补充的参数
                "ip": kwargs["ip"],
                "start_port": DEFAULT_REDIS_START_PORT,
            },
        }

    def get_slaveof_redis_payload(self, **kwargs) -> dict:
        """
        redis建立主从关系
        """
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.REPLICA_BATCH.value,
            "payload": {},
        }

    def get_clustermeet_slotsassign_payload(self, **kwargs) -> dict:
        """
        rediscluster 集群建立
        """
        params = kwargs["params"]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": RedisActuatorActionEnum.CLUSTER_MEET.value,
            "payload": {
                "password": params["password"],
                "slots_auto_assign": True,
            },
        }

    def keys_extract_payload(self, **kwargs) -> dict:
        """
        提取keys
        """
        ip = kwargs["ip"]

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Tendis.value + "_" + RedisActuatorActionEnum.KEYS_PATTERN.value,
            "payload": {
                "pkg": self.tools_pkg.name,
                "pkg_md5": self.tools_pkg.md5,
                "bk_biz_id": self.bk_biz_id,
                "path": self.cluster["path"],
                "domain": self.cluster["domain_name"],
                "key_white_regex": self.cluster["white_regex"],
                "key_black_regex": self.cluster["black_regex"],
                "ip": ip,
                "ports": self.cluster[ip],
                "fileserver": self.__get_fileserver(),
            },
        }

    def keys_delete_regex_payload(self, **kwargs) -> dict:
        """
        按正则删除keys
        """
        ip = kwargs["ip"]

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Tendis.value + "_" + RedisActuatorActionEnum.KEYS_DELETE_REGEX.value,
            "payload": {
                "pkg": self.tools_pkg.name,
                "pkg_md5": self.tools_pkg.md5,
                "bk_biz_id": self.bk_biz_id,
                "fileserver": self.__get_fileserver(),
                "path": self.cluster["path"],
                "domain": self.cluster["domain_name"],
                "key_white_regex": self.cluster["white_regex"],
                "key_black_regex": self.cluster["black_regex"],
                "ip": ip,
                "ports": self.cluster[ip],
                "is_keys_to_be_del": True,
                "delete_rate": int(self.global_config["delete_rate"]),
                "tendisplus_delete_rate": int(self.global_config["tendisplus_delete_rate"]),
                "ssd_delete_rate": int(self.global_config["tendisplus_delete_rate"]),
            },
        }

    def keys_delete_files_payload(self, **kwargs) -> dict:
        """
        按文件方式删除keys
        """
        proxy_config = self.__get_cluster_config(
            self.cluster["bk_biz_id"], self.cluster["domain_name"], self.proxy_version, ConfigTypeEnum.ProxyConf
        )

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Tendis.value + "_" + RedisActuatorActionEnum.KEYS_DELETE_FILES.value,
            "payload": {
                "pkg": self.tools_pkg.name,
                "pkg_md5": self.tools_pkg.md5,
                "bk_biz_id": self.bk_biz_id,
                "fileserver": self.__get_fileserver(),
                "path": self.cluster["path"],
                "domain": self.cluster["domain_name"],
                "delete_rate": int(self.global_config["delete_rate"]),
                "proxy_port": int(proxy_config["port"]),
                "proxy_password": proxy_config["password"],
                "tendis_type": self.cluster["cluster_type"],
                "tendisplus_delete_rate": int(self.global_config["tendisplus_delete_rate"]),
                "ssd_delete_rate": int(self.global_config["tendisplus_delete_rate"]),
            },
        }

    def redis_cluster_backup_payload(self, **kwargs) -> dict:
        """
        redis集群备份
        """
        ip = kwargs["ip"]
        if "params" in kwargs and "domain_name" in kwargs["params"]:
            domain_name = kwargs["params"]["domain_name"]
        else:
            domain_name = self.cluster["domain_name"]
        cluster = Cluster.objects.get(immute_domain=domain_name)
        # 优先使用指定的port，避免备份该IP上的所有端口
        if "port" in self.cluster:
            ports = [int(self.cluster["port"])]
        else:
            ports = self.cluster[ip]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.Backup.value,
            "payload": {
                "bk_biz_id": self.bk_biz_id,
                "bk_cloud_id": cluster.bk_cloud_id,
                "ip": ip,
                "ports": ports,
                "backup_type": self.cluster["backup_type"],
                "domain": domain_name,
                "without_to_backup_sys": not BACKUP_SYS_STATUS,
                "backup_client_storage_type": "",  # 留空,使用系统默认
                "backup_identify": self.cluster.get("backup_identify", ""),  # 新参数，一次备份的整体标识
            },
        }

    def proxy_operate_payload(self, **kwargs) -> dict:
        """
        proxy启停、下架
        """
        action = ""
        if self.cluster["cluster_type"] in twemproxy_cluster_type_list:
            action = DBActuatorTypeEnum.Twemproxy.value + "_" + RedisActuatorActionEnum.Operate.value
        elif self.cluster["cluster_type"] in predixy_cluster_type_list:
            action = DBActuatorTypeEnum.Predixy.value + "_" + RedisActuatorActionEnum.Operate.value
        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": action,
            "payload": {},
        }

    def __is_all_instances_shutdown(self, ip: str, port: list) -> bool:
        """
        判断所有实例是否都已经下架
        """
        insts = StorageInstance.objects.filter(machine__ip=ip)
        for inst in insts:
            if inst.port not in port:
                return False
        return True

    def redis_shutdown_payload(self, **kwargs) -> dict:
        """
        redis下架
        """
        ip = kwargs["ip"]
        ports = self.cluster[ip]
        params = kwargs.get("params", {})
        is_cluster_shutdown = params.get("is_cluster_shutdown", False)

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.Shutdown.value,
            "payload": {
                "ip": ip,
                "ports": ports,
                "is_all_instances_shutdown": self.__is_all_instances_shutdown(ip, ports),
                "is_cluster_shutdown": is_cluster_shutdown,
            },
        }

    def redis_flush_data_payload(self, **kwargs) -> dict:
        """
        redis清档
        """
        ip = kwargs["ip"]
        params = kwargs["params"]
        domain_name = params.get("domain_name", self.cluster.get("domain_name", ""))
        cluster_type = params.get("cluster_type", self.cluster.get("cluster_type", ""))
        ports = params.get("ports", self.cluster.get(ip, []))
        force = params.get("force", self.cluster.get("force", False))
        db_list = params.get("db_list", self.cluster.get("db_list", [0]))
        flushall = params.get("flushall", self.cluster.get("flushall", True))

        passwd_ret = PayloadHandler.redis_get_password_by_domain(domain_name)
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.FlushData.value,
            "payload": {
                "ip": ip,
                "db_type": cluster_type,
                "ports": ports,
                "is_force": force,
                "password": passwd_ret.get("redis_password"),
                "db_list": db_list,
                "is_flush_all": flushall,
            },
        }

    def redis_reupload_old_backup_records_payload(self, **kwargs) -> dict:
        """
        重新上传旧备份记录
        """
        params = kwargs["params"]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.REUPLOAD_OLD_BACKUP_RECORDS.value,
            "payload": {
                "bk_biz_id": params["bk_biz_id"],
                "bk_cloud_id": params["bk_cloud_id"],
                "server_ip": params["server_ip"],
                "server_ports": params["server_ports"],
                "cluster_domain": params["cluster_domain"],
                "cluster_type": params["cluster_type"],
                "meta_role": params["meta_role"],
                "server_shards": params.get("server_shards", {}),
                "records_file": params["records_file"],
                "force": True,
            },
        }

    def change_pwd(self, **kwargs) -> dict:
        """
        修改密码
        """
        ip = kwargs["ip"]
        params = kwargs["params"]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": RedisActuatorActionEnum.ChangePwd.value,
            "payload": {"ip": ip, "role": params["role"], "ins_param": params["ins_param"]},
        }

    def redis_capturer(self, **kwargs) -> dict:
        """
        调用redis_capturer工具统计请求
        """
        ip = kwargs["ip"]
        p = self.cluster[ip]
        ports = []
        if isinstance(p, int):
            ports.append(p)
        elif isinstance(p, list):
            ports = p

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.Capturer.value,
            "payload": {
                "dbtoolspkg": {"pkg": self.tools_pkg.name, "pkg_md5": self.tools_pkg.md5},
                "ip": ip,
                "ports": ports,
                "monitor_time_ms": self.cluster["monitor_time_ms"],
                "ignore": self.cluster["ignore_req"],
                "ignore_keys": self.cluster["ignore_keys"],
            },
        }

    @staticmethod
    def get_bkdbmon_payload_header(
        bk_biz_id: str, namespace: str = None, cluster_domain: str = None, tools_pkg=None
    ) -> Dict[str, Any]:
        # namespace 优先使用具体的集群架构类型(cluster_type)对应的dbconfig命名空间，
        # 各架构下均已拆分出独立的 config(binlogbackup/fullbackup/heartbeat/monitor/keymod/maxmemory_set)。
        # 当无法确定具体集群架构时(如单实例全部下架、只知道bk_biz_id的场景)，回退到 rediscomm 共用命名空间。
        namespace = namespace or NameSpaceEnum.RedisCommon
        # cluster_domain 传入时，会按集群级别(LevelName.CLUSTER)取配置，从而支持集群粒度的自定义覆盖；
        # 不传时按业务级别(LevelName.APP)取配置。
        bkdbmon_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.DbMon)
        if tools_pkg is None:
            tools_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisTools)
        fullbackup_config = RedisActPayload.get_common_config(
            bk_biz_id=bk_biz_id,
            namespace=namespace,
            conf_file=ConfigFileEnum.FullBackup,
            conf_type=ConfigTypeEnum.Config,
            cluster_domain=cluster_domain,
        )
        binlogbackup_config = RedisActPayload.get_common_config(
            bk_biz_id=bk_biz_id,
            namespace=namespace,
            conf_file=ConfigFileEnum.BinlogBackup,
            conf_type=ConfigTypeEnum.Config,
            cluster_domain=cluster_domain,
        )
        heartbeat_config = RedisActPayload.get_common_config(
            bk_biz_id=bk_biz_id,
            namespace=namespace,
            conf_file=ConfigFileEnum.Heartbeat,
            conf_type=ConfigTypeEnum.Config,
            cluster_domain=cluster_domain,
        )
        monitor_config = RedisActPayload.get_common_config(
            bk_biz_id=bk_biz_id,
            namespace=namespace,
            conf_file=ConfigFileEnum.Monitor,
            conf_type=ConfigTypeEnum.Config,
            cluster_domain=cluster_domain,
        )
        bkm_dbm_report = SystemSettings.get_setting_value(key="BKM_DBM_REPORT")
        monitor_config["bkmonitor_event_data_id"] = bkm_dbm_report["event"]["data_id"]
        monitor_config["bkmonitor_event_token"] = bkm_dbm_report["event"]["token"]
        monitor_config["bkmonitor_metric_data_id"] = bkm_dbm_report["metric"]["data_id"]
        monitor_config["bkmonitor_metirc_token"] = bkm_dbm_report["metric"]["token"]

        # keymod 由原来的 base/hotkey/bigkey 三个 conf_file 合并而来，
        # 其中 hotkey.*/bigkey.* 分别是原 hotkey.json/bigkey.json 的字段加前缀避免命名冲突。
        keymod_config = RedisActPayload.get_common_config(
            bk_biz_id=bk_biz_id,
            namespace=namespace,
            conf_file=ConfigFileEnum.KeyMod,
            conf_type=ConfigTypeEnum.Config,
            cluster_domain=cluster_domain,
        )
        keylife_config = {
            "stat_dir": DirEnum.REDIS_KEY_LIFE_DIR,
            "cron": keymod_config.get("cron"),
            "hotkey_conf": {
                # 热key分析开关，dbconfig 未配置该项时默认启用
                "enable": keymod_config.get("hotkey.enable", "true"),
                # 实例QPS阈值,超过该值不发起热key分析; 0表示不检查. dbconfig 未配置该项时默认10000
                "qps_threshold": keymod_config.get("hotkey.qps_threshold", "10000"),
                "duration_seconds": keymod_config.get("hotkey.duration_seconds"),
                "top_count": keymod_config.get("hotkey.top_count"),
            },
            "bigkey_conf": {
                # 大key/key模式分析开关，dbconfig 未配置该项时默认启用
                "enable": keymod_config.get("bigkey.enable", "true"),
                "disk_max_usage": keymod_config.get("bigkey.disk_max_usage"),
                "duration_seconds": keymod_config.get("bigkey.duration_seconds"),
                "keymod_engine": keymod_config.get("bigkey.keymod_engine"),
                "keymod_spec": keymod_config.get("bigkey.keymod_spec"),
                "on_master": keymod_config.get("bigkey.on_master"),
                "top_count": keymod_config.get("bigkey.top_count"),
                "use_rdb": keymod_config.get("bigkey.use_rdb"),
            },
        }
        return {
            "bkdbmonpkg": {"pkg": bkdbmon_pkg.name, "pkg_md5": bkdbmon_pkg.md5},
            "dbtoolspkg": {"pkg": tools_pkg.name, "pkg_md5": tools_pkg.md5},
            "agent_address": env.MYSQL_CROND_AGENT_ADDRESS,
            "beat_path": env.MYSQL_CROND_BEAT_PATH,
            "backup_client_storage_type": "",  # 留空,使用系统默认
            "redis_fullbackup": fullbackup_config,
            "redis_binlogbackup": binlogbackup_config,
            "redis_heartbeat": heartbeat_config,
            "redis_monitor": monitor_config,
            "redis_keylife": keylife_config,
            "redis_maxmemory_set": get_dbmon_maxmemory_config_by_bkbizid(
                bk_biz_id=int(bk_biz_id), namespace=namespace
            ),
        }

    def bkdbmon_install(self, **kwargs) -> dict:
        """
        redis bk-dbmon安装
        """
        cluster = None
        if kwargs["params"] and kwargs["params"]["servers"]:
            if len(kwargs["params"]["servers"]) > 0:
                cluster_domain = kwargs["params"]["servers"][0].get("cluster_domain", "")
                if cluster_domain:
                    cluster = Cluster.objects.get(immute_domain=cluster_domain)
        # self.namespace 依赖构造RedisActPayload时传入的cluster/ticket_data中是否带有cluster_type，
        # 部分场景(如脏机清理、只知道bk_biz_id)无法确定具体集群架构，这里显式回退到 rediscomm 共用命名空间。
        namespace = self.namespace or NameSpaceEnum.RedisCommon
        payload = self.get_bkdbmon_payload_header(
            str(self.bk_biz_id),
            namespace=namespace,
            cluster_domain=cluster.immute_domain if cluster else None,
            tools_pkg=self.tools_pkg,
        )
        if cluster:
            payload["nginx_addrs"] = list_nginx_addrs(bk_cloud_id=cluster.bk_cloud_id)
            payload["redis_maxmemory_set"] = get_dbmon_maxmemory_config_by_cluster_ids([cluster.id])

        return {
            "db_type": DBActuatorTypeEnum.Bkdbmon.value,
            "action": DBActuatorTypeEnum.Bkdbmon.value + "_" + RedisActuatorActionEnum.Install.value,
            "payload": payload,
        }

    def redis_rollback_dbmon_payload(self, **kwargs) -> dict:
        """bk-dbmon for rollback temp hosts: only heartbeat and maxmemory_set stay scheduled.

        Backups would report under the source domain and monitor would count temp instances
        against the source cluster; dbmon skips any job whose cron is empty. Builds directly from
        server/plan metadata so the node does not fail if the source Cluster was deleted mid-flight.
        """
        servers = (kwargs.get("params") or {}).get("servers") or []
        server = servers[0] if servers else {}
        cluster_domain = server.get("cluster_domain") or self.cluster.get("immute_domain") or None
        namespace = server.get("cluster_type") or self.namespace or NameSpaceEnum.RedisCommon
        bk_biz_id = int(server.get("bk_biz_id") or self.bk_biz_id)
        bk_cloud_id = server.get("bk_cloud_id")
        if bk_cloud_id is None:
            bk_cloud_id = self.cluster.get("bk_cloud_id")

        payload = self.get_bkdbmon_payload_header(
            str(bk_biz_id),
            namespace=namespace,
            cluster_domain=cluster_domain,
            tools_pkg=self.tools_pkg,
        )
        if cluster_domain:
            if bk_cloud_id is not None:
                payload["nginx_addrs"] = list_nginx_addrs(bk_cloud_id=int(bk_cloud_id))
            payload["redis_maxmemory_set"] = get_dbmon_maxmemory_config_by_cluster_meta(
                bk_biz_id=bk_biz_id,
                cluster_type=namespace,
                immute_domain=cluster_domain,
            )
        for job in ("redis_fullbackup", "redis_binlogbackup", "redis_keylife", "redis_monitor"):
            payload[job]["cron"] = ""
        return {
            "db_type": DBActuatorTypeEnum.Bkdbmon.value,
            "action": DBActuatorTypeEnum.Bkdbmon.value + "_" + RedisActuatorActionEnum.Install.value,
            "payload": payload,
        }

    @staticmethod
    def get_bkdbmon_servers_params(cluster: Cluster, ip: str) -> dict:
        app = AppCache.get_app_attr(cluster.bk_biz_id, "db_app_abbr")
        app_name = AppCache.get_app_attr(cluster.bk_biz_id, "bk_biz_name")
        ret = {
            "app": app,
            "app_name": app_name,
            "bk_biz_id": str(cluster.bk_biz_id),
            "bk_cloud_id": cluster.bk_cloud_id,
            "cluster_name": cluster.name,
            "cluster_type": cluster.cluster_type,
            "cluster_domain": cluster.immute_domain,
            "cache_backup_mode": get_cache_backup_mode(bk_biz_id=cluster.bk_biz_id, cluster_id=cluster.id),
            "meta_role": "",
            "server_ip": ip,
            "server_ports": [],
            "server_shards": {},
        }
        proxys = cluster.proxyinstance_set.filter(machine__ip=ip)
        storages = cluster.storageinstance_set.filter(machine__ip=ip)
        ports = set()
        if proxys:
            for p in proxys:
                ports.add(p.port)
            ret["server_ports"] = list(ports)
            ret["meta_role"] = proxys.first().machine_type
            return ret
        if storages:
            twemproxy_server_shards = get_twemproxy_cluster_server_shards(
                bk_biz_id=cluster.bk_biz_id, cluster_id=cluster.id, other_to_master={}
            )
            for s in storages:
                ports.add(s.port)
            ret["server_ports"] = list(ports)
            ret["meta_role"] = storages.first().instance_role
            ret["server_shards"] = twemproxy_server_shards.get(ip, {})
            return ret
        raise Exception(_("集群{}中没有找到{}相关实例").format(cluster.immute_domain, ip))

    def bkdbmon_install_new(self, **kwargs) -> dict:
        """
        redis new bk-dbmon安装,参数只需传入下面两个
        {
            "clluster_domain":"cache.test.testapp.db",
            "ip":"a.a.a.a"
        }
        """
        params = kwargs["params"]
        cluster: Cluster = None
        try:
            cluster = Cluster.objects.get(immute_domain=params["cluster_domain"])
        except Cluster.DoesNotExist:
            raise Exception("redis cluster {} does not exist".format(params["cluster_domain"]))
        payload = self.get_bkdbmon_payload_header(
            str(cluster.bk_biz_id),
            namespace=cluster.cluster_type,
            cluster_domain=cluster.immute_domain,
            tools_pkg=self.tools_pkg,
        )
        payload["nginx_addrs"] = list_nginx_addrs(bk_cloud_id=cluster.bk_cloud_id)
        payload["redis_maxmemory_set"] = get_dbmon_maxmemory_config_by_cluster_ids([cluster.id])
        if params["is_stop"]:
            payload["servers"] = []
        else:
            payload["servers"] = [RedisActPayload.get_bkdbmon_servers_params(cluster, params["ip"])]
        return {
            "db_type": DBActuatorTypeEnum.Bkdbmon.value,
            "action": DBActuatorTypeEnum.Bkdbmon.value + "_" + RedisActuatorActionEnum.Install.value,
            "payload": payload,
        }

    def bkdbmon_install_list_new(self, **kwargs) -> dict:
        """
        根据ip去获取对应的域名，然后再安装bk-dbmon
        {
            "ip":"a.a.a.a",
            "is_stop":True/False
        }
        """
        ip = kwargs["params"]["ip"]
        is_stop = kwargs["params"].get("is_stop", False)
        cluster_list = query_cluster_by_hosts([ip])
        cluster_ids = set()

        bk_cloud_id, servers = 0, []
        cluster: Cluster = None
        for c in cluster_list:
            try:
                cluster = Cluster.objects.get(id=c["cluster_id"])
                bk_cloud_id = cluster.bk_cloud_id
            except Cluster.DoesNotExist:
                raise Exception("redis cluster {} does not exist".format(c["cluster"]))
            if not is_stop:
                servers.append(RedisActPayload.get_bkdbmon_servers_params(cluster, ip))
            cluster_ids.add(cluster.id)
        # 单实例下架的时候，如果全下架完了的话，这个地方的cluster是没有了的
        if cluster is None:
            payload = self.get_bkdbmon_payload_header(
                str(kwargs["params"]["bk_biz_id"]), namespace=NameSpaceEnum.RedisCommon, tools_pkg=self.tools_pkg
            )
        else:
            payload = self.get_bkdbmon_payload_header(
                str(cluster.bk_biz_id),
                namespace=cluster.cluster_type,
                cluster_domain=cluster.immute_domain,
                tools_pkg=self.tools_pkg,
            )
            payload["nginx_addrs"] = list_nginx_addrs(bk_cloud_id=bk_cloud_id)
            payload["redis_maxmemory_set"] = get_dbmon_maxmemory_config_by_cluster_ids(list(cluster_ids))
        payload["servers"] = servers
        return {
            "db_type": DBActuatorTypeEnum.Bkdbmon.value,
            "action": DBActuatorTypeEnum.Bkdbmon.value + "_" + RedisActuatorActionEnum.Install.value,
            "payload": payload,
        }

    def bk_restart_exporter(self, **kwargs) -> dict:
        """
        redis exporter 重启
        """
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": RedisActuatorActionEnum.RESTART_EXPORTER.value,
            "payload": kwargs["params"],
        }

    def redis_reverse_config(self, **kwargs) -> dict:
        params = kwargs["params"]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.REVERSE_API_CONFIG.value,
            "payload": {
                "bk_cloud_id": params["bk_cloud_id"],
                "nginx_addrs": list_nginx_addrs(bk_cloud_id=params["bk_cloud_id"]),
            },
        }

    # 场景化需求
    def __get_redis_pkg(self, cluster_type, db_version):
        if cluster_type == ClusterType.TendisTwemproxyRedisInstance.value:
            self.redis_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.Redis, series=db_version)
        elif cluster_type in [
            ClusterType.TendisPredixyTendisplusCluster.value,
            ClusterType.TendisPredixyTendisplusInstance.value,
        ]:
            self.redis_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.TendisPlus, series=db_version)
        elif cluster_type == ClusterType.TwemproxyTendisSSDInstance.value:
            self.redis_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.TendisSsd, series=db_version)
        elif cluster_type == ClusterType.TendisPredixyRedisCluster.value:
            self.redis_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.Redis, series=db_version)
        elif cluster_type == ClusterType.TendisRedisInstance.value:
            self.redis_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.Redis, series=db_version)
        else:
            raise Exception("unknown cluster type:" + cluster_type)

    # redis批量建立主从关系（单实例上架）
    def redis_init_batch_replicate(self, **kwargs) -> dict:
        """
        各实例的密码可能不一样
        [{
            "master_ip":
            "master_port":
            "master_auth":
            "slave_ip":
            "slave_port":
            "slave_password"
        }]
        """
        params = kwargs["params"]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.Replicaof.value,
            "payload": {"replica_pairs": params["replica_pairs"]},
        }

    # redis批量建立主从关系（本地强制重建slave）
    def redis_local_redo_dr(self, **kwargs) -> dict:
        """
        适用场景：
            1. 整机替换
            2. 扩缩容
            3. 故障复用
        """
        params = kwargs["params"]

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.LocalReDoDR.value,
            "payload": params,
        }

    # redis批量建立主从关系 (兼容单实例)
    def get_redis_batch_replicate(self, **kwargs) -> dict:
        """
        redis批量建立主从关系 (兼容单实例)
        [{
            "master_ip":
            "master_port":
            "slave_ip":
            "slave_port":
        }]
        """
        params = kwargs["params"]
        self.namespace = params["cluster_type"]
        passwd_ret = PayloadHandler.redis_get_password_by_domain(params["immute_domain"])

        replica_pairs = []
        for pair in params["ms_link"]:
            replica_pairs.append(
                {
                    "master_ip": pair["master_ip"],
                    "master_port": int(pair["master_port"]),
                    "slave_ip": pair["slave_ip"],
                    "slave_port": int(pair["slave_port"]),
                    "master_auth": passwd_ret.get("redis_password"),
                    "slave_password": passwd_ret.get("redis_password"),
                    # is_clean=True 时, actuator 在 slaveof 前先对 slave 做一次清档,
                    # 避免新实例上残留旧数据; 未显式指定时保持原行为(不清档)
                    "is_clean": bool(pair.get("is_clean", False)),
                }
            )
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.Replicaof.value,
            "payload": {"replica_pairs": replica_pairs},
        }

    # 安装redis
    def get_redis_install_4_scene(self, **kwargs) -> dict:
        """安装redis
        {"exec_ip":"xxx", "start_port":30000,"inst_num":12,"cluster_type":"","db_version":"","immute_domain":""}
        如果是扩缩容，则可能会有一个origin_db_version表示老集群版本。安装需要拿新版本的二进制，但是配置还是要用老的
        """
        params = kwargs["params"]
        self.namespace = params["cluster_type"]
        self.__get_redis_pkg(params["cluster_type"], params["db_version"])
        if "origin_db_version" in params:
            redis_config = self.__get_cluster_config(
                params["bk_biz_id"], params["immute_domain"], params["origin_db_version"], ConfigTypeEnum.DBConf
            )
        else:
            redis_config = self.__get_cluster_config(
                params["bk_biz_id"], params["immute_domain"], params["db_version"], ConfigTypeEnum.DBConf
            )
        cluster = Cluster.objects.get(immute_domain=params["immute_domain"])

        redis_conf = copy.deepcopy(redis_config)
        # redis modules pkg
        redis_modules_pkg = {}
        if self.redis_modules_pkg:
            redis_modules_pkg = {"pkg": self.redis_modules_pkg.name, "pkg_md5": self.redis_modules_pkg.md5}
        install_payload = {
            "dbtoolspkg": {"pkg": self.tools_pkg.name, "pkg_md5": self.tools_pkg.md5},
            "redis_modules_pkg": redis_modules_pkg,
            "pkg": self.redis_pkg.name,
            "pkg_md5": self.redis_pkg.md5,
            "db_type": params["cluster_type"],
            "password": redis_config["requirepass"],
            "data_dirs": ConfigDefaultEnum.DATA_DIRS,
            "ports": params.get("ports", []),
            "databases": 2,  # 给个默认值吧
            "maxmemory": 0,  # 给个默认值吧
            "ip": params["exec_ip"],
            "inst_num": int(params["inst_num"]),
            "start_port": int(params["start_port"]),
            "redis_conf_configs": redis_conf,
            "load_modules_detail": get_cluster_redis_modules_detail(cluster_id=cluster.id),
        }
        # tendisplus cluster 模式暂时不需要特别指定这两个参数
        if is_twemproxy_proxy_type(self.namespace):
            install_payload["databases"] = int(redis_config["databases"])
            # install_payload["maxmemory"] = int(float(redis_config["maxmemory"])) ##不要它了，dbmon会动态的设置

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.Install.value,
            "payload": install_payload,
        }

    def get_install_redis_apply_payload(self, **kwargs) -> dict:
        """
        安装redisredis
        """
        params = kwargs["params"]
        self.namespace = params["cluster_type"]
        self.__get_redis_pkg(params["cluster_type"], params["db_version"])
        redis_conf = copy.deepcopy(self.init_redis_config)

        # redis modules pkg
        redis_modules_pkg = {}
        if self.redis_modules_pkg:
            redis_modules_pkg = {"pkg": self.redis_modules_pkg.name, "pkg_md5": self.redis_modules_pkg.md5}
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.Install.value,
            "payload": {
                "dbtoolspkg": {"pkg": self.tools_pkg.name, "pkg_md5": self.tools_pkg.md5},
                "redis_modules_pkg": redis_modules_pkg,
                "pkg": self.redis_pkg.name,
                "pkg_md5": self.redis_pkg.md5,
                "password": params["requirepass"],
                "databases": int(params["databases"]),
                "db_type": params["cluster_type"],
                "maxmemory": int(params["maxmemory"]),
                "data_dirs": ConfigDefaultEnum.DATA_DIRS,
                "ports": [],
                "redis_conf_configs": redis_conf,
                # 以下为流程中需要补充的参数
                "ip": params["exec_ip"],
                # "inst_num": params["inst_num"],
                # "start_port": int(params["start_port"]),
                "load_modules_detail": get_redis_modules_detail(
                    major_version=params["db_version"], module_names=params.get("load_modules", [])
                ),
            },
        }

    # redis 备份
    def redis_cluster_backup_4_scene(self, **kwargs) -> dict:
        """
        redis 备份
        {"backup_instance":30001,"exec_ip":"","bk_biz_id":1,"immute_domain":"xx","ssd_log_count":{}}
        """
        params = kwargs["params"]
        cluster = Cluster.objects.get(immute_domain=params["immute_domain"])
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.Backup.value,
            "payload": {
                "bk_biz_id": str(params["bk_biz_id"]),
                "bk_cloud_id": cluster.bk_cloud_id,
                "domain": params["immute_domain"],
                "ip": params["backup_host"],
                "ports": params["backup_instances"],
                # "start_port":30000,
                # "inst_num":10,
                "backup_type": "normal_backup",
                "without_to_backup_sys": True,  # // 是否上传到备份系统,默认false
                "backup_client_storage_type": "",  # 留空,使用系统默认
                "ssd_log_count": params["ssd_log_count"],
            },
        }

    def redis_shutdown_4_scene(self, **kwargs) -> dict:
        params = kwargs["params"]

        ip = params["exec_ip"]
        ports = params["shutdown_ports"]
        is_cluster_shutdown = params.get("is_cluster_shutdown", False)

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.Shutdown.value,
            "payload": {
                "ip": ip,
                "ports": ports,
                "is_all_instances_shutdown": self.__is_all_instances_shutdown(ip, ports),
                "is_cluster_shutdown": is_cluster_shutdown,
            },
        }

    # 调用redis_capturer工具统计请求
    def redis_capturer_4_scene(self, **kwargs) -> dict:
        """
        调用redis_capturer工具统计请求
        """
        params = kwargs["params"]

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.Capturer.value,
            "payload": {
                "dbtoolspkg": {"pkg": self.tools_pkg.name, "pkg_md5": self.tools_pkg.md5},
                "ip": params["exec_ip"],
                "ports": params["ports"],
                "monitor_time_ms": params["monitor_time_ms"],
                "ignore": params["ignore_req"],
                "ignore_keys": params["ignore_keys"],
            },
        }

    # 干掉 僵尸链接/不活跃链接
    def redis_killconn_4_scene(self, **kwargs) -> dict:
        params = kwargs["params"]

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.KillConn.value,
            "payload": {
                "ignore_kill": params["ignore_kill"],
                "instances": params["instances"],
                "idel_time": int(params["idle_time"]),
                "cluster_type": params["cluster_type"],
            },
        }

    # 同步参数 （通常ssd使用， 或许新管控平台有更好的解决方案）
    def redis_syncparams_4_scene(self, **kwargs) -> dict:
        params = kwargs["params"]

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.SyncParam.value,
            "payload": {"instances": params["instances"], "cluster_type": params["cluster_type"]},
        }

    # 检测 同步状态
    def redis_checksync_4_scene(self, **kwargs) -> dict:
        params = kwargs["params"]

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.CheckSync.value,
            "payload": {
                "instances": params["instances"],
                "watch_seconds": params["watch_seconds"],
                "cluster_type": params["cluster_type"],
                "last_io_second_ago": params["last_io_second_ago"],
            },
        }

    # 检测 proxy 后端一致性
    def redis_twemproxy_backends_4_scene(self, **kwargs) -> dict:
        params = kwargs["params"]
        # 需要实时拿
        instances = nosqlcomm.other.get_cluster_proxies(cluster_id=params["cluster_id"])
        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": DBActuatorTypeEnum.Twemproxy.value + "_" + RedisActuatorActionEnum.CheckProxysMd5.value,
            "payload": {"instances": instances, "cluster_type": params["cluster_type"]},
        }

    # Tendis 单实例/集群 架构-实例切换;
    def redis__switch_precheck_4_scene(self, **kwargs) -> dict:
        """same as redis__switch_4_scene"""
        params, proxy_pass, proxy_admin_pass, storage_pass = kwargs["params"], "<", "", ">"
        self.namespace = params["cluster_type"]
        cluster_meta = nosqlcomm.other.get_cluster_detail(cluster_id=params["cluster_id"])[0]
        passwd_ret = PayloadHandler.redis_get_password_by_domain(params["immute_domain"])
        if self.namespace == ClusterType.RedisInstance.value:
            storage_pass = passwd_ret.get("redis_password")
        else:
            proxy_pass = passwd_ret.get("redis_proxy_password")
            proxy_admin_pass = passwd_ret.get("redis_proxy_admin_password") or ""
            storage_pass = passwd_ret.get("redis_password")

        logger.info("switch cluster {}, switch infos : {}".format(params["immute_domain"], params["switch_info"]))
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.SwitchPrecheck.value,
            "payload": {
                "cluster_meta": {
                    "bk_biz_id": cluster_meta["bk_biz_id"],
                    "immute_domain": cluster_meta["immute_domain"],
                    "cluster_type": cluster_meta["cluster_type"],
                    "major_version": cluster_meta["major_version"],
                    "twemproxy_status_set": cluster_meta["twemproxy_status_set"],
                    "redis_master_set": cluster_meta["redis_master_set"],
                    "proxy_pass": proxy_pass,
                    "proxy_admin_pass": proxy_admin_pass,
                    "storage_pass": storage_pass,
                },
                "switch_info": params["switch_info"],  # list
                "switch_condition": params["switch_condition"],  # dict
            },
        }

    # Tendis 单实例/集群 架构-实例切换;
    def redis__switch_4_scene(self, **kwargs) -> dict:
        """{
            "cluster_id":0,
            "immute_domain":"",
            "cluster_type":"",
            "switch_info":{},
            "switch_condition":{},
        }
        """
        params, proxy_pass, proxy_admin_pass, storage_pass = kwargs["params"], "<", "", ">"
        self.namespace = params["cluster_type"]
        cluster_meta = nosqlcomm.other.get_cluster_detail(cluster_id=params["cluster_id"])[0]
        passwd_ret = PayloadHandler.redis_get_password_by_domain(params["immute_domain"])
        if self.namespace == ClusterType.RedisInstance.value:
            storage_pass = passwd_ret.get("redis_password")
        else:
            proxy_pass = passwd_ret.get("redis_proxy_password")
            proxy_admin_pass = passwd_ret.get("redis_proxy_admin_password") or ""
            storage_pass = passwd_ret.get("redis_password")

        logger.info("switch cluster {}, switch infos : {}".format(params["immute_domain"], params["switch_info"]))
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.SwitchBackends.value,
            "payload": {
                "cluster_meta": {
                    "bk_biz_id": cluster_meta["bk_biz_id"],
                    "immute_domain": cluster_meta["immute_domain"],
                    "cluster_type": cluster_meta["cluster_type"],
                    "major_version": cluster_meta["major_version"],
                    # "twemproxy_set": cluster_meta["twemproxy_set"],
                    "twemproxy_status_set": cluster_meta["twemproxy_status_set"],
                    "redis_master_set": cluster_meta["redis_master_set"],
                    # "redis_slave_set": cluster_meta["redis_slave_set"], # 似乎没有用.
                    "proxy_pass": proxy_pass,
                    "proxy_admin_pass": proxy_admin_pass,
                    "storage_pass": storage_pass,
                    # cache 互切降级方向(old_master 变从库)的 appendonly 目标值由它决定:
                    # rdb 模式从库不开 AOF, aof/未配置(空)时开 AOF
                    "cache_backup_mode": get_cache_backup_mode(
                        bk_biz_id=cluster_meta["bk_biz_id"], cluster_id=params.get("cluster_id", 0)
                    ),
                },
                "switch_info": params["switch_info"],  # list
                "switch_condition": params["switch_condition"],  # dict
            },
        }

    # redis dts数据校验
    def redis_dts_datacheck_payload(self, **kwargs) -> dict:
        """
        redis dts数据校验
        """
        ip = kwargs["ip"]
        current_src_ip = kwargs["params"]["current_src_ip"] if kwargs["params"].get("current_src_ip") else ip
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.DTS_DATACHECK.value,
            "payload": {
                "pkg": self.tools_pkg.name,
                "pkg_md5": self.tools_pkg.md5,
                "bk_biz_id": self.bk_biz_id,
                "dts_copy_type": self.cluster["dts_copy_type"],
                "src_redis_ip": current_src_ip,
                "src_redis_port_segmentlist": self.cluster[current_src_ip],
                "src_hash_tag": False,
                "src_redis_password": self.cluster["src_redis_password"],
                "src_cluster_addr": self.cluster["src_cluster_addr"],
                "dst_cluster_addr": self.cluster["dst_cluster_addr"],
                "dst_cluster_password": self.cluster["dst_cluster_password"],
                "key_white_regex": self.cluster["key_white_regex"],
                "key_black_regex": self.cluster["key_black_regex"],
            },
        }

    # redis dts数据修复
    def redis_dts_datarepair_payload(self, **kwargs) -> dict:
        """
        redis dts数据修复
        """
        ip = kwargs["ip"]
        current_src_ip = kwargs["params"]["current_src_ip"] if kwargs["params"].get("current_src_ip") else ip
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.DTS_DATAREPAIR.value,
            "payload": {
                "pkg": self.tools_pkg.name,
                "pkg_md5": self.tools_pkg.md5,
                "bk_biz_id": self.bk_biz_id,
                "dts_copy_type": self.cluster["dts_copy_type"],
                "src_redis_ip": current_src_ip,
                "src_redis_port_segmentlist": self.cluster[current_src_ip],
                "src_hash_tag": False,
                "src_redis_password": self.cluster["src_redis_password"],
                "src_cluster_addr": self.cluster["src_cluster_addr"],
                "dst_cluster_addr": self.cluster["dst_cluster_addr"],
                "dst_cluster_password": self.cluster["dst_cluster_password"],
                "key_white_regex": self.cluster["key_white_regex"],
                "key_black_regex": self.cluster["key_black_regex"],
            },
        }

    # redis dts 源集群 proxy在线切换
    def redis_dts_src_proxys_online_switch_payload(self, **kwargs) -> dict:
        """
        redis dts 在线切换
        """
        params = kwargs["params"]
        proxy_pkg: Package = None
        if is_twemproxy_proxy_type(params["dst_cluster_type"]):
            proxy_pkg = get_redis_package_v2_release(
                pkg_type=MediumEnum.Twemproxy, series=TwemproxyVersion.TwemproxyLatest.value
            )
        elif is_predixy_proxy_type(params["dst_cluster_type"]):
            proxy_pkg = get_redis_package_v2_release(
                pkg_type=MediumEnum.Predixy, series=PredixyVersion.PredixyLatest.value
            )
        logger.info(
            "redis_dts_src_proxys_online_switch_payload dst_proxy_config ===>{}".format(
                self.cluster["dst_proxy_config"]
            )
        )
        dst_proxy_config = self.cluster["dst_proxy_config"]
        dst_proxy_config_data = ""
        dst_proxy_ip = params["my_dst_proxy_ip"]
        for k, v in dst_proxy_config.items():
            dst_proxy_ip = k
            if isinstance(v, dict) and "data" in v:
                dst_proxy_config_data = v["data"]
                break
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.DTS_ONLINE_SWITCH.value,
            "payload": {
                "dst_proxy_pkg": {
                    "pkg": proxy_pkg.name,
                    "pkg_md5": proxy_pkg.md5,
                },
                "dts_bill_id": params["dts_bill_id"],
                "src_proxy_ip": params["src_proxy_ip"],
                "src_proxy_port": int(params["src_proxy_port"]),
                "src_proxy_password": params["src_proxy_password"],
                "src_cluster_type": params["src_cluster_type"],
                "src_cluster_name": params["src_cluster_name"],
                "dst_proxy_ip": dst_proxy_ip,
                "dst_proxy_port": int(params["dst_proxy_port"]),
                "dst_proxy_password": params["dst_proxy_password"],
                "dst_cluster_type": params["dst_cluster_type"],
                "dst_redis_ip": params["dst_redis_ip"],
                "dst_redis_port": int(params["dst_redis_port"]),
                "dst_cluster_name": params["dst_cluster_name"],
                "dst_proxy_config_content": dst_proxy_config_data,
            },
        }

    # redis dts 目标集群 proxy 在线切换
    def redis_dts_dst_proxys_online_switch_payload(self, **kwargs) -> dict:
        """
        redis dts 在线切换
        """
        params = kwargs["params"]
        proxy_pkg: Package = None
        if is_twemproxy_proxy_type(params["dst_cluster_type"]):
            proxy_pkg = get_redis_package_v2_release(
                pkg_type=MediumEnum.Twemproxy, series=TwemproxyVersion.TwemproxyLatest.value
            )
        elif is_predixy_proxy_type(params["dst_cluster_type"]):
            proxy_pkg = get_redis_package_v2_release(
                pkg_type=MediumEnum.Predixy, series=PredixyVersion.PredixyLatest.value
            )
        logger.info(
            "redis_dts_dst_proxys_online_switch_payload src_proxy_config ===>{}".format(
                self.cluster["src_proxy_config"]
            )
        )
        src_proxy_config = self.cluster["src_proxy_config"]
        src_proxy_config_data = ""
        dst_proxy_ip = params["my_dst_proxy_ip"]
        for k, v in src_proxy_config.items():
            dst_proxy_ip = k
            if isinstance(v, dict) and "data" in v:
                src_proxy_config_data = v["data"]
                break
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.DTS_ONLINE_SWITCH.value,
            "payload": {
                "dst_proxy_pkg": {
                    "pkg": proxy_pkg.name,
                    "pkg_md5": proxy_pkg.md5,
                },
                "dts_bill_id": params["dts_bill_id"],
                "src_proxy_ip": params["src_proxy_ip"],
                "src_proxy_port": int(params["src_proxy_port"]),
                "src_proxy_password": params["src_proxy_password"],
                "src_cluster_type": params["src_cluster_type"],
                "src_cluster_name": params["src_cluster_name"],
                "dst_proxy_ip": dst_proxy_ip,
                "dst_proxy_port": int(params["dst_proxy_port"]),
                "dst_proxy_password": params["dst_proxy_password"],
                "dst_cluster_type": params["dst_cluster_type"],
                "dst_redis_ip": params["dst_redis_ip"],
                "dst_redis_port": int(params["dst_redis_port"]),
                "dst_cluster_name": params["dst_cluster_name"],
                "dst_proxy_config_content": src_proxy_config_data,
            },
        }

    # Tendis ssd 重建热备
    def redis_tendisssd_dr_restore_4_scene(self, **kwargs) -> dict:
        """#### Tendis ssd 重建热备
        {       "backup_tasks":[] # from backup output.
                "master_ip":params["master_ip"],
                "master_ports":params["master_ports"],
                "slave_ip":params["slave_ip"],
                "slave_ports":params["slave_ports"],
        }
        """
        params = kwargs["params"]
        self.namespace = params["cluster_type"]
        passwd_ret = PayloadHandler.redis_get_password_by_domain(params["immute_domain"])
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.TendisSSD.value + "_" + RedisActuatorActionEnum.DR_RESTORE.value,
            "payload": {
                "master_ip": params["master_ip"],
                "master_ports": params["master_ports"],
                "master_auth": passwd_ret.get("redis_password"),
                "slave_ip": params["slave_ip"],
                "slave_ports": params["slave_ports"],
                "slave_password": passwd_ret.get("redis_password"),
                "task_dir": "/data/dbbak",
                "backup_dir": "/data/dbbak",
            },
        }

    def get_add_dts_server_payload(self, **kwargs) -> dict:
        """
        获取dts server部署的payload
        """
        dts_server_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisDts)
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.ADD_DTS_SERVER.value,
            "payload": {
                "pkg": dts_server_pkg.name,
                "pkg_md5": dts_server_pkg.md5,
                "bk_biz_id": self.bk_biz_id,
                "bk_dbm_nginx_url": self.cluster["nginx_url"],
                "bk_dbm_cloud_id": self.cluster["bk_cloud_id"],
                "bk_dbm_cloud_token": self.cluster["cloud_token"],
                "system_user": self.cluster["system_user"],
                "system_password": self.cluster["system_password"],
                "city_name": self.cluster["bk_city_name"],
                "warning_msg_notifiers": "xxxxx",
            },
        }

    def get_remove_dts_server_payload(self, **kwargs) -> dict:
        """
        获取dts server删除的payload
        """
        dts_server_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisDts)
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.REMOVE_DTS_SERVER.value,
            "payload": {
                "pkg": dts_server_pkg.name,
                "pkg_md5": dts_server_pkg.md5,
            },
        }

    # redis 数据构造

    def redis_data_structure(self, **kwargs) -> dict:
        """
        redis 数据构造 新备份系统
        """
        params = kwargs["params"]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.DATA_STRUCTURE.value,
            "payload": {
                "source_ip": params["source_ip"],
                "source_ports": params["source_ports"],
                "new_temp_ip": params["new_temp_ip"],
                "new_temp_ports": params["new_temp_ports"],
                "recovery_time_point": params["recovery_time_point"],
                "tendis_type": params["tendis_type"],
                "dest_dir": params["dest_dir"],
                "full_file_list": params["full_file_list"],
                "binlog_file_list": params["binlog_file_list"],
            },
        }

    def _build_rollback_install_payload(self, plan: RollbackPlan, dest_ip: str, ports: list) -> dict:
        """Build the inline redis_install payload from RollbackPlan without querying db_meta.Cluster."""
        self.namespace = plan.cluster_type
        self.__get_redis_pkg(plan.cluster_type, plan.db_version)
        redis_config = self.__get_cluster_config_by_plan(plan, plan.db_version, ConfigTypeEnum.DBConf)
        redis_conf = copy.deepcopy(redis_config)
        redis_modules_pkg = {}
        if self.redis_modules_pkg:
            redis_modules_pkg = {"pkg": self.redis_modules_pkg.name, "pkg_md5": self.redis_modules_pkg.md5}

        raw_modules = redis_config.get("loadmodule") or ""
        modules_name = [m for m in raw_modules.split(",") if m]
        load_modules_detail = get_redis_modules_detail(plan.db_version, modules_name) if modules_name else []

        install_payload = {
            "dbtoolspkg": {"pkg": self.tools_pkg.name, "pkg_md5": self.tools_pkg.md5},
            "redis_modules_pkg": redis_modules_pkg,
            "pkg": self.redis_pkg.name,
            "pkg_md5": self.redis_pkg.md5,
            "db_type": plan.cluster_type,
            "password": redis_config.get("requirepass") or "",
            "data_dirs": ConfigDefaultEnum.DATA_DIRS,
            "ports": ports,
            "databases": 2,
            "maxmemory": 0,
            "ip": dest_ip,
            "inst_num": 0,
            "start_port": min(ports) if ports else 0,
            "redis_conf_configs": redis_conf,
            "load_modules_detail": load_modules_detail,
        }
        if is_twemproxy_proxy_type(self.namespace):
            install_payload["databases"] = int(redis_config["databases"])
        return install_payload

    def redis_rollback_payload(self, **kwargs) -> dict:
        """Builds payload for redis_rollback atomjob.

        The install section reuses redis_install parameter schema so the actuator
        can prepare instances inline before restoring data. Reads source config and passwords
        via RollbackPlan metadata so execution succeeds even if the source Cluster was deleted.
        """
        params = kwargs["params"]
        plan = RollbackPlan.load(params["plan_id"])
        instances = plan.actuator_instances(params["dest_ip"])
        recover_at = plan.recover_at.isoformat() if plan.recover_at else ""
        max_concurrency = plan.max_concurrency
        ports = [instance["dest_port"] for instance in instances]
        install_payload = self._build_rollback_install_payload(plan, params["dest_ip"], ports)
        temp_password = rollback_temp_password(install_payload["password"], params["plan_id"])
        install_payload["password"] = temp_password
        install_payload["redis_conf_configs"] = {**install_payload["redis_conf_configs"], "requirepass": temp_password}
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.ROLLBACK.value,
            "payload": {
                "dest_ip": params["dest_ip"],
                "dest_dir": params.get("dest_dir") or "",
                "recover_at": recover_at,
                "max_concurrency": max_concurrency,
                "write_buffer_mb": plan.write_buffer_mb,
                # Always sent: without it the actuator takes the payload as an older one and skips its gap check.
                "allow_binlog_nonconsecutive": plan.allow_binlog_nonconsecutive,
                "install": install_payload,
                "instances": instances,
            },
        }

    def redis_rollback_verify_payload(self, **kwargs) -> dict:
        """Checks the downloaded files against the manifest pushed for this host; no file list in the payload."""
        params = kwargs["params"]
        manifest = rollback_manifest(RollbackPlan.load(params["plan_id"]), params["plan_id"], params["dest_ip"])
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.ROLLBACK_VERIFY.value,
            "payload": {
                "dest_ip": params["dest_ip"],
                "dest_dir": params.get("dest_dir") or "",
                "manifest_file": manifest.file_name,
                "fingerprint": manifest.fingerprint,
            },
        }

    def redis_rollback_form_cluster_payload(self, **kwargs) -> dict:
        """Forms the temp cluster from every restored instance. The actuator reads the temp password
        from the local conf of a port on ``dest_ip``; every temp instance of a plan shares it."""
        params = kwargs["params"]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.ROLLBACK_FORM_CLUSTER.value,
            "payload": {
                "dest_ip": params["dest_ip"],
                "nodes": RollbackPlan.load(params["plan_id"]).cluster_nodes(),
            },
        }

    # redis 数据构造集群建立
    def rollback_clustermeet_payload(self, **kwargs) -> dict:
        """
        数据构造 rediscluster 集群建立
        """
        params = kwargs["params"]
        passwd_ret = PayloadHandler.redis_get_password_by_domain(params["immute_domain"])
        bacth_pairs = []
        for instance in params["all_instance"]:
            ip, port = instance.split(":")
            pair = {
                "master_ip": ip,
                "master_port": int(port),
            }
            bacth_pairs.append(pair)
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": RedisActuatorActionEnum.CLUSTER_MEET.value,
            "payload": {
                "password": passwd_ret.get("redis_password"),
                "slots_auto_assign": True,
                "replica_pairs": bacth_pairs,
            },
        }

    # 数据构造 proxy 进程下架
    def proxy_shutdown_payload(self, **kwargs) -> dict:
        """
        数据构造 proxy 进程下架
        """
        params = kwargs["params"]
        ip = params["proxy_ip"]
        port = params["proxy_port"]
        op = params["operate"]
        action = ""
        if self.cluster["cluster_type"] in twemproxy_cluster_type_list:
            action = DBActuatorTypeEnum.Twemproxy.value + "_" + RedisActuatorActionEnum.Operate.value
        elif self.cluster["cluster_type"] in predixy_cluster_type_list:
            action = DBActuatorTypeEnum.Predixy.value + "_" + RedisActuatorActionEnum.Operate.value
        return {
            "db_type": DBActuatorTypeEnum.Proxy.value,
            "action": action,
            "payload": {"ip": ip, "port": port, "operate": op},
        }

    # redis 数据构造集群重建和校验
    def clustermeet_check_payload(self, **kwargs) -> dict:
        """
        数据构造 rediscluster meet建立集群关系并检查集群状态
        """
        params = kwargs["params"]
        passwd_ret = PayloadHandler.redis_get_password_by_domain(params["immute_domain"])
        bacth_pairs = []
        for instance in params["all_instance"]:
            ip, port = instance.split(IP_PORT_DIVIDER)
            bacth_pairs.append(
                {
                    "master_ip": ip,
                    "master_port": int(port),
                }
            )
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": RedisActuatorActionEnum.CLUSTER_MEET_CHECK.value,
            "payload": {
                "password": passwd_ret.get("redis_password"),
                "replica_pairs": bacth_pairs,
            },
        }

    # 把心节点添加到已有的集群
    def redis_cluster_meet_4_scene(self, **kwargs) -> dict:
        """{
            "immute_domain":"",
            "db_version":"",
            "meet_instances":[],
        }
         # slots 方式扩容，新节点加到源集群和做主从，这里都可以完成，按下面参数传递就行
        "meet_instances":[
        {
            "master_ip":"aa.bb.cc.dd",
            "master_port":30000,
            "slave_ip":"aa.bb.cc.ff",
            "slave_port":30000
        }
        """
        params = kwargs["params"]
        passwd_ret = PayloadHandler.redis_get_password_by_domain(params["immute_domain"])
        cluster = Cluster.objects.get(immute_domain=params["immute_domain"])
        cluster_info = metaApi.cluster.nosqlcomm.get_cluster_detail(cluster.id)[0]
        bacth_pairs = []
        oneNodeInCluster = cluster_info["redis_master_set"][0]
        bacth_pairs.append(
            {
                "master_ip": oneNodeInCluster.split(IP_PORT_DIVIDER)[0],
                "master_port": int(oneNodeInCluster.split(IP_PORT_DIVIDER)[1]),
            }
        )
        bacth_pairs.extend(params["meet_instances"])
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": RedisActuatorActionEnum.CLUSTER_MEET.value,
            "payload": {
                "password": passwd_ret.get("redis_password"),
                "replica_pairs": bacth_pairs,
                "slots_auto_assign": False,
                "use_for_expansion": False,
            },
        }

    # 从集群中去掉节点
    def redis_cluster_forget_4_scene(self, **kwargs) -> dict:
        """{
            "immute_domain":"",
            "db_version":"",
            "forget_instances":[],
        }
        """
        params = kwargs["params"]
        passwd_ret = PayloadHandler.redis_get_password_by_domain(params["immute_domain"])
        cluster = Cluster.objects.get(immute_domain=params["immute_domain"])
        # 只需要可连接的 master；展开整个集群会因已下架或缺失机器的其他实例而失败。
        masters = cluster.storageinstance_set.filter(
            instance_role=InstanceRole.REDIS_MASTER.value, machine__ip__isnull=False
        ).values_list("machine__ip", "port")
        redis_master_set = ["{}{}{}".format(ip, IP_PORT_DIVIDER, port) for ip, port in masters]
        if not redis_master_set:
            raise ValueError(_("集群 {} 没有可用的 master，无法执行 cluster forget").format(cluster.immute_domain))

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.ClusterForget.value,
            "payload": {
                "cluster_meta": {
                    "storage_pass": passwd_ret.get("redis_password"),
                    "immute_domain": cluster.immute_domain,
                    "cluster_type": cluster.cluster_type,
                    "redis_master_set": redis_master_set,
                },
                "forget_list": params["forget_instances"],
            },
        }

    # actuator 会按下发的配置项整份重建 redis.conf, 缺这些项等于写出一份没有端口、
    # 没有数据目录的配置. 与 dbactuator 侧 validateRegenConf 的必备指令保持一致.
    REGEN_REQUIRED_CONF_NAMES = ("port", "dir")

    def _resolve_instance_databases(self, info: dict) -> int:
        """解析 TendisRedisInstance databases: 显式 info["databases"] -> trans_data.cluster_databases -> 0."""
        explicit = info.get("databases")
        if explicit is not None:
            return int(explicit or 0)
        cluster_databases = (self.cluster or {}).get("cluster_databases") or {}
        cluster_id = info.get("cluster_id")
        if cluster_id is not None:
            for key in (cluster_id, str(cluster_id)):
                if key in cluster_databases and cluster_databases[key] is not None:
                    return int(cluster_databases[key] or 0)
            try:
                int_key = int(cluster_id)
            except (TypeError, ValueError):
                int_key = None
            if int_key is not None and int_key in cluster_databases and cluster_databases[int_key] is not None:
                return int(cluster_databases[int_key] or 0)
        return 0

    def build_port_conf_configs(self, conf_redispatch_infos: list) -> Dict[str, dict]:
        """为原地升级构造 port -> 目标版本配置 的映射

        一台主机上的端口可能分属不同集群(主从版架构), 每个集群有各自的域名与 dbconfig,
        所以按集群算一次目标版本配置, 再展开到该集群在本机的端口上.

        只有"配置项完整"的集群才下发: 下发即意味着 actuator 整份重建配置文件,
        宁可退回"只换二进制"的旧行为, 也不能拿一份残缺配置去覆盖线上文件.

        conf_redispatch_infos 每项:
            {"immute_domain","bk_biz_id","cluster_type","current_version","target_version","cluster_id","ports"}
            (可选 "databases"; TendisRedisInstance 缺省时优先从 self.cluster["cluster_databases"] 读取)
        """
        port_conf_configs: Dict[str, dict] = {}
        for info in conf_redispatch_infos:
            ports = info.get("ports") or []
            if not ports:
                continue
            target_conf_map, _upsert, _stale = self.build_target_version_conf_map(
                bk_biz_id=info["bk_biz_id"],
                cluster_domain=info["immute_domain"],
                cluster_type=info["cluster_type"],
                current_version=info["current_version"],
                target_version=info["target_version"],
            )
            if not target_conf_map:
                logger.warning(
                    _("集群:{} 目标版本:{} 配置项为空, 跳过配置文件重建").format(info["immute_domain"], info["target_version"])
                )
                continue
            # 降版本、集群类型变更等场景同样只继承少量配置项, 用必备项兜住这些口径
            missing_conf_names = [name for name in self.REGEN_REQUIRED_CONF_NAMES if name not in target_conf_map]
            if missing_conf_names:
                logger.warning(
                    _("集群:{} 目标版本:{} 配置项不完整(缺少 {}), 跳过配置文件重建").format(
                        info["immute_domain"], info["target_version"], ",".join(missing_conf_names)
                    )
                )
                continue
            # 复制关系只来自磁盘 carry-over 或升级路径的 applyReplExpectationToConf,
            # 不能把 plat/CLUSTER 里误带的 replicaof/slaveof 下发给 actuator.
            conf_configs = dict(target_conf_map)
            conf_configs.pop("replicaof", None)
            conf_configs.pop("slaveof", None)
            if info.get("cluster_type") == ClusterType.TendisRedisInstance:
                # 主从版可改 databases; 优先显式值 -> 预检 trans_data.cluster_databases -> 0(跟磁盘)
                databases = self._resolve_instance_databases(info)
            else:
                # Predixy/Twemproxy/RedisCluster: 不改 databases, {{databases}} + 0 跟磁盘
                databases = 0
                conf_configs["databases"] = "{{databases}}"
            conf_item = {
                "conf_configs": conf_configs,
                "databases": databases,
                "load_modules_detail": get_cluster_redis_modules_detail(cluster_id=info["cluster_id"]),
            }
            for port in ports:
                port_conf_configs[str(port)] = conf_item
        return port_conf_configs

    # redis 原地升级
    def redis_cluster_version_update_online_payload(self, **kwargs) -> dict:
        params = kwargs["params"]
        db_version = params["db_version"]
        cluster_type = params["cluster_type"]
        upgrade_target = RedisUpgradeTarget.from_dict(params.get("upgrade_target"))
        redis_pkg = get_latest_redis_package_by_version(db_version, upgrade_target=upgrade_target)
        payload = {
            "pkg": redis_pkg.name,
            "pkg_md5": redis_pkg.md5,
            "ip": params["ip"],
            "ports": params["ports"],
            "role": params["role"],
            "cluster_type": cluster_type,
            "flush_after_upgrade": params.get("flush_after_upgrade", False),
        }
        # 空载起进程 + 升级即建同步: 三项都缺省时 actuator 保持旧行为(带着本地数据重启、不碰主从关系)
        if params.get("sync_masters"):
            payload["sync_masters"] = params["sync_masters"]
        if params.get("discard_local_data_on_restart"):
            payload["discard_local_data_on_restart"] = True
        if params.get("sync_wait_timeout_seconds"):
            payload["sync_wait_timeout_seconds"] = params["sync_wait_timeout_seconds"]
        # 目标版本配置文件重建: conf_redispatch_infos 缺省时 actuator 保持旧行为(只换二进制)
        conf_redispatch_infos = params.get("conf_redispatch_infos") or []
        if conf_redispatch_infos:
            port_conf_configs = self.build_port_conf_configs(conf_redispatch_infos)
            if port_conf_configs:
                payload["port_conf_configs"] = port_conf_configs
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.VERSION_UPDATE.value,
            "payload": payload,
        }

    def _query_dbconf_map(
        self,
        bk_biz_id: int,
        level_name: str,
        level_value: str | None,
        cluster_type: str,
        conf_file: str,
    ) -> Dict[str, str]:
        cache = getattr(self, "_dbconf_map_cache", None)
        if cache is None:
            cache = {}
            self._dbconf_map_cache = cache
        cache_key = (bk_biz_id, level_name, level_value, cluster_type, conf_file)
        if cache_key not in cache:
            cache[cache_key] = query_cluster_dbconf_map(
                bk_biz_id=bk_biz_id,
                level_name=level_name,
                level_value=level_value,
                cluster_type=cluster_type,
                conf_file=conf_file,
            )
        return dict(cache[cache_key])

    def build_target_version_conf_map(
        self,
        bk_biz_id: int,
        cluster_domain: str,
        cluster_type: str,
        current_version: str,
        target_version: str,
    ) -> Tuple[Dict[str, str], Dict[str, str], List[str]]:
        """计算版本升级后集群应有的 redis 配置项

        类型不变且版本升级: 以目标版本 plat 的配置项名为 schema.
        源集群(改名后)有则用源取值, 源没有则用目标版本业务级默认(继承 plat).
        源有但目标 plat 不认的项丢掉; 已改名迁走的旧名不再用 plat 默认补回去.

        降级/类型变更: 只继承少量指定项, 不补目标版本全量默认.

        Returns:
            (target_conf_map, cluster_upsert_map, stale_conf_names)
            target_conf_map: 给 actuator 渲染的完整目标配置(含 plat/APP 默认补项)
            cluster_upsert_map: 仅源 CLUSTER 上实际有过的项(改名后), 给 dbconfig UPDATE
            stale_conf_names: 源版本 conf_file 下需要清理的配置项名
        """
        src_content = self._query_dbconf_map(
            bk_biz_id=bk_biz_id,
            level_name=LevelName.CLUSTER,
            level_value=cluster_domain,
            cluster_type=cluster_type,
            conf_file=current_version,
        )
        conf_result = self.redis_conf_names_by_cluster_type(
            cluster_type,
            current_version,
            target_cluster_type=cluster_type,
            target_version=target_version,
        )
        # 返回值为元组 (conf_names, target_version_for_rename)
        conf_names, _target_version = conf_result if isinstance(conf_result, tuple) else (conf_result, None)
        is_version_upgrade = conf_names is None
        # 如果返回None，表示需要继承所有配置项（版本升级场景）
        if conf_names is None:
            conf_names = list(src_content.keys())

        # 获取目标版本plat级别的配置项
        target_plat_map = self._query_dbconf_map(
            bk_biz_id=PLAT_BIZ_ID,
            level_name=LevelName.PLAT,
            level_value=None,
            cluster_type=cluster_type,
            conf_file=target_version,
        )
        target_conf_names = list(target_plat_map.keys())
        rename_version = _target_version or ""
        renamed_src_map: Dict[str, str] = {}
        renamed_away: set = set()
        stale_conf_names: List[str] = []
        for conf_name in conf_names:
            # 先按目标版本改名, 再判断目标版本认不认这个配置项.
            # 顺序反过来就会漏: Redis 的 slave-*/ziplist-* 在 Valkey 的定义里叫
            # replica-*/listpack-*, 用旧名去查目标版本定义查不到, 会在改名之前就被
            # 过滤掉, 集群调过的取值直接丢失(_VALKEY_8_LEGACY_CONF_NAME_MAP 形同虚设).
            new_conf_name = self._replace_legacy_conf_name(conf_name, rename_version)
            if conf_name in src_content and new_conf_name in target_conf_names:
                renamed_src_map[new_conf_name] = src_content[conf_name]
            if conf_name in src_content:
                if conf_name == "cluster-enabled" and current_version == RedisVersion.Redis20.value:
                    continue
                stale_conf_names.append(conf_name)
                if new_conf_name != conf_name:
                    renamed_away.add(conf_name)

        if not is_version_upgrade:
            return renamed_src_map, dict(renamed_src_map), stale_conf_names

        # 升级: 按目标 plat schema 填值. 业务级 MAP 已继承 plat, 缺项再回落 plat.
        target_default_map = dict(target_plat_map)
        target_app_map = self._query_dbconf_map(
            bk_biz_id=bk_biz_id,
            level_name=LevelName.APP,
            level_value=str(bk_biz_id),
            cluster_type=cluster_type,
            conf_file=target_version,
        )
        target_default_map.update(target_app_map)
        target_conf_map: Dict[str, str] = {}
        for new_name in target_conf_names:
            if new_name in renamed_src_map:
                target_conf_map[new_name] = renamed_src_map[new_name]
            elif new_name in renamed_away:
                continue
            elif new_name in target_default_map:
                target_conf_map[new_name] = target_default_map[new_name]
        # CLUSTER 层只写源集群客制项, plat/APP 补出来的新项不下发成集群覆盖
        return target_conf_map, dict(renamed_src_map), stale_conf_names

    # redis 原地升级更新dbconfig
    def redis_cluster_version_update_dbconfig(self, cluster_map: dict):
        # 如果版本没变化，不需要更新
        if cluster_map["current_version"] == cluster_map["target_version"]:
            return True
        _target_conf_map, cluster_upsert_map, stale_conf_names = self.build_target_version_conf_map(
            bk_biz_id=cluster_map["bk_biz_id"],
            cluster_domain=cluster_map["cluster_domain"],
            cluster_type=cluster_map["cluster_type"],
            current_version=cluster_map["current_version"],
            target_version=cluster_map["target_version"],
        )
        conf_items = [
            {"conf_name": conf_name, "conf_value": conf_value, "op_type": OpType.UPDATE}
            for conf_name, conf_value in cluster_upsert_map.items()
        ]
        remove_items = [{"conf_name": conf_name, "op_type": OpType.REMOVE} for conf_name in stale_conf_names]
        upsert_param = {
            "conf_file_info": {
                "conf_file": "",  # 需要替换成真实值
                "conf_type": ConfigTypeEnum.DBConf,
                "namespace": "",  # 需要替换成真实值
            },
            "conf_items": [],  # 需要替换成真实值
            "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
            "confirm": DEFAULT_CONFIG_CONFIRM,
            "req_type": ReqType.SAVE_AND_PUBLISH,
            "bk_biz_id": str(cluster_map["bk_biz_id"]),
            "level_name": LevelName.CLUSTER,
            "level_value": "",  # 需要替换成真实值
        }
        # 先删除
        upsert_param["conf_file_info"]["namespace"] = cluster_map["cluster_type"]
        upsert_param["conf_file_info"]["conf_file"] = cluster_map["current_version"]
        upsert_param["conf_items"] = remove_items
        upsert_param["level_value"] = cluster_map["cluster_domain"]
        logger.info(_("删除集群:{} redis配置,upsert_param:{}".format(cluster_map["cluster_domain"], upsert_param)))
        DBConfigApi.upsert_conf_item(upsert_param)

        # 再写入
        upsert_param["conf_file_info"]["namespace"] = cluster_map["cluster_type"]
        upsert_param["conf_file_info"]["conf_file"] = cluster_map["target_version"]
        upsert_param["conf_items"] = conf_items
        upsert_param["level_value"] = cluster_map["cluster_domain"]
        logger.info(_("更新集群:{} redis配置 为 目标集群的配置,upsert_param:{}".format(cluster_map["cluster_domain"], upsert_param)))
        DBConfigApi.upsert_conf_item(upsert_param)
        return True

    def redis_clusters_version_update_dbconfig(self, cluster_map: dict):
        """批量更新同 pair 兄弟集群的 dbconfig 版本配置, 共享 _dbconf_map_cache 复用目标 PLAT/APP 查询."""
        for item in cluster_map.get("clusters") or []:
            self.redis_cluster_version_update_dbconfig(item)
        return True

    # redis proxy 原地升级/降级
    def redis_proxy_upgrade_online_payload(self, **kwargs) -> dict:
        params = kwargs["params"]
        proxy_pkg: Package = None
        if is_twemproxy_proxy_type(params["cluster_type"]):
            pkg_type, series = MediumEnum.Twemproxy, TwemproxyVersion.TwemproxyLatest.value
        elif is_predixy_proxy_type(params["cluster_type"]):
            pkg_type, series = MediumEnum.Predixy, PredixyVersion.PredixyLatest.value
        else:
            pkg_type, series = None, None
        upgrade_target = RedisUpgradeTarget.from_dict(params.get("upgrade_target"))
        if upgrade_target and pkg_type:
            # 升级指定目标版本: 不限定版本阶段与 *-latest 系列
            proxy_pkg = RedisUpgradePackageResolver([pkg_type.value]).package(upgrade_target)
        elif pkg_type:
            proxy_pkg = get_redis_package_v2_release(pkg_type=pkg_type, series=series)

        if "password" in params:
            password = params["password"]
        else:
            cluster_id = params.get("cluster_id") or (self.cluster or {}).get("cluster_id")
            if cluster_id is None:
                raise KeyError("password")
            passwd_ret = PayloadHandler.redis_get_password_by_cluster_id(int(cluster_id))
            password = passwd_ret.get("redis_proxy_password", "")

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.PROXY_VERSION_UPGRADE.value,
            "payload": {
                "pkg": proxy_pkg.name,
                "pkg_md5": proxy_pkg.md5,
                "ip": params["ip"],
                "port": params["port"],
                "password": password,
                "cluster_type": params["cluster_type"],
            },
        }

    # redis cluster failover
    def redis_cluster_failover(self, **kwargs) -> dict:
        """
        params:
        {
            "redis_password":"xxxx", # 可省略, 改由 cluster_id 在运行态懒加载
            "cluster_id": 123,
            "bk_biz_id": 1,
            "redis_master_slave_pairs":[
                {
                    "master": {"ip":"a.a.a.a","port":30000},
                    "slave": {"ip":"b.b.b.b","port":30000}
                },
                {
                    "master": {"ip":"a.a.a.a","port":30001},
                    "slave": {"ip":"b.b.b.b","port":30001}
                }
            ],
            "force":false
        }
        """
        params = kwargs["params"]
        cluster_id = params.get("cluster_id") or (self.cluster or {}).get("cluster_id")
        if "redis_password" in params:
            redis_password = params["redis_password"]
        else:
            if cluster_id is None:
                raise KeyError("redis_password")
            passwd_ret = PayloadHandler.redis_get_password_by_cluster_id(int(cluster_id))
            redis_password = passwd_ret.get("redis_password", "")

        if "cache_backup_mode" in params:
            cache_backup_mode = params["cache_backup_mode"]
        elif cluster_id is not None:
            bk_biz_id = (
                params.get("bk_biz_id")
                or (self.cluster or {}).get("bk_biz_id")
                or (self.ticket_data or {}).get("bk_biz_id")
            )
            cache_backup_mode = (
                get_cache_backup_mode(bk_biz_id=bk_biz_id, cluster_id=int(cluster_id)) if bk_biz_id is not None else ""
            )
        else:
            cache_backup_mode = ""

        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.CLUSTER_FAILOVER.value,
            "payload": {
                "redis_password": redis_password,
                # 可选; cache 口径集群传 cluster_type 后, actuator 会在 failover 前后
                # 翻转 appendonly(升主前关、降从后开), 避免从库带着 AOF 被提升为主.
                "cluster_type": params.get("cluster_type", ""),
                # 降级方向(old_master 变从库)的 appendonly 目标值: rdb → no, aof/未配置 → yes
                "cache_backup_mode": cache_backup_mode,
                "redis_master_slave_pairs": params["redis_master_slave_pairs"],
                "force": False,
            },
        }

    # redis slots 迁移，redis slots migrate

    def redis_slots_migrate_4_expansion(self, **kwargs) -> dict:
        """
        {
            "src_node":{
                "ip":"a.0.0.1",
                "port":40000,
                "password":"xxxx"
            },
            "dst_node":{
                "ip":"b.0.0.1",
                "port":47001,
                "password":"xxxx"
            },
            "is_delete_node":false,
            "migrate_specified_slot":false,
            "to_be_del_nodes_addr":[]
            "slots":""
        }
        """
        params = kwargs["params"]
        print(f"params:{params}")
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.SLOTS_MIGRATE.value,
            "payload": {
                "src_node": params["src_node"],
                "dst_node": params["dst_node"],
                "is_delete_node": False,
                "to_be_del_nodes_addr": [],
                "migrate_specified_slot": False,
                "slots": "",
            },
        }

    def redis_slots_migrate_4_hotkey(self, **kwargs) -> dict:
        """
        {
            "src_node":{
                "ip":"a.0.0.1",
                "port":40000,
                "password":"xxxx"
            },
            "dst_node":{
                "ip":"b.0.0.1",
                "port":47001,
                "password":"xxxx"
            },
            "slots":"0-100"
            "is_delete_node":false,
            "migrate_specified_slot":true,
            "to_be_del_nodes_addr":[]
        }
        """
        params = kwargs["params"]
        print(f"params:{params}")
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.SLOTS_MIGRATE.value,
            "payload": {
                "src_node": params["src_node"],
                "dst_node": params["dst_node"],
                "slots": params["slots"],
                "migrate_specified_slot": True,
                "is_delete_node": False,
                "to_be_del_nodes_addr": [],
            },
        }

    def redis_slots_migrate_4_contraction(self, **kwargs) -> dict:
        """
        {
            "src_node":{
                "ip":"a.0.0.1",
                "port":40000,
                "password":"xxxx"
            },
            "dst_node":{
                "ip":"b.0.0.1",
                "port":47001,
                "password":"xxxx"
            },
            "is_delete_node":True,
            to_be_del_nodes_addr:[xx,xx]
            "migrate_specified_slot":false,
            "slots":""
        }
        """
        params = kwargs["params"]
        print(f"params:{params}")
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.SLOTS_MIGRATE.value,
            "payload": {
                "src_node": params["src_node"],
                "dst_node": params["dst_node"],
                "is_delete_node": True,
                "to_be_del_nodes_addr": params["to_be_del_nodes_addr"],
                "migrate_specified_slot": False,
                "slots": "",
            },
        }

    def predixy_config_servers_rewrite(self, **kwargs) -> dict:
        """
        Predixy配置文件servers rewrite
        """
        params = kwargs["params"]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": RedisActuatorActionEnum.PREDIXY_CONFIG_SERVERS_REWRITE.value,
            "payload": {
                "predixy_ip": params["predixy_ip"],
                "predixy_port": params["predixy_port"],
                "to_remove_servers": params.get("to_remove_servers", []),
            },
        }

    def redis_maxmemory_dynamically_set(self, **kwargs) -> dict:
        """
        Redis动态设置 maxmemory
        """
        params = kwargs["params"]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.MAXMEMORY_DYNAMICALLY_SET.value,
            "payload": {
                "ip": params["ip"],
                "ports": params["ports"],
            },
        }

    def redis_config_set(self, **kwargs) -> dict:
        """
        Redis动态设置配置
        """
        params = kwargs["params"]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.CONFIG_SET.value,
            "payload": {
                "ip": params["ip"],
                "ports": params["ports"],
                "role": params["role"],
                "config_set_map": params["config_set_map"],
                "sync_to_config_file": params.get("sync_to_config_file", True),
            },
        }

    def redis_load_modules(self, **kwargs) -> dict:
        """
        Redis加载模块
        """
        params = kwargs["params"]
        redis_modules_pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisModules)
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.LOAD_MODULES.value,
            "payload": {
                "redis_modules_pkg": {"pkg": redis_modules_pkg.name, "pkg_md5": redis_modules_pkg.md5},
                "ip": params["ip"],
                "ports": params["ports"],
                "load_modules_detail": params["load_modules_detail"],
            },
        }

    def predixy_add_modules_cmds(self, **kwargs) -> dict:
        """
        Predixy添加模块命令
        """
        params = kwargs["params"]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.PREDIXY_ADD_MODULES_CMDS.value,
            "payload": {
                "ip": params["ip"],
                "port": params["port"],
                "load_modules": params["load_modules"],
                "cluster_type": params["cluster_type"],
            },
        }

    def redis_cluster_add_modules_update_dbconfig(self, cluster_map: dict) -> dict:
        """
        Redis集群添加模块更新dbconfig
        """
        cluster_id = cluster_map["cluster_id"]
        load_modules = cluster_map["load_modules"]
        cluster = Cluster.objects.get(id=cluster_id)
        dst_conf_upsert_items = [
            {"conf_name": "loadmodule", "conf_value": ",".join(load_modules), "op_type": "update"}
        ]
        # 如果 load_modules中包含 jlsy-b2,则 appendonly 为no
        if "jlsy-b2" in load_modules:
            dst_conf_upsert_items.append({"conf_name": "appendonly", "conf_value": "no", "op_type": "update"})

        upsert_param = {
            "conf_file_info": {
                "conf_file": cluster.major_version,
                "conf_type": ConfigTypeEnum.DBConf,
                "namespace": cluster.cluster_type,
            },
            "conf_items": dst_conf_upsert_items,
            "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
            "confirm": DEFAULT_CONFIG_CONFIRM,
            "req_type": ReqType.SAVE_AND_PUBLISH,
            "bk_biz_id": str(cluster.bk_biz_id),
            "level_name": LevelName.CLUSTER,
            "level_value": cluster.immute_domain,
        }
        DBConfigApi.upsert_conf_item(upsert_param)

    def redis_client_conns_kill(self, **kwargs) -> dict:
        """
        Redis kill客户端连接
        """
        params = kwargs["params"]
        cluster = Cluster.objects.get(id=params["cluster_id"])
        # proxy ips排除在kill client conn之外
        proxy_ips = set()
        for proxy in cluster.proxyinstance_set.filter(status=InstanceStatus.RUNNING):
            proxy_ips.add(proxy.machine.ip)
        # 获取 ip 上的ports
        ports = []
        for inst in cluster.storageinstance_set.filter(machine__ip=params["ip"]):
            ports.append(inst.port)
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.CLIENT_CONNS_KILL.value,
            "payload": {"ip": params["ip"], "ports": ports, "excluded_ips": list(proxy_ips), "is_force": False},
        }

    def redis_custer_rename_domain_update_dbconfig(self, cluster_map: dict) -> Any:
        """
        redis 集群重命名domain更新dbconfig
        """
        bill_id = cluster_map["bill_id"]
        cluster_id = cluster_map["cluster_id"]
        old_domain = cluster_map["old_domain"]
        new_domain = cluster_map["new_domain"]
        cluster = Cluster.objects.get(id=cluster_id)
        conf_type = ConfigTypeEnum.DBConf
        data_type = "redis_cluster_rename_domain_dbconf"
        logger.info(f"redis cluster {cluster_id} rename domain {old_domain} to {new_domain} update dbconfig")
        # 获取原集群的storage dbconfig配置
        old_dbconfig_data = self.get_dbconfig_for_swap(
            bill_id=bill_id,
            src_cluster_addr=old_domain,
            dst_cluster_addr="",
            bk_biz_id=str(cluster.bk_biz_id),
            cluster_domain=old_domain,
            cluster_version=cluster.major_version,
            cluster_type=cluster.cluster_type,
            conf_type=conf_type,
            data_type=data_type,
        )
        conf_result = self.redis_conf_names_by_cluster_type(cluster.cluster_type, cluster.major_version)
        # 返回值为元组 (conf_names, target_version_for_rename)
        conf_names, target_version = conf_result if isinstance(conf_result, tuple) else (conf_result, None)
        # 处理返回值为None的情况（虽然域名重命名场景不应该返回None，但为了健壮性）
        if conf_names is None:
            conf_names = list(old_dbconfig_data["content"].keys())
        update_conf_items = []
        for conf_name in conf_names:
            if conf_name in old_dbconfig_data["content"]:
                # 如果目标版本>=5，需要将slave-lazy-flush替换为replica-lazy-flush
                new_conf_name = self._replace_legacy_conf_name(conf_name, target_version)
                update_conf_items.append(
                    {
                        "conf_name": new_conf_name,
                        "conf_value": old_dbconfig_data["content"][conf_name],
                        "op_type": OpType.UPDATE,
                    }
                )
        # 更新新域名storage dbconfig配置中
        upsert_param = {
            "conf_file_info": {
                "conf_file": cluster.major_version,
                "conf_type": ConfigTypeEnum.DBConf,
                "namespace": cluster.cluster_type,
            },
            "conf_items": update_conf_items,
            "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
            "confirm": DEFAULT_CONFIG_CONFIRM,
            "req_type": ReqType.SAVE_AND_PUBLISH,
            "bk_biz_id": str(cluster.bk_biz_id),
            "level_name": LevelName.CLUSTER,
            "level_value": new_domain,
        }
        DBConfigApi.upsert_conf_item(upsert_param)

        conf_type = ConfigTypeEnum.ProxyConf
        data_type = "redis_cluster_rename_domain_proxyconf"
        # 获取原集群的proxy  dbconfig配置
        old_proxyconfig_data = self.get_dbconfig_for_swap(
            bill_id=bill_id,
            src_cluster_addr=old_domain,
            dst_cluster_addr="",
            bk_biz_id=cluster.bk_biz_id,
            cluster_domain=old_domain,
            cluster_version=cluster.proxy_version,
            cluster_type=cluster.cluster_type,
            conf_type=conf_type,
            data_type=data_type,
        )
        conf_names = ["port"]
        update_conf_items = []
        for conf_name in conf_names:
            if conf_name in old_proxyconfig_data["content"]:
                update_conf_items.append(
                    {
                        "conf_name": conf_name,
                        "conf_value": old_proxyconfig_data["content"][conf_name],
                        "op_type": OpType.UPDATE,
                    }
                )
        # 更新新域名proxy dbconfig配置中
        upsert_param = {
            "conf_file_info": {
                "conf_file": cluster.proxy_version,
                "conf_type": ConfigTypeEnum.ProxyConf,
                "namespace": cluster.cluster_type,
            },
            "conf_items": update_conf_items,
            "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
            "confirm": DEFAULT_CONFIG_CONFIRM,
            "req_type": ReqType.SAVE_AND_PUBLISH,
            "bk_biz_id": str(cluster.bk_biz_id),
            "level_name": LevelName.CLUSTER,
            "level_value": new_domain,
        }
        DBConfigApi.upsert_conf_item(upsert_param)

    def tendisplus_reshape(self, **kwargs) -> dict:
        """
        tendisplus reshape
        """
        params = kwargs["params"]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.RESHAPE.value,
            "payload": {
                "instances": params["instances"],
                "redis_password": params["redis_password"],
            },
        }

    def redis_clsuter_reset_flush_meet(self, **kwargs) -> dict:
        """
        redis cluster reset+flush+meet
        """
        params = kwargs["params"]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.CLUSTER_RESET_FLUSH_MEET.value,
            "payload": {
                "reset_flush_meet_params": params["reset_flush_meet_params"],
            },
        }

    def redis_replicas_force_resync(self, **kwargs) -> dict:
        """
        redis replicas force resync
        """
        params = kwargs["params"]
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": DBActuatorTypeEnum.Redis.value + "_" + RedisActuatorActionEnum.REPLICAS_FORCE_RESYNC.value,
            "payload": {
                "slave_ip": params["slave_ip"],
                "slave_ports": params["slave_ports"],
            },
        }

    def update_cluster_module(self, cluster_map: dict) -> bool:
        """
        更新nodes cluster_module记录
        """
        cluster_id = cluster_map["cluster_id"]
        new_module_names = set(cluster_map.get("load_modules", []))

        # 获取现有记录
        obj, created = ClusterRedisModuleAssociate.objects.get_or_create(
            cluster_id=cluster_id, defaults={"module_names": list(new_module_names)}
        )
        if not created:
            # 如果记录已存在，合并现有的模块列表和新的模块列表
            current_module_names = set(obj.module_names)
            if current_module_names != new_module_names:
                updated_module_names = list(current_module_names | new_module_names)
                obj.module_names = updated_module_names
                obj.save()
        return True

    def hotkey_analysis_payload(self, **kwargs) -> dict:
        """
        分析热key
        """
        return {
            "db_type": DBActuatorTypeEnum.Redis.value,
            "action": RedisActuatorActionEnum.HOTKEY_ANALYSIS.value,
            "payload": {},
        }
