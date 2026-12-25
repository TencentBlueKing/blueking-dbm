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
import functools
import operator
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

from django.db.models import Count, Q
from django.db.models.sql.where import WhereNode

from backend.configuration.constants import SystemSettingsEnum
from backend.configuration.models import DBAdministrator, SystemSettings
from backend.db_report.enums import ReportStateType
from backend.db_report.filters import apply_min_time_range_filter
from backend.db_report.register import db_report_maps

# 计入待办的巡检状态：异常 + 预警，与巡检列表页面的统计逻辑保持一致
TODO_REPORT_STATES = [ReportStateType.ABNORMAL, ReportStateType.WARNING]

# 巡检待办提醒使用的时间窗口，与前端巡检页面默认的“最近 24 小时”保持一致
TODO_REPORT_TIME_RANGE = "now -1d"


def _get_user_bizs_by_db_type(db_types: List[str], username: str) -> Tuple[Dict[str, List[int]], Dict[str, List[int]]]:
    """单次查询用户在各组件下担任主 DBA / 协助 DBA 的业务 ID 映射。"""
    manage_bizs_map: Dict[str, List[int]] = defaultdict(list)
    assist_bizs_map: Dict[str, List[int]] = defaultdict(list)
    if not db_types:
        return manage_bizs_map, assist_bizs_map

    for db_type, bk_biz_id, users in DBAdministrator.objects.filter(
        db_type__in=db_types, users__contains=username
    ).values_list("db_type", "bk_biz_id", "users"):
        if users and users[0] == username:
            manage_bizs_map[db_type].append(bk_biz_id)
        else:
            assist_bizs_map[db_type].append(bk_biz_id)
    return manage_bizs_map, assist_bizs_map


def _where_to_q(node) -> Optional[Q]:
    """将单表 queryset.query.where 转为可复用 Q；遇到不支持的节点返回 None 以便回退。"""
    if isinstance(node, WhereNode):
        if not node.children:
            return Q()
        child_qs = []
        for child in node.children:
            child_q = _where_to_q(child)
            if child_q is None:
                return None
            child_qs.append(child_q)
        op = operator.or_ if node.connector == "OR" else operator.and_
        combined = functools.reduce(op, child_qs)
        return ~combined if node.negated else combined

    lhs = getattr(node, "lhs", None)
    target = getattr(lhs, "target", None)
    if target is None or not hasattr(node, "lookup_name") or not hasattr(node, "rhs"):
        return None
    return Q(**{f"{target.name}__{node.lookup_name}": node.rhs})


def _prepare_base_queryset(
    queryset,
    time_range: str,
    min_days: Optional[int],
    bk_biz_id: Optional[int],
    exclude_bk_biz_ids: List[int],
):
    """统一应用待办状态、时间窗、指定业务与全局排除业务过滤。"""
    queryset = queryset.filter(state__in=TODO_REPORT_STATES)
    if time_range or min_days is not None:
        queryset = apply_min_time_range_filter(queryset, time_range, min_days=min_days)
    if bk_biz_id:
        queryset = queryset.filter(bk_biz_id=bk_biz_id)
    if exclude_bk_biz_ids:
        queryset = queryset.exclude(bk_biz_id__in=exclude_bk_biz_ids)
    return queryset


def _can_merge_queryset(queryset) -> bool:
    """判断巡检视图基础 queryset 是否可安全参与同表合并聚合。

    distinct 查询不合并、改走单条聚合；union / 切片 queryset 同样不合并，但单条聚合依赖 .filter()，
    Django 不支持在其上再 filter，会显式抛错，此类视图需单独适配统计逻辑。
    """
    query = queryset.query
    return (
        len(query.alias_map) <= 1
        and not query.distinct
        and not query.combinator
        and not query.annotations
        and not query.is_sliced
    )


def _run_merged_group_count(
    model,
    min_days: Optional[int],
    items: List[Tuple],
    time_range: str,
    bk_biz_id: Optional[int],
    exclude_bk_biz_ids: List[int],
    report_count_map: Dict[str, Dict[str, Dict[str, int]]],
) -> None:
    """对同表同最小时间窗的多个巡检项执行一次合并聚合，结果写入 report_count_map。"""
    all_biz_ids = set()
    agg_kwargs = {}
    report_qs = [item[4] for item in items]
    # 当组内所有项均带过滤条件时，将并集下推至 WHERE，避免 subtype 等最左前缀复合索引失效
    pushdown_filter = functools.reduce(operator.or_, report_qs) if all(bool(q) for q in report_qs) else None
    is_single_item = len(items) == 1

    for idx, (db_type, report_cls, manage_bizs, assist_bizs, report_q) in enumerate(items):
        # 单视图组条件已下推至 WHERE，Count(filter=...) 中不再重复拼接 report_q
        base_filter = Q() if (is_single_item and pushdown_filter is not None) else report_q
        if manage_bizs:
            all_biz_ids.update(manage_bizs)
            agg_kwargs[f"m_{idx}"] = Count("pk", filter=base_filter & Q(bk_biz_id__in=manage_bizs))
        if assist_bizs:
            all_biz_ids.update(assist_bizs)
            agg_kwargs[f"a_{idx}"] = Count("pk", filter=base_filter & Q(bk_biz_id__in=assist_bizs))

    if not all_biz_ids:
        return

    base_qs = model.objects.filter(pushdown_filter) if pushdown_filter is not None else model.objects.all()
    queryset = _prepare_base_queryset(base_qs, time_range, min_days, bk_biz_id, exclude_bk_biz_ids)
    # 下推业务范围到 WHERE，并清除默认排序避免无关排序开销
    counts = queryset.filter(bk_biz_id__in=all_biz_ids).order_by().aggregate(**agg_kwargs)

    for idx, (db_type, report_cls, _, _, _) in enumerate(items):
        report_count_map[db_type][report_cls.report_type] = {
            "manage_count": counts.get(f"m_{idx}", 0) or 0,
            "assist_count": counts.get(f"a_{idx}", 0) or 0,
        }


