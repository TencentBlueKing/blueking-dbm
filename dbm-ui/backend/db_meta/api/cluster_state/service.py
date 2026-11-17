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
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from django.db import transaction
from django.db.models import QuerySet
from django.utils.translation import gettext as _

from backend.db_meta.api.cluster_state.fields.base import StateField
from backend.db_meta.api.cluster_state.observe import call_batch_get, observe, observe_step
from backend.db_meta.api.cluster_state.registry import get_schema
from backend.db_meta.api.cluster_state.values import StateDetail, StateFilter, StateValue
from backend.db_meta.enums import StateFilterOperator
from backend.db_meta.exceptions import ClusterStateException
from backend.db_meta.models import Cluster, ClusterState

logger = logging.getLogger("root")

# 某个集群类型的过滤计划：按 lookup 顺序排列的 [(字段, 该字段的过滤条件)]
FilterPlan = List[Tuple[StateField, List[StateFilter]]]


def split_lookup(lookup: str) -> Tuple[str, str]:
    """{key} / {key}__in / {key}__gte / {key}__lte -> (key, op)，不带后缀为等值过滤，按 IN 处理"""
    for op in StateFilterOperator.get_values():
        suffix = f"__{op}"
        if lookup.endswith(suffix):
            return lookup[: -len(suffix)], op
    return lookup, StateFilterOperator.IN.value


def to_filter_values(value: Any) -> List[Any]:
    """lookup 的值转为取值列表：列表、元组、集合逐个展开，其余视为单个取值"""
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


