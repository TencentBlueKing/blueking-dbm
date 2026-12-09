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
from unittest import TestCase
from unittest.mock import patch

from django.test import override_settings
from rest_framework.exceptions import PermissionDenied

from backend.flow.engine.bamboo.scene.k8s_vm import k8s_vmstorage_scale_out_flow as flow
from backend.flow.engine.controller import k8s_vm as controller
from backend.flow.views import k8s_vmstorage_scale_out as view
from backend.ticket.constants import TicketType


def payload(**extra):
    return {"bk_biz_id": 2, "cluster_id": 3, "target_replicas": 5, "created_by": "admin", **extra}


class TestK8sVmStorageScaleOutEntry(TestCase):
    def test_required_fields(self):
        for key in payload():
            with self.subTest(key=key):
                params = payload()
                del params[key]
                self.assertFalse(view.K8sVmStorageScaleOutSerializer(data=params).is_valid())

    def test_replica_and_identity_limits(self):
        for params in (
            payload(target_replicas=0),
            payload(target_replicas=481),
            payload(target_replicas=1.5),
            payload(cluster_id=-1),
            payload(bk_biz_id=0),
            payload(created_by=""),
            payload(created_by="a" * 21),
        ):
            with self.subTest(params=params):
                self.assertFalse(view.K8sVmStorageScaleOutSerializer(data=params).is_valid())
        self.assertTrue(view.K8sVmStorageScaleOutSerializer(data=payload(target_replicas=480)).is_valid())

    def test_uid_is_optional_and_must_be_positive_integer(self):
        serializer = view.K8sVmStorageScaleOutSerializer(data=payload())
        self.assertTrue(serializer.is_valid())
        self.assertNotIn("uid", serializer.validated_data)
        for uid in (0, -1, None, "root-id", 1.5):
            with self.subTest(uid=uid):
                serializer = view.K8sVmStorageScaleOutSerializer(data=payload(uid=uid))
                self.assertFalse(serializer.is_valid())
        serializer = view.K8sVmStorageScaleOutSerializer(data=payload(uid="99"))
        self.assertTrue(serializer.is_valid())
        self.assertEqual(serializer.validated_data["uid"], 99)

    def test_only_whitelisted_fields_reach_controller(self):
        request = SimpleNamespace(
            data=payload(
                cluster_name="other",
                namespace="other",
                loadBalancerId="other",
                uid=99,
                ticket_type="other",
                componentName="vminsert",
                horizontalScaling=[{"componentName": "vmselect"}],
            )
        )
        with patch.object(view, "generate_root_id", return_value="root"), patch.object(view, "K8sVmController") as api:
            response = view.ScaleOutK8sVmStorageSceneApiView().post(request)
        self.assertEqual(response.data, {"root_id": "root"})
        api.assert_called_once_with(
            root_id="root",
            ticket_data={**payload(uid=99), "ticket_type": TicketType.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT.value},
        )
        api.return_value.vmstorage_scale_out_scene.assert_called_once_with()

    def test_permission_boundary(self):
        entry = view.ScaleOutK8sVmStorageSceneApiView()
        entry.request = SimpleNamespace(user=SimpleNamespace(is_superuser=False))
        with override_settings(DEBUG=False), self.assertRaises(PermissionDenied):
            entry.get_permissions()
        with override_settings(DEBUG=True):
            self.assertEqual(entry.get_permissions(), [])
        entry.request.user.is_superuser = True
        with override_settings(DEBUG=False):
            self.assertEqual(entry.get_permissions(), [])

    def test_controller_dispatch(self):
        with patch.object(controller, "K8sVmStorageScaleOutFlow") as factory:
            controller.K8sVmController(root_id="root", ticket_data=payload()).vmstorage_scale_out_scene()
        factory.assert_called_once_with(root_id="root", data=payload())
        factory.return_value.deploy_vm_flow.assert_called_once_with()


class TestK8sVmStorageScaleOutDag(TestCase):
    def test_order_and_retry_policy_without_ticket(self):
        with patch.object(flow, "Builder") as builder:
            flow.K8sVmStorageScaleOutFlow(
                root_id="root",
                data={**payload(), "ticket_type": TicketType.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT.value},
            ).deploy_vm_flow()
        acts = [call.kwargs for call in builder.return_value.add_act.call_args_list]
        self.assertEqual(
            [act["act_component_code"] for act in acts],
            [
                "prepare_k8s_vmstorage_scale_out",
                "k8s_vmstorage_scale_out",
                "wait_k8s_vmstorage_ops",
                "expose_k8s_vm_vmstorage_service",
                "wait_k8s_vmstorage_ops",
            ],
        )
        self.assertTrue(all(act["skippable"] is False for act in acts))
        self.assertEqual([act.get("retryable", True) for act in acts], [True, False, True, False, True])
        self.assertEqual(acts[2]["kwargs"], {"stage": "scale_out"})
        self.assertEqual(acts[3]["kwargs"], {"single_submit": True})
        self.assertEqual(acts[4]["kwargs"], {"stage": "expose"})
        context = builder.return_value.run_pipeline.call_args.kwargs["init_trans_data_class"]
        self.assertIsInstance(context, flow.K8sVmStorageScaleOutContext)
        self.assertNotIn("uid", builder.call_args.kwargs["data"])

    def test_ticket_sync_runs_after_expansion_before_exposure(self):
        with patch.object(flow, "Builder") as builder:
            flow.K8sVmStorageScaleOutFlow(
                root_id="root",
                data={**payload(uid=99), "ticket_type": TicketType.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT.value},
            ).deploy_vm_flow()
        acts = [call.kwargs for call in builder.return_value.add_act.call_args_list]
        self.assertEqual(
            [act["act_component_code"] for act in acts],
            [
                "prepare_k8s_vmstorage_scale_out",
                "k8s_vmstorage_scale_out",
                "wait_k8s_vmstorage_ops",
                "k8s_vm_sync_ticket_id",
                "expose_k8s_vm_vmstorage_service",
                "wait_k8s_vmstorage_ops",
            ],
        )
        self.assertEqual(builder.call_args.kwargs["data"]["uid"], 99)
        self.assertFalse(acts[3]["skippable"])
        self.assertTrue(acts[3].get("retryable", True))
        self.assertEqual(acts[3]["kwargs"], {"set_trans_data_dataclass": "K8sVmStorageScaleOutContext"})
        self.assertFalse(acts[1]["retryable"])
        self.assertFalse(acts[4]["retryable"])
