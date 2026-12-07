from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.components import KubernetesApi
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.db_proxy.models import ClusterExtension
from backend.db_services.kubernetes.resources.query import KubernetesBaseListRetrieveResource
from backend.db_services.kubernetes.victoriametrics.victoriametricscluster.query import (
    VictoriaMetricsClusterListRetrieveResource,
)
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.query import (
    VictoriaMetricsSelectListRetrieveResource,
)
from backend.flow.plugins.components.collections.k8s_vm.expose_k8s_vm_vmselect_service import (
    ExposeK8sVmVmselectServiceService,
)
from backend.flow.utils.k8s_db.vm.k8s_vm_db_meta import VmDBMeta


@pytest.mark.django_db
@pytest.mark.parametrize(
    "cluster_type, resource, vip",
    [
        (ClusterType.K8sVictoriametricsCluster, VictoriaMetricsClusterListRetrieveResource, "vm-clb.example.com"),
        (ClusterType.K8sVictoriametricsSelect, VictoriaMetricsSelectListRetrieveResource, ["", "vm-clb.example.com"]),
    ],
)
def test_vm_web_ui_lifecycle(cluster_type, resource, vip):
    cluster = Cluster.objects.create(
        name="test-vm", immute_domain="vm.example.com", bk_biz_id=10, cluster_type=cluster_type
    )
    trans_data = SimpleNamespace(
        clb_id="clb-1", namespace="vm", cluster_id=cluster.id, clb_detail={"LoadBalancerVips": vip}
    )
    data = MagicMock()
    data.outputs = {"trans_data": trans_data, "attempt": 0, "max_retries": 3}
    data.get_one_of_inputs.return_value = {
        "k8s_cluster_name": "test",
        "cluster_name": cluster.name,
        "created_by": "tester",
        "bk_cloud_id": 0,
    }
    service = ExposeK8sVmVmselectServiceService()
    with patch.object(KubernetesApi, "expose_ports", side_effect=[None, True, True]), patch.object(
        service, "finish_schedule"
    ):
        assert service._schedule(data, None)
        assert not ClusterExtension.objects.filter(cluster_name=cluster.name).exists()
        assert service._schedule(data, None)
        assert service._schedule(data, None)

    extension = ClusterExtension.objects.get(cluster_name=cluster.name)
    assert (extension.ip, extension.port, extension.is_flush) == ("vm-clb.example.com", "8481", False)
    with patch("backend.db_proxy.models.SystemSettings.get_setting_value", return_value={}):
        extension.save_access_url("proxy.example.com")
    with patch.object(KubernetesBaseListRetrieveResource, "_to_cluster_representation", return_value={}):
        entry = resource._to_cluster_representation(cluster, [], {}, {}, {}, {}, {}, {}, {})
    assert entry["access_url"] == "http://proxy.example.com/10/vm/test-vm/vm_web_ui/select/0/vmui/"

    VmDBMeta({"cluster_id": cluster.id}).k8s_victoriametrics_destroy()
    extension.refresh_from_db()
    assert extension.is_deleted and not extension.is_flush
    assert ClusterExtension.get_cluster_service_url(cluster) == ""
