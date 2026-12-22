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
from unittest.mock import MagicMock, patch

from django.utils import timezone

"""
Tests for table_query.py — result table fetching, timezone conversion, merging, and dual-source verdicts.

Source-module imports are done lazily to avoid triggering the
``local_tasks/__init__.py`` import chain.
"""

_PATCH_FULL_MODEL = "backend.db_periodic_task.local_tasks.redis_backup.table_query.RedisBackupResult"
_PATCH_BINLOG_MODEL = "backend.db_periodic_task.local_tasks.redis_backup.table_query.RedisBinlogResult"


def _make_table_row(**overrides):
    row = {
        "immute_domain": "test.example.db",
        "backup_taskid": "t42",
        "backup_tag": "REDIS_FULL",
        "backup_end_time": datetime.datetime(2024, 1, 14, 21, 30, 0, tzinfo=datetime.timezone.utc),
        "backup_begin_time": datetime.datetime(2024, 1, 14, 21, 0, 0, tzinfo=datetime.timezone.utc),
        "backup_status": "to_backup_system_success",
        "backup_host": "3.3.3.2",
        "backup_port": 30000,
        "redis_role": "slave",
        "backup_file_size": 2048,
        "backup_file": "/data/dbbak/00001-redis-slave-3.3.3.2-30000-20240115-050000.rdb",
    }
    row.update(overrides)
    return row


# ---------------------------------------------------------------------------
# _convert_table_row & timezone conversion
# ---------------------------------------------------------------------------
def test_convert_table_row_field_mapping_and_local_timezone():
    from backend.db_periodic_task.local_tasks.redis_backup.table_query import _convert_table_row

    utc_end = datetime.datetime(2024, 1, 14, 21, 30, 0, tzinfo=datetime.timezone.utc)
    utc_begin = datetime.datetime(2024, 1, 14, 21, 0, 0, tzinfo=datetime.timezone.utc)
    row = _make_table_row(backup_end_time=utc_end, backup_begin_time=utc_begin)

    with timezone.override(datetime.timezone(datetime.timedelta(hours=8))):
        entry = _convert_table_row(row)

    assert entry["cluster_domain"] == "test.example.db"
    assert entry["task_id"] == "t42"
    assert entry["file_type"] == "REDIS_FULL"
    assert entry["uptime"] == "2024-01-15T05:30:00+08:00"
    assert entry["file_last_mtime"] == "2024-01-15T05:00:00+08:00"
    assert entry["backup_status"] == "to_backup_system_success"
    assert entry["backup_status_info"] == ""
    assert entry["redis_ip"] == "3.3.3.2"
    assert entry["redis_port"] == "30000"
    assert entry["redis_role"] == "slave"
    assert entry["file_size"] == 2048
    assert entry["file_name"] == "00001-redis-slave-3.3.3.2-30000-20240115-050000.rdb"


def test_convert_table_row_handles_none_timestamps_and_naive_utc():
    from backend.db_periodic_task.local_tasks.redis_backup.table_query import _convert_table_row

    naive_utc = datetime.datetime(2024, 1, 15, 5, 15, 0)
    row = _make_table_row(backup_end_time=naive_utc, backup_begin_time=None, backup_file="")

    with timezone.override(datetime.timezone(datetime.timedelta(hours=8))):
        entry = _convert_table_row(row)

    assert entry["uptime"] == "2024-01-15T13:15:00+08:00"
    assert entry["file_last_mtime"] == ""
    assert entry["file_name"] == ""


# ---------------------------------------------------------------------------
# batch_fetch_full_backup_table
# ---------------------------------------------------------------------------
def test_batch_fetch_full_backup_table_empty_domains():
    from backend.db_periodic_task.local_tasks.redis_backup.table_query import batch_fetch_full_backup_table

    start = datetime.datetime(2024, 1, 15, tzinfo=datetime.timezone.utc)
    end = datetime.datetime(2024, 1, 16, tzinfo=datetime.timezone.utc)
    with patch(_PATCH_FULL_MODEL) as mock_model:
        result = batch_fetch_full_backup_table(start, end, [])
    assert result == {}
    mock_model.objects.using.assert_not_called()


def test_batch_fetch_full_backup_table_preserves_all_statuses_and_groups_by_domain():
    from backend.db_periodic_task.local_tasks.redis_backup.table_query import batch_fetch_full_backup_table

    rows = [
        _make_table_row(immute_domain="d1.db", backup_taskid="t1", backup_status="to_backup_system_success"),
        _make_table_row(immute_domain="d1.db", backup_taskid="t2", backup_status="to_backup_system_start"),
        _make_table_row(immute_domain="d2.db", backup_taskid="t3", backup_status="to_backup_system_failed"),
    ]
    mock_qs = MagicMock()
    mock_qs.values.return_value = rows
    mock_using = MagicMock()
    mock_using.filter.return_value = mock_qs

    start = datetime.datetime(2024, 1, 15, tzinfo=datetime.timezone.utc)
    end = datetime.datetime(2024, 1, 16, tzinfo=datetime.timezone.utc)
    with patch(_PATCH_FULL_MODEL) as mock_model:
        mock_model.objects.using.return_value = mock_using
        result = batch_fetch_full_backup_table(start, end, ["d1.db", "d2.db"])

    mock_model.objects.using.assert_called_once_with("report_db")
    filter_kwargs = mock_using.filter.call_args.kwargs
    assert "backup_status" not in filter_kwargs
    assert filter_kwargs["immute_domain__in"] == ["d1.db", "d2.db"]
    assert filter_kwargs["backup_end_time__gte"] == start
    assert filter_kwargs["backup_end_time__lte"] == end

    assert [e["backup_status"] for e in result["d1.db"]] == [
        "to_backup_system_success",
        "to_backup_system_start",
    ]
    assert [e["backup_status"] for e in result["d2.db"]] == ["to_backup_system_failed"]


