# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from backend.db_meta.enums import ClusterPhase, ClusterStatus, ClusterTenDBClusterStatusFlag, ClusterType
from backend.flow.engine.bamboo.scene.spider.validate.spider_layer_disaster_recover_validate import (
    TenDBClusterSpiderLayerDisasterRecoverFlowValidator,
)
from backend.ticket.builders.tendbcluster.tendb_spider_layer_disaster_recover import (
    SpiderLayerDisasterRecoverDetailSerializer,
    SpiderLayerDisasterRecoverFlowBuilder,
)
from backend.ticket.constants import TicketType
from backend.ticket.exceptions import TicketParamsVerifyException

VALIDATE_MODULE = "backend.flow.engine.bamboo.scene.spider.validate.spider_layer_disaster_recover_validate"
MYSQL_BASE_MODULE = "backend.ticket.builders.mysql.base"
COMMON_BASE_MODULE = "backend.ticket.builders.common.base"


def _payload(cluster_id=1):
    return {
        "ip_source": "resource_pool",
        "infos": [
            {
                "cluster_id": cluster_id,
                "resource_spec": {"spider_master_new_ip_list": {"spec_id": 1, "count": 2}},
                "old_nodes": {
                    "proxy": [
                        {"bk_cloud_id": 0, "ip": "127.0.0.21", "bk_host_id": 21},
                        {"bk_cloud_id": 0, "ip": "127.0.0.22", "bk_host_id": 22},
                    ]
                },
            }
        ],
    }


def _mock_cluster_filter(cluster):
    qs = MagicMock()
    qs.first.return_value = cluster
    qs.values_list.return_value = [cluster.bk_biz_id]
    qs.__iter__.return_value = iter([cluster])
    return qs


class SpiderLayerDisasterRecoverBuilderTest(TestCase):
    def test_builder_wires_validator(self):
        self.assertIs(
            SpiderLayerDisasterRecoverFlowBuilder.validator,
            TenDBClusterSpiderLayerDisasterRecoverFlowValidator,
        )

    def test_serializer_accepts_abnormal_spider_unavailable_cluster(self):
        cluster = SimpleNamespace(
            id=1,
            bk_biz_id=100,
            cluster_type=ClusterType.TenDBCluster.value,
            status=ClusterStatus.ABNORMAL.value,
            phase=ClusterPhase.ONLINE.value,
            status_flag=ClusterTenDBClusterStatusFlag.SpiderUnavailable,
            immute_domain="spider.drtest.db",
        )
        serializer = SpiderLayerDisasterRecoverDetailSerializer(
            data=_payload(cluster_id=1),
            context={"ticket_type": TicketType.TENDBCLUSTER_SPIDER_LAYER_DR.value, "bk_biz_id": 100},
        )
        app_qs = MagicMock()
        app_qs.exists.return_value = True
        with (
            patch(f"{COMMON_BASE_MODULE}.Cluster.objects.filter", return_value=_mock_cluster_filter(cluster)),
            patch(f"{COMMON_BASE_MODULE}.AppCache.objects.filter", return_value=app_qs),
            patch(f"{MYSQL_BASE_MODULE}.Cluster.objects.filter", return_value=_mock_cluster_filter(cluster)),
            patch(f"{VALIDATE_MODULE}.Cluster.objects.filter", return_value=_mock_cluster_filter(cluster)),
            patch(f"{VALIDATE_MODULE}.resolve_spider_ctl_ports", return_value=(25000, 26000)),
        ):
            self.assertTrue(serializer.is_valid(raise_exception=True))

    def test_serializer_rejects_non_tendbcluster_via_validator(self):
        cluster = SimpleNamespace(
            id=2,
            bk_biz_id=100,
            cluster_type=ClusterType.TenDBHA.value,
            status=ClusterStatus.NORMAL.value,
            phase=ClusterPhase.ONLINE.value,
            status_flag=0,
            immute_domain="ha.drtest.db",
        )
        serializer = SpiderLayerDisasterRecoverDetailSerializer(
            data=_payload(cluster_id=2),
            context={"ticket_type": TicketType.TENDBCLUSTER_SPIDER_LAYER_DR.value, "bk_biz_id": 100},
        )
        app_qs = MagicMock()
        app_qs.exists.return_value = True
        with (
            patch(f"{COMMON_BASE_MODULE}.Cluster.objects.filter", return_value=_mock_cluster_filter(cluster)),
            patch(f"{COMMON_BASE_MODULE}.AppCache.objects.filter", return_value=app_qs),
            patch(f"{MYSQL_BASE_MODULE}.Cluster.objects.filter", return_value=_mock_cluster_filter(cluster)),
            patch(f"{VALIDATE_MODULE}.Cluster.objects.filter", return_value=_mock_cluster_filter(cluster)),
        ):
            with self.assertRaises(TicketParamsVerifyException):
                serializer.is_valid(raise_exception=True)
