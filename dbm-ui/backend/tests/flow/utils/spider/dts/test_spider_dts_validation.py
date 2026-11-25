# -*- coding: utf-8 -*-
"""Parity tests for shared TenDBCluster DTS validation between serializer and flow."""
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase
from rest_framework import serializers

from backend.db_meta.enums import ClusterType
from backend.flow.utils.mysql.dts.constants import FullLoadEngine
from backend.flow.utils.mysql.dts.migrate_plan import (
    DtsMigratePlan,
    DtsTaskConfig,
    DtsTaskSpec,
    MyloaderSpec,
    SourceSpec,
    SyncScope,
)
from backend.flow.utils.spider.dts.constants import CLUSTER_TO_CLUSTER_SHARD_MODE, CLUSTER_TO_CLUSTER_TASK_MODE
from backend.flow.utils.spider.dts.plan_builder import _force_task_config, validate_task_config
from backend.flow.utils.spider.dts.shard_helper import validate_source_has_spider_master
from backend.ticket.builders.tendbcluster.tendb_dts_data_migrate import (
    _validate_cluster_types_and_shards,
    _validate_task_config_contract,
)


def _make_plan(cfg: DtsTaskConfig) -> DtsMigratePlan:
    source = SourceSpec(cluster_id=101, source_name="src-1", sync_scope=SyncScope())
    spec = DtsTaskSpec(task_name="task-1", target_cluster_id=202, sources=[source], dts_task_config=cfg)
    return DtsMigratePlan(
        topology="cluster_to_cluster",
        migrate_type="cluster_to_cluster",
        dts_cluster_id=1,
        dts_lifecycle="use_existing",
        auto_deploy_dts=False,
        deploy_subflow_inp=None,
        cleanup_after_migrate=False,
        recycle_dts_hosts=False,
        dts_task_config=cfg,
        task_specs=[spec],
        worker_count_required=1,
    )


def _make_cluster(cluster_id: int, has_spider_master: bool) -> MagicMock:
    cluster = MagicMock()
    cluster.id = cluster_id
    cluster.cluster_type = ClusterType.TenDBCluster.value
    cluster.proxyinstance_set.filter.return_value.exists.return_value = has_spider_master
    return cluster


class SpiderDtsSharedValidationTest(SimpleTestCase):
    def test_invalid_task_configs_rejected_by_both_serializer_and_flow(self):
        invalid_configs = [
            DtsTaskConfig(task_mode="incr"),
            DtsTaskConfig(full_load_engine=FullLoadEngine.MYLOADER.value),
            DtsTaskConfig(shard_mode="optimistic"),
            DtsTaskConfig(myloader=MyloaderSpec(backup_id="bk-1")),
        ]
        for cfg in invalid_configs:
            with self.subTest(cfg=cfg):
                with self.assertRaises(ValueError):
                    validate_task_config(cfg)
                with self.assertRaises(ValueError):
                    _force_task_config(_make_plan(cfg))
                with self.assertRaises(serializers.ValidationError) as ctx:
                    _validate_task_config_contract(_make_plan(cfg), "infos[0]")
                self.assertTrue(str(ctx.exception.detail[0]).startswith("infos[0] "))

    def test_force_task_config_writes_fixed_values_for_valid_plan(self):
        plan = _make_plan(DtsTaskConfig())
        _validate_task_config_contract(plan, "migrate")
        _force_task_config(plan)

        for cfg in (plan.dts_task_config, plan.task_specs[0].dts_task_config):
            self.assertEqual(cfg.task_mode, CLUSTER_TO_CLUSTER_TASK_MODE)
            self.assertEqual(cfg.full_load_engine, FullLoadEngine.BUILTIN.value)
            self.assertEqual(cfg.shard_mode, CLUSTER_TO_CLUSTER_SHARD_MODE)

    @patch("backend.ticket.builders.tendbcluster.tendb_dts_data_migrate.validate_shard_topology", return_value=2)
    @patch("backend.ticket.builders.tendbcluster.tendb_dts_data_migrate.Cluster.objects.filter")
    def test_missing_spider_master_rejected_by_both_serializer_and_flow(self, mock_filter, _mock_topology):
        src_cluster = _make_cluster(101, has_spider_master=False)
        dst_cluster = _make_cluster(202, has_spider_master=False)
        mock_filter.return_value = [src_cluster, dst_cluster]

        with self.assertRaises(ValueError):
            validate_source_has_spider_master(src_cluster)

        plan = _make_plan(DtsTaskConfig())
        with self.assertRaises(serializers.ValidationError) as ctx:
            _validate_cluster_types_and_shards(plan, "infos[0]")
        self.assertTrue(str(ctx.exception.detail[0]).startswith("infos[0] "))
