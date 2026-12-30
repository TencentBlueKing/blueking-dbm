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
import concurrent.futures
import hashlib
import json
import logging.config
import re
from collections import defaultdict
from typing import Any, Dict, List, Tuple

from django.utils.translation import gettext as _

from backend.components import DBConfigApi, DRSApi
from backend.components.dbconfig.constants import FormatType, LevelName, OpType, ReqType
from backend.configuration.constants import DBType
from backend.constants import IP_PORT_DIVIDER
from backend.db_meta.api.cluster.apis import query_cluster_by_hosts
from backend.db_meta.enums import ClusterType, InstanceRole, InstanceStatus
from backend.db_meta.exceptions import InstanceNotExistException
from backend.db_meta.models import Cluster
from backend.db_meta.models.instance import StorageInstance
from backend.db_package.models import Package
from backend.db_package.models.db_version import DBVersion
from backend.db_services.redis.util import (
    is_predixy_proxy_type,
    is_redis_cluster_protocal,
    is_redis_instance_type,
    is_seg_range_shard_type,
    is_tendisplus_instance_type,
    is_tendisssd_instance_type,
    is_twemproxy_proxy_type,
)
from backend.flow.consts import (
    DEFAULT_CONFIG_CONFIRM,
    DEFAULT_DB_MODULE_ID,
    DEFAULT_REDIS_DBNUM,
    DEFAULT_TWEMPROXY_ADMIN_PORT_EXTRA,
    ConfigFileEnum,
    ConfigTypeEnum,
    MediumEnum,
    RedisCapacityUpdateType,
    RedisRole,
)
from backend.flow.utils.base.payload_handler import PayloadHandler
from backend.flow.utils.redis.redis_cluster_nodes import decode_cluster_nodes
from backend.flow.utils.redis.redis_package_resolver import (
    RedisUpgradePackageResolver,
    RedisUpgradeTargetError,
    compare_db_version,
    is_compatible_upgrade_engine,
    is_cross_engine,
    proxy_pkg_type,
    storage_pkg_type,
    upgrade_db_versions,
)
from backend.flow.utils.redis.redis_util import version_ge, version_gt
from backend.utils.string import base64_encode

logger = logging.getLogger("flow")


class TwemproxyBackendItem:
    def __init__(self, addr: str, app: str, seg_start: int, seg_end: int, weight: int):
        self.addr = addr
        self.app = app
        self.segment_start = seg_start
        self.segment_end = seg_end
        self.weight = weight

    # String 用于打印
    def __str__(self):
        return f"{self.addr} {self.app} {self.segment_start}-{self.segment_end} {self.weight}"

    # StringWithoutApp 不带app信息
    def string_without_app(self):
        return f"{self.addr} {self.segment_start}-{self.segment_end} {self.weight}"

    # StringWithoutWeight
    def string_without_weight(self):
        return f"{self.addr} {self.app} {self.segment_start}-{self.segment_end}"


def decode_twemproxy_backends(backends_str: str) -> Tuple[List[TwemproxyBackendItem], Dict[str, TwemproxyBackendItem]]:
    backend_list = []
    backend_addr_map = {}
    backends_str = backends_str.strip()
    lines = backends_str.split("\n")
    for line in lines:
        line = line.strip()
        list01 = line.split()
        if len(list01) != 4:
            err = f"twemproxy backend:{line} format not correct"
            raise ValueError(err)
        backend_item = TwemproxyBackendItem(
            addr=list01[0],
            app=list01[1],
            seg_start=int(list01[2].split("-")[0]),
            seg_end=int(list01[2].split("-")[1]),
            weight=int(list01[3]),
        )
        backend_list.append(backend_item)
        backend_addr_map[backend_item.addr] = backend_item
    return backend_list, backend_addr_map


class PredixyInfoServer:
    """
    predixy info server项
    """

    def __init__(self):
        self.server = ""
        self.role = ""
        self.group = ""
        self.dc = ""
        self.current_is_fail = 0
        self.connections = 0
        self.connect = 0
        self.requests = 0
        self.responses = 0
        self.send_bytes = 0
        self.recv_bytes = 0

    def __str__(self):
        return f"Server:{self.server} Role:{self.role} Group:{self.group} DC:{self.dc}"


def decode_predixy_info_servers(info_str) -> List[PredixyInfoServer]:
    """
    解析predixy info servers
    """
    rets = []
    info_list = info_str.split("\n")
    item = PredixyInfoServer()
    for info_item in info_list:
        info_item = info_item.strip()
        if info_item.startswith("#"):
            continue
        if len(info_item) == 0:
            if item.server != "":
                rets.append(item)
                item = PredixyInfoServer()
            continue
        list01 = info_item.split(":", 1)
        if len(list01) < 2:
            continue
        if list01[0] == "Server":
            item.server = list01[1]
        elif list01[0] == "Role":
            item.role = list01[1]
        elif list01[0] == "Group":
            item.group = list01[1]
        elif list01[0] == "DC":
            item.dc = list01[1]
        elif list01[0] == "CurrentIsFail":
            item.current_is_fail = int(list01[1])
        elif list01[0] == "Connections":
            item.connections = int(list01[1])
        elif list01[0] == "Connect":
            item.connect = int(list01[1])
        elif list01[0] == "Requests":
            item.requests = int(list01[1])
        elif list01[0] == "Responses":
            item.responses = int(list01[1])
        elif list01[0] == "SendBytes":
            item.send_bytes = int(list01[1])
        elif list01[0] == "RecvBytes":
            item.recv_bytes = int(list01[1])
    return rets


