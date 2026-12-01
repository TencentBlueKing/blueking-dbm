# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Doris 慢查询分析 MCP 的无数据库单元测试。
"""

import json
from datetime import datetime, timedelta
from unittest import mock

import pytest

from backend.db_meta.enums import InstanceRole, InstanceStatus
from backend.dbm_aiagent.mcp_tools.doris.impl import doris_slow_query as mod
from backend.dbm_aiagent.mcp_tools.doris.serializers.doris_slow_query import (
    DEFAULT_MIN_QUERY_TIME_MS,
    DEFAULT_QUERY_LIMIT,
    MAX_QUERY_WINDOW_DAYS,
    MIN_QUERY_TIME_MS,
    QUERY_TIME_LAYOUTS,
    DorisAuditLogsInputSerializer,
    DorisShowCreateTablesInputSerializer,
)
from backend.dbm_aiagent.mcp_tools.exceptions import DBMMcpBaseException

# 测试夹具。时间格式取序列化器接受的第一种格式。
_TEST_START = datetime(2026, 11, 20)
_TEST_TIME_LAYOUT = QUERY_TIME_LAYOUTS[0]
_TEST_TARGET_IP = "127.0.0.2"
_TEST_JOB_INSTANCE_ID = 123
# 测试用集群域名和库表名，不使用任何线上真实名称。
_TEST_CLUSTER_DOMAIN = "test.doris.test"
_TEST_DB_NAME = "test_db"
_TEST_DB_NAME_OTHER = "test_db_other"
_TEST_TABLE_NAME = "test_table"
_TEST_TABLE_NAME_OTHER = "test_table_other"
# 与 _TEST_TABLE_NAME 只差大小写，用于确认去重区分大小写。
_TEST_TABLE_NAME_UPPER = "Test_table"


def _audit_serializer(start: datetime, end: datetime) -> DorisAuditLogsInputSerializer:
    """按起止时间构造审计日志序列化器。"""
    return DorisAuditLogsInputSerializer(
        data={
            "cluster_domain": _TEST_CLUSTER_DOMAIN,
            "start_time": start.strftime(_TEST_TIME_LAYOUT),
            "end_time": end.strftime(_TEST_TIME_LAYOUT),
        }
    )


def test_parse_job_logs():
    """作业日志里的结果标记可以被解析成 JSON。"""
    payload = {"sql_type": "audit_logs", "data": {"rows": [], "count": 0}}
    logs = f"some actuator logs\n{mod._RESULT_BEGIN}\n{json.dumps(payload)}\n{mod._RESULT_END}\n"

    assert mod._parse_job_logs(logs, _TEST_JOB_INSTANCE_ID) == payload


def test_parse_job_logs_rejects_unstructured_output_and_redacts_secret():
    """没有结果标记时失败，并且异常信息里不出现明文密码。"""
    with pytest.raises(DBMMcpBaseException) as exc_info:
        mod._parse_job_logs("query failed with secret=MyPass123", _TEST_JOB_INSTANCE_ID, secret="MyPass123")
    assert "MyPass123" not in str(exc_info.value)


def test_parse_job_logs_detects_outdated_actuator():
    """旧版 dbactuator 不认识子命令时，提示更新 dbactuator，不回传整段 usage。"""
    logs = (
        f"Error: Unknown subcommand {mod._ACTUATOR_SUBCOMMAND}\n\n"
        "Usage:\n  dbactuator doris [doris operation] [flags]\n\n"
        f"Unknown subcommand {mod._ACTUATOR_SUBCOMMAND}\n"
    )
    with pytest.raises(DBMMcpBaseException) as exc_info:
        mod._parse_job_logs(logs, _TEST_JOB_INSTANCE_ID, target_ip=_TEST_TARGET_IP)
    message = str(exc_info.value)
    assert "dbactuator" in message
    assert _TEST_TARGET_IP in message
    assert "Usage" not in message


def test_audit_serializer_accepts_max_window():
    """跨度正好等于上限时通过。"""
    serializer = _audit_serializer(_TEST_START, _TEST_START + timedelta(days=MAX_QUERY_WINDOW_DAYS))

    assert serializer.is_valid(), serializer.errors


def test_audit_serializer_rejects_window_over_max():
    """跨度超过上限 1 秒即被拒绝。"""
    serializer = _audit_serializer(_TEST_START, _TEST_START + timedelta(days=MAX_QUERY_WINDOW_DAYS, seconds=1))

    assert not serializer.is_valid()


def test_audit_serializer_defaults_and_limits():
    """未传耗时和条数时使用默认值。"""
    serializer = DorisAuditLogsInputSerializer(
        data={
            "cluster_domain": _TEST_CLUSTER_DOMAIN,
            "start_time": "2026-11-20 00:00:00",
            "end_time": "2026-11-20 01:00:00",
        }
    )

    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["min_query_time_ms"] == DEFAULT_MIN_QUERY_TIME_MS
    assert serializer.validated_data["limit"] == DEFAULT_QUERY_LIMIT


def test_audit_serializer_rejects_query_time_below_minimum():
    """小于 5 秒的慢查询阈值被拒绝。"""
    serializer = DorisAuditLogsInputSerializer(
        data={
            "cluster_domain": _TEST_CLUSTER_DOMAIN,
            "start_time": "2026-11-20 00:00:00",
            "end_time": "2026-11-20 01:00:00",
            "min_query_time_ms": MIN_QUERY_TIME_MS - 1,
        }
    )

    assert not serializer.is_valid()


def test_audit_serializer_rejects_injection_inputs():
    """库名和时间里的 SQL 片段不能通过校验。"""
    bad_db = DorisAuditLogsInputSerializer(
        data={
            "cluster_domain": _TEST_CLUSTER_DOMAIN,
            "start_time": "2026-11-20 00:00:00",
            "end_time": "2026-11-20 01:00:00",
            "db_name": f"{_TEST_DB_NAME}' OR 1=1 --",
        }
    )
    assert not bad_db.is_valid()

    bad_time = DorisAuditLogsInputSerializer(
        data={
            "cluster_domain": _TEST_CLUSTER_DOMAIN,
            "start_time": "2026-11-20 00:00:00' UNION SELECT 1--",
            "end_time": "2026-11-20 01:00:00",
        }
    )
    assert not bad_time.is_valid()


def test_show_create_serializer_rejects_identifier_injection():
    """表名里的反引号和额外 SQL 不能通过校验。"""
    serializer = DorisShowCreateTablesInputSerializer(
        data={
            "cluster_domain": _TEST_CLUSTER_DOMAIN,
            "tables": [{"db_name": _TEST_DB_NAME, "table_name": f"{_TEST_TABLE_NAME}` WHERE 1=1"}],
        }
    )

    assert not serializer.is_valid()


def test_unique_tables_keeps_first_occurrence_order():
    """重复的库表只保留一次，顺序与首次出现一致；只是大小写不同的表名不算重复。"""
    tables = [
        {"db_name": _TEST_DB_NAME, "table_name": _TEST_TABLE_NAME},
        {"db_name": _TEST_DB_NAME, "table_name": _TEST_TABLE_NAME_OTHER},
        {"db_name": _TEST_DB_NAME, "table_name": _TEST_TABLE_NAME},
        {"db_name": _TEST_DB_NAME_OTHER, "table_name": _TEST_TABLE_NAME},
        {"db_name": _TEST_DB_NAME, "table_name": _TEST_TABLE_NAME_UPPER},
    ]

    assert mod._unique_tables(tables) == [
        {"db_name": _TEST_DB_NAME, "table_name": _TEST_TABLE_NAME},
        {"db_name": _TEST_DB_NAME, "table_name": _TEST_TABLE_NAME_OTHER},
        {"db_name": _TEST_DB_NAME_OTHER, "table_name": _TEST_TABLE_NAME},
        {"db_name": _TEST_DB_NAME, "table_name": _TEST_TABLE_NAME_UPPER},
    ]


def test_query_without_running_follower_fails_fast():
    """没有 running 状态的 Follower 时直接报错，不退回其他状态的 Follower，也不读密码、不下发作业。"""
    cluster = mock.Mock()
    query_set = cluster.storageinstance_set.select_related.return_value
    query_set.filter.return_value.first.return_value = None

    with mock.patch.object(mod, "validate_doris_cluster", return_value=cluster), mock.patch.object(
        mod.PayloadHandler, "get_bigdata_password_by_cluster"
    ) as get_password, mock.patch.object(mod, "_execute_actuator_job") as execute_job:
        with pytest.raises(DBMMcpBaseException) as exc_info:
            mod._query_doris_slow_query(_TEST_CLUSTER_DOMAIN, {"sql_type": "audit_logs"})

    assert _TEST_CLUSTER_DOMAIN in str(exc_info.value)
    query_set.filter.assert_called_once_with(
        instance_role=InstanceRole.DORIS_FOLLOWER,
        status=InstanceStatus.RUNNING,
    )
    get_password.assert_not_called()
    execute_job.assert_not_called()
