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
from backend.flow.plugins.components.collections.k8s_vm.k8s_vm_select_modify_storage import (
    ModifyVmSelectConfigComponent,
    PrepareVmSelectStorageComponent,
    SyncVmStorageBindingsComponent,
    WaitVmSelectConfigComponent,
)
from backend.flow.utils.k8s_db.vm.k8s_vm_context_dataclass import K8sVmSelectStorageContext


class K8sVmSelectModifyStorageFlow(K8sVmBaseFlow):
    def deploy_vm_flow(self):
        pipeline = Builder(root_id=self.root_id, data=self.data)
        for name, component in (
            (_("检查并计算 VM 存储来源变更"), PrepareVmSelectStorageComponent),
            (_("更新 vmselect 存储节点配置"), ModifyVmSelectConfigComponent),
            (_("等待 vmselect 配置生效及实例就绪"), WaitVmSelectConfigComponent),
            (_("同步并核对 VM 存储绑定关系"), SyncVmStorageBindingsComponent),
        ):
            pipeline.add_act(act_name=name, act_component_code=component.code, kwargs={}, skippable=False)
        pipeline.run_pipeline(init_trans_data_class=K8sVmSelectStorageContext())