def check_cluster_proxy_backends_consistent(cluster_id: int):
    cluster: Cluster = None
    try:
        cluster = Cluster.objects.get(id=cluster_id)
    except Cluster.DoesNotExist:
        raise Exception("src_cluster {} does not exist".format(cluster_id))

    passwd_ret = PayloadHandler.redis_get_password_by_cluster_id(cluster_id)
    proxy_addrs = []
    proxys_backend_md5 = []
    if is_twemproxy_proxy_type(cluster.cluster_type):
        # twemproxy 集群
        for proxy in cluster.proxyinstance_set.all():
            proxy_addrs.append(proxy.machine.ip + ":" + str(proxy.port + DEFAULT_TWEMPROXY_ADMIN_PORT_EXTRA))
        resp = DRSApi.twemproxy_rpc(
            {
                "addresses": proxy_addrs,
                "db_num": DEFAULT_REDIS_DBNUM,
                "password": "",
                "command": "get nosqlproxy servers",
                "bk_cloud_id": cluster.bk_cloud_id,
            }
        )
        for ele in resp:
            backends_ret, _ = decode_twemproxy_backends(ele["result"])
            sorted_backends = sorted(backends_ret, key=lambda x: x.segment_start)
            sorted_str = ""
            for bck in sorted_backends:
                sorted_str += bck.string_without_app() + "\n"
            # 求sorted_str的md5值
            md5 = hashlib.md5(sorted_str.encode("utf-8")).hexdigest()
            proxys_backend_md5.append(
                {
                    "proxy_addr": ele["address"],
                    "backend_md5": md5,
                }
            )
    elif is_predixy_proxy_type(cluster.cluster_type):
        # predixy 集群
        for proxy in cluster.proxyinstance_set.all():
            proxy_addrs.append(proxy.machine.ip + ":" + str(proxy.port))
        resp = DRSApi.redis_rpc(
            {
                "addresses": proxy_addrs,
                "db_num": DEFAULT_REDIS_DBNUM,
                "password": passwd_ret.get("redis_proxy_password"),
                "command": "info servers",
                "bk_cloud_id": cluster.bk_cloud_id,
            }
        )
        for ele in resp:
            backends_ret: list[PredixyInfoServer] = decode_predixy_info_servers(ele["result"])
            sorted_backends: list[PredixyInfoServer] = sorted(backends_ret, key=lambda x: x.server)
            sorted_str = ""
            for bck in sorted_backends:
                if bck.current_is_fail == 0:
                    sorted_str += bck.__str__() + "\n"
            # 求sorted_str的md5值
            md5 = hashlib.md5(sorted_str.encode("utf-8")).hexdigest()
            proxys_backend_md5.append(
                {
                    "proxy_addr": ele["address"],
                    "backend_md5": md5,
                }
            )
    # 检查md5是否一致
    sorted_md5 = sorted(proxys_backend_md5, key=lambda x: x["backend_md5"])
    if sorted_md5[0]["backend_md5"] != sorted_md5[-1]["backend_md5"]:
        logger.error(
            "proxy[{}->{}] backends is not same".format(sorted_md5[0]["proxy_addr"], sorted_md5[-1]["proxy_addr"])
        )
        raise Exception(
            "proxy[{}->{}] backends is not same".format(sorted_md5[0]["proxy_addr"], sorted_md5[-1]["proxy_addr"])
        )


def get_twemproxy_cluster_server_shards(bk_biz_id: int, cluster_id: int, other_to_master: dict) -> dict:
    """
    获取按 seg_range 分片集群的server_shards（含 Predixy TendisPlus 主从版）
    :param bk_biz_id: 业务id
    :param cluster_id: 集群id
    :param other_to_master: other实例 到 master实例的映射关系,格式为{a.a.a.a:30000 : b.b.b.b:30000}
    """
    cluster = Cluster.objects.get(id=cluster_id, bk_biz_id=bk_biz_id)
    if not is_seg_range_shard_type(cluster.cluster_type):
        return {}
    twemproxy_server_shards = defaultdict(dict)
    ipport_to_segment = {}
    for row in cluster.nosqlstoragesetdtl_set.all():
        ipport = row.instance.machine.ip + IP_PORT_DIVIDER + str(row.instance.port)
        ipport_to_segment[ipport] = row.seg_range

    for master_obj in cluster.storageinstance_set.filter(instance_role=InstanceRole.REDIS_MASTER.value):
        ejector_tuples = list(master_obj.as_ejector.select_related("receiver__machine").all())
        if ejector_tuples:
            master_ipport = master_obj.machine.ip + IP_PORT_DIVIDER + str(master_obj.port)
            seg_range = ipport_to_segment.get(master_ipport, "switched-0")
            twemproxy_server_shards[master_obj.machine.ip][master_ipport] = seg_range
            for tuple_obj in ejector_tuples:
                slave_obj = tuple_obj.receiver
                slave_ipport = slave_obj.machine.ip + IP_PORT_DIVIDER + str(slave_obj.port)
                twemproxy_server_shards[slave_obj.machine.ip][slave_ipport] = seg_range

    for other_ipport, master_ipport in other_to_master.items():
        if master_ipport not in ipport_to_segment:
            raise Exception(
                "master ipport {} not found seg_range, not belong cluster:{}??".format(
                    master_ipport, cluster.immute_domain
                )
            )
        other_list = other_ipport.split(IP_PORT_DIVIDER)
        other_ip = other_list[0]
        twemproxy_server_shards[other_ip][other_ipport] = ipport_to_segment[master_ipport]
    return twemproxy_server_shards


def set_backup_mode(immute_domain: str, bk_biz_id: str, namespace: str, value: str) -> Any:
    """
    设置备份备份方式
    """
    conf_items = [
        {
            "conf_name": "cache_backup_mode",
            "conf_value": value,
            "op_type": OpType.UPDATE,
        }
    ]
    data = DBConfigApi.upsert_conf_item(
        {
            "conf_file_info": {
                "conf_file": ConfigFileEnum.FullBackup.value,
                "conf_type": ConfigTypeEnum.Config.value,
                "namespace": namespace,
            },
            "conf_items": conf_items,
            "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
            "confirm": DEFAULT_CONFIG_CONFIRM,
            "req_type": ReqType.SAVE_AND_PUBLISH,
            "bk_biz_id": bk_biz_id,
            "level_name": LevelName.CLUSTER,
            "level_value": immute_domain,
        }
    )
    return data


def get_cache_backup_mode(bk_biz_id: int, cluster_id: int) -> str:
    """
    获取集群的cache_backup_mode
    :param bk_biz_id: 业务id
    :param cluster_id: 集群id
    """
    query_params = {
        "bk_biz_id": str(bk_biz_id),
        "level_name": LevelName.CLUSTER.value,
        "level_value": "",
        "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
        "conf_file": ConfigFileEnum.FullBackup.value,
        "conf_type": ConfigTypeEnum.Config.value,
        "namespace": ClusterType.TendisTwemproxyRedisInstance.value,
        "format": FormatType.MAP.value,
    }
    if cluster_id == 0:
        # 获取业务级别的配置
        query_params["level_name"] = LevelName.APP.value
        query_params["level_value"] = str(bk_biz_id)
        resp = DBConfigApi.query_conf_item(params=query_params)
        if resp["content"]:
            return resp["content"].get("cache_backup_mode", "")
    cluster: Cluster = None
    try:
        cluster = Cluster.objects.get(id=cluster_id, bk_biz_id=bk_biz_id)
    except Cluster.DoesNotExist:
        # 获取业务级别的配置
        query_params["level_name"] = LevelName.APP.value
        query_params["level_value"] = str(bk_biz_id)
        resp = DBConfigApi.query_conf_item(params=query_params)
        if resp["content"]:
            return resp["content"].get("cache_backup_mode", "")
    if not is_redis_instance_type(cluster.cluster_type):
        return ""
    # 获取集群级别的配置
    query_params["level_name"] = LevelName.CLUSTER.value
    query_params["level_value"] = cluster.immute_domain
    query_params["namespace"] = cluster.cluster_type
    try:
        resp = DBConfigApi.query_conf_item(params=query_params)
        if resp["content"]:
            return resp["content"].get("cache_backup_mode", "")
    except Exception:
        return "aof"
    # 集群级没有配置时显式返回空串(消费方按未配置口径处理), 避免隐式返回 None
    return ""