# ---------------------------------------------------------------------------
# fetch_cluster_binlog_table
# ---------------------------------------------------------------------------
def test_fetch_cluster_binlog_table_groups_tracked_slaves_via_iterator():
    from backend.db_periodic_task.local_tasks.redis_backup.table_query import fetch_cluster_binlog_table

    rows = [
        _make_table_row(
            backup_host="3.3.3.2",
            backup_port=30000,
            backup_status="to_backup_system_success",
            backup_file="/data/dbbak/binlog-3.3.3.2-30000-0001-20240115100000.log.zst",
        ),
        _make_table_row(
            backup_host="3.3.3.2",
            backup_port=30000,
            backup_status="to_backup_system_failed",
            backup_file="binlog-3.3.3.2-30000-0002-20240115102000.log.zst",
        ),
        _make_table_row(
            backup_host="3.3.3.9",
            backup_port=30000,
            backup_status="to_backup_system_success",
            backup_file="binlog-3.3.3.9-30000-0001-20240115100000.log.zst",
        ),
    ]
    mock_values = MagicMock()
    mock_values.iterator.return_value = iter(rows)
    mock_qs = MagicMock()
    mock_qs.values.return_value = mock_values
    mock_using = MagicMock()
    mock_using.filter.return_value = mock_qs

    start = datetime.datetime(2024, 1, 15, tzinfo=datetime.timezone.utc)
    end = datetime.datetime(2024, 1, 16, tzinfo=datetime.timezone.utc)
    with patch(_PATCH_BINLOG_MODEL) as mock_model:
        mock_model.objects.using.return_value = mock_using
        result = fetch_cluster_binlog_table(start, end, "test.example.db", ["3.3.3.2:30000", "3.3.3.2:30001"])

    mock_model.objects.using.assert_called_once_with("report_db")
    filter_kwargs = mock_using.filter.call_args.kwargs
    assert "backup_status" not in filter_kwargs
    assert filter_kwargs["immute_domain"] == "test.example.db"
    mock_values.iterator.assert_called_once()

    assert len(result["3.3.3.2:30000"]) == 2
    assert result["3.3.3.2:30000"][0]["file_name"] == "binlog-3.3.3.2-30000-0001-20240115100000.log.zst"
    assert result["3.3.3.2:30001"] == []
    assert "3.3.3.9:30000" not in result


# ---------------------------------------------------------------------------
# merge_backup_entries
# ---------------------------------------------------------------------------
def test_merge_dedups_identical_backup_across_sources():
    from backend.db_periodic_task.local_tasks.redis_backup.table_query import merge_backup_entries

    bklog = [
        {
            "redis_ip": "3.3.3.2",
            "redis_port": "30000",
            "task_id": "t1",
            "file_name": "backup-05.rdb",
            "backup_status": "to_backup_system_success",
            "uptime": "2024-01-15T05:30:00+08:00",
            "backup_status_info": "",
        }
    ]
    table = [
        {
            "redis_ip": "3.3.3.2",
            "redis_port": "30000",
            "task_id": "t1",
            "file_name": "backup-05.rdb",
            "backup_status": "to_backup_system_success",
            "uptime": "2024-01-15T05:30:00+08:00",
            "backup_status_info": "",
        }
    ]
    merged = merge_backup_entries(bklog, table)
    assert len(merged) == 1
    assert merged[0]["backup_status"] == "to_backup_system_success"


def test_merge_prefers_terminal_success_over_start_and_failed():
    from backend.db_periodic_task.local_tasks.redis_backup.table_query import merge_backup_entries

    bklog = [
        {
            "redis_ip": "3.3.3.2",
            "redis_port": "30000",
            "task_id": "t1",
            "file_name": "f1.rdb",
            "backup_status": "to_backup_system_start",
            "uptime": "2024-01-15T05:00:00+08:00",
            "backup_status_info": "uploading",
        },
        {
            "redis_ip": "3.3.3.2",
            "redis_port": "30000",
            "task_id": "t2",
            "file_name": "f2.rdb",
            "backup_status": "to_backup_system_failed",
            "uptime": "2024-01-15T13:00:00+08:00",
            "backup_status_info": "disk full",
        },
    ]
    table = [
        {
            "redis_ip": "3.3.3.2",
            "redis_port": "30000",
            "task_id": "t1",
            "file_name": "f1.rdb",
            "backup_status": "to_backup_system_success",
            "uptime": "2024-01-15T05:05:00+08:00",
            "backup_status_info": "",
        },
        {
            "redis_ip": "3.3.3.2",
            "redis_port": "30000",
            "task_id": "t2",
            "file_name": "f2.rdb",
            "backup_status": "to_backup_system_failed",
            "uptime": "2024-01-15T13:00:00+08:00",
            "backup_status_info": "",
        },
    ]
    merged = merge_backup_entries(bklog, table)
    assert len(merged) == 2
    by_tid = {e["task_id"]: e for e in merged}
    assert by_tid["t1"]["backup_status"] == "to_backup_system_success"
    assert by_tid["t1"]["backup_status_info"] == ""
    assert by_tid["t2"]["backup_status"] == "to_backup_system_failed"
    assert by_tid["t2"]["backup_status_info"] == "disk full"


