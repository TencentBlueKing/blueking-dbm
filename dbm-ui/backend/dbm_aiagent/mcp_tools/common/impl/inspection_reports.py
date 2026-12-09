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

from datetime import datetime, timedelta
from typing import Callable, List, Optional

from django.db.models import Max, Q
from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType
from backend.db_report.enums.mongodb_check_sub_type import (
    MongodbAffinityCheckSubType,
    MongodbBackupCheckSubType,
    MongodbExporterCheckSubType,
)
from backend.db_report.models import MetaCheckReport, MongodbBackupCheckReport, RedisCheckReport
from backend.dbm_aiagent.mcp_tools.exceptions import DBMMcpForbiddenException
from backend.dbm_aiagent.mcp_tools.redis.impl.redis_reports import (
    REDIS_CLUSTER_TYPE_VALUES,
    _normalize_meta_check_row,
    _resolve_models_and_subtype_values,
    resolve_biz_ids_for_query,
)

MONGODB_CLUSTER_TYPE_VALUES = [ct.value for ct in (ClusterType.db_type_to_cluster_types(DBType.MongoDB.value) or [])]

MONGODB_SUBTYPE_VALUES = frozenset(
    {
        MongodbBackupCheckSubType.FullBackup.value,
        MongodbBackupCheckSubType.IncrBackup.value,
        MongodbExporterCheckSubType.Up.value,
        MongodbAffinityCheckSubType.ClusterAffinity.value,
    }
)

COMMON_OUTPUT_FIELDS = (
    "bk_biz_id",
    "cluster",
    "cluster_type",
    "shard",
    "instance",
    "subtype",
    "msg",
    "create_at",
    "failed_days",
    "state",
)

SUPPORTED_DB_TYPES = frozenset({DBType.Redis.value, DBType.MongoDB.value})
MAX_INSPECTION_REPORT_OFFSET = 10000


def assert_db_type_supported(db_type: str) -> None:
    if db_type not in SUPPORTED_DB_TYPES:
        raise DBMMcpForbiddenException(
            msg=_("db_type {db_type} is not supported. allowed={allowed}").format(
                db_type=db_type, allowed=sorted(SUPPORTED_DB_TYPES)
            )
        )


def _resolve_mongodb_subtypes(subtypes: Optional[List[str]]) -> List[str]:
    if not subtypes:
        return list(MONGODB_SUBTYPE_VALUES)
    invalid = [s for s in subtypes if s not in MONGODB_SUBTYPE_VALUES]
    if invalid:
        raise DBMMcpForbiddenException(
            msg=_("unsupported mongodb subtypes: {invalid}. allowed={allowed}").format(
                invalid=invalid, allowed=sorted(MONGODB_SUBTYPE_VALUES)
            )
        )
    return subtypes


def paginate_latest_groups(groups: List[dict], offset: int, limit: int) -> dict:
    """Page groups that are already one row per (subtype, cluster, instance), newest first."""
    ordered = sorted(groups, key=lambda row: row["latest_at"], reverse=True)
    end = offset + limit
    return {"total": len(ordered), "groups": ordered[offset:end]}


def _group_key(row: dict, group_fields: List[str]):
    return tuple(row.get(field) for field in group_fields)


def _apply_report_filters(
    queryset, *, bk_biz_ids, cluster_domain, subtype_values, cluster_types, states, start_time, end_time
):
    queryset = queryset.filter(subtype__in=subtype_values)
    if bk_biz_ids:
        queryset = queryset.filter(bk_biz_id__in=bk_biz_ids)
    if cluster_domain:
        queryset = queryset.filter(cluster=cluster_domain)
    if cluster_types:
        queryset = queryset.filter(cluster_type__in=cluster_types)
    if states:
        queryset = queryset.filter(state__in=states)
    if not start_time and not end_time:
        start_time = datetime.now() - timedelta(hours=24)
    if start_time:
        queryset = queryset.filter(create_at__gte=start_time)
    if end_time:
        queryset = queryset.filter(create_at__lte=end_time)
    return queryset


def _latest_groups(queryset, group_fields: List[str]) -> List[dict]:
    return list(queryset.values(*group_fields).annotate(latest_at=Max("create_at")))


def _rows_for_groups(queryset, page_groups: List[dict], group_fields: List[str], value_fields, normalizer=None):
    if not page_groups:
        return []
    cond = Q()
    order = {}
    for index, group in enumerate(page_groups):
        lookup = {field: group[field] for field in group_fields}
        lookup["create_at"] = group["latest_at"]
        cond |= Q(**lookup)
        order[_group_key(group, group_fields)] = index
    slots = [None] * len(page_groups)
    rows = queryset.filter(cond).order_by("-create_at", "-id").values("id", *value_fields)
    for row in rows:
        index = order.get(_group_key(row, group_fields))
        if index is None or slots[index] is not None:
            continue
        item = normalizer(row) if normalizer else {field: row[field] for field in value_fields}
        item.pop("id", None)
        slots[index] = item
    return [item for item in slots if item is not None]


