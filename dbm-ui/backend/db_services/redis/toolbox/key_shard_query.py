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
import re
import time
from concurrent.futures import ThreadPoolExecutor

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.components import DRSApi
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.db_services.redis.rollback.routing import ShardRouter
from backend.db_services.redis.util import (
    is_redis_cluster_protocal,
    is_redis_instance_type,
    is_seg_range_shard_type,
    is_tendisplus_instance_type,
    is_tendisssd_instance_type,
)
from backend.iam_app.dataclass import ActionEnum, ResourceEnum
from backend.iam_app.handlers.drf_perm.base import ResourceActionPermission
from backend.ticket.models import ClusterOperateRecord

logger = logging.getLogger("root")
MAX_CLUSTERS = 20
MAX_KEYS = 100
TOPOLOGY_CHANGE_TYPES = {
    "REDIS_SCALE_UPDOWN",
    "REDIS_CLUSTER_CUTOFF",
    "REDIS_MASTER_SLAVE_SWITCH",
    "REDIS_CLUSTER_SHARD_NUM_UPDATE",
    "REDIS_SHARD_ADD",
    "REDIS_SHARD_REDUCE",
    "REDIS_DTS_ONLINE_SWITCH",
    "REDIS_SLOTS_MIGRATE",
    "REDIS_CLUSTER_INS_MIGRATE",
    "REDIS_SINGLE_INS_MIGRATE",
    "REDIS_CLUSTER_TYPE_UPDATE",
    "REDIS_ADD_SLAVE",
}


def uses_cluster_protocol(cluster_type):
    return is_redis_cluster_protocal(cluster_type) or cluster_type in {
        ClusterType.TendisRedisCluster.value,
        ClusterType.TendisTendisplusCluster.value,
    }


class KeyShardRowSerializer(serializers.Serializer):
    domain = serializers.CharField(max_length=255)
    keys = serializers.ListField(
        child=serializers.CharField(trim_whitespace=False, max_length=4096),
        allow_empty=False,
        max_length=MAX_KEYS,
    )


class KeyShardQuerySerializer(serializers.Serializer):
    rows = KeyShardRowSerializer(many=True, allow_empty=False, max_length=MAX_CLUSTERS)

    def validate(self, attrs):
        if sum(len(row["keys"]) for row in attrs["rows"]) > MAX_KEYS:
            raise serializers.ValidationError(_("单次最多查询 {limit} 个 Key").format(limit=MAX_KEYS))
        domains = [row["domain"] for row in attrs["rows"]]
        if len(set(domains)) != len(domains):
            raise serializers.ValidationError(_("集群不可重复"))
        view = self.context.get("view")
        if view is not None:
            attrs["cluster_validation"] = validate_clusters(view.kwargs["bk_biz_id"], attrs["rows"])
        return attrs


class KeyShardQueryPermission(ResourceActionPermission):
    def __init__(self):
        super().__init__(
            actions=[ActionEnum.REDIS_MANAGE],
            resource_meta=ResourceEnum.REDIS,
            instance_ids_getter=self.cluster_ids,
        )

    @staticmethod
    def cluster_ids(request, view):
        serializer = KeyShardQuerySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return list(
            Cluster.objects.filter(
                bk_biz_id=view.kwargs["bk_biz_id"],
                immute_domain__in=[row["domain"] for row in serializer.validated_data["rows"]],
            ).values_list("id", flat=True)
        )


