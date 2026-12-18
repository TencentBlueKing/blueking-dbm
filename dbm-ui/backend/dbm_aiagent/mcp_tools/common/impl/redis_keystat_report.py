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
from typing import Any, Dict, List, Optional

from backend.db_services.redis.redis_keystat_report.models import RankItem, ReportItem, ReportRecord

MAX_KEYSTAT_OFFSET = 10000

RECORD_FIELDS = (
    "record_id",
    "ticket_id",
    "root_id",
    "bk_biz_id",
    "cluster_id",
    "cluster_type",
    "immute_domain",
    "cluster_shard_num",
    "analyzed_shard_num",
    "analysis_time",
    "redis_version",
    "source_type",
    "source_role",
    "source_addr_list",
    "atime_available",
    "sampling_ratio",
    "status",
    "current_progress",
    "exec_ip",
    "keystat_report_rows_num",
    "keystat_rank_rows_num",
    "creator",
    "create_at",
    "update_at",
)

REPORT_ITEM_FIELDS = (
    "id",
    "record_id",
    "key_type",
    "key_class",
    "key_name",
    "count",
    "count_with_ttl",
    "member_max_count",
    "avg_key_length",
    "avg_ttl",
    "avg_ttl_human",
    "min_idletime",
    "min_idletime_show",
    "avg_key_used_bytes",
    "mem_used_bytes",
    "mem_used_pct",
)

RANK_ITEM_FIELDS = (
    "id",
    "record_id",
    "key_name",
    "key_type",
    "rank_value",
    "ttl",
    "ttl_human",
    "atime",
    "member",
    "member_len",
    "key_length",
    "value_size",
    "db",
    "memory_size",
)


def query_keystat_records(
    *,
    bk_biz_id: Optional[int] = None,
    cluster_id: Optional[int] = None,
    immute_domain: Optional[str] = None,
    ticket_id: Optional[int] = None,
    status: Optional[str] = None,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
    offset: int = 0,
    limit: int = 50,
) -> Dict[str, Any]:
    """Query Redis memory analysis (keystat) report records with filters and pagination."""
    queryset = ReportRecord.objects.all()
    if bk_biz_id is not None:
        queryset = queryset.filter(bk_biz_id=bk_biz_id)
    if cluster_id is not None:
        queryset = queryset.filter(cluster_id=cluster_id)
    if immute_domain:
        queryset = queryset.filter(immute_domain__icontains=immute_domain.strip())
    if ticket_id is not None:
        queryset = queryset.filter(ticket_id=ticket_id)
    if status:
        queryset = queryset.filter(status=status)
    if start_time:
        queryset = queryset.filter(create_at__gte=start_time)
    if end_time:
        queryset = queryset.filter(create_at__lte=end_time)

    queryset = queryset.order_by("-create_at", "-record_id")
    total = queryset.count()
    end = offset + limit
    items: List[dict] = list(queryset.values(*RECORD_FIELDS)[offset:end])
    return {"total": total, "items": items}


def query_keystat_details(
    *,
    record_id: int,
    key_type: Optional[str] = None,
    key_class: Optional[str] = None,
    offset: int = 0,
    limit: int = 100,
) -> Dict[str, Any]:
    """Query key-pattern memory breakdown for a keystat record, ordered by mem_used_bytes desc."""
    queryset = ReportItem.objects.filter(record_id=record_id)
    if key_type:
        queryset = queryset.filter(key_type=key_type)
    if key_class:
        queryset = queryset.filter(key_class__icontains=key_class.strip())

    queryset = queryset.order_by("-mem_used_bytes", "id")
    total = queryset.count()
    end = offset + limit
    items: List[dict] = list(queryset.values(*REPORT_ITEM_FIELDS)[offset:end])
    return {"total": total, "items": items}


def query_keystat_rank(
    *,
    record_id: int,
    key_type: Optional[str] = None,
    offset: int = 0,
    limit: int = 100,
) -> Dict[str, Any]:
    """Query big-key rank list for a keystat record, ordered by memory_size desc."""
    queryset = RankItem.objects.filter(record_id=record_id)
    if key_type:
        queryset = queryset.filter(key_type=key_type)

    queryset = queryset.order_by("-memory_size", "id")
    total = queryset.count()
    end = offset + limit
    items: List[dict] = list(queryset.values(*RANK_ITEM_FIELDS)[offset:end])
    return {"total": total, "items": items}
