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

from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Tuple

from django.utils.translation import gettext as _

from backend.db_meta.enums import ClusterType, InstanceInnerRole
from backend.db_meta.models import Cluster, NosqlStorageSetDtl, StorageInstance, StorageInstanceTuple
from backend.dbm_aiagent.mcp_tools.exceptions import (
    DBMMcpClusterNotFoundException,
    DBMMcpNotSupportClusterTypeException,
)


def _seg_start(seg_range: str) -> int:
    if not seg_range:
        return 10**9
    head = str(seg_range).split("-", 1)[0].strip()
    try:
        return int(head)
    except ValueError:
        return 10**9


def _addr(instance) -> str:
    machine = getattr(instance, "machine", None)
    ip = getattr(machine, "ip", "") or ""
    return "{}:{}".format(ip, instance.port)


def _ensure_machine(bucket: Dict[str, Dict[str, Any]], instance, role: str) -> None:
    machine = getattr(instance, "machine", None)
    ip = getattr(machine, "ip", "") or ""
    if not ip:
        return
    row = bucket.get(ip)
    if row is None:
        row = {
            "ip": ip,
            "bk_host_id": getattr(machine, "bk_host_id", 0) or 0,
            "bk_idc_name": getattr(machine, "bk_idc_name", "") or "",
            "bk_idc_area": getattr(machine, "bk_idc_area", "") or "",
            "bk_rack": getattr(machine, "bk_rack", "") or "",
            "bk_cloud_region": getattr(machine, "bk_cloud_region", "") or "",
            "bk_cloud_zone": getattr(machine, "bk_cloud_zone", "") or "",
            "master_count": 0,
            "slave_count": 0,
        }
        bucket[ip] = row
    if role == "master":
        row["master_count"] += 1
    else:
        row["slave_count"] += 1


def build_redis_shard_distribution(cluster, masters, slave_pairs, seg_rows) -> Dict[str, Any]:
    """Assemble shard rows and per-machine counts from already loaded meta rows."""
    seg_map = {instance_id: seg_range or "" for instance_id, seg_range in seg_rows}
    slaves_by_master = defaultdict(list)
    for master_id, slave in slave_pairs:
        slaves_by_master[master_id].append(slave)

    shards: List[Dict[str, Any]] = []
    machines: Dict[str, Dict[str, Any]] = {}
    for master in masters:
        slaves = slaves_by_master.get(master.id, [])
        seg_range = seg_map.get(master.id, "")
        if not seg_range:
            for slave in slaves:
                seg_range = seg_map.get(slave.id, "")
                if seg_range:
                    break
        slave_addrs = sorted(_addr(slave) for slave in slaves)
        shards.append({"seg_range": seg_range, "master": _addr(master), "slaves": slave_addrs})
        _ensure_machine(machines, master, "master")
        for slave in slaves:
            _ensure_machine(machines, slave, "slave")

    shards.sort(key=lambda row: (_seg_start(row["seg_range"]), row["master"]))
    machine_rows = sorted(machines.values(), key=lambda row: (-row["master_count"], row["ip"]))
    has_seg_range = any(row["seg_range"] for row in shards)
    return {
        "cluster_id": cluster.id,
        "bk_biz_id": cluster.bk_biz_id,
        "immute_domain": cluster.immute_domain,
        "cluster_type": cluster.cluster_type,
        "shard_count": len(shards),
        "has_seg_range": has_seg_range,
        "shards": shards,
        "machines": machine_rows,
    }


def _resolve_cluster(cluster_id: Optional[int], cluster_domain: Optional[str]):
    if cluster_id:
        cluster = Cluster.objects.filter(id=cluster_id).first()
        lookup = "id={}".format(cluster_id)
    else:
        domain = (cluster_domain or "").strip()
        cluster = Cluster.objects.filter(immute_domain=domain).first()
        lookup = "domain={}".format(domain)
    if cluster is None:
        raise DBMMcpClusterNotFoundException(msg=_("Redis cluster not found: {lookup}").format(lookup=lookup))
    if not ClusterType.is_redis_cluster_type(cluster.cluster_type):
        raise DBMMcpNotSupportClusterTypeException(cluster_type=cluster.cluster_type)
    return cluster


def query_redis_shard_distribution(
    *,
    cluster_id: Optional[int] = None,
    cluster_domain: Optional[str] = None,
) -> Dict[str, Any]:
    """Return Redis shard layout: seg_range, master/slave address, and machine location."""
    cluster = _resolve_cluster(cluster_id, cluster_domain)
    masters = list(
        StorageInstance.objects.select_related("machine").filter(
            cluster=cluster, instance_inner_role=InstanceInnerRole.MASTER.value
        )
    )
    master_ids = [master.id for master in masters]
    slave_pairs: List[Tuple[int, Any]] = [
        (row.ejector_id, row.receiver)
        for row in StorageInstanceTuple.objects.filter(ejector_id__in=master_ids).select_related(
            "receiver", "receiver__machine"
        )
    ]
    seg_rows: Iterable[Tuple[int, str]] = NosqlStorageSetDtl.objects.filter(cluster_id=cluster.id).values_list(
        "instance_id", "seg_range"
    )
    return build_redis_shard_distribution(cluster, masters, slave_pairs, seg_rows)