def test_merge_falls_back_to_task_id_or_file_name_and_keeps_unkeyed():
    from backend.db_periodic_task.local_tasks.redis_backup.table_query import merge_backup_entries

    bklog = [
        {"redis_ip": "3.3.3.2", "redis_port": "30000", "task_id": "t1", "backup_status": "to_backup_system_start"},
        {
            "redis_ip": "3.3.3.2",
            "redis_port": "30000",
            "file_name": "only-file.log",
            "backup_status": "to_backup_system_success",
        },
        {"redis_ip": "3.3.3.2", "redis_port": "30000", "backup_status": "to_backup_system_success"},
    ]
    table = [
        {"redis_ip": "3.3.3.2", "redis_port": "30000", "task_id": "t1", "backup_status": "to_backup_system_success"},
        {
            "redis_ip": "3.3.3.2",
            "redis_port": "30000",
            "file_name": "only-file.log",
            "backup_status": "to_backup_system_success",
        },
        {"redis_ip": "3.3.3.2", "redis_port": "30000", "backup_status": "to_backup_system_success"},
    ]
    merged = merge_backup_entries(bklog, table)
    assert len(merged) == 4
    assert merged[0]["backup_status"] == "to_backup_system_success"


# ---------------------------------------------------------------------------
# apply_dual_source_verdict & format_no_records_detail
# ---------------------------------------------------------------------------
def test_apply_dual_source_verdict_both_present_preserves_state():
    from backend.db_periodic_task.local_tasks.redis_backup.table_query import apply_dual_source_verdict
    from backend.db_report.enums import ReportStateType

    state, msg = apply_dual_source_verdict(ReportStateType.NORMAL.value, "ok", has_bklog=True, has_table=True)
    assert state == ReportStateType.NORMAL.value
    assert msg == "ok"


def test_apply_dual_source_verdict_single_source_downgrades_normal_only():
    from backend.db_periodic_task.local_tasks.redis_backup.table_query import apply_dual_source_verdict
    from backend.db_report.enums import ReportStateType

    s1, m1 = apply_dual_source_verdict(ReportStateType.NORMAL.value, "ok", has_bklog=True, has_table=False)
    assert s1 == ReportStateType.WARNING.value
    assert "only found in bklog (missing in table)" in m1

    s2, m2 = apply_dual_source_verdict(
        ReportStateType.NORMAL.value, "ok", has_bklog=True, has_table=False, table_error=True
    )
    assert s2 == ReportStateType.WARNING.value
    assert "only found in bklog (table query failed)" in m2

    s3, m3 = apply_dual_source_verdict(ReportStateType.NORMAL.value, "ok", has_bklog=False, has_table=True)
    assert s3 == ReportStateType.WARNING.value
    assert "only found in table (missing in bklog)" in m3

    s4, m4 = apply_dual_source_verdict(
        ReportStateType.NORMAL.value, "ok", has_bklog=False, has_table=True, bklog_error=True
    )
    assert s4 == ReportStateType.WARNING.value
    assert "only found in table (bklog query failed)" in m4

    # Must NEVER downgrade ABNORMAL to WARNING
    s5, m5 = apply_dual_source_verdict(ReportStateType.ABNORMAL.value, "off-schedule", has_bklog=False, has_table=True)
    assert s5 == ReportStateType.ABNORMAL.value
    assert "off-schedule" in m5
    assert "only found in table (missing in bklog)" in m5

    # WARNING stays WARNING with source suffix
    s6, m6 = apply_dual_source_verdict(ReportStateType.WARNING.value, "seq gaps", has_bklog=True, has_table=False)
    assert s6 == ReportStateType.WARNING.value
    assert "seq gaps" in m6
    assert "only found in bklog (missing in table)" in m6


def test_format_no_records_detail_variants():
    from backend.db_periodic_task.local_tasks.redis_backup.table_query import format_no_records_detail

    assert format_no_records_detail() == "no records found in bklog or table"
    assert format_no_records_detail(bklog_error=True) == "no records found (bklog query failed, table empty)"
    assert format_no_records_detail(table_error=True) == "no records found (table query failed, bklog empty)"
    assert format_no_records_detail(bklog_error=True, table_error=True) == "both bklog and table queries failed"
