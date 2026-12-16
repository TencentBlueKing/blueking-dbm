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
from unittest.mock import Mock, patch

import pytest

from backend.db_meta.api.cluster.k8s_vm.victoriametricsselect import detail
from backend.db_services.kubernetes.victoriametrics import storage
from backend.exceptions import AppBaseException
from backend.flow.engine.bamboo.scene.k8s_vm import k8s_vm_select_modify_storage_flow as scene
from backend.flow.engine.controller.k8s_vm import K8sVmController
from backend.flow.plugins.components.collections.k8s_vm import vm_sync_cluster
from backend.ticket.builders import BuilderFactory
from backend.ticket.constants import TicketType


def test_controller_uses_flat_ticket_details():
    ticket = SimpleNamespace(
        id=12,
        bk_biz_id=10,
        creator="operator",
        ticket_type=TicketType.K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE,
        details={"cluster_id": 2001, "storage_cluster_ids": [102, 103]},
    )
    builder = BuilderFactory.registry[ticket.ticket_type].inner_flow_builder(ticket)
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


@pytest.mark.parametrize(
    "ticket_type", [TicketType.K8S_VICTORIAMETRICS_SELECT_APPLY, TicketType.K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE]
)
@pytest.mark.parametrize("payload", [{}, {"storage_cluster_ids": []}, {"storage_cluster_ids": [0]}])
def test_storage_sources_required(ticket_type, payload):
    serializer = BuilderFactory.registry[ticket_type].serializer(data=payload)
    assert not serializer.is_valid()
    assert "storage_cluster_ids" in serializer.errors


def test_storage_ticket_permission_and_log():
    ticket_type = TicketType.K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE
    assert BuilderFactory.get_ticket_iam_action(ticket_type).id == "k8s_victoriametrics_manage"
    ticket = SimpleNamespace(id=12, creator="operator", details={"cluster_id": 1, "clusters": {1: {"name": "query"}}})
    with patch.object(storage.KubernetesApi, "cluster_detail", return_value={}), patch.object(
        storage.KubernetesApi, "add_operation_log"
    ) as log:
        BuilderFactory.registry[ticket_type].add_operation_log(ticket)
    assert log.call_args.args[0]["ticketId"] == 12
    assert log.call_args.args[0]["clusterName"] == "query"


def test_storage_sources_and_topology():
    clusters = {i: SimpleNamespace(name=f"vm{i}", immute_domain=f"vm{i}.db") for i in (1, 2)}
    summaries = {
        i: dict(
            id=i + 10,
            clusterName=c.name,
            namespace="ns",
            k8sClusterName="other",
            storageEntryEnabled=True,
            vmstorageReplicas=1,
        )
        for i, c in clusters.items()
    }
    with patch.object(storage.Cluster.objects, "filter") as query, patch.object(
        storage, "get_storage_summaries", return_value=summaries
    ):
        query.return_value.in_bulk.return_value = clusters
        sources = storage.resolve_storage_sources(10, [2, 1], "target")
        assert [s["storage_nodes"] for s in sources] == [["vm2.db:8000"], ["vm1.db:8000"]]
        summaries[1]["storageEntryEnabled"] = False
        with pytest.raises(AppBaseException):
            storage.resolve_storage_sources(10, [2, 1], "target")
    cluster = Mock()
    cluster.clusterentry_set.filter.return_value.first.return_value = None
    with patch.object(detail.Graphic, "generate_graphic_id", return_value="vm"), patch.object(
        storage.KubernetesApi, "component_pods", return_value={"result": [{"podName": "select", "status": "Ready"}]}
    ):
        graph = detail.scan_cluster(
            cluster,
            "target",
            "ns",
            [dict(source, id=i, cluster_name=clusters[i].name) for i, source in zip([2, 1], sources)],
        )
        empty = detail.scan_cluster(cluster, "target", "ns", [{"storage_nodes": []}])
    assert [node.node_id for node in graph.nodes] == ["select", "vm2.db:8000", "vm1.db:8000"]
    assert [group.node_id for group in graph.groups] == ["vmselect", "vmstorage"]
    assert graph.groups[1].group_name == "存储来源集群的 vmstorage"
    assert graph.groups[1].children_id == ["vm2.db:8000", "vm1.db:8000"]
    assert [line.target for line in graph.lines] == ["vmselect", "vmstorage"]
    assert [group.node_id for group in empty.groups] == ["vmselect"]
    assert [line.target for line in empty.lines] == ["vmselect"]


def test_retry_only_binds_missing_sources():
    data = Mock()
    inputs = {
        "global_data": dict(
            bk_biz_id=10,
            cluster_name="query",
            k8s_cluster_name="target",
            created_by="operator",
            storage_cluster_ids=[1, 2],
        ),
        "trans_data": SimpleNamespace(namespace="ns", cluster_id=3, storage_sources=[{"crd_id": 11}, {"crd_id": 12}]),
    }
    data.get_one_of_inputs.side_effect = inputs.get
    with patch.object(storage.KubernetesApi, "write_back_cluster_id"), patch.object(
        vm_sync_cluster, "get_query_cluster_detail", return_value={"id": 13}
    ), patch.object(
        vm_sync_cluster, "get_bound_storages", side_effect=[{1: ({"id": 11}, "")}, {1: (), 2: ()}]
    ), patch.object(
        storage.KubernetesApi, "create_vm_cluster_binding"
    ) as bind:
        assert vm_sync_cluster.VmSyncClusterService()._execute(data, None)
    bind.assert_called_once_with(
        {"selectClusterId": 13, "storageClusterId": 12, "bk_username": "operator"}, use_admin=True
    )
