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

from dataclasses import asdict

from django.utils.translation import gettext as _

from backend.flow.engine.bamboo.scene.common.builder import Builder
from backend.flow.engine.bamboo.scene.k8s_vm.k8s_vm_base_flow import K8sVmBaseFlow
from backend.flow.plugins.components.collections.k8s_vm.expose_k8s_vm_vmstorage_service import (
    ExposeK8sVmVmstorageServiceComponent,
)
from backend.flow.plugins.components.collections.k8s_vm.k8s_vmstorage_scale_up import K8sVmstorageScaleUpComponent
from backend.flow.utils.k8s_db.vm.k8s_vm_context_dataclass import K8sVmActKwargs, K8sVmApplyContext


class K8sVmstorageScaleUpFlow(K8sVmBaseFlow):
    """扩容 vmstorage 节点并暴露实例服务。"""

    def deploy_vm_flow(self):
        pipeline = Builder(root_id=self.root_id, data=self.data)
        kwargs = asdict(
            K8sVmActKwargs(bk_cloud_id=self.bk_cloud_id, set_trans_data_dataclass=K8sVmApplyContext.__name__)
        )
        pipeline.add_act(
            act_name=_("扩容 vmstorage 节点"),
            act_component_code=K8sVmstorageScaleUpComponent.code,
            kwargs=kwargs,
            skippable=False,
        )
        pipeline.add_act(
            act_name=_("暴露 vmstorage 实例服务"),
            act_component_code=ExposeK8sVmVmstorageServiceComponent.code,
            kwargs=kwargs,
        )
        pipeline.run_pipeline()
