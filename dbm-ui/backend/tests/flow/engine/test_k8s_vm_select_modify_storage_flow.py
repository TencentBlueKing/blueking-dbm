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
from backend.flow.utils.k8s_db.vm import storage_binding
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.victoriametrics import k8s_victoriametrics_select_modify_storage as modify_storage
from backend.ticket.constants import TicketType
from backend.ticket.serializers import TicketSerializer


@pytest.mark.parametrize("bound", [{}, {101: ({"id": 301}, "2026-03-14T19:00:00")}])
def test_ticket_freezes_storage_binding_baseline(bound):
    ticket = SimpleNamespace(
        id=12,
        bk_biz_id=10,
        creator="operator",
        ticket_type=TicketType.K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE,
        details={"cluster_id": 2001, "storage_cluster_ids": [102], "storage_binding_snapshot": None},
    )
    builder = BuilderFactory.registry[ticket.ticket_type](ticket)
    with (
        patch.object(storage, "get_query_cluster_detail", return_value={"id": 100}),
        patch.object(storage, "get_bound_storages", return_value=bound) as bindings,
        patch.object(modify_storage, "get_display_storage", return_value=([], [])),
        patch.object(modify_storage, "storage_cluster_names", return_value=[]),
        patch.object(modify_storage.BaseK8sVmTicketFlowBuilder, "patch_ticket_detail"),
    ):
        builder.patch_ticket_detail()
    bindings.assert_called_once_with(10, 100)
    data = builder.inner_flow_builder(ticket).get_params()["ticket_data"]
    expected = [[101, 301, "2026-03-14T19:00:00"]] if bound else []
    assert data["storage_binding_snapshot"] == {"select_id": 100, "bindings": expected}
    context = SimpleNamespace(select_crd_id=100, original_bindings={})
    if bound:
        with pytest.raises(ValueError, match="提单后"):
            storage_binding._check_ticket_baseline(data, context)
    else:
        storage_binding._check_ticket_baseline(data, context)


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


@pytest.mark.parametrize("sources", [None, [102, 103]])
def test_select_apply_ticket_detail(sources):
    details = {
        "db_app_abbr": "demo",
        "bk_biz_name": "demo",
        "bk_cloud_id": 0,
        "bk_cloud_region": "",
        "city_code": "sh",
        "k8s_cluster_name": "BCS-A",
        "major_version": "2.0.0",
        "db_version": "1.115.0",
        "cluster_type": "k8s_victoriametrics_select",
        "cluster_name": "query",
        "cluster_alias": "query",
        "component_list": [{"component_name": "vmselect", "env": {"EXTRA_ARGS": {"storageNode": "vm.db:8000"}}}],
    }
    if sources is not None:
        details["storage_cluster_ids"] = sources
    ticket = SimpleNamespace(ticket_type=TicketType.K8S_VICTORIAMETRICS_SELECT_APPLY, bk_biz_id=10)
    serializer = TicketSerializer(instance=ticket, context={"request": SimpleNamespace(data={"bk_biz_id": 11})})
    with patch.object(storage.Cluster.objects, "filter") as query:
        query.return_value.values_list.return_value = [(103, "vm-b")]
        result = serializer.fields["details"].to_representation(details)
        if sources:
            query.assert_called_once_with(
                bk_biz_id=10, cluster_type=storage.ClusterType.K8sVictoriametricsCluster, id__in=sources
            )
            assert result["storage_clusters"] == [{"id": 102, "cluster_name": ""}, {"id": 103, "cluster_name": "vm-b"}]
        else:
            query.assert_not_called()
            assert result["storage_clusters"] == []
    assert result["storage_cluster_ids"] == (sources or [])
    assert result["component_list"] == details["component_list"]
    assert ("storage_cluster_ids" in details) == (sources is not None)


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
        empty_bound = detail.scan_cluster(
            cluster,
            "target",
            "ns",
            [{"id": 2, "cluster_name": "vm2", "storage_nodes": []}],
        )
        empty = detail.scan_cluster(cluster, "target", "ns", [{"storage_nodes": []}])
    assert [node.node_id for node in graph.nodes] == ["select"]
    assert [group.node_id for group in graph.groups] == ["vmselect", "vmstorage:2:0", "vmstorage:1:1"]
    assert [group.group_name for group in graph.groups[1:]] == ["vm2", "vm1"]
    assert [group.children_id for group in graph.groups[1:]] == [[], []]
    assert [line.target for line in graph.lines] == ["vmselect", "vmstorage:2:0", "vmstorage:1:1"]
    assert [group.node_id for group in empty_bound.groups] == ["vmselect", "vmstorage:2:0"]
    assert empty_bound.groups[1].group_name == "vm2"
    assert [line.target for line in empty_bound.lines] == ["vmselect", "vmstorage:2:0"]
    assert [group.node_id for group in empty.groups] == ["vmselect"]
    assert [line.target for line in empty.lines] == ["vmselect"]
