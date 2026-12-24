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
from unittest.mock import patch

import pytest

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType, MachineType
from backend.db_meta.enums.comm import TagType
from backend.db_meta.models import Cluster
from backend.db_meta.models.tag import Tag
from backend.db_monitor.models import ClusterLoadRule
from backend.db_monitor.serializers import ClusterLoadRuleSerializer
from backend.db_monitor.tasks import (
    _load_cluster_load_rule_map,
    _resolve_cluster_load_threshold,
    query_cluster_load,
    sync_cluster_load_by_cluster_type,
)

pytestmark = pytest.mark.django_db


def make_rule(**kwargs):
    defaults = {
        "id": 1,
        "bk_biz_id": 0,
        "db_type": DBType.Redis.value,
        "cluster_type": "",
        "tag_key": "优先级",
        "tag_value": "",
        "machine_type": MachineType.REDIS.value,
        "metric": "cpu",
        "max_value": 60,
        "min_value": 20,
        "priority": 0,
        "is_enabled": True,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


class TestResolveClusterLoadThreshold:
    def test_fallback_to_code_default(self):
        max_value, min_value = _resolve_cluster_load_threshold(
            {}, {}, 100, ClusterType.RedisInstance, MachineType.REDIS, "cpu", {"max": 60, "min": 20}, {}
        )
        assert (max_value, min_value) == (60, 20)

    def test_tag_rule_overrides_default(self):
        default_rule = make_rule(tag_value="", max_value=60, min_value=20)
        p0_rule = make_rule(id=2, tag_value="P0", max_value=50, min_value=25)
        rule_map = {(MachineType.REDIS.value, "cpu"): [default_rule, p0_rule]}

        max_value, min_value = _resolve_cluster_load_threshold(
            rule_map,
            {"优先级": {"P0"}},
            100,
            ClusterType.RedisInstance,
            MachineType.REDIS,
            "cpu",
            {"max": 60, "min": 20},
            {},
        )
        assert (max_value, min_value) == (50, 25)

    def test_tag_rule_not_matched_uses_default(self):
        p0_rule = make_rule(tag_value="P0", max_value=50, min_value=25)
        rule_map = {(MachineType.REDIS.value, "cpu"): [p0_rule]}

        max_value, min_value = _resolve_cluster_load_threshold(
            rule_map,
            {"优先级": {"P2"}},
            100,
            ClusterType.RedisInstance,
            MachineType.REDIS,
            "cpu",
            {"max": 60, "min": 20},
            {},
        )
        assert (max_value, min_value) == (60, 20)

    def test_more_specific_rule_wins(self):
        platform_rule = make_rule(id=1, max_value=60, min_value=20)
        biz_rule = make_rule(id=2, bk_biz_id=100, max_value=55, min_value=20)
        type_rule = make_rule(id=3, cluster_type=ClusterType.RedisInstance.value, max_value=58, min_value=20)
        rule_map = {(MachineType.REDIS.value, "cpu"): [platform_rule, biz_rule, type_rule]}

        max_value, _ = _resolve_cluster_load_threshold(
            rule_map,
            {},
            100,
            ClusterType.RedisInstance,
            MachineType.REDIS,
            "cpu",
            {"max": 60, "min": 20},
            {},
        )
        assert max_value == 55

    def test_priority_breaks_tie(self):
        low_priority = make_rule(id=1, tag_value="P0", max_value=50, min_value=20, priority=0)
        high_priority = make_rule(id=2, tag_value="P1", max_value=55, min_value=20, priority=10)
        rule_map = {(MachineType.REDIS.value, "cpu"): [low_priority, high_priority]}

        max_value, _ = _resolve_cluster_load_threshold(
            rule_map,
            {"优先级": {"P0", "P1"}},
            100,
            ClusterType.RedisInstance,
            MachineType.REDIS,
            "cpu",
            {"max": 60, "min": 20},
            {},
        )
        assert max_value == 55

    def test_min_value_none_fallback_to_default_min(self):
        rule = make_rule(tag_value="P0", max_value=50, min_value=None)
        rule_map = {(MachineType.REDIS.value, "cpu"): [rule]}
        max_value, min_value = _resolve_cluster_load_threshold(
            rule_map,
            {"优先级": {"P0"}},
            100,
            ClusterType.RedisInstance,
            MachineType.REDIS,
            "cpu",
            {"max": 60, "min": 20},
            {"redis": {"cpu": {"max": 65, "min": 25}}},
        )
        assert (max_value, min_value) == (50, 25)

    def test_untagged_cluster_uses_p2_rule(self):
        p2_rule = make_rule(tag_value="P2", max_value=50, min_value=20)
        rule_map = {(MachineType.REDIS.value, "cpu"): [p2_rule]}
        max_value, min_value = _resolve_cluster_load_threshold(
            rule_map,
            {},
            100,
            ClusterType.RedisInstance,
            MachineType.REDIS,
            "cpu",
            {"max": 60, "min": 20},
            {},
        )
        assert (max_value, min_value) == (50, 20)

    def test_tagged_cluster_without_own_rule_falls_back_to_p2(self):
        p2_rule = make_rule(tag_value="P2", max_value=50, min_value=20)
        rule_map = {(MachineType.REDIS.value, "cpu"): [p2_rule]}
        max_value, min_value = _resolve_cluster_load_threshold(
            rule_map,
            {"优先级": {"P0"}},
            100,
            ClusterType.RedisInstance,
            MachineType.REDIS,
            "cpu",
            {"max": 60, "min": 20},
            {},
        )
        assert (max_value, min_value) == (50, 20)

    def test_exact_priority_rule_beats_p2_rule(self):
        p2_rule = make_rule(id=1, tag_value="P2", max_value=50, min_value=20)
        p0_rule = make_rule(id=2, tag_value="P0", max_value=45, min_value=20)
        rule_map = {(MachineType.REDIS.value, "cpu"): [p2_rule, p0_rule]}
        max_value, _ = _resolve_cluster_load_threshold(
            rule_map,
            {"优先级": {"P0"}},
            100,
            ClusterType.RedisInstance,
            MachineType.REDIS,
            "cpu",
            {"max": 60, "min": 20},
            {},
        )
        assert max_value == 45

    def test_untagged_priority_custom_tag_rule_beats_p2(self):
        p2_rule = make_rule(id=1, tag_key="优先级", tag_value="P2", max_value=50, min_value=20)
        custom_rule = make_rule(id=2, tag_key="业务等级", tag_value="核心", max_value=40, min_value=15)
        rule_map = {(MachineType.REDIS.value, "cpu"): [p2_rule, custom_rule]}
        max_value, min_value = _resolve_cluster_load_threshold(
            rule_map,
            {"业务等级": {"核心"}},
            100,
            ClusterType.RedisInstance,
            MachineType.REDIS,
            "cpu",
            {"max": 60, "min": 20},
            {},
        )
        assert (max_value, min_value) == (40, 15)


class TestDefaultP2Rules:
    def test_default_rules_are_p2_and_match_legacy_defaults(self):
        from backend.db_monitor.constants import (
            CLUSTER_LOAD_RULE_DEFAULT_TAG_VALUE,
            CLUSTER_LOAD_RULE_TAG_KEY,
            CLUSTER_MACHINE_LOAD_QUERY_TEMPLATE,
            DEFAULT_CLUSTER_LOAD_RULES,
        )

        expected_count = sum(len(metrics) for metrics in CLUSTER_MACHINE_LOAD_QUERY_TEMPLATE.values())
        assert len(DEFAULT_CLUSTER_LOAD_RULES) == expected_count
        assert all(
            rule["tag_key"] == CLUSTER_LOAD_RULE_TAG_KEY
            and rule["tag_value"] == CLUSTER_LOAD_RULE_DEFAULT_TAG_VALUE
            and rule["db_type"] == DBType.Redis.value
            for rule in DEFAULT_CLUSTER_LOAD_RULES
        )
        template_map = {machine.value: metrics for machine, metrics in CLUSTER_MACHINE_LOAD_QUERY_TEMPLATE.items()}
        for rule in DEFAULT_CLUSTER_LOAD_RULES:
            check = template_map[rule["machine_type"]][rule["metric"]]
            assert (rule["max_value"], rule["min_value"]) == (check["max"], check["min"])

    def test_init_default_rules_inherits_legacy_system_settings(self):
        from backend.configuration.constants import SystemSettingsEnum
        from backend.configuration.models import SystemSettings
        from backend.db_monitor.constants import CLUSTER_MACHINE_LOAD_QUERY_TEMPLATE, DEFAULT_CLUSTER_LOAD_RULES

        ClusterLoadRule.objects.filter(bk_biz_id=0, db_type=DBType.Redis.value).delete()
        SystemSettings.insert_setting_value(
            SystemSettingsEnum.CLUSTER_LOAD_RULE.value,
            {"redis": {"cpu": {"max": 91, "min": 11}}},
        )

        assert ClusterLoadRule.init_default_rules() == len(DEFAULT_CLUSTER_LOAD_RULES)
        assert ClusterLoadRule.init_default_rules() == 0
        cpu_rule = ClusterLoadRule.objects.get(
            bk_biz_id=0,
            db_type=DBType.Redis.value,
            machine_type=MachineType.REDIS.value,
            metric="cpu",
            tag_value="P2",
        )
        assert (cpu_rule.max_value, cpu_rule.min_value) == (91, 11)

        mem_check = CLUSTER_MACHINE_LOAD_QUERY_TEMPLATE[MachineType.REDIS]["mem"]
        mem_rule = ClusterLoadRule.objects.get(
            bk_biz_id=0,
            db_type=DBType.Redis.value,
            machine_type=MachineType.REDIS.value,
            metric="mem",
            tag_value="P2",
        )
        assert (mem_rule.max_value, mem_rule.min_value) == (mem_check["max"], mem_check["min"])


class TestClusterLoadRuleSerializer:
    @staticmethod
    def valid_data(**overrides):
        data = {
            "bk_biz_id": 0,
            "db_type": DBType.Redis.value,
            "cluster_type": ClusterType.RedisInstance.value,
            "tag_key": "优先级",
            "tag_value": "P2",
            "machine_type": MachineType.REDIS.value,
            "metric": "cpu",
            "max_value": 60,
            "min_value": 20,
            "priority": 0,
            "is_enabled": True,
        }
        data.update(overrides)
        return data

    def test_valid_rule(self):
        serializer = ClusterLoadRuleSerializer(data=self.valid_data())
        assert serializer.is_valid(), serializer.errors

    @pytest.mark.parametrize(
        "overrides",
        [
            {"bk_biz_id": -1},
            {"max_value": -1},
            {"min_value": -1},
            {"max_value": float("inf")},
            {"min_value": float("nan")},
            {"max_value": 10, "min_value": 20},
            {"cluster_type": "Redisinstance"},
            {"cluster_type": ClusterType.TenDBHA.value},
            {"metric": "CPU"},
            {"metric": "memory"},
        ],
    )
    def test_invalid_rule_rejected(self, overrides):
        serializer = ClusterLoadRuleSerializer(data=self.valid_data(**overrides))
        assert not serializer.is_valid()

    def test_post_migrate_only_runs_on_default_database(self, monkeypatch):
        from backend.db_monitor.apps import init_cluster_load_default_rules

        calls = []
        monkeypatch.setattr(ClusterLoadRule, "init_default_rules", classmethod(lambda cls: calls.append(1) or 0))
        init_cluster_load_default_rules(sender=None, using="report_db")
        assert calls == []
        init_cluster_load_default_rules(sender=None, using="default")
        assert calls == [1]


class TestQueryClusterLoadWithRule:
    @pytest.fixture
    def cluster_with_p0_tag(self):
        cluster = Cluster.objects.create(
            name="redis-p0",
            bk_biz_id=100,
            cluster_type=ClusterType.RedisInstance.value,
            immute_domain="redis-p0.test.db",
        )
        tag = Tag.objects.create(
            bk_biz_id=100,
            key="优先级",
            value="P0",
            type=TagType.CLUSTER.value,
            creator="test",
            updater="test",
        )
        cluster.tags.add(tag)
        return cluster

    @staticmethod
    def fake_unify_query(params):
        promql = params["query_configs"][0]["promql"]
        if "cpu_summary:usage" in promql:
            value = 55
        elif "mem:pct_used" in promql:
            value = 30
        else:
            value = 3000
        return {
            "series": [
                {
                    "dimensions": {"cluster_domain": "redis-p0.test.db", "ip": "127.0.0.1"},
                    "datapoints": [[value]],
                }
            ]
        }

    @patch("backend.db_monitor.tasks.BKMonitorV3Api.unify_query")
    def test_p0_rule_makes_cluster_high(self, mock_unify_query, cluster_with_p0_tag):
        mock_unify_query.side_effect = self.fake_unify_query
        ClusterLoadRule.objects.create(
            bk_biz_id=0,
            db_type=DBType.Redis.value,
            tag_key="优先级",
            tag_value="P0",
            machine_type=MachineType.REDIS.value,
            metric="cpu",
            max_value=50,
            min_value=20,
            creator="test",
            updater="test",
        )

        load_status_map, _ = query_cluster_load(ClusterType.RedisInstance.value, [cluster_with_p0_tag.immute_domain])
        assert load_status_map[cluster_with_p0_tag.immute_domain]["status"] == "high"

    @patch("backend.db_monitor.tasks.BKMonitorV3Api.unify_query")
    def test_without_rule_cluster_not_high(self, mock_unify_query, cluster_with_p0_tag):
        mock_unify_query.side_effect = self.fake_unify_query
        load_status_map, _ = query_cluster_load(ClusterType.RedisInstance.value, [cluster_with_p0_tag.immute_domain])
        assert load_status_map[cluster_with_p0_tag.immute_domain]["status"] == ""

    @patch("backend.db_monitor.tasks.BKMonitorV3Api.unify_query")
    def test_untagged_cluster_uses_p2_rule(self, mock_unify_query):
        cluster = Cluster.objects.create(
            name="redis-untagged",
            bk_biz_id=100,
            cluster_type=ClusterType.RedisInstance.value,
            immute_domain="redis-untagged.test.db",
        )
        ClusterLoadRule.objects.get_or_create(
            bk_biz_id=100,
            db_type=DBType.Redis.value,
            cluster_type="",
            tag_key="优先级",
            tag_value="P2",
            machine_type=MachineType.REDIS.value,
            metric="cpu",
            defaults={
                "max_value": 50,
                "min_value": 20,
                "creator": "test",
                "updater": "test",
            },
        )
        mock_unify_query.side_effect = lambda params: {
            "series": [
                {
                    "dimensions": {"cluster_domain": "redis-untagged.test.db", "ip": "127.0.0.1"},
                    "datapoints": [[self._metric_value(params)]],
                }
            ]
        }

        load_status_map, _ = query_cluster_load(ClusterType.RedisInstance.value, [cluster.immute_domain])
        assert load_status_map[cluster.immute_domain]["status"] == "high"

    @staticmethod
    def _metric_value(params):
        promql = params["query_configs"][0]["promql"]
        if "cpu_summary:usage" in promql:
            return 55
        if "mem:pct_used" in promql:
            return 30
        return 3000

    @patch("backend.db_monitor.tasks.sync_cluster_load_state")
    @patch("backend.db_monitor.tasks.query_cluster_load")
    def test_query_does_not_update_state_by_default(self, mock_query, mock_sync_state, cluster_with_p0_tag):
        domain = cluster_with_p0_tag.immute_domain
        mock_query.return_value = ({domain: {"status": "high"}}, {domain: {}})

        sync_cluster_load_by_cluster_type(100, ClusterType.RedisInstance.value, 24)
        mock_sync_state.assert_not_called()

        sync_cluster_load_by_cluster_type(100, ClusterType.RedisInstance.value, 24, update_state=True)
        mock_sync_state.assert_called_once()

    @patch("backend.db_monitor.tasks.sync_cluster_load_state")
    @patch("backend.db_monitor.tasks.query_cluster_load")
    def test_state_not_updated_for_custom_time_range(self, mock_query, mock_sync_state, cluster_with_p0_tag):
        domain = cluster_with_p0_tag.immute_domain
        mock_query.return_value = ({domain: {"status": "high"}}, {domain: {}})

        sync_cluster_load_by_cluster_type(100, ClusterType.RedisInstance.value, 12, update_state=True)
        mock_sync_state.assert_not_called()

    def test_load_rule_map_contains_rules_for_cluster_type(self):
        ClusterLoadRule.objects.get_or_create(
            bk_biz_id=0,
            db_type=DBType.Redis.value,
            cluster_type=ClusterType.RedisInstance.value,
            tag_key="优先级",
            tag_value="P0",
            machine_type=MachineType.REDIS.value,
            metric="cpu",
            defaults={
                "max_value": 50,
                "min_value": 20,
                "creator": "test",
                "updater": "test",
            },
        )
        rule_map = _load_cluster_load_rule_map(ClusterType.RedisInstance.value, {100})
        assert len(rule_map[(MachineType.REDIS.value, "cpu")]) >= 1
