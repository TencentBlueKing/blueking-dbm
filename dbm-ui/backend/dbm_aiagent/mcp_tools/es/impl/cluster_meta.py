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
from typing import Any, Dict, List

from django.db.models import Count, Q

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType, InstanceRole
from backend.db_meta.models import Cluster, ClusterEntry, StorageInstance
from backend.dbm_aiagent.mcp_tools.common.impl.biz_helpers import get_biz_by_abbr, get_managed_biz


def list_my_es_bizs(userID: str) -> List:
    """查询用户负责的 ES 业务列表"""
    return get_managed_biz(userID, DBType.Es, detailed=True)


def list_biz_by_name(biz_name: str) -> List:
    """根据业务英文名查询业务详情"""
    return get_biz_by_abbr(biz_name, detailed=True)


def es_list_clusters(bk_biz_id: int) -> List:
    """查询业务下的 ES 集群列表"""
    clusters = Cluster.objects.filter(bk_biz_id=bk_biz_id, cluster_type=ClusterType.Es,).annotate(
        master_count=Count("storageinstance", filter=Q(storageinstance__instance_role=InstanceRole.ES_MASTER.value)),
        hot_count=Count(
            "storageinstance", filter=Q(storageinstance__instance_role=InstanceRole.ES_DATANODE_HOT.value)
        ),
        cold_count=Count(
            "storageinstance", filter=Q(storageinstance__instance_role=InstanceRole.ES_DATANODE_COLD.value)
        ),
        client_count=Count("storageinstance", filter=Q(storageinstance__instance_role=InstanceRole.ES_CLIENT.value)),
    )

    return [
        {
            "cluster_id": c.id,
            "bk_cloud_id": c.bk_cloud_id,
            "cluster_type": c.cluster_type,
            "immute_domain": c.immute_domain,
            "alias": c.alias,
            "region": c.region,
            "master_count": c.master_count,
            "hot_count": c.hot_count,
            "cold_count": c.cold_count,
            "client_count": c.client_count,
            "es_version": c.major_version,
        }
        for c in clusters
    ]


def dedup_ips(raw_ips) -> List[str]:
    """规范化入参 IP：兼容单个字符串、去空白、去重并保持顺序

    注意 set 是无序容器，其迭代顺序在不同进程/插入历史下不稳定；为了让 MCP 工具输出可复现，
    对 set 输入先排序，再走 dict.fromkeys 去重。
    """
    if not raw_ips:
        return []
    if isinstance(raw_ips, set):
        raw_ips = sorted(raw_ips, key=str)
    elif not isinstance(raw_ips, (list, tuple)):
        raw_ips = [raw_ips]
    return list(dict.fromkeys(str(ip).strip() for ip in raw_ips if ip and str(ip).strip()))


def list_es_clusters_by_ip(ips: List[str], bk_cloud_id: int, bk_biz_id: int = None) -> Dict[str, Any]:
    """根据节点 IP 和云区域反查所属的 ES 集群

    Args:
        ips: 节点 IP 列表
        bk_cloud_id: 云区域 ID
        bk_biz_id: 业务 ID，指定后只在对应业务范围内查询

    Returns:
        {"clusters": [...], "not_found_ips": [...]}
        每个集群包含基本信息以及命中的实例列表（含角色、端口、状态等）
    """
    # 去重并保持入参顺序，便于稳定输出；与权限层共用同一套规范化规则
    unique_ips = dedup_ips(ips)
    if not unique_ips:
        return {"clusters": [], "not_found_ips": []}

    queryset = StorageInstance.objects.filter(
        machine__ip__in=unique_ips,
        machine__bk_cloud_id=bk_cloud_id,
        cluster__cluster_type=ClusterType.Es,
    )
    if bk_biz_id is not None:
        queryset = queryset.filter(cluster__bk_biz_id=bk_biz_id)

    instances = list(
        queryset.select_related("machine")
        .values(
            "id",
            "port",
            "instance_role",
            "status",
            "machine__ip",
            "machine__bk_host_id",
            "machine__bk_cloud_id",
            "cluster__id",
            "cluster__bk_biz_id",
            "cluster__bk_cloud_id",
            "cluster__cluster_type",
            "cluster__immute_domain",
            "cluster__alias",
            "cluster__major_version",
            "cluster__region",
            "cluster__phase",
        )
        .distinct()
    )

    matched_ips = set()
    # 按集群聚合实例信息
    cluster_map: Dict[int, Dict[str, Any]] = {}
    for inst in instances:
        matched_ips.add(inst["machine__ip"])
        cluster_id = inst["cluster__id"]
        cluster_info = cluster_map.setdefault(
            cluster_id,
            {
                "bk_biz_id": inst["cluster__bk_biz_id"],
                "bk_cloud_id": inst["cluster__bk_cloud_id"],
                "cluster_id": cluster_id,
                "cluster_type": inst["cluster__cluster_type"],
                "immute_domain": inst["cluster__immute_domain"],
                "alias": inst["cluster__alias"],
                "es_version": inst["cluster__major_version"],
                "region": inst["cluster__region"],
                "phase": inst["cluster__phase"],
                "instances": [],
            },
        )
        cluster_info["instances"].append(
            {
                "ip": inst["machine__ip"],
                "port": inst["port"],
                "bk_host_id": inst["machine__bk_host_id"],
                "bk_cloud_id": inst["machine__bk_cloud_id"],
                "instance_role": inst["instance_role"],
                "instance_status": inst["status"],
            }
        )

    clusters = sorted(cluster_map.values(), key=lambda item: (item["bk_biz_id"], item["cluster_id"]))
    for cluster in clusters:
        cluster["instances"].sort(key=lambda item: (item["ip"], item["port"]))

    not_found_ips = [ip for ip in unique_ips if ip not in matched_ips]
    return {"clusters": clusters, "not_found_ips": not_found_ips}


