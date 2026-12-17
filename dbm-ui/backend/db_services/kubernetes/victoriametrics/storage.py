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
from datetime import datetime

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from backend.components.kubernetes.client import KubernetesApi
from backend.db_meta.enums import ClusterPhase, ClusterStatus, ClusterType
from backend.db_meta.models import Cluster
from backend.exceptions import AppBaseException
from backend.flow.utils.k8s_db.vm.consts import COMPONENT_VMSTORAGE, QUERY_TOPO_NAME, STORAGE_ADDON_TYPE, VMINSERT_PORT
from backend.flow.utils.vm.consts import VMSELECT_STORAGE_PORT, VMSTORAGE_NODE_START_PORT
from backend.utils.basic import chunk_lists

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
        rows = KubernetesApi.batch_cluster_detail({key: ids, "vmStorageOnly": True}, use_admin=True)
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
    cluster = Cluster.objects.filter(
        id=query_cluster_id, bk_biz_id=bk_biz_id, cluster_type=ClusterType.K8sVictoriametricsSelect
    ).first()
    if not cluster:
        raise AppBaseException(_("当前业务下不存在该 VM 查询集群"))
    detail = KubernetesApi.cluster_detail({"cluster_id": cluster.id}, use_admin=True) or {}
    if (
        not isinstance(detail, dict)
        or not _valid_cluster_id(detail.get("id"))
        or detail.get("clusterName") != cluster.name
        or detail.get("bkBizId") != bk_biz_id
        or detail.get("topoName") != QUERY_TOPO_NAME
        or not isinstance(detail.get("addonInfo"), dict)
        or detail["addonInfo"].get("addonType") != STORAGE_ADDON_TYPE
    ):
        raise AppBaseException(_("VM 查询集群元数据校验失败"))
    return detail


def list_vm_cluster_bindings(select_crd_id: int) -> list:
    """按查询集群的 DBS 主键读取全部绑定，分页中断或总数变化时拒绝返回部分结果。"""
    bindings = []
    page = 1
    total = None
    while total is None or len(bindings) < total:
        data = (
            KubernetesApi.list_vm_cluster_bindings(
                {"selectClusterId": select_crd_id, "page": page, "limit": DBS_BATCH_SIZE}, use_admin=True
            )
            or {}
        )
        if total is None:
            total = data.get("count")
        rows = data.get("result")
        if (
            type(total) is not int
            or data.get("count") != total
            or not isinstance(rows, list)
            or len(bindings) + len(rows) > total
            or (not rows and total)
        ):
            raise AppBaseException(_("VM 集群绑定关系分页数据不完整，请重试"))
        bindings.extend(rows)
        page += 1
    return bindings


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
