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
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any, Dict, Iterator, List, Optional

from opentelemetry import trace

from backend.db_meta.api.cluster_state.fields.base import StateField
from backend.db_meta.api.cluster_state.values import StateFilter, StateValue

logger = logging.getLogger("root")
tracer = trace.get_tracer(__name__)

# 读取当前页这类高频调用，超过该耗时才输出日志；过滤调用每次都输出
SLOW_THRESHOLD_MS = 500


@dataclass
class ObserveStep:
    """一次调用中的一个步骤：取范围（scope）或某个字段在某种集群类型上的 batch_get"""

    name: str
    cost_ms: float
    detail: str = ""

    def __str__(self) -> str:
        return f"{self.name} {self.detail} {self.cost_ms:.1f}ms".replace("  ", " ")


@dataclass
class Observation:
    """一次 ClusterStateService 调用的观测数据，结束时输出为一行日志和一个 span"""

    action: str
    attributes: Dict[str, Any] = field(default_factory=dict)
    steps: List[ObserveStep] = field(default_factory=list)


_current: ContextVar[Optional[Observation]] = ContextVar("cluster_state_observation", default=None)


@contextmanager
def observe(action: str, always_log: bool, **attributes: Any) -> Iterator[Observation]:
    """
    记录一次 ClusterStateService 调用：开启 span，收集期间的各个步骤，结束时输出一行日志，如
    [cluster_state] filter_cluster_ids cost=298.1ms scope=23000 hits=21886 lookups=phase,status
        steps=[scope 23000 60.2ms, phase@tendbha 18000->17100 120.3ms, ...]
    @param action: 调用的方法名
    @param always_log: 为 False 时只在耗时超过 SLOW_THRESHOLD_MS 或出错时输出日志
    @param attributes: 附带的属性，调用过程中可通过 Observation.attributes 补充（如命中数）
    """
    observation = Observation(action=action, attributes=attributes)
    token = _current.set(observation)
    start = perf_counter()
    with tracer.start_as_current_span(f"cluster_state.{action}") as span:
        try:
            yield observation
        except Exception as err:
            observation.attributes["error"] = type(err).__name__
            raise
        finally:
            _current.reset(token)
            cost_ms = (perf_counter() - start) * 1000
            span.set_attributes({f"cluster_state.{key}": str(value) for key, value in observation.attributes.items()})
            span.set_attribute("cluster_state.cost_ms", round(cost_ms, 1))
            if always_log or cost_ms >= SLOW_THRESHOLD_MS or "error" in observation.attributes:
                logger.info(
                    "[cluster_state] %s cost=%.1fms %s steps=[%s]",
                    action,
                    cost_ms,
                    " ".join(f"{key}={value}" for key, value in observation.attributes.items()),
                    ", ".join(str(step) for step in observation.steps),
                )


@contextmanager
def observe_step(name: str) -> Iterator[ObserveStep]:
    """记录当前调用中的一个步骤耗时，detail 由调用方在步骤内补充；不在 observe 内时只计时不记录"""
    step = ObserveStep(name=name, cost_ms=0)
    start = perf_counter()
    try:
        yield step
    finally:
        step.cost_ms = (perf_counter() - start) * 1000
        observation = _current.get()
        if observation is not None:
            observation.steps.append(step)


def call_batch_get(
    state_field: StateField, cluster_type: str, cluster_ids: List[int], filters: Optional[List[StateFilter]] = None
) -> Dict[int, StateValue]:
    """调用字段的 batch_get，记录耗时、传入与返回的集群数；不可过滤的字段 batch_get 没有 filters 参数"""
    with observe_step(f"{state_field.key}@{cluster_type}") as step, tracer.start_as_current_span(
        "cluster_state.field.batch_get"
    ) as span:
        span.set_attributes(
            {
                "cluster_state.key": state_field.key,
                "cluster_state.cluster_type": cluster_type,
                "cluster_state.input_count": len(cluster_ids),
                "cluster_state.filters": str([(f.op, f.values) for f in filters or []]),
            }
        )
        try:
            states = state_field.batch_get(cluster_ids, filters) if filters else state_field.batch_get(cluster_ids)
        except Exception as err:
            step.detail = f"{len(cluster_ids)}->error={type(err).__name__}"
            raise
        step.detail = f"{len(cluster_ids)}->{len(states)}"
        span.set_attribute("cluster_state.output_count", len(states))
        return states
