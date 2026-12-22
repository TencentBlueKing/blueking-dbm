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
import datetime
from collections import defaultdict
from typing import Any, Dict, List, Optional, Sequence, Tuple

from django.utils import timezone

from backend.constants import IP_PORT_DIVIDER
from backend.db_report.enums import ReportStateType
from backend.db_report.models.redis_backup_result import RedisBackupResult, RedisBinlogResult

BINLOG_TABLE_CHUNK_SIZE = 2000

_STATUS_PRIORITY = {
    "to_backup_system_success": 3,
    "to_backup_system_failed": 2,
    "to_backup_system_start": 1,
}

_TABLE_FIELDS = (
    "immute_domain",
    "backup_taskid",
    "backup_tag",
    "backup_end_time",
    "backup_begin_time",
    "backup_status",
    "backup_host",
    "backup_port",
    "redis_role",
    "backup_file_size",
    "backup_file",
)


def _format_local_time(dt: Optional[datetime.datetime]) -> str:
    """Convert a DB timestamp (UTC-aware or naive UTC) to a local-timezone ISO string."""
    if dt is None:
        return ""
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, datetime.timezone.utc)
    return timezone.localtime(dt).isoformat()


def _convert_table_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """Convert a report_db values() dict into the same internal shape as bklog_query._convert_log."""
    port = row.get("backup_port")
    return {
        "cluster_domain": row.get("immute_domain") or "",
        "task_id": str(row.get("backup_taskid") or ""),
        "file_type": row.get("backup_tag") or "",
        "uptime": _format_local_time(row.get("backup_end_time")),
        "backup_status": row.get("backup_status") or "",
        "backup_status_info": "",
        "redis_ip": row.get("backup_host") or "",
        "redis_port": str(port) if port is not None else "",
        "redis_role": row.get("redis_role") or "",
        "file_size": int(row.get("backup_file_size") or 0),
        "file_name": (row.get("backup_file") or "").split("/")[-1],
        "file_last_mtime": _format_local_time(row.get("backup_begin_time")),
    }


def batch_fetch_full_backup_table(
    start_time: datetime.datetime,
    end_time: datetime.datetime,
    domains: List[str],
) -> Dict[str, List[Dict[str, Any]]]:
    """Fetch full-backup rows for a batch of domains from report_db, grouped by domain.

    Queries all ``backup_status`` values so ``to_backup_system_start`` and
    ``to_backup_system_failed`` rows participate in API cross-check and error
    attribution identically to BKLog.
    """
    if not domains:
        return {}

    rows = (
        RedisBackupResult.objects.using("report_db")
        .filter(
            immute_domain__in=domains,
            backup_end_time__gte=start_time,
            backup_end_time__lte=end_time,
        )
        .values(*_TABLE_FIELDS)
    )
    result: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        entry = _convert_table_row(row)
        result[entry["cluster_domain"]].append(entry)
    return result


def fetch_cluster_binlog_table(
    start_time: datetime.datetime,
    end_time: datetime.datetime,
    domain: str,
    slave_instances: List[str],
) -> Dict[str, List[Dict[str, Any]]]:
    """Fetch binlog rows for a cluster from report_db, grouped by tracked slave instance."""
    result: Dict[str, List[Dict[str, Any]]] = {inst: [] for inst in slave_instances}
    if not slave_instances:
        return result

    tracked = set(slave_instances)
    rows = (
        RedisBinlogResult.objects.using("report_db")
        .filter(
            immute_domain=domain,
            backup_end_time__gte=start_time,
            backup_end_time__lte=end_time,
        )
        .values(*_TABLE_FIELDS)
        .iterator(chunk_size=BINLOG_TABLE_CHUNK_SIZE)
    )
    for row in rows:
        port = row.get("backup_port")
        inst_addr = f"{row.get('backup_host') or ''}{IP_PORT_DIVIDER}{port if port is not None else ''}"
        if inst_addr in tracked:
            result[inst_addr].append(_convert_table_row(row))
    return result


def _entry_dedup_key(entry: Dict[str, Any]) -> Optional[Tuple[str, ...]]:
    ip = str(entry.get("redis_ip") or "")
    port = str(entry.get("redis_port") or "")
    task_id = str(entry.get("task_id") or "")
    file_name = str(entry.get("file_name") or "")
    if task_id and file_name:
        return ("tf", ip, port, task_id, file_name)
    if task_id:
        return ("t", ip, port, task_id)
    if file_name:
        return ("f", ip, port, file_name)
    return None


def _merge_entry_pair(existing: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    existing_rank = _STATUS_PRIORITY.get(existing.get("backup_status", ""), 0)
    incoming_rank = _STATUS_PRIORITY.get(incoming.get("backup_status", ""), 0)
    if incoming_rank > existing_rank:
        winner, fallback = dict(incoming), existing
    else:
        winner, fallback = dict(existing), incoming

    if winner.get("backup_status") == fallback.get("backup_status"):
        if not winner.get("backup_status_info") and fallback.get("backup_status_info"):
            winner["backup_status_info"] = fallback["backup_status_info"]

    for field in ("uptime", "file_name", "file_last_mtime"):
        if not winner.get(field) and fallback.get(field):
            winner[field] = fallback[field]
    return winner


def merge_backup_entries(
    bklog_entries: Sequence[Dict[str, Any]],
    table_entries: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Merge BKLog and result-table entries without double counting the same backup.

    Colliding entries keep the higher-priority status
    (``to_backup_system_success`` > ``to_backup_system_failed`` > ``to_backup_system_start``)
    and backfill missing metadata such as BKLog's ``backup_status_info``.
    """
    merged: List[Dict[str, Any]] = []
    index_by_key: Dict[Tuple[str, ...], int] = {}

    for entry in (*bklog_entries, *table_entries):
        key = _entry_dedup_key(entry)
        if key is None:
            merged.append(dict(entry))
            continue
        if key not in index_by_key:
            index_by_key[key] = len(merged)
            merged.append(dict(entry))
        else:
            idx = index_by_key[key]
            merged[idx] = _merge_entry_pair(merged[idx], entry)

    return merged


def apply_dual_source_verdict(
    state: str,
    msg: str,
    *,
    has_bklog: bool,
    has_table: bool,
    bklog_error: bool = False,
    table_error: bool = False,
) -> Tuple[str, str]:
    """Combine merged health verdict with dual-source presence.

    - Both sources present: preserve ``(state, msg)``.
    - Only one source present: downgrade ``NORMAL`` -> ``WARNING`` (never downgrade
      ``ABNORMAL``) and annotate which source had records and why the other lacked them.
    """
    if has_bklog and has_table:
        return state, msg

    if has_bklog and not has_table:
        reason = "table query failed" if table_error else "missing in table"
        final_state = ReportStateType.WARNING.value if state == ReportStateType.NORMAL.value else state
        return final_state, f"{msg}; only found in bklog ({reason})"

    if has_table and not has_bklog:
        reason = "bklog query failed" if bklog_error else "missing in bklog"
        final_state = ReportStateType.WARNING.value if state == ReportStateType.NORMAL.value else state
        return final_state, f"{msg}; only found in table ({reason})"

    return state, msg


def format_no_records_detail(*, bklog_error: bool = False, table_error: bool = False) -> str:
    """Format a clear diagnostic message when neither source returned any records."""
    if bklog_error and table_error:
        return "both bklog and table queries failed"
    if bklog_error:
        return "no records found (bklog query failed, table empty)"
    if table_error:
        return "no records found (table query failed, bklog empty)"
    return "no records found in bklog or table"
