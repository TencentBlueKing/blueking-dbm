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

from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from backend.db_meta.api.cluster.k8s_vm.victoriametricsselect.detail import scan_cluster
from backend.db_meta.enums import ClusterPhase, ClusterType, InstanceRole
from backend.db_meta.models.cluster import Cluster
from backend.db_services.dbbase.resources.query import ResourceList
from backend.db_services.dbbase.resources.register import register_resource_decorator
from backend.db_services.kubernetes.victoriametrics.query import VictoriaMetricsBaseListRetrieveResource
from backend.db_services.kubernetes.victoriametrics.storage import (
    MAX_COMPONENT_REPLICAS,
    get_bound_storage_sources,
    get_display_storage,
    get_query_cluster_detail,
    get_storage_summaries,
    is_storage_entry_enabled,
    list_vm_cluster_bindings,
    resolve_storage_nodes,
)
from backend.db_services.kubernetes.victoriametrics.victoriametricscluster.query import (
    VictoriaMetricsClusterListRetrieveResource,
)
from backend.exceptions import AppBaseException


@register_resource_decorator()
class VictoriaMetricsSelectListRetrieveResource(VictoriaMetricsBaseListRetrieveResource):
    cluster_types = [ClusterType.K8sVictoriametricsSelect]
    instance_roles = [InstanceRole.VM_SELECT]
    fields = [
        *VictoriaMetricsBaseListRetrieveResource.fields,
    ]

    @classmethod
    def list_storage_source_clusters(cls, bk_biz_id: int, query_params: dict, limit: int, offset: int) -> ResourceList:
        """先排除已绑定的标准集群并分页，再批量补充当页存储信息。"""
        clusters = Cluster.objects.filter(bk_biz_id=bk_biz_id, cluster_type=ClusterType.K8sVictoriametricsCluster)
        keyword = query_params.get("keyword")
        if keyword:
            clusters = clusters.filter(
                Q(name__icontains=keyword) | Q(immute_domain__icontains=keyword) | Q(alias__icontains=keyword)
            )
        if query_cluster_id := query_params.get("exclude_bound_of"):
            detail = get_query_cluster_detail(bk_biz_id, query_cluster_id)
            bindings = list_vm_cluster_bindings(detail["id"])
            bound = get_storage_summaries(bk_biz_id, [b["storageClusterId"] for b in bindings], by_crd_id=True)
            clusters = clusters.exclude(id__in=bound.keys())

        target = query_params.get("k8s_cluster_name", "")
        if query_params.get("enabled_only"):
            candidates = list(
                clusters.filter(phase=ClusterPhase.ONLINE)
                .only("id", "name", "alias", "immute_domain", "phase", "status")
                .order_by("id")
            )
            summaries = get_storage_summaries(bk_biz_id, [cluster.id for cluster in candidates])
            rows = (cls._storage_source_cluster(c, summaries.get(c.id, {}), target) for c in candidates)
            enabled = [row for row in rows if row["is_storage_entry_enabled"]]
            return ResourceList(count=len(enabled), data=enabled[offset : None if limit == -1 else offset + limit])

        count = clusters.count()
        if offset >= count:
            return ResourceList(count=count, data=[])
        end = count if limit == -1 else offset + limit
        page = clusters.only("id", "name", "alias", "immute_domain", "phase", "status").order_by("id")[offset:end]
        summaries = get_storage_summaries(bk_biz_id, [cluster.id for cluster in page])
        return ResourceList(
            count=count,
            data=[cls._storage_source_cluster(cluster, summaries.get(cluster.id, {}), target) for cluster in page],
        )

    @staticmethod
    def _storage_source_cluster(cluster: Cluster, summary: dict, target: str) -> dict:
        if summary.get("clusterName") != cluster.name:
            summary = {}
        source = summary.get("k8sClusterName", "")
        replicas = summary.get("vmstorageReplicas", 0)
        enabled = is_storage_entry_enabled(summary, cluster.immute_domain)
        # 未选择目标或缺失 BCS 元数据时不能推断为同集群。
        mode, accessible = "", False
        if source and target:
            if source == target:
                mode = "in_cluster"
                accessible = type(replicas) is int and 0 < replicas <= MAX_COMPONENT_REPLICAS
            else:
                mode, accessible = "clb_vip", enabled
        return {
            "id": cluster.id,
            "cluster_name": cluster.name,
            "cluster_alias": cluster.alias,
            "immute_domain": cluster.immute_domain,
            "k8s_cluster_name": source,
            "phase": cluster.phase,
            "vmstorage_replicas": replicas,
            "is_storage_entry_enabled": enabled,
            "access_mode": mode,
            "selectable": cluster.can_access()[0] and bool(summary.get("namespace")) and accessible,
        }

    @staticmethod
    def list_storage_nodes(
        bk_biz_id: int, storage_cluster_id: int, query_cluster_id: int = None, k8s_cluster_name: str = None
    ) -> dict:
        """按已有查询集群或拟部署的 BCS 集群解析标准集群的 vmstorage 访问地址。"""
        cluster = VictoriaMetricsClusterListRetrieveResource.get_cluster(bk_biz_id, storage_cluster_id)
        if cluster.phase != ClusterPhase.ONLINE:
            raise AppBaseException(_("VM 标准集群未启用"))
        if query_cluster_id is not None:
            detail = get_query_cluster_detail(bk_biz_id, query_cluster_id)
            config = detail.get("k8sClusterConfig")
            if not isinstance(config, dict) or not config.get("clusterName"):
                raise AppBaseException(_("VM 查询集群 BCS 信息缺失"))
            k8s_cluster_name = config["clusterName"]

        # vmStorageOnly 在 DBS 侧限定了 VictoriaMetrics 标准拓扑。
        storage = get_storage_summaries(bk_biz_id, [cluster.id]).get(cluster.id)
        if not storage or storage.get("clusterName") != cluster.name:
            raise AppBaseException(_("VM 标准集群元数据缺失或不一致"))
        mode, nodes = resolve_storage_nodes(storage, cluster.immute_domain, k8s_cluster_name)
        return {
            "storage_cluster_id": cluster.id,
            "cluster_name": cluster.name,
            "same_k8s_cluster": mode == "in_cluster",
            "access_mode": mode,
            "is_storage_entry_enabled": is_storage_entry_enabled(storage, cluster.immute_domain),
            "storage_nodes": nodes,
        }

    @classmethod
    def _to_cluster_representation(cls, cluster: Cluster, *args, **kwargs) -> dict:
        cluster_info = super()._to_cluster_representation(cluster, *args, **kwargs)
        # 查询集群无 vminsert 组件，无写入口
        cluster_info["write_entry"] = ""
        return cluster_info

    @classmethod
    def _retrieve_cluster(cls, cluster_details: dict, cluster_id: int) -> dict:
        cluster_details = super()._retrieve_cluster(cluster_details, cluster_id)
        biz = cluster_details["bk_biz_id"]
        sources, unmatched = get_display_storage(biz, cluster_id, cluster_details.get("phase"))
        cluster_details["storage_clusters"] = sources
        cluster_details["storage_nodes"] = unmatched
        return cluster_details

    @classmethod
    def get_topo_graph(
        cls, bk_biz_id: int, cluster_id: int, bcs_cluster_name: str = None, namespace: str = None
    ) -> dict:
        cluster = Cluster.objects.get(bk_biz_id=bk_biz_id, id=cluster_id)
        sources, legacy_nodes = get_display_storage(bk_biz_id, cluster_id, cluster.phase, match_legacy=False)
        if legacy_nodes:
            # 拓扑只需要原始地址，无需反查标准集群，也不能丢掉无法匹配的节点。
            sources = [*sources, {"storage_nodes": legacy_nodes}]
        return scan_cluster(cluster, bcs_cluster_name, namespace, sources).to_dict()

    @staticmethod
    def list_bound_storage_clusters(bk_biz_id: int, query_cluster_id: int) -> list:
        """仅返回真实绑定，避免修改来源时将推断的地址当作已绑定集群。"""
        return get_bound_storage_sources(bk_biz_id, get_query_cluster_detail(bk_biz_id, query_cluster_id))