class ClusterStateService:
    """
    集群状态的统一入口，业务代码读、写、过滤集群状态都通过本类，不需要关心状态存在哪里。
    Service 按集群的 cluster_type 找到 Schema 中声明的字段再交给字段执行，并负责：
    校验该集群类型声明了这个字段、多种集群类型按类型分组、过滤取值的校验与归一化、批量写的事务。

    读取与过滤（返回 StateValue，判断用 .value，不要用 .display）：
    - batch_get(clusters, keys=None, strict=False, **lookups)：一批集群（ID 列表或 Cluster queryset），
      返回 {cluster_id: {key: StateValue}}；传入 lookups 时只返回命中的集群，如
      batch_get(qs, phase="online", dbha=False, capacity__gte=80)。每个条件交给对应字段的 batch_get 执行，
      查询次数与集群数无关，但范围内的集群 ID 会全部读到内存，调用方需限定范围（如业务）。
      默认单个字段读取失败只记日志（列表展示用），用于业务判断时传 strict=True
    - filter_cluster_ids(clusters, **lookups)：只过滤，返回命中的集群 ID，列表接口分页前使用
    - get(cluster_id, key)：单个集群单个字段
    - get_states(cluster_id, keys=None)：单个集群的多个或全部字段
    写入：
    - mark / unmark：单个集群；bulk_mark / bulk_unmark：同一字段批量写入，任一失败整体回滚
    生命周期：
    - clear：集群下架时调用；clear_orphans：周期任务兜底清理

    观测：batch_get / filter_cluster_ids / fill_states 各开一个 span，每个字段的 batch_get 一个子 span；
    带过滤条件的调用每次输出一行 [cluster_state] 日志（范围大小、命中数、总耗时、各字段耗时与集群数变化），
    其余调用超过 observe.SLOW_THRESHOLD_MS 或出错时输出。

    多个集群请用 batch_get / bulk_mark 一次处理，不要在循环里逐个调用 get / mark。
    异常统一为 ClusterStateException：集群不存在、集群类型未声明字段、取值或 extra 不合法、字段不支持写入等。
    """

    @classmethod
    def get_field(cls, cluster_type: str, key: str) -> StateField:
        """
        获取集群类型下声明的字段，未声明时抛出 ClusterStateException
        @param cluster_type: 集群类型，ClusterType 的值
        @param key: 状态字段 key，用字段类常量，如 CapacityField.key
        """
        schema = get_schema(cluster_type)
        state_field = schema.get_field(key) if schema else None
        if state_field is None:
            raise ClusterStateException(message=_("集群类型 {} 未声明状态字段 {}").format(cluster_type, key))
        return state_field

    @classmethod
    def get_fields(cls, cluster_type: str) -> Dict[str, StateField]:
        """
        获取集群类型下声明的全部字段，未注册 Schema 时返回空
        @param cluster_type: 集群类型，ClusterType 的值
        @return: {key: StateField}
        """
        schema = get_schema(cluster_type)
        return schema.get_fields() if schema else {}

    @classmethod
    def mark(cls, cluster_id: int, key: str, value: Any, extra: Any = None, operator: str = "") -> None:
        """
        写入单个集群的状态，幂等；取值等于默认值时等同 unmark
        @param cluster_id: 集群 ID
        @param key: 状态字段 key，用字段类常量，如 CapacityField.key
        @param value: 取值，按字段的 value_type 校验，"true" / "80" 这样的字符串也可以
        @param extra: 随取值写入的附带信息，结构由字段约定；Stored 字段为 extra_class 实例或同结构的 dict
        @param operator: 操作人，用于审计
        """
        cluster = cls._get_cluster(cluster_id)
        cls.get_field(cluster.cluster_type, key).mark(cluster, value, extra=extra, operator=operator)

    @classmethod
    def unmark(cls, cluster_id: int, key: str, operator: str = "") -> None:
        """
        清除单个集群的状态，恢复为默认值（没有默认值时为未采集）
        @param cluster_id: 集群 ID
        @param key: 状态字段 key
        @param operator: 操作人，用于审计
        """
        cluster = cls._get_cluster(cluster_id)
        cls.get_field(cluster.cluster_type, key).unmark(cluster, operator=operator)

    @classmethod
    @transaction.atomic
    def bulk_mark(cls, key: str, values: Dict[int, Tuple[Any, Any]], operator: str = "") -> None:
        """
        批量写入同一个字段，任一失败整体回滚。按集群类型分组后交给字段的 bulk_mark，Stored 字段每组只有固定几条 SQL
        @param key: 状态字段 key
        @param values: {cluster_id: (value, extra)}，value / extra 的含义同 mark，没有 extra 时传 None
        @param operator: 操作人，用于审计
        """
        for state_field, clusters in cls._group_by_field(key, values.keys()):
            state_field.bulk_mark(clusters, values, operator=operator)

    @classmethod
    @transaction.atomic
    def bulk_unmark(cls, key: str, cluster_ids: Iterable[int], operator: str = "") -> None:
        """
        批量清除同一个字段，任一失败整体回滚
        @param key: 状态字段 key
        @param cluster_ids: 要清除的集群 ID
        @param operator: 操作人，用于审计
        """
        for state_field, clusters in cls._group_by_field(key, cluster_ids):
            state_field.bulk_unmark(clusters, operator=operator)

    @classmethod
    def get(cls, cluster_id: int, key: str) -> StateValue:
        """
        读取单个集群的单个字段；集群不存在、字段未声明或读取失败时抛出异常
        @param cluster_id: 集群 ID
        @param key: 状态字段 key
        """
        cluster = cls._get_cluster(cluster_id)
        return cls.get_field(cluster.cluster_type, key).batch_get([cluster.id])[cluster.id]

    @classmethod
    def get_states(cls, cluster_id: int, keys: Optional[Iterable[str]] = None) -> Dict[str, StateValue]:
        """
        读取单个集群的状态合集；字段读取失败时抛出异常
        @param cluster_id: 集群 ID
        @param keys: 要读取的字段 key，为空时读取该集群类型声明的全部字段；每个字段至少一次查询，
            只关心少数字段时请传入，未声明的 key 不返回
        @return: {key: StateValue}
        """
        cluster = cls._get_cluster(cluster_id)
        return cls._batch_get_by_type({cluster.id: cluster.cluster_type}, keys, strict=True).get(cluster.id, {})

    @classmethod
    def batch_get(
        cls,
        clusters: Union[Iterable[int], QuerySet[Cluster]],
        keys: Optional[Iterable[str]] = None,
        strict: bool = False,
        cluster_types: Optional[Iterable[str]] = None,
        **lookups: Any,
    ) -> Dict[int, Dict[str, StateValue]]:
        """
        批量读取集群状态，传入过滤条件时只返回命中的集群。查询次数与集群数无关，与字段数、过滤条件数成正比
        @param clusters: 集群范围，集群 ID 列表或 Cluster queryset（其他模型的 queryset 直接报错）。
            范围内的集群 ID 会全部读到内存后交给字段，调用方需限定范围
        @param keys: 读取的字段 key，为空时读取全部字段；只影响返回哪些字段，不影响过滤
        @param strict: 为 False 时单个字段读取失败只记日志、结果中缺少该 key（列表展示用）；
            用于业务判断时传 True，读取失败直接抛出异常。过滤时读取失败总是抛出异常
        @param cluster_types: 按哪些集群类型解释过滤条件，不传时从 clusters 中读取。列表接口传入页面的集群类型，
            范围内暂时没有某类集群时，过滤参数的校验结果也保持一致；只在有过滤条件时生效
        @param lookups: 过滤条件 {key}[__in|__gte|__lte]=过滤值，key 为状态字段 key（不是 Cluster 模型字段）。
            不带后缀为等值过滤，按 in 处理：dbha=False、running_ticket__in=[1, 2]、capacity__gte=80；
            过滤值可以是原始值（True / 80）或接口参数里的字符串（"true" / "80"）。
            不同字段之间为 AND，按传入顺序依次执行，后一个字段只处理前面命中的集群；同一字段的多个条件一起交给字段，
            口径由字段决定（见字段 docstring）。未声明某个 key 的集群类型不命中；所有集群类型都未声明、
            字段不可过滤或取值不合法时抛出 ClusterStateException
        @return: {cluster_id: {key: StateValue}}，顺序与 clusters 一致；未注册 Schema 的集群不返回
        """
        keys = list(keys) if keys is not None else None
        with observe(
            "batch_get", always_log=bool(lookups), lookups=",".join(lookups) or "-", keys=",".join(keys or ["all"])
        ) as observation:
            type_map = cls._resolve_scope(clusters)
            filtered_states: Dict[int, Dict[str, StateValue]] = {}
            if lookups:
                filtered_states = cls._filter(type_map, lookups, cluster_types)
                type_map = {cid: type_map[cid] for cid in type_map if cid in filtered_states}
            result = cls._batch_get_by_type(type_map, keys, strict=strict, known_states=filtered_states)
            observation.attributes["hits"] = len(type_map)
            return {cluster_id: result[cluster_id] for cluster_id in type_map if cluster_id in result}

    @classmethod
    def filter_cluster_ids(
        cls,
        clusters: Union[Iterable[int], QuerySet[Cluster]],
        cluster_types: Optional[Iterable[str]] = None,
        **lookups: Any,
    ) -> List[int]:
        """
        只过滤不读取其余字段，返回命中的集群 ID（顺序与 clusters 一致），列表接口分页前使用。参数含义同 batch_get，
        区别是不要求集群注册了 Schema：没有过滤条件时原样返回范围内的全部集群
        """
        with observe("filter_cluster_ids", always_log=bool(lookups), lookups=",".join(lookups)) as observation:
            type_map = cls._resolve_scope(clusters)
            if not lookups:
                return list(type_map)
            matched = cls._filter(type_map, lookups, cluster_types)
            observation.attributes["hits"] = len(matched)
            return [cluster_id for cluster_id in type_map if cluster_id in matched]

    @classmethod
    def fill_states(cls, clusters: List[Dict[str, Any]]) -> None:
        """
        为列表接口的每一行集群挂载 states 字段，供前端直接渲染状态列，只包含取值，不包含下钻内容。
        @param clusters: 列表接口序列化后的集群信息（当前页），取其中的 id、cluster_type，原地写入 states；
            未注册 Schema 的集群不挂载
        """
        cluster_map = {cluster["id"]: cluster for cluster in clusters}
        cluster_types = {cluster["id"]: cluster["cluster_type"] for cluster in clusters}
        with observe("fill_states", always_log=False, clusters=len(clusters)):
            for cluster_id, states in cls._batch_get_by_type(cluster_types).items():
                cluster_map[cluster_id]["states"] = {key: state.to_dict() for key, state in states.items()}

    @classmethod
    def get_detail(cls, cluster: Cluster, key: str) -> Optional[StateDetail]:
        """
        单个集群单个字段的下钻内容，前端点击单元格时调用
        @param cluster: 被点击的集群
        @param key: 状态字段 key
        @return: 下钻内容，字段不提供详情时为 None
        """
        state_field = cls.get_field(cluster.cluster_type, key)
        state = state_field.batch_get([cluster.id])[cluster.id]
        return state_field.get_detail(cluster, state)

    @classmethod
    def clear(cls, cluster_id: int) -> None:
        """
        集群下架时删除其在 ClusterState 中的全部状态行；Native 字段的原表数据由各自的下架逻辑处理
        @param cluster_id: 下架的集群 ID
        """
        ClusterState.objects.filter(cluster_id=cluster_id).delete()

    @classmethod
    def clear_orphans(cls, batch_size: int = 1000) -> int:
        """
        删除集群已不存在的状态行，由周期任务调用
        @param batch_size: 每批删除的集群数
        @return: 删除的集群数
        """
        state_cluster_ids = set(ClusterState.objects.values_list("cluster_id", flat=True).distinct())
        orphan_ids = sorted(state_cluster_ids - set(Cluster.objects.values_list("id", flat=True)))
        for index in range(0, len(orphan_ids), batch_size):
            ClusterState.objects.filter(cluster_id__in=orphan_ids[index : index + batch_size]).delete()
        return len(orphan_ids)

    @classmethod
    def _batch_get_by_type(
        cls,
        cluster_types: Dict[int, str],
        keys: Optional[Iterable[str]] = None,
        strict: bool = False,
        known_states: Optional[Dict[int, Dict[str, StateValue]]] = None,
    ) -> Dict[int, Dict[str, StateValue]]:
        """
        按集群类型分组，每个字段对同类型的一组集群调用一次 batch_get。
        cluster_types 为 {cluster_id: cluster_type}，返回 {cluster_id: {key: StateValue}}；strict 含义见 batch_get。
        known_states 为过滤时已读到的取值，一组集群都有某个字段的取值时直接复用，不再读取
        """
        known_states = known_states or {}
        keys = set(keys) if keys is not None else None
        ids_by_type: Dict[str, List[int]] = defaultdict(list)
        for cluster_id, cluster_type in cluster_types.items():
            ids_by_type[cluster_type].append(cluster_id)

        result: Dict[int, Dict[str, StateValue]] = {}
        for cluster_type, cluster_ids in ids_by_type.items():
            state_fields = cls.get_fields(cluster_type)
            if not state_fields:
                continue
            for cluster_id in cluster_ids:
                result[cluster_id] = {}
            for key, state_field in state_fields.items():
                if keys is not None and key not in keys:
                    continue
                if all(key in known_states.get(cluster_id, {}) for cluster_id in cluster_ids):
                    for cluster_id in cluster_ids:
                        result[cluster_id][key] = known_states[cluster_id][key]
                    continue
                try:
                    states = call_batch_get(state_field, cluster_type, cluster_ids)
                except Exception:  # pylint: disable=broad-except
                    if strict:
                        raise
                    # 单个字段读取失败不影响集群列表，只缺少该字段
                    logger.exception("cluster state %s batch get failed, cluster_type=%s", key, cluster_type)
                    continue
                for cluster_id, state in states.items():
                    result[cluster_id][key] = state
        return result

    @classmethod
    def _resolve_scope(cls, clusters: Union[Iterable[int], QuerySet[Cluster]]) -> Dict[int, str]:
        """集群范围转为 {cluster_id: cluster_type}，顺序与 clusters 一致；不是 Cluster 的 queryset 时抛出异常"""
        if isinstance(clusters, QuerySet) and not issubclass(clusters.model, Cluster):
            raise ClusterStateException(
                message=_("batch_get 只接受 Cluster 的 queryset，当前为 {}").format(clusters.model.__name__)
            )
        with observe_step("scope") as step:
            if isinstance(clusters, QuerySet):
                # 调用方的 queryset 可能已分页或 join 出重复行，不能追加 distinct，由 dict 去重
                type_map = dict(clusters.values_list("id", "cluster_type"))
            else:
                cluster_ids = list(clusters)
                found = dict(Cluster.objects.filter(id__in=cluster_ids).values_list("id", "cluster_type"))
                type_map = {cluster_id: found[cluster_id] for cluster_id in cluster_ids if cluster_id in found}
            step.detail = str(len(type_map))
        return type_map

    @classmethod
    def _filter(
        cls, type_map: Dict[int, str], lookups: Dict[str, Any], cluster_types: Optional[Iterable[str]] = None
    ) -> Dict[int, Dict[str, StateValue]]:
        """
        按过滤条件筛选，返回命中的集群及过滤时读到的取值 {cluster_id: {key: StateValue}}。
        每种集群类型各自执行：按 lookup 顺序逐个字段调用 batch_get(剩余集群, 该字段的条件)，
        返回结果中的集群才进入下一个字段，剩余为空时提前结束；未声明某个 key 的集群类型不命中
        """
        scope_types = list(dict.fromkeys(cluster_types if cluster_types is not None else type_map.values()))
        if not scope_types:
            return {}
        type_plans = cls._plan_filters(scope_types, lookups)

        ids_by_type: Dict[str, List[int]] = defaultdict(list)
        for cluster_id, cluster_type in type_map.items():
            ids_by_type[cluster_type].append(cluster_id)

        result: Dict[int, Dict[str, StateValue]] = {}
        for cluster_type, cluster_ids in ids_by_type.items():
            if cluster_type not in type_plans:
                continue
            states_by_cluster: Dict[int, Dict[str, StateValue]] = defaultdict(dict)
            remaining = cluster_ids
            for state_field, state_filters in type_plans[cluster_type]:
                states = call_batch_get(state_field, cluster_type, remaining, state_filters)
                remaining = [cluster_id for cluster_id in remaining if cluster_id in states]
                for cluster_id in remaining:
                    states_by_cluster[cluster_id][state_field.key] = states[cluster_id]
                if not remaining:
                    break
            for cluster_id in remaining:
                result[cluster_id] = states_by_cluster[cluster_id]
        return result

    @classmethod
    def _plan_filters(cls, cluster_types: List[str], lookups: Dict[str, Any]) -> Dict[str, FilterPlan]:
        """
        校验全部过滤条件并按集群类型生成过滤计划，同一字段的多个 lookup（如 capacity__gte 与 capacity__lte）合并为一组，
        每个操作符最多一个（{key} 与 {key}__in 同为 in，不能同时传）。
        未声明其中某个 key 的集群类型不出现在结果中。先校验完再执行，避免读到一半才发现参数错误；
        所有集群类型都未声明、字段不可过滤、操作符重复或取值不合法时抛出 ClusterStateException
        """
        lookups_by_key: Dict[str, List[Tuple[str, List[Any]]]] = defaultdict(list)
        for lookup, value in lookups.items():
            key, op = split_lookup(lookup)
            if any(op == existing_op for existing_op, _values in lookups_by_key[key]):
                raise ClusterStateException(message=_("状态字段 {} 的过滤操作 {} 重复").format(key, op))
            lookups_by_key[key].append((op, to_filter_values(value)))

        type_plans: Dict[str, Optional[FilterPlan]] = {cluster_type: [] for cluster_type in cluster_types}
        for key, key_lookups in lookups_by_key.items():
            declared = False
            for cluster_type in cluster_types:
                schema = get_schema(cluster_type)
                state_field = schema.get_field(key) if schema else None
                if state_field is None:
                    type_plans[cluster_type] = None
                    continue
                if not state_field.filterable:
                    raise ClusterStateException(message=_("状态字段 {} 不支持过滤").format(key))
                state_filters = [
                    StateFilter(op=op, values=state_field.clean_filter_values(op, values))
                    for op, values in key_lookups
                ]
                declared = True
                if type_plans[cluster_type] is not None:
                    type_plans[cluster_type].append((state_field, state_filters))
            if not declared:
                raise ClusterStateException(message=_("集群类型 {} 未声明状态字段 {}").format(cluster_types, key))
        return {cluster_type: plans for cluster_type, plans in type_plans.items() if plans is not None}

    @classmethod
    def _group_by_field(cls, key: str, cluster_ids: Iterable[int]) -> List[Tuple[StateField, List[Cluster]]]:
        """按集群类型分组并取出各自声明的字段；集群不存在或类型未声明该字段时抛出 ClusterStateException"""
        cluster_ids = set(cluster_ids)
        clusters = list(Cluster.objects.filter(id__in=cluster_ids))
        missing = cluster_ids - {cluster.id for cluster in clusters}
        if missing:
            raise ClusterStateException(message=_("集群 {} 不存在").format(sorted(missing)))

        clusters_by_type: Dict[str, List[Cluster]] = defaultdict(list)
        for cluster in clusters:
            clusters_by_type[cluster.cluster_type].append(cluster)
        return [
            (cls.get_field(cluster_type, key), type_clusters)
            for cluster_type, type_clusters in clusters_by_type.items()
        ]

    @classmethod
    def _get_cluster(cls, cluster_id: int) -> Cluster:
        """获取集群，不存在时抛出 ClusterStateException"""
        try:
            return Cluster.objects.get(id=cluster_id)
        except Cluster.DoesNotExist:
            raise ClusterStateException(message=_("集群 {} 不存在").format(cluster_id))
