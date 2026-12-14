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
import logging
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Tuple

from backend.db_meta.enums import AccessLayer, ClusterType, InstanceRole, InstanceStatus
from backend.db_meta.enums.type_maps import ClusterMachineAccessTypeDefine
from backend.db_meta.models import Cluster, ProxyInstance, StorageInstance
from backend.flow.engine.bamboo.scene.common.deploy_probe_sub_flow import ProbeInstanceMetadata
from backend.flow.utils.base.payload_handler import PayloadHandler

logger = logging.getLogger("flow")

# 由 dbha-v2 探针纳管的 Redis 集群类型，与 dbha-v2 侧 dbtypedesc 注册的类型保持一致
REDIS_CLUSTER_TYPES = (
    ClusterType.TendisRedisInstance.value,
    ClusterType.TendisTwemproxyRedisInstance.value,
    ClusterType.TwemproxyTendisSSDInstance.value,
    ClusterType.TendisPredixyRedisCluster.value,
    ClusterType.TendisPredixyTendisplusCluster.value,
    ClusterType.TendisPredixyTendisplusInstance.value,
)


def machine_type_of(cluster_type: str, access_layer: str) -> str:
    """
    由集群类型 + 访问层推导机器类型（tendiscache/tendisssd/tendisplus/redis/predixy/twemproxy）。
    探针按 machine_type 决定采集器行为，未命中时返回空串由调用方降级处理。
    """
    for ct, layer_machine_types in ClusterMachineAccessTypeDefine.items():
        if ct.value != cluster_type:
            continue
        for layer, machine_type in layer_machine_types.items():
            if layer.value == access_layer:
                return machine_type.value
    return ""


def _dedup_ports(ports: Optional[Iterable[int]]) -> List[int]:
    """端口去重并升序，非法端口直接丢弃。"""
    return sorted({int(port) for port in (ports or []) if port and int(port) > 0})


def _build_items(
    cloud_id: int,
    biz_id: int,
    cluster_type: str,
    machine_type: str,
    access_layer: str,
    ip: str,
    ports: Optional[Iterable[int]],
    instance_role: str,
    passwd: str,
    status: Optional[str] = None,
) -> List[ProbeInstanceMetadata]:
    """按端口展开 ProbeInstanceMetadata；关键字段缺失时返回空列表，由调用方降级为不部署探针。"""
    if not passwd:
        logger.warning("redis probe metadata skip, password is empty, ip: %s", ip)
        return []
    if not cluster_type or cluster_type not in REDIS_CLUSTER_TYPES:
        logger.warning("redis probe metadata skip, unsupported cluster_type: %s, ip: %s", cluster_type, ip)
        return []
    if not machine_type:
        logger.warning(
            "redis probe metadata skip, machine_type unresolved, cluster_type: %s, ip: %s", cluster_type, ip
        )
        return []

    items = []
    for port in _dedup_ports(ports):
        items.append(
            ProbeInstanceMetadata(
                cloud_id=int(cloud_id),
                biz_id=int(biz_id),
                cluster_type=cluster_type,
                machine_type=machine_type,
                access_layer=access_layer,
                ip=ip,
                port=port,
                passwd=passwd,
                status=status,
                instance_role=instance_role,
            )
        )
    return items


def build_storage_metadata(
    cloud_id: int,
    biz_id: int,
    cluster_type: str,
    ip: str,
    ports: Optional[Iterable[int]],
    instance_role: str,
    passwd: str,
    status: Optional[str] = None,
) -> List[ProbeInstanceMetadata]:
    """构造存储层（redis/tendiscache/tendisssd/tendisplus 实例）的探针元数据。"""
    return _build_items(
        cloud_id=cloud_id,
        biz_id=biz_id,
        cluster_type=cluster_type,
        machine_type=machine_type_of(cluster_type, AccessLayer.STORAGE.value),
        access_layer=AccessLayer.STORAGE.value,
        ip=ip,
        ports=ports,
        instance_role=instance_role,
        passwd=passwd,
        status=status or InstanceStatus.RUNNING.value,
    )


def build_proxy_metadata(
    cloud_id: int,
    biz_id: int,
    cluster_type: str,
    ip: str,
    port: int,
    machine_type: str,
    passwd: str,
) -> List[ProbeInstanceMetadata]:
    """构造代理层（twemproxy/predixy）的探针元数据。"""
    return _build_items(
        cloud_id=cloud_id,
        biz_id=biz_id,
        cluster_type=cluster_type,
        machine_type=machine_type or machine_type_of(cluster_type, AccessLayer.PROXY.value),
        access_layer=AccessLayer.PROXY.value,
        ip=ip,
        ports=[port],
        instance_role=InstanceRole.REDIS_PROXY.value,
        passwd=passwd,
        status=InstanceStatus.RUNNING.value,
    )


def _pick_redis_cluster(instance) -> Optional[Cluster]:
    """实例可能关联多个集群，只取 Redis 集群。"""
    for cluster in instance.cluster.all():
        if cluster.cluster_type in REDIS_CLUSTER_TYPES:
            return cluster
    return None


