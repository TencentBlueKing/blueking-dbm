# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2021 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and limitations under the License.
"""
import logging
import re
from collections import defaultdict
from datetime import datetime

from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from backend.components.kubernetes.client import KubernetesApi
from backend.db_meta.enums import ClusterPhase, ClusterStatus, ClusterType
from backend.db_meta.models import Cluster
from backend.exceptions import AppBaseException
from backend.flow.utils.k8s_db.vm.consts import (
    COMPONENT_VMSELECT,
    COMPONENT_VMSTORAGE,
    QUERY_TOPO_NAME,
    STORAGE_ADDON_TYPE,
    VMINSERT_PORT,
)
from backend.flow.utils.vm.consts import VMSELECT_STORAGE_PORT, VMSTORAGE_NODE_START_PORT
from backend.utils.basic import chunk_lists

logger = logging.getLogger(__name__)

# DBS 批量集群查询和绑定关系分页的上限均为 100。
DBS_BATCH_SIZE = 100
# 与 k8s-dbs ComponentResource.replicas 的规格上限一致。
MAX_COMPONENT_REPLICAS = 1000


def _valid_cluster_id(value) -> bool:
    return type(value) is int and 0 < value < 2**63


def get_storage_summaries(bk_biz_id: int, cluster_ids: list, *, by_crd_id: bool = False) -> dict:
    """按 DBM ID 或绑定表中的 DBS 主键批量查询，结果统一以 DBM ID 索引。"""
    summaries = {}
    key = "crdClusterIds" if by_crd_id else "clusterIds"
    for ids in chunk_lists(cluster_ids, DBS_BATCH_SIZE):
        rows = KubernetesApi.batch_vm_storage_summaries({key: ids}, use_admin=True)
        if not isinstance(rows, list):
            raise AppBaseException(_("DBS 返回的 VM 存储摘要格式异常"))
        for row in rows:
            if not isinstance(row, dict) or "dbmClusterId" not in row:
                raise AppBaseException(_("DBS 未返回 VM 存储摘要，请检查服务版本"))
            cluster_id = row["dbmClusterId"]
            if (
                row.get("bkBizId") != bk_biz_id
                or not _valid_cluster_id(cluster_id)
                or not _valid_cluster_id(row.get("id"))
            ):
                continue
            if cluster_id in summaries:
                raise AppBaseException(_("VM 标准集群元数据重复，请联系管理员"))
            summaries[cluster_id] = row
    return summaries


def resolve_storage_sources(bk_biz_id: int, cluster_ids: list, target: str) -> list:
    """按提单顺序解析标准集群，只有跨 BCS 访问才依赖存储入口。"""
    if not isinstance(cluster_ids, list) or not cluster_ids or not all(map(_valid_cluster_id, cluster_ids)):
        raise AppBaseException(_("请传入非空的 VM 标准集群 ID 列表"))
    clusters = Cluster.objects.filter(
        bk_biz_id=bk_biz_id,
        cluster_type=ClusterType.K8sVictoriametricsCluster,
        phase=ClusterPhase.ONLINE,
        status=ClusterStatus.NORMAL,
    ).in_bulk(cluster_ids)
    if len(clusters) != len(cluster_ids):
        raise AppBaseException(_("请选择当前业务下在线且状态正常的 VM 标准集群，且不能重复"))
    summaries = get_storage_summaries(bk_biz_id, cluster_ids)
    if summaries.keys() != clusters.keys() or len({row["id"] for row in summaries.values()}) != len(clusters):
        raise AppBaseException(_("VM 标准集群元数据缺失或 DBS 主键重复"))
    sources = []
    for cluster_id in cluster_ids:
        cluster = clusters[cluster_id]
        summary = summaries[cluster_id]
        if summary.get("clusterName") != cluster.name:
            raise AppBaseException(_("标准集群 {} 元数据不一致").format(cluster.name))
        _mode, nodes = resolve_storage_nodes(summary, cluster.immute_domain, target)
        if not nodes:
            raise AppBaseException(_("跨 BCS 标准集群 {} 未启用存储入口").format(cluster.name))
        sources.append({"crd_id": summary["id"], "storage_nodes": nodes})
    return sources


def get_query_cluster_detail(bk_biz_id: int, query_cluster_id: int) -> dict:
    """校验 DBM 查询集群，获取 DBS 主键及所在 BCS 集群信息。"""
    return _query_cluster_and_detail(bk_biz_id, query_cluster_id)[1]


def _query_cluster_and_detail(bk_biz_id: int, query_cluster_id: int) -> tuple[Cluster, dict]:
    cluster = Cluster.objects.filter(
        id=query_cluster_id, bk_biz_id=bk_biz_id, cluster_type=ClusterType.K8sVictoriametricsSelect
    ).first()
    if not cluster:
        raise AppBaseException(_("当前业务下不存在该 VM 查询集群"))
    detail = KubernetesApi.cluster_detail({"cluster_id": cluster.id}, use_admin=True) or {}
    _validate_query_detail(bk_biz_id, detail)
    if detail.get("clusterName") != cluster.name:
        raise AppBaseException(_("VM 查询集群元数据校验失败"))
    return cluster, detail


def _validate_query_detail(bk_biz_id: int, detail: dict) -> None:
    if (
        not isinstance(detail, dict)
        or not _valid_cluster_id(detail.get("id"))
        or not _valid_cluster_id(detail.get("bkBizId"))
        or detail.get("bkBizId") != bk_biz_id
        or detail.get("topoName") != QUERY_TOPO_NAME
        or not isinstance(detail.get("addonInfo"), dict)
        or detail["addonInfo"].get("addonType") != STORAGE_ADDON_TYPE
    ):
        raise AppBaseException(_("VM 查询集群元数据校验失败"))


def list_vm_cluster_bindings(select_crd_id: int) -> list:
    """按查询集群的 DBS 主键读取全部绑定。"""
    return _list_vm_cluster_bindings("selectClusterId", select_crd_id)


def _list_vm_cluster_bindings(field: str, crd_id: int) -> list:
    """按指定端的 DBS 主键分页，分页中断或总数变化时拒绝返回部分结果。"""
    if not _valid_cluster_id(crd_id):
        raise AppBaseException(_("VM 集群 DBS 主键无效"))
    bindings = []
    page = 1
    total = None
    while total is None or len(bindings) < total:
        data = KubernetesApi.list_vm_cluster_bindings(
            {field: crd_id, "page": page, "limit": DBS_BATCH_SIZE}, use_admin=True
        )
        if not isinstance(data, dict):
            raise AppBaseException(_("VM 集群绑定关系分页数据不完整，请重试"))
        if total is None:
            total = data.get("count")
        rows = data.get("result")
        if (
            type(data.get("count")) is not int
            or data["count"] != total
            or not isinstance(rows, list)
            or len(rows) > DBS_BATCH_SIZE
            or len(bindings) + len(rows) > total
            or (not rows and total)
            or not all(isinstance(row, dict) for row in rows)
        ):
            raise AppBaseException(_("VM 集群绑定关系分页数据不完整，请重试"))
        bindings.extend(rows)
        page += 1
    return bindings


def list_bound_select_versions(storage_crd_id: int) -> dict[int, int]:
    """按存储端反查查询集群，使用绑定记录主键识别解绑后重绑。"""
    versions = {}
    binding_ids = set()
    for row in _list_vm_cluster_bindings("storageClusterId", storage_crd_id):
        select_id = row.get("selectClusterId")
        binding_id = row.get("id")
        if (
            not _valid_cluster_id(row.get("storageClusterId"))
            or row["storageClusterId"] != storage_crd_id
            or not _valid_cluster_id(select_id)
            or select_id == storage_crd_id
            or select_id in versions
            or not _valid_cluster_id(binding_id)
            or binding_id in binding_ids
        ):
            raise AppBaseException(_("VM 集群绑定关系异常，请联系管理员"))
        versions[select_id] = binding_id
        binding_ids.add(binding_id)
    return versions


def _query_location(detail: dict) -> tuple[str, str, str]:
    config = detail.get("k8sClusterConfig")
    bcs = config.get("clusterName") if isinstance(config, dict) else None
    location = (bcs, detail.get("namespace"), detail.get("clusterName"))
    if not all(isinstance(name, str) and name.strip() for name in location):
        raise AppBaseException(_("VM 查询集群名称、BCS 信息或命名空间缺失"))
    return location


def get_bound_select_clusters(bk_biz_id: int, storage_crd_id: int) -> list[dict]:
    """按绑定表反查 VM 查询集群，并通过 DBM ID 正向核对同一 CRD 和部署位置。"""
    return [
        get_bound_select_cluster(bk_biz_id, select_id, binding_id)
        for select_id, binding_id in sorted(list_bound_select_versions(storage_crd_id).items())
    ]


def get_bound_select_cluster(bk_biz_id: int, select_id: int, binding_id: int) -> dict:
    """只解析当前分支的查询集群；绑定版本由调用方在提交前再次核对。"""
    detail = KubernetesApi.cluster_detail_by_crd_id({"id": select_id}, use_admin=True)
    _validate_query_detail(bk_biz_id, detail)
    if detail["id"] != select_id:
        raise AppBaseException(_("VM 查询集群 {} 与绑定记录不一致").format(select_id))
    bcs, namespace, name = _query_location(detail)
    # DBS 详情没有 DBM ID；不能仅凭名称确定配置修改目标，也不能跳过离线的同名集群。
    try:
        cluster = Cluster.objects.get(
            bk_biz_id=bk_biz_id, cluster_type=ClusterType.K8sVictoriametricsSelect, name=name
        )
    except (Cluster.DoesNotExist, Cluster.MultipleObjectsReturned):
        raise AppBaseException(_("当前业务下 VM 查询集群 {} 不存在或重名").format(name))
    accessible, reason = cluster.can_access()
    if not accessible:
        raise AppBaseException(_("VM 查询集群 {} 不可访问：{}").format(name, reason))
    forward = get_query_cluster_detail(bk_biz_id, cluster.id)
    if forward["id"] != select_id or _query_location(forward) != (bcs, namespace, name):
        raise AppBaseException(_("VM 查询集群 {} 的 DBM 与 DBS 元数据不一致").format(name))
    return {
        "cluster_id": cluster.id,
        "select_crd_id": select_id,
        "binding_id": binding_id,
        "k8s_cluster_name": bcs,
        "namespace": namespace,
        "cluster_name": name,
    }


def get_bound_storages(bk_biz_id: int, select_crd_id: int) -> dict[int, tuple[dict, str]]:
    """通过 CRD 主键匹配绑定时间和存储摘要，保持绑定顺序，结果以 DBM ID 索引。"""
    bound_at = {}
    for row in list_vm_cluster_bindings(select_crd_id):
        crd_id = row.get("storageClusterId")
        if (
            row.get("selectClusterId") != select_crd_id
            or not _valid_cluster_id(crd_id)
            or crd_id == select_crd_id
            or crd_id in bound_at
        ):
            raise AppBaseException(_("VM 集群绑定关系异常，请联系管理员"))
        bound_at[crd_id] = format_bound_at(row.get("createdAt"))

    summaries = get_storage_summaries(bk_biz_id, list(bound_at), by_crd_id=True)
    dbm_ids = {row["id"]: dbm_id for dbm_id, row in summaries.items() if _valid_cluster_id(row.get("id"))}
    if len(summaries) != len(bound_at) or dbm_ids.keys() != bound_at.keys():
        raise AppBaseException(_("已绑定 VM 标准集群元数据缺失或不一致，请联系管理员"))
    result = {}
    for crd_id, created_at in bound_at.items():
        dbm_id = dbm_ids[crd_id]
        result[dbm_id] = (summaries[dbm_id], created_at)
    return result


def is_storage_entry_enabled(storage: dict, domain: str) -> bool:
    """DBS 已核对共享 CLB、VIP 和全部实例端口，DBM 还需提供统一域名。"""
    # 共享 CLB 的 8480、8481 已分配给 vminsert 和 vmselect。
    replicas = storage.get("vmstorageReplicas")
    return (
        type(replicas) is int
        and 0 < replicas <= VMINSERT_PORT - VMSTORAGE_NODE_START_PORT
        and bool(domain and domain.strip())
        and storage.get("storageEntryEnabled") is True
    )


def resolve_storage_nodes(storage: dict, domain: str, target_k8s_cluster: str) -> tuple[str, list[str]]:
    """同 BCS 使用各 Pod 的 Headless Service 域名，跨 BCS 使用统一域名和实例端口。"""
    source = storage.get("k8sClusterName")
    replicas = storage.get("vmstorageReplicas")
    namespace = storage.get("namespace")
    names = (source, target_k8s_cluster, storage.get("clusterName"), namespace)
    if not all(isinstance(name, str) and name.strip() for name in names):
        raise AppBaseException(_("VM 集群名称、BCS 信息或命名空间缺失"))
    if type(replicas) is not int or not 0 < replicas <= MAX_COMPONENT_REPLICAS:
        raise AppBaseException(_("VM 标准集群 vmstorage 副本数无效"))
    if source == target_k8s_cluster:
        component = f"{storage['clusterName']}-{COMPONENT_VMSTORAGE}"
        headless = f"{component}-headless.{namespace}.svc.cluster.local"
        return "in_cluster", [f"{component}-{i}.{headless}:{VMSELECT_STORAGE_PORT}" for i in range(replicas)]

    if not is_storage_entry_enabled(storage, domain):
        if storage.get("storageEntryEnabled") is True:
            raise AppBaseException(_("VM 标准集群存储入口域名或端口无效"))
        return "clb_vip", []
    return "clb_vip", [f"{domain}:{VMSTORAGE_NODE_START_PORT + i}" for i in range(replicas)]


def format_bound_at(created_at: str) -> str:
    """DBS 的 createdAt 使用业务时区，转换为带时区的 ISO 8601 时间。"""
    try:
        value = datetime.fromisoformat(created_at)
    except (TypeError, ValueError):
        raise AppBaseException(_("VM 集群绑定时间无效"))
    if timezone.is_naive(value):
        value = timezone.make_aware(value, timezone.get_default_timezone())
    return value.isoformat()


def storage_cluster_info(cluster, storage, mode, nodes, bound_at):
    return {
        "id": cluster.id,
        "cluster_name": cluster.name,
        "cluster_alias": cluster.alias,
        "immute_domain": cluster.immute_domain,
        "k8s_cluster_name": storage.get("k8sClusterName", ""),
        "vmstorage_replicas": storage.get("vmstorageReplicas"),
        "access_mode": mode,
        "storage_nodes": nodes,
        "bound_at": bound_at,
    }


def match_legacy_storage_nodes(bk_biz_id, target, nodes):
    """仅用于展示。按完整域名或同 BCS、同命名空间的 Headless 地址匹配，不创建绑定。"""
    headless = re.compile(
        rf"(?P<name>[^.]+)-{COMPONENT_VMSTORAGE}-[0-9]+\.(?P=name)-{COMPONENT_VMSTORAGE}-headless"
        rf"\.(?P<namespace>[^.]+)\.svc\.cluster\.local:{VMSELECT_STORAGE_PORT}"
    )
    addresses = {}
    domains, names = set(), set()
    for node in nodes:
        if match := headless.fullmatch(node):
            names.add(match["name"])
            addresses[node] = ("in_cluster", match["name"], match["namespace"])
            continue
        host, _, port = node.rpartition(":")
        if host and re.fullmatch("[0-9]{4}", port) and VMSTORAGE_NODE_START_PORT <= int(port) < VMINSERT_PORT:
            domains.add(host)
            addresses[node] = ("clb_vip", host, "")

    if not addresses:
        return [], nodes
    clusters = (
        Cluster.objects.filter(
            Q(immute_domain__in=domains) | Q(name__in=names),
            bk_biz_id=bk_biz_id,
            cluster_type=ClusterType.K8sVictoriametricsCluster,
        )
        .only("name", "alias", "immute_domain")
        .in_bulk()
    )
    try:
        summaries = get_storage_summaries(bk_biz_id, list(clusters))
    except AppBaseException:
        # 旧版 DBS 可能没有存储摘要；仍可按唯一域名识别，不能仅凭同名推断 Headless 归属。
        logger.warning("无法获取历史 VM 存储摘要，bk_biz_id=%s", bk_biz_id, exc_info=True)
        summaries = {}

    candidates = defaultdict(list)
    for cluster in clusters.values():
        summary = summaries.get(cluster.id, {})
        if summary and summary.get("clusterName") != cluster.name:
            continue
        candidates[("clb_vip", cluster.immute_domain, "")].append(cluster)
        if summary.get("k8sClusterName") == target:
            candidates[("in_cluster", cluster.name, summary.get("namespace"))].append(cluster)

    sources, unmatched = {}, []
    for node in nodes:
        address = addresses.get(node)
        matches = candidates.get(address, [])
        if len(matches) != 1:
            unmatched.append(node)
            continue
        cluster = matches[0]
        if cluster.id not in sources:
            sources[cluster.id] = storage_cluster_info(cluster, summaries.get(cluster.id, {}), address[0], [], None)
        sources[cluster.id]["storage_nodes"].append(node)
    return list(sources.values()), unmatched


def get_bound_storage_sources(bk_biz_id: int, detail: dict) -> list:
    target = (detail.get("k8sClusterConfig") or {}).get("clusterName")
    if not target:
        raise AppBaseException(_("VM 查询集群 BCS 信息缺失"))
    bindings = get_bound_storages(bk_biz_id, detail["id"])
    if not bindings:
        return []

    clusters = (
        Cluster.objects.filter(bk_biz_id=bk_biz_id, cluster_type=ClusterType.K8sVictoriametricsCluster)
        .only("name", "alias", "immute_domain")
        .in_bulk(bindings.keys())
    )
    results = []
    for cluster_id, (storage, bound_at) in bindings.items():
        cluster = clusters.get(cluster_id)
        if not cluster or storage.get("clusterName") != cluster.name:
            raise AppBaseException(_("当前业务下已绑定的 VM 标准集群不存在或元数据不一致"))
        mode, nodes = resolve_storage_nodes(storage, cluster.immute_domain, target)
        results.append(storage_cluster_info(cluster, storage, mode, nodes, bound_at))
    return results


def get_display_storage(bk_biz_id: int, cluster_id: int, phase=None, *, match_legacy=True) -> tuple[list, list]:
    """详情与提单快照共用来源识别逻辑。拓扑可跳过旧地址匹配，直接展示原始节点。"""
    cluster, detail = _query_cluster_and_detail(bk_biz_id, cluster_id)
    sources = get_bound_storage_sources(bk_biz_id, detail)
    target = detail["k8sClusterConfig"]["clusterName"]
    if (phase or cluster.phase) == ClusterPhase.OFFLINE or not detail.get("namespace"):
        return sources, []

    # 在线集群始终读取实际配置，避免绑定记录掩盖仍在生效的历史地址。
    component = (
        KubernetesApi.component_config(
            {
                "k8sClusterName": target,
                "clusterName": detail["clusterName"],
                "namespace": detail["namespace"],
                "componentName": COMPONENT_VMSELECT,
            },
            use_admin=True,
        )
        or {}
    )
    raw = (component.get("config") or {}).get("storageNode") or ""
    nodes = [node.strip() for node in raw.split(",") if node.strip()]
    if sources:
        bound_nodes = {node for source in sources for node in source.get("storage_nodes", [])}
        return sources, [node for node in nodes if node not in bound_nodes]
    if match_legacy and nodes:
        return match_legacy_storage_nodes(bk_biz_id, target, nodes)
    return [], nodes