def _run_single_report_count(
    db_type: str,
    report_cls,
    manage_bizs: List[int],
    assist_bizs: List[int],
    time_range: str,
    bk_biz_id: Optional[int],
    exclude_bk_biz_ids: List[int],
    report_count_map: Dict[str, Dict[str, Dict[str, int]]],
) -> None:
    """不合并分支：对含跨表 JOIN、distinct 或无法转为 Q 的 where 节点的巡检项执行单条聚合查询。"""
    all_biz_ids = set(manage_bizs) | set(assist_bizs)
    if not all_biz_ids:
        return
    min_days = getattr(report_cls, "min_time_range_days", None)
    queryset = _prepare_base_queryset(report_cls.queryset, time_range, min_days, bk_biz_id, exclude_bk_biz_ids)
    counts = (
        queryset.filter(bk_biz_id__in=all_biz_ids)
        .order_by()
        .aggregate(
            manage_count=Count("pk", filter=Q(bk_biz_id__in=manage_bizs)),
            assist_count=Count("pk", filter=Q(bk_biz_id__in=assist_bizs)),
        )
    )
    report_count_map[db_type][report_cls.report_type] = counts


def calc_report_count(
    username: str, time_range: str = "", bk_biz_id: int = None
) -> Dict[str, Dict[str, Dict[str, int]]]:
    """按 组件类型 -> 巡检项 统计“待我处理/待我协助”的巡检数量

    get_report_count 接口与每日待办提醒任务共用该口径，避免两处统计结果不一致。
    口径说明：
    - 状态：异常 + 预警
    - 时间：基于 create_at，time_range 为空且未配置 min_time_range_days 时不限时间；
      低频报表在配置了 min_time_range_days 时按最小时间窗兜底
    - 业务：待我处理取 DBA 首位为用户本人的业务，待我协助取用户在其中但非首位的业务；
      同时排除 DB_REPORT_EXCLUDE_BIZS 中配置的业务，与列表页 filter_queryset 保持一致

    性能优化：单次查询 DBAdministrator、空业务剪枝、业务过滤下推 WHERE，
    并将共用同一数据表且最小时间窗相同的单表巡检项合并为一次 aggregate SQL。
    """
    exclude_bk_biz_ids = SystemSettings.get_setting_value(SystemSettingsEnum.DB_REPORT_EXCLUDE_BIZS, default=[])
    db_types = list(db_report_maps.keys())
    manage_bizs_map, assist_bizs_map = _get_user_bizs_by_db_type(db_types, username)

    report_count_map: Dict[str, Dict[str, Dict[str, int]]] = {}
    groups = defaultdict(list)
    fallbacks = []

    for db_type, report_classes in db_report_maps.items():
        report_count_map[db_type] = {}
        manage_bizs = manage_bizs_map.get(db_type, [])
        assist_bizs = assist_bizs_map.get(db_type, [])
        is_empty_biz = not manage_bizs and not assist_bizs

        for report_cls in report_classes:
            report_count_map[db_type][report_cls.report_type] = {"manage_count": 0, "assist_count": 0}
            if is_empty_biz:
                continue

            min_days = getattr(report_cls, "min_time_range_days", None)
            base_qs = report_cls.queryset
            # 仅单表无 JOIN 且无 distinct/union/annotate/slice 修饰，且 where 可安全转为 Q 时参与同表合并；
            # 其余走单条聚合（union/切片 queryset 无法再 filter，会显式报错而非静默算错）
            report_q = _where_to_q(base_qs.query.where) if _can_merge_queryset(base_qs) else None
            if report_q is None:
                fallbacks.append((db_type, report_cls, manage_bizs, assist_bizs))
            else:
                groups[(base_qs.model, min_days)].append((db_type, report_cls, manage_bizs, assist_bizs, report_q))

    for (model, min_days), items in groups.items():
        _run_merged_group_count(model, min_days, items, time_range, bk_biz_id, exclude_bk_biz_ids, report_count_map)

    for db_type, report_cls, manage_bizs, assist_bizs in fallbacks:
        _run_single_report_count(
            db_type, report_cls, manage_bizs, assist_bizs, time_range, bk_biz_id, exclude_bk_biz_ids, report_count_map
        )

    return report_count_map
