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
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.components import KubernetesApi
from backend.flow.plugins.components.collections.k8s_vm import refresh_bound_vmselect_storage as refresh
from backend.flow.utils.k8s_db.vm import vmselect_config
from backend.tests.flow.components.collections.test_k8s_vmstorage_scale_out import FakeData, context, service

DOMAIN = "vm.example.com"
MANUAL = "manual:8401,other.example.com:8000"
ARGS = {"loggerFormat": "json", "search.maxSeries": "500"}


def local(index):
    return f"vm-vmstorage-{index}.vm-vmstorage-headless.ns.svc.cluster.local:8401"


def target(key, bcs):
    return {
        "cluster_id": key,
        "select_crd_id": 100 + key,
        "binding_id": 200 + key,
        "cluster_name": f"select-{key}",
        "k8s_cluster_name": bcs,
        "namespace": "query-ns",
    }


@pytest.fixture
def vm(monkeypatch):
    targets = [target(1, "k8s"), target(2, "remote")]
    versions = {101: 201, 102: 202}
    live = {
        1: {**ARGS, "storageNode": f"{local(0)},{MANUAL},{local(2)}"},
        2: {**ARGS, "storageNode": f"{DOMAIN}:8000,{MANUAL}"},
    }
    summary = {
        "id": 300,
        "clusterName": "vm",
        "k8sClusterName": "k8s",
        "namespace": "ns",
        "vmstorageReplicas": 5,
        "storageEntryEnabled": True,
    }
    redis = Mock()
    markers = {}
    redis.lock.side_effect = lambda *a, **kw: nullcontext()
    redis.get.side_effect = markers.get
    redis.set.side_effect = lambda key, value, **kw: markers.setdefault(key, value)
    redis.delete.side_effect = markers.pop
    read = Mock(side_effect=lambda q, user: live[q.cluster_id].copy())
    ready = Mock(return_value=True)
    patch = Mock()
    for module in (vmselect_config, refresh):
        monkeypatch.setattr(module, "RedisConn", redis)
        monkeypatch.setattr(module, "get_config", read)
        monkeypatch.setattr(module, "vmselect_ready", ready)
    monkeypatch.setattr(vmselect_config.Cluster, "handle_exclusive_operations", Mock())
    monkeypatch.setattr(vmselect_config, "patch_config", patch)
    resource = refresh.VictoriaMetricsClusterListRetrieveResource
    monkeypatch.setattr(resource, "get_cluster", Mock(return_value=SimpleNamespace(name="vm", immute_domain=DOMAIN)))
    metadata = refresh.storage
    monkeypatch.setattr(metadata, "get_storage_summaries", Mock(return_value={3: summary}))

    def resolve(biz, select_id, binding_id):
        row = next(t for t in targets if t["select_crd_id"] == select_id)
        return {**row, "binding_id": binding_id}

    monkeypatch.setattr(metadata, "get_bound_select_cluster", Mock(side_effect=resolve))
    monkeypatch.setattr(metadata, "list_bound_select_versions", Mock(return_value=versions))

    def detail(biz, key):
        row = next(t for t in targets if t["cluster_id"] == key)
        return {
            "id": row["select_crd_id"],
            "clusterName": row["cluster_name"],
            "namespace": row["namespace"],
            "k8sClusterConfig": {"clusterName": row["k8s_cluster_name"]},
        }

    monkeypatch.setattr(metadata, "get_query_cluster_detail", detail)
    monkeypatch.setattr(KubernetesApi, "create_vm_cluster_binding", Mock())
    monkeypatch.setattr(KubernetesApi, "unbind_vm_cluster", Mock())
    ctx = context(
        vm_domain=DOMAIN,
        storage_crd_id=300,
        expose_verified=True,
        restart_vmselect_verified=True,
        restart_vminsert_verified=True,
    )
    node = service(refresh.RefreshBoundVmSelectService)
    node._runtime_attrs = {"root_pipeline_id": "root"}
    data = FakeData(ctx)
    yield SimpleNamespace(
        node=node,
        ctx=ctx,
        data=data,
        start=lambda: node._execute(data, None),
        tick=lambda: node._schedule(data, None),
        live=live,
        targets=targets,
        versions=versions,
        markers=markers,
        summary=summary,
        patch=patch,
        ready=ready,
    )
    KubernetesApi.create_vm_cluster_binding.assert_not_called()
    KubernetesApi.unbind_vm_cluster.assert_not_called()


def start_node(cls, ctx, **kwargs):
    node = service(cls)
    node._runtime_attrs = {"root_pipeline_id": "root"}
    data = FakeData(ctx, **kwargs)
    assert node._execute(data, None)
    return node, data


