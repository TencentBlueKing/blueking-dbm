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
from unittest.mock import Mock, call, patch

import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from backend.components import KubernetesApi
from backend.db_meta.constants import AppManagedStatus
from backend.db_meta.enums import ClusterPhase, ClusterStatus, ClusterType
from backend.db_meta.models import AppCache, Cluster
from backend.exceptions import ApiRequestError, AppBaseException
from backend.flow.engine.bamboo.scene.k8s_vm import k8s_vm_apply_flow as scene
from backend.flow.engine.controller.k8s_vm import K8sVmController
from backend.flow.plugins.components.collections.k8s_vm.create_k8s_vm_cluster import CreateK8sVmClusterService
from backend.flow.plugins.components.collections.k8s_vm.k8s_vm_sync_ticket_id import K8sVmSyncTicketIdService
from backend.flow.plugins.components.collections.k8s_vm.vm_db_meta import VmDBMetaService
from backend.flow.plugins.components.collections.k8s_vm.vm_sync_cluster import (
    BindVmStorageSourcesService,
    VmSyncClusterService,
)
from backend.ticket.builders import BuilderFactory
from backend.ticket.constants import TicketType
from backend.ticket.models import Ticket
from backend.ticket.views import TicketViewSet

APPLY = TicketType.K8S_VICTORIAMETRICS_SELECT_APPLY
LOCAL = "local-vmstorage-0.local-vmstorage-headless.vm-source.svc.cluster.local:8401"
MANUAL = "manual.example.com:8401"


@pytest.fixture
def deployment(db, monkeypatch):
    sources = {}
    for key, name in [(101, "local"), (102, "remote")]:
        Cluster.objects.create(
            pk=key,
            name=name,
            bk_biz_id=10,
            cluster_type=ClusterType.K8sVictoriametricsCluster,
            immute_domain=f"{name}.example.com",
        )
        sources[key] = dict(
            id=key + 5000,
            dbmClusterId=key,
            bkBizId=10,
            clusterName=name,
            namespace="vm-source",
            k8sClusterName="A" if key == 101 else "B",
            vmstorageReplicas=1,
            storageEntryEnabled=key == 102,
        )

    api = Mock()
    api.batch_vm_storage_summaries.side_effect = lambda p, **kw: [
        row
        for key, row in sources.items()
        if key in p.get("clusterIds", []) or row["id"] in p.get("crdClusterIds", [])
    ]
    api.cluster_detail.return_value = dict(
        id=9001,
        clusterName="query",
        namespace="vm-test-10",
        bkBizId=10,
        topoName="select",
        addonInfo={"addonType": "victoriametrics"},
        k8sClusterConfig={"clusterName": "A"},
    )
    for method in (
        "batch_vm_storage_summaries",
        "create_cluster",
        "cluster_detail",
        "write_back_cluster_id",
        "update_log_ticket_id",
        "list_vm_cluster_bindings",
        "create_vm_cluster_binding",
        "unbind_vm_cluster",
    ):
        monkeypatch.setattr(KubernetesApi, method, getattr(api, method))

    details = dict(
        cluster_type=ClusterType.K8sVictoriametricsSelect.value,
        cluster_name="query",
        cluster_alias="test",
        db_app_abbr="test",
        bk_biz_name="test",
        bk_cloud_id=0,
        bk_cloud_region="",
        city_code="test",
        k8s_cluster_name="A",
        major_version="2",
        db_version="1.0",
        storage_cluster_ids=[101],
        component_list=[
            dict(
                component_name="vmselect",
                replicas=2,
                request_cpu="1",
                request_memory="1Gi",
                limit_cpu="2",
                version="1.1",
                env={"EXTRA_ARGS": {"storageNode": MANUAL, "search.maxSeries": "123"}},
            )
        ],
    )
    ticket = dict(**details, ticket_type=APPLY, bk_biz_id=10, created_by="operator", uid=17)
    inputs = dict(global_data=ticket, kwargs={"set_trans_data_dataclass": "K8sVmApplyContext"})
    data = SimpleNamespace(get_one_of_inputs=inputs.get, outputs={})
    return SimpleNamespace(api=api, sources=sources, details=details, ticket=ticket, data=data, inputs=inputs)


def pipeline_acts(ticket_data):
    with patch.object(scene, "Builder") as pipeline:
        K8sVmController(root_id="root", ticket_data=ticket_data).vm_apply_scene()
    pipeline.assert_called_once_with(root_id="root", data=ticket_data)
    pipeline.return_value.run_pipeline.assert_called_once()
    return [act.kwargs for act in pipeline.return_value.add_act.call_args_list]


