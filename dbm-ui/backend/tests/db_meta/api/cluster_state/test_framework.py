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
import logging
import random
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

import pytest

from backend.db_meta.api.cluster_state import (
    ClusterStateSchema,
    ClusterStateService,
    CommonClusterStateSchema,
    observe,
    register_state_schema,
    registry,
)
from backend.db_meta.api.cluster_state.checks import check_cluster_state_schemas
from backend.db_meta.api.cluster_state.fields import CapacityField, PhaseField
from backend.db_meta.api.cluster_state.fields.base import NativeStateField, StoredStateField
from backend.db_meta.api.cluster_state.filters import filter_by_states
from backend.db_meta.api.cluster_state.schemas.mysql import MySQLHAStateSchema
from backend.db_meta.api.cluster_state.values import StateFilter
from backend.db_meta.enums import ClusterType, DrillDownType, StateValueType
from backend.db_meta.exceptions import ClusterStateException
from backend.db_meta.models import Cluster, ClusterState, Machine
from backend.exceptions import ValidationError
from backend.tests.db_meta.api.cluster_state.base import StateFieldTestCase, create_cluster

pytestmark = pytest.mark.django_db


@dataclass
class DemoExtra:
    reason: str
    count: int = 0


class DemoSwitchField(StoredStateField):
    name = "demo switch"
    value_type = StateValueType.BOOL.value
    default_value = False
    filterable = True
    writable = True
    extra_class = DemoExtra


class DemoLevelField(StoredStateField):
    name = "demo level"
    value_type = StateValueType.ENUM.value
    choices = [("low", "低"), ("high", "高")]


class DemoUsageField(StoredStateField):
    name = "demo usage"
    value_type = StateValueType.NUMBER.value
    filterable = True


class DemoNoteField(StoredStateField):
    name = "demo note"
    value_type = StateValueType.STR.value
    filterable = True


class DemoSchema(CommonClusterStateSchema):
    switch = DemoSwitchField()
    level = DemoLevelField()
    usage = DemoUsageField()
    note = DemoNoteField()
    running_ticket = None


@pytest.fixture
def demo_schema(monkeypatch):
    schemas = {**registry.get_registered_schemas(), ClusterType.TenDBHA.value: DemoSchema}
    monkeypatch.setattr(registry, "_schema_registry", schemas)
    monkeypatch.setattr(registry, "_schema_conflicts", [])
    return DemoSchema


@pytest.fixture
def bk_biz_id():
    return random.randint(100000, 200000)


@pytest.fixture
def clusters(demo_schema, bk_biz_id):
    return [create_cluster(ClusterType.TenDBHA.value, bk_biz_id) for _ in range(3)]


class TestSchema:
    def test_inherit_and_remove_fields(self):
        assert set(DemoSchema.get_fields()) == {"phase", "status", "switch", "level", "usage", "note"}
        assert DemoSchema.get_field("switch").key == "switch"
        assert "running_ticket" in CommonClusterStateSchema.get_fields()

    def test_fields_as_class_attributes(self):
        assert DemoSchema.switch is DemoSchema.get_field("switch")
        assert CommonClusterStateSchema.phase.key == "phase"
        # 继承来的字段与父类是同一个实例，移除的字段为 None
        assert DemoSchema.phase is CommonClusterStateSchema.phase
        assert DemoSchema.running_ticket is None

    def test_declared_key(self):
        assert CommonClusterStateSchema.phase.key == PhaseField.key == "phase"
        assert MySQLHAStateSchema.capacity.key == CapacityField.key

        with pytest.raises(TypeError, match="declares key 'capacity'"):

            class WrongKeySchema(ClusterStateSchema):
                cap = CapacityField()

        with pytest.raises(TypeError, match="key"):
            DemoSwitchField(key="other")

    def test_field_name_shadowing_method(self):
        with pytest.raises(TypeError, match="get_fields"):

            class BadSchema(ClusterStateSchema):
                get_fields = DemoSwitchField()

    def test_reserved_field_names(self):
        # 过滤条件以 kwargs 传给 ClusterStateService.batch_get，字段名不能与其参数名重名或包含 __
        for name in ["clusters", "keys", "strict", "cluster_types", "demo__switch"]:
            with pytest.raises(TypeError, match="must not be one of"):
                type("ReservedSchema", (ClusterStateSchema,), {name: DemoSwitchField()})


