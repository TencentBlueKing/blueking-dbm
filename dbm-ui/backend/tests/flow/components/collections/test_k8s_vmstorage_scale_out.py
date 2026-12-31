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
import copy
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, PropertyMock, call, create_autospec, patch

import requests
import yaml

from backend.components.kubernetes.client import KubernetesApi
from backend.flow.plugins.components.collections.k8s_vm import expose_k8s_vm_vmstorage_service as expose
from backend.flow.plugins.components.collections.k8s_vm import k8s_vm_restart as restart
from backend.flow.plugins.components.collections.k8s_vm import k8s_vm_sync_ticket_id as sync_ticket
from backend.flow.plugins.components.collections.k8s_vm import k8s_vmstorage_scale_out as scale
from backend.flow.plugins.components.collections.k8s_vm import prepare_k8s_vmstorage_scale_out as prepare
from backend.flow.plugins.components.collections.k8s_vm import wait_k8s_vmstorage_ops as wait
from backend.flow.utils.k8s_db.vm.k8s_vm_context_dataclass import K8sVmApplyContext, K8sVmStorageScaleOutContext


class FakeData:
    def __init__(self, context, **kwargs):
        self.inputs = SimpleNamespace(
            trans_data=context,
            kwargs=kwargs,
            global_data={"created_by": "admin", "bk_biz_id": 2, "cluster_id": 3, "target_replicas": 5},
        )
        self.outputs = {}

    def get_one_of_inputs(self, key):
        return getattr(self.inputs, key, None)

    def get_one_of_outputs(self, key):
        return self.outputs.get(key)


def context(**extra):
    return K8sVmStorageScaleOutContext(
        **{
            "cluster_id": 3,
            "k8s_cluster_name": "k8s",
            "cluster_name": "vm",
            "namespace": "ns",
            "clb_id": "lb-1",
            "original_replicas": 3,
            "target_replicas": 5,
            "replica_changes": 2,
            **extra,
        }
    )


def service(cls):
    instance = cls()
    for method in ("log_info", "log_error", "log_warning", "finish_schedule"):
        setattr(instance, method, MagicMock())
    return instance


def pod_names(count=5):
    return [f"vm-vmstorage-{ordinal}" for ordinal in range(count)]


def cluster_detail(replicas=3, phase="Running"):
    return {
        "spec": {"componentList": [{"componentName": "vmstorage", "replicas": replicas}]},
        "status": {"phase": phase},
    }


def operation(stage="scale_out", phase="Succeed"):
    spec = {"clusterName": "vm", "type": "HorizontalScaling"}
    if stage == "scale_out":
        spec["horizontalScaling"] = [{"componentName": "vmstorage", "scaleOut": {"replicaChanges": 2}}]
    else:
        spec["type"] = "Expose"
        spec["expose"] = [
            {
                "componentName": "vmstorage",
                "switch": "Enable",
                "services": [
                    {
                        "name": f"clb-storage-{ordinal}",
                        "serviceType": "LoadBalancer",
                        "annotations": {"service.kubernetes.io/tke-existed-lbid": "lb-1"},
                        "podSelector": {
                            "app.kubernetes.io/instance": "vm",
                            "app.kubernetes.io/managed-by": "kubeblocks",
                            "apps.kubeblocks.io/component-name": "vmstorage",
                            "apps.kubeblocks.io/pod-name": name,
                        },
                        "ports": [{"port": 8000 + ordinal, "targetPort": 8401, "protocol": "TCP"}],
                    }
                    for ordinal, name in enumerate(pod_names())
                ],
            }
        ]
    return {
        "metadata": {"opsRequestName": f"ops-{stage}", "namespace": "ns"},
        "spec": spec,
        "status": {"phase": phase},
    }


def start_wait(stage="scale_out", **extra):
    ctx = context(
        scale_out_ops_request_name="ops-scale_out",
        expose_ops_request_name="ops-expose",
        target_pod_names=pod_names(),
        target_ordinals=list(range(5)),
        **extra,
    )
    data = FakeData(ctx, stage=stage)
    node = service(wait.WaitK8sVmStorageOpsService)
    with patch.object(wait.WaitK8sVmStorageOpsService, "runtime_attrs", new_callable=PropertyMock, return_value={}):
        node._execute(data, None)
    return node, data