def test_apply_ticket_passes_ids_to_existing_scene(bk_admin, deployment):
    AppCache.objects.create(bk_biz_id=10, status=AppManagedStatus.MANAGED)
    builder = BuilderFactory.registry[APPLY]
    payload = dict(ticket_type=APPLY, bk_biz_id=10, details=deployment.details)
    request = APIRequestFactory().post("/apis/tickets/", payload, format="json")
    force_authenticate(request, user=bk_admin)
    with (
        patch.object(TicketViewSet, "get_permissions", return_value=[]),
        patch.object(KubernetesApi, "add_operation_log"),
        patch("backend.ticket.builders.common.base.ResourceQueryHelper.search_cc_cloud", return_value={}),
        patch.object(builder, "init_ticket_flows"),
        patch("backend.ticket.views.TicketFlowManager.run_next_flow"),
    ):
        response = TicketViewSet.as_view({"post": "create"})(request)
    assert response.status_code in (200, 201), response.data
    ticket = Ticket.objects.get(pk=response.data["id"])
    params = builder.inner_flow_builder(ticket).get_params()
    assert params["controller_info"]["func_name"] == "vm_apply_scene"
    assert params["ticket_data"]["storage_cluster_ids"] == [101]
    acts = pipeline_acts(params["ticket_data"])
    assert [act["act_component_code"] for act in acts] == [
        "create_k8s_vm_cluster",
        "apply_k8s_vm_clb",
        "get_k8s_vm_clb_detail",
        "k8s_vm_dns_manage",
        "vm_db_meta",
        "vm_sync_cluster",
        "expose_k8s_vm_vmselect_service",
        "k8s_vm_sync_ticket_id",
        "bind_vm_storage_sources",
    ]
    assert all(not act["skippable"] for act in acts)
    assert not deployment.api.cluster_detail.called


def create(vm):
    assert CreateK8sVmClusterService()._execute(vm.data, None)
    vm.inputs["trans_data"] = vm.data.outputs["trans_data"]
    return vm.api.create_cluster.call_args.args[0]


def test_apply_preserves_component_and_deduplicates_nodes(deployment):
    vm = deployment
    vm.ticket["storage_cluster_ids"] = [102, 101]
    with patch(
        "backend.db_services.kubernetes.victoriametrics.storage.resolve_storage_nodes",
        side_effect=[("clb_vip", ["remote.example.com:8000", LOCAL]), ("in_cluster", [LOCAL])],
    ):
        params = create(vm)
    component = params["componentList"][0]
    assert params["topoName"] == "select"
    assert component["version"] == "1.1" and component["replicas"] == 2
    assert component["request"] == {"cpu": "1", "memory": "1Gi"}
    assert component["limit"] == {"cpu": "2", "memory": "1Gi"}
    args = component["env"]["EXTRA_ARGS"]
    assert args["storageNode"] == f"remote.example.com:8000,{LOCAL}"
    assert component["storageNode"] == f"remote.example.com:8000,{LOCAL}"
    assert args["loggerFormat"] == "json" and args["search.maxSeries"] == "123"
    assert vm.details["component_list"][0]["env"]["EXTRA_ARGS"]["storageNode"] == MANUAL


@pytest.mark.parametrize("ids", [None, [], [101, 101], [0], [True], ["101"], [2**63], [999]])
def test_invalid_sources_never_fall_back_to_manual(deployment, ids):
    deployment.ticket["storage_cluster_ids"] = ids
    with pytest.raises(AppBaseException):
        create(deployment)
    deployment.api.create_cluster.assert_not_called()


@pytest.mark.parametrize(
    "fields",
    [
        {"bk_biz_id": 11},
        {"cluster_type": ClusterType.K8sVictoriametricsSelect},
        {"phase": ClusterPhase.OFFLINE},
        {"status": ClusterStatus.ABNORMAL},
    ],
)
def test_invalid_source_identity_or_state(deployment, fields):
    Cluster.objects.filter(pk=101).update(**fields)
    with pytest.raises(AppBaseException):
        create(deployment)
    deployment.api.create_cluster.assert_not_called()


def test_closed_remote_entry_blocks_creation(deployment):
    deployment.ticket["storage_cluster_ids"] = [102]
    deployment.sources[102]["storageEntryEnabled"] = False
    with pytest.raises(AppBaseException, match="存储入口"):
        create(deployment)
    deployment.api.create_cluster.assert_not_called()
    deployment.api.create_vm_cluster_binding.assert_not_called()