class TestStoredField(StateFieldTestCase):
    cluster_type = ClusterType.TenDBHA.value

    def test_mark_is_sparse(self, clusters):
        cluster = clusters[0]
        ClusterStateService.mark(cluster.id, "switch", True, operator="admin")
        record = ClusterState.objects.get(cluster_id=cluster.id, state_key="switch")
        assert (record.state_value_type, record.state_int_value, record.state_str_value) == ("int", 1, None)
        assert self.get_state(cluster, "switch").value is True

        ClusterStateService.mark(cluster.id, "switch", False, operator="admin")
        assert not ClusterState.objects.filter(cluster_id=cluster.id, state_key="switch").exists()
        assert self.get_state(cluster, "switch").value is False

        ClusterStateService.mark(cluster.id, "switch", True)
        ClusterStateService.unmark(cluster.id, "switch")
        assert not ClusterState.objects.filter(cluster_id=cluster.id).exists()

    def test_mark_audit_fields(self, clusters):
        cluster = clusters[0]
        ClusterStateService.mark(cluster.id, "level", "low", operator="alice")
        ClusterStateService.mark(cluster.id, "level", "high", operator="bob")
        record = ClusterState.objects.get(cluster_id=cluster.id, state_key="level")
        assert (record.creator, record.updater, record.state_str_value) == ("alice", "bob", "high")
        assert ClusterState.objects.filter(cluster_id=cluster.id, state_key="level").count() == 1

    def test_extra_dataclass(self, clusters):
        cluster = clusters[0]
        ClusterStateService.mark(cluster.id, "switch", True, extra={"reason": "maintain"})
        state = self.get_state(cluster, "switch")
        assert state.detail == DemoExtra(reason="maintain", count=0)

        ClusterStateService.mark(cluster.id, "switch", True, extra=DemoExtra(reason="drill", count=2))
        assert self.get_state(cluster, "switch").detail == DemoExtra(reason="drill", count=2)

        ClusterState.objects.filter(cluster_id=cluster.id).update(extra={"reason": "old", "removed_key": 1})
        assert self.get_state(cluster, "switch").detail == DemoExtra(reason="old")

    def test_invalid_extra(self, clusters):
        cluster = clusters[0]
        with pytest.raises(ClusterStateException):
            ClusterStateService.mark(cluster.id, "switch", True, extra={"count": 1})
        with pytest.raises(ClusterStateException):
            ClusterStateService.mark(cluster.id, "level", "low", extra={"reason": "x"})
        assert not ClusterState.objects.filter(cluster_id=cluster.id).exists()

    def test_invalid_mark(self, clusters):
        cluster = clusters[0]
        with pytest.raises(ClusterStateException):
            ClusterStateService.mark(cluster.id, "level", "unknown")
        with pytest.raises(ClusterStateException):
            ClusterStateService.mark(cluster.id, "not_declared", 1)
        with pytest.raises(ClusterStateException):
            ClusterStateService.mark(cluster.id, "phase", "offline")
        with pytest.raises(ClusterStateException):
            ClusterStateService.mark(-1, "switch", True)
        assert not ClusterState.objects.filter(cluster_id=cluster.id).exists()

    def test_filter_bool_with_default(self, clusters):
        ClusterStateService.mark(clusters[0].id, "switch", True)
        ids = [cluster.id for cluster in clusters]
        assert self.filter_cluster_ids("state__switch", "true", clusters) == {ids[0]}
        assert self.filter_cluster_ids("state__switch", "false", clusters) == {ids[1], ids[2]}
        assert self.filter_cluster_ids("state__switch", "true,false", clusters) == set(ids)

        # 值等于默认值但带 extra 时会保留行，也要按默认值命中
        ClusterStateService.mark(clusters[1].id, "switch", False, extra={"reason": "keep"})
        assert ClusterState.objects.filter(cluster_id=ids[1], state_key="switch").exists()
        assert self.filter_cluster_ids("state__switch", "false", clusters) == {ids[1], ids[2]}
        assert self.filter_cluster_ids("state__switch", "true", clusters) == {ids[0]}

    def test_filter_number_range(self, clusters):
        ClusterStateService.mark(clusters[0].id, "usage", 50)
        ClusterStateService.mark(clusters[1].id, "usage", 90)
        ids = [cluster.id for cluster in clusters]
        assert self.filter_cluster_ids("state__usage__gte", "60", clusters) == {ids[1]}
        # 没有默认值时没有行表示未采集，范围过滤不命中
        assert self.filter_cluster_ids("state__usage__lte", "60", clusters) == {ids[0]}
        assert self.filter_cluster_ids("state__usage", "50,90", clusters) == {ids[0], ids[1]}
        assert self.get_state(clusters[2], "usage").value is None

    def test_str_value(self, clusters):
        ClusterStateService.mark(clusters[0].id, "note", "a" * 256)
        ClusterStateService.mark(clusters[1].id, "note", "maintain")
        record = ClusterState.objects.get(cluster_id=clusters[1].id, state_key="note")
        assert (record.state_value_type, record.state_str_value, record.state_int_value) == ("str", "maintain", None)
        assert self.get_state(clusters[1], "note").display == "maintain"
        assert self.filter_cluster_ids("state__note", "maintain", clusters) == {clusters[1].id}
        with pytest.raises(ClusterStateException):
            ClusterStateService.mark(clusters[2].id, "note", "a" * 257)

    def test_filter_invalid_params(self, clusters):
        for param, raw in [
            ("state__not_declared", "1"),
            ("state__level", "low"),
            ("state__switch__gte", "1"),
            ("state__switch", "maybe"),
            ("state__usage__gte", "1,2"),
            ("state__note__gte", "a"),
        ]:
            with pytest.raises(ValidationError):
                self.filter_cluster_ids(param, raw, clusters)

    def test_clear(self, clusters):
        ClusterStateService.mark(clusters[0].id, "switch", True)
        ClusterStateService.mark(clusters[1].id, "switch", True)
        ClusterStateService.clear(clusters[0].id)
        assert not ClusterState.objects.filter(cluster_id=clusters[0].id).exists()
        assert ClusterState.objects.filter(cluster_id=clusters[1].id).exists()

    def test_clear_orphans(self, clusters):
        ClusterStateService.mark(clusters[0].id, "switch", True)
        ClusterState.objects.create(cluster_id=-100, state_key="switch", state_value_type="int", state_int_value=1)
        assert ClusterStateService.clear_orphans() == 1
        assert not ClusterState.objects.filter(cluster_id=-100).exists()
        assert ClusterState.objects.filter(cluster_id=clusters[0].id).exists()

    def test_batch_get_skips_unregistered_cluster_type(self, clusters, bk_biz_id):
        redis_cluster = create_cluster(ClusterType.TendisPredixyTendisplusCluster.value, bk_biz_id)
        cluster_infos = [self.cluster_info(clusters[0]), self.cluster_info(redis_cluster)]
        ClusterStateService.fill_states(cluster_infos)
        assert set(cluster_infos[0]["states"]) == {"phase", "status", "switch", "level", "usage", "note"}
        assert "states" not in cluster_infos[1]


