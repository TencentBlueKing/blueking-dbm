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
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.utils import timezone

from backend.db_meta.enums import ClusterPhase, ClusterType
from backend.db_periodic_task.dispatch.bkmonitor_queue import BKMonitorQueue
from backend.db_periodic_task.dispatch.outcomes import DispatchOutcome, DispatchOutcomeType
from backend.db_periodic_task.dispatch.registry import DISPATCH_REGISTRY
from backend.db_report.enums import ReportStateType
from backend.db_report.portrait.redis_dimensions import RedisPortraitDimensionCode

GB = 1024**3
BASE_TS = 1700000000


def _const(val, count=20, step=600):
    return [[float(val), float(BASE_TS + i * step)] for i in range(count)]


def _spike(base_val, spike_val, indices, count=20, step=600):
    s = set(indices)
    return [[float(spike_val if i in s else base_val), float(BASE_TS + i * step)] for i in range(count)]


def _fake_cluster(cid=1, domain="c1.test.db", ctype=ClusterType.TendisTwemproxyRedisInstance.value):
    return SimpleNamespace(
        id=cid,
        immute_domain=domain,
        cluster_type=ctype,
        bk_biz_id=1001,
        bk_cloud_id=0,
        phase=ClusterPhase.ONLINE.value,
        create_at=timezone.now() - timedelta(days=30),
    )


class TestCheckRedisSkewTaskRegistration:
    def test_registered_on_bkmonitor_queue(self, skew_task_mod):
        cls = skew_task_mod.CheckRedisSkewTask
        assert cls.queue_cls is BKMonitorQueue
        assert cls.namespace == "bkmonitor"
        assert cls.task_key == "redis.skew_check"
        assert DISPATCH_REGISTRY["redis.skew_check"] is cls