class TestPrepareVmScaleOut(TestCase):
    @patch.object(prepare, "storage")
    def test_prepare_freezes_storage_identity_without_querying_bindings(self, storage):
        data = FakeData(None)
        with patch.object(prepare, "VictoriaMetricsClusterListRetrieveResource") as resource, patch.object(
            prepare, "KubernetesApi"
        ) as api:
            storage.get_storage_summaries.return_value = {
                3: {"id": 300, "clusterName": "vm", "k8sClusterName": "k8s", "namespace": "ns"}
            }
            resource.get_cluster.return_value = SimpleNamespace(id=3, immute_domain="vm.example.com")
            resource.get_cluster_context.return_value = {
                "cluster_name": "vm",
                "k8s_cluster_name": "k8s",
                "namespace": "ns",
            }
            resource.get_source_load_balancer.return_value = "lb-1"
            api.cluster_describe.return_value = cluster_detail()
            api.component_pods.return_value = {"count": 3, "result": [{"podName": n} for n in pod_names(3)]}
            self.assertTrue(service(prepare.PrepareK8sVmStorageScaleOutService)._execute(data, None))
            resource.get_cluster.assert_called_once_with(2, 3)
            storage.get_storage_summaries.assert_called_once_with(2, [3])
            storage.get_bound_select_clusters.assert_not_called()
        ctx = data.outputs["trans_data"]
        self.assertEqual(ctx.storage_crd_id, 300)
        self.assertEqual(ctx.bound_select_clusters, [])
        self.assertEqual((ctx.original_replicas, ctx.target_replicas, ctx.replica_changes), (3, 5, 2))
        self.assertEqual(ctx.clb_id, "lb-1")

    def test_cluster_and_clb_errors_stop_preparation(self):
        for method in ("get_cluster", "get_cluster_context", "get_source_load_balancer"):
            with self.subTest(method=method), patch.object(
                prepare, "VictoriaMetricsClusterListRetrieveResource"
            ) as resource, patch.object(prepare, "KubernetesApi") as api:
                getattr(resource, method).side_effect = ValueError("invalid cluster or CLB")
                with self.assertRaises(ValueError):
                    service(prepare.PrepareK8sVmStorageScaleOutService)._execute(FakeData(None), None)
                api.hscaling_component.assert_not_called()

    def test_reject_non_expansion_and_port_conflict(self):
        for target in (0, 2, 3, 481, 65536):
            with self.subTest(target=target), patch.object(
                prepare, "VictoriaMetricsClusterListRetrieveResource"
            ) as resource, patch.object(prepare, "storage_replicas", return_value=3):
                resource.get_cluster.return_value = SimpleNamespace(id=3)
                resource.get_cluster_context.return_value = {}
                data = FakeData(None)
                data.inputs.global_data["target_replicas"] = target
                with self.assertRaises(ValueError):
                    service(prepare.PrepareK8sVmStorageScaleOutService)._execute(data, None)

    def test_reject_unstable_or_missing_storage(self):
        for detail in (
            cluster_detail(phase="Stopped"),
            cluster_detail(phase="Updating"),
            {},
            cluster_detail(replicas=0),
        ):
            with self.subTest(detail=detail), patch.object(prepare, "KubernetesApi") as api:
                api.cluster_describe.return_value = detail
                with self.assertRaises(ValueError):
                    prepare.storage_replicas(context(), "admin")

    def test_other_vm_components_cannot_replace_vmstorage(self):
        for component in ("vminsert", "vmselect"):
            detail = cluster_detail()
            detail["spec"]["componentList"][0]["componentName"] = component
            with self.subTest(component=component), patch.object(prepare, "KubernetesApi") as api:
                api.cluster_describe.return_value = detail
                with self.assertRaisesRegex(ValueError, "vmstorage"):
                    prepare.storage_replicas(context(), "admin")

    def test_pagination_collects_all_pods(self):
        names = pod_names(105)
        with patch.object(prepare, "KubernetesApi") as api:
            api.component_pods.side_effect = [
                {"count": 105, "result": [{"podName": n} for n in names[:100]]},
                {"count": 105, "result": [{"podName": n} for n in names[100:]]},
            ]
            self.assertEqual(prepare.storage_pod_names(context(), "admin", 105), names)
        self.assertEqual([call.args[0]["page"] for call in api.component_pods.call_args_list], [1, 2])

    def test_incomplete_duplicate_or_foreign_pods_rejected(self):
        for response in (
            {"count": 4, "result": []},
            {"count": 5, "result": []},
            {"count": 5, "result": [{"podName": "vm-vmstorage-0"}] * 5},
            {"count": 5, "result": [{"podName": "other-vmstorage-0"}] * 5},
        ):
            with self.subTest(response=response), patch.object(prepare, "KubernetesApi") as api:
                api.component_pods.return_value = response
                with self.assertRaises(ValueError):
                    prepare.storage_pod_names(context(), "admin", 5)


