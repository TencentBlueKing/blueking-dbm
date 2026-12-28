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

from backend.db_report.enums import ReportStateType

GB = 1024**3
BASE_TS = 1700000000


def _const_series(val, count=24, step=600, start_ts=BASE_TS):
    return [[float(val), float(start_ts + i * step)] for i in range(count)]


def _spike_series(base_val, spike_val, spike_indices, count=24, step=600, start_ts=BASE_TS):
    spike_set = set(spike_indices)
    return [[float(spike_val if i in spike_set else base_val), float(start_ts + i * step)] for i in range(count)]


class TestCoreSkewOperator:
    def test_single_peer_returns_none(self, skew_evaluator_mod):
        assert skew_evaluator_mod.compute_skew_stats({"1.1.1.1:30000": 10.0}) is None
        assert skew_evaluator_mod.compute_skew_stats({}) is None

    def test_two_peers_uses_max_over_min(self, skew_evaluator_mod):
        stats = skew_evaluator_mod.compute_skew_stats({"1.1.1.1:30000": 10.0, "2.2.2.2:30000": 26.0})
        assert stats.peer_count == 2
        assert stats.hot_entity == "2.2.2.2:30000"
        assert stats.baseline == pytest.approx(10.0)
        assert stats.hot_ratio == pytest.approx(2.6)
        assert stats.gap == pytest.approx(16.0)
        assert stats.is_skewed(ratio_threshold=2.0, mad_z_threshold=3.5, gap_threshold=5.0) is True

    def test_n_ge_3_single_hot_shard_with_nonzero_mad(self, skew_evaluator_mod):
        values = {
            "1.1.1.1:30000": 9.5,
            "1.1.1.1:30001": 10.0,
            "2.2.2.2:30000": 10.2,
            "2.2.2.2:30001": 10.5,
            "3.3.3.3:30000": 28.0,
        }
        stats = skew_evaluator_mod.compute_skew_stats(values)
        assert stats.hot_entity == "3.3.3.3:30000"
        assert stats.baseline == pytest.approx(10.2)
        assert stats.mad > 0
        assert stats.modified_z > 3.5
        assert stats.is_skewed(ratio_threshold=1.8, mad_z_threshold=3.5, gap_threshold=2.0) is True

    def test_n_ge_3_zero_mad_falls_back_to_hot_ratio(self, skew_evaluator_mod):
        values = {
            "1.1.1.1:30000": 10.0,
            "1.1.1.1:30001": 10.0,
            "2.2.2.2:30000": 10.0,
            "2.2.2.2:30001": 25.0,
        }
        stats = skew_evaluator_mod.compute_skew_stats(values)
        assert stats.mad == 0.0
        assert stats.modified_z is None
        assert stats.hot_ratio == pytest.approx(2.5)
        assert stats.is_skewed(ratio_threshold=1.8, mad_z_threshold=3.5, gap_threshold=2.0) is True

    def test_single_empty_or_cold_shard_does_not_false_positive(self, skew_evaluator_mod):
        values = {
            "1.1.1.1:30000": 0.0,
            "1.1.1.1:30001": 10.0,
            "2.2.2.2:30000": 10.1,
            "2.2.2.2:30001": 10.2,
            "3.3.3.3:30000": 10.0,
        }
        stats = skew_evaluator_mod.compute_skew_stats(values)
        assert stats.hot_ratio == pytest.approx(10.2 / 10.0)
        assert (
            stats.is_skewed(
                ratio_threshold=1.8,
                mad_z_threshold=3.5,
                gap_threshold=2.0,
                global_spread_threshold=2.0,
            )
            is False
        )

    def test_gradual_multi_shard_imbalance_caught_by_p90_p10(self, skew_evaluator_mod):
        values = {f"1.1.1.{i}:30000": float(10 + i * 5) for i in range(8)}  # 10..45
        stats = skew_evaluator_mod.compute_skew_stats(values)
        assert stats.p90_p10_ratio > 2.5
        assert stats.p90_ratio >= 1.25
        assert (
            stats.skew_trigger(
                ratio_threshold=1.8,
                mad_z_threshold=3.5,
                gap_threshold=2.0,
                global_spread_threshold=2.0,
            )
            == "global_spread"
        )
        assert (
            stats.is_skewed(
                ratio_threshold=1.8,
                mad_z_threshold=3.5,
                gap_threshold=2.0,
                global_spread_threshold=2.0,
            )
            is True
        )

    def test_small_n_one_cold_shard_does_not_false_positive_via_p90_p10(self, skew_evaluator_mod):
        # n=4 with 1 cold shard dragging P10 down and mild 1.55x max/median
        values = {
            "1.1.1.1:30000": 0.1,
            "2.2.2.2:30000": 10.0,
            "3.3.3.3:30000": 10.0,
            "4.4.4.4:30000": 15.5,
        }
        stats = skew_evaluator_mod.compute_skew_stats(values)
        assert stats.p90_p10_ratio > 3.0
        assert (
            stats.is_skewed(
                ratio_threshold=1.8,
                mad_z_threshold=3.5,
                gap_threshold=2.0,
                global_spread_threshold=2.0,
            )
            is False
        )
        assert (
            stats.is_skewed(
                ratio_threshold=2.5,
                mad_z_threshold=3.5,
                gap_threshold=5.0,
                global_spread_threshold=3.0,
            )
            is False
        )

    def test_large_n_flat_p90_with_cold_shards_blocked_by_p90_ratio_guard(self, skew_evaluator_mod):
        # n=6: P10 dragged down by cold shard, but P90/median = 12.0/10.0 = 1.20 < 1.25
        values = {
            "1.1.1.1:30000": 0.1,
            "1.1.1.2:30000": 10.0,
            "1.1.1.3:30000": 10.0,
            "1.1.1.4:30000": 10.0,
            "1.1.1.5:30000": 10.0,
            "1.1.1.6:30000": 14.0,
        }
        stats = skew_evaluator_mod.compute_skew_stats(values)
        assert stats.p90_ratio < 1.25
        assert (
            stats.is_skewed(
                ratio_threshold=1.8,
                mad_z_threshold=3.5,
                gap_threshold=2.0,
                global_spread_threshold=2.0,
            )
            is False
        )

    def test_p90_p10_abnormal_requires_higher_hot_ratio_floor(self, skew_evaluator_mod):
        # n=8 where P90/P10 >= 3.0 and P90/median >= 1.25, but hot_ratio = 1.45 (< 1.5 abnormal floor)
        values = {
            "1.1.1.1:30000": 3.0,
            "1.1.1.2:30000": 4.0,
            "1.1.1.3:30000": 10.0,
            "1.1.1.4:30000": 10.0,
            "1.1.1.5:30000": 10.0,
            "1.1.1.6:30000": 13.0,
            "1.1.1.7:30000": 14.0,
            "1.1.1.8:30000": 14.5,
        }
        stats = skew_evaluator_mod.compute_skew_stats(values)
        assert stats.p90_p10_ratio >= 3.0
        assert stats.p90_ratio >= 1.25
        assert 1.3 <= stats.hot_ratio < 1.5
        # WARNING spread allowed
        assert (
            stats.skew_trigger(
                ratio_threshold=1.8,
                mad_z_threshold=3.5,
                gap_threshold=2.0,
                global_spread_threshold=2.0,
            )
            == "global_spread"
        )
        # ABNORMAL spread blocked because hot_ratio < 1.5
        assert (
            stats.skew_trigger(
                ratio_threshold=2.5,
                mad_z_threshold=3.5,
                gap_threshold=2.0,
                global_spread_threshold=3.0,
            )
            is None
        )