class TestCheckRedisSkewTaskExecution:
    def test_skips_when_all_clusters_became_busy_in_queue(self, skew_task_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig(enabled=True)
        task = skew_task_mod.CheckRedisSkewTask(config=cfg)
        c1 = _fake_cluster(1, "busy.test.db")

        with patch.object(skew_task_mod.Cluster.objects, "filter", return_value=[c1]), patch.object(
            skew_task_mod, "get_busy_cluster_ids", return_value={1}
        ), patch.object(skew_task_mod, "RedisSkewMetricsFetcher") as mock_fetcher:
            outcome = task.execute(
                {"work_item_id": "skew:20261225:TwemproxyRedisInstance:0", "report_day": 20261225, "cluster_ids": [1]}
            )

        assert outcome.outcome == DispatchOutcomeType.SKIPPED
        mock_fetcher.assert_not_called()

    def test_requeues_on_retryable_bkmonitor_error(self, skew_task_mod, skew_config_mod, skew_fetcher_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig(enabled=True, requeue_cooldown_seconds=90)
        task = skew_task_mod.CheckRedisSkewTask(config=cfg)
        c1 = _fake_cluster(1, "c1.test.db")

        fetcher_inst = MagicMock()
        fetcher_inst.fetch_batch.side_effect = skew_fetcher_mod.RetryableBKMonitorError("429 too many requests")

        with patch.object(skew_task_mod.Cluster.objects, "filter", return_value=[c1]), patch.object(
            skew_task_mod, "get_busy_cluster_ids", return_value=set()
        ), patch.object(skew_task_mod, "RedisSkewMetricsFetcher", return_value=fetcher_inst):
            outcome = task.execute(
                {"work_item_id": "skew:20261225:TwemproxyRedisInstance:0", "report_day": 20261225, "cluster_ids": [1]}
            )

        assert outcome.outcome == DispatchOutcomeType.REQUEUED
        assert outcome.should_requeue is True
        assert outcome.requeue_cooldown_seconds == 90
        assert outcome.exhausted_outcome == DispatchOutcomeType.REQUEUE_EXHAUSTED
        assert BKMonitorQueue.is_congestion_outcome(outcome.outcome) is True

    def test_persists_all_three_subtypes_and_ingests_portrait(self, skew_task_mod, skew_config_mod, skew_fetcher_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig(enabled=True)
        task = skew_task_mod.CheckRedisSkewTask(config=cfg)
        c1 = _fake_cluster(1, "c1.test.db")

        metrics = skew_fetcher_mod.ClusterSkewMetrics(
            cluster_domain="c1.test.db",
            cluster_type=c1.cluster_type,
            is_disk_cluster=False,
            has_proxy=True,
            backend_instance_used_bytes={
                "1.1.1.1:30000": _const(10 * GB, count=6),
                "2.2.2.2:30000": _const(10 * GB, count=6),
                "3.3.3.3:30000": _const(32 * GB, count=6),  # ABNORMAL data skew
            },
            backend_instance_total_bytes={
                "1.1.1.1:30000": _const(40 * GB, count=6),
                "2.2.2.2:30000": _const(40 * GB, count=6),
                "3.3.3.3:30000": _const(40 * GB, count=6),
            },
            backend_qps={
                "1.1.1.1:30000": _const(2000.0, count=20),
                "2.2.2.2:30000": _const(2000.0, count=20),
                "3.3.3.3:30000": _const(2100.0, count=20),  # NORMAL load
            },
            backend_instance_cpu={
                "1.1.1.1:30000": _const(30.0, count=20),
                "2.2.2.2:30000": _const(30.0, count=20),
                "3.3.3.3:30000": _const(32.0, count=20),
            },
            proxy_connections={
                "1.1.1.1:50000": _const(1000.0, count=20),
                "2.2.2.2:50000": _const(1000.0, count=20),
                "3.3.3.3:50000": _spike(1000.0, 4000.0, [0, 1, 2, 3], count=20),  # WARNING proxy skew
            },
            proxy_qps={
                "1.1.1.1:50000": _const(3000.0, count=20),
                "2.2.2.2:50000": _const(3000.0, count=20),
                "3.3.3.3:50000": _const(3100.0, count=20),
            },
        )
        fetcher_inst = MagicMock()
        fetcher_inst.fetch_batch.return_value = {"c1.test.db": metrics}

        written_rows = []

        def _fake_write_batch(rows):
            objs = [SimpleNamespace(**row) for row in rows]
            written_rows.extend(objs)
            return objs

        writer_inst = MagicMock()
        writer_inst.write_redis_reports.side_effect = _fake_write_batch

        with patch.object(skew_task_mod.Cluster.objects, "filter", return_value=[c1]), patch.object(
            skew_task_mod, "get_busy_cluster_ids", return_value=set()
        ), patch.object(skew_task_mod, "RedisSkewMetricsFetcher", return_value=fetcher_inst), patch.object(
            skew_task_mod, "RedisReportWriter", return_value=writer_inst
        ), patch.object(
            skew_task_mod, "ingest_daily_cluster_rows"
        ) as mock_ingest:
            outcome = task.execute(
                {"work_item_id": "skew:20261225:TwemproxyRedisInstance:0", "report_day": 20261225, "cluster_ids": [1]}
            )

        assert outcome.outcome == DispatchOutcomeType.SUCCESS
        writer_inst.write_redis_reports.assert_called_once()
        writer_inst.write_redis_report.assert_not_called()
        by_subtype = {r.subtype: r for r in written_rows}
        assert set(by_subtype.keys()) == {"backend_data_skew", "backend_load_skew", "proxy_load_skew"}
        assert by_subtype["backend_data_skew"].state == ReportStateType.ABNORMAL.value
        assert by_subtype["backend_load_skew"].state == ReportStateType.NORMAL.value
        assert by_subtype["proxy_load_skew"].state == ReportStateType.WARNING.value

        mock_ingest.assert_called_once()
        ingest_kwargs = mock_ingest.call_args.kwargs
        assert ingest_kwargs["dimension"] == RedisPortraitDimensionCode.LOAD_CAPACITY
        assert set(ingest_kwargs["prefix_by_subtype"].keys()) == {
            "backend_data_skew",
            "backend_load_skew",
            "proxy_load_skew",
        }

    def test_portrait_ingestion_failure_is_fail_open(self, skew_task_mod, skew_config_mod, skew_fetcher_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig(enabled=True)
        task = skew_task_mod.CheckRedisSkewTask(config=cfg)
        c1 = _fake_cluster(1, "c1.test.db")

        metrics = skew_fetcher_mod.ClusterSkewMetrics(
            cluster_domain="c1.test.db",
            cluster_type=c1.cluster_type,
            is_disk_cluster=False,
            has_proxy=False,
            backend_instance_used_bytes={
                "1.1.1.1:30000": _const(10 * GB, count=6),
                "2.2.2.2:30000": _const(10 * GB, count=6),
            },
            backend_instance_total_bytes={
                "1.1.1.1:30000": _const(40 * GB, count=6),
                "2.2.2.2:30000": _const(40 * GB, count=6),
            },
        )
        fetcher_inst = MagicMock()
        fetcher_inst.fetch_batch.return_value = {"c1.test.db": metrics}
        writer_inst = MagicMock()
        writer_inst.write_redis_reports.return_value = [SimpleNamespace(subtype="backend_data_skew")]

        with patch.object(skew_task_mod.Cluster.objects, "filter", return_value=[c1]), patch.object(
            skew_task_mod, "get_busy_cluster_ids", return_value=set()
        ), patch.object(skew_task_mod, "RedisSkewMetricsFetcher", return_value=fetcher_inst), patch.object(
            skew_task_mod, "RedisReportWriter", return_value=writer_inst
        ), patch.object(
            skew_task_mod, "ingest_daily_cluster_rows", side_effect=RuntimeError("portrait db down")
        ):
            outcome = task.execute(
                {"work_item_id": "skew:20261225:TwemproxyRedisInstance:0", "report_day": 20261225, "cluster_ids": [1]}
            )

        assert outcome.outcome == DispatchOutcomeType.SUCCESS
        assert writer_inst.write_redis_reports.call_count == 1

    def test_execute_time_rechecks_configured_cluster_types(self, skew_task_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig(
            enabled=True,
            cluster_types=[ClusterType.TendisPredixyRedisCluster.value],
        )
        task = skew_task_mod.CheckRedisSkewTask(config=cfg)
        # Queued cluster has a cluster_type no longer in config.cluster_types
        c1 = _fake_cluster(1, "twem.test.db", ctype=ClusterType.TendisTwemproxyRedisInstance.value)

        with patch.object(skew_task_mod.Cluster.objects, "filter", return_value=[c1]), patch.object(
            skew_task_mod, "get_busy_cluster_ids", return_value=set()
        ), patch.object(skew_task_mod, "RedisSkewMetricsFetcher") as mock_fetcher:
            outcome = task.execute(
                {"work_item_id": "skew:20261225:TwemproxyRedisInstance:0", "report_day": 20261225, "cluster_ids": [1]}
            )

        assert outcome.outcome == DispatchOutcomeType.SKIPPED
        mock_fetcher.assert_not_called()


class TestDailyProducer:
    def test_disabled_producer_submits_nothing(self, skew_task_mod, skew_config_mod):
        fake_task = MagicMock()
        fake_task.task_key = "redis.skew_check"
        fake_task.config = skew_config_mod.RedisSkewCheckConfig(enabled=False)

        assert skew_task_mod.produce_redis_skew_check(task_cls=lambda: fake_task) == 0
        fake_task.submit.assert_not_called()

    def test_enabled_producer_spreads_batches_and_logs_rejection_breakdown(
        self, skew_task_mod, skew_config_mod, caplog
    ):
        import logging

        fake_task = MagicMock()
        fake_task.task_key = "redis.skew_check"
        fake_task.config = skew_config_mod.RedisSkewCheckConfig(enabled=True, produce_spread_window_seconds=3600)
        fake_task.submit.return_value = [
            DispatchOutcome(outcome=DispatchOutcomeType.ENQUEUED),
            DispatchOutcome(outcome=DispatchOutcomeType.ENQUEUE_DUPLICATE),
            DispatchOutcome(outcome=DispatchOutcomeType.ENQUEUE_CAPACITY_REJECTED),
        ]

        selector_inst = MagicMock()
        selector_inst.select_batches.return_value = [
            {"work_item_id": "skew:20261225:TwemproxyRedisInstance:0", "cluster_ids": [1]},
            {"work_item_id": "skew:20261225:TwemproxyRedisInstance:1", "cluster_ids": [2]},
            {"work_item_id": "skew:20261225:TwemproxyRedisInstance:2", "cluster_ids": [3]},
        ]

        with patch.object(skew_task_mod, "RedisSkewClusterSelector", return_value=selector_inst), caplog.at_level(
            logging.WARNING, logger="root"
        ):
            enqueued = skew_task_mod.produce_redis_skew_check(task_cls=lambda: fake_task)

        assert enqueued == 1
        fake_task.submit.assert_called_once()
        assert fake_task.submit.call_args.kwargs["ready_at"] is not None
        warning_msgs = [rec.message for rec in caplog.records if rec.levelno == logging.WARNING]
        assert any(
            "rejected=" in msg
            and DispatchOutcomeType.ENQUEUE_DUPLICATE.value in msg
            and DispatchOutcomeType.ENQUEUE_CAPACITY_REJECTED.value in msg
            for msg in warning_msgs
        )