@pytest.mark.parametrize("standard", [True, False])
def test_standard_and_historical_query_apply(deployment, standard):
    vm = deployment
    vm.ticket.pop("storage_cluster_ids")
    if standard:
        vm.ticket.update(
            cluster_type=ClusterType.K8sVictoriametricsCluster.value,
            ticket_type=TicketType.K8S_VICTORIAMETRICS_CLUSTER_APPLY,
        )
        for name in ("vminsert", "vmstorage"):
            vm.ticket["component_list"].append(
                dict(
                    component_name=name,
                    replicas=2,
                    request_cpu="1",
                    request_memory="1Gi",
                    storage="10Gi" if name == "vmstorage" else None,
                )
            )
    params = create(vm)
    assert params["topoName"] == ("cluster" if standard else "select")
    assert params["componentList"][0]["env"]["EXTRA_ARGS"]["storageNode"] == MANUAL
    vm.api.batch_vm_storage_summaries.assert_not_called()
    codes = [act["act_component_code"] for act in pipeline_acts(vm.ticket)]
    assert ("expose_k8s_vm_vmstorage_service" in codes) == standard
    assert ("expose_k8s_vm_vminsert_service" in codes) == standard
    assert codes[-1] == "k8s_vm_sync_ticket_id" and "bind_vm_storage_sources" not in codes


def write_metadata(vm):
    create(vm)
    context = vm.inputs["trans_data"]
    context.region_name = "test"
    context.vm_domain = "query.example.com"
    assert VmDBMetaService()._execute(vm.data, None)
    assert VmSyncClusterService()._execute(vm.data, None)
    assert vm.api.write_back_cluster_id.call_args.args[0]["dbmClusterId"] == context.cluster_id
    vm.api.create_vm_cluster_binding.assert_not_called()


def test_retry_only_binds_missing_sources(deployment):
    vm = deployment
    vm.ticket["storage_cluster_ids"] = [102, 101]
    write_metadata(vm)
    vm.api.update_log_ticket_id.side_effect = ApiRequestError("DBS unavailable")
    assert not K8sVmSyncTicketIdService()._execute(vm.data, None)
    vm.api.create_vm_cluster_binding.assert_not_called()
    vm.api.update_log_ticket_id.side_effect = None
    assert K8sVmSyncTicketIdService()._execute(vm.data, None)

    service = BindVmStorageSourcesService()
    remote = dict(selectClusterId=9001, storageClusterId=5102)
    local = dict(selectClusterId=9001, storageClusterId=5101)
    vm.api.cluster_detail.side_effect = [None, vm.api.cluster_detail.return_value]
    with pytest.raises(AppBaseException):
        service._execute(vm.data, None)
    vm.api.create_vm_cluster_binding.assert_not_called()
    vm.api.cluster_detail.side_effect = None

    def bindings(*pairs):
        return {"count": len(pairs), "result": [dict(pair, createdAt="2026-01-01 12:00:00") for pair in pairs]}

    vm.api.list_vm_cluster_bindings.side_effect = [bindings(), bindings(remote), bindings(remote, local)]
    vm.api.create_vm_cluster_binding.side_effect = [remote, ApiRequestError("timeout"), local]
    with pytest.raises(ApiRequestError):
        service._execute(vm.data, None)
    assert service._execute(vm.data, None)
    assert vm.api.create_vm_cluster_binding.call_args_list == [
        call(dict(pair, bk_username="operator"), use_admin=True) for pair in [remote, local, local]
    ]
    vm.api.create_cluster.assert_called_once()
    vm.api.write_back_cluster_id.assert_called_once()
    vm.api.unbind_vm_cluster.assert_not_called()


def test_source_changes_or_unexpected_bindings_stop_sync(deployment):
    vm = deployment
    write_metadata(vm)
    service = BindVmStorageSourcesService()
    vm.sources[101]["vmstorageReplicas"] = 2
    with pytest.raises(ValueError, match="地址"):
        service._execute(vm.data, None)
    vm.sources[101]["vmstorageReplicas"] = 1
    vm.api.list_vm_cluster_bindings.return_value = {
        "count": 1,
        "result": [dict(selectClusterId=9001, storageClusterId=5102, createdAt="2026-01-01 12:00:00")],
    }
    with pytest.raises(ValueError, match="并发"):
        service._execute(vm.data, None)
    vm.api.create_vm_cluster_binding.assert_not_called()
    vm.api.unbind_vm_cluster.assert_not_called()
