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

from copy import copy
from typing import List

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component
from pipeline.core.flow.activity import Service

from backend.components import KubernetesApi
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.plugins.components.collections.k8s_vm.prepare_k8s_vmstorage_scale_out import cluster_params
from backend.flow.utils.k8s_db.vm.consts import COMPONENT_VMINSERT, RESTART_TARGETS
from backend.flow.utils.k8s_db.vm.k8s_vm_context_dataclass import K8sVmStorageScaleOutContext


class K8sVmRestartService(BaseService):
    """重启 VM 集群；指定 component_name 时仅重启该组件。"""

    def _execute(self, data, parent_data) -> bool:
        ticket = data.get_one_of_inputs("global_data")
        kwargs = data.get_one_of_inputs("kwargs")
        component = kwargs.get("component_name")
        stage = f"restart_{component}"
        context = data.get_one_of_inputs("trans_data")
        if "component_name" in kwargs or isinstance(context, K8sVmStorageScaleOutContext):
            if stage not in RESTART_TARGETS or not isinstance(context, K8sVmStorageScaleOutContext):
                raise ValueError(_("组件重启需要有效的组件名和扩容上下文"))
            if not context.expose_verified:
                raise ValueError(_("vmstorage 实例暴露尚未确认，禁止重启组件"))
            if component == COMPONENT_VMINSERT and not context.restart_vmselect_verified:
                raise ValueError(_("vmselect 重启尚未确认，禁止重启 vminsert"))
            # 重启后需重新验收标准集群，再刷新关联查询集群。不能沿用上一轮的完成标记。
            context.select_refresh_verified = False
            context.restart_vminsert_ops_request_name = None
            context.restart_vminsert_succeeded = False
            context.restart_vminsert_verified = False
            if component != COMPONENT_VMINSERT:
                context.restart_vmselect_ops_request_name = None
                context.restart_vmselect_succeeded = False
                context.restart_vmselect_verified = False
            data.outputs["trans_data"] = context
            params: dict = {**cluster_params(context, ticket["created_by"]), "restart": [{"componentName": component}]}
        else:
            detail = KubernetesApi.cluster_detail({"cluster_id": ticket["cluster_id"]}, use_admin=True)
            params = {
                "k8sClusterName": detail["k8sClusterConfig"]["clusterName"],
                "namespace": detail["namespace"],
                "clusterName": detail["clusterName"],
                "bk_username": ticket["created_by"],
            }

        params["async_to_dbm"] = False
        restart = copy(KubernetesApi.restart_cluster)
        response = restart(params, use_admin=True, retry_times=1 if component else None)
        if component:
            name = (response or {}).get("opsRequestName")
            if not isinstance(name, str) or not name.strip():
                raise ValueError(_("重启响应缺少 opsRequestName"))
            setattr(context, f"{stage}_ops_request_name", name)
            data.outputs["ops_request_name"] = name
            self.log_info(f"cluster_id={context.cluster_id} stage={stage} OpsRequest={name}")
        return True

    def inputs_format(self) -> List:
        return [
            Service.InputItem(name="kwargs", key="kwargs", type="dict", required=True),
            Service.InputItem(name="global_data", key="global_data", type="dict", required=True),
        ]


class K8sVmRestartComponent(Component):
    name = __name__
    code = "k8s_vm_restart"
    bound_service = K8sVmRestartService
