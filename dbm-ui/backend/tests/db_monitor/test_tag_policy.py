# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.utils import timezone
from rest_framework import serializers as drf_serializers

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType
from backend.db_meta.enums.comm import TagType
from backend.db_meta.models import Cluster, Tag
from backend.db_monitor import serializers, tag_policy
from backend.db_monitor.constants import TAG_DOMAIN_PLACEHOLDER, TagMatchType, TargetLevel
from backend.db_monitor.handlers import get_policy_threshold
from backend.db_monitor.models import ClusterTagSnapshot, MonitorPolicy
from backend.db_monitor.utils import render_promql_sql_new
from backend.db_monitor.views.policy import MonitorPolicyViewSet
from backend.exceptions import ValidationError

pytestmark = pytest.mark.django_db

BIZ_ID = 6
POLICY_CODE = "actual_cpu_usage"


# ---------------------------------------------------------------------------
# fixtures helpers
# ---------------------------------------------------------------------------
def create_cluster(name, bk_biz_id=BIZ_ID, cluster_type=ClusterType.TenDBHA.value):
    return Cluster.objects.create(
        bk_biz_id=bk_biz_id, cluster_type=cluster_type, name=name, immute_domain=f"{name}.db"
    )


def create_tag(key, value, bk_biz_id=BIZ_ID):
    return Tag.objects.create(bk_biz_id=bk_biz_id, key=key, value=value, type=TagType.CLUSTER)


def diff_and_commit(bk_biz_ids):
    """对比标签快照并提交，模拟任务在策略同步成功后保存快照"""
    affected, changed, pending = tag_policy.diff_cluster_tags(bk_biz_ids)
    tag_policy.commit_cluster_tag_snapshots(pending)
    return affected, changed


def appid_target(bk_biz_id=BIZ_ID):
    return {"level": TargetLevel.APP.value, "rule": {"key": "appid", "method": "eq", "value": [str(bk_biz_id)]}}


def domain_target(domain="mysql-a.db"):
    return {
        "level": TargetLevel.CLUSTER.value,
        "rule": {"key": "cluster_domain", "method": "eq", "value": [domain]},
    }


def create_policy(**kwargs):
    """创建策略，绕过与监控侧的交互"""
    params = {
        "name": f"policy-{uuid4().hex[:8]}",
        "bk_biz_id": BIZ_ID,
        "db_type": DBType.MySQL.value,
        "parent_id": 0,
        "targets": [appid_target()],
        "target_level": TargetLevel.APP.value,
        "target_priority": 1,
        "agg_info": [{"metric_id": "metric"}],
        "test_rules": [{"level": 1, "config": [[{"method": "gte", "threshold": 90}]], "type": "Threshold"}],
        "is_enabled": True,
        "policy_code": POLICY_CODE,
        "creator": "admin",
        "updater": "admin",
    }
    params.update(kwargs)
    with patch.object(MonitorPolicy, "save", MonitorPolicy.local_save):
        return MonitorPolicy.objects.create(**params)


def create_sub_policy(parent, **kwargs):
    params = {"parent_id": parent.id, "target_level": TargetLevel.CLUSTER.value, "target_priority": 100}
    params.update(kwargs)
    return create_policy(**params)


def tag_condition(key, values, match_type=TagMatchType.IN.value):
    return {"key": key, "values": values, "match_type": match_type}


def policy_stub(condition=None, targets=None, promql=None):
    """策略替身：编译和摘要只依赖标签条件、目标、业务、组件，避免为只读逻辑落库"""
    return SimpleNamespace(
        tag_conditions=[condition] if condition else [],
        targets=targets or [],
        bk_biz_id=BIZ_ID,
        db_type=DBType.MySQL.value,
        agg_info=[{"metric_id": "metric", "promql": promql}] if promql else [],
    )


