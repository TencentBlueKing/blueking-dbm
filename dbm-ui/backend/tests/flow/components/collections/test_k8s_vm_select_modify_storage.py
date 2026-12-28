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

import json
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from backend.components import KubernetesApi
from backend.db_meta.enums import ClusterPhase, ClusterType
from backend.db_meta.models import Cluster
from backend.exceptions import ApiError
from backend.flow.plugins.components.collections.k8s_vm import k8s_vm_select_modify_storage as flow
from backend.flow.utils.k8s_db.vm import storage_binding as binding
from backend.ticket.constants import FlowType, TicketFlowStatus
from backend.ticket.models import ClusterOperateRecord, Flow, Ticket

QUERY = 2001
BIZ = 10
SELECT_CRD = 9001
CREATED = "2026-01-01T12:00:00+08:00"
MANUAL = "custom.example.com:8401"
LOCAL = "local-vmstorage-0.local-vmstorage-headless.vm-test.svc.cluster.local:8401"
OLD = "old.example.com:8000"
NEW = "new.example.com:8000"
ARGS = {"search.maxSeries": "123", "loggerFormat": "json"}
IDENTITY = {"clusterName": "query", "namespace": "vm-test", "componentName": "vmselect"}


def _pod(name, config, ready=True):
    args = " ".join(f"--{key}={value}" for key, value in config.items())
    return {
        "manifest": json.dumps(
            {
                "kind": "Pod",
                "metadata": {
                    "namespace": "vm-test",
                    "name": name,
                    "labels": {"app.kubernetes.io/instance": "query", "apps.kubeblocks.io/component-name": "vmselect"},
                },
                "spec": {"containers": [{"name": "vmselect", "env": [{"name": "EXTRA_ARGS", "value": args}]}]},
                "status": {"conditions": [{"type": "Ready", "status": str(ready)}]},
            }
        )
    }


@pytest.fixture
def vm(db, monkeypatch):
    Cluster.objects.create(pk=QUERY, name="query", bk_biz_id=BIZ, cluster_type=ClusterType.K8sVictoriametricsSelect)
    summaries = {}
    for key, name in [(101, "old"), (102, "local"), (103, "new"), (104, "extra")]:
        Cluster.objects.create(
            pk=key,
            name=name,
            bk_biz_id=BIZ,
            cluster_type=ClusterType.K8sVictoriametricsCluster,
            immute_domain=f"{name}.example.com",
        )
        summaries[key] = {
            "id": key + 5000,
            "dbmClusterId": key,
            "bkBizId": BIZ,
            "clusterName": name,
            "namespace": "vm-test",
            "k8sClusterName": "A" if key == 102 else "B",
            "vmstorageReplicas": 1,
            "storageEntryEnabled": key >= 103,
        }

    bound = {101: (summaries[101], CREATED), 102: (summaries[102], CREATED)}
    metadata = Mock()
    metadata.get_query_cluster_detail.return_value = {
        "id": SELECT_CRD,
        "clusterName": "query",
        "namespace": "vm-test",
        "k8sClusterConfig": {"clusterName": "A"},
    }
    metadata.get_bound_storages.return_value = bound
    metadata.get_storage_summaries.side_effect = lambda biz, ids: {i: summaries[i] for i in ids if i in summaries}
    metadata.resolve_storage_nodes.side_effect = lambda row, domain, bcs: (
        ("in_cluster", [LOCAL]) if row["clusterName"] == "local" else ("clb_vip", [f"{domain}:8000"])
    )
    monkeypatch.setattr(binding, "storage", metadata)
    ticket = Ticket.objects.create(bk_biz_id=BIZ, ticket_type="K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE")
    params = {
        "uid": ticket.id,
        "ticket_type": ticket.ticket_type,
        "bk_biz_id": BIZ,
        "created_by": "operator",
        "cluster_id": QUERY,
        "storage_cluster_ids": [102, 103, 103],
        "storage_binding_snapshot": binding.get_storage_binding_snapshot(BIZ, QUERY),
    }
    inputs = SimpleNamespace(global_data=params, trans_data=None, kwargs={})
    data = SimpleNamespace(inputs=inputs, outputs={}, get_one_of_inputs=lambda field: getattr(inputs, field))
    current = {**ARGS, "storageNode": f"{OLD},{MANUAL},{LOCAL}"}
    api = Mock()
    api.cluster_describe.return_value = {
        "spec": {"componentList": [{"componentName": "vmselect", "replicas": 2}]},
        "status": {"phase": "Running"},
    }
    api.component_config.side_effect = lambda *a, **kw: {**IDENTITY, "config": current.copy()}
    api.component_pods.return_value = {"count": 2, "result": [{"podName": "first"}, {"podName": "last"}]}
    api.pod_detail.side_effect = lambda p, **kw: _pod(p["podName"], current)

    def create(p, **kwargs):
        key = p["storageClusterId"] - 5000
        assert key not in bound
        bound[key] = (summaries[key], "2026-02-01T12:00:00+08:00")
        return {"selectClusterId": SELECT_CRD, "storageClusterId": p["storageClusterId"]}

    def unbind(p, **kwargs):
        bound.pop(p["storageClusterId"] - 5000)
        return {"rows": 0}

    api.create_vm_cluster_binding.side_effect = create
    api.unbind_vm_cluster.side_effect = unbind
    for name in (
        "cluster_describe",
        "component_config",
        "component_pods",
        "pod_detail",
        "create_vm_cluster_binding",
        "unbind_vm_cluster",
    ):
        monkeypatch.setattr(KubernetesApi, name, getattr(api, name))
    monkeypatch.setattr(KubernetesApi, "patch_component_config", lambda *a, **kw: api.patch(*a, **kw))
    monkeypatch.setattr(Cluster, "handle_exclusive_operations", Mock())
    try:
        yield SimpleNamespace(
            data=data,
            params=params,
            current=current,
            bound=bound,
            summaries=summaries,
            api=api,
            metadata=metadata,
            ticket=ticket,
        )
    finally:
        flow.RedisConn.delete(f"vmselect:patch:{QUERY}")


