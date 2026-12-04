# -*- coding: utf-8 -*-
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from backend.configuration.constants import DBType
from backend.db_proxy.constants import ClusterServiceType
from backend.flow.consts import DEFAULT_QDRANT_PORT
from backend.flow.plugins.components.collections.qdrant import expose_k8s_qdrant_service as mod


class FakeData:
    def __init__(self, trans_data, global_data):
        self.outputs = {"trans_data": trans_data, "attempt": 0, "max_retries": 3}
        self.global_data = global_data

    def get_one_of_inputs(self, key):
        return self.global_data if key == "global_data" else None


def test_schedule_records_qdrant_web_ui_extension_after_expose_succeeds():
    trans_data = SimpleNamespace(
        clb_id="clb-1",
        namespace="qdrant",
        cluster_id=123,
        clb_detail={"LoadBalancerVips": ["qdrant-clb.example.com"]},
    )
    global_data = {
        "k8s_cluster_name": "bcs-test",
        "cluster_name": "bkop-alex-1",
        "bk_cloud_id": 0,
        "creator": "tester",
    }
    data = FakeData(trans_data, global_data)
    service = mod.ExposeK8sQdrantServiceService()
    service.finish_schedule = MagicMock()

    with (
        patch.object(mod.KubernetesApi, "expose_ports", return_value={"result": True}) as expose_ports,
        patch.object(mod.Cluster.objects, "select_for_update") as select_for_update,
        patch.object(mod.ClusterExtension.objects, "update_or_create") as update_or_create,
        patch.object(mod, "atomic", return_value=nullcontext()),
    ):
        select_for_update.return_value.get.return_value = SimpleNamespace(bk_biz_id=10, name="bkop-alex-1")
        assert service._schedule(data, None) is True

    params = expose_ports.call_args.args[0]
    assert params["service"]["ports"] == [DEFAULT_QDRANT_PORT, 6334]
    assert params["service"]["name"] == "qdrant-clb"
    update_or_create.assert_called_once_with(
        bk_biz_id=10,
        db_type=DBType.K8sQdrant,
        cluster_name="bkop-alex-1",
        service_type=ClusterServiceType.QDRANT_WEB_UI,
        is_deleted=False,
        defaults={
            "bk_cloud_id": 0,
            "ip": "qdrant-clb.example.com",
            "port": str(DEFAULT_QDRANT_PORT),
            "is_flush": False,
        },
    )
    service.finish_schedule.assert_called_once_with()
