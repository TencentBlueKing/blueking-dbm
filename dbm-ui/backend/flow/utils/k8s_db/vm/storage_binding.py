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

import re
from datetime import datetime

from django.utils.translation import gettext as _

from backend.components import KubernetesApi
from backend.db_meta.enums import ClusterPhase, ClusterType
from backend.db_meta.models import Cluster
from backend.db_services.kubernetes.victoriametrics import storage
from backend.flow.utils.k8s_db.vm.consts import COMPONENT_VMSTORAGE, VMINSERT_PORT
from backend.flow.utils.k8s_db.vm.k8s_vm_context_dataclass import K8sVmSelectStorageContext
from backend.flow.utils.vm.consts import VMSELECT_STORAGE_PORT, VMSTORAGE_NODE_START_PORT
from backend.ticket.constants import TicketFlowStatus
from backend.ticket.models import ClusterOperateRecord, Ticket


def _valid_id(value):
    return type(value) is int and 0 < value < 2**63


def _binding_versions(bound):
    return {dbm_id: (row["id"], bound_at) for dbm_id, (row, bound_at) in bound.items()}


def _snapshot(select_id, versions):
    # 单据详情经 JSON 序列化，使用有序列表以免整数键转换成字符串。
    return {"select_id": select_id, "bindings": sorted([key, *value] for key, value in versions.items())}


def get_storage_binding_snapshot(bk_biz_id: int, cluster_id: int) -> dict:
    """供提单时在服务端冻结 storage_binding_snapshot，包含空集合和同一来源重新绑定的情况。"""
    select_id = storage.get_query_cluster_detail(bk_biz_id, cluster_id)["id"]
    bound = storage.get_bound_storages(bk_biz_id, select_id)
    return _snapshot(select_id, _binding_versions(bound))


def _check_ticket_baseline(data, context):
    if "storage_binding_snapshot" in data:
        changed = data["storage_binding_snapshot"] != _snapshot(context.select_crd_id, context.original_bindings)
    else:
        # 普通 FlowParamBuilder 只补充公共参数。检查提单后新建的关系及已完成的同类单据（含纯解绑）。
        ticket = Ticket.objects.only("create_at").get(pk=data["uid"], bk_biz_id=data["bk_biz_id"])
        changed = any(datetime.fromisoformat(at) > ticket.create_at for _, at in context.original_bindings.values())
        changed = (
            changed
            or ClusterOperateRecord.objects.filter(
                cluster_id=context.cluster_id,
                ticket__ticket_type=data["ticket_type"],
                flow__status=TicketFlowStatus.SUCCEEDED,
                flow__update_at__gte=ticket.create_at,
            )
            .exclude(ticket_id=data["uid"])
            .exists()
        )
    if changed:
        raise ValueError(_("提单后 VM 存储绑定已变化，请刷新绑定列表后重新提单"))


def query_context(data):
    cluster_id, biz = data.get("cluster_id"), data.get("bk_biz_id")
    ids = data.get("storage_cluster_ids")
    if not _valid_id(cluster_id) or not _valid_id(biz) or not _valid_id(data.get("uid")):
        raise ValueError(_("查询集群、业务或单据 ID 无效"))
    if not isinstance(ids, list) or not ids or not all(_valid_id(i) and i != cluster_id for i in ids):
        raise ValueError(_("请至少保留一个标准集群，并传入合法的标准集群 ID 列表"))
    if not isinstance(data.get("created_by"), str) or not 0 < len(data["created_by"].strip()) <= 50:
        raise ValueError(_("单据创建人为空或超长"))
    detail = storage.get_query_cluster_detail(biz, cluster_id)
    cluster = Cluster.objects.get(pk=cluster_id, bk_biz_id=biz, cluster_type=ClusterType.K8sVictoriametricsSelect)
    accessible, reason = cluster.can_access()
    if not accessible:
        raise ValueError(reason)
    bcs = (detail.get("k8sClusterConfig") or {}).get("clusterName")
    if not bcs or not detail.get("namespace") or not detail.get("clusterName"):
        raise ValueError(_("VM 查询集群的 BCS 信息不完整"))
    return K8sVmSelectStorageContext(
        cluster_id=cluster_id,
        select_crd_id=detail["id"],
        k8s_cluster_name=bcs,
        cluster_name=detail["clusterName"],
        namespace=detail["namespace"],
    )


