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
from typing import List, Optional

from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType
from backend.db_report.enums.mongodb_check_sub_type import (
    MongodbAffinityCheckSubType,
    MongodbBackupCheckSubType,
    MongodbExporterCheckSubType,
)
from backend.db_report.models import MongodbBackupCheckReport
from backend.dbm_aiagent.mcp_tools.exceptions import DBMMcpForbiddenException
from backend.dbm_aiagent.mcp_tools.redis.impl.redis_reports import (
    query_redis_reports_by_biz,
    query_redis_reports_by_cluster,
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


def _deduplicate_latest_per_group(rows: List[dict]) -> List[dict]:
    seen = set()
    result = []
    for row in rows:
        key = (row["subtype"], row["cluster"], row.get("instance", ""))
        if key not in seen:
            seen.add(key)
            result.append(row)
    return result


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
    queryset = MongodbBackupCheckReport.objects.filter(subtype__in=subtype_values)
    if bk_biz_ids:
        queryset = queryset.filter(bk_biz_id__in=bk_biz_ids)
    if cluster_domain:
        queryset = queryset.filter(cluster=cluster_domain)
    if MONGODB_CLUSTER_TYPE_VALUES:
        queryset = queryset.filter(cluster_type__in=MONGODB_CLUSTER_TYPE_VALUES)
    if states:
        queryset = queryset.filter(state__in=states)
    if not start_time and not end_time:
        start_time = datetime.now() - timedelta(hours=24)
    if start_time:
        queryset = queryset.filter(create_at__gte=start_time)
    if end_time:
        queryset = queryset.filter(create_at__lte=end_time)
    fetch_size = offset + limit
    queryset = queryset.order_by("-create_at")[:fetch_size]
    rows = _deduplicate_latest_per_group(list(queryset.values(*COMMON_OUTPUT_FIELDS)))
    sorted_rows = sorted(rows, key=lambda x: x["create_at"], reverse=True)
    items = sorted_rows[offset:fetch_size]
    return {"total": len(items), "items": items}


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
        fetch_size = offset + limit
        res = query_redis_reports_by_biz(
            bk_biz_ids=bk_biz_ids or [],
            subtypes=subtypes,
            states=states,
            start_time=start_time,
            end_time=end_time,
            limit=fetch_size,
        )
        items = res["items"][offset:fetch_size]
        return {"total": len(items), "items": items}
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
        fetch_size = offset + limit
        res = query_redis_reports_by_cluster(
            cluster_domain=cluster_domain,
            subtypes=subtypes,
            states=states,
            start_time=start_time,
            end_time=end_time,
            limit=fetch_size,
        )
        items = res["items"][offset:fetch_size]
        return {"total": len(items), "items": items}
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