def get_storage_versions_by_cluster_type(cluster_type: str) -> list:
    """
    根据 cluster_type 返回对应存储主版本
    如: cluster_type==ClusterType.TendisPredixyRedisCluster
    返回结果 ['Redis-7', 'Redis-6', 'Redis-5', 'Redis-4t', 'Redis-4', 'Redis-3', 'Redis-2']
    """
    if is_redis_instance_type(cluster_type):
        ret = Package.objects.filter(db_type=DBType.Redis.value, pkg_type=MediumEnum.Redis.value).values_list(
            "version", flat=True
        )
        return list(ret)
    elif is_tendisplus_instance_type(cluster_type):
        ret = Package.objects.filter(db_type=DBType.Redis.value, pkg_type=MediumEnum.TendisPlus.value).values_list(
            "version", flat=True
        )
        return list(ret)
    elif is_tendisssd_instance_type(cluster_type):
        ret = Package.objects.filter(db_type=DBType.Redis.value, pkg_type=MediumEnum.TendisSsd.value).values_list(
            "version", flat=True
        )
        return list(ret)
    raise Exception(_("集群类型:{} 不是一个 redis 集群类型?").format(cluster_type))


def get_storage_version_names_by_cluster_type(cluster_type: str, trimSuffix: bool = False) -> list:
    """
    根据 cluster_type 返回对应存储详细版本
    如: cluster_type==ClusterType.TendisPredixyRedisCluster
    返回结果 ['redis-7.2.3.tar.gz','redis-6.2.14.tar.gz']

    trimSuffix默认为False,如果trimSuffix==True,则返回结果 ['redis-7.2.3','redis-6.2.14']
    """
    versions = []
    if is_redis_instance_type(cluster_type):
        ret = Package.objects.filter(db_type=DBType.Redis.value, pkg_type=MediumEnum.Redis.value).values_list(
            "name", flat=True
        )
        versions = list(ret)
    elif is_tendisplus_instance_type(cluster_type):
        ret = Package.objects.filter(db_type=DBType.Redis.value, pkg_type=MediumEnum.TendisPlus.value).values_list(
            "name", flat=True
        )
        versions = list(ret)
    elif is_tendisssd_instance_type(cluster_type):
        ret = Package.objects.filter(db_type=DBType.Redis.value, pkg_type=MediumEnum.TendisSsd.value).values_list(
            "name", flat=True
        )
        versions = list(ret)
    else:
        raise Exception(_("集群类型:{} 不是一个 redis 集群类型?").format(cluster_type))

    if trimSuffix:
        versions = [version.replace(".tar.gz", "") for version in versions]
        versions = [version.replace(".tgz", "") for version in versions]
    return versions


def upgrade_candidate_versions(pkg_type: str) -> List[DBVersion]:
    """候选版本: 节点介质类型下启用的 DBVersion, 且其下至少有一个启用的 Linux 介质; 不限定版本阶段"""
    versions = upgrade_db_versions([pkg_type]).filter(enable=True, has_enabled_package=True)
    return sorted(versions, key=lambda v: (bool(v.recommend), v.full_version_n), reverse=True)


def build_upgrade_version_item(db_version: DBVersion, running_versions: List[str]) -> Dict[str, Any]:
    series = db_version.version_series
    return {
        "db_version_id": db_version.id,
        "version_name": db_version.name,
        "full_version": db_version.full_version,
        "phase": db_version.phase or "",
        "series_name": series.name if series else "",
        "recommend": bool(db_version.recommend),
        "is_current": any(
            not is_cross_engine(db_version, v) and compare_db_version(db_version, v) == 0 for v in running_versions
        ),
    }


def get_cluster_storage_versions_for_upgrade(cluster_id: int, ip: str = None) -> List[Dict[str, Any]]:
    """
    获取集群可升级到的存储版本
    返回: [{db_version_id, version_name, full_version, phase, series_name, recommend, is_current}]
    """
    cluster = Cluster.objects.get(id=cluster_id)
    pkg_type = storage_pkg_type(cluster.cluster_type)
    if not pkg_type:
        return []
    online_redis_ver = get_cluster_redis_version(cluster_id, ip)
    versions = []
    for db_version in upgrade_candidate_versions(pkg_type):
        cmp = compare_db_version(db_version, online_redis_ver)
        if is_tendisssd_instance_type(cluster.cluster_type):
            # TendisSSD 不支持跨版本, 只能原版本重装
            if cmp != 0:
                continue
        elif not is_compatible_upgrade_engine(db_version, online_redis_ver) or cmp not in (0, 1):
            continue
        versions.append(build_upgrade_version_item(db_version, [online_redis_ver]))
    return versions


def get_major_version_by_version_name(name: str) -> str:
    """
    根据 name 返回对应主版本（版本管理V2 系列名）, 解析不出唯一版本时返回空串
    如: name=='redis-6.2.14'
    返回结果 'Redis-6'
    如: name=='predixy-1.4.0'
    返回结果 'Predixy-latest'
    """
    resolver = RedisUpgradePackageResolver()
    try:
        target = resolver.resolve_target(name)
    except RedisUpgradeTargetError:
        return ""
    return resolver.series_name(target)


def get_proxy_version_names_by_cluster_type(cluster_type: str, trimSuffix: bool = False) -> list:
    """
    根据 cluster_type 返回对应proxy详细版本
    如: cluster_type==ClusterType.TendisPredixyRedisCluster
    返回结果 ['predixy-1.4.0.tar.gz']

    trimSuffix默认为False,如果trimSuffix==True,则返回结果 ['predixy-1.4.0']
    """
    if is_predixy_proxy_type(cluster_type):
        pkg_type = MediumEnum.Predixy.value
    elif is_twemproxy_proxy_type(cluster_type):
        pkg_type = MediumEnum.Twemproxy.value
    else:
        raise Exception(_("集群类型:{} 不是一个 redis 集群类型?").format(cluster_type))

    versions = list(
        Package.objects.filter(db_type=DBType.Redis.value, pkg_type=pkg_type)
        .order_by("-priority", "-update_at")
        .values_list("name", flat=True)
        .distinct()
    )

    if trimSuffix:
        versions = [version.replace(".tar.gz", "") for version in versions]
        versions = [version.replace(".tgz", "") for version in versions]

    return versions