# ---------------------------------------------------------------------------
# 条件编译
# ---------------------------------------------------------------------------
class TestResolveDomains:
    def test_scope_by_biz_and_db_type(self):
        level = create_tag("level", "core")

        matched = create_cluster("mysql-a")
        matched.tags.add(level)

        other_biz_cluster = create_cluster("mysql-b", bk_biz_id=BIZ_ID + 1)
        other_biz_cluster.tags.add(level)

        other_component_cluster = create_cluster("kafka-a", cluster_type=ClusterType.Kafka.value)
        other_component_cluster.tags.add(level)

        domains = tag_policy.resolve_policy_domains(policy_stub(tag_condition("level", ["core"])))
        assert domains == ["mysql-a.db"]

    def test_cross_tag_row_not_matched(self):
        """不同标签行不能互相满足条件（避免 Django 多次 JOIN 造成的误命中）"""
        cluster = create_cluster("mysql-mixed")
        cluster.tags.add(create_tag("level", "core"), create_tag("env", "prod"))

        # 条件为 level in [prod]，env:prod 这一行不能替 level 满足条件
        assert tag_policy.resolve_policy_domains(policy_stub(tag_condition("level", ["prod"]))) == []

    def test_match_types(self):
        level_core, level_normal, env_prod = (
            create_tag("level", "core"),
            create_tag("level", "normal"),
            create_tag("env", "prod"),
        )
        cluster_core = create_cluster("mysql-core")
        cluster_core.tags.add(level_core)
        cluster_normal = create_cluster("mysql-normal")
        cluster_normal.tags.add(level_normal)
        cluster_no_level = create_cluster("mysql-no-level")
        cluster_no_level.tags.add(env_prod)

        # 单值
        single = tag_policy.resolve_policy_domains(policy_stub(tag_condition("level", ["core"], "eq")))
        assert single == ["mysql-core.db"]
        # 多值
        domains = tag_policy.resolve_policy_domains(policy_stub(tag_condition("level", ["core", "normal"])))
        assert domains == ["mysql-core.db", "mysql-normal.db"]
        # 任意值：只要设置了这个标签键就命中
        exists = policy_stub(tag_condition("level", [], "exists"))
        assert tag_policy.resolve_policy_domains(exists) == ["mysql-core.db", "mysql-normal.db"]
        # 未设置标签键的集群不命中
        assert "mysql-no-level.db" not in tag_policy.resolve_policy_domains(exists)
        # 未命中任何集群
        assert tag_policy.resolve_policy_domains(policy_stub(tag_condition("level", ["absent"]))) == []


class TestSummary:
    def test_tag_condition_summary(self):
        single = tag_policy.build_summaries(policy_stub(tag_condition("level", ["core"], "eq")))[0]
        assert "level" in single and "core" in single and ":" in single

        multi = tag_policy.build_summaries(policy_stub(tag_condition("env", ["prod", "stage"])))[0]
        assert "in" in multi and "prod, stage" in multi

        exists = tag_policy.build_summaries(policy_stub(tag_condition("level", [], "exists")))[0]
        assert "level" in exists and exists != single

    def test_object_condition_summary(self):
        """appid 就是策略所属业务，不进展示文本"""
        summaries = tag_policy.build_summaries(policy_stub(targets=[appid_target(), domain_target("a.db")]))
        assert summaries == ["cluster_domain in a.db"]

    def test_target_keyword_excludes_placeholder(self):
        """标签未命中集群时占位域名不进检索关键词，标签摘要仍保留"""
        create_tag("level", "core")
        parent = create_policy()
        sub_policy = create_sub_policy(parent, tag_conditions=[tag_condition("level", ["core"])])

        sub_policy.apply_tag_conditions()
        assert sub_policy.targets[-1]["rule"]["value"] == [TAG_DOMAIN_PLACEHOLDER]

        sub_policy.calc_from_targets()
        assert TAG_DOMAIN_PLACEHOLDER not in sub_policy.target_keyword
        assert "level" in sub_policy.target_keyword
        assert "core" in sub_policy.target_keyword


