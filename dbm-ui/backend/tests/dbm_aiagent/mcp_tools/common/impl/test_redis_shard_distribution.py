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

from backend.dbm_aiagent.mcp_tools.common.impl.redis_shard_distribution import build_redis_shard_distribution
from backend.dbm_aiagent.mcp_tools.common.serializers.redis_shard_distribution import (
    QueryRedisShardDistributionInputSerializer,
)


def _machine(ip, host_id, idc, rack, zone="zone-a", region="ap-guangzhou"):
    return SimpleNamespace(
        ip=ip,
        bk_host_id=host_id,
        bk_idc_name=idc,
        bk_idc_area="area-a",
        bk_rack=rack,
        bk_cloud_region=region,
        bk_cloud_zone=zone,
    )


def _instance(instance_id, port, role, machine):
    return SimpleNamespace(id=instance_id, port=port, instance_role=role, machine=machine)


class TestBuildRedisShardDistribution:
    def test_groups_seg_range_and_machine_counts(self):
        cluster = SimpleNamespace(
            id=7, bk_biz_id=3, immute_domain="cache.test.db", cluster_type="TwemproxyRedisInstance"
        )
        master_a = _instance(1, 30000, "redis_master", _machine("1.1.1.1", 11, "idc-a", "rack-1"))
        slave_a = _instance(2, 30000, "redis_slave", _machine("2.2.2.2", 12, "idc-b", "rack-2"))
        master_b = _instance(3, 30001, "redis_master", _machine("1.1.1.1", 11, "idc-a", "rack-1"))
        slave_b = _instance(4, 30001, "redis_slave", _machine("3.3.3.3", 13, "idc-a", "rack-3"))

        result = build_redis_shard_distribution(
            cluster,
            masters=[master_b, master_a],
            slave_pairs=[(1, slave_a), (3, slave_b)],
            seg_rows=[(1, "0-100"), (3, "101-200")],
        )

        assert result["shard_count"] == 2
        assert result["has_seg_range"] is True
        assert [row["seg_range"] for row in result["shards"]] == ["0-100", "101-200"]
        assert result["shards"][0]["master"] == "1.1.1.1:30000"
        assert result["shards"][0]["slaves"] == ["2.2.2.2:30000"]
        hot = next(row for row in result["machines"] if row["ip"] == "1.1.1.1")
        assert hot["master_count"] == 2
        assert hot["bk_rack"] == "rack-1"
        assert hot["bk_cloud_region"] == "ap-guangzhou"
        assert hot["bk_cloud_zone"] == "zone-a"
        assert "seg_ranges" not in hot

    def test_empty_seg_range_still_returns_master_slave(self):
        cluster = SimpleNamespace(
            id=8, bk_biz_id=3, immute_domain="predixy.test.db", cluster_type="PredixyRedisCluster"
        )
        master = _instance(1, 30000, "redis_master", _machine("1.1.1.1", 18, "idc-a", "rack-1"))
        slave = _instance(2, 30000, "redis_slave", _machine("2.2.2.2", 19, "idc-b", "rack-2"))

        result = build_redis_shard_distribution(cluster, [master], [(1, slave)], [])

        assert result["has_seg_range"] is False
        assert result["shards"][0]["seg_range"] == ""
        assert result["shards"][0]["master"] == "1.1.1.1:30000"
        assert result["shards"][0]["slaves"] == ["2.2.2.2:30000"]


class TestQueryRedisShardDistributionSerializer:
    def test_requires_cluster_id_or_domain(self):
        assert not QueryRedisShardDistributionInputSerializer(data={}).is_valid()
        assert not QueryRedisShardDistributionInputSerializer(data={"cluster_domain": "   "}).is_valid()
        ok = QueryRedisShardDistributionInputSerializer(data={"cluster_domain": "cache.test.db"})
        assert ok.is_valid(), ok.errors
        by_id = QueryRedisShardDistributionInputSerializer(data={"cluster_id": 7})
        assert by_id.is_valid(), by_id.errors