def prepare(vm):
    assert flow.PrepareVmSelectStorageService()._execute(vm.data, None)
    vm.data.inputs.trans_data = vm.data.outputs["trans_data"]
    return vm.data.inputs.trans_data


def modify(vm):
    assert flow.ModifyVmSelectConfigService()._execute(vm.data, None)


def sync(vm):
    assert flow.SyncVmStorageBindingsService()._execute(vm.data, None)


@pytest.mark.parametrize(
    "targets, expected, additions, removed",
    [
        ([101, 102, 103], [OLD, LOCAL, NEW], [103], []),
        ([102], [LOCAL], [], [101]),
        ([102, 103, 103], [LOCAL, NEW], [103], [101]),
        ([102, 101], [LOCAL, OLD], [], []),
    ],
)
def test_complete_target_and_one_patch(vm, targets, expected, additions, removed):
    vm.params["storage_cluster_ids"] = targets
    context = prepare(vm)
    assert context.target_config == {**ARGS, "storageNode": ",".join(expected)}
    should_patch = context.target_config != context.original_config
    modify(vm)
    if should_patch:
        vm.api.patch.assert_called_once_with(
            {
                "k8sClusterName": "A",
                "clusterName": "query",
                "namespace": "vm-test",
                "storageAddonType": "victoriametrics",
                "bk_username": "operator",
                "async_to_dbm": False,
                "componentList": [{"componentName": "vmselect", "config": context.target_config}],
            },
            use_admin=True,
            retry_times=1,
        )
    else:
        vm.api.patch.assert_not_called()
    vm.api.create_vm_cluster_binding.assert_not_called()
    vm.api.unbind_vm_cluster.assert_not_called()
    vm.current.update(context.target_config)
    modify(vm)
    assert vm.api.patch.call_count == int(should_patch)
    sync(vm)
    sync(vm)
    assert set(vm.bound) == set(targets)
    assert vm.bound[102][1] == CREATED

    def writes(ids):
        return [
            call(
                {"selectClusterId": SELECT_CRD, "storageClusterId": key + 5000, "bk_username": "operator"},
                use_admin=True,
            )
            for key in ids
        ]

    assert vm.api.create_vm_cluster_binding.call_args_list == writes(additions)
    assert vm.api.unbind_vm_cluster.call_args_list == writes(removed)