def get_cluster_proxy_version_for_upgrade(cluster_id: int, ip: str = None) -> List[Dict[str, Any]]:
    """
    获取集群可升级到的proxy版本
    返回: [{db_version_id, version_name, full_version, phase, series_name, recommend, is_current}]
    """
    cluster = Cluster.objects.get(id=cluster_id)
    pkg_type = proxy_pkg_type(cluster.cluster_type)
    if not pkg_type:
        raise Exception(_("集群类型:{} 不是一个 redis 集群类型?").format(cluster.cluster_type))
    running_versions = get_cluster_proxy_version(cluster_id, {ip} if ip else None)
    return [build_upgrade_version_item(v, running_versions) for v in upgrade_candidate_versions(pkg_type)]


def get_twemproxy_cluster_hash_tag(cluster_type: str, cluster_id: int) -> str:
    """
    获取twemproxy集群的hash_tag值
    如果集群类型不是twemproxy集群,则返回空字符串
    """
    if cluster_type and (not is_twemproxy_proxy_type(cluster_type)):
        return ""
    try:
        cluster = Cluster.objects.get(id=cluster_id)
        if not is_twemproxy_proxy_type(cluster.cluster_type):
            return ""
        resp = DBConfigApi.query_conf_item(
            params={
                "bk_biz_id": str(cluster.bk_biz_id),
                "level_name": LevelName.CLUSTER,
                "level_value": cluster.immute_domain,
                "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
                "conf_file": cluster.proxy_version,
                "conf_type": ConfigTypeEnum.ProxyConf,
                "namespace": cluster.cluster_type,
                "format": "map",
            }
        )
        if resp["content"]:
            return resp["content"].get("hash_tag", "")
    except Exception:
        return ""


def parse_online_twemproxy_version(raw_result: str) -> str:
    """解析 twemproxy stats 输出为标准版本字符串 (如 twemproxy-0.4.1-v28)."""
    if not raw_result:
        return ""
    version_str = json.loads(raw_result)["version"]
    version_str = "twemproxy-" + version_str.replace("rc-", "")
    version_str = version_str.replace("v0.", "v")
    return version_str


def parse_online_predixy_version(raw_result: str) -> str:
    """解析 predixy info Proxy 输出为标准版本字符串 (如 predixy-1.4.0)."""
    if not raw_result:
        return ""
    for line in raw_result.splitlines():
        if line.startswith("Version:"):
            return "predixy-" + line.split(":", 1)[1].strip()
    return ""


def parse_online_redis_version(raw_result: str) -> str:
    """解析 redis/valkey/tendisplus/tendisssd INFO SERVER 输出为标准版本字符串."""
    if not raw_result:
        return ""
    match = re.search(r"redis_version:(.*?)(?:\r?\n|$)", raw_result)
    if not match:
        return ""
    version_str = match.group(1).strip()

    # valkey 兼容 redis 协议，INFO SERVER 中 redis_version 只是兼容版本号(如 7.2.4)，
    # 真实的 valkey 版本需要看 valkey_version 字段，server_name 字段用于区分是否为 valkey
    server_name_match = re.search(r"server_name:(.*?)(?:\r?\n|$)", raw_result)
    if server_name_match and server_name_match.group(1).strip().lower() == "valkey":
        valkey_version_match = re.search(r"valkey_version:(.*?)(?:\r?\n|$)", raw_result)
        if valkey_version_match and valkey_version_match.group(1).strip():
            version_str = valkey_version_match.group(1).strip()
        return "valkey-" + version_str

    if version_str.find("-TRedis-") > 0:
        version_str = version_str.replace("TRedis", "rocksdb")
        return "redis-" + version_str
    elif version_str.find("-rocksdb-") > 0:
        return "tendisplus-" + version_str
    else:
        return "redis-" + version_str


def get_online_twemproxy_version(ip: str, port: int, bk_cloud_id: int) -> str:
    """
    连接twemproxy执行 stats 获取版本信息
    返回结果示例: 0.4.1-rc-v0.28
    """
    admin_port = port + DEFAULT_TWEMPROXY_ADMIN_PORT_EXTRA
    resp = DRSApi.twemproxy_rpc(
        {
            "addresses": [f"{ip}:{admin_port}"],
            "db_num": DEFAULT_REDIS_DBNUM,
            "password": "",
            "command": "stats",
            "bk_cloud_id": bk_cloud_id,
        }
    )
    if not resp or len(resp) == 0:
        return ""
    return parse_online_twemproxy_version(resp[0].get("result", ""))


def get_online_predixy_version(ip: str, port: int, bk_cloud_id: int, proxy_password: str) -> str:
    """
    连接predixy执行 info Proxy 获取版本信息
    返回结果示例: 1.4.0
    """
    resp = DRSApi.redis_rpc(
        {
            "addresses": [f"{ip}:{port}"],
            "db_num": DEFAULT_REDIS_DBNUM,
            "password": proxy_password,
            "command": "info Proxy",
            "bk_cloud_id": bk_cloud_id,
        }
    )
    if not resp or len(resp) == 0:
        return ""
    return parse_online_predixy_version(resp[0].get("result", ""))


def get_online_redis_version(ip: str, port: int, bk_cloud_id: int, redis_password: str) -> str:
    """
    连接redis 连接rediso server 获取版本信息
    返回结果示例: Redis v=6.2.5 sha=00000000:0 malloc=jemalloc-5.1.0 bits=64 build=973eacbbcafaadec
    """
    resp = DRSApi.redis_rpc(
        {
            "addresses": [f"{ip}:{port}"],
            "db_num": DEFAULT_REDIS_DBNUM,
            "password": redis_password,
            "command": "INFO SERVER",
            "bk_cloud_id": bk_cloud_id,
        }
    )
    if not resp or len(resp) == 0:
        return ""
    return parse_online_redis_version(resp[0].get("result", ""))


def get_proxy_version_by_ip(cluster_id: int, ip: str) -> str:
    """
    根据提供的IP获取 proxy 版本信息
    """
    cluster = Cluster.objects.prefetch_related(
        "proxyinstance_set",
        "proxyinstance_set__machine",
    ).get(id=cluster_id)
    passwd_ret = PayloadHandler.redis_get_password_by_cluster_id(cluster_id)
    proxy = cluster.proxyinstance_set.filter(status=InstanceStatus.RUNNING, machine__ip=ip).first()
    if not proxy:
        raise Exception(_("Redis集群 {} 中没有找到IP为 {} 且运行中的Proxy机器").format(cluster.immute_domain, ip))
    if is_predixy_proxy_type(cluster.cluster_type):
        return get_online_predixy_version(ip, proxy.port, cluster.bk_cloud_id, passwd_ret.get("redis_proxy_password"))
    elif is_twemproxy_proxy_type(cluster.cluster_type):
        return get_online_twemproxy_version(ip, proxy.port, cluster.bk_cloud_id)
    return "unknown cluster type"