class TestConditionStatus:
    def test_valid_partial_invalid(self):
        create_tag("level", "core")
        create_tag("level", "normal")

        assert tag_policy.build_condition_status(BIZ_ID, [])["status"] == "valid"

        status = tag_policy.build_condition_status(BIZ_ID, [tag_condition("level", ["core"], "eq")])
        assert status == {"status": "valid", "invalid_values": []}

        # 部分值已被删除
        status = tag_policy.build_condition_status(BIZ_ID, [tag_condition("level", ["core", "deleted"])])
        assert status == {"status": "partial", "invalid_values": ["deleted"]}

        # 标签键已被删除
        status = tag_policy.build_condition_status(BIZ_ID, [tag_condition("deleted-key", ["core"])])
        assert status["status"] == "invalid"

        # 所选值全部被删除
        status = tag_policy.build_condition_status(BIZ_ID, [tag_condition("level", ["deleted"])])
        assert status == {"status": "invalid", "invalid_values": ["deleted"]}

    def test_cache_avoids_extra_query(self):
        """传入预加载的标签值映射时不再查库，缓存缺失的键按标签键已删除处理"""
        cache = {(BIZ_ID, "level"): {"core", "normal"}}
        with patch.object(tag_policy, "get_tag_values") as mocked:
            status = tag_policy.build_condition_status(
                BIZ_ID, [tag_condition("level", ["core", "deleted"])], tag_values_cache=cache
            )
            assert status == {"status": "partial", "invalid_values": ["deleted"]}
            assert (
                tag_policy.build_condition_status(BIZ_ID, [tag_condition("absent", ["x"])], tag_values_cache=cache)[
                    "status"
                ]
                == "invalid"
            )
        mocked.assert_not_called()


class TestListSerializerTagStatus:
    def test_tag_values_preloaded_for_list(self):
        """列表序列化在视图 context 一次性预加载标签值，get_tag_condition_status 不再逐条查库"""
        create_tag("level", "core")
        create_tag("level", "normal")
        parent = create_policy()
        policies = [
            create_sub_policy(parent, tag_conditions=[tag_condition("level", ["core"])]),
            create_sub_policy(parent, tag_conditions=[tag_condition("level", ["normal", "deleted"])]),
        ]

        view = MonitorPolicyViewSet()
        view.action = "list"
        view.format_kwarg = None
        view.kwargs = {}
        view.request = SimpleNamespace(query_params={"bk_biz_id": str(BIZ_ID)})
        context = view.get_serializer_context()
        context["events"] = {}

        serializer = serializers.MonitorPolicyListSerializer(policies, many=True, context=context)
        with patch.object(tag_policy, "get_tag_values") as mocked:
            data = serializer.data
        mocked.assert_not_called()
        assert [item["tag_condition_status"]["status"] for item in data] == ["valid", "partial"]


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
class TestValidateTagConditions:
    def test_key_and_values(self):
        create_tag("level", "core")
        parent = create_policy()
        sub_policy = create_sub_policy(parent)

        # 空条件直接通过（按对象条件）
        tag_policy.validate_tag_conditions(BIZ_ID, parent.id, [])

        with pytest.raises(ValidationError) as exc:
            tag_policy.validate_tag_conditions(BIZ_ID, parent.id, [tag_condition("not-exist", ["core"])])
        assert "不存在" in exc.value.message or "not-exist" in exc.value.message

        with pytest.raises(ValidationError) as exc:
            tag_policy.validate_tag_conditions(BIZ_ID, parent.id, [tag_condition("level", ["deleted"])])
        assert exc.value.data == {"invalid_values": ["deleted"]}

        # 正常条件通过
        tag_policy.validate_tag_conditions(
            BIZ_ID, parent.id, [tag_condition("level", ["core"])], policy_id=sub_policy.id
        )

    def test_only_sub_policy(self):
        create_tag("level", "core")
        with pytest.raises(ValidationError):
            tag_policy.validate_tag_conditions(BIZ_ID, 0, [tag_condition("level", ["core"])])

    def test_value_range_conflict(self):
        tag_core, tag_normal, tag_dev = (
            create_tag("level", "core"),
            create_tag("level", "normal"),
            create_tag("level", "dev"),
        )
        env_prod = create_tag("env", "prod")
        parent = create_policy()
        create_sub_policy(parent, name="sibling", tag_conditions=[tag_condition("level", ["core", "normal"])])

        # 有共同值 -> 拦截
        with pytest.raises(ValidationError):
            tag_policy.validate_tag_conditions(BIZ_ID, parent.id, [tag_condition("level", ["normal", "dev"])])

        # 值集合无交集 -> 允许
        tag_policy.validate_tag_conditions(BIZ_ID, parent.id, [tag_condition("level", ["dev"])])

        # 不同标签键 -> 允许
        tag_policy.validate_tag_conditions(BIZ_ID, parent.id, [tag_condition("env", ["prod"])])

        # 任意值 -> 与同键任一条件重叠
        with pytest.raises(ValidationError):
            tag_policy.validate_tag_conditions(BIZ_ID, parent.id, [tag_condition("level", [], "exists")])

        assert (tag_core.value, tag_normal.value, tag_dev.value, env_prod.value) == ("core", "normal", "dev", "prod")

    def test_disabled_sibling_still_occupies_range(self):
        create_tag("level", "core")
        parent = create_policy()
        create_sub_policy(
            parent,
            name="disabled-sibling",
            is_enabled=False,
            tag_conditions=[tag_condition("level", ["core"])],
        )

        with pytest.raises(ValidationError):
            tag_policy.validate_tag_conditions(BIZ_ID, parent.id, [tag_condition("level", ["core"])])

    def test_edit_self_excluded(self):
        create_tag("level", "core")
        parent = create_policy()
        sub_policy = create_sub_policy(parent, tag_conditions=[tag_condition("level", ["core"])])

        # 编辑自身时排除自己，不应判定为冲突
        tag_policy.validate_tag_conditions(
            BIZ_ID, parent.id, [tag_condition("level", ["core"])], policy_id=sub_policy.id
        )

    def test_sibling_in_other_biz_not_conflict(self):
        """子策略都挂在平台策略下，不同业务的子策略不应互相判定冲突"""
        create_tag("level", "core")
        platform_policy = create_policy(bk_biz_id=0)
        create_sub_policy(
            platform_policy,
            bk_biz_id=BIZ_ID + 1,
            name="other-biz-sibling",
            tag_conditions=[tag_condition("level", ["core"])],
        )

        # 当前业务保存相同的标签值域不应被拦截
        tag_policy.validate_tag_conditions(BIZ_ID, platform_policy.id, [tag_condition("level", ["core"])])


