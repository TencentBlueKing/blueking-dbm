# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from backend.db_meta.enums import ClusterPhase, ClusterStatus, ClusterType
from backend.flow.engine.bamboo.scene.spider.spider_layer_disaster_recover_flow import (
    TenDBClusterSpiderLayerDisasterRecoverFlow,
)
from backend.flow.engine.bamboo.scene.spider.validate.spider_layer_disaster_recover_validate import (
    PrivilegeRecoveryMode,
    TenDBClusterSpiderLayerDisasterRecoverFlowValidator,
)

VALIDATE_MODULE = "backend.flow.engine.bamboo.scene.spider.validate.spider_layer_disaster_recover_validate"
FLOW_MODULE = "backend.flow.engine.bamboo.scene.spider.spider_layer_disaster_recover_flow"


def _make_cluster(
    cluster_id=1,
    cluster_type=ClusterType.TenDBCluster.value,
    status=ClusterStatus.NORMAL.value,
    phase=ClusterPhase.ONLINE.value,
):
    return SimpleNamespace(
        id=cluster_id,
        bk_biz_id=100,
        bk_cloud_id=0,
        cluster_type=cluster_type,
        status=status,
        phase=phase,
        immute_domain="spider.drtest.db",
    )


def _mock_cluster_queryset(cluster_map):
    def _filter(**kwargs):
        qs = MagicMock()
        qs.first.return_value = cluster_map.get(kwargs.get("id"))
        return qs

    return _filter


class SpiderLayerDisasterRecoverValidateTest(TestCase):
    def test_valid_normal_cluster_passes(self):
        cluster = _make_cluster(status=ClusterStatus.NORMAL.value, phase=ClusterPhase.ONLINE.value)
        with (
            patch(f"{VALIDATE_MODULE}.Cluster.objects.filter", side_effect=_mock_cluster_queryset({1: cluster})),
            patch(f"{VALIDATE_MODULE}.resolve_spider_ctl_ports", return_value=(25000, 26000)),
        ):
            self.assertIsNone(TenDBClusterSpiderLayerDisasterRecoverFlowValidator({"infos": [{"cluster_id": 1}]}))

    def test_abnormal_online_cluster_passes_for_disaster_recover(self):
        cluster = _make_cluster(status=ClusterStatus.ABNORMAL.value, phase=ClusterPhase.ONLINE.value)
        with (
            patch(f"{VALIDATE_MODULE}.Cluster.objects.filter", side_effect=_mock_cluster_queryset({1: cluster})),
            patch(f"{VALIDATE_MODULE}.resolve_spider_ctl_ports", return_value=(25000, 26000)),
        ):
            self.assertIsNone(TenDBClusterSpiderLayerDisasterRecoverFlowValidator({"infos": [{"cluster_id": 1}]}))

    def test_offline_cluster_rejected(self):
        cluster = _make_cluster(phase=ClusterPhase.OFFLINE.value)
        with patch(f"{VALIDATE_MODULE}.Cluster.objects.filter", side_effect=_mock_cluster_queryset({1: cluster})):
            errors = TenDBClusterSpiderLayerDisasterRecoverFlowValidator({"infos": [{"cluster_id": 1}]})
        self.assertIsNotNone(errors)
        self.assertEqual(len(errors), 1)
        self.assertIn(ClusterPhase.OFFLINE.value, errors[0])

    def test_non_tendbcluster_rejected(self):
        cluster = _make_cluster(cluster_type=ClusterType.TenDBHA.value)
        with patch(f"{VALIDATE_MODULE}.Cluster.objects.filter", side_effect=_mock_cluster_queryset({1: cluster})):
            errors = TenDBClusterSpiderLayerDisasterRecoverFlowValidator({"infos": [{"cluster_id": 1}]})
        self.assertIsNotNone(errors)
        self.assertEqual(len(errors), 1)
        self.assertIn("TenDBCluster", errors[0])

    def test_missing_and_duplicate_missing_cluster_ids_do_not_raise(self):
        with patch(f"{VALIDATE_MODULE}.Cluster.objects.filter", side_effect=_mock_cluster_queryset({})):
            errors = TenDBClusterSpiderLayerDisasterRecoverFlowValidator(
                {"infos": [{"cluster_id": 999}, {"cluster_id": 999}]}
            )
        self.assertIsNotNone(errors)
        self.assertTrue(any("999" in msg for msg in errors))
        self.assertEqual(len(errors), 3)

    def test_duplicate_valid_cluster_id_rejected(self):
        cluster = _make_cluster(cluster_id=1)
        with (
            patch(f"{VALIDATE_MODULE}.Cluster.objects.filter", side_effect=_mock_cluster_queryset({1: cluster})),
            patch(f"{VALIDATE_MODULE}.resolve_spider_ctl_ports", return_value=(25000, 26000)),
        ):
            errors = TenDBClusterSpiderLayerDisasterRecoverFlowValidator(
                {"infos": [{"cluster_id": 1}, {"cluster_id": 1}]}
            )
        self.assertIsNotNone(errors)
        self.assertEqual(len(errors), 1)
        self.assertIn("[1]", errors[0])

    def test_invalid_privilege_mode_and_port_error_rejected(self):
        cluster = _make_cluster(cluster_id=1)
        with (
            patch(f"{VALIDATE_MODULE}.Cluster.objects.filter", side_effect=_mock_cluster_queryset({1: cluster})),
            patch(f"{VALIDATE_MODULE}.resolve_spider_ctl_ports", side_effect=ValueError("port error")),
        ):
            errors = TenDBClusterSpiderLayerDisasterRecoverFlowValidator(
                {"infos": [{"cluster_id": 1, "privilege_recovery_mode": "invalid_mode"}]}
            )
        self.assertIsNotNone(errors)
        self.assertEqual(len(errors), 2)
        self.assertIn("port error", errors[0])
        self.assertIn("privilege_recovery_mode", errors[1])

    def test_account_rules_only_mode_passes(self):
        cluster = _make_cluster(cluster_id=1)
        with (
            patch(f"{VALIDATE_MODULE}.Cluster.objects.filter", side_effect=_mock_cluster_queryset({1: cluster})),
            patch(f"{VALIDATE_MODULE}.resolve_spider_ctl_ports", return_value=(25000, 26000)),
        ):
            self.assertIsNone(
                TenDBClusterSpiderLayerDisasterRecoverFlowValidator(
                    {"infos": [{"cluster_id": 1, "privilege_recovery_mode": PrivilegeRecoveryMode.ACCOUNT_RULES_ONLY}]}
                )
            )

    def test_flow_rejects_non_tendbcluster_even_with_explicit_ports(self):
        flow = TenDBClusterSpiderLayerDisasterRecoverFlow(
            "root-1",
            {"uid": "u1", "bk_biz_id": 100, "infos": []},
        )
        non_spider_cluster = _make_cluster(cluster_id=2, cluster_type=ClusterType.TenDBHA.value)
        info = {
            "cluster_id": 2,
            "spider_port": 25000,
            "ctl_port": 26000,
            "spider_master_new_ip_list": [
                {"ip": "127.0.0.11", "bk_cloud_id": 0, "bk_host_id": 1},
                {"ip": "127.0.0.12", "bk_cloud_id": 0, "bk_host_id": 2},
            ],
        }
        with patch(f"{FLOW_MODULE}.Cluster.objects.get", return_value=non_spider_cluster):
            with self.assertRaises(ValueError) as ctx:
                flow._cluster_sub_flow(info)
        self.assertIn(ClusterType.TenDBHA.value, str(ctx.exception))
