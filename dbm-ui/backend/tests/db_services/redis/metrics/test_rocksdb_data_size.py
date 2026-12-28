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
import pytest

from backend.db_meta.enums import ClusterType
from backend.db_services.redis.metrics.constants import METRIC_REGISTRY, TREND_UNIT_BY_METRIC_KEY
from backend.db_services.redis.metrics.enums import (
    MetricsAggregationLevel,
    MetricsGroupBy,
    MetricsInstanceRole,
    MetricType,
)
from backend.db_services.redis.metrics.models import MetricsQueryParams
from backend.db_services.redis.metrics.query_service import RedisMetricsQueryService
from backend.db_services.redis.metrics.utils import explain_missing_metric_key, resolve_metric_key


@pytest.fixture
def svc():
    return RedisMetricsQueryService()


class TestRocksDBDataSizeRegistry:
    def test_registry_and_trend_unit_present(self):
        for key in ("redis_rocksdb_data_size_ssd", "redis_rocksdb_data_size_tendisplus"):
            assert key in METRIC_REGISTRY
            assert TREND_UNIT_BY_METRIC_KEY[key] == "bytes/min"

    @pytest.mark.parametrize(
        "cluster_type,role,expected",
        [
            (
                ClusterType.TwemproxyTendisSSDInstance.value,
                MetricsInstanceRole.MASTER,
                "redis_rocksdb_data_size_ssd",
            ),
            (
                ClusterType.TendisTendisSSDInstance.value,
                MetricsInstanceRole.MASTER,
                "redis_rocksdb_data_size_ssd",
            ),
            (
                ClusterType.TendisPredixyTendisplusCluster.value,
                MetricsInstanceRole.MASTER,
                "redis_rocksdb_data_size_tendisplus",
            ),
            (
                ClusterType.TendisPredixyTendisplusInstance.value,
                MetricsInstanceRole.MASTER,
                "redis_rocksdb_data_size_tendisplus",
            ),
            (
                ClusterType.TendisTwemproxyTendisplusIns.value,
                MetricsInstanceRole.MASTER,
                "redis_rocksdb_data_size_tendisplus",
            ),
        ],
    )
    def test_resolve_metric_key_for_disk_clusters(self, cluster_type, role, expected):
        assert resolve_metric_key(cluster_type, MetricType.ROCKSDB_DATA_SIZE, role) == expected

    @pytest.mark.parametrize(
        "cluster_type,role",
        [
            (ClusterType.TendisTwemproxyRedisInstance.value, MetricsInstanceRole.MASTER),
            (ClusterType.TendisPredixyRedisCluster.value, MetricsInstanceRole.MASTER),
            (ClusterType.TendisRedisInstance.value, MetricsInstanceRole.MASTER),
            (ClusterType.TwemproxyTendisSSDInstance.value, MetricsInstanceRole.PROXY),
            (ClusterType.TendisPredixyTendisplusCluster.value, MetricsInstanceRole.PROXY),
        ],
    )
    def test_resolve_metric_key_unsupported_returns_none(self, cluster_type, role):
        assert resolve_metric_key(cluster_type, MetricType.ROCKSDB_DATA_SIZE, role) is None
        msg = explain_missing_metric_key(cluster_type, MetricType.ROCKSDB_DATA_SIZE, role)
        assert "rocksdb_data_size" in msg

    def test_api_choices_exclude_proxy_and_include_backend_and_instance(self):
        proxy_values = {c[0] for c in MetricType.get_proxy_cluster_api_choices()}
        backend_values = {c[0] for c in MetricType.get_backend_cluster_api_choices()}
        instance_values = {c[0] for c in MetricType.get_instance_api_choices()}
        assert MetricType.ROCKSDB_DATA_SIZE.value not in proxy_values
        assert MetricType.ROCKSDB_DATA_SIZE.value in backend_values
        assert MetricType.ROCKSDB_DATA_SIZE.value in instance_values


class TestRocksDBDataSizePromQL:
    def test_tendisssd_promql_uses_level_size_sum_and_instance_dims(self, svc):
        params = MetricsQueryParams(
            cluster_domains=["ssd.cluster.db"],
            metric_type=MetricType.ROCKSDB_DATA_SIZE,
            metric_config=METRIC_REGISTRY["redis_rocksdb_data_size_ssd"],
            aggregation_level=MetricsAggregationLevel.CLUSTER,
            group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.INSTANCE],
            instance_role=MetricsInstanceRole.MASTER,
            time_window=600,
        )
        query_configs, _ = svc._build_queries(params)
        assert len(query_configs) == 1
        promql = query_configs[0]["promql"]
        assert "redis_rocksdb_level_size_sum" in promql
        assert "avg by (cluster_domain,ip,instance_port)" in promql
        assert promql.startswith("label_replace(sum by (cluster_domain,ip,instance_port)")

    def test_tendisplus_promql_uses_datadir_size_kb_converted_to_bytes(self, svc):
        params = MetricsQueryParams(
            cluster_domains=["tplus.cluster.db"],
            metric_type=MetricType.ROCKSDB_DATA_SIZE,
            metric_config=METRIC_REGISTRY["redis_rocksdb_data_size_tendisplus"],
            aggregation_level=MetricsAggregationLevel.CLUSTER,
            group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.INSTANCE],
            instance_role=MetricsInstanceRole.MASTER,
            time_window=600,
        )
        query_configs, _ = svc._build_queries(params)
        assert len(query_configs) == 1
        promql = query_configs[0]["promql"]
        assert "redis_rocksdb_datadir_size_kb" in promql
        assert "* 1024" in promql
        assert "sum by (cluster_domain,ip,instance_port)" in promql
        assert promql.startswith("label_replace(sum by (cluster_domain,ip,instance_port)")