def _historical_nodes(nodes, summary, domain, bcs):
    """按完整域名和实例端口识别存量地址，不依赖当前副本数或 CLB 开关。"""
    if not domain and summary["k8sClusterName"] != bcs:
        raise ValueError(_("跨 BCS 存量集群缺少域名，无法确认历史存储地址"))
    component = f"{summary['clusterName']}-{COMPONENT_VMSTORAGE}"
    suffix = f".{component}-headless.{summary['namespace']}.svc.cluster.local:{VMSELECT_STORAGE_PORT}"
    pattern = re.compile(rf"{re.escape(component)}-[0-9]+{re.escape(suffix)}")
    result = {node for node in nodes if pattern.fullmatch(node)}
    # 历史 CLB 地址也可能在当前已改走 Headless Service 的集群中。
    for node in nodes:
        host, separator, port = node.rpartition(":")
        if (
            domain
            and separator
            and host == domain
            and port.isdecimal()
            and VMSTORAGE_NODE_START_PORT <= int(port) < VMINSERT_PORT
        ):
            result.add(node)
    return result


def plan_storage_refresh(context, config, summary, domain, target_replicas):
    """只补齐本次扩容来源的缺失地址，不借扩容切换访问模式或清理其他来源。"""
    bcs = context.k8s_cluster_name
    _mode, desired = storage.resolve_storage_nodes(summary, domain, bcs)
    if len(desired) != target_replicas:
        raise ValueError(_("vmstorage 地址数量与扩容目标不符"))
    nodes = [node.strip() for node in config["storageNode"].split(",") if node.strip()]
    existing = _historical_nodes(nodes, summary, domain, bcs)
    if existing.difference(desired):
        raise ValueError(_("vmstorage 历史地址与目标访问方式或副本数冲突，请核对配置"))
    missing = [node for node in desired if node not in existing]
    context.original_config = config
    context.target_config = config.copy()
    if missing:
        context.target_config["storageNode"] = ",".join([*nodes, *missing])


def plan_storage_change(data, context, config, *, syncing=False):
    """原有来源按绑定表反查；新增来源按 DBM ID 查询。仅替换能明确归属的历史地址。"""
    biz = data["bk_biz_id"]
    targets = list(dict.fromkeys(data["storage_cluster_ids"]))
    bound = storage.get_bound_storages(biz, context.select_crd_id)
    context.original_bindings = _binding_versions(bound)
    if not syncing:
        _check_ticket_baseline(data, context)
    summaries = {key: row for key, (row, _) in bound.items()}
    additions = [key for key in targets if key not in bound]
    if additions:
        extra = storage.get_storage_summaries(biz, additions)
        if extra.keys() != set(additions):
            raise ValueError(_("新增 VM 标准集群元数据缺失或不一致"))
        summaries.update(extra)
    clusters = Cluster.objects.filter(bk_biz_id=biz, cluster_type=ClusterType.K8sVictoriametricsCluster).in_bulk(
        set(bound).union(targets)
    )
    if summaries.keys() != clusters.keys():
        raise ValueError(_("当前业务下的 VM 标准集群不存在或元数据不完整"))
    crd_ids = [row.get("id") for row in summaries.values()]
    if not all(map(_valid_id, crd_ids)) or len(set(crd_ids + [context.select_crd_id])) != len(crd_ids) + 1:
        raise ValueError(_("VM 集群 DBS 主键无效或重复"))

    context.target_bindings = {key: summaries[key]["id"] for key in targets}
    nodes = [node.strip() for node in config["storageNode"].split(",") if node.strip()]
    managed, desired = set(), []
    for key in dict.fromkeys([*targets, *bound]):
        row, cluster = summaries[key], clusters[key]
        if row.get("clusterName") != cluster.name or not row.get("k8sClusterName") or not row.get("namespace"):
            raise ValueError(_("标准集群 {} 的 DBS 元数据不一致").format(key))
        existing = set()
        if key in bound:
            existing = _historical_nodes(nodes, row, cluster.immute_domain, context.k8s_cluster_name)
            managed.update(existing)
        if key not in context.target_bindings:
            continue
        if cluster.phase != ClusterPhase.ONLINE:
            raise ValueError(_("标准集群 {} 未启用").format(key))
        if row["k8sClusterName"] != context.k8s_cluster_name and row.get("storageEntryEnabled") is not True:
            if not existing:
                raise ValueError(_("标准集群 {} 未开启存储入口或缺少可保留的地址").format(key))
            desired.extend(node for node in nodes if node in existing)
            continue
        addresses = storage.resolve_storage_nodes(row, cluster.immute_domain, context.k8s_cluster_name)[1]
        if not addresses:
            raise ValueError(_("标准集群 {} 无可用的 vmstorage 地址").format(key))
        desired.extend(addresses)

    stale = managed.difference(desired)
    ordered = dict.fromkeys([node for node in nodes if node not in stale] + desired)
    context.original_config = config
    context.target_config = {**config, "storageNode": ",".join(ordered)}


