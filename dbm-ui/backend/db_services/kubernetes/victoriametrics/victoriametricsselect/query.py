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

from backend.components.kubernetes.client import KubernetesApi
from backend.db_meta.api.cluster.k8s_vm.victoriametricsselect.detail import scan_cluster
from backend.db_meta.enums import ClusterPhase, ClusterType, InstanceRole
from backend.db_meta.models.cluster import Cluster
from backend.db_services.dbbase.resources.query import ResourceList
from backend.db_services.dbbase.resources.register import register_resource_decorator
from backend.db_services.kubernetes.victoriametrics.query import VictoriaMetricsBaseListRetrieveResource
from backend.db_services.kubernetes.victoriametrics.storage import (
    get_bound_storages,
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
from backend.flow.utils.k8s_db.vm.consts import COMPONENT_VMSELECT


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

        count = clusters.count()
        if offset >= count:
            return ResourceList(count=count, data=[])
        end = count if limit == -1 else offset + limit
        page = clusters.only("id", "name", "alias", "immute_domain", "phase").order_by("id")[offset:end]
        summaries = get_storage_summaries(bk_biz_id, [cluster.id for cluster in page])
        target = query_params.get("k8s_cluster_name", "")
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
                mode, accessible = "in_cluster", bool(summary.get("namespace"))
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
            "selectable": cluster.phase == ClusterPhase.ONLINE and replicas > 0 and accessible,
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
        # storage_nodes 需要请求第三方接口，列表只占位返回空列表，真实数据由详情接口返回
        cluster_info["storage_nodes"] = []
        return cluster_info

    @classmethod
    def _retrieve_cluster(cls, cluster_details: dict, cluster_id: int) -> dict:
        """集群详情补充外部 VMStorage 节点

        storage_nodes 需要请求第三方接口获取组件配置，只在详情接口返回；
        列表接口不再逐集群请求，避免 N+1 拖慢列表。
        """
        cluster_details = super()._retrieve_cluster(cluster_details, cluster_id)
        k8s_cluster_name = cluster_details.get("k8s_cluster_name", "")
        namespace = cluster_details.get("namespace", "")
        if k8s_cluster_name and namespace:
            cluster_details["storage_nodes"] = cls._get_storage_nodes(
                cluster_details.get("cluster_name", ""), cluster_details.get("phase", ""), k8s_cluster_name, namespace
            )
        else:
            cluster_details["storage_nodes"] = []
        return cluster_details

    @classmethod
    def _get_storage_nodes(cls, cluster_name: str, phase: str, bcs_cluster_name: str, namespace: str) -> list:
        """从 VMSelect 当前组件配置读取外部 VMStorage 节点，支持同步接入的集群。"""
        # 禁用集群不再查询组件配置
        if phase == ClusterPhase.OFFLINE.value:
            return []
        component = KubernetesApi.component_config(
            {
                "k8sClusterName": bcs_cluster_name,
                "clusterName": cluster_name,
                "namespace": namespace,
                "componentName": COMPONENT_VMSELECT,
            },
            use_admin=True,
        )
        storage_node = (component.get("config") or {}).get("storageNode") or ""
        return [node.strip() for node in storage_node.split(",") if node.strip()]

    @classmethod
    def get_topo_graph(
        cls, bk_biz_id: int, cluster_id: int, bcs_cluster_name: str = None, namespace: str = None
    ) -> dict:
        cluster = Cluster.objects.get(bk_biz_id=bk_biz_id, id=cluster_id)
        storage_nodes = cls._get_storage_nodes(cluster.name, cluster.phase, bcs_cluster_name, namespace)
        return scan_cluster(cluster, bcs_cluster_name, namespace, storage_nodes).to_dict()

    @staticmethod
    def list_bound_storage_clusters(bk_biz_id: int, query_cluster_id: int) -> list:
        """批量回查 DBM 标准集群，按绑定顺序返回查询集群的存储地址。"""
        detail = get_query_cluster_detail(bk_biz_id, query_cluster_id)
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
            results.append(
                {
                    "id": cluster.id,
                    "cluster_name": cluster.name,
                    "cluster_alias": cluster.alias,
                    "immute_domain": cluster.immute_domain,
                    "k8s_cluster_name": storage["k8sClusterName"],
                    "vmstorage_replicas": storage["vmstorageReplicas"],
                    "access_mode": mode,
                    "storage_nodes": nodes,
                    "bound_at": bound_at,
                }
            )
        return results