class TestRocksDBMetricRoleValidation:
    def test_validate_metric_role_rejects_rocksdb_on_proxy_with_role_context(self):
        from backend.dbm_aiagent.mcp_tools.redis.impl.redis_metrics import _BACKEND_ONLY_METRICS, _validate_metric_role

        assert MetricType.ROCKSDB_DATA_SIZE in _BACKEND_ONLY_METRICS
        err = _validate_metric_role(MetricType.ROCKSDB_DATA_SIZE, MetricsInstanceRole.PROXY, ip="1.1.1.1")
        assert err is not None
        assert "rocksdb_data_size" in err["error"]
        assert "1.1.1.1" in err["error"]
        assert MetricsInstanceRole.PROXY.value in err["error"]

        assert _validate_metric_role(MetricType.ROCKSDB_DATA_SIZE, MetricsInstanceRole.MASTER, ip="1.1.1.1") is None

    def test_query_redis_metrics_rejects_proxy_rocksdb_before_calling_query_service(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        from backend.db_services.redis.metrics.models import InstanceFilter, MetricsQueryBatch
        from backend.dbm_aiagent.mcp_tools.redis.impl.redis_metrics import (
            query_redis_metrics_series,
            query_redis_metrics_stats,
        )

        cluster = SimpleNamespace(
            id=1,
            immute_domain="ssd.cluster.db",
            cluster_type=ClusterType.TwemproxyTendisSSDInstance.value,
        )
        batch = MetricsQueryBatch(
            clusters=[cluster],
            instance_role=MetricsInstanceRole.PROXY,
            instance_filters=[InstanceFilter(ip="1.1.1.1", port=50000)],
        )

        with patch.object(RedisMetricsQueryService, "query_metrics") as mock_query:
            res_series = query_redis_metrics_series(
                batches=[batch],
                metric_type=MetricType.ROCKSDB_DATA_SIZE,
                time_range=(1700000000, 1700003600),
                time_window=60,
            )
            res_stats = query_redis_metrics_stats(
                batches=[batch],
                metric_type=MetricType.ROCKSDB_DATA_SIZE,
                time_range=(1700000000, 1700003600),
                time_window=60,
            )

        mock_query.assert_not_called()
        assert "error" in res_series
        assert "rocksdb_data_size" in res_series["partial_errors"][0]["error"]
        assert "1.1.1.1" in res_series["partial_errors"][0]["error"]
        assert "error" in res_stats
        assert "rocksdb_data_size" in res_stats["partial_errors"][0]["error"]


class TestQueryServiceSlimit:
    def test_single_cluster_instance_grouped_query_raises_default_slimit_to_2000(self, svc):
        import time
        from types import SimpleNamespace
        from unittest.mock import patch

        cluster = SimpleNamespace(
            id=1,
            immute_domain="big.cluster.db",
            cluster_type=ClusterType.TendisTwemproxyRedisInstance.value,
        )
        end_ts = int(time.time())
        start_ts = end_ts - 3600

        with patch("backend.db_services.redis.metrics.query_service.BKMonitorV3Api.unify_query") as mock_api:
            mock_api.return_value = {"series": []}
            svc.query_metrics(
                clusters=[cluster],
                metric_type=MetricType.CAPACITY,
                time_range=(start_ts, end_ts),
                time_window=600,
                instance_role=MetricsInstanceRole.MASTER,
                group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.INSTANCE],
            )

        assert mock_api.call_count == 1
        sent_params = mock_api.call_args.args[0]
        assert sent_params["slimit"] == 2000

    def test_explicit_slimit_forwarded_capped_and_logs_warning_on_truncation(self, svc, caplog):
        import logging
        import time
        from types import SimpleNamespace
        from unittest.mock import patch

        cluster = SimpleNamespace(
            id=1,
            immute_domain="big.cluster.db",
            cluster_type=ClusterType.TendisTwemproxyRedisInstance.value,
        )
        end_ts = int(time.time())
        start_ts = end_ts - 3600
        # Return 3 series with slimit=3 to trigger truncation boundary warning
        fake_series = [
            {
                "dimensions": {
                    "cluster_domain": "big.cluster.db",
                    "ip": "1.1.1.1",
                    "instance_port": str(30000 + i),
                    "query_type": "overall",
                },
                "datapoints": [[100.0, float(end_ts * 1000)]],
            }
            for i in range(3)
        ]

        with patch("backend.db_services.redis.metrics.query_service.BKMonitorV3Api.unify_query") as mock_api:
            mock_api.return_value = {"series": fake_series}
            with caplog.at_level(logging.WARNING, logger="root"):
                svc.query_metrics(
                    clusters=[cluster],
                    metric_type=MetricType.QPS,
                    time_range=(start_ts, end_ts),
                    time_window=600,
                    instance_role=MetricsInstanceRole.MASTER,
                    group_by=[MetricsGroupBy.CLUSTER_DOMAIN, MetricsGroupBy.INSTANCE],
                    slimit=3,
                )

        assert mock_api.call_args.args[0]["slimit"] == 3
        assert any("reaching slimit=3" in rec.message for rec in caplog.records)

        # Excessive slimit is safely bounded at 5000
        with patch("backend.db_services.redis.metrics.query_service.BKMonitorV3Api.unify_query") as mock_api:
            mock_api.return_value = {"series": []}
            svc.query_metrics(
                clusters=[cluster],
                metric_type=MetricType.QPS,
                time_range=(start_ts, end_ts),
                time_window=600,
                instance_role=MetricsInstanceRole.MASTER,
                slimit=99999,
            )
        assert mock_api.call_args.args[0]["slimit"] == 5000
