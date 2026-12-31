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
from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component

from backend.components import KubernetesApi
from backend.db_services.kubernetes.victoriametrics import storage
from backend.db_services.kubernetes.victoriametrics.victoriametricscluster.query import (
    VictoriaMetricsClusterListRetrieveResource,
)
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.utils.k8s_db.vm.k8s_vm_context_dataclass import K8sVmStorageScaleOutContext

MAX_STORAGE_REPLICAS = 480
POD_PAGE_SIZE = 100


def cluster_params(context, username):
    return {
        "k8sClusterName": context.k8s_cluster_name,
        "namespace": context.namespace,
        "clusterName": context.cluster_name,
        "bk_username": username,
    }


def storage_summary(context, biz):
    """扩容前确认存储集群身份，刷新时核对同一 DBS 主键。"""
    summary = storage.get_storage_summaries(biz, [context.cluster_id]).get(context.cluster_id)
    if (
        not summary
        or summary.get("clusterName") != context.cluster_name
        or summary.get("namespace") != context.namespace
        or summary.get("k8sClusterName") != context.k8s_cluster_name
        or (context.storage_crd_id is not None and summary["id"] != context.storage_crd_id)
    ):
        raise ValueError(_("扩容存储集群的 DBS 身份与扩容上下文不一致"))
    return summary


def storage_replicas(context, username):
    detail = KubernetesApi.cluster_describe(cluster_params(context, username), use_admin=True) or {}
    if (detail.get("status") or {}).get("phase") != "Running":
        raise ValueError(_("集群未处于 Running 状态，请等待其他运维操作完成"))
    components = [
        item
        for item in (detail.get("spec") or {}).get("componentList", [])
        if item.get("componentName") == "vmstorage"
    ]
    if len(components) != 1:
        raise ValueError(_("集群必须包含唯一的 vmstorage 组件"))
    replicas = components[0].get("replicas")
    if type(replicas) is not int or not 0 < replicas <= MAX_STORAGE_REPLICAS:
        raise ValueError(_("vmstorage 副本数无效或实例端口与共享 CLB 冲突"))
    return replicas


def storage_pod_names(context, username, expected_replicas):
    """分页必须稳定且完整；不将列表中的 Running 当作 Pod Ready。"""
    names = []
    for page in range(1, (expected_replicas + POD_PAGE_SIZE - 1) // POD_PAGE_SIZE + 1):
        response = (
            KubernetesApi.component_pods(
                {
                    **cluster_params(context, username),
                    "componentName": "vmstorage",
                    "page": page,
                    "limit": POD_PAGE_SIZE,
                },
                use_admin=True,
            )
            or {}
        )
        if response.get("count") != expected_replicas:
            raise ValueError(_("vmstorage Pod 数量与目标不符，请检查扩容进度或并发操作"))
        items = response.get("result") or []
        if not items:
            raise ValueError(_("vmstorage Pod 分页结果不完整"))
        names.extend(item.get("podName") for item in items)
    expected = [f"{context.cluster_name}-vmstorage-{ordinal}" for ordinal in range(expected_replicas)]
    if len(names) != expected_replicas or set(names) != set(expected):
        raise ValueError(_("vmstorage Pod 名称不连续、重复或不属于目标集群，无法安全计算实例端口"))
    return expected


class PrepareK8sVmStorageScaleOutService(BaseService):
    def _execute(self, data, parent_data):
        global_data = data.get_one_of_inputs("global_data")
        resource = VictoriaMetricsClusterListRetrieveResource
        cluster = resource.get_cluster(global_data["bk_biz_id"], global_data["cluster_id"])
        identity = resource.get_cluster_context(cluster)
        context = K8sVmStorageScaleOutContext(cluster_id=cluster.id, **identity)
        context.clb_id = resource.get_source_load_balancer(identity)
        context.original_replicas = storage_replicas(context, global_data["created_by"])
        context.target_replicas = global_data["target_replicas"]
        if not context.original_replicas < context.target_replicas <= MAX_STORAGE_REPLICAS:
            raise ValueError(_("目标副本数必须大于当前数量且不超过 480，避免与共享 CLB 的 8480/8481 端口冲突"))
        storage_pod_names(context, global_data["created_by"], context.original_replicas)
        context.storage_crd_id = storage_summary(context, global_data["bk_biz_id"])["id"]
        context.vm_domain = cluster.immute_domain
        context.replica_changes = context.target_replicas - context.original_replicas
        data.outputs["trans_data"] = context
        self.log_info(
            _("cluster_id={cluster_id} vmstorage {original_replicas} -> {target_replicas}，复用 CLB {clb_id}").format(
                cluster_id=context.cluster_id,
                original_replicas=context.original_replicas,
                target_replicas=context.target_replicas,
                clb_id=context.clb_id,
            )
        )
        return True


class PrepareK8sVmStorageScaleOutComponent(Component):
    name = __name__
    code = "prepare_k8s_vmstorage_scale_out"
    bound_service = PrepareK8sVmStorageScaleOutService
