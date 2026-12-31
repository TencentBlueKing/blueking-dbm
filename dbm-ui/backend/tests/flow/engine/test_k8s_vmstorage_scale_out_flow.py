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
    def setUp(self):
        mock_storage = patch.object(flow, "storage")
        self.storage = mock_storage.start()
        self.addCleanup(mock_storage.stop)
        self.storage.get_storage_summaries.return_value = {3: {"id": 300}}
        self.storage.list_bound_select_versions.return_value = {}

    def test_order_and_retry_policy_without_ticket(self):
        with patch.object(flow, "Builder") as builder:
            flow.K8sVmStorageScaleOutFlow(
                root_id="root",
                data={**payload(), "ticket_type": TicketType.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT.value},
            ).deploy_vm_flow()
        acts = [call.kwargs for call in builder.return_value.add_act.call_args_list]
        self.assertEqual(
            [(act["act_component_code"], act["kwargs"], act.get("retryable", True)) for act in acts],
            [
                ("prepare_k8s_vmstorage_scale_out", {}, True),
                ("k8s_vmstorage_scale_out", {}, False),
                ("wait_k8s_vmstorage_ops", {"stage": "scale_out"}, True),
                ("expose_k8s_vm_vmstorage_service", {}, True),
                ("wait_k8s_vmstorage_ops", {"stage": "expose"}, True),
                ("k8s_vm_restart", {"component_name": "vmselect"}, True),
                ("wait_k8s_vmstorage_ops", {"stage": "restart_vmselect"}, True),
                ("k8s_vm_restart", {"component_name": "vminsert"}, True),
                ("wait_k8s_vmstorage_ops", {"stage": "restart_vminsert"}, True),
                ("refresh_bound_vmselect_storage", {"snapshot": []}, True),
            ],
        )
        for act in acts:
            self.assertFalse(act["skippable"], act["act_name"])
        context = builder.return_value.run_pipeline.call_args.kwargs["init_trans_data_class"]
        self.assertIsInstance(context, flow.K8sVmStorageScaleOutContext)
        self.assertNotIn("uid", builder.call_args.kwargs["data"])
        builder.return_value.add_parallel_sub_pipeline.assert_not_called()

    def test_snapshot_failure_defers_lookup_to_final_node(self):
        self.storage.list_bound_select_versions.side_effect = TimeoutError()
        with patch.object(flow, "Builder") as builder, self.assertLogs("flow", level="ERROR"):
            flow.K8sVmStorageScaleOutFlow("root", payload()).deploy_vm_flow()
        pipeline = builder.return_value
        pipeline.add_parallel_sub_pipeline.assert_not_called()
        last = pipeline.add_act.call_args.kwargs
        self.assertEqual(last["act_component_code"], "refresh_bound_vmselect_storage")
        self.assertEqual(last["kwargs"], {"snapshot": None})
        pipeline.run_pipeline.assert_called_once()

    def test_batched_subprocesses_follow_standard_cluster_acceptance(self):
        for count in (1, 2, 6):
            with self.subTest(count=count):
                versions = {100 + i: 200 + i for i in reversed(range(count))}
                self.storage.list_bound_select_versions.return_value = versions
                with patch.object(flow, "Builder") as builder, patch.object(flow, "SubBuilder") as sub:
                    flow.K8sVmStorageScaleOutFlow("root", payload()).deploy_vm_flow()
                pipeline = builder.return_value
                batches = pipeline.add_parallel_sub_pipeline.call_args_list
                self.assertEqual([len(call.args[0]) for call in batches], [count] if count <= 5 else [5, 1])
                calls = pipeline.method_calls
                self.assertEqual(calls[8].kwargs["kwargs"], {"stage": "restart_vminsert"})
                self.assertEqual([call[0] for call in calls[9:-2]], ["add_parallel_sub_pipeline"] * len(batches))
                self.assertEqual(calls[-2].kwargs["act_component_code"], "refresh_bound_vmselect_storage")
                self.assertEqual(calls[-2].kwargs["kwargs"]["snapshot"], [[100 + i, 200 + i] for i in range(count)])
                self.assertEqual(sub.call_count, count)
                self.assertEqual(sub.return_value.build_sub_process.call_count, count)
                acts = [call.kwargs for call in sub.return_value.add_act.call_args_list]
                self.assertEqual(len(acts), count * 2)
                for i in range(count):
                    update, wait = acts[2 * i], acts[2 * i + 1]
                    self.assertEqual(update["act_component_code"], "update_bound_vmselect_storage")
                    self.assertEqual(update["kwargs"], {"select_crd_id": 100 + i, "binding_id": 200 + i})
                    self.assertEqual(wait["act_component_code"], "wait_bound_vmselect_storage")
                    for act in (update, wait):
                        self.assertTrue(act["retryable"])
                        self.assertFalse(act["skippable"])
        self.storage.get_bound_select_cluster.assert_not_called()
        self.storage.get_bound_select_clusters.assert_not_called()

    @patch("backend.flow.engine.bamboo.scene.common.builder.api.run_pipeline")
    @patch("backend.flow.engine.bamboo.scene.common.builder.FlowTree.objects.create")
    @patch("backend.flow.engine.bamboo.scene.common.builder.FlowNode.objects.create")
    def test_build_real_bamboo_tree(self, create_node, create_tree, run):
        self.storage.list_bound_select_versions.return_value = {101: 201, 102: 202}
        params = payload(ticket_type=TicketType.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT.value)
        flow.K8sVmStorageScaleOutFlow("root", params).deploy_vm_flow()
        tree = run.call_args.kwargs["pipeline"]
        branches = [act for act in tree["activities"].values() if act["type"] == "SubProcess"]
        self.assertEqual(len(branches), 2)
        for branch in branches:
            activities = branch["pipeline"]["activities"].values()
            self.assertCountEqual(
                [act["component"]["code"] for act in activities],
                ["update_bound_vmselect_storage", "wait_bound_vmselect_storage"],
            )
            self.assertTrue(all(not act["skippable"] and act["retryable"] for act in activities))

    def test_ticket_sync_runs_after_expansion_before_exposure(self):
        with patch.object(flow, "Builder") as builder:
            flow.K8sVmStorageScaleOutFlow(
                root_id="root",
                data={**payload(uid=99), "ticket_type": TicketType.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT.value},
            ).deploy_vm_flow()
        acts = [call.kwargs for call in builder.return_value.add_act.call_args_list]
        self.assertEqual(acts[2]["kwargs"], {"stage": "scale_out"})
        self.assertEqual(acts[3]["act_component_code"], "k8s_vm_sync_ticket_id")
        self.assertEqual(acts[3]["kwargs"], {"set_trans_data_dataclass": "K8sVmStorageScaleOutContext"})
        self.assertFalse(acts[3]["skippable"])
        self.assertTrue(acts[3]["retryable"])
        self.assertEqual(acts[4]["act_component_code"], "expose_k8s_vm_vmstorage_service")
