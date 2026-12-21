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

import logging.config
from typing import List, Optional

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component
from pipeline.core.flow.activity import Service

import backend.flow.utils.k8s_db.vm.k8s_vm_context_dataclass as flow_context
from backend.components import KubernetesApi
from backend.db_meta.enums import ClusterType
from backend.db_services.kubernetes.victoriametrics.storage import resolve_storage_sources
from backend.exceptions import ApiRequestError, ApiResultError
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.utils.k8s_db.vm.consts import (
    COMPONENT_VMINSERT,
    COMPONENT_VMSELECT,
    COMPONENT_VMSTORAGE,
    HA_TOPO_NAME,
    NAMESPACE_PREFIX,
    QUERY_TOPO_NAME,
    STORAGE_ADDON_TYPE,
    VM_DEFAULT_EXTRA_ARGS,
)

logger = logging.getLogger("flow")


def build_extra_args(component_name: str, user_env: Optional[dict]) -> dict:
    """
    构造组件的 EXTRA_ARGS：组件默认参数 + 用户自定义参数（用户值优先）
    user_env 兼容两种格式：{"EXTRA_ARGS": {...}} 或扁平的 {参数名: 值}
    """
    extra_args = dict(VM_DEFAULT_EXTRA_ARGS.get(component_name, {}))
    user_env = user_env or {}
    nested = user_env.get("EXTRA_ARGS")
    extra_args.update(nested if isinstance(nested, dict) else user_env)
    return extra_args


class CreateK8sVmClusterService(BaseService):
    """
    调用dbs创建接口创建vm集群
    """

    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs")
        global_data = data.get_one_of_inputs("global_data")
        trans_data = data.get_one_of_inputs("trans_data")
        if trans_data is None or trans_data == "${trans_data}":
            trans_data = getattr(flow_context, kwargs["set_trans_data_dataclass"])()

        namespace = f"{NAMESPACE_PREFIX}-{global_data['db_app_abbr']}-{global_data['bk_biz_id']}"

        component_items = global_data["component_list"]
        component_names = [item.get("component_name") for item in component_items]
        is_query_cluster = global_data["cluster_type"] == ClusterType.K8sVictoriametricsSelect.value
        expected_component_names = (
            {COMPONENT_VMSELECT} if is_query_cluster else {COMPONENT_VMINSERT, COMPONENT_VMSELECT, COMPONENT_VMSTORAGE}
        )
        if len(component_names) != len(expected_component_names) or set(component_names) != expected_component_names:
            self.log_error(
                _("VictoriaMetrics集群类型[{}]的组件列表必须且只能包含[{}]，当前为[{}]").format(
                    global_data["cluster_type"], "、".join(sorted(expected_component_names)), component_names
                )
            )
            return False

        for item in component_items:
            component_name = item["component_name"]
            if component_name == COMPONENT_VMSTORAGE and not item.get("storage"):
                self.log_error(_("vmstorage组件必须配置持久化存储"))
                return False
            if component_name != COMPONENT_VMSTORAGE and item.get("storage"):
                self.log_error(_("vminsert和vmselect组件不能配置持久化存储"))
                return False

        # 审批期间存储入口状态和副本数可能变化，部署时按来源集群 ID 重新校验并解析当前地址。
        storage_nodes = ""
        if is_query_cluster and "storage_cluster_ids" in global_data:
            trans_data.storage_sources = resolve_storage_sources(
                global_data["bk_biz_id"], global_data["storage_cluster_ids"], global_data["k8s_cluster_name"]
            )
            nodes = (node for source in trans_data.storage_sources for node in source["storage_nodes"])
            storage_nodes = ",".join(dict.fromkeys(nodes))
        component_list = []
        for item in component_items:
            component = {
                "componentName": item["component_name"],
                "version": item.get("version") or global_data.get("db_version", ""),
                "replicas": item["replicas"],
                "request": {
                    "cpu": item["request_cpu"],
                    "memory": item["request_memory"],
                },
                "limit": {
                    "cpu": item.get("limit_cpu", item["request_cpu"]),
                    "memory": item.get("limit_memory", item["request_memory"]),
                },
            }

            # 默认 EXTRA_ARGS + 用户自定义参数（用户值优先），统一为嵌套的 EXTRA_ARGS 格式
            component["env"] = {"EXTRA_ARGS": build_extra_args(item["component_name"], item.get("env"))}

            if item.get("storage"):
                component["volumeClaimTemplates"] = {
                    "accessModes": ["ReadWriteOnce"],
                    "storage": item["storage"],
                    "storageClassName": "cbs",
                    "volumeMode": "Filesystem",
                }

            # vmselect 的 storageNode 接收逗号分隔的地址，按提单顺序合并各来源节点，覆盖旧表单的手填值。
            if item["component_name"] == COMPONENT_VMSELECT and storage_nodes:
                component["env"]["EXTRA_ARGS"]["storageNode"] = storage_nodes
                # DBS 查询拓扑的创建接口仍兼容顶层 storageNode，双写保证旧版 DBS
                # 也能接收到按来源集群解析出的地址。
                component["storageNode"] = storage_nodes
            component_list.append(component)

        params = {
            "k8sClusterName": global_data["k8s_cluster_name"],
            "namespace": namespace,
            "clusterName": global_data["cluster_name"],
            "clusterAlias": global_data["cluster_alias"],
            "storageAddonType": STORAGE_ADDON_TYPE,
            "storageAddonVersion": global_data["major_version"],
            "addonClusterVersion": global_data["major_version"],
            "topoName": QUERY_TOPO_NAME if is_query_cluster else HA_TOPO_NAME,
            "terminationPolicy": "DoNotTerminate",
            "bkBizId": global_data["bk_biz_id"],
            "bkBizName": global_data["bk_biz_name"],
            "bkAppAbbr": global_data["db_app_abbr"],
            "componentList": component_list,
            "async_to_dbm": False,
            "bk_username": global_data["created_by"],
            "observeConfig": {
                "bkLogConfig": {"enabled": False},
                "svcMonitor": {"enabled": True, "interval": "60s", "labels": {}},
            },
        }
        try:
            KubernetesApi.create_cluster(params)
        except (ApiRequestError, ApiResultError) as err:
            self.log_error(_("部署VictoriaMetrics集群[{}]失败: {}").format(global_data["cluster_name"], err))
            return False
        trans_data.namespace = namespace
        data.outputs["trans_data"] = trans_data
        return True

    def inputs_format(self) -> List:
        return [
            Service.InputItem(name="kwargs", key="kwargs", type="dict", required=True),
            Service.InputItem(name="global_data", key="global_data", type="dict", required=True),
        ]


class CreateK8sVmClusterComponent(Component):
    name = __name__
    code = "create_k8s_vm_cluster"
    bound_service = CreateK8sVmClusterService