def get_cluster_proxy_version(cluster_id: int, target_ips: set = None) -> list:
    """
    获取redis cluster proxy版本列表
    """
    cluster = Cluster.objects.prefetch_related(
        "proxyinstance_set",
        "proxyinstance_set__machine",
    ).get(id=cluster_id)
    versions = set()
    passwd_ret = PayloadHandler.redis_get_password_by_cluster_id(cluster_id)
    if is_predixy_proxy_type(cluster.cluster_type):
        for proxy in cluster.proxyinstance_set.filter(status=InstanceStatus.RUNNING):
            if not target_ips or proxy.machine.ip in target_ips:
                versions.add(
                    get_online_predixy_version(
                        proxy.machine.ip, proxy.port, cluster.bk_cloud_id, passwd_ret.get("redis_proxy_password")
                    )
                )
    elif is_twemproxy_proxy_type(cluster.cluster_type):
        for proxy in cluster.proxyinstance_set.filter(status=InstanceStatus.RUNNING):
            if not target_ips or proxy.machine.ip in target_ips:
                versions.add(get_online_twemproxy_version(proxy.machine.ip, proxy.port, cluster.bk_cloud_id))
    return list(versions)


def get_redis_version_by_ip(cluster_id: int, ip: str) -> str:
    cluster = Cluster.objects.prefetch_related(
        "storageinstance_set",
        "storageinstance_set__machine",
    ).get(id=cluster_id)
    passwd_ret = PayloadHandler.redis_get_password_by_cluster_id(cluster_id)
    instance = cluster.storageinstance_set.filter(status=InstanceStatus.RUNNING, machine__ip=ip).first()
    if not instance:
        raise Exception(_("redis集群 {} 中没有找到IP为 {} 且运行中的Backend机器").format(cluster.immute_domain, ip))
    return get_online_redis_version(ip, instance.port, cluster.bk_cloud_id, passwd_ret.get("redis_password"))


def get_cluster_redis_version(cluster_id: int, ip: str = None) -> str:
    """
    获取redis cluster redis版本
    """
    cluster = Cluster.objects.prefetch_related(
        "storageinstance_set",
        "storageinstance_set__machine",
    ).get(id=cluster_id)
    passwd_ret = PayloadHandler.redis_get_password_by_cluster_id(cluster_id)
    runnning_machines = cluster.storageinstance_set.filter(status=InstanceStatus.RUNNING)
    if not runnning_machines:
        raise Exception(_("redis集群 {} 没有running的机器??").format(cluster.immute_domain))

    if ip:
        target_machine = runnning_machines.filter(machine__ip=ip).first()
        if not target_machine:
            raise Exception(_("redis集群 {} 中没有找到IP为 {} 且运行中的机器").format(cluster.immute_domain, ip))

        return get_online_redis_version(
            target_machine.machine.ip, target_machine.port, cluster.bk_cloud_id, passwd_ret.get("redis_password")
        )

    with concurrent.futures.ThreadPoolExecutor() as executor:
        futures = [
            executor.submit(
                get_online_redis_version,
                machine.machine.ip,
                machine.port,
                cluster.bk_cloud_id,
                passwd_ret.get("redis_password"),
            )
            for machine in runnning_machines
        ]
        versions = [future.result() for future in concurrent.futures.as_completed(futures)]

    if not versions:
        raise Exception(_("无法从集群 {} 的任何运行中的机器获取Redis版本").format(cluster.immute_domain))

    highest_version = versions[0]
    for version in versions[1:]:
        if version_gt(version, highest_version):
            highest_version = version

    return highest_version


def get_cluster_capacity_info(cluster_id: int) -> Tuple[str, int, str, int, int]:
    """
    获取集群当前容量信息
    参数:
    - cluster_id: 集群id
    返回:
    - storage_version: 存储层版本
    - storage_spec_id: 规格id
    - storage_spec_str: 规格
    - machine_group_count: 机器组数量
    - shards_num: 分片数量
    """
    cluster = Cluster.objects.get(id=cluster_id)

    storage_machine = cluster.storageinstance_set.first().machine
    # master_insts 代表当前集群分片数
    master_insts = cluster.storageinstance_set.filter(
        instance_role=InstanceRole.REDIS_MASTER.value, status=InstanceStatus.RUNNING
    )
    # 当前master机器台数,代表当前集群机器组数
    master_machines = set()
    for storage_inst in master_insts:
        master_machines.add(storage_inst.machine.ip)
    storage_version = get_cluster_redis_version(cluster_id)
    storage_spec_id = storage_machine.spec_id
    storage_spec_str = storage_machine.spec_config["name"]
    machine_group_count = len(master_machines)
    shards_num = len(master_insts)
    return storage_version, storage_spec_id, storage_spec_str, machine_group_count, shards_num


def is_cluster_version_need_upgrade(cluster_id, cluster_type, major_version, new_storage_version) -> bool:
    """
    判断集群是否需要升级，减少复杂度
    """
    major_version_names = get_storage_versions_by_cluster_type(cluster_type)
    if new_storage_version in major_version_names:
        # 用户填入的是大版本号,Redis-6、Redis-5等
        # 大版本变了,替换变更
        if major_version != new_storage_version:
            return True
    else:
        # 用户填入的是详细版本号,redis-6.2.14、redis-5.0.11等
        # 详细版本变了,替换变更
        cluster_version = get_cluster_redis_version(cluster_id)
        if cluster_version != new_storage_version:
            return True
    return False