# ---------------------------------------------------------------------------
# 快照对比
# ---------------------------------------------------------------------------
class TestDiffClusterTags:
    def test_create_update_delete(self):
        level_core = create_tag("level", "core")
        cluster_a = create_cluster("mysql-a")
        cluster_a.tags.add(level_core)
        cluster_b = create_cluster("mysql-b")

        affected, changed = diff_and_commit([BIZ_ID])
        assert affected == {(BIZ_ID, DBType.MySQL.value)}
        assert changed == 2
        assert ClusterTagSnapshot.objects.filter(bk_biz_id=BIZ_ID).count() == 2

        # 无变化
        affected, changed = diff_and_commit([BIZ_ID])
        assert (affected, changed) == (set(), 0)

        # 标签变化
        cluster_b.tags.add(level_core)
        affected, changed = diff_and_commit([BIZ_ID])
        assert affected == {(BIZ_ID, DBType.MySQL.value)}
        assert changed == 1

        # 集群删除
        cluster_b.delete()
        affected, changed = diff_and_commit([BIZ_ID])
        assert affected == {(BIZ_ID, DBType.MySQL.value)}
        assert changed == 1
        assert ClusterTagSnapshot.objects.filter(bk_biz_id=BIZ_ID).count() == 1

    def test_cluster_type_change_in_same_db_type_ignored(self):
        """同一 db_type 内换集群类型不影响命中结果，不触发重算"""
        create_cluster("mysql-a")
        diff_and_commit([BIZ_ID])

        Cluster.objects.filter(immute_domain="mysql-a.db").update(cluster_type=ClusterType.TenDBSingle.value)

        affected, changed = diff_and_commit([BIZ_ID])
        assert (affected, changed) == (set(), 0)

    def test_non_cluster_type_tag_ignored(self):
        """非集群类型标签不进入指纹，与 resolve_policy_domains 的匹配口径一致"""
        cluster = create_cluster("mysql-a")
        diff_and_commit([BIZ_ID])

        resource_tag = Tag.objects.create(
            bk_biz_id=BIZ_ID, key="resource-key", value="resource-value", type=TagType.RESOURCE
        )
        cluster.tags.add(resource_tag)

        affected, changed = diff_and_commit([BIZ_ID])
        assert (affected, changed) == (set(), 0)

    def test_domain_change_triggers_recompute(self):
        """集群域名变了同样要触发重算，否则监控目标会停留在旧域名"""
        create_cluster("mysql-a")
        diff_and_commit([BIZ_ID])

        Cluster.objects.filter(immute_domain="mysql-a.db").update(immute_domain="mysql-a-new.db")

        affected, changed = diff_and_commit([BIZ_ID])
        assert affected == {(BIZ_ID, DBType.MySQL.value)}
        assert changed == 1
        assert ClusterTagSnapshot.objects.get(bk_biz_id=BIZ_ID).immute_domain == "mysql-a-new.db"

        # 快照已刷新，再次对比无变化
        assert diff_and_commit([BIZ_ID]) == (set(), 0)

    def test_snapshot_not_saved_until_committed(self):
        """diff 只计算变更，不落快照；未 commit 时下一轮还能识别到同一变更"""
        create_cluster("mysql-a")

        affected, changed, pending = tag_policy.diff_cluster_tags([BIZ_ID])
        assert changed == 1
        assert not ClusterTagSnapshot.objects.exists()

        # 未提交时再次 diff 仍会识别为变更（模拟上一轮同步失败）
        affected, changed, pending = tag_policy.diff_cluster_tags([BIZ_ID])
        assert changed == 1

        tag_policy.commit_cluster_tag_snapshots(pending)
        assert ClusterTagSnapshot.objects.filter(bk_biz_id=BIZ_ID).exists()
        assert diff_and_commit([BIZ_ID]) == (set(), 0)


