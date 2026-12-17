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

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component

from backend.components import KubernetesApi
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.plugins.components.collections.k8s_vm.prepare_k8s_vmstorage_scale_out import (
    cluster_params,
    storage_pod_names,
    storage_replicas,
)


def submit_once(service, data, context, stage, api, params):
    """提交节点不可重试；结果不确定时必须人工核对，不猜测远端是否已接收。"""
    data.outputs["trans_data"] = context
    name_field = f"{stage}_ops_request_name"
    submitted_field = f"{stage}_submitted"
    if getattr(context, name_field):
        return True
    if getattr(context, submitted_field):
        raise ValueError(_("{stage} 已提交但未取得操作标识，请人工核对，禁止重复下发").format(stage=stage))
    setattr(context, submitted_field, True)
    data.outputs["stage"] = stage
    try:
        # DataAPI 会把 retry_times 写回实例；仅对这次扩容或暴露禁用超时重发。
        response = copy(api)(params, use_admin=True, retry_times=1) or {}
        name = response.get("opsRequestName")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(_("响应缺少 opsRequestName"))
        setattr(context, name_field, name)
        data.outputs["ops_request_name"] = name
        service.log_info(
            _("cluster_id={cluster_id} stage={stage} OpsRequest={name} 已提交").format(
                cluster_id=context.cluster_id, stage=stage, name=name
            )
        )
        return True
    except Exception as error:  # pylint: disable=broad-except
        data.outputs["last_error"] = _("{stage} 提交结果不确定，请人工核对 DBS，禁止重新启动扩容流程: {error}").format(
            stage=stage, error=error
        )
        service.log_error(data.outputs["last_error"])
        return False


class K8sVmStorageScaleOutService(BaseService):
    def _execute(self, data, parent_data):
        context = data.get_one_of_inputs("trans_data")
        username = data.get_one_of_inputs("global_data")["created_by"]
        data.outputs["trans_data"] = context
        if not context.scale_out_submitted:
            if storage_replicas(context, username) != context.original_replicas:
                raise ValueError(_("vmstorage 副本基线已变化，停止扩容，请检查并发运维"))
            storage_pod_names(context, username, context.original_replicas)
        return submit_once(
            self,
            data,
            context,
            "scale_out",
            KubernetesApi.hscaling_component,
            {
                **cluster_params(context, username),
                "async_to_dbm": False,
                "horizontalScaling": [
                    {"componentName": "vmstorage", "scaleOut": {"replicaChanges": context.replica_changes}}
                ],
            },
        )


class K8sVmStorageScaleOutComponent(Component):
    name = __name__
    code = "k8s_vmstorage_scale_out"
    bound_service = K8sVmStorageScaleOutService