def raise_read_error(self, cluster_ids, filters=None):
    raise RuntimeError("read failed")


class TestServiceRead:
    def test_get(self, clusters):
        cluster = clusters[0]
        assert ClusterStateService.get(cluster.id, "switch").value is False
        ClusterStateService.mark(cluster.id, "usage", 60)
        assert ClusterStateService.get(cluster.id, "usage").value == 60
        assert ClusterStateService.get(clusters[1].id, "usage").value is None

    def test_get_strict_errors(self, clusters, monkeypatch):
        with pytest.raises(ClusterStateException):
            ClusterStateService.get(-1, "switch")
        with pytest.raises(ClusterStateException):
            ClusterStateService.get(clusters[0].id, "not_declared")
        monkeypatch.setattr(DemoUsageField, "batch_get", raise_read_error)
        with pytest.raises(RuntimeError):
            ClusterStateService.get(clusters[0].id, "usage")

    def test_get_states(self, clusters, bk_biz_id):
        cluster = clusters[0]
        ClusterStateService.mark(cluster.id, "switch", True)
        states = ClusterStateService.get_states(cluster.id)
        assert set(states) == {"phase", "status", "switch", "level", "usage", "note"}
        assert states["switch"].value is True

        states = ClusterStateService.get_states(cluster.id, keys=["switch", "not_declared"])
        assert set(states) == {"switch"}

        redis_cluster = create_cluster(ClusterType.TendisPredixyTendisplusCluster.value, bk_biz_id)
        assert ClusterStateService.get_states(redis_cluster.id) == {}
        with pytest.raises(ClusterStateException):
            ClusterStateService.get_states(-1)

    def test_get_states_raises_on_read_error(self, clusters, monkeypatch):
        monkeypatch.setattr(DemoUsageField, "batch_get", raise_read_error)
        with pytest.raises(RuntimeError):
            ClusterStateService.get_states(clusters[0].id)
        assert set(ClusterStateService.get_states(clusters[0].id, keys=["switch"])) == {"switch"}

    def test_batch_get_strict(self, clusters, monkeypatch):
        ids = [cluster.id for cluster in clusters]
        monkeypatch.setattr(DemoUsageField, "batch_get", raise_read_error)
        states = ClusterStateService.batch_get(ids)
        assert set(states) == set(ids)
        assert all("usage" not in item and "switch" in item for item in states.values())
        with pytest.raises(RuntimeError):
            ClusterStateService.batch_get(ids, strict=True)
        # 过滤时读取失败总是抛出异常，不会当作不命中
        with pytest.raises(RuntimeError):
            ClusterStateService.batch_get(ids, usage__gte=60)

    def test_batch_get_keeps_scope_order(self, clusters):
        ids = [cluster.id for cluster in reversed(clusters)]
        assert list(ClusterStateService.batch_get(ids)) == ids
        assert list(ClusterStateService.batch_get(Cluster.objects.filter(id__in=ids).order_by("-id"))) == sorted(
            ids, reverse=True
        )