def _get_machine_stats(all_machine_ids) -> Dict:
    """统计机器分布信息"""
    from backend.db_meta.models import Machine

    machines = Machine.objects.filter(bk_host_id__in=all_machine_ids).select_related("bk_city")

    machine_distribution = {
        "total_count": len(all_machine_ids),
        "by_sub_zone": defaultdict(int),
        "by_os": defaultdict(int),
        "by_device_class": defaultdict(int),
        "spec_summary": defaultdict(int),
    }

    for machine in machines:
        if machine.bk_sub_zone:
            machine_distribution["by_sub_zone"][machine.bk_sub_zone] += 1
        if machine.bk_os_name:
            machine_distribution["by_os"][machine.bk_os_name] += 1
        if machine.bk_svr_device_cls_name:
            machine_distribution["by_device_class"][machine.bk_svr_device_cls_name] += 1
        if machine.spec_id:
            machine_distribution["spec_summary"][f"spec_{machine.spec_id}"] += 1

    return machine_distribution


def _get_spec_details(spec_keys: List, specs: Dict = None) -> Dict:
    """获取规格详细信息；可传入已查询的 specs 缓存以避免重复查询"""
    if not spec_keys:
        return {}

    spec_ids = []
    for key in spec_keys:
        if key.startswith("spec_"):
            try:
                spec_ids.append(int(key.replace("spec_", "")))
            except ValueError:
                continue

    if not spec_ids:
        return {}

    if specs is None:
        from backend.db_meta.models import Spec

        specs = {spec.spec_id: spec for spec in Spec.objects.filter(spec_id__in=spec_ids)}

    return {
        spec_id: {
            "spec_id": spec_id,
            "spec_name": specs[spec_id].spec_name,
            "cpu": specs[spec_id].cpu,
            "memory": specs[spec_id].mem,
            "storage_spec": specs[spec_id].storage_spec,
            "device_class": specs[spec_id].device_class,
            "desc": specs[spec_id].desc,
        }
        for spec_id in spec_ids
        if spec_id in specs
    }