class TestBackendDataSkew:
    def test_single_hot_shard_abnormal(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        inst_used = {
            "1.1.1.1:30000": _const_series(10 * GB, count=6),
            "1.1.1.1:30001": _const_series(10 * GB, count=6),
            "2.2.2.2:30000": _const_series(10 * GB, count=6),
            "2.2.2.2:30001": _const_series(32 * GB, count=6),  # 3.2x median, 80% of 40GB
        }
        inst_total = {k: _const_series(40 * GB, count=6) for k in inst_used}
        res = skew_evaluator_mod.evaluate_backend_data_skew(
            is_disk_cluster=False,
            instance_used_bytes=inst_used,
            instance_total_bytes=inst_total,
            host_used_bytes={},
            host_total_bytes={},
            config=cfg,
        )
        assert res.applicable is True
        assert res.state == ReportStateType.ABNORMAL.value
        assert res.hot_instance == "2.2.2.2:30001"
        assert "2.2.2.2:30001" in res.msg
        assert "3.20x" in res.msg
        assert "80.0%" in res.msg

    def test_single_hot_shard_warning(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        inst_used = {
            "1.1.1.1:30000": _const_series(10 * GB, count=6),
            "2.2.2.2:30000": _const_series(10 * GB, count=6),
            "3.3.3.3:30000": _const_series(22 * GB, count=6),  # 2.2x median, 55% of 40GB
        }
        inst_total = {k: _const_series(40 * GB, count=6) for k in inst_used}
        res = skew_evaluator_mod.evaluate_backend_data_skew(
            is_disk_cluster=False,
            instance_used_bytes=inst_used,
            instance_total_bytes=inst_total,
            host_used_bytes={},
            host_total_bytes={},
            config=cfg,
        )
        assert res.state == ReportStateType.WARNING.value
        assert "3.3.3.3:30000" in res.msg

    def test_low_utilization_and_volume_suppressed_as_normal(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        # High ratio (4x) but max used is 2GB (< 5GB) and util is 10% (< 40%) -> NORMAL
        inst_used = {
            "1.1.1.1:30000": _const_series(0.5 * GB, count=6),
            "2.2.2.2:30000": _const_series(0.5 * GB, count=6),
            "3.3.3.3:30000": _const_series(2.0 * GB, count=6),
        }
        inst_total = {k: _const_series(20 * GB, count=6) for k in inst_used}
        res = skew_evaluator_mod.evaluate_backend_data_skew(
            is_disk_cluster=False,
            instance_used_bytes=inst_used,
            instance_total_bytes=inst_total,
            host_used_bytes={},
            host_total_bytes={},
            config=cfg,
        )
        assert res.state == ReportStateType.NORMAL.value

    def test_single_empty_shard_not_flagged(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        inst_used = {
            "1.1.1.1:30000": _const_series(0.01 * GB, count=6),
            "2.2.2.2:30000": _const_series(30 * GB, count=6),
            "3.3.3.3:30000": _const_series(30 * GB, count=6),
            "4.4.4.4:30000": _const_series(30 * GB, count=6),
        }
        inst_total = {k: _const_series(40 * GB, count=6) for k in inst_used}
        res = skew_evaluator_mod.evaluate_backend_data_skew(
            is_disk_cluster=False,
            instance_used_bytes=inst_used,
            instance_total_bytes=inst_total,
            host_used_bytes={},
            host_total_bytes={},
            config=cfg,
        )
        assert res.state == ReportStateType.NORMAL.value

    def test_four_shards_one_cold_shard_and_15_5gb_not_flagged(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        # Regression: [0.1, 10.0, 10.0, 15.5] GB on 20GB maxmemory (77.5% util) must NOT false-positive
        inst_used = {
            "1.1.1.1:30000": _const_series(0.1 * GB, count=6),
            "2.2.2.2:30000": _const_series(10.0 * GB, count=6),
            "3.3.3.3:30000": _const_series(10.0 * GB, count=6),
            "4.4.4.4:30000": _const_series(15.5 * GB, count=6),
        }
        inst_total = {k: _const_series(20 * GB, count=6) for k in inst_used}
        res = skew_evaluator_mod.evaluate_backend_data_skew(
            is_disk_cluster=False,
            instance_used_bytes=inst_used,
            instance_total_bytes=inst_total,
            host_used_bytes={},
            host_total_bytes={},
            config=cfg,
        )
        assert res.state == ReportStateType.NORMAL.value

    def test_skewed_under_utilization_headroom_uses_non_balanced_normal_wording(
        self, skew_evaluator_mod, skew_config_mod
    ):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        # 25GB vs 10GB median (2.5x) on 55GB total -> 45.5% util (>= 40% gate, < 50% warning_util_pct)
        inst_used = {
            "1.1.1.1:30000": _const_series(10 * GB, count=6),
            "2.2.2.2:30000": _const_series(10 * GB, count=6),
            "3.3.3.3:30000": _const_series(25 * GB, count=6),
        }
        inst_total = {k: _const_series(55 * GB, count=6) for k in inst_used}
        res = skew_evaluator_mod.evaluate_backend_data_skew(
            is_disk_cluster=False,
            instance_used_bytes=inst_used,
            instance_total_bytes=inst_total,
            host_used_bytes={},
            host_total_bytes={},
            config=cfg,
        )
        assert res.state == ReportStateType.NORMAL.value
        assert "未达告警水位" in res.msg
        assert "分布均衡" not in res.msg

    def test_gradual_p90_p10_data_skew_message_includes_p90_p10_ratio(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        # 8 shards linear gradient 10..45 GB on 50GB total -> P90/P10 triggers ABNORMAL (util=90%)
        inst_used = {f"1.1.1.{i}:30000": _const_series((10 + i * 5) * GB, count=6) for i in range(8)}
        inst_total = {k: _const_series(50 * GB, count=6) for k in inst_used}
        res = skew_evaluator_mod.evaluate_backend_data_skew(
            is_disk_cluster=False,
            instance_used_bytes=inst_used,
            instance_total_bytes=inst_total,
            host_used_bytes={},
            host_total_bytes={},
            config=cfg,
        )
        assert res.state == ReportStateType.ABNORMAL.value
        assert "P90/P10" in res.msg

    def test_zero_baseline_ratio_display_is_bounded(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        inst_used = {
            "1.1.1.1:30000": _const_series(0.0, count=6),
            "2.2.2.2:30000": _const_series(0.0, count=6),
            "3.3.3.3:30000": _const_series(16 * GB, count=6),  # 80% of 20GB, baseline = 0
        }
        inst_total = {k: _const_series(20 * GB, count=6) for k in inst_used}
        res = skew_evaluator_mod.evaluate_backend_data_skew(
            is_disk_cluster=False,
            instance_used_bytes=inst_used,
            instance_total_bytes=inst_total,
            host_used_bytes={},
            host_total_bytes={},
            config=cfg,
        )
        assert res.state == ReportStateType.ABNORMAL.value
        assert ">999x" in res.msg
        assert "16000.00x" not in res.msg

    def test_disk_cluster_checks_host_df_and_instance_rocksdb(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        # Host disks balanced at 80% (800GB / 1000GB), but one shard on 2.2.2.2 has 250GB RocksDB vs 80GB median
        host_used = {
            "1.1.1.1@/data": _const_series(800 * GB, count=6),
            "2.2.2.2@/data": _const_series(820 * GB, count=6),
        }
        host_total = {
            "1.1.1.1@/data": _const_series(1000 * GB, count=6),
            "2.2.2.2@/data": _const_series(1000 * GB, count=6),
        }
        inst_used = {
            "1.1.1.1:30000": _const_series(80 * GB, count=6),
            "1.1.1.1:30001": _const_series(80 * GB, count=6),
            "2.2.2.2:30000": _const_series(80 * GB, count=6),
            "2.2.2.2:30001": _const_series(250 * GB, count=6),  # 3.125x median, host disk 82% full
        }
        res = skew_evaluator_mod.evaluate_backend_data_skew(
            is_disk_cluster=True,
            instance_used_bytes=inst_used,
            instance_total_bytes={},
            host_used_bytes=host_used,
            host_total_bytes=host_total,
            config=cfg,
        )
        assert res.state == ReportStateType.ABNORMAL.value
        assert res.hot_instance == "2.2.2.2:30001"
        assert "RocksDB" in res.msg

    def test_disk_cluster_falls_back_to_host_df_when_rocksdb_empty(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        host_used = {
            "1.1.1.1@/data": _const_series(200 * GB, count=6),
            "2.2.2.2@/data": _const_series(200 * GB, count=6),
            "3.3.3.3@/data": _const_series(800 * GB, count=6),  # 4x, 80% full
        }
        host_total = {k: _const_series(1000 * GB, count=6) for k in host_used}
        res = skew_evaluator_mod.evaluate_backend_data_skew(
            is_disk_cluster=True,
            instance_used_bytes={},
            instance_total_bytes={},
            host_used_bytes=host_used,
            host_total_bytes=host_total,
            config=cfg,
        )
        assert res.state == ReportStateType.ABNORMAL.value
        assert res.hot_instance == "3.3.3.3@/data"
        assert "主机级磁盘" in res.msg

    def test_uses_last_1h_steady_window_ignoring_earlier_rdb_spike(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig(data_steady_window_seconds=3600)
        # 24 buckets = 4 hours; bucket 0..2 had a huge spike on shard 3, last 6 buckets (1h) are balanced
        inst_used = {
            "1.1.1.1:30000": _const_series(20 * GB, count=24),
            "2.2.2.2:30000": _const_series(20 * GB, count=24),
            "3.3.3.3:30000": _spike_series(20 * GB, 60 * GB, [0, 1, 2], count=24),
        }
        inst_total = {k: _const_series(70 * GB, count=24) for k in inst_used}
        res = skew_evaluator_mod.evaluate_backend_data_skew(
            is_disk_cluster=False,
            instance_used_bytes=inst_used,
            instance_total_bytes=inst_total,
            host_used_bytes={},
            host_total_bytes={},
            config=cfg,
        )
        assert res.state == ReportStateType.NORMAL.value


class TestBackendLoadSkew:
    def test_single_core_instance_cpu_saturation_caught_even_when_host_cpu_low(
        self, skew_evaluator_mod, skew_config_mod
    ):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        # 20 active buckets; shard 4 sustains 85% single-core CPU vs 20% peers (4.25x) for 6 buckets (30%)
        # while multi-core host CPU remains balanced at 15%.
        hot_buckets = list(range(6))
        inst_cpu = {
            "1.1.1.1:30000": _const_series(20.0, count=20),
            "1.1.1.1:30001": _const_series(20.0, count=20),
            "2.2.2.2:30000": _const_series(20.0, count=20),
            "2.2.2.2:30001": _spike_series(20.0, 85.0, hot_buckets, count=20),
        }
        host_cpu = {
            "1.1.1.1": _const_series(15.0, count=20),
            "2.2.2.2": _const_series(18.0, count=20),
        }
        qps = {k: _const_series(2000.0, count=20) for k in inst_cpu}
        latency = {k: _const_series(150.0, count=20) for k in inst_cpu}

        res = skew_evaluator_mod.evaluate_backend_load_skew(
            qps=qps,
            instance_cpu=inst_cpu,
            host_cpu=host_cpu,
            host_latency=latency,
            config=cfg,
        )
        assert res.applicable is True
        assert res.state == ReportStateType.ABNORMAL.value
        assert res.hot_instance == "2.2.2.2:30001"
        assert "实例单核CPU" in res.msg
        assert "60 分钟" in res.msg

    def test_transient_single_bucket_spike_suppressed(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        # Only 1 bucket out of 30 spikes -> suppressed by persistence gate (< 3 buckets and < 10%)
        qps = {
            "1.1.1.1:30000": _const_series(3000.0, count=30),
            "2.2.2.2:30000": _const_series(3000.0, count=30),
            "3.3.3.3:30000": _spike_series(3000.0, 15000.0, [5], count=30),
        }
        inst_cpu = {k: _const_series(30.0, count=30) for k in qps}
        res = skew_evaluator_mod.evaluate_backend_load_skew(
            qps=qps,
            instance_cpu=inst_cpu,
            host_cpu={},
            host_latency={},
            config=cfg,
        )
        assert res.state == ReportStateType.NORMAL.value

    def test_sustained_qps_skew_without_high_pressure_is_warning(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        # 20 active buckets, 5 buckets (25%) have 4x QPS skew, but CPU stays at 35% (no high pressure) -> WARNING
        qps = {
            "1.1.1.1:30000": _const_series(2000.0, count=20),
            "2.2.2.2:30000": _const_series(2000.0, count=20),
            "3.3.3.3:30000": _spike_series(2000.0, 8000.0, [0, 1, 2, 3, 4], count=20),
        }
        inst_cpu = {k: _const_series(35.0, count=20) for k in qps}
        res = skew_evaluator_mod.evaluate_backend_load_skew(
            qps=qps,
            instance_cpu=inst_cpu,
            host_cpu={},
            host_latency={},
            config=cfg,
        )
        assert res.state == ReportStateType.WARNING.value
        assert res.hot_instance == "3.3.3.3:30000"

    def test_all_idle_buckets_reported_normal(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        # High ratio (10x) but QPS=500 (< 1000) and CPU=5% (< 25%) -> all buckets idle -> NORMAL
        qps = {
            "1.1.1.1:30000": _const_series(50.0, count=20),
            "2.2.2.2:30000": _const_series(50.0, count=20),
            "3.3.3.3:30000": _const_series(500.0, count=20),
        }
        inst_cpu = {k: _const_series(5.0, count=20) for k in qps}
        res = skew_evaluator_mod.evaluate_backend_load_skew(
            qps=qps,
            instance_cpu=inst_cpu,
            host_cpu={},
            host_latency={},
            config=cfg,
        )
        assert res.state == ReportStateType.NORMAL.value
        assert res.details["active_buckets"] == 0

    def test_four_shards_one_cold_latency_not_false_positive(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        # Regression: [100, 1500, 1500, 2100] us host_latency on n=4 must NOT trigger ABNORMAL/WARNING
        latency = {
            "1.1.1.1:30000": _const_series(100.0, count=20),
            "2.2.2.2:30000": _const_series(1500.0, count=20),
            "3.3.3.3:30000": _const_series(1500.0, count=20),
            "4.4.4.4:30000": _const_series(2100.0, count=20),
        }
        qps = {k: _const_series(3000.0, count=20) for k in latency}
        inst_cpu = {k: _const_series(30.0, count=20) for k in latency}
        res = skew_evaluator_mod.evaluate_backend_load_skew(
            qps=qps,
            instance_cpu=inst_cpu,
            host_cpu={},
            host_latency=latency,
            config=cfg,
        )
        assert res.state == ReportStateType.NORMAL.value

    def test_gradual_p90_p10_load_skew_message_includes_p90_p10(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        # 8 shards linear QPS gradient 1000..4500 -> P90/P10 > 3.0 triggers WARNING (with P90/P10 in msg)
        qps = {f"1.1.1.{i}:30000": _const_series(1000.0 + i * 500.0, count=20) for i in range(8)}
        inst_cpu = {k: _const_series(30.0, count=20) for k in qps}
        res = skew_evaluator_mod.evaluate_backend_load_skew(
            qps=qps,
            instance_cpu=inst_cpu,
            host_cpu={},
            host_latency={},
            config=cfg,
        )
        assert res.state == ReportStateType.WARNING.value
        assert "P90/P10" in res.msg

    def test_one_real_peer_plus_one_empty_peer_is_not_applicable(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        res = skew_evaluator_mod.evaluate_backend_load_skew(
            qps={"1.1.1.1:30000": _const_series(5000.0, count=10), "2.2.2.2:30000": []},
            instance_cpu={"1.1.1.1:30000": _const_series(60.0, count=10), "2.2.2.2:30000": []},
            host_cpu={},
            host_latency={},
            config=cfg,
        )
        assert res.applicable is False
        assert res.state == ReportStateType.NORMAL.value


class TestProxyLoadSkew:
    def test_connection_imbalance_triggers_warning(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        # 20 active buckets, proxy 3 holds 4000 connections vs 1000 peers for 4 buckets (20%)
        conns = {
            "1.1.1.1:50000": _const_series(1000.0, count=20),
            "2.2.2.2:50000": _const_series(1000.0, count=20),
            "3.3.3.3:50000": _spike_series(1000.0, 4000.0, [0, 1, 2, 3], count=20),
        }
        qps = {k: _const_series(3000.0, count=20) for k in conns}
        host_cpu = {
            "1.1.1.1": _const_series(25.0, count=20),
            "2.2.2.2": _const_series(25.0, count=20),
            "3.3.3.3": _const_series(28.0, count=20),
        }
        res = skew_evaluator_mod.evaluate_proxy_load_skew(
            connections=conns,
            qps=qps,
            host_cpu=host_cpu,
            host_latency={},
            instance_cpu=None,  # Predixy: no instance_cpu
            config=cfg,
        )
        assert res.applicable is True
        assert res.state == ReportStateType.WARNING.value
        assert res.hot_instance == "3.3.3.3:50000"
        assert "Proxy连接数" in res.msg

    def test_proxy_cpu_saturation_escalates_to_abnormal(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        # 10 active buckets, proxy 2 hits 75% process CPU vs 20% peers (3.75x) for 4 buckets (40%)
        inst_cpu = {
            "1.1.1.1:50000": _const_series(20.0, count=10),
            "2.2.2.2:50000": _spike_series(20.0, 75.0, [0, 1, 2, 3], count=10),
        }
        qps = {k: _const_series(5000.0, count=10) for k in inst_cpu}
        res = skew_evaluator_mod.evaluate_proxy_load_skew(
            connections={},
            qps=qps,
            host_cpu={},
            host_latency={},
            instance_cpu=inst_cpu,
            config=cfg,
        )
        assert res.state == ReportStateType.ABNORMAL.value
        assert res.hot_instance == "2.2.2.2:50000"
        assert "Proxy进程CPU" in res.msg

    def test_single_proxy_not_applicable(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        res = skew_evaluator_mod.evaluate_proxy_load_skew(
            connections={"1.1.1.1:50000": _const_series(5000.0, count=10)},
            qps={"1.1.1.1:50000": _const_series(10000.0, count=10)},
            host_cpu={"1.1.1.1": _const_series(80.0, count=10)},
            host_latency={},
            instance_cpu=None,
            config=cfg,
        )
        assert res.applicable is False
        assert res.state == ReportStateType.NORMAL.value

    def test_one_real_proxy_plus_one_empty_proxy_is_not_applicable(self, skew_evaluator_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig()
        res = skew_evaluator_mod.evaluate_proxy_load_skew(
            connections={"1.1.1.1:50000": _const_series(5000.0, count=10), "2.2.2.2:50000": []},
            qps={"1.1.1.1:50000": _const_series(10000.0, count=10), "2.2.2.2:50000": []},
            host_cpu={"1.1.1.1": _const_series(80.0, count=10), "2.2.2.2": []},
            host_latency={},
            instance_cpu=None,
            config=cfg,
        )
        assert res.applicable is False
        assert res.state == ReportStateType.NORMAL.value