def filter_ids(clusters, cluster_types=None, **lookups) -> Set[int]:
    cluster_ids = [cluster.id for cluster in clusters]
    return set(ClusterStateService.filter_cluster_ids(cluster_ids, cluster_types=cluster_types, **lookups))


class TestServiceFilter:
    def test_filter_accepts_typed_and_raw_values(self, clusters):
        ClusterStateService.mark(clusters[0].id, "switch", True)
        ClusterStateService.mark(clusters[1].id, "usage", 90)
        for value in [True, "true"]:
            assert filter_ids(clusters, switch=value) == {clusters[0].id}
        for value in [80, "80"]:
            assert filter_ids(clusters, usage__gte=value) == {clusters[1].id}
        assert filter_ids(clusters, switch__in=[True, False]) == {cluster.id for cluster in clusters}

    def test_filter_across_cluster_types(self, clusters, bk_biz_id):
        single = create_cluster(ClusterType.TenDBSingle.value, bk_biz_id)
        all_clusters = [*clusters, single]
        # TenDBSingle 未声明 switch，不命中
        assert filter_ids(all_clusters, switch=False) == {c.id for c in clusters}
        assert filter_ids(all_clusters, phase="online") == {c.id for c in all_clusters}
        # 范围内只有 TenDBSingle 时：按传入的 cluster_types 解释字段则不命中，按范围内的集群类型解释则报错
        cluster_types = [ClusterType.TenDBHA.value, ClusterType.TenDBSingle.value]
        assert filter_ids([single], cluster_types=cluster_types, switch=True) == set()
        with pytest.raises(ClusterStateException):
            filter_ids([single], switch=True)

    def test_filter_invalid(self, clusters):
        for lookups in [
            {"not_declared": 1},
            {"level": "low"},
            {"switch__gte": 1},
            {"switch": "maybe"},
            {"switch__in": []},
            {"usage__gte": [1, 2]},
        ]:
            with pytest.raises(ClusterStateException):
                filter_ids(clusters, **lookups)

    def test_batch_get_with_filters(self, clusters):
        c0, c1, c2 = clusters
        ClusterStateService.mark(c0.id, "switch", True)
        ClusterStateService.mark(c1.id, "switch", True)
        ClusterStateService.mark(c0.id, "usage", 90)
        ids = [cluster.id for cluster in clusters]

        states = ClusterStateService.batch_get(ids, keys=["switch"], switch=True, usage__gte=80)
        assert set(states) == {c0.id}
        # keys 只影响返回的字段，过滤条件中的 usage 不返回
        assert set(states[c0.id]) == {"switch"}
        assert set(ClusterStateService.batch_get(ids, switch=True)) == {c0.id, c1.id}
        assert set(ClusterStateService.batch_get(Cluster.objects.filter(id__in=ids), switch=False)) == {c2.id}

    def test_stored_lookups_combined(self, clusters):
        c0, c1, c2 = clusters
        for cluster, usage in [(c0, 50), (c1, 90), (c2, 100)]:
            ClusterStateService.mark(cluster.id, "usage", usage)
        # in 的取值之间 OR，不同操作符之间 AND
        assert filter_ids(clusters, usage__in=[50, 100]) == {c0.id, c2.id}
        assert filter_ids(clusters, usage__gte=60, usage__lte=95) == {c1.id}
        assert filter_ids(clusters, usage__in=[50, 90], usage__gte=60) == {c1.id}
        assert filter_ids(clusters, usage__gte=95, usage__lte=60) == set()
        with pytest.raises(ClusterStateException, match="重复"):
            filter_ids(clusters, usage=50, usage__in=[90])

    def test_filter_empty_scope(self, clusters):
        assert ClusterStateService.filter_cluster_ids([], switch=True) == []
        assert ClusterStateService.batch_get([]) == {}
        assert ClusterStateService.batch_get([], switch=True) == {}

    def test_sliced_queryset_scope(self, clusters):
        ClusterStateService.mark(clusters[0].id, "switch", True)
        page = Cluster.objects.filter(id__in=[cluster.id for cluster in clusters]).order_by("id")[:2]
        assert set(ClusterStateService.batch_get(page, switch=False)) == {clusters[1].id}

    def test_batch_get_rejects_non_cluster_queryset(self, clusters):
        with pytest.raises(ClusterStateException, match="Machine"):
            ClusterStateService.batch_get(Machine.objects.all())

    def test_list_filter_rejects_reserved_names(self, clusters):
        queryset = Cluster.objects.filter(id__in=[cluster.id for cluster in clusters])
        for state_filters in [{"state__strict": "true"}, {"state__keys__in": "switch"}]:
            with pytest.raises(ValidationError, match="不存在状态字段"):
                filter_by_states(queryset, [ClusterType.TenDBHA.value], state_filters)