def get_cluster_capacity_update_required_info(
    cluster_id: int, new_storage_version: str, new_spec_id: int, new_machine_group_num: int, new_shards_num: int
) -> Tuple[str, int, int, str, list]:
    """
    获取集群容量变更所需信息

    参数:
    - cluster_id: 集群id
    - new_storage_version: 存储版本
    - new_spec_id: 规格id
    - new_machine_group_count: 机器组数量
    - new_shards_num: 新的分片数量
    返回:
    - capacity_update_type: 容量变更类型,原地变更(keep_current_machines)、替换变更(all_machines_replace)
    - require_spec_id 真实申请机器规格id
    - require_machine_group_num 真实需要申请的自己组数
    - err_msg 错误信息
    - old_machine_info: 可下架的老机器数

    2024-12 替换变更: 返回老机器ip列表，用于机器回收
    """
    # 默认替换变更,机器全部重新申请
    capacity_update_type = RedisCapacityUpdateType.ALL_MACHINES_REPLACE.value
    require_spec_id = int(new_spec_id)
    require_machine_group_num = new_machine_group_num
    old_machine_ips = set()
    old_machine_info = []
    err_msg = ""

    cluster = Cluster.objects.get(id=cluster_id)
    for obj in cluster.storageinstance_set.all():
        if obj.machine.ip not in old_machine_ips:
            m_desc = obj.machine.simple_desc
            old_machine_info.append(
                {
                    "ip": m_desc["ip"],
                    "bk_biz_id": m_desc["bk_biz_id"],
                    "bk_host_id": m_desc["bk_host_id"],
                    "bk_cloud_id": m_desc["bk_cloud_id"],
                }
            )
            old_machine_ips.add(obj.machine.ip)
    empty_info = []

    storage_machine = cluster.storageinstance_set.first().machine
    # 强制类型转换一下，避免因为类型不一致导致不相等
    if int(storage_machine.spec_id) != int(new_spec_id):
        # 规格变了,替换变更
        return capacity_update_type, require_spec_id, require_machine_group_num, err_msg, old_machine_info

    # master_insts 代表当前集群分片数
    master_insts = cluster.storageinstance_set.filter(
        instance_role=InstanceRole.REDIS_MASTER.value, status=InstanceStatus.RUNNING
    )
    # 当前master机器台数,代表当前集群机器组数
    master_machines = set()
    for storage_inst in master_insts:
        master_machines.add(storage_inst.machine.ip)

    if not is_tendisplus_instance_type(cluster_type=cluster.cluster_type):
        # 不是TendisPlus集群,分片数和以前保持一致
        new_shards_num = len(master_insts)

    if new_shards_num % new_machine_group_num != 0:
        # 分片数不能被机器组数整除,说明用户填入的分片数有问题
        err_msg = _("分片数 不能被 机器组数 整除")
        return capacity_update_type, 0, 0, err_msg, empty_info

    if len(master_insts) == new_shards_num and len(master_machines) == new_machine_group_num:
        # 集群机器规格、分片数、机器组数都没变,只是版本变了
        err_msg = _("集群机器规格、分片数、机器组数都没变,只是版本变了.请使用 版本升级 单据")
        return capacity_update_type, 0, 0, err_msg, empty_info

    if is_cluster_version_need_upgrade(cluster_id, cluster.cluster_type, cluster.major_version, new_storage_version):
        if new_shards_num == len(master_insts):
            return capacity_update_type, require_spec_id, require_machine_group_num, err_msg, old_machine_info
        else:
            err_msg = _("集群版本变更时,分片数不能变,请先使用 版本升级 单据")
            return capacity_update_type, 0, 0, err_msg, empty_info

    # 执行到这里,说明用户填入的版本号和当前集群版本号一致,规格id也一致
    if len(master_insts) == new_shards_num and len(master_machines) == new_machine_group_num:
        # 集群规格没变、版本没变、分片数没变、机器组数没变, 无需变更
        err_msg = _("当前集群规格、版本、分片数、机器组数均已满足,无需变更")
        return capacity_update_type, 0, 0, err_msg, empty_info

    if is_redis_cluster_protocal(cluster_type=cluster.cluster_type) and new_machine_group_num < 3:
        # redis 集群协议类型,机器组数不能小于3
        err_msg = _("redis 集群协议类型,机器组数不能小于3")
        return capacity_update_type, 0, 0, err_msg, empty_info

    if new_shards_num == len(master_insts):
        # 无论什么集群类型,集群分片数没变,走这个逻辑
        if new_machine_group_num > len(master_machines):
            # 机器数 变多,原地变更,通过实例部分迁移方式完成
            capacity_update_type = RedisCapacityUpdateType.KEEP_CURRENT_MACHINES.value
            require_machine_group_num = new_machine_group_num - len(master_machines)
            return capacity_update_type, require_spec_id, require_machine_group_num, err_msg, empty_info
        elif new_machine_group_num < len(master_machines):
            # 机器数 变少,替换变更,全部替换机器
            capacity_update_type = RedisCapacityUpdateType.ALL_MACHINES_REPLACE.value
            require_machine_group_num = new_machine_group_num
            return capacity_update_type, require_spec_id, require_machine_group_num, err_msg, old_machine_info

    if is_tendisplus_instance_type(cluster_type=cluster.cluster_type):
        # tendisplus集群
        if new_shards_num > len(master_insts):
            # tendislus集群,分片数变多
            if new_machine_group_num <= len(master_machines):
                # 机器数不变 or 变少，报错
                err_msg = _("tendisplus集群 分片数变多,不允许机器数不变 or 变少。如果有需要,请使用 集群分片数变更 单据")
                return capacity_update_type, 0, 0, err_msg, empty_info
            else:
                # 机器数变多
                capacity_update_type = RedisCapacityUpdateType.KEEP_CURRENT_MACHINES.value
                require_machine_group_num = new_machine_group_num - len(master_machines)
                return capacity_update_type, require_spec_id, require_machine_group_num, err_msg, empty_info
        elif new_shards_num < len(master_insts):
            # tendislus集群,分片数变少
            # 单机实例数不能变多，但是允许变少 by 20251224支持
            if new_machine_group_num > len(master_machines):
                # 机器数 变多，报错
                err_msg = _("tendisplus集群 分片数变少,不允许机器数不变 or 变多。如果有需要,请使用 集群分片数变更 单据")
            else:
                # 机器变少,不需要申请机器
                capacity_update_type = RedisCapacityUpdateType.KEEP_CURRENT_MACHINES.value
            return capacity_update_type, 0, 0, err_msg, empty_info


