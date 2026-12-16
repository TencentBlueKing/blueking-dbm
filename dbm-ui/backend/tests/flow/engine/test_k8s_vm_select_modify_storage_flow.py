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

from types import SimpleNamespace
from unittest.mock import patch

from backend.flow.engine.bamboo.scene.k8s_vm import k8s_vm_select_modify_storage_flow as scene
from backend.flow.engine.controller.k8s_vm import K8sVmController
from backend.ticket.builders import FlowParamBuilder


def test_controller_uses_flat_ticket_details():
    ticket = SimpleNamespace(
        id=12,
        bk_biz_id=10,
        creator="operator",
        ticket_type="K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE",
        details={"cluster_id": 2001, "storage_cluster_ids": [102, 103]},
    )
    builder = FlowParamBuilder(ticket)
    builder.controller = K8sVmController.vm_select_modify_storage_scene
    params = builder.get_params()
    assert params["controller_info"] == {
        "module": "backend.flow.engine.controller.k8s_vm",
        "class_name": "K8sVmController",
        "func_name": "vm_select_modify_storage_scene",
    }
    with patch.object(scene, "Builder") as pipeline:
        K8sVmController(root_id="root", ticket_data=params["ticket_data"]).vm_select_modify_storage_scene()
    pipeline.assert_called_once_with(
        root_id="root",
        data={
            **ticket.details,
            "uid": 12,
            "bk_biz_id": 10,
            "created_by": "operator",
            "ticket_type": ticket.ticket_type,
        },
    )
    acts = [call.kwargs for call in pipeline.return_value.add_act.call_args_list]
    assert [act["act_component_code"] for act in acts] == [
        "prepare_vmselect_storage",
        "modify_vmselect_config",
        "wait_vmselect_config",
        "sync_vm_storage_bindings",
    ]
    assert all(not act["skippable"] for act in acts)
    pipeline.return_value.run_pipeline.assert_called_once_with(init_trans_data_class=scene.K8sVmSelectStorageContext())