def bind_deployed_storage_sources(data, context):
    """部署完成后核对回写的查询集群和创建时解析的来源，只补齐缺失的绑定。"""
    live = query_context({**data, "cluster_id": context.cluster_id})
    if (
        live.cluster_name != data["cluster_name"]
        or live.namespace != context.namespace
        or live.k8s_cluster_name != data["k8s_cluster_name"]
    ):
        raise ValueError(_("回写的 VM 查询集群与部署信息不一致"))

    ids = data["storage_cluster_ids"]
    sources = storage.resolve_storage_sources(data["bk_biz_id"], ids, live.k8s_cluster_name)
    if sources != context.storage_sources:
        raise ValueError(_("部署期间 VM 存储来源或地址发生变化，请核对配置"))
    target = {key: source["crd_id"] for key, source in zip(ids, sources)}
    current = _binding_versions(storage.get_bound_storages(data["bk_biz_id"], live.select_crd_id))
    _sync_bindings(data, live.select_crd_id, before={}, current=current, target=target)


def sync_storage_bindings(data, context):
    """修改存储来源时，先确认查询集群和配置仍与变更计划一致。"""
    select_id = context.select_crd_id
    before, target = context.original_bindings, context.target_bindings
    live = query_context(data)
    plan_storage_change(data, live, context.target_config, syncing=True)
    if (
        live.select_crd_id != select_id
        or live.cluster_name != context.cluster_name
        or live.namespace != context.namespace
        or live.k8s_cluster_name != context.k8s_cluster_name
        or live.target_bindings != target
        or live.target_config != context.target_config
    ):
        raise ValueError(_("查询集群或目标存储地址发生变化，请核对配置"))
    _sync_bindings(data, select_id, before, live.original_bindings, target)


def _sync_bindings(data, select_id, before, current, target):
    """只接受原计划的中间状态。写失败后从 DBS 重读进度，不重建保留的记录。"""
    biz, username = data["bk_biz_id"], data["created_by"]
    if (before.keys() & target.keys()) - current.keys():
        raise ValueError(_("需保留的 VM 存储绑定已丢失"))
    for key, version in current.items():
        if (key in before and before[key] != version) or (key not in before and target.get(key) != version[0]):
            raise ValueError(_("VM 存储绑定发生并发变更，请核对关系后重试"))

    params = {"selectClusterId": select_id, "bk_username": username}
    for key, crd_id in target.items():
        if key not in current:
            created = (
                KubernetesApi.create_vm_cluster_binding({**params, "storageClusterId": crd_id}, use_admin=True) or {}
            )
            if created.get("selectClusterId") != select_id or created.get("storageClusterId") != crd_id:
                raise ValueError(_("新增 VM 存储绑定未确认，暂停解绑并请重试同步节点"))
    for key, (crd_id, _bound_at) in current.items():
        if key not in target:
            # rows=0 也可能是上次请求已成功，统一按回读结果验收。
            KubernetesApi.unbind_vm_cluster({**params, "storageClusterId": crd_id}, use_admin=True)

    final = _binding_versions(storage.get_bound_storages(biz, select_id))
    if {key: version[0] for key, version in final.items()} != target or any(
        final[key] != before[key] for key in before.keys() & target.keys()
    ):
        raise ValueError(_("DBS 绑定与目标不一致，请重试同步节点"))