def get_cluster_info_by_cluster_id(cluster_id):
    """
    通过cluster_id集中获取集群信息
    """
    cluster = Cluster.objects.prefetch_related(
        "proxyinstance_set",
        "storageinstance_set",
        "proxyinstance_set__machine",
        "storageinstance_set__machine",
        "storageinstance_set__as_ejector",
    ).get(id=cluster_id)
    cluster_masters = None
    cluster_masters = cluster.storageinstance_set.filter(instance_role=InstanceRole.REDIS_MASTER.value)
    passwd_ret = PayloadHandler.redis_get_cluster_password(cluster)

    master_ports, slave_ports = defaultdict(list), defaultdict(list)
    master_ins_to_slave_ins, slave_ins_to_master_ins = defaultdict(), defaultdict()
    master_ip_to_slave_ip, slave_ip_to_master_ip = defaultdict(), defaultdict()
    master_slave_ins_pairs = []
    redis_ips = set()
    master_ips = set()
    slave_ips = set()
    redis_spec_config = {}

    # 获取redis的databases
    one_master = cluster.storageinstance_set.filter(
        instance_role=InstanceRole.REDIS_MASTER.value, status=InstanceStatus.RUNNING
    ).first()
    master_addrs = ["{}:{}".format(one_master.machine.ip, one_master.port)]
    resp = DRSApi.redis_rpc(
        {
            "addresses": master_addrs,
            "db_num": 0,
            "password": passwd_ret.get("redis_password"),
            "command": "confxx get databases",
            "bk_cloud_id": cluster.bk_cloud_id,
        }
    )
    databases = 2
    if len(resp) > 0 and resp[0].get("result", "") != "":
        databases = int(resp[0]["result"].split("\n")[1])

    for master_obj in cluster_masters:
        master_ports[master_obj.machine.ip].append(master_obj.port)
        redis_ips.add(master_obj.machine.ip)
        master_ips.add(master_obj.machine.ip)
        redis_spec_config = master_obj.machine.spec_config
        if master_obj.as_ejector and master_obj.as_ejector.first():
            my_slave_obj = master_obj.as_ejector.get().receiver
            redis_ips.add(my_slave_obj.machine.ip)
            slave_ips.add(my_slave_obj.machine.ip)
            slave_ports[my_slave_obj.machine.ip].append(my_slave_obj.port)
            master_ins_to_slave_ins[
                "{}{}{}".format(master_obj.machine.ip, IP_PORT_DIVIDER, master_obj.port)
            ] = "{}{}{}".format(my_slave_obj.machine.ip, IP_PORT_DIVIDER, my_slave_obj.port)
            master_slave_ins_pairs.append(
                {
                    "master": {"ip": master_obj.machine.ip, "port": master_obj.port},
                    "slave": {"ip": my_slave_obj.machine.ip, "port": my_slave_obj.port},
                }
            )
            ifslave = master_ip_to_slave_ip.get(master_obj.machine.ip)
            if ifslave and ifslave != my_slave_obj.machine.ip:
                raise Exception(
                    "unsupport mutil slave with cluster {} 4:{}".format(cluster.immute_domain, master_obj.machine.ip)
                )
            else:
                master_ip_to_slave_ip[master_obj.machine.ip] = my_slave_obj.machine.ip

            slave_ins_to_master_ins[
                "{}{}{}".format(my_slave_obj.machine.ip, IP_PORT_DIVIDER, my_slave_obj.port)
            ] = "{}{}{}".format(master_obj.machine.ip, IP_PORT_DIVIDER, master_obj.port)

            ifmaster = slave_ip_to_master_ip.get(my_slave_obj.machine.ip)
            if ifmaster and ifmaster != master_obj.machine.ip:
                raise Exception(
                    "unsupport mutil master for cluster {}:{}".format(cluster.immute_domain, my_slave_obj.machine.ip)
                )
            else:
                slave_ip_to_master_ip[my_slave_obj.machine.ip] = master_obj.machine.ip
    proxy_port = 0
    proxy_ips = []
    if cluster.cluster_type != ClusterType.TendisRedisInstance.value:
        """
        非主从版才有proxy
        """
        proxy_port = cluster.proxyinstance_set.first().port
        proxy_ips = [proxy_obj.machine.ip for proxy_obj in cluster.proxyinstance_set.all()]
    return {
        "immute_domain": cluster.immute_domain,
        "bk_biz_id": str(cluster.bk_biz_id),
        "bk_cloud_id": cluster.bk_cloud_id,
        "cluster_type": cluster.cluster_type,
        "cluster_name": cluster.name,
        "cluster_id": cluster.id,
        "region": cluster.region,
        "cluster_city_name": one_master.machine.bk_city.logical_city.name,
        "slave_ports": dict(slave_ports),
        "master_ports": dict(master_ports),
        "master_ins_to_slave_ins": dict(master_ins_to_slave_ins),
        "slave_ins_to_master_ins": dict(slave_ins_to_master_ins),
        "slave_ip_to_master_ip": dict(slave_ip_to_master_ip),
        "master_ip_to_slave_ip": dict(master_ip_to_slave_ip),
        "master_slave_ins_pairs": master_slave_ins_pairs,
        "proxy_port": proxy_port,
        "proxy_ips": proxy_ips,
        "major_version": cluster.major_version,
        "redis_ips": list(redis_ips),
        "master_ips": list(master_ips),
        "slave_ips": list(slave_ips),
        "redis_spec_config": redis_spec_config,
        "redis_password": passwd_ret.get("redis_password"),
        "redis_proxy_password": passwd_ret.get("redis_proxy_password"),
        "redis_proxy_admin_password": passwd_ret.get("redis_proxy_admin_password"),
        "redis_databases": databases,
    }


def async_get_multi_cluster_info_by_cluster_ids(cluster_ids: List[int]) -> Dict[int, Any]:
    """
    根据集群id批量获取集群信息（使用多线程并发，避免在已有事件循环的上下文中调用 asyncio.run）
    """
    ret_dict = {}
    with concurrent.futures.ThreadPoolExecutor() as executor:
        future_to_id = {
            executor.submit(get_cluster_info_by_cluster_id, cluster_id): cluster_id for cluster_id in cluster_ids
        }
        for future in concurrent.futures.as_completed(future_to_id):
            result = future.result()
            ret_dict[result["cluster_id"]] = result
    return ret_dict


def get_cluster_info_by_ip(ip: str) -> Dict[str, Any]:
    """
    根据redis ip获取集群信息
    """
    ret = {
        "ip": ip,
        "bk_host_id": "",
        "ports": [],
        "pair_ip": "",
        "pair_ports": [],
        "instance_role": [],
        "clusters": [],
    }
    instance_role = set()
    insts = StorageInstance.objects.filter(machine__ip=ip)

    for inst in insts:
        ret["ports"].append(inst.port)
        instance_role.add(inst.instance_role)
        if inst.instance_role == InstanceRole.REDIS_MASTER.value:
            master_obj = inst
            if master_obj.as_ejector and master_obj.as_ejector.first():
                my_slave_obj = master_obj.as_ejector.get().receiver
                ret["pair_ip"] = my_slave_obj.machine.ip
                ret["pair_ports"].append(my_slave_obj.port)
        elif inst.instance_role == InstanceRole.REDIS_SLAVE.value:
            slave_obj = inst
            if slave_obj.as_receiver and slave_obj.as_receiver.first():
                my_master_obj = slave_obj.as_receiver.get().ejector
                ret["pair_ip"] = my_master_obj.machine.ip
                ret["pair_ports"].append(my_master_obj.port)
    ret["instance_role"] = list(instance_role)
    clusters = query_cluster_by_hosts([ip])
    for cluster in clusters:
        ret["bk_host_id"] = cluster["bk_host_id"]
        cluster_meta = get_cluster_info_by_cluster_id(int(cluster["cluster_id"]))
        ret["clusters"].append(
            {
                "bk_biz_id": cluster_meta["bk_biz_id"],
                "bk_cloud_id": cluster_meta["bk_cloud_id"],
                "cluster_id": cluster_meta["cluster_id"],
                "immute_domain": cluster_meta["immute_domain"],
                "cluster_type": cluster_meta["cluster_type"],
                "major_version": cluster_meta["major_version"],
                "redis_databases": cluster_meta["redis_databases"],
                "redis_password": cluster_meta["redis_password"],
                "cluster_city_name": cluster_meta["cluster_city_name"],
                "ip": cluster["ip"],
                "ports": cluster["cs_ports"],
                "instance_role": cluster["instance_role"],
            }
        )
    return ret