class ExactShardRouter(ShardRouter):
    """使用现有 DRS 命令查询分片，不支持含空白、双引号或连续两个单引号的 Key。"""

    def _rpc(self, address, password, command):
        payload = {
            "addresses": [address],
            "db_num": 0,
            "password": password,
            "command": command,
            "bk_cloud_id": self.cluster.bk_cloud_id,
        }
        for prefix in ("getserver ", "cluster keyslot "):
            if command.startswith(prefix):
                key = command[len(prefix) :]
                if re.search(r"\s|\"|''", key):
                    raise ValueError(_("现有 DRS 不支持含空白、双引号或连续两个单引号的 Key"))
                break
        response = DRSApi.redis_rpc(payload)
        if not response or response[0].get("result") is None:
            raise ValueError(_("DRS 未返回路由结果"))
        result = str(response[0]["result"])
        if command == "cluster nodes" and re.search(r"\[\d+[-<]", result):
            raise ValueError(_("集群存在执行中的 slot 迁移"))
        return result

    def locate(self, keys):
        cluster_type = self.cluster.cluster_type
        if uses_cluster_protocol(cluster_type):
            shards, reason = self.resolver._from_cluster_nodes()
            if not shards:
                raise ValueError(reason or _("无法获取实时拓扑"))
        else:
            shards = self.resolver.from_db_meta()
        by_master = {shard.current_master: shard for shard in shards if shard.current_master}
        if not by_master:
            raise ValueError(_("无法获取拓扑"))
        if not (
            is_redis_instance_type(cluster_type)
            or is_tendisplus_instance_type(cluster_type)
            or is_tendisssd_instance_type(cluster_type)
        ):
            raise ValueError(_("不支持的集群架构"))
        if is_seg_range_shard_type(cluster_type):
            # 按分片区间路由的 Proxy 架构：通过 Proxy 的 getserver 命令定位 Key 对应的 Master。
            route = self._twemproxy_router()
        elif uses_cluster_protocol(cluster_type):
            # Cluster 协议架构：计算 Key 的 slot，再通过实时拓扑定位持有该 slot 的 Master。
            route = self._cluster_router()
        elif len(by_master) == 1:
            # 主从版只有一个 Master，所有 Key 都属于同一主从对，无需向 DRS 发送 Key。
            return [next(iter(by_master.values())) for key in keys]
        else:
            # 主从版出现多个 Master，无法唯一确定 Key 的归属，按拓扑异常处理。
            raise ValueError(_("主从版集群拓扑不唯一"))
        with ThreadPoolExecutor(max_workers=min(8, len(keys))) as pool:
            masters = list(pool.map(route, keys))
        return [by_master[master.backend] for master in masters]


def validate_clusters(bk_biz_id, rows):
    """识别无效集群，保留同一请求中其他集群的查询结果。"""
    clusters = {
        c.immute_domain: c
        for c in Cluster.objects.filter(
            bk_biz_id=bk_biz_id,
            immute_domain__in=[row["domain"] for row in rows],
        )
    }
    operations = ClusterOperateRecord.get_cluster_records_map([c.id for c in clusters.values()])
    clusters = {
        domain: cluster
        for domain, cluster in clusters.items()
        if cluster.status == "normal" and cluster.phase == "online"
    }
    operations = {
        cluster_id: [record for record in records if record["ticket_type"] in TOPOLOGY_CHANGE_TYPES]
        for cluster_id, records in operations.items()
    }
    return clusters, operations


def query_key_shards(bk_biz_id, rows, cluster_validation=None):
    started = time.monotonic()
    clusters, operations = cluster_validation or validate_clusters(bk_biz_id, rows)
    results, failures = [], []
    for row in rows:
        domain = row["domain"]
        cluster = clusters.get(domain)
        try:
            if cluster is None or cluster.status != "normal" or cluster.phase != "online":
                raise ValueError(_("集群不在管理范围内或不可用"))
            if operations.get(cluster.id):
                raise ValueError(_("集群存在执行中的变更"))
            shards = ExactShardRouter(cluster).locate(row["keys"])
            cluster_results = [
                {"domain": domain, "key": key, "master": shard.current_master, "slave": shard.current_slave or "-"}
                for key, shard in zip(row["keys"], shards)
            ]
            results.extend(cluster_results)
        except Exception:
            logger.exception("Redis Key 分片查询失败，集群=%s", domain)
            failures.append(domain)
    return {
        "results": results,
        "failed_clusters": failures,
        "success_cluster_count": len(rows) - len(failures),
        "failed_cluster_count": len(failures),
        "total": len(results),
        "elapsed": round(time.monotonic() - started, 3),
    }