class TestCleanupSnapshots:
    def test_keep_current_biz_and_remove_others(self):
        create_cluster("mysql-a", bk_biz_id=BIZ_ID)
        create_cluster("mysql-b", bk_biz_id=BIZ_ID + 1)
        diff_and_commit([BIZ_ID, BIZ_ID + 1])

        tag_policy.cleanup_snapshots([BIZ_ID])
        assert list(ClusterTagSnapshot.objects.values_list("bk_biz_id", flat=True)) == [BIZ_ID]

    def test_empty_biz_ids_removes_all_snapshots(self):
        """标签策略被全部删除时 biz_ids 为空，历史快照也要清干净"""
        create_cluster("mysql-a", bk_biz_id=BIZ_ID)
        diff_and_commit([BIZ_ID])
        assert ClusterTagSnapshot.objects.exists()

        tag_policy.cleanup_snapshots([])
        assert not ClusterTagSnapshot.objects.exists()


class TestBuildTagTargets:
    """标签模式下 targets 全部由后端重建，不依赖前端传参"""

    def test_appid_injected_when_absent(self):
        targets = tag_policy.build_tag_targets(policy_stub(), ["mysql-a.db"])
        assert targets[0] == appid_target()
        assert targets[-1]["rule"]["key"] == TargetLevel.CLUSTER.value
        assert targets[-1]["rule"]["value"] == ["mysql-a.db"]

    def test_appid_rebuilt_from_policy_biz(self):
        """前端传了别的业务的 appid 也会被覆盖，避免策略跨业务"""
        targets = tag_policy.build_tag_targets(policy_stub(targets=[appid_target(BIZ_ID + 1)]), ["mysql-a.db"])
        assert [target for target in targets if target["rule"]["key"] == "appid"] == [appid_target()]

    def test_other_object_conditions_dropped(self):
        """残留的对象条件不报错，但重建时一律丢弃，避免缩小匹配范围"""
        platform = {"level": TargetLevel.PLATFORM.value, "rule": {"key": "platform", "method": "eq", "value": []}}
        module = {
            "level": TargetLevel.MODULE.value,
            "rule": {"key": TargetLevel.MODULE.value, "method": "eq", "value": ["1"]},
        }
        topic = {
            "level": TargetLevel.CUSTOM.value,
            "rule": {"key": "topic", "method": "eq", "value": ["topic-a"]},
        }
        targets = tag_policy.build_tag_targets(policy_stub(targets=[platform, module, topic]), ["mysql-a.db"])
        assert [target["rule"]["key"] for target in targets] == [TargetLevel.APP.value, TargetLevel.CLUSTER.value]

    def test_old_domain_target_replaced(self):
        targets = tag_policy.build_tag_targets(
            policy_stub(targets=[appid_target(), domain_target("old.db")]), ["a.db", "b.db"]
        )
        assert targets[-1]["rule"]["value"] == ["a.db", "b.db"]

    def test_empty_domains_use_placeholder(self):
        targets = tag_policy.build_tag_targets(policy_stub(), [])
        assert targets[-1]["rule"]["value"] == [TAG_DOMAIN_PLACEHOLDER]

    def test_promql_policy_uses_promql_operator(self):
        """PromQL 策略用 =：eq 会拼出非法 PromQL，阈值匹配也认不出"""
        targets = tag_policy.build_tag_targets(policy_stub(promql="sum(metric)"), ["mysql-a.db"])
        assert [target["rule"]["method"] for target in targets] == ["=", "="]

    def test_normal_policy_uses_eq_operator(self):
        targets = tag_policy.build_tag_targets(policy_stub(), ["mysql-a.db"])
        assert [target["rule"]["method"] for target in targets] == ["eq", "eq"]