class DemoScoreField(NativeStateField):
    """读出后用 filter_states 在内存中过滤的 Native 字段；取值来自 scores，未登记的集群为未采集"""

    name = "demo score"
    value_type = StateValueType.NUMBER.value
    filterable = True

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.scores: Dict[int, int] = {}
        self.read_calls: List[Tuple[List[int], Optional[List[StateFilter]]]] = []

    def batch_get(self, cluster_ids, filters=None):
        self.read_calls.append((sorted(cluster_ids), filters))
        states = {cluster_id: self.make_state(self.scores.get(cluster_id)) for cluster_id in cluster_ids}
        return self.filter_states(states, filters)


class DemoTagsField(NativeStateField):
    """在内存中过滤的 MULTI 字段"""

    name = "demo tags"
    value_type = StateValueType.MULTI.value
    default_value = []
    choices = [("a", "a"), ("b", "b"), ("c", "c")]
    filterable = True

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.tags: Dict[int, List[str]] = {}

    def batch_get(self, cluster_ids, filters=None):
        states = {cluster_id: self.make_state(self.tags.get(cluster_id, [])) for cluster_id in cluster_ids}
        return self.filter_states(states, filters)


class NativeSchema(DemoSchema):
    score = DemoScoreField()
    tags = DemoTagsField()


@pytest.fixture
def native_clusters(monkeypatch, bk_biz_id):
    schemas = {**registry.get_registered_schemas(), ClusterType.TenDBHA.value: NativeSchema}
    monkeypatch.setattr(registry, "_schema_registry", schemas)
    monkeypatch.setattr(registry, "_schema_conflicts", [])
    NativeSchema.score.scores, NativeSchema.score.read_calls, NativeSchema.tags.tags = {}, [], {}
    return [create_cluster(ClusterType.TenDBHA.value, bk_biz_id) for _ in range(3)]