class TestVmSyncTicketId(TestCase):
    def test_request_type_mapping_preserves_existing_scenes(self):
        ticket_type = sync_ticket.TicketType
        cases = {
            ticket_type.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT: "HorizontalScaling",
            ticket_type.K8S_VICTORIAMETRICS_CLUSTER_APPLY: "CreateCluster",
            ticket_type.K8S_VICTORIAMETRICS_SELECT_APPLY: "CreateCluster",
            ticket_type.K8S_VICTORIAMETRICS_ENABLE: "StartCluster",
            ticket_type.K8S_VICTORIAMETRICS_DISABLE: "StopCluster",
            ticket_type.K8S_VICTORIAMETRICS_DELETE: "DeleteCluster",
            ticket_type.K8S_VICTORIAMETRICS_DESTROY: "DeleteCluster",
            ticket_type.K8S_VICTORIAMETRICS_RESTART: "RestartCluster",
        }
        for kind, expected in cases.items():
            with self.subTest(kind=kind):
                self.assertEqual(sync_ticket.K8sVmSyncTicketIdService.get_request_type(kind), expected)

    def test_sync_expansion_ticket_and_preserve_context(self):
        ctx = context(scale_out_verified=True, target_pod_names=pod_names())
        data = FakeData(ctx)
        data.inputs.global_data.update(
            uid=99, ticket_type=sync_ticket.TicketType.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT.value
        )
        with patch.object(sync_ticket, "KubernetesApi") as api:
            api.cluster_detail.return_value = {
                "k8sClusterConfig": {"clusterName": "k8s"},
                "namespace": "ns",
                "clusterName": "vm",
            }
            self.assertTrue(service(sync_ticket.K8sVmSyncTicketIdService)._execute(data, None))
        api.update_log_ticket_id.assert_called_once_with(
            {
                "k8sClusterName": "k8s",
                "namespace": "ns",
                "clusterName": "vm",
                "ticketId": 99,
                "requestType": "HorizontalScaling",
                "async_to_dbm": False,
                "bk_username": "admin",
            },
            use_admin=True,
        )
        self.assertIs(data.outputs["trans_data"], ctx)
        self.assertTrue(data.outputs["trans_data"].scale_out_verified)

    def test_sync_failure_preserves_scale_out_result(self):
        for failed_api in ("cluster_detail", "update_log_ticket_id"):
            with self.subTest(failed_api=failed_api), patch.object(sync_ticket, "KubernetesApi") as api:
                ctx = context(scale_out_verified=True, scale_out_ops_request_name="ops-scale_out")
                data = FakeData(ctx)
                data.inputs.global_data.update(
                    uid=99, ticket_type=sync_ticket.TicketType.K8S_VICTORIAMETRICS_VMSTORAGE_SCALE_OUT.value
                )
                api.cluster_detail.return_value = {
                    "k8sClusterConfig": {"clusterName": "k8s"},
                    "namespace": "ns",
                    "clusterName": "vm",
                }
                getattr(api, failed_api).side_effect = sync_ticket.ApiResultError("DBS error")
                self.assertFalse(service(sync_ticket.K8sVmSyncTicketIdService)._execute(data, None))
                self.assertIs(data.outputs["trans_data"], ctx)
                api.hscaling_component.assert_not_called()
                api.expose_instance.assert_not_called()
                if failed_api == "cluster_detail":
                    api.update_log_ticket_id.assert_not_called()