class TestPromqlRendering:
    """PromQL 模板渲染：标签模式生成的 targets 必须能渲染成合法 PromQL"""

    TEMPLATE = 'max by (cluster_domain) (metric{cluster_domain=~"{cluster_domains}"}[1m])'

    def render(self, domains):
        targets = tag_policy.build_tag_targets(policy_stub(promql=self.TEMPLATE), domains)
        return render_promql_sql_new(self.TEMPLATE, [target["rule"] for target in targets])

    def test_single_domain(self):
        sql = self.render(["mysql-a.db"])
        assert 'cluster_domain="mysql-a.db"' in sql
        assert 'appid="6"' in sql
        assert "eq" not in sql

    def test_multiple_domains(self):
        sql = self.render(["mysql-a.db", "mysql-b.db"])
        assert 'cluster_domain=~"^(mysql-a.db|mysql-b.db)$"' in sql

    def test_no_domain_uses_placeholder(self):
        sql = self.render([])
        assert 'cluster_domain="__dbm_tag_no_match__"' in sql


class TestSaveSerializer:
    """保存子策略的入参校验"""

    def test_omitted_tag_conditions_not_injected(self):
        """未传 tag_conditions 时不能自动补空列表，否则会清空已有标签策略"""
        serializer = serializers.MonitorPolicyUpdateSerializer()
        assert serializer.fields["tag_conditions"].default is drf_serializers.empty

    def test_tag_mode_without_targets(self):
        """按集群标签保存时不传 targets 也能通过校验"""
        serializer = serializers.MonitorPolicyUpdateSerializer()
        attrs = serializer.validate({"tag_conditions": [tag_condition("level", ["core"])]})
        assert attrs["tag_conditions"] == [tag_condition("level", ["core"])]

    def test_tag_mode_allows_echoed_appid_and_domain(self):
        """回显时带回 appid / cluster_domain 不报错，后端会覆盖"""
        serializer = serializers.MonitorPolicyUpdateSerializer()
        attrs = serializer.validate(
            {"targets": [appid_target(), domain_target()], "tag_conditions": [tag_condition("level", ["core"])]}
        )
        assert attrs["targets"]

    def test_tag_mode_ignores_object_conditions(self):
        """切配置方式时前端可能残留对象条件，后端不报错，重建时丢弃"""
        serializer = serializers.MonitorPolicyUpdateSerializer()
        module_target = {
            "level": TargetLevel.MODULE.value,
            "rule": {"key": TargetLevel.MODULE.value, "method": "eq", "value": ["1"]},
        }
        attrs = serializer.validate({"targets": [module_target], "tag_conditions": [tag_condition("level", ["core"])]})
        assert attrs["tag_conditions"] == [tag_condition("level", ["core"])]

    def test_single_tag_key_only(self):
        serializer = serializers.MonitorPolicyUpdateSerializer()
        with pytest.raises(drf_serializers.ValidationError) as exc:
            serializer.validate({"tag_conditions": [tag_condition("level", ["core"]), tag_condition("env", ["prod"])]})
        assert "最多只能配置一个标签键" in str(exc.value)

    def test_object_mode_requires_targets(self):
        serializer = serializers.MonitorPolicyUpdateSerializer()
        with pytest.raises(drf_serializers.ValidationError) as exc:
            serializer.validate({"targets": []})
        assert "请选择监控目标" in str(exc.value)

    def test_clone_tag_mode_skips_appid_check(self):
        """克隆时不传 appid 也不应报「告警目标包含当前业务」"""
        serializer = serializers.MonitorPolicyCloneSerializer()
        attrs = serializer.validate({"bk_biz_id": BIZ_ID, "tag_conditions": [tag_condition("level", ["core"])]})
        assert attrs["bk_biz_id"] == BIZ_ID