class TestNativeFilter:
    def test_filterable_batch_get_must_accept_filters(self):
        class IgnoreFilters(NativeStateField):
            value_type = StateValueType.BOOL.value
            filterable = True

            def batch_get(self, cluster_ids):
                return {}

        # 可过滤却没有声明 filters 参数，实例化（Schema 定义）时报错
        with pytest.raises(TypeError, match="filters"):
            IgnoreFilters()
        with pytest.raises(TypeError, match="filters"):

            class BadSchema(ClusterStateSchema):
                ignore = IgnoreFilters()

        # 不可过滤的字段不需要 filters 参数
        assert IgnoreFilters(filterable=False).batch_get([1]) == {}

    def test_number(self, native_clusters):
        c0, c1, c2 = native_clusters
        NativeSchema.score.scores = {c0.id: 50, c1.id: 90}
        assert filter_ids(native_clusters, score__gte=60) == {c1.id}
        assert filter_ids(native_clusters, score__lte="60") == {c0.id}
        assert filter_ids(native_clusters, score=90) == {c1.id}
        # 未采集（None）不命中任何条件
        assert filter_ids(native_clusters, score__in=[50, 90]) == {c0.id, c1.id}

    def test_multi(self, native_clusters):
        c0, c1, c2 = native_clusters
        NativeSchema.tags.tags = {c0.id: ["a", "b"], c1.id: ["c"]}
        assert filter_ids(native_clusters, tags="a") == {c0.id}
        assert filter_ids(native_clusters, tags__in=["b", "c"]) == {c0.id, c1.id}
        with pytest.raises(ClusterStateException):
            filter_ids(native_clusters, tags="x")

    def test_filters_passed_to_batch_get(self, native_clusters):
        ids = sorted(cluster.id for cluster in native_clusters)
        filter_ids(native_clusters, score__gte="60", score__lte=95)
        # 同一字段的多个条件一次交给 batch_get，取值已归一化
        assert NativeSchema.score.read_calls == [(ids, [StateFilter("gte", [60]), StateFilter("lte", [95])])]

    def test_fields_narrow_in_lookup_order(self, native_clusters):
        c0, c1, c2 = native_clusters
        ClusterStateService.mark(c0.id, "switch", True)
        ClusterStateService.mark(c1.id, "switch", True)
        NativeSchema.score.scores = {cluster.id: 90 for cluster in native_clusters}
        # switch 在前：score 只处理 switch 命中的集群
        assert filter_ids(native_clusters, switch=True, score__gte=60) == {c0.id, c1.id}
        assert [ids for ids, _filters in NativeSchema.score.read_calls] == [sorted([c0.id, c1.id])]
        # score 在前：score 处理范围内的全部集群
        NativeSchema.score.read_calls = []
        assert filter_ids(native_clusters, score__gte=60, switch=True) == {c0.id, c1.id}
        assert [ids for ids, _filters in NativeSchema.score.read_calls] == [sorted(c.id for c in native_clusters)]

    def test_stop_when_nothing_left(self, native_clusters):
        assert filter_ids(native_clusters, switch=True, score__gte=60) == set()
        assert NativeSchema.score.read_calls == []

    def test_reuse_states_read_in_filter(self, native_clusters):
        c0, c1, c2 = native_clusters
        NativeSchema.score.scores = {c0.id: 90, c1.id: 50}
        states = ClusterStateService.batch_get(
            [c.id for c in native_clusters], keys=["score", "switch"], score__gte=60
        )
        assert {cluster_id: item["score"].value for cluster_id, item in states.items()} == {c0.id: 90}
        assert set(states[c0.id]) == {"score", "switch"}
        # 过滤时读到的 score 直接复用，不再读取
        assert len(NativeSchema.score.read_calls) == 1

    def test_validate_before_reading(self, native_clusters):
        with pytest.raises(ClusterStateException):
            filter_ids(native_clusters, score__gte=60, switch="maybe")
        assert NativeSchema.score.read_calls == []

    def test_list_filter(self, native_clusters):
        c0, c1, c2 = native_clusters
        NativeSchema.score.scores = {c0.id: 50, c1.id: 90}
        queryset = Cluster.objects.filter(id__in=[cluster.id for cluster in native_clusters])
        filtered = filter_by_states(queryset, [ClusterType.TenDBHA.value], {"state__score__gte": "60"})
        assert set(filtered.values_list("id", flat=True)) == {c1.id}
        with pytest.raises(ValidationError):
            filter_by_states(queryset, [ClusterType.TenDBHA.value], {"state__score__gte": "60,70"})