def get_cluster_remote_address(cluster_id: int) -> str:
    """
    获取集群的drs访问地址
    1. 集群中随便找一个running 状态的 proxy ip:port 就行
    2. 如果是主从版本
    - 如果有running 的slave，则用slave ip:port
    - 如果没有，则running的master，用master ip:port
    """
    cluster = Cluster.objects.get(id=cluster_id)
    if cluster.cluster_type == ClusterType.RedisInstance:
        storages = cluster.storageinstance_set.filter(status=InstanceStatus.RUNNING)
        inst = (
            storages.filter(instance_role=InstanceRole.REDIS_SLAVE).first()
            or storages.filter(instance_role=InstanceRole.REDIS_MASTER).first()
        )
    else:
        inst = cluster.proxyinstance_set.filter(status=InstanceStatus.RUNNING).first()

    if not inst:
        raise InstanceNotExistException(_("集群{}不存在DRS可访问的实例").format(cluster.immute_domain))

    return f"{inst.machine.ip}:{inst.port}"


def common_cluster_precheck(cluster_id: int):
    try:
        cluster = Cluster.objects.get(id=cluster_id)
    except Cluster.DoesNotExist:
        raise Exception(_("redis集群 {} 不存在").format(cluster_id))

    not_running_proxy = cluster.proxyinstance_set.exclude(status=InstanceStatus.RUNNING)
    if not_running_proxy.exists():
        raise Exception(
            _("redis集群 {} 存在 {} 个状态非 running 的 proxy").format(cluster.immute_domain, len(not_running_proxy))
        )

    not_running_redis = cluster.storageinstance_set.exclude(status=InstanceStatus.RUNNING)
    if not_running_redis.exists():
        raise Exception(
            _("redis集群 {} 存在 {} 个状态非 running 的 redis").format(cluster.immute_domain, len(not_running_redis))
        )

    passwd_ret = PayloadHandler.redis_get_cluster_password(cluster)
    proxy_addrs = [r.ip_port for r in cluster.proxyinstance_set.all()]
    try:
        DRSApi.redis_rpc(
            {
                "addresses": proxy_addrs,
                "db_num": 0,
                "password": passwd_ret["redis_proxy_password"],
                "command": "ping",
                "bk_cloud_id": cluster.bk_cloud_id,
            }
        )
    except Exception:
        raise Exception(_("redis集群:{} proxy:{} ping失败").format(cluster.immute_domain, proxy_addrs))

    redis_addrs = [r.ip_port for r in cluster.storageinstance_set.all()]
    try:
        DRSApi.redis_rpc(
            {
                "addresses": redis_addrs,
                "db_num": 0,
                "password": passwd_ret["redis_password"],
                "command": "ping",
                "bk_cloud_id": cluster.bk_cloud_id,
            }
        )
    except Exception:
        raise Exception(_("redis集群:{} redis:{} ping失败").format(cluster.immute_domain, redis_addrs))
    master_insts = cluster.storageinstance_set.filter(instance_role=InstanceRole.REDIS_MASTER.value)
    if not master_insts:
        raise Exception(_("redis集群 {} 没有master??").format(cluster.immute_domain))
    for master_obj in master_insts:
        if not master_obj.as_ejector or not master_obj.as_ejector.first():
            raise Exception(
                _("redis集群{} master {} 没有 slave").format(
                    cluster.immute_domain,
                    master_obj.ip_port,
                )
            )


def async_multi_clusters_precheck(cluster_ids: List[int]):
    """
    多线程并发批量检查集群
    """
    with concurrent.futures.ThreadPoolExecutor() as executor:
        futures = [executor.submit(common_cluster_precheck, cluster_id) for cluster_id in cluster_ids]
        for future in concurrent.futures.as_completed(futures):
            future.result()  # 触发异常传播


def lightning_cluster_nodes(cluster_id: int) -> list:
    """
    解析redis 'cluster nodes'命令返回的信息
    return:
    [
    {"master_addr":"a.a.a.a:30000","slave_addr":"b.b.b.b:30000","slots":"0-4095","redis_password":"xxxx"}
    {"master_addr":"c.c.c.c:30000","slave_addr":"d.d.d.d:30000","slots":"4096-8191","redis_password":"xxxx"}
    ]
    """
    cluster = Cluster.objects.get(id=cluster_id)
    one_master = cluster.storageinstance_set.filter(
        instance_role=InstanceRole.REDIS_MASTER.value, status=InstanceStatus.RUNNING
    ).first()
    passwd_ret = PayloadHandler.redis_get_cluster_password(cluster)
    master_addrs = ["{}:{}".format(one_master.machine.ip, one_master.port)]
    resp = DRSApi.redis_rpc(
        {
            "addresses": master_addrs,
            "db_num": 0,
            "password": passwd_ret.get("redis_password"),
            "command": "cluster nodes",
            "bk_cloud_id": cluster.bk_cloud_id,
        }
    )
    if len(resp) == 0 or (not resp[0]["result"]):
        raise Exception(_("redis集群 {} master {} cluster nodes 命令执行失败").format(cluster.immute_domain, master_addrs))
    cluster_nodes_raw_data = resp[0]["result"]
    node_ret = decode_cluster_nodes(cluster_nodes_raw_data)
    node_list = node_ret[0]
    id_nodemap = {node.node_id: node for node in node_list}
    master_to_item = {}
    redis_password_encode = base64_encode(passwd_ret.get("redis_password"))
    for node in node_list:
        if node.get_role() == RedisRole.SLAVE.value and node.is_running():
            master_id = node.master_id
            master_node = id_nodemap.get(master_id)
            master_to_item[master_node.addr] = {
                "master_addr": master_node.addr,
                "slave_addr": node.addr,
                "slots": master_node.slot_src_str,
                "redis_password_encode": redis_password_encode,
            }
    masters_with_slots = []
    for node in node_list:
        if node.get_role() == RedisRole.MASTER.value and node.slot_cnt > 0:
            masters_with_slots.append(node)
    for master in masters_with_slots:
        master_addr = master.addr
        if master_addr not in master_to_item:
            raise Exception(_("redis集群 {} master {} 没有对应running的slave节点").format(cluster.immute_domain, master_addr))
    return list(master_to_item.values())


def get_cluster_update_version(cluster_id: int) -> List[str]:
    """
    获取集群容量变更允许的Redis大版本
    """
    cluster = Cluster.objects.get(id=cluster_id)
    curr_version = cluster.major_version
    # 如果是SSD,不允许跨版本
    if is_tendisssd_instance_type(cluster.cluster_type):
        return [curr_version]

    major_version_list = get_storage_versions_by_cluster_type(cluster.cluster_type)
    return list(set([version for version in major_version_list if version_ge(version, curr_version)]))