class TestApplyTagConditions:
    def test_rebuilds_appid_and_domain_without_frontend_targets(self):
        level_core = create_tag("level", "core")
        cluster = create_cluster("mysql-a")
        cluster.tags.add(level_core)

        parent = create_policy()
        sub_policy = create_sub_policy(parent, tag_conditions=[tag_condition("level", ["core"])], targets=[])

        sub_policy.apply_tag_conditions()
        assert sub_policy.targets[0] == appid_target()
        assert sub_policy.targets[-1]["rule"]["value"] == ["mysql-a.db"]


class TestSyncPolicy:
    def test_sync_policy_writes_targets_only(self):
        level_core = create_tag("level", "core")
        cluster = create_cluster("mysql-a")
        cluster.tags.add(level_core)

        parent = create_policy()
        sub_policy = create_sub_policy(parent, tag_conditions=[tag_condition("level", ["core"])])

        details = {"id": 1, "items": []}
        with patch.object(MonitorPolicy, "patch_all", return_value=details), patch(
            "backend.db_monitor.models.alarm.bkm_save_alarm_strategy", return_value=details
        ):
            assert tag_policy.sync_policy(sub_policy.id) is True

            sub_policy.refresh_from_db()
            assert sub_policy.tag_conditions == [tag_condition("level", ["core"])]
            assert sub_policy.targets[-1]["rule"]["value"] == ["mysql-a.db"]

            # 结果未变化时不再回写监控
            assert tag_policy.sync_policy(sub_policy.id) is False

    def test_skip_when_policy_saved_during_sync(self):
        """计算期间用户保存过策略时放弃本轮，避免用旧条件算出的 targets 覆盖用户写入"""
        level_core = create_tag("level", "core")
        cluster = create_cluster("mysql-a")
        cluster.tags.add(level_core)

        parent = create_policy()
        sub_policy = create_sub_policy(parent, tag_conditions=[tag_condition("level", ["core"])])

        def touch_and_resolve(policy):
            # 模拟用户在此期间保存：update_at 前进
            MonitorPolicy.objects.filter(id=policy.id).update(update_at=timezone.now() + timedelta(seconds=5))
            return ["mysql-a.db"]

        details = {"id": 1, "items": []}
        with patch.object(tag_policy, "resolve_policy_domains", side_effect=touch_and_resolve), patch.object(
            MonitorPolicy, "patch_all", return_value=details
        ), patch("backend.db_monitor.models.alarm.bkm_save_alarm_strategy", return_value=details):
            assert tag_policy.sync_policy(sub_policy.id) is False

        sub_policy.refresh_from_db()
        # 未写入编译结果
        assert all(target["rule"]["key"] != TargetLevel.CLUSTER.value for target in sub_policy.targets)

    def test_patch_priority_skips_tag_compile(self):
        """skip_tag_compile=True 时不再查库编译，直接使用已算好的 targets"""
        create_tag("level", "core")
        parent = create_policy(details={"items": []})
        sub_policy = create_sub_policy(
            parent,
            tag_conditions=[tag_condition("level", ["core"])],
            targets=[appid_target(), domain_target("prebuilt.db")],
            details={"items": []},
        )

        with patch.object(tag_policy, "resolve_policy_domains") as resolver:
            details = sub_policy.patch_priority_and_agg_conditions({"items": []}, skip_tag_compile=True)

        resolver.assert_not_called()
        assert sub_policy.targets[-1]["rule"]["value"] == ["prebuilt.db"]
        assert details["priority"] == 80

    def test_sync_policy_skips_tag_compile_on_save(self):
        """sync_policy 保存时显式跳过重复编译"""
        level_core = create_tag("level", "core")
        cluster = create_cluster("mysql-a")
        cluster.tags.add(level_core)

        parent = create_policy()
        sub_policy = create_sub_policy(parent, tag_conditions=[tag_condition("level", ["core"])])

        captured = {}

        def fake_save(policy_self, *args, **kwargs):
            captured["skip_tag_compile"] = kwargs.get("skip_tag_compile")
            captured["targets"] = policy_self.targets

        with patch.object(MonitorPolicy, "save", fake_save):
            assert tag_policy.sync_policy(sub_policy.id) is True

        assert captured["skip_tag_compile"] is True
        assert captured["targets"][-1]["rule"]["value"] == ["mysql-a.db"]


