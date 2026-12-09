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

from pipeline.component_framework.component import Component
from pipeline.core.flow.activity import Service, StaticIntervalGenerator

from backend.components import KubernetesApi
from backend.exceptions import ApiRequestError, ApiResultError
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.utils.k8s_db.consts import SCHEDULE_INTERVAL_SECONDS, SCHEDULE_MAX_RETRIES
from backend.flow.utils.k8s_db.vm.k8s_vm_context_dataclass import K8sVmApplyContext


class K8sVmstorageScaleUpService(BaseService):
    """扩容 vmstorage 节点并准备服务暴露所需的上下文。"""

    __need_schedule__ = True
    interval = StaticIntervalGenerator(SCHEDULE_INTERVAL_SECONDS)

    def _execute(self, data, parent_data):
        global_data = data.get_one_of_inputs("global_data")
        params = dict(global_data["scaling_params"])
        params["async_to_dbm"] = False
        result = KubernetesApi.hscaling_component(params, use_admin=True)
        data.outputs["ops_request_name"] = result["opsRequestName"]
        data.outputs["attempt"] = 0
        data.outputs["trans_data"] = K8sVmApplyContext(
            cluster_id=global_data["cluster_id"],
            namespace=params["namespace"],
            clb_id=global_data["clb_id"],
        )
        return True

    def _schedule(self, data, parent_data, callback_data=None):
        params = data.get_one_of_inputs("global_data")["scaling_params"]
        data.outputs["attempt"] += 1
        try:
            status = (
                KubernetesApi.ops_request_status(
                    {
                        "k8sClusterName": params["k8sClusterName"],
                        "namespace": params["namespace"],
                        "opsRequestName": data.outputs["ops_request_name"],
                        "bk_username": params["bk_username"],
                    },
                    use_admin=True,
                )
                or {}
            )
        except (ApiRequestError, ApiResultError) as err:
            self.log_error(str(err))
            status = {}
        phase = status.get("phase")
        if phase == "Succeed":
            self.finish_schedule()
            return True
        if phase in ("Failed", "Cancelled", "Aborted") or data.outputs["attempt"] >= SCHEDULE_MAX_RETRIES:
            self.log_error(f"vmstorage 扩容失败或超时: {status}")
            self.finish_schedule()
            return False
        return True

    def inputs_format(self):
        return [Service.InputItem(name="global_data", key="global_data", type="dict", required=True)]


class K8sVmstorageScaleUpComponent(Component):
    name = __name__
    code = "k8s_vmstorage_scale_up"
    bound_service = K8sVmstorageScaleUpService
