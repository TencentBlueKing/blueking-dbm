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
from unittest.mock import MagicMock

import pytest

from backend.db_meta.enums import ClusterType
from backend.db_services.redis.metrics import MetricsAggregationLevel, MetricSeries, MetricsInstanceRole, MetricType


def _cluster(domain: str, cluster_type: str, cid: int = 1):
    return SimpleNamespace(id=cid, immute_domain=domain, cluster_type=cluster_type)


def _ms(raw_series: dict) -> MetricSeries:
    return MetricSeries(aggregation_level=MetricsAggregationLevel.CLUSTER, raw_series=raw_series)


class TestHostAggregation:
    def test_aggregates_instances_on_same_ip_and_keeps_buckets_sorted(self, skew_fetcher_mod):
        inst = {
            "1.1.1.1:30000": [[100.0, 1800.0], [110.0, 1200.0]],
            "1.1.1.1:30001": [[200.0, 1800.0], [220.0, 1200.0]],
            "2.2.2.2:30000": [[50.0, 1200.0]],
        }
        host = skew_fetcher_mod.aggregate_instance_series_to_host(inst, step_seconds=600)
        assert host["1.1.1.1"] == [[330.0, 1200.0], [300.0, 1800.0]]
        assert host["2.2.2.2"] == [[50.0, 1200.0]]


