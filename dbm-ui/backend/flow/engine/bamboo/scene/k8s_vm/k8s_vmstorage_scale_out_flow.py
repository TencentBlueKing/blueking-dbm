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

from backend.flow.engine.bamboo.scene.common.builder import Builder
from backend.flow.engine.bamboo.scene.k8s_vm.k8s_vm_base_flow import K8sVmBaseFlow
from backend.flow.plugins.components.collections.k8s_vm.expose_k8s_vm_vmstorage_service import (
    ExposeK8sVmVmstorageServiceComponent,
)
from backend.flow.plugins.components.collections.k8s_vm.k8s_vm_restart import K8sVmRestartComponent
from backend.flow.plugins.components.collections.k8s_vm.k8s_vm_sync_ticket_id import K8sVmSyncTicketIdComponent
from backend.flow.plugins.components.collections.k8s_vm.k8s_vmstorage_scale_out import K8sVmStorageScaleOutComponent
from backend.flow.plugins.components.collections.k8s_vm.prepare_k8s_vmstorage_scale_out import (
    PrepareK8sVmStorageScaleOutComponent,
)
from backend.flow.plugins.components.collections.k8s_vm.wait_k8s_vmstorage_ops import WaitK8sVmStorageOpsComponent
from backend.flow.utils.k8s_db.vm.k8s_vm_context_dataclass import K8sVmStorageScaleOutContext


class K8sVmStorageScaleOutFlow(K8sVmBaseFlow):
    def deploy_vm_flow(self):
        pipeline = Builder(root_id=self.root_id, data=self.data)
        pipeline.add_act(
            act_name=_("检查 vmstorage 扩容条件"),
            act_component_code=PrepareK8sVmStorageScaleOutComponent.code,
            kwargs={},
            skippable=False,
        )
        pipeline.add_act(
            act_name=_("提交 vmstorage 扩容"),
            act_component_code=K8sVmStorageScaleOutComponent.code,
            kwargs={},
            retryable=False,
            skippable=False,
        )
        pipeline.add_act(
            act_name=_("等待 vmstorage 扩容及实例就绪"),
            act_component_code=WaitK8sVmStorageOpsComponent.code,
            kwargs={"stage": "scale_out"},
            retryable=True,
            skippable=False,
        )
        if self.data.get("uid"):
            pipeline.add_act(
                act_name=_("同步扩容单据ID到DBS"),
                act_component_code=K8sVmSyncTicketIdComponent.code,
                kwargs={"set_trans_data_dataclass": K8sVmStorageScaleOutContext.__name__},
                retryable=True,
                skippable=False,
            )
        pipeline.add_act(
            act_name=_("重新暴露全部 vmstorage 实例"),
            act_component_code=ExposeK8sVmVmstorageServiceComponent.code,
            kwargs={},
            retryable=True,
            skippable=False,
        )
        pipeline.add_act(
            act_name=_("等待 vmstorage 实例暴露完成"),
            act_component_code=WaitK8sVmStorageOpsComponent.code,
            kwargs={"stage": "expose"},
            retryable=True,
            skippable=False,
        )
        pipeline.add_act(
            act_name=_("开始重启 vmselect 组件实例"),
            act_component_code=K8sVmRestartComponent.code,
            kwargs={"component_name": "vmselect"},
            retryable=True,
            skippable=False,
        )
        pipeline.add_act(
            act_name=_("等待 vmselect 实例重启完成"),
            act_component_code=WaitK8sVmStorageOpsComponent.code,
            kwargs={"stage": "restart_vmselect"},
            retryable=True,
            skippable=False,
        )
        pipeline.add_act(
            act_name=_("开始重启 vminsert 组件实例"),
            act_component_code=K8sVmRestartComponent.code,
            kwargs={"component_name": "vminsert"},
            retryable=True,
            skippable=False,
        )
        pipeline.add_act(
            act_name=_("等待 vminsert 实例重启完成"),
            act_component_code=WaitK8sVmStorageOpsComponent.code,
            kwargs={"stage": "restart_vminsert"},
            retryable=True,
            skippable=False,
        )
        pipeline.run_pipeline(init_trans_data_class=K8sVmStorageScaleOutContext())