class TestVmSubmissions(TestCase):
    def test_scale_three_to_five_is_one_increment_of_two(self):
        data = FakeData(context())
        node = service(scale.K8sVmStorageScaleOutService)
        with patch.object(scale, "storage_replicas", return_value=3), patch.object(
            scale, "storage_pod_names", return_value=pod_names(3)
        ), patch.object(scale, "KubernetesApi") as api:
            api.hscaling_component = create_autospec(KubernetesApi.hscaling_component.__call__)
            api.hscaling_component.return_value = {"opsRequestName": "ops-scale_out"}
            self.assertTrue(node._execute(data, None))
            self.assertTrue(node._execute(data, None))
        api.hscaling_component.assert_called_once()
        params = api.hscaling_component.call_args.args[0]
        self.assertEqual(
            params["horizontalScaling"], [{"componentName": "vmstorage", "scaleOut": {"replicaChanges": 2}}]
        )
        self.assertFalse(params["async_to_dbm"])
        self.assertEqual(data.outputs["trans_data"].scale_out_ops_request_name, "ops-scale_out")

    def test_changed_baseline_does_not_submit(self):
        with patch.object(scale, "storage_replicas", return_value=4), patch.object(scale, "KubernetesApi") as api:
            with self.assertRaises(ValueError):
                service(scale.K8sVmStorageScaleOutService)._execute(FakeData(context()), None)
            api.hscaling_component.assert_not_called()

    def test_uncertain_submission_cannot_be_repeated(self):
        for response in (None, {}, {"unexpected": "name"}, TimeoutError("accepted but response lost")):
            with self.subTest(response=response):
                api = create_autospec(KubernetesApi.hscaling_component.__call__)
                if isinstance(response, Exception):
                    api.side_effect = response
                else:
                    api.return_value = response
                ctx = context()
                data = FakeData(ctx)
                node = service(scale.K8sVmStorageScaleOutService)
                self.assertFalse(scale.submit_once(node, data, ctx, "scale_out", api, {}))
                with self.assertRaises(ValueError):
                    scale.submit_once(node, data, ctx, "scale_out", api, {})
                api.assert_called_once()
                self.assertIn("人工核对", data.outputs["last_error"])

    def test_expose_requires_verified_scale_out(self):
        with patch.object(expose, "KubernetesApi") as api, self.assertRaises(ValueError):
            service(expose.ExposeK8sVmVmstorageServiceService)._schedule(FakeData(context()), None)
        api.expose_instance.assert_not_called()

    def test_expose_can_resubmit_and_survives_fresh_schedule_outputs(self):
        ctx = context(scale_out_verified=True, target_pod_names=pod_names())
        data = FakeData(ctx)
        node = service(expose.ExposeK8sVmVmstorageServiceService)
        with patch.object(expose, "storage_replicas", return_value=5), patch.object(
            expose, "storage_pod_names", return_value=pod_names()
        ), patch.object(expose, "KubernetesApi") as api:
            api.expose_instance = create_autospec(KubernetesApi.expose_instance.__call__)
            api.expose_instance.side_effect = [{"opsRequestName": "ops-first"}, {"opsRequestName": "ops-next"}]
            self.assertTrue(node._execute(data, None))
            api.expose_instance.assert_not_called()
            data.outputs = {}
            self.assertTrue(node._schedule(data, None))
            ctx.expose_succeeded = True
            ctx.expose_verified = True
            self.assertTrue(node._schedule(data, None))
        params = {
            **prepare.cluster_params(ctx, "admin"),
            "dbmClusterId": ctx.cluster_id,
            "enable": True,
            "loadBalancerId": ctx.clb_id,
            "async_to_dbm": False,
        }
        self.assertEqual(api.expose_instance.call_args_list, [call(params, use_admin=True)] * 2)
        self.assertEqual(data.outputs["trans_data"].expose_ops_request_name, "ops-next")
        self.assertEqual(data.outputs["ops_request_name"], "ops-next")
        self.assertFalse(ctx.expose_succeeded)
        self.assertFalse(ctx.expose_verified)

    def test_expose_uncertain_submission_can_be_retried(self):
        for response in (None, {}, {"opsRequestName": " "}, expose.ApiResultError(), TimeoutError("response lost")):
            with self.subTest(response=response), patch.object(
                expose, "storage_replicas", return_value=5
            ), patch.object(expose, "storage_pod_names", return_value=pod_names()), patch.object(
                expose, "KubernetesApi"
            ) as api:
                ctx = context(scale_out_verified=True, target_pod_names=pod_names())
                data = FakeData(ctx)
                node = service(expose.ExposeK8sVmVmstorageServiceService)
                api.expose_instance.side_effect = [response, {"opsRequestName": "ops-expose"}]
                self.assertTrue(node._execute(data, None))
                error_type = type(response) if isinstance(response, Exception) else ValueError
                with self.assertRaises(error_type):
                    node._schedule(data, None)
                self.assertTrue(ctx.expose_submitted)
                self.assertIsNone(ctx.expose_ops_request_name)
                self.assertFalse(ctx.expose_verified)
                node.finish_schedule.assert_not_called()
                self.assertTrue(node._execute(data, None))
                self.assertTrue(node._schedule(data, None))
                self.assertEqual(api.expose_instance.call_count, 2)
                self.assertEqual(data.outputs["trans_data"].expose_ops_request_name, "ops-expose")
                node.finish_schedule.assert_called_once()

    def test_creation_component_keeps_original_mode(self):
        ctx = K8sVmApplyContext(cluster_id=3, namespace="ns", clb_id="lb-1")
        data = FakeData(ctx)
        data.inputs.global_data.update(k8s_cluster_name="k8s", cluster_name="vm")
        node = service(expose.ExposeK8sVmVmstorageServiceService)
        with patch.object(expose, "KubernetesApi") as api:
            api.expose_instance.return_value = {"opsRequestName": "created"}
            self.assertTrue(node._execute(data, None))
            self.assertTrue(node._schedule(data, None))
        api.expose_instance.assert_called_once()

    def test_cluster_restart_omits_component_list(self):
        with patch.object(restart, "KubernetesApi") as api:
            api.cluster_detail.return_value = {
                "k8sClusterConfig": {"clusterName": "k8s"},
                "namespace": "ns",
                "clusterName": "vm",
            }
            api.restart_cluster = create_autospec(KubernetesApi.restart_cluster.__call__)
            self.assertTrue(service(restart.K8sVmRestartService)._execute(FakeData(None), None))
            api.restart_cluster.assert_called_once_with(
                {**prepare.cluster_params(context(), "admin"), "async_to_dbm": False}, use_admin=True, retry_times=None
            )

    def test_restart_targets_one_component_after_previous_stage(self):
        ctx = context()
        node = service(restart.K8sVmRestartService)
        for component in ("vmselect", "vminsert"):
            stage = f"restart_{component}"
            data = FakeData(ctx, component_name=component)
            with self.subTest(component=component), patch.object(restart, "KubernetesApi") as api:
                with self.assertRaises(ValueError):
                    node._execute(data, None)
                api.restart_cluster.assert_not_called()
                if component == "vmselect":
                    ctx.expose_verified = True
                else:
                    ctx.restart_vmselect_verified = True
                    self.assertFalse(ctx.select_refresh_verified)
                api.restart_cluster = create_autospec(KubernetesApi.restart_cluster.__call__)
                api.restart_cluster.side_effect = [{"opsRequestName": "ops-first"}, {"opsRequestName": "ops-next"}]
                self.assertTrue(node._execute(data, None))
                setattr(ctx, f"{stage}_verified", True)
                setattr(ctx, f"{stage}_succeeded", True)
                ctx.restart_vminsert_succeeded = True
                ctx.restart_vminsert_verified = True
                ctx.select_refresh_verified = True
                ctx.restart_vminsert_ops_request_name = "ops-old"
                self.assertTrue(node._execute(data, None))
                self.assertFalse(ctx.select_refresh_verified)
                self.assertFalse(ctx.restart_vminsert_succeeded)
                self.assertFalse(ctx.restart_vminsert_verified)
                if component == "vmselect":
                    self.assertIsNone(ctx.restart_vminsert_ops_request_name)
                else:
                    self.assertTrue(ctx.restart_vmselect_verified)
                params = {
                    **prepare.cluster_params(ctx, "admin"),
                    "async_to_dbm": False,
                    "restart": [{"componentName": component}],
                }
                self.assertEqual(api.restart_cluster.call_args_list, [call(params, use_admin=True, retry_times=1)] * 2)
                self.assertEqual(getattr(ctx, f"{stage}_ops_request_name"), "ops-next")
                self.assertFalse(getattr(ctx, f"{stage}_verified"))
                self.assertFalse(getattr(ctx, f"{stage}_succeeded"))

    def test_scale_out_timeout_does_not_resend(self):
        api = KubernetesApi.hscaling_component
        retries = api.max_retry_times
        ctx = context()
        node = service(scale.K8sVmStorageScaleOutService)
        with patch.object(api, "_send_request", side_effect=requests.exceptions.Timeout) as send:
            self.assertFalse(scale.submit_once(node, FakeData(ctx), ctx, "scale_out", api, {}))
        send.assert_called_once()
        self.assertEqual(api.max_retry_times, retries)