def _page_queryset(
    queryset,
    *,
    group_fields: List[str],
    value_fields,
    offset: int,
    limit: int,
    normalizer: Optional[Callable] = None,
) -> dict:
    grouped = queryset.values(*group_fields).annotate(latest_at=Max("create_at")).order_by("-latest_at")
    total = grouped.count()
    end = offset + limit
    page_groups = list(grouped[offset:end])
    items = _rows_for_groups(queryset, page_groups, group_fields, value_fields, normalizer)
    return {"total": total, "items": items}


def _query_mongodb_reports(
    *,
    bk_biz_ids: Optional[List[int]] = None,
    cluster_domain: Optional[str] = None,
    subtypes: Optional[List[str]] = None,
    states: Optional[List[str]] = None,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
    offset: int = 0,
    limit: int = 100,
) -> dict:
    subtype_values = _resolve_mongodb_subtypes(subtypes)
    queryset = _apply_report_filters(
        MongodbBackupCheckReport.objects.all(),
        bk_biz_ids=bk_biz_ids,
        cluster_domain=cluster_domain,
        subtype_values=subtype_values,
        cluster_types=MONGODB_CLUSTER_TYPE_VALUES,
        states=states,
        start_time=start_time,
        end_time=end_time,
    )
    return _page_queryset(
        queryset,
        group_fields=["subtype", "cluster", "instance"],
        value_fields=COMMON_OUTPUT_FIELDS,
        offset=offset,
        limit=limit,
    )


META_OUTPUT_FIELDS = (
    "bk_biz_id",
    "cluster",
    "cluster_type",
    "ip",
    "port",
    "subtype",
    "msg",
    "create_at",
    "failed_days",
    "state",
)


def _query_redis_reports(
    *,
    bk_biz_ids: Optional[List[int]] = None,
    cluster_domain: Optional[str] = None,
    subtypes: Optional[List[str]] = None,
    states: Optional[List[str]] = None,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
    offset: int = 0,
    limit: int = 100,
) -> dict:
    """Latest row per (subtype, cluster, instance) across Redis report tables, then page."""
    tagged_groups = []
    querysets = {}
    for model, subtype_values in _resolve_models_and_subtype_values(subtypes):
        queryset = _apply_report_filters(
            model.objects.all(),
            bk_biz_ids=bk_biz_ids,
            cluster_domain=cluster_domain,
            subtype_values=subtype_values,
            cluster_types=REDIS_CLUSTER_TYPE_VALUES,
            states=states,
            start_time=start_time,
            end_time=end_time,
        )
        querysets[model] = queryset
        if model is RedisCheckReport:
            group_fields = ["subtype", "cluster", "instance"]
        else:
            group_fields = ["subtype", "cluster", "ip", "port"]
        for group in _latest_groups(queryset, group_fields):
            group["_model"] = model
            group["_fields"] = group_fields
            tagged_groups.append(group)
    page = paginate_latest_groups(tagged_groups, offset, limit)
    items = []
    for model in querysets:
        model_groups = [group for group in page["groups"] if group["_model"] is model]
        if not model_groups:
            continue
        group_fields = model_groups[0]["_fields"]
        if model is MetaCheckReport:
            rows = _rows_for_groups(
                querysets[model], model_groups, group_fields, META_OUTPUT_FIELDS, _normalize_meta_check_row
            )
        else:
            rows = _rows_for_groups(querysets[model], model_groups, group_fields, COMMON_OUTPUT_FIELDS)
        items.extend(rows)
    items.sort(key=lambda row: row["create_at"], reverse=True)
    return {"total": page["total"], "items": items}


def query_inspection_reports_by_biz(
    *,
    db_type: str,
    bk_biz_ids: Optional[List[int]] = None,
    subtypes: Optional[List[str]] = None,
    states: Optional[List[str]] = None,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
    offset: int = 0,
    limit: int = 100,
) -> dict:
    assert_db_type_supported(db_type)
    if db_type == DBType.Redis.value:
        return _query_redis_reports(
            bk_biz_ids=bk_biz_ids,
            subtypes=subtypes,
            states=states,
            start_time=start_time,
            end_time=end_time,
            offset=offset,
            limit=limit,
        )
    return _query_mongodb_reports(
        bk_biz_ids=bk_biz_ids,
        subtypes=subtypes,
        states=states,
        start_time=start_time,
        end_time=end_time,
        offset=offset,
        limit=limit,
    )


def query_inspection_reports_by_cluster(
    *,
    db_type: str,
    cluster_domain: str,
    subtypes: Optional[List[str]] = None,
    states: Optional[List[str]] = None,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
    offset: int = 0,
    limit: int = 100,
) -> dict:
    assert_db_type_supported(db_type)
    if db_type == DBType.Redis.value:
        return _query_redis_reports(
            cluster_domain=cluster_domain,
            subtypes=subtypes,
            states=states,
            start_time=start_time,
            end_time=end_time,
            offset=offset,
            limit=limit,
        )
    return _query_mongodb_reports(
        cluster_domain=cluster_domain,
        subtypes=subtypes,
        states=states,
        start_time=start_time,
        end_time=end_time,
        offset=offset,
        limit=limit,
    )


__all__ = [
    "SUPPORTED_DB_TYPES",
    "MONGODB_SUBTYPE_VALUES",
    "assert_db_type_supported",
    "query_inspection_reports_by_biz",
    "query_inspection_reports_by_cluster",
    "resolve_biz_ids_for_query",
]
