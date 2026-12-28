# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2021 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and limitations under the License.
"""
from unittest.mock import MagicMock, call, patch

import pytest
from django.urls import resolve
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory, force_authenticate

from backend.components.kubernetes.client import KubernetesApi
from backend.db_meta.enums import ClusterPhase, ClusterType
from backend.db_meta.models import Cluster
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.query import (
    VictoriaMetricsSelectListRetrieveResource,
)
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.serializers import (
    ListStorageSourceClustersSerializer,
)
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.views import (
    VictoriaMetricsSelectResourceViewSet,
)
from backend.exceptions import AppBaseException
from backend.flow.plugins.components.collections.k8s_vm.create_k8s_vm_cluster import CreateK8sVmClusterService
from backend.flow.utils.k8s_db.vm.consts import QUERY_TOPO_NAME, STORAGE_ADDON_TYPE
from backend.iam_app.dataclass import ActionEnum, ResourceEnum
from backend.ticket.builders import BuilderFactory
from backend.ticket.constants import TicketType
from backend.ticket.models import Ticket
from backend.ticket.views import TicketViewSet

pytestmark = pytest.mark.django_db
URL = "/apis/kubernetes/bizs/10/vmselect/vmselect_resources/list_storage_source_clusters/"


def create_cluster(name, biz=10, cluster_type=ClusterType.K8sVictoriametricsCluster, **kwargs):
    return Cluster.objects.create(
        bk_biz_id=biz,
        name=name,
        immute_domain=kwargs.pop("immute_domain", f"{name}.example.com"),
        cluster_type=cluster_type,
        **kwargs,
    )


def summary(cluster, source="BCS-A", enabled=False):
    return {
        "id": cluster.id + 10000,
        "dbmClusterId": cluster.id,
        "bkBizId": cluster.bk_biz_id,
        "clusterName": cluster.name,
        "k8sClusterName": source,
        "namespace": "vm-test-10",
        "vmstorageReplicas": 2,
        "storageEntryEnabled": enabled,
    }


def list_clusters(limit=20, offset=0, **params):
    return VictoriaMetricsSelectListRetrieveResource.list_storage_source_clusters(10, params, limit, offset)


@pytest.fixture
def batch():
    with patch.object(KubernetesApi, "batch_vm_storage_summaries", return_value=[]) as batch:
        yield batch


def test_endpoint_only_pages_current_business_standard_clusters(bk_admin, batch):
    create_cluster("other-biz", biz=11)
    create_cluster("query", cluster_type=ClusterType.K8sVictoriametricsSelect)
    create_cluster("other-type", cluster_type=ClusterType.K8sQdrantHa)
    create_cluster("legacy", cluster_type=ClusterType.K8sVictoriametricsHa)
    clusters = [create_cluster(f"test-{i}") for i in range(22)]
    batch.return_value = [summary(cluster) for cluster in reversed(clusters[1:21])]
    request = APIRequestFactory().get(URL, {"offset": 1, "k8s_cluster_name": "BCS-A", "bk_biz_id": 11})
    force_authenticate(request, user=bk_admin)
    route = resolve(URL)
    with patch.object(VictoriaMetricsSelectResourceViewSet, "get_permissions", return_value=[]):
        response = route.func(request, **route.kwargs)
    assert response.status_code == 200
    assert response.data["count"] == 22
    ids = [cluster.id for cluster in clusters[1:21]]
    assert [item["id"] for item in response.data["results"]] == ids
    batch.assert_called_once_with({"clusterIds": ids}, use_admin=True)


@pytest.mark.parametrize("keyword", ["NGIN", "xample.c", "存储"])
def test_keyword(keyword, batch):
    matched = create_cluster("engine", alias="存储A", immute_domain="domain.example.com")
    create_cluster("another", alias="无关", immute_domain="unrelated.db")
    result = list_clusters(keyword=keyword)
    assert result.count == 1 and result.data[0]["id"] == matched.id


def test_access_modes(batch):
    same = create_cluster("engine-a", alias="存储A")
    closed = create_cluster("engine-b", alias="存储B")
    opened = create_cluster("engine-c", alias="存储C")
    batch.return_value = [summary(same), summary(closed, "BCS-B"), summary(opened, "BCS-B", True)]
    result = list_clusters(k8s_cluster_name="BCS-A")
    enabled = list_clusters(k8s_cluster_name="BCS-A", enabled_only=True)
    assert enabled.count == 1 and enabled.data[0]["id"] == opened.id
    assert result.count == 3
    assert result.data[0] == {
        "id": same.id,
        "cluster_name": "engine-a",
        "cluster_alias": "存储A",
        "immute_domain": same.immute_domain,
        "phase": "online",
        "k8s_cluster_name": "BCS-A",
        "vmstorage_replicas": 2,
        "is_storage_entry_enabled": False,
        "access_mode": "in_cluster",
        "selectable": True,
    }
    assert [(item["access_mode"], item["selectable"]) for item in result.data[1:3]] == [
        ("clb_vip", False),
        ("clb_vip", True),
    ]


def test_missing_target_invalid_metadata_and_offline_are_not_selectable(batch):
    offline = create_cluster("offline", phase=ClusterPhase.OFFLINE)
    other = create_cluster("wrong-biz")
    mismatch = create_cluster("wrong-name")
    create_cluster("missing")
    healthy = create_cluster("online")
    batch.return_value = [
        summary(offline, enabled=True),
        {**summary(other, enabled=True), "bkBizId": 11},
        {**summary(mismatch, enabled=True), "clusterName": "another"},
    ]
    rows = list_clusters(k8s_cluster_name="BCS-B").data
    assert not any(row["selectable"] for row in rows)
    assert not any(row["k8s_cluster_name"] for row in rows[1:])
    batch.return_value = [summary(healthy, enabled=True)]
    assert not any(row["access_mode"] or row["selectable"] for row in list_clusters().data)


def test_large_business_batches_after_pagination(batch, django_assert_num_queries):
    Cluster.objects.bulk_create(
        [
            Cluster(
                bk_biz_id=10,
                cluster_type=ClusterType.K8sVictoriametricsCluster,
                name=f"vm-{i}",
                immute_domain=f"vm-{i}.db",
            )
            for i in range(185)
        ]
    )
    with patch.object(KubernetesApi, "cluster_detail") as detail, patch.object(
        KubernetesApi, "cluster_describe"
    ) as describe, patch.object(KubernetesApi, "cluster_services") as services:
        with django_assert_num_queries(2):
            page = list_clusters(limit=10, offset=178)
        assert page.count == 185 and len(page.data) == 7
        assert len(batch.call_args.args[0]["clusterIds"]) == 7
        batch.reset_mock()
        with django_assert_num_queries(2):
            assert len(list_clusters(limit=-1).data) == 185
        assert [len(args.args[0]["clusterIds"]) for args in batch.call_args_list] == [100, 85]
        detail.assert_not_called()
        describe.assert_not_called()
        services.assert_not_called()
    batch.reset_mock()
    assert list_clusters(offset=185).data == []
    batch.assert_not_called()


def test_exclude_bound_of_uses_dbs_ids_and_all_pages_before_count(batch):
    query = create_cluster("query", cluster_type=ClusterType.K8sVictoriametricsSelect)
    bound, available = create_cluster("bound"), create_cluster("available")
    crd_id = summary(bound)["id"]
    first = [{"storageClusterId": i} for i in range(1, 101)]
    batch.side_effect = [[], [summary(bound)], [summary(available)]]
    detail = {
        "id": query.id + 20000,
        "clusterName": query.name,
        "bkBizId": 10,
        "topoName": "select",
        "addonInfo": {"addonType": "victoriametrics"},
    }
    with patch.object(KubernetesApi, "cluster_detail", return_value=detail) as get_detail, patch.object(
        KubernetesApi,
        "list_vm_cluster_bindings",
        side_effect=[{"count": 101, "result": first}, {"count": 101, "result": [{"storageClusterId": crd_id}]}],
    ) as bindings:
        result = list_clusters(limit=1, exclude_bound_of=query.id)
    assert result.count == 1 and result.data[0]["id"] == available.id
    get_detail.assert_called_once_with({"cluster_id": query.id}, use_admin=True)
    assert bindings.call_args_list == [
        call({"selectClusterId": detail["id"], "page": page, "limit": 100}, use_admin=True) for page in [1, 2]
    ]
    assert batch.call_args_list == [
        call({"crdClusterIds": list(range(1, 101))}, use_admin=True),
        call({"crdClusterIds": [crd_id]}, use_admin=True),
        call({"clusterIds": [available.id]}, use_admin=True),
    ]


def test_reject_invalid_query_before_dbs():
    other = create_cluster("other", biz=11, cluster_type=ClusterType.K8sVictoriametricsSelect)
    standard = create_cluster("standard")
    with patch.object(KubernetesApi, "cluster_detail") as detail:
        for cluster in [other, standard]:
            with pytest.raises(AppBaseException):
                list_clusters(exclude_bound_of=cluster.id)
        detail.assert_not_called()


def test_reject_inconsistent_dbs_identity(batch):
    cluster = create_cluster("unreliable")
    batch.return_value = [summary(cluster), summary(cluster)]
    with pytest.raises(AppBaseException):
        list_clusters()
    batch.return_value = [{"id": cluster.id, "clusterName": cluster.name}]
    with pytest.raises(AppBaseException):
        list_clusters()


@pytest.mark.parametrize("params", [{"limit": -2}, {"limit": 0}, {"offset": -1}, {"exclude_bound_of": 0}])
def test_invalid_params(params):
    assert not ListStorageSourceClustersSerializer(data=params).is_valid()


def test_exclude_bound_of_requires_query_cluster_view_permission():
    view = VictoriaMetricsSelectResourceViewSet()
    view.action = "list_storage_source_clusters"
    view.detail = False
    view.serializer_class = ListStorageSourceClustersSerializer
    request = APIRequestFactory().get(URL, {"exclude_bound_of": "123"})
    view.request = Request(request, parsers=view.get_parsers())
    view.kwargs = {"bk_biz_id": 10}

    permissions = view._get_custom_permissions()

    assert len(permissions) == 2
    resource_permission = permissions[1]
    assert resource_permission.actions == [ActionEnum.K8S_VICTORIAMETRICS_VIEW]
    assert resource_permission.resource_meta == ResourceEnum.K8S_VICTORIAMETRICS
    assert resource_permission.get_instance_ids(view.request, view) == [123]


def test_modify_ticket_checks_sources(batch):
    query = create_cluster("query", cluster_type=ClusterType.K8sVictoriametricsSelect)
    source = create_cluster("standard")
    other = create_cluster("another", biz=11)
    ticket_type = TicketType.K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE
    detail = dict(
        id=100,
        clusterName="query",
        bkBizId=10,
        topoName=QUERY_TOPO_NAME,
        addonInfo=dict(addonType=STORAGE_ADDON_TYPE),
        k8sClusterConfig=dict(clusterName="BCS-A"),
    )

    def validate(ids):
        serializer = BuilderFactory.registry[ticket_type].serializer(
            data={"cluster_id": query.id, "storage_cluster_ids": ids},
            context={"ticket_type": ticket_type, "bk_biz_id": 10},
        )
        serializer.is_valid(raise_exception=True)
        return serializer.validated_data

    with patch.object(KubernetesApi, "cluster_detail", return_value=detail):
        batch.return_value = [summary(source, enabled=True)]
        assert validate([source.id]) == {"cluster_id": query.id, "storage_cluster_ids": [source.id]}
        for ids in ([source.id, source.id], [other.id], [query.id]):
            with pytest.raises(AppBaseException):
                validate(ids)


def test_create_uses_resolved_addresses(batch):
    local = create_cluster("local")
    remote = create_cluster("remote")
    batch.return_value = [summary(local), summary(remote, "BCS-B", True)]
    data = MagicMock()
    inputs = {
        "kwargs": {"set_trans_data_dataclass": "K8sVmApplyContext"},
        "global_data": dict(
            cluster_type=ClusterType.K8sVictoriametricsSelect.value,
            cluster_name="query",
            cluster_alias="test",
            created_by="user",
            db_app_abbr="app",
            bk_biz_id=10,
            bk_biz_name="test",
            k8s_cluster_name="BCS-A",
            major_version="2",
            storage_cluster_ids=[remote.id, local.id],
            component_list=[
                dict(
                    component_name="vmselect",
                    replicas=2,
                    request_cpu="1",
                    request_memory="1Gi",
                    env={"EXTRA_ARGS": {"storageNode": "manual", "flag": "value"}},
                )
            ],
        ),
    }
    data.get_one_of_inputs.side_effect = inputs.get
    with patch.object(KubernetesApi, "create_cluster") as create:
        assert CreateK8sVmClusterService()._execute(data, None)
    args = create.call_args.args[0]["componentList"][0]["env"]["EXTRA_ARGS"]
    assert args["flag"] == "value"
    assert args["storageNode"].split(",") == [
        "remote.example.com:8000",
        "remote.example.com:8001",
        "local-vmstorage-0.local-vmstorage-headless.vm-test-10.svc.cluster.local:8401",
        "local-vmstorage-1.local-vmstorage-headless.vm-test-10.svc.cluster.local:8401",
    ]


@pytest.mark.parametrize("scenario", ["bound", "domain", "headless", "unmatched"])
def test_update_storage_ticket_operation_record(bk_admin, batch, scenario):
    query = create_cluster("query", cluster_type=ClusterType.K8sVictoriametricsSelect)
    source = create_cluster("standard")
    previous = create_cluster("previous")
    bound = scenario == "bound"
    nodes = ["unknown.example.com:8001"]
    if scenario == "domain":
        nodes.append(f"{previous.immute_domain}:8000")
    elif scenario == "headless":
        nodes.append("previous-vmstorage-0.previous-vmstorage-headless.vm-test-10.svc.cluster.local:8401")

    def summaries(params, **kwargs):
        cluster = source if params.get("clusterIds") == [source.id] else previous
        return [summary(cluster, enabled=True)]

    batch.side_effect = summaries
    binding = {
        "selectClusterId": 100,
        "storageClusterId": summary(previous)["id"],
        "createdAt": "2026-03-14 19:00:00",
    }
    detail = dict(
        id=100,
        clusterName="query",
        bkBizId=10,
        topoName=QUERY_TOPO_NAME,
        namespace="ns",
        addonInfo=dict(addonType=STORAGE_ADDON_TYPE),
        k8sClusterConfig=dict(clusterName="BCS-A"),
    )
    payload = dict(
        bk_biz_id=10,
        ticket_type=TicketType.K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE,
        remark="修改存储来源集群",
        details=dict(cluster_id=query.id, storage_cluster_ids=[source.id]),
    )
    request = APIRequestFactory().post("/apis/tickets/", payload, format="json")
    force_authenticate(request, user=bk_admin)
    builder = BuilderFactory.registry[TicketType.K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE]
    with (
        patch.object(TicketViewSet, "get_permissions", return_value=[]),
        patch.object(KubernetesApi, "cluster_detail", return_value=detail),
        patch.object(
            KubernetesApi,
            "list_vm_cluster_bindings",
            return_value={"count": int(bound), "result": [binding] if bound else []},
        ),
        patch.object(
            KubernetesApi, "component_config", return_value={"config": {"storageNode": ",".join(nodes)}}
        ) as config,
        patch.object(KubernetesApi, "add_operation_log") as log,
        patch("backend.ticket.builders.common.base.ResourceQueryHelper.search_cc_cloud", return_value={}),
        patch.object(builder, "init_ticket_flows"),
        patch("backend.ticket.views.TicketFlowManager.run_next_flow"),
    ):
        response = TicketViewSet.as_view({"post": "create"})(request)
    assert response.status_code in (200, 201), response.data
    ticket = Ticket.objects.get(id=response.data["id"])
    assert ticket.ticket_type == TicketType.K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE
    assert config.call_count == 1
    expected = [] if scenario == "unmatched" else [{"id": previous.id, "cluster_name": "previous"}]
    assert response.data["details"]["before_storage_clusters"] == expected
    assert response.data["details"]["after_storage_clusters"] == [{"id": source.id, "cluster_name": "standard"}]
    Cluster.objects.filter(id=previous.id).update(name="previous-renamed")
    Cluster.objects.filter(id=source.id).update(name="renamed")
    serializer = BuilderFactory.get_serializer(ticket.ticket_type)
    serializer.context["ticket_bk_biz_id"] = ticket.bk_biz_id
    saved = serializer.to_representation(ticket.details)
    assert saved["before_storage_clusters"] == response.data["details"]["before_storage_clusters"]
    assert saved["after_storage_clusters"] == response.data["details"]["after_storage_clusters"]
    log.assert_called_once()
    record = log.call_args.args[0]
    assert record["ticketId"] == ticket.id and record["clusterName"] == query.name
    with patch.object(KubernetesApi, "cluster_operation_log", return_value={"count": 1, "result": [record]}):
        result = VictoriaMetricsSelectListRetrieveResource.get_operation_log(10, {"limit": 10}, 10, 0)
    row = result.data[0]
    assert row["ticketId"] == ticket.id
    assert row["ticket_status"] == ticket.status
    assert row["ticket_type"] == ticket.ticket_type
    assert row["ticket_type_display"] == "VictoriaMetrics 修改存储来源集群"


def test_legacy_modify_storage_ticket_names():
    first = create_cluster("first")
    second = create_cluster("second")
    serializer = BuilderFactory.get_serializer(TicketType.K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE)
    serializer.context["ticket_bk_biz_id"] = 10
    details = {"cluster_id": 2001, "storage_cluster_ids": [second.id, first.id]}
    result = serializer.to_representation(details)
    assert result["before_storage_clusters"] is None
    assert result["after_storage_clusters"] == [
        {"id": second.id, "cluster_name": "second"},
        {"id": first.id, "cluster_name": "first"},
    ]
    details["before_storage_clusters"] = []
    assert serializer.to_representation(details)["before_storage_clusters"] == []