class TestRedisSkewMetricsFetcher:
    def test_twemproxy_memory_batch_reuses_instance_series_and_never_queries_slave(
        self, skew_fetcher_mod, skew_config_mod
    ):
        cfg = skew_config_mod.RedisSkewCheckConfig(query_window_hours=24, query_step_seconds=600)
        c1 = _cluster("mem1.test.db", ClusterType.TendisTwemproxyRedisInstance.value, 1)

        def _query_side_effect(*, metric_type, instance_role, **_kwargs):
            if metric_type == MetricType.CAPACITY and instance_role == MetricsInstanceRole.MASTER:
                return {
                    "mem1.test.db": _ms(
                        {
                            "used@1.1.1.1:30000": [[10.0, 1200.0]],
                            "used@1.1.1.1:30001": [[20.0, 1200.0]],
                            "total@1.1.1.1:30000": [[50.0, 1200.0]],
                            "total@1.1.1.1:30001": [[50.0, 1200.0]],
                        }
                    )
                }, []
            if metric_type == MetricType.QPS and instance_role == MetricsInstanceRole.MASTER:
                return {
                    "mem1.test.db": _ms(
                        {
                            "1.1.1.1:30000": [[1000.0, 1200.0]],
                            "1.1.1.1:30001": [[1500.0, 1200.0]],
                        }
                    )
                }, []
            return {}, []

        svc = MagicMock()
        svc.query_metrics.side_effect = _query_side_effect

        fetcher = skew_fetcher_mod.RedisSkewMetricsFetcher(cfg, query_service=svc)
        batch_data = fetcher.fetch_batch([c1], now_ts=1700000000)

        # Verify no query ever used redis_slave and every query passed slimit=2000
        roles_queried = [call.kwargs["instance_role"] for call in svc.query_metrics.call_args_list]
        assert MetricsInstanceRole.SLAVE not in roles_queried
        assert all(call.kwargs.get("slimit") == 2000 for call in svc.query_metrics.call_args_list)

        # Verify Twemproxy DID query proxy INSTANCE_CPU_USAGE
        proxy_metrics = {
            call.kwargs["metric_type"]
            for call in svc.query_metrics.call_args_list
            if call.kwargs["instance_role"] == MetricsInstanceRole.PROXY
        }
        assert MetricType.INSTANCE_CPU_USAGE in proxy_metrics

        # Verify host memory and host QPS were aggregated from instance series without extra queries
        m = batch_data["mem1.test.db"]
        assert m.backend_host_used_bytes == {"1.1.1.1": [[30.0, 1200.0]]}
        assert m.backend_host_total_bytes == {"1.1.1.1": [[100.0, 1200.0]]}
        assert m.backend_host_qps == {"1.1.1.1": [[2500.0, 1200.0]]}

    def test_predixy_cluster_skips_proxy_instance_cpu_usage(self, skew_fetcher_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        c1 = _cluster("predixy.test.db", ClusterType.TendisPredixyRedisCluster.value, 2)
        svc = MagicMock()
        svc.query_metrics.return_value = ({}, [])

        fetcher = skew_fetcher_mod.RedisSkewMetricsFetcher(cfg, query_service=svc)
        fetcher.fetch_batch([c1], now_ts=1700000000)

        proxy_metrics = {
            call.kwargs["metric_type"]
            for call in svc.query_metrics.call_args_list
            if call.kwargs["instance_role"] == MetricsInstanceRole.PROXY
        }
        assert MetricType.INSTANCE_CPU_USAGE not in proxy_metrics
        assert proxy_metrics == {
            MetricType.CONNECTIONS,
            MetricType.QPS,
            MetricType.CPU_USAGE,
            MetricType.HOST_LATENCY,
        }

    def test_disk_cluster_gracefully_falls_back_when_rocksdb_empty(self, skew_fetcher_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        c1 = _cluster("ssd.test.db", ClusterType.TwemproxyTendisSSDInstance.value, 3)

        def _query_side_effect(*, metric_type, instance_role, **_kwargs):
            if metric_type == MetricType.CAPACITY and instance_role == MetricsInstanceRole.MASTER:
                return {
                    "ssd.test.db": _ms(
                        {
                            "used@1.1.1.1@/data": [[500.0, 1200.0]],
                            "total@1.1.1.1@/data": [[1000.0, 1200.0]],
                        }
                    )
                }, []
            if metric_type == MetricType.ROCKSDB_DATA_SIZE:
                return {}, [{"error": "empty_series", "detail": {"error": "empty_series"}}]
            return {}, []

        svc = MagicMock()
        svc.query_metrics.side_effect = _query_side_effect

        fetcher = skew_fetcher_mod.RedisSkewMetricsFetcher(cfg, query_service=svc)
        batch_data = fetcher.fetch_batch([c1], now_ts=1700000000)

        m = batch_data["ssd.test.db"]
        assert m.is_disk_cluster is True
        assert m.backend_host_used_bytes == {"1.1.1.1@/data": [[500.0, 1200.0]]}
        assert m.backend_instance_used_bytes == {}

    def test_retryable_bkmonitor_error_raises_for_requeue(self, skew_fetcher_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        c1 = _cluster("err.test.db", ClusterType.TendisTwemproxyRedisInstance.value, 4)
        svc = MagicMock()
        svc.query_metrics.return_value = (
            {},
            [
                {
                    "cluster_type": ClusterType.TendisTwemproxyRedisInstance.value,
                    "error": "Failed to query metrics",
                    "detail": {"error": "internal metrics query failed", "retryable": True},
                }
            ],
        )

        fetcher = skew_fetcher_mod.RedisSkewMetricsFetcher(cfg, query_service=svc)
        with pytest.raises(skew_fetcher_mod.RetryableBKMonitorError):
            fetcher.fetch_batch([c1], now_ts=1700000000)
        # Should abort immediately on first retryable error without burning more queries
        assert svc.query_metrics.call_count == 1

    def test_logs_warning_when_returned_series_reaches_slimit(self, skew_fetcher_mod, skew_config_mod, caplog):
        import logging

        cfg = skew_config_mod.RedisSkewCheckConfig()
        c1 = _cluster("big.test.db", ClusterType.TendisTwemproxyRedisInstance.value, 5)
        svc = MagicMock()
        svc.query_metrics.return_value = (
            {
                "big.test.db": _ms(
                    {
                        "used@1.1.1.1:30000": [[10.0, 1200.0]],
                        "total@1.1.1.1:30000": [[50.0, 1200.0]],
                        "available@1.1.1.1:30000": [[40.0, 1200.0]],
                    }
                )
            },
            [],
        )

        fetcher = skew_fetcher_mod.RedisSkewMetricsFetcher(cfg, query_service=svc, slimit=3)
        with caplog.at_level(logging.WARNING, logger="root"):
            fetcher.fetch_batch([c1], now_ts=1700000000)

        assert any("reaching slimit=3" in rec.message for rec in caplog.records)