def test_historical_ordinals_closed_entry_and_manual_addresses(vm):
    old_dns = LOCAL.replace("-0.", "-12.")
    vm.current[
        "storageNode"
    ] += f",old.example.com:8012,local.example.com:8000,{old_dns},{MANUAL},old.example.com:8481,other-{OLD}"
    assert prepare(vm).target_config["storageNode"] == f"{LOCAL},{NEW}"


@pytest.mark.parametrize("ids", [[], None, True, [True], [0], [-1], [2**63], ["103"], [1.2], [QUERY], [999]])
def test_invalid_targets(vm, ids):
    vm.params["storage_cluster_ids"] = ids
    with pytest.raises(ValueError):
        prepare(vm)
    vm.api.patch.assert_not_called()


@pytest.mark.parametrize(
    "fields",
    [{"bk_biz_id": 11}, {"cluster_type": ClusterType.K8sVictoriametricsSelect}, {"phase": ClusterPhase.OFFLINE}],
)
def test_invalid_standard_cluster(vm, fields):
    Cluster.objects.filter(pk=103).update(**fields)
    with pytest.raises(ValueError):
        prepare(vm)


def test_offline_query_and_disabled_new_entry(vm):
    vm.summaries[103]["storageEntryEnabled"] = False
    with pytest.raises(ValueError, match="存储入口"):
        prepare(vm)
    Cluster.objects.filter(pk=QUERY).update(phase=ClusterPhase.OFFLINE)
    with pytest.raises(ValueError, match="禁用"):
        prepare(vm)


def test_binding_snapshot_and_concurrent_change(vm):
    vm.bound.pop(101)
    with pytest.raises(ValueError, match="提单后"):
        prepare(vm)
    vm.params.pop("storage_binding_snapshot")
    prepare(vm)
    vm.bound[101] = (vm.summaries[101], CREATED)
    with pytest.raises(ValueError, match="变化"):
        modify(vm)
    vm.api.patch.assert_not_called()


def test_earlier_ticket_cannot_overwrite_completed_unbind(vm):
    vm.params.pop("storage_binding_snapshot")
    other = Ticket.objects.create(bk_biz_id=BIZ, ticket_type=vm.ticket.ticket_type)
    Flow.objects.bulk_create([Flow(ticket=other, flow_type=FlowType.INNER_FLOW, status=TicketFlowStatus.SUCCEEDED)])
    inner = Flow.objects.get(ticket=other)
    ClusterOperateRecord.objects.create(cluster_id=QUERY, flow=inner, ticket=other)
    with pytest.raises(ValueError, match="提单后"):
        prepare(vm)


def test_configuration_or_owner_changed(vm):
    prepare(vm)
    vm.current["loggerFormat"] = "default"
    with pytest.raises(ValueError, match="变化"):
        modify(vm)
    flow.RedisConn.set(f"vmselect:patch:{QUERY}", "other", ex=60)
    with pytest.raises(ValueError, match="其他单据"):
        modify(vm)
    vm.api.patch.assert_not_called()


def test_uncertain_patch_is_not_repeated(vm):
    context = prepare(vm)
    vm.api.patch.side_effect = ApiError("timeout")
    with pytest.raises(ApiError):
        modify(vm)
    with pytest.raises(ValueError, match="已提交"):
        modify(vm)
    with pytest.raises(ValueError, match="未生效"):
        sync(vm)
    vm.api.create_vm_cluster_binding.assert_not_called()
    vm.api.unbind_vm_cluster.assert_not_called()
    vm.current.update(context.target_config)
    modify(vm)
    vm.api.patch.assert_called_once()


def test_wait_checks_all_pods_and_arguments(vm):
    context = prepare(vm)
    modify(vm)
    service = flow.WaitVmSelectConfigService()
    service.finish_schedule = Mock()
    assert service._execute(vm.data, None)
    assert service._schedule(vm.data, None)
    vm.current.update(context.target_config)
    for last in (_pod("last", vm.current, False), _pod("last", context.original_config)):
        vm.api.pod_detail.side_effect = [_pod("first", vm.current), last]
        assert service._schedule(vm.data, None)
    service.finish_schedule.assert_not_called()
    vm.api.pod_detail.side_effect = [_pod("first", vm.current), _pod("last", vm.current)]
    assert service._schedule(vm.data, None)
    service.finish_schedule.assert_called_once()
    vm.data.inputs.kwargs["deadline"] = 0
    with pytest.raises(ValueError, match="超时"):
        service._schedule(vm.data, None)