@pytest.mark.parametrize(
    "field", ["storage_crd_id", "expose_verified", "restart_vmselect_verified", "restart_vminsert_verified"]
)
def test_refresh_requires_storage_identity_and_completed_stages(vm, field):
    setattr(vm.ctx, field, None)
    with pytest.raises(ValueError):
        vm.start()
    with pytest.raises(ValueError):
        start_node(refresh.UpdateBoundVmSelectService, vm.ctx, select_crd_id=101, binding_id=201)
    refresh.storage.list_bound_select_versions.assert_not_called()
    vm.patch.assert_not_called()


def test_refresh_checks_current_bindings_and_pod_readiness_before_patch(vm):
    assert vm.start()
    vm.ready.return_value = False
    with pytest.raises(ValueError, match="实例状态已变化"):
        vm.tick()
    refresh.storage.get_bound_select_cluster.assert_called_once_with(2, 101, 201)
    vm.patch.assert_not_called()
    assert not vm.ctx.select_refresh_verified


def test_no_bindings_needs_no_rollout(vm):
    vm.targets.clear()
    vm.versions.clear()
    vm.summary["storageEntryEnabled"] = False
    assert vm.start() and vm.tick()
    assert vm.ctx.select_refresh_verified
    vm.patch.assert_not_called()
    vm.ready.assert_not_called()


def test_mixed_access_modes_preserve_others_and_repair_previous_gaps(vm):
    assert vm.start() and vm.tick()
    assert not vm.ctx.select_refresh_verified
    first, second = [call.args[0] for call in vm.patch.call_args_list]
    assert first.target_config == {
        **ARGS,
        "storageNode": f"{local(0)},{MANUAL},{local(2)},{local(1)},{local(3)},{local(4)}",
    }
    expected = ",".join([f"{DOMAIN}:8000", MANUAL] + [f"{DOMAIN}:{8000 + i}" for i in range(1, 5)])
    assert second.target_config == {**ARGS, "storageNode": expected}
    vm.live[1] = first.target_config
    vm.live[2] = second.target_config
    vm.ready.side_effect = [True, False, True]
    assert vm.tick()
    assert not vm.ctx.select_refresh_verified
    assert vm.markers == {"vmselect:patch:2": "root"}
    assert vm.tick() and vm.ctx.select_refresh_verified
    assert not vm.markers
    vm.ready.side_effect = None
    assert vm.start() and vm.tick()
    assert vm.patch.call_count == 2


def test_wait_for_summary_and_cross_bcs_entry(vm):
    vm.summary.update(vmstorageReplicas=3, storageEntryEnabled=False)
    assert vm.start() and vm.tick()
    vm.patch.assert_not_called()
    vm.summary["vmstorageReplicas"] = 5
    assert vm.tick()
    assert [call.args[0].cluster_id for call in vm.patch.call_args_list] == [1]
    assert not vm.ctx.select_refresh_verified
    vm.summary["storageEntryEnabled"] = True
    assert vm.tick()
    assert vm.patch.call_count == 2
    vm.data.inputs.kwargs["deadline"] = 0
    with pytest.raises(ValueError, match="超时"):
        vm.tick()


def test_uncertain_patch_and_retry_only_read_back(vm):
    vm.patch.side_effect = TimeoutError("timeout")
    assert vm.start() and vm.tick()
    vm.live[1] = vm.patch.call_args_list[0].args[0].target_config
    assert vm.tick()
    assert vm.start() and vm.tick()
    assert vm.patch.call_count == 2
    vm.live[2] = vm.patch.call_args_list[1].args[0].target_config
    assert vm.tick() and vm.ctx.select_refresh_verified
    assert not vm.markers


def test_retry_rechecks_live_state_after_partial_success(vm, monkeypatch):
    monkeypatch.setattr(refresh, "REFRESH_BATCH_SIZE", 1)
    vm.patch.side_effect = lambda q, user: vm.live.update({q.cluster_id: q.target_config})
    assert vm.start() and vm.tick()
    assert vm.patch.call_count == 1 and not vm.ctx.select_refresh_verified
    vm.markers["vmselect:patch:2"] = "other"
    with pytest.raises(ValueError, match="其他单据"):
        vm.tick()
    vm.markers.clear()
    assert vm.start() and vm.tick() and vm.tick()
    assert [c.args[0].cluster_id for c in vm.patch.call_args_list] == [1, 2]
    assert vm.ctx.select_refresh_verified


