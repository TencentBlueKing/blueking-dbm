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
from typing import List

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component
from pipeline.core.flow.activity import Service, StaticIntervalGenerator

import backend.flow.utils.k8s_db.vm.k8s_vm_context_dataclass as flow_context
from backend.components import KubernetesApi
from backend.exceptions import ApiResultError
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.plugins.components.collections.k8s_vm.k8s_vmstorage_scale_out import submit_once
from backend.flow.plugins.components.collections.k8s_vm.prepare_k8s_vmstorage_scale_out import (
    cluster_params,
    storage_pod_names,
    storage_replicas,
)
from backend.flow.utils.k8s_db.consts import SCHEDULE_INTERVAL_SECONDS, SCHEDULE_MAX_RETRIES

logger = logging.getLogger("flow")


class ExposeK8sVmVmstorageServiceService(BaseService):
    """
    调用dbs实例级暴露接口，为每个vmstorage实例暴露服务
    """

    __need_schedule__ = True
    interval = StaticIntervalGenerator(SCHEDULE_INTERVAL_SECONDS)

    def _execute(self, data, parent_data) -> bool:
        trans_data = data.get_one_of_inputs("trans_data")
        kwargs = data.get_one_of_inputs("kwargs")
        if trans_data is None or trans_data == "${trans_data}":
            trans_data = getattr(flow_context, kwargs["set_trans_data_dataclass"])()
        data.outputs["attempt"] = 0
        data.outputs["max_retries"] = SCHEDULE_MAX_RETRIES
        data.outputs["trans_data"] = trans_data
        if kwargs.get("single_submit"):
            kwargs["expose_context"] = trans_data
            data.inputs.kwargs = kwargs
            if not trans_data.scale_out_verified:
                raise ValueError(_("扩容及 Pod 就绪验证尚未完成，禁止暴露实例"))
            username = data.get_one_of_inputs("global_data")["created_by"]
            if not trans_data.expose_submitted:
                if storage_replicas(trans_data, username) != trans_data.target_replicas:
                    raise ValueError(_("暴露前 vmstorage 规格发生变化，请检查并发操作"))
                names = storage_pod_names(trans_data, username, trans_data.target_replicas)
                if names != trans_data.target_pod_names:
                    raise ValueError(_("暴露前 vmstorage Pod 集合发生变化"))
            return submit_once(
                self,
                data,
                trans_data,
                "expose",
                KubernetesApi.expose_instance_once,
                {
                    **cluster_params(trans_data, username),
                    "dbmClusterId": trans_data.cluster_id,
                    "enable": True,
                    "loadBalancerId": trans_data.clb_id,
                    "async_to_dbm": False,
                },
            )
        return True

    def _schedule(self, data, parent_data, callback_data=None) -> bool:
        kwargs = data.get_one_of_inputs("kwargs")
        if kwargs.get("single_submit"):
            trans_data = kwargs["expose_context"]
            data.outputs["trans_data"] = trans_data
            self.finish_schedule()
            return bool(trans_data.expose_ops_request_name)
        trans_data = data.outputs["trans_data"]
        global_data = data.get_one_of_inputs("global_data")
        attempt = data.outputs["attempt"] + 1
        data.outputs["attempt"] = attempt
        max_retries = data.outputs["max_retries"]
        clb_id = trans_data.clb_id

        params = {
            "dbmClusterId": trans_data.cluster_id,
            "k8sClusterName": global_data["k8s_cluster_name"],
            "namespace": trans_data.namespace,
            "clusterName": global_data["cluster_name"],
            "enable": True,
            "loadBalancerId": clb_id,
            "bk_username": global_data["created_by"],
        }

        try:
            resp = KubernetesApi.expose_instance(params)
        except ApiResultError as e:
            resp = None
            data.outputs["last_error"] = str(e)

        if resp:
            self.finish_schedule()
            return True

        if attempt >= max_retries:
            error_msg = data.outputs.get("last_error", "")
            self.log_error(f"vmstorage instance expose {clb_id} failed after {max_retries} attempts. {error_msg}")
            self.finish_schedule()
            return False

        self.log_info(
            f"vmstorage instance expose {clb_id} not ready yet, attempt {attempt}/{max_retries}. "
            f"Next check in {SCHEDULE_INTERVAL_SECONDS}s..."
        )
        return True

    def inputs_format(self) -> List:
        return [
            Service.InputItem(name="kwargs", key="kwargs", type="dict", required=True),
            Service.InputItem(name="global_data", key="global_data", type="dict", required=True),
        ]


class ExposeK8sVmVmstorageServiceComponent(Component):
    name = __name__
    code = "expose_k8s_vm_vmstorage_service"
    bound_service = ExposeK8sVmVmstorageServiceService
