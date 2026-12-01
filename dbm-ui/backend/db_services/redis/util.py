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

from typing import Dict

from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster

# 内存版 Redis 集群类型，其余 Redis 集群类型均视为存储版
MEMORY_REDIS_CLUSTER_TYPES = (
    ClusterType.TendisTwemproxyRedisInstance.value,
    ClusterType.TendisPredixyRedisCluster.value,
    ClusterType.TendisRedisInstance.value,
)


def count_redis_biz_by_storage_type() -> Dict[str, Dict]:
    """
    统计 Redis 内存版/存储版各覆盖了多少业务（按 bk_biz_id 去重）
    内存版: TendisTwemproxyRedisInstance、TendisPredixyRedisCluster、TendisRedisInstance
    存储版: 除内存版以外的其他 Redis 集群类型

    :return: 例如
        {
            "memory": {"biz_count": 2, "bk_biz_ids": [1, 3]},
            "storage": {"biz_count": 1, "bk_biz_ids": [2]},
        }
    """
    rows = (
        Cluster.objects.filter(cluster_type__in=[t.value for t in ClusterType.redis_cluster_types()])
        .values_list("bk_biz_id", "cluster_type")
        .distinct()
    )

    memory_biz_ids, storage_biz_ids = set(), set()
    for bk_biz_id, cluster_type in rows.iterator():
        if cluster_type in MEMORY_REDIS_CLUSTER_TYPES:
            memory_biz_ids.add(bk_biz_id)
        else:
            storage_biz_ids.add(bk_biz_id)

    return {
        "memory": {"biz_count": len(memory_biz_ids), "bk_biz_ids": sorted(memory_biz_ids)},
        "storage": {"biz_count": len(storage_biz_ids), "bk_biz_ids": sorted(storage_biz_ids)},
    }


def is_redis_instance_type(cluster_type: str) -> bool:
    """
    是否是redis实例类型
    """
    return cluster_type in [
        ClusterType.TendisPredixyRedisCluster,
        ClusterType.RedisCluster,
        ClusterType.TendisTwemproxyRedisInstance,
        ClusterType.TendisRedisInstance,
        ClusterType.TendisRedisCluster,
    ]


def is_tendisplus_instance_type(cluster_type: str) -> bool:
    """
    是否是tendisplus实例集群类型
    """
    return cluster_type in [
        ClusterType.TendisPredixyTendisplusCluster,
        ClusterType.TendisTwemproxyTendisplusIns,
        ClusterType.TendisTendisplusInsance,
        ClusterType.TendisTendisplusCluster,
        ClusterType.TendisPredixyTendisplusInstance,
    ]


def is_tendisssd_instance_type(cluster_type: str) -> bool:
    """
    是否是tendisssd实例类型
    """
    return cluster_type in [ClusterType.TwemproxyTendisSSDInstance, ClusterType.TendisTendisSSDInstance]


def is_twemproxy_proxy_type(cluster_type: str) -> bool:
    """
    是否是twemproxy proxy类型
    """
    return cluster_type in [
        ClusterType.TendisTwemproxyRedisInstance,
        ClusterType.TendisTwemproxyTendisplusIns,
        ClusterType.TwemproxyTendisSSDInstance,
    ]


def is_predixy_proxy_type(cluster_type: str) -> bool:
    """
    是否是predixy proxy类型
    """
    return cluster_type in [
        ClusterType.TendisPredixyRedisCluster,
        ClusterType.TendisPredixyTendisplusCluster,
        ClusterType.TendisPredixyTendisplusInstance,
    ]


def is_redis_cluster_protocal(cluster_type: str) -> bool:
    """
    是否是redis_cluster协议
    """
    return cluster_type in [
        ClusterType.TendisPredixyRedisCluster,
        ClusterType.TendisPredixyTendisplusCluster,
        ClusterType.RedisCluster,
    ]


def is_predixy_standalone_type(cluster_type: str) -> bool:
    """Predixy 代理 + TendisPlus 主从实例，使用 StandaloneServerPool。"""
    return cluster_type == ClusterType.TendisPredixyTendisplusInstance


def is_seg_range_shard_type(cluster_type: str) -> bool:
    """由 seg_range 路由到 master 的 proxy 集群。"""
    return is_twemproxy_proxy_type(cluster_type) or is_predixy_standalone_type(cluster_type)


def cal_proxy_servers(cluster_type: str, cluster_name: str, redis_master_set: list, redis_slave_set: list) -> list:
    """按 proxy 的后端协议生成 servers 配置。"""
    if is_twemproxy_proxy_type(cluster_type):
        servers = []
        for master in redis_master_set:
            ip_port, seg_range = str.split(master)
            servers.append("{} {} {} {}".format(ip_port, cluster_name, seg_range, 1))
        return servers
    if is_predixy_standalone_type(cluster_type):
        return list(redis_master_set)
    return list(redis_master_set) + list(redis_slave_set)


def is_have_proxy(cluster_type: str) -> bool:
    """
    是否有proxy
    """
    return is_twemproxy_proxy_type(cluster_type) or is_predixy_proxy_type(cluster_type)


def is_have_binlog(cluster_type: str) -> bool:
    """
    是否有binlog
    """
    return cluster_type in [
        ClusterType.TendisplusInstance.value,
        ClusterType.TendisSSDInstance.value,
    ]


def is_support_redis_auotfix(cluster_type: str) -> bool:
    """
    是否支持自愈
    """
    return cluster_type in [
        ClusterType.TendisTwemproxyRedisInstance.value,
        ClusterType.TwemproxyTendisSSDInstance.value,
        ClusterType.TendisPredixyTendisplusCluster.value,
        ClusterType.TendisPredixyTendisplusInstance.value,
        ClusterType.TendisPredixyRedisCluster.value,
        ClusterType.TendisRedisInstance.value,
        ClusterType.MongoShardedCluster.value,
        ClusterType.MongoReplicaSet.value,
    ]