def _collect_instances(ips: List[str]) -> Optional[List[Tuple[Any, Cluster, str]]]:
    """
    查询目标机器上已存在的全部 Redis 实例，返回 [(instance, cluster, access_layer)]。
    查询异常时返回 None，调用方据此放弃本次探针变更，避免用不完整元数据覆盖探针配置。
    """
    rows = []
    try:
        storages = (
            StorageInstance.objects.filter(machine__ip__in=ips)
            .filter(cluster__cluster_type__in=REDIS_CLUSTER_TYPES)
            .select_related("machine")
            .prefetch_related("cluster")
        )
        for instance in storages:
            cluster = _pick_redis_cluster(instance)
            if cluster is None:
                continue
            rows.append((instance, cluster, AccessLayer.STORAGE.value))

        proxies = (
            ProxyInstance.objects.filter(machine__ip__in=ips)
            .filter(cluster__cluster_type__in=REDIS_CLUSTER_TYPES)
            .select_related("machine")
            .prefetch_related("cluster")
        )
        for instance in proxies:
            cluster = _pick_redis_cluster(instance)
            if cluster is None:
                continue
            rows.append((instance, cluster, AccessLayer.PROXY.value))
    except Exception as e:  # noqa
        logger.error("query existing redis instances for probe metadata failed: %s", e)
        return None
    return rows


def _existing_metadata(ips: List[str]) -> Optional[List[ProbeInstanceMetadata]]:
    """把机器上已存在的 Redis 实例还原为探针元数据（密码统一走集群密码服务）。"""
    rows = _collect_instances(ips)
    if rows is None:
        return None

    clusters = {}
    for _instance, cluster, _layer in rows:
        clusters[cluster.id] = cluster
    try:
        passwords = PayloadHandler.redis_batch_get_cluster_passwords(list(clusters.values()))
    except Exception as e:  # noqa
        logger.error("query redis cluster passwords for probe metadata failed: %s", e)
        return None

    items = []
    for instance, cluster, access_layer in rows:
        pwd = passwords.get(cluster.id) or {}
        if access_layer == AccessLayer.PROXY.value:
            passwd = pwd.get("redis_proxy_password", "")
            instance_role = InstanceRole.REDIS_PROXY.value
        else:
            passwd = pwd.get("redis_password", "")
            instance_role = instance.instance_role

        machine_type = instance.machine_type or machine_type_of(cluster.cluster_type, access_layer)
        if not (machine_type and instance.port and passwd):
            # 存量实例元数据不完整：放弃整机同步，保持探针现有配置不变
            logger.error(
                "existing redis instance metadata incomplete, machine_type: %s, ip: %s, port: %s, "
                "password set: %s, cluster_id: %s",
                machine_type,
                instance.machine.ip,
                instance.port,
                bool(passwd),
                cluster.id,
            )
            return None

        items.append(
            ProbeInstanceMetadata(
                cloud_id=int(instance.machine.bk_cloud_id),
                biz_id=int(cluster.bk_biz_id),
                cluster_type=cluster.cluster_type,
                machine_type=machine_type,
                access_layer=access_layer,
                ip=instance.machine.ip,
                port=instance.port,
                passwd=passwd,
                status=instance.status or None,
                instance_role=instance_role,
            )
        )
    return items


def collect_ip_metadata_map(
    ips: List[str],
    new_metadata: Optional[List[ProbeInstanceMetadata]] = None,
    exclude: Optional[Dict[str, Iterable[int]]] = None,
) -> Dict[str, List[ProbeInstanceMetadata]]:
    """
    组装 {ip: 该机器全量探针元数据}。

    gen-config 的 --instance 是整体替换语义：只要传了实例组，就会覆盖探针 sidecar 中的全部实例组，
    因此必须一次性传入该机器的全量实例，否则同机其它集群/实例会掉出探针监控。

    :param ips: 本次需要刷新探针配置的机器
    :param new_metadata: 本流程新增实例的元数据，同 ip+port 时覆盖存量条目
    :param exclude: 需要从探针配置中剔除的实例 {ip: [port, ...]}。下架/缩容类单据的元数据在
                    编排期尚未删除，必须显式排除，否则已下架实例会继续被探针监控
    :return: ip -> 全量元数据；任意一台机器无法凑齐全量元数据时返回空 dict（调用方应跳过探针变更）
    """
    ip_list = [ip for ip in dict.fromkeys(ips or []) if ip]
    if not ip_list:
        return {}

    existing = _existing_metadata(ip_list)
    if existing is None:
        logger.error("skip probe deploy, failed to collect full probe metadata, ips: %s", ip_list)
        return {}

    exclude_ports = {ip: set(_dedup_ports(ports)) for ip, ports in (exclude or {}).items()}

    by_ip = defaultdict(dict)
    for item in existing:
        if item.port in exclude_ports.get(item.ip, ()):
            continue
        by_ip[item.ip][item.port] = item
    for item in new_metadata or []:
        if item.ip not in ip_list:
            logger.warning("probe metadata ip %s not in target ips %s, ignored", item.ip, ip_list)
            continue
        by_ip[item.ip][item.port] = item

    metadata_map = {}
    for ip in ip_list:
        port_metadata = by_ip.get(ip)
        if not port_metadata:
            continue
        metadata_map[ip] = [port_metadata[port] for port in sorted(port_metadata)]
    return metadata_map
