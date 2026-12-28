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
from datetime import datetime
from datetime import timezone as dt_timezone
from unittest.mock import MagicMock, patch

from backend.db_meta.enums import ClusterType


class TestEligibleClusterTypes:
    def test_excludes_redis_instance_by_default(self, skew_selector_mod):
        types = skew_selector_mod.resolve_eligible_cluster_types()
        assert ClusterType.TendisRedisInstance.value not in types
        assert ClusterType.TendisTwemproxyRedisInstance.value in types
        assert ClusterType.TwemproxyTendisSSDInstance.value in types
        assert ClusterType.TendisPredixyRedisCluster.value in types
        assert ClusterType.TendisPredixyTendisplusCluster.value in types

    def test_excludes_redis_instance_even_if_configured(self, skew_selector_mod):
        types = skew_selector_mod.resolve_eligible_cluster_types(
            [ClusterType.TendisRedisInstance.value, ClusterType.TendisTwemproxyRedisInstance.value]
        )
        assert types == [ClusterType.TendisTwemproxyRedisInstance.value]


class TestBatchPacking:
    def test_same_cluster_type_and_caps_respected(self, skew_selector_mod):
        Cand = skew_selector_mod.CandidateCluster
        candidates = [
            Cand(1, "c1.db", ClusterType.TendisTwemproxyRedisInstance.value, master_count=60, proxy_count=4),
            Cand(2, "c2.db", ClusterType.TendisTwemproxyRedisInstance.value, master_count=60, proxy_count=4),
            Cand(3, "c3.db", ClusterType.TendisTwemproxyRedisInstance.value, master_count=60, proxy_count=4),
            Cand(4, "c4.db", ClusterType.TendisPredixyRedisCluster.value, master_count=10, proxy_count=2),
            Cand(5, "c5.db", ClusterType.TendisPredixyRedisCluster.value, master_count=10, proxy_count=2),
        ]
        batches = skew_selector_mod.pack_cluster_batches(
            candidates,
            report_day=20261225,
            max_clusters_per_batch=8,
            max_instances_per_batch=150,
        )
        # Predixy: 2 clusters (20 instances) -> 1 batch
        # Twemproxy: 3 clusters x 60 = 180 > 150 -> 2 batches ([60, 60] and [60])
        assert len(batches) == 3
        for batch in batches:
            assert batch["report_day"] == 20261225
            assert len(batch["cluster_ids"]) <= 8
            assert batch["total_instances"] <= 150
            assert batch["work_item_id"].startswith(f"skew:20261225:{batch['cluster_type']}:")

        twem_batches = [b for b in batches if b["cluster_type"] == ClusterType.TendisTwemproxyRedisInstance.value]
        assert sorted(len(b["cluster_ids"]) for b in twem_batches) == [1, 2]
        assert sum(len(b["cluster_ids"]) for b in batches) == 5

    def test_oversized_cluster_runs_solo(self, skew_selector_mod):
        Cand = skew_selector_mod.CandidateCluster
        candidates = [
            Cand(10, "huge.db", ClusterType.TendisTwemproxyRedisInstance.value, master_count=256, proxy_count=8),
            Cand(11, "small1.db", ClusterType.TendisTwemproxyRedisInstance.value, master_count=16, proxy_count=2),
            Cand(12, "small2.db", ClusterType.TendisTwemproxyRedisInstance.value, master_count=16, proxy_count=2),
        ]
        batches = skew_selector_mod.pack_cluster_batches(
            candidates,
            report_day=20261225,
            max_clusters_per_batch=8,
            max_instances_per_batch=150,
        )
        assert len(batches) == 2
        assert batches[0]["cluster_ids"] == [10]
        assert batches[0]["total_instances"] == 256
        assert sorted(batches[1]["cluster_ids"]) == [11, 12]
        assert batches[1]["total_instances"] == 32

    def test_max_clusters_per_batch_cap_enforced(self, skew_selector_mod):
        Cand = skew_selector_mod.CandidateCluster
        candidates = [
            Cand(i, f"c{i}.db", ClusterType.TendisTwemproxyRedisInstance.value, master_count=2, proxy_count=2)
            for i in range(1, 20)
        ]
        batches = skew_selector_mod.pack_cluster_batches(
            candidates,
            report_day=20261225,
            max_clusters_per_batch=8,
            max_instances_per_batch=150,
        )
        assert len(batches) == 3  # 8 + 8 + 3
        assert sorted(len(b["cluster_ids"]) for b in batches) == [3, 8, 8]


class TestSelectorEligibility:
    def test_filters_busy_ignored_and_prefetches_counts(self, skew_selector_mod, skew_config_mod):
        cfg = skew_config_mod.RedisSkewCheckConfig(
            lookback_days=7,
            ignore_cluster_domains=["ignored.test.db"],
            max_clusters_per_batch=8,
            max_instances_per_batch=150,
        )
        selector = skew_selector_mod.RedisSkewClusterSelector(cfg)
        now = datetime(2026, 12, 25, 3, 0, 0, tzinfo=dt_timezone.utc)

        fake_qs = MagicMock()
        fake_qs.exclude.return_value = fake_qs
        fake_qs.order_by.return_value = fake_qs
        fake_qs.values_list.return_value = [
            (1, "ok1.test.db", ClusterType.TendisTwemproxyRedisInstance.value),
            (2, "busy.test.db", ClusterType.TendisTwemproxyRedisInstance.value),
            (3, "ok2.test.db", ClusterType.TendisTwemproxyRedisInstance.value),
        ]

        with patch.object(
            skew_selector_mod.Cluster.objects, "filter", return_value=fake_qs
        ) as mock_filter, patch.object(
            skew_selector_mod, "get_busy_cluster_ids", return_value={2}
        ) as mock_busy, patch.object(
            skew_selector_mod,
            "prefetch_instance_counts",
            return_value=({1: 8, 3: 16}, {1: 2, 3: 4}),
        ) as mock_counts:
            batches = selector.select_batches(now=now)

        # Verify RedisInstance excluded in filter kwargs and ignore_cluster_domains applied
        filter_kwargs = mock_filter.call_args.kwargs
        assert ClusterType.TendisRedisInstance.value not in filter_kwargs["cluster_type__in"]
        assert filter_kwargs["phase"] == "online"
        fake_qs.exclude.assert_called_once_with(immute_domain__in=["ignored.test.db"])
        mock_busy.assert_called_once_with([1, 2, 3], lookback_days=7, now=now)
        mock_counts.assert_called_once_with([1, 3])

        assert len(batches) == 1
        assert sorted(batches[0]["cluster_ids"]) == [1, 3]
        assert batches[0]["total_instances"] == 24