def test_branch_isolated_wait_retry_only_reads_back(vm):
    update, data = start_node(refresh.UpdateBoundVmSelectService, vm.ctx, select_crd_id=101, binding_id=201)
    vm.markers["vmselect:patch:2"] = "other"
    vm.patch.side_effect = TimeoutError()
    assert update._schedule(data, None)
    update.finish_schedule.assert_called_once()
    refresh.storage.get_bound_select_cluster.assert_called_once_with(2, 101, 201)
    plan = data.outputs["trans_data"]
    assert plan.query.cluster_id == 1 and not vm.ctx.bound_select_clusters
    wait, status = start_node(refresh.WaitBoundVmSelectService, plan)
    assert wait._schedule(status, None)
    wait.finish_schedule.assert_not_called()
    status.inputs.kwargs["deadline"] = 0
    with pytest.raises(ValueError, match="超时"):
        wait._schedule(status, None)
    vm.live[1] = plan.query.target_config
    vm.ready.return_value = False
    wait, status = start_node(refresh.WaitBoundVmSelectService, plan)
    assert wait._schedule(status, None)
    wait.finish_schedule.assert_not_called()
    vm.ready.return_value = True
    assert wait._schedule(status, None)
    wait.finish_schedule.assert_called_once()
    vm.patch.assert_called_once()
    assert vm.markers == {"vmselect:patch:2": "other"}
    assert not vm.ctx.select_refresh_verified


@pytest.mark.parametrize("rebound", [False, True])
def test_branch_skips_removed_or_replaced_binding(vm, rebound):
    del vm.versions[101]
    if rebound:
        vm.versions[101] = 301
    update, data = start_node(refresh.UpdateBoundVmSelectService, vm.ctx, select_crd_id=101, binding_id=201)
    assert update._schedule(data, None)
    wait, status = start_node(refresh.WaitBoundVmSelectService, data.outputs["trans_data"])
    assert wait._schedule(status, None)
    wait.finish_schedule.assert_called_once()
    refresh.storage.get_bound_select_cluster.assert_not_called()
    vm.patch.assert_not_called()
    vm.data.inputs.kwargs["snapshot"] = [[101, 201], [102, 202]]
    vm.patch.side_effect = lambda q, user: vm.live.update({q.cluster_id: q.target_config})
    assert vm.start() and vm.tick() and vm.ctx.select_refresh_verified
    if rebound:
        refresh.storage.get_bound_select_cluster.assert_called_once_with(2, 101, 301)
        vm.patch.assert_called_once()
    else:
        vm.patch.assert_not_called()


def test_branch_rechecks_binding_inside_lock(vm):
    refresh.storage.list_bound_select_versions.side_effect = [{101: 201}, {101: 301}]
    update, data = start_node(refresh.UpdateBoundVmSelectService, vm.ctx, select_crd_id=101, binding_id=201)
    assert update._schedule(data, None)
    update.finish_schedule.assert_called_once()
    assert data.outputs["trans_data"].query is None
    vm.patch.assert_not_called()


def test_compensate_new_binding_during_rollout(vm):
    vm.data.inputs.kwargs["snapshot"] = [[101, 201]]
    assert vm.start() and vm.tick()
    vm.live[2] = vm.patch.call_args.args[0].target_config
    vm.targets.append(target(3, "remote"))
    vm.live[3] = {"storageNode": MANUAL}
    vm.versions[103] = 203
    assert vm.tick() and not vm.ctx.select_refresh_verified
    assert vm.tick()
    assert [call.args[0].cluster_id for call in vm.patch.call_args_list] == [2, 3]
    vm.live[3] = vm.patch.call_args.args[0].target_config
    assert vm.tick() and vm.ctx.select_refresh_verified


def test_compensation_discards_unbound_plan_while_other_targets_are_pending(vm):
    assert vm.start() and vm.tick()
    del vm.versions[101]
    vm.live[2] = vm.patch.call_args.args[0].target_config
    assert vm.tick() and vm.ctx.select_refresh_verified
    assert vm.ctx.bound_select_clusters == [{"select_crd_id": 102, "binding_id": 202}]


def test_reject_unexpected_config_or_source(vm):
    assert vm.start()
    vm.summary["id"] = 301
    with pytest.raises(ValueError, match="身份"):
        vm.tick()
    vm.summary["id"] = 300
    vm.live[1]["storageNode"] = f"{DOMAIN}:8000"
    with pytest.raises(ValueError, match="冲突"):
        vm.tick()
    vm.patch.assert_not_called()
    vm.live[1]["storageNode"] = local(0)
    assert vm.tick()
    vm.live[1]["loggerFormat"] = "custom"
    with pytest.raises(ValueError, match="计划外"):
        vm.tick()
    assert not vm.ctx.select_refresh_verified