def observe_logs(caplog, action: str) -> List[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith(f"[cluster_state] {action} ")]


class TestObserve:
    def test_filter_logs_every_step(self, native_clusters, caplog):
        c0, c1, c2 = native_clusters
        ClusterStateService.mark(c0.id, "switch", True)
        NativeSchema.score.scores = {c0.id: 90}
        with caplog.at_level(logging.INFO):
            filter_ids(native_clusters, switch=True, score__gte=60)
        [line] = observe_logs(caplog, "filter_cluster_ids")
        assert "lookups=switch,score__gte hits=1" in line
        assert "scope 3 " in line and "switch@tendbha 3->1 " in line and "score@tendbha 1->1 " in line

    def test_read_logs_only_when_slow(self, native_clusters, caplog, monkeypatch):
        ids = [cluster.id for cluster in native_clusters]
        with caplog.at_level(logging.INFO):
            ClusterStateService.batch_get(ids)
        assert observe_logs(caplog, "batch_get") == []

        monkeypatch.setattr(observe, "SLOW_THRESHOLD_MS", 0)
        with caplog.at_level(logging.INFO):
            ClusterStateService.batch_get(ids, keys=["score"])
        [line] = observe_logs(caplog, "batch_get")
        assert "lookups=- keys=score hits=3" in line and "score@tendbha 3->3 " in line

    def test_error_is_logged(self, native_clusters, caplog, monkeypatch):
        monkeypatch.setattr(DemoScoreField, "batch_get", raise_read_error)
        with caplog.at_level(logging.INFO), pytest.raises(RuntimeError):
            filter_ids(native_clusters, score__gte=60)
        [line] = observe_logs(caplog, "filter_cluster_ids")
        assert "error=RuntimeError" in line and "score@tendbha 3->error=RuntimeError" in line


class TestChecks:
    def test_registered_schemas_pass(self):
        assert check_cluster_state_schemas() == []

    def test_field_declaration_errors(self):
        class MultiStored(StoredStateField):
            value_type = StateValueType.MULTI.value
            choices = [("a", "a")]

        class TooLongChoice(StoredStateField):
            value_type = StateValueType.ENUM.value
            choices = [("a" * 257, "a")]

        class NativeWithoutBatchGet(NativeStateField):
            value_type = StateValueType.BOOL.value

        class NotDataclassExtra(StoredStateField):
            value_type = StateValueType.BOOL.value
            extra_class = dict

        class EnumWithoutChoices(StoredStateField):
            value_type = StateValueType.ENUM.value

        class BadDrillDown(NativeStateField):
            value_type = StateValueType.BOOL.value
            drilldown_type = "UNKNOWN"

        class DrillDownWithoutDetail(NativeStateField):
            value_type = StateValueType.BOOL.value
            drilldown_type = DrillDownType.TICKET_LIST.value

        for field_cls, keyword in [
            (MultiStored, "multi"),
            (TooLongChoice, "exceed"),
            (NativeWithoutBatchGet, "batch_get"),
            (NotDataclassExtra, "dataclass"),
            (EnumWithoutChoices, "choices"),
            (BadDrillDown, "invalid drilldown_type"),
            (DrillDownWithoutDetail, "get_detail"),
        ]:
            state_field = field_cls()
            state_field.key = "demo"
            assert any(keyword in error for error in state_field.check()), field_cls.__name__

        reserved = DemoSwitchField()
        reserved.key = "strict"
        assert any("reserved" in error for error in reserved.check())

    def test_duplicated_registration(self, monkeypatch):
        monkeypatch.setattr(registry, "_schema_registry", {})
        monkeypatch.setattr(registry, "_schema_conflicts", [])
        monkeypatch.setattr(registry, "_discovered", True)

        @register_state_schema(cluster_types=["demo_type"])
        class FirstSchema(ClusterStateSchema):
            pass

        @register_state_schema(cluster_types=["demo_type"])
        class SecondSchema(ClusterStateSchema):
            pass

        errors = check_cluster_state_schemas()
        assert [error.id for error in errors] == ["cluster_state.E001"]
        assert registry.get_schema("demo_type") is FirstSchema