def _build_role_stats(instances, role_label: str) -> Dict:
    """构建单个角色的节点统计信息"""
    role_stats = {
        "by_status": defaultdict(int),
        "versions": set(),
        "machines": set(),
    }
    nodes = []

    spec_ids = set()
    for instance in instances:
        if instance.machine.spec_id:
            spec_ids.add(instance.machine.spec_id)

    specs = {}
    if spec_ids:
        from backend.db_meta.models import Spec

        specs = {spec.spec_id: spec for spec in Spec.objects.filter(spec_id__in=spec_ids)}

    for instance in instances:
        role_stats["by_status"][instance.status] += 1
        if instance.version:
            role_stats["versions"].add(instance.version)
        role_stats["machines"].add(instance.machine.bk_host_id)

        node_info = {
            "ip": instance.machine.ip,
            "bk_host_id": instance.machine.bk_host_id,
            "bk_cloud_id": instance.machine.bk_cloud_id,
            "port": instance.port,
            "instance_id": instance.id,
            "status": instance.status,
            "device_class": instance.machine.bk_svr_device_cls_name,
        }
        if instance.machine.spec_id and instance.machine.spec_id in specs:
            spec = specs[instance.machine.spec_id]
            node_info["spec"] = {
                "spec_id": spec.spec_id,
                "spec_name": spec.spec_name,
                "cpu": spec.cpu,
                "memory": spec.mem,
                "storage_spec": spec.storage_spec,
            }
        nodes.append(node_info)

    machine_stats = _get_machine_stats(role_stats["machines"])
    return {
        "role": role_label,
        "node_count": instances.count(),
        "by_status": dict(sorted(role_stats["by_status"].items())),
        "versions": sorted(list(role_stats["versions"])),
        "machine_count": len(role_stats["machines"]),
        "by_os": dict(sorted(machine_stats["by_os"].items())),
        "by_sub_zone": dict(sorted(machine_stats["by_sub_zone"].items())),
        "by_device_class": dict(sorted(machine_stats["by_device_class"].items())),
        "by_spec": dict(sorted(machine_stats["spec_summary"].items())),
        "spec_details": _get_spec_details(list(machine_stats["spec_summary"].keys()), specs),
        "nodes": nodes,
    }


def cluster_overview(immute_domain: str) -> Dict:
    """查询 ES 集群详细信息，返回统计信息"""
    cluster_obj = Cluster.objects.prefetch_related("tags").get(immute_domain=immute_domain)

    stats = {
        "bk_cloud_id": cluster_obj.bk_cloud_id,
        "bk_biz_id": cluster_obj.bk_biz_id,
        "cluster_id": cluster_obj.id,
        "immute_domain": cluster_obj.immute_domain,
        "alias": cluster_obj.alias,
        "cluster_type": cluster_obj.cluster_type,
        "major_version": cluster_obj.major_version,
        "phase": cluster_obj.phase,
        "region": cluster_obj.region,
        "disaster_tolerance_level": cluster_obj.disaster_tolerance_level,
        "tags": ["{}:{}".format(tag.key, tag.value) for tag in cluster_obj.tags.all()],
        "cluster_entries": [
            {"entry_type": ce.cluster_entry_type, "entry_addr": ce.entry}
            for ce in ClusterEntry.objects.filter(cluster=cluster_obj)
        ],
    }

    storage_instances = StorageInstance.objects.filter(cluster=cluster_obj).select_related(
        "machine", "machine__bk_city"
    )

    # master 节点
    stats["master_instances"] = _build_role_stats(
        storage_instances.filter(instance_role=InstanceRole.ES_MASTER.value), "master"
    )
    # hot 节点
    stats["hot_instances"] = _build_role_stats(
        storage_instances.filter(instance_role=InstanceRole.ES_DATANODE_HOT.value), "hot"
    )
    # cold 节点
    stats["cold_instances"] = _build_role_stats(
        storage_instances.filter(instance_role=InstanceRole.ES_DATANODE_COLD.value), "cold"
    )
    # client 节点
    stats["client_instances"] = _build_role_stats(
        storage_instances.filter(instance_role=InstanceRole.ES_CLIENT.value), "client"
    )

    return stats


def search_specs_by_name(spec_name: str, spec_cluster_type: str = "es") -> List:
    """根据规格名称模糊查询规格信息

    Args:
        spec_name: 规格名称（支持模糊匹配，如 '16核32G'）
        spec_cluster_type: 规格集群类型，默认为 es

    Returns:
        匹配的规格列表
    """
    from backend.db_meta.models import Spec

    specs = Spec.objects.filter(spec_name__icontains=spec_name, spec_cluster_type=spec_cluster_type, enable=True)

    return [
        {
            "spec_id": spec.spec_id,
            "spec_name": spec.spec_name,
            "spec_cluster_type": spec.spec_cluster_type,
            "spec_machine_type": spec.spec_machine_type,
            "cpu": spec.cpu,
            "mem": spec.mem,
            "device_class": spec.device_class,
            "storage_spec": spec.storage_spec,
            "desc": spec.desc,
        }
        for spec in specs
    ]