class TestVmStandardClusterWait(TestCase):
    def setUp(self):
        self.api = MagicMock()
        for module in (wait, prepare):
            mock_api = patch.object(module, "KubernetesApi", self.api)
            mock_api.start()
            self.addCleanup(mock_api.stop)
        self.replicas = {"vmstorage": 5, "vmselect": 2, "vminsert": 1}
        self.api.cluster_describe.side_effect = self.describe
        self.api.component_pods.side_effect = self.list_pods
        self.api.generate_data_api.return_value.side_effect = self.pod_detail
        self.api.ops_request_describe.return_value = {
            "metadata": {"opsRequestName": "ops-insert", "namespace": "ns"},
            "spec": {"clusterName": "vm", "type": "Restart", "restart": [{"componentName": "vminsert"}]},
            "status": {"phase": "Succeed"},
        }
        self.node, self.data = start_wait(
            stage="restart_vminsert", restart_vmselect_verified=True, restart_vminsert_ops_request_name="ops-insert"
        )
        self.assertTrue(self.node._schedule(self.data, None))
        self.api.cluster_describe.assert_not_called()
        self.assertTrue(self.data.outputs["trans_data"].restart_vminsert_succeeded)
        self.assertFalse(self.data.outputs["trans_data"].restart_vminsert_verified)

    def describe(self, *args, **kwargs):
        components = [{"componentName": name, "replicas": count} for name, count in self.replicas.items()]
        return {"spec": {"componentList": components}, "status": {"phase": "Running"}}

    def list_pods(self, params, use_admin):
        component = params["componentName"]
        count = self.replicas[component]
        start = (params["page"] - 1) * params["limit"]
        rows = [{"podName": f"vm-{component}-{i}"} for i in range(start, min(count, start + params["limit"]))]
        return {"count": count, "result": rows}

    @staticmethod
    def pod_detail(params, use_admin):
        name = params["podName"]
        pod = {
            "kind": "Pod",
            "metadata": {
                "name": name,
                "namespace": "ns",
                "labels": {
                    "app.kubernetes.io/instance": "vm",
                    "apps.kubeblocks.io/component-name": name.split("-")[1],
                },
            },
            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
        }
        return {"manifest": yaml.safe_dump(pod)}

    def test_wait_for_running_then_check_every_pod_including_later_pages(self):
        self.replicas["vmselect"] = 101
        self.api.cluster_describe.side_effect = [TimeoutError(), cluster_detail(phase="Updating"), self.describe()]
        for _ in range(2):
            self.assertTrue(self.node._schedule(self.data, None))
            self.assertFalse(self.data.outputs["trans_data"].restart_vminsert_verified)
            self.node.finish_schedule.assert_not_called()
            self.api.component_pods.assert_not_called()
        self.assertTrue(self.node._schedule(self.data, None))
        self.assertTrue(self.data.outputs["trans_data"].restart_vminsert_verified)
        self.node.finish_schedule.assert_called_once()
        expected = [f"vm-{name}-{i}" for name, count in self.replicas.items() for i in range(count)]
        actual = [c.args[0]["podName"] for c in self.api.generate_data_api.return_value.call_args_list]
        self.assertCountEqual(actual, expected)
        self.api.ops_request_describe.assert_called_once()
        self.api.ops_request_status.assert_not_called()
        self.api.restart_cluster.assert_not_called()

    def test_retry_reuses_success_checkpoint_but_rechecks_cluster(self):
        self.assertTrue(self.node._schedule(self.data, None))
        self.assertTrue(self.data.outputs["trans_data"].restart_vminsert_verified)
        self.api.cluster_describe.side_effect = [cluster_detail(phase="Updating"), self.describe()]
        self.node.finish_schedule.reset_mock()
        with patch.object(
            wait.WaitK8sVmStorageOpsService, "runtime_attrs", new_callable=PropertyMock, return_value={}
        ):
            self.assertTrue(self.node._execute(self.data, None))
        self.assertTrue(self.node._schedule(self.data, None))
        self.assertFalse(self.data.outputs["trans_data"].restart_vminsert_verified)
        self.node.finish_schedule.assert_not_called()
        self.assertTrue(self.node._schedule(self.data, None))
        self.assertTrue(self.data.outputs["trans_data"].restart_vminsert_verified)
        self.api.ops_request_describe.assert_called_once()
        self.api.ops_request_status.assert_not_called()
        self.api.restart_cluster.assert_not_called()

    def test_terminal_cluster_phase_or_bad_replicas_stop_validation(self):
        invalid = [(phase, cluster_detail(phase=phase)) for phase in ("Failed", "Abnormal", "Stopped")]
        for component, count in (("vmstorage", 4), ("vmselect", 0), ("vminsert", None)):
            with patch.dict(self.replicas, {component: count}):
                invalid.append((component, self.describe()))
        invalid.append(("vmselect", cluster_detail(replicas=5)))
        for reason, detail in invalid:
            with self.subTest(reason=reason):
                self.api.cluster_describe.side_effect = [detail]
                self.assertFalse(self.node._schedule(self.data, None))
                self.assertIn(reason, self.data.outputs["vm_ops_state"]["last_error"])
                self.assertFalse(self.data.outputs["trans_data"].restart_vminsert_verified)
                self.api.component_pods.assert_not_called()

    def test_incomplete_duplicate_and_foreign_pod_lists_never_pass(self):
        for names in (("vm-vmselect-0",), ("vm-vmselect-0",) * 2, ("vm-vmselect-0", "other-vmselect-1")):
            with self.subTest(names=names):
                invalid = {"count": 2, "result": [{"podName": name} for name in names]}
                storage = {"count": 5, "result": [{"podName": name} for name in pod_names()]}
                self.api.component_pods.side_effect = [storage, storage, invalid]
                self.assertTrue(self.node._schedule(self.data, None))
                self.assertFalse(self.data.outputs["trans_data"].restart_vminsert_verified)
                self.node.finish_schedule.assert_not_called()

    def test_not_ready_or_unreadable_pods_require_a_new_full_round(self):
        with patch.object(wait, "pod_is_ready") as ready:
            for index, result in ((7, False), (5, TimeoutError()), (0, False)):
                ready.side_effect = [True] * index + [result] + [True] * (7 - index)
                self.assertTrue(self.node._schedule(self.data, None))
                self.assertFalse(self.data.outputs["trans_data"].restart_vminsert_verified)
                self.node.finish_schedule.assert_not_called()
        self.data.inputs.kwargs["vm_ops_state"]["deadline"] = 0
        self.assertFalse(self.node._schedule(self.data, None))
        self.assertFalse(self.data.outputs["trans_data"].restart_vminsert_verified)
        self.api.restart_cluster.assert_not_called()

    def test_wrong_component_label_rejected_even_if_pod_ready(self):
        def wrong_label(params, use_admin):
            detail = self.pod_detail(params, use_admin)
            detail["manifest"] = detail["manifest"].replace("component-name: vminsert", "component-name: vmselect")
            return detail

        self.api.generate_data_api.return_value.side_effect = wrong_label
        self.assertFalse(self.node._schedule(self.data, None))
        self.assertIn("vm-vminsert-0", self.data.outputs["vm_ops_state"]["last_error"])
        self.assertFalse(self.data.outputs["trans_data"].restart_vminsert_verified)