# ---------------------------------------------------------------------------
# 命中优先级
# ---------------------------------------------------------------------------
class TestGetPolicyThreshold:
    def test_object_condition_wins_over_tag_condition(self):
        level_core = create_tag("level", "core")
        cluster = create_cluster("mysql-a")
        cluster.tags.add(level_core)

        parent = create_policy()
        domain_target = {
            "level": TargetLevel.CLUSTER.value,
            "rule": {"key": "cluster_domain", "method": "eq", "value": ["mysql-a.db"]},
        }
        object_rule = [{"level": 1, "config": [[{"method": "gte", "threshold": 90}]], "type": "Threshold"}]
        tag_rule = [{"level": 1, "config": [[{"method": "gte", "threshold": 80}]], "type": "Threshold"}]

        object_policy = create_sub_policy(parent, name="object", targets=[domain_target], test_rules=object_rule)
        tag_sub_policy = create_sub_policy(
            parent,
            name="tag",
            targets=[domain_target],
            tag_conditions=[tag_condition("level", ["core"])],
            test_rules=tag_rule,
        )
        # 标签策略更晚创建，仍应让位给按对象条件的策略
        MonitorPolicy.objects.filter(id=object_policy.id).update(create_at=timezone.now() - timedelta(days=1))
        MonitorPolicy.objects.filter(id=tag_sub_policy.id).update(create_at=timezone.now())

        result = get_policy_threshold(
            db_type=DBType.MySQL.value,
            policy_code=POLICY_CODE,
            bk_biz_id=BIZ_ID,
            cluster_id=str(cluster.id),
        )
        assert result[cluster.id] == object_rule

    def test_newest_tag_condition_wins(self):
        level_core = create_tag("level", "core")
        cluster = create_cluster("mysql-a")
        cluster.tags.add(level_core)

        parent = create_policy()
        domain_target = {
            "level": TargetLevel.CLUSTER.value,
            "rule": {"key": "cluster_domain", "method": "eq", "value": ["mysql-a.db"]},
        }
        old_rule = [{"level": 1, "config": [[{"method": "gte", "threshold": 70}]], "type": "Threshold"}]
        new_rule = [{"level": 1, "config": [[{"method": "gte", "threshold": 60}]], "type": "Threshold"}]

        old_policy = create_sub_policy(
            parent,
            name="old-tag",
            targets=[domain_target],
            tag_conditions=[tag_condition("level", ["core"])],
            test_rules=old_rule,
        )
        new_policy = create_sub_policy(
            parent,
            name="new-tag",
            targets=[domain_target],
            tag_conditions=[tag_condition("level", ["core"], "eq")],
            test_rules=new_rule,
        )
        MonitorPolicy.objects.filter(id=old_policy.id).update(create_at=timezone.now() - timedelta(days=1))
        MonitorPolicy.objects.filter(id=new_policy.id).update(create_at=timezone.now())

        result = get_policy_threshold(
            db_type=DBType.MySQL.value,
            policy_code=POLICY_CODE,
            bk_biz_id=BIZ_ID,
            cluster_id=str(cluster.id),
        )
        assert result[cluster.id] == new_rule

    def test_promql_tag_condition_matched(self):
        """PromQL 类型标签子策略必须用 = 才能命中阈值查询"""
        level_core = create_tag("level", "core")
        cluster = create_cluster("mysql-a")
        cluster.tags.add(level_core)

        parent = create_policy()
        domain_target = {
            "level": TargetLevel.CLUSTER.value,
            "rule": {"key": "cluster_domain", "method": "=", "value": ["mysql-a.db"]},
        }
        rule = [{"level": 1, "config": [[{"method": "gte", "threshold": 90}]], "type": "Threshold"}]
        create_sub_policy(
            parent,
            name="promql-tag",
            targets=[appid_target(), domain_target],
            tag_conditions=[tag_condition("level", ["core"])],
            agg_info=[{"metric_id": "metric", "promql": "sum(metric)"}],
            test_rules=rule,
        )

        result = get_policy_threshold(
            db_type=DBType.MySQL.value,
            policy_code=POLICY_CODE,
            bk_biz_id=BIZ_ID,
            cluster_id=str(cluster.id),
        )
        assert result[cluster.id] == rule