def test_retry_after_partial_create_then_failed_unbind(vm):
    vm.params["storage_cluster_ids"].append(104)
    context = prepare(vm)
    modify(vm)
    vm.current.update(context.target_config)
    create = vm.api.create_vm_cluster_binding.side_effect

    def fail_second(params, **kwargs):
        if params["storageClusterId"] == 5104:
            raise ApiError("create")
        return create(params)

    vm.api.create_vm_cluster_binding.side_effect = fail_second
    with pytest.raises(ApiError):
        sync(vm)
    assert set(vm.bound) == {101, 102, 103}
    vm.api.create_vm_cluster_binding.side_effect = create
    unbind = vm.api.unbind_vm_cluster.side_effect
    vm.api.unbind_vm_cluster.side_effect = ApiError("unbind")
    with pytest.raises(ApiError):
        sync(vm)
    assert set(vm.bound) == {101, 102, 103, 104}
    vm.api.unbind_vm_cluster.side_effect = unbind
    sync(vm)
    assert set(vm.bound) == {102, 103, 104}
    vm.api.patch.assert_called_once()
    assert vm.api.create_vm_cluster_binding.call_count == 3


def test_unexpected_binding_and_unconfirmed_delete_are_not_success(vm):
    context = prepare(vm)
    vm.current.update(context.target_config)
    vm.bound[104] = (vm.summaries[104], CREATED)
    with pytest.raises(ValueError):
        sync(vm)
    vm.api.create_vm_cluster_binding.assert_not_called()
    vm.bound.pop(104)
    vm.api.unbind_vm_cluster.side_effect = lambda *a, **kw: {"rows": 0}
    with pytest.raises(ValueError, match="不一致"):
        sync(vm)


def test_first_binding_removes_manual_address_and_patches_config(vm):
    vm.bound.clear()
    vm.params["storage_binding_snapshot"] = binding.get_storage_binding_snapshot(BIZ, QUERY)
    vm.params["storage_cluster_ids"] = [102]
    vm.current["storageNode"] = f"{MANUAL},{LOCAL}"
    context = prepare(vm)
    modify(vm)
    vm.current.update(context.target_config)
    sync(vm)
    assert set(vm.bound) == {102}
    vm.api.patch.assert_called_once()


def test_unconfirmed_create_does_not_delete_old_binding(vm):
    context = prepare(vm)
    vm.current.update(context.target_config)
    vm.api.create_vm_cluster_binding.side_effect = lambda *a, **kw: {}
    with pytest.raises(ValueError, match="未确认"):
        sync(vm)
    vm.api.unbind_vm_cluster.assert_not_called()


def test_same_cluster_rebound_or_removed_during_wait(vm):
    context = prepare(vm)
    vm.current.update(context.target_config)
    vm.bound[102] = (vm.summaries[102], "2026-03-01T12:00:00+08:00")
    with pytest.raises(ValueError, match="并发"):
        sync(vm)
    vm.bound.pop(102)
    with pytest.raises(ValueError, match="丢失"):
        sync(vm)
    vm.api.create_vm_cluster_binding.assert_not_called()
    vm.api.unbind_vm_cluster.assert_not_called()


def test_data_api_patch_timeout_has_no_implicit_retry(monkeypatch):
    import requests

    from backend.flow.utils.k8s_db.vm.vmselect_config import patch_config

    original = KubernetesApi.patch_component_config
    send = Mock(side_effect=requests.exceptions.Timeout())
    monkeypatch.setattr(original, "_send_request", send)
    with pytest.raises(ApiError):
        patch_config(binding.K8sVmSelectStorageContext(), "operator")
    send.assert_called_once()
    assert original.max_retry_times == 3
    assert KubernetesApi.create_vm_cluster_binding.max_retry_times == 1
    assert KubernetesApi.unbind_vm_cluster.max_retry_times == 1