class TestVmWait(TestCase):
    def test_restart_only_accepts_success_for_the_requested_component(self):
        for target in ("vmselect", "vminsert"):
            node, data = start_wait(stage="restart_vmselect", restart_vmselect_ops_request_name="ops-select")
            with self.subTest(target=target), patch.object(wait, "KubernetesApi") as api:
                data.inputs.kwargs["vm_ops_state"]["ops_request_name"] = "ops-previous"
                data.inputs.kwargs["vm_ops_state"]["operation_verified"] = True
                self.assertTrue(node._execute(data, None))
                api.ops_request_describe.return_value = {
                    "metadata": {"opsRequestName": "ops-select", "namespace": "ns"},
                    "spec": {"clusterName": "vm", "type": "Restart", "restart": [{"componentName": target}]},
                    "status": {"phase": "Succeed"},
                }
                if target == "vmselect":
                    self.assertTrue(node._schedule(data, None))
                    self.assertTrue(node._schedule(data, None))
                else:
                    self.assertFalse(node._schedule(data, None))
                self.assertEqual(data.outputs["trans_data"].restart_vmselect_verified, target == "vmselect")
                node.finish_schedule.assert_called_once()

    def test_success_checkpoint_is_saved_before_pod_validation(self):
        node, data = start_wait()
        with patch.object(wait, "KubernetesApi") as api, patch.object(node, "_verify_pods", return_value=True) as pods:
            api.ops_request_describe.return_value = operation()
            self.assertTrue(node._schedule(data, None))
            pods.assert_not_called()
            self.assertTrue(data.inputs.kwargs["vm_ops_state"]["context"].scale_out_succeeded)
            data.outputs = {}
            self.assertTrue(node._schedule(data, None))
            api.ops_request_status.assert_not_called()
        self.assertTrue(data.outputs["trans_data"].scale_out_verified)
        node.finish_schedule.assert_called_once()

    def test_failed_cancelled_and_aborted_never_validate_pods(self):
        for phase in ("Failed", "Cancelled", "Aborted"):
            node, data = start_wait()
            with self.subTest(phase=phase), patch.object(wait, "KubernetesApi") as api, patch.object(
                node, "_verify_pods"
            ) as pods:
                api.ops_request_describe.return_value = operation(phase=phase)
                self.assertFalse(node._schedule(data, None))
                pods.assert_not_called()
                self.assertFalse(data.outputs["trans_data"].scale_out_verified)

    def test_unknown_empty_or_running_phase_cannot_succeed(self):
        for phase in (None, "", "Running", "Succeeded", "Pending"):
            node, data = start_wait()
            with self.subTest(phase=phase), patch.object(wait, "KubernetesApi") as api:
                api.ops_request_describe.return_value = operation(phase=phase)
                self.assertTrue(node._schedule(data, None))
            self.assertFalse(data.outputs["trans_data"].scale_out_succeeded)
            node.finish_schedule.assert_not_called()

    def test_status_is_used_after_identity_verification(self):
        node, data = start_wait()
        with patch.object(wait, "KubernetesApi") as api:
            api.ops_request_describe.return_value = operation(phase="Running")
            api.ops_request_status.return_value = {"phase": "Succeed"}
            node._schedule(data, None)
            data.outputs = {}
            node._schedule(data, None)
        api.ops_request_describe.assert_called_once()
        api.ops_request_status.assert_called_once()
        self.assertTrue(data.outputs["trans_data"].scale_out_succeeded)

    def test_timeout_and_gone_operation_are_not_success(self):
        node, data = start_wait()
        with patch.object(wait, "KubernetesApi") as api:
            api.ops_request_describe.side_effect = ValueError("not found")
            self.assertTrue(node._schedule(data, None))
            self.assertFalse(data.outputs["trans_data"].scale_out_succeeded)
            data.inputs.kwargs["vm_ops_state"]["deadline"] = 0
            self.assertFalse(node._schedule(data, None))
        self.assertFalse(data.outputs["trans_data"].scale_out_verified)

    def test_retry_restores_success_evidence_without_requerying_deleted_ops(self):
        node, data = start_wait()
        saved = copy.deepcopy(data.outputs["vm_ops_state"])
        saved["context"].scale_out_succeeded = True
        saved["operation_verified"] = True
        with patch.object(
            wait.WaitK8sVmStorageOpsService,
            "runtime_attrs",
            new_callable=PropertyMock,
            return_value={"root_pipeline_id": "root", "id": "node"},
        ), patch.object(wait, "BambooEngine") as engine, patch.object(wait, "KubernetesApi") as api, patch.object(
            node, "_verify_pods", return_value=True
        ):
            engine.return_value.get_node_output_data.return_value = SimpleNamespace(
                result=True, data={"vm_ops_state": saved}
            )
            self.assertTrue(node._execute(data, None))
            self.assertTrue(node._schedule(data, None))
        api.ops_request_describe.assert_not_called()
        api.ops_request_status.assert_not_called()
        self.assertTrue(data.outputs["trans_data"].scale_out_verified)

    def test_expose_completion_requires_full_coverage(self):
        node, data = start_wait(stage="expose")
        with patch.object(wait, "KubernetesApi") as api:
            api.ops_request_describe.return_value = operation(stage="expose")
            self.assertTrue(node._schedule(data, None))
            self.assertTrue(node._schedule(data, None))
        self.assertTrue(data.outputs["trans_data"].expose_verified)
        self.assertIn("CLB listeners not probed", data.outputs["completion_criterion"])
        api.expose_instance.assert_not_called()
        api.hscaling_component.assert_not_called()

    def test_reject_wrong_identity_delta_expose_coverage_and_clb(self):
        ctx = context(
            scale_out_ops_request_name="ops-scale_out",
            expose_ops_request_name="ops-expose",
            target_pod_names=pod_names(),
            target_ordinals=list(range(5)),
        )
        invalid = []
        for component in ("vminsert", "vmselect"):
            detail = operation()
            detail["spec"]["horizontalScaling"][0]["componentName"] = component
            invalid.append(("scale_out", detail))
        detail = operation()
        detail["spec"]["clusterName"] = "other"
        invalid.append(("scale_out", detail))
        detail = operation()
        detail["spec"]["horizontalScaling"][0]["scaleOut"]["replicaChanges"] = 3
        invalid.append(("scale_out", detail))
        for field, value in (
            ("switch", "Disable"),
            ("services", []),
        ):
            detail = operation(stage="expose")
            detail["spec"]["expose"][0][field] = value
            invalid.append(("expose", detail))
        for field, value in (
            ("annotations", {"service.kubernetes.io/tke-existed-lbid": "other"}),
            ("name", "clb-storage-999"),
            ("ports", [{"port": 8480, "targetPort": 8401, "protocol": "TCP"}]),
            ("podSelector", {"apps.kubeblocks.io/pod-name": "other"}),
        ):
            detail = operation(stage="expose")
            detail["spec"]["expose"][0]["services"][0][field] = value
            invalid.append(("expose", detail))
        for stage, detail in invalid:
            with self.subTest(stage=stage, detail=detail), self.assertRaises(wait.InvalidVmOperation):
                wait.validate_operation(detail, ctx, stage)

    def test_ready_results_are_not_accumulated_across_rounds(self):
        node, data = start_wait()
        state = data.inputs.kwargs["vm_ops_state"]
        with patch.object(wait, "storage_replicas", return_value=5), patch.object(
            wait, "storage_pod_names", return_value=pod_names()
        ), patch.object(wait, "pod_is_ready") as ready:
            ready.side_effect = [True, True, True, True, False]
            self.assertFalse(node._verify_pods(state, "admin"))
            ready.side_effect = [False, True, True, True, True]
            self.assertFalse(node._verify_pods(state, "admin"))
            self.assertEqual(ready.call_count, 10)
            ready.side_effect = None
            ready.return_value = True
            self.assertTrue(node._verify_pods(state, "admin"))
        self.assertEqual(state["context"].target_ordinals, list(range(5)))

    def test_large_ready_scan_checks_every_pod_with_bounded_batches(self):
        node, data = start_wait()
        state = data.inputs.kwargs["vm_ops_state"]
        state["context"].target_replicas = 105
        with patch.object(wait, "storage_replicas", return_value=105), patch.object(
            wait, "storage_pod_names", return_value=pod_names(105)
        ), patch.object(wait, "pod_is_ready", return_value=True) as ready:
            self.assertTrue(node._verify_pods(state, "admin"))
        self.assertEqual(ready.call_count, 105)

    def test_ready_scan_enforces_deadline(self):
        node, data = start_wait()
        state = data.inputs.kwargs["vm_ops_state"]
        state["deadline"] = time.time() - 1
        with patch.object(wait, "storage_replicas", return_value=5), patch.object(
            wait, "storage_pod_names", return_value=pod_names()
        ), self.assertRaises(wait.InvalidVmOperation):
            node._verify_pods(state, "admin")

    def test_manifest_ready_deleted_and_identity_checks(self):
        manifest = {
            "kind": "Pod",
            "metadata": {
                "name": "vm-vmstorage-0",
                "namespace": "ns",
                "labels": {"app.kubernetes.io/instance": "vm", "apps.kubeblocks.io/component-name": "vmstorage"},
            },
            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
        }
        with patch.object(wait, "KubernetesApi") as api:
            query = api.generate_data_api.return_value
            query.return_value = {"manifest": yaml.safe_dump(manifest)}
            self.assertTrue(wait.pod_is_ready(context(), "admin", "vm-vmstorage-0"))
            manifest["status"]["conditions"] = []
            query.return_value = {"manifest": yaml.safe_dump(manifest)}
            self.assertFalse(wait.pod_is_ready(context(), "admin", "vm-vmstorage-0"))
            manifest["status"]["conditions"] = [{"type": "Ready", "status": "True"}]
            manifest["metadata"]["deletionTimestamp"] = "now"
            query.return_value = {"manifest": yaml.safe_dump(manifest)}
            self.assertFalse(wait.pod_is_ready(context(), "admin", "vm-vmstorage-0"))
            manifest["metadata"]["labels"]["app.kubernetes.io/instance"] = "other"
            query.return_value = {"manifest": yaml.safe_dump(manifest)}
            with self.assertRaises(wait.InvalidVmOperation):
                wait.pod_is_ready(context(), "admin", "vm-vmstorage-0")
