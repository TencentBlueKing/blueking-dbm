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

import re

from django.utils.translation import gettext_lazy as _

from backend.flow.utils.mysql.dts.precheck.base import (
    CheckContext,
    CheckLevel,
    CheckResult,
    log_collected_variables,
    register,
)

_BINLOG_VARS = ("log_bin", "binlog_format", "server_id")


def _fixed_row_image(version: str) -> bool:
    # MySQL 5.6.2 才引入 binlog_row_image。仅明确的旧版本可跳过，不能根据参数为空推断版本。
    raw = version.strip().lower().removeprefix("mysql-")
    if "mariadb" in raw:  # MariaDB 兼容前缀 5.5.5 不是实际版本。
        return False
    return bool(re.match(r"^(?:5\.5(?:\.\d+)?|5\.6\.[01])(?:$|[-+_])", raw))


def _is_on(value: str) -> bool:
    return value.strip().lower() in {"on", "1", "true"}


def _check_log_bin(variables: dict[str, str]) -> CheckResult:
    value = variables.get("log_bin", "")
    ok = _is_on(value)
    return CheckResult(
        ok=ok,
        code="binlog.log_bin",
        message=_("源端 log_bin=ON") if ok else _("源端 log_bin 未开启"),
        level=CheckLevel.FAIL,
        details={"side": "source", "log_bin": value},
    )


def _check_binlog_format(variables: dict[str, str]) -> CheckResult:
    value = variables.get("binlog_format", "")
    ok = value.strip().upper() == "ROW"
    return CheckResult(
        ok=ok,
        code="binlog.binlog_format",
        message=_("源端 binlog_format=ROW") if ok else _("源端 binlog_format 不是 ROW"),
        level=CheckLevel.FAIL,
        details={"side": "source", "binlog_format": value},
    )


def _check_binlog_row_image(variables: dict[str, str], source_version: str, *, fixed: bool) -> CheckResult:
    if fixed:
        return CheckResult(
            ok=True,
            code="binlog.binlog_row_image",
            message=_("源端 MySQL {} 的 ROW 日志固定记录完整行，跳过 binlog_row_image 检查").format(source_version),
            details={"side": "source", "version": source_version, "skipped": True},
        )
    value = variables.get("binlog_row_image", "")
    ok = value.strip().upper() == "FULL"
    message = _("源端 binlog_row_image=FULL") if ok else _("源端 binlog_row_image 不是 FULL")
    if not value.strip():
        message = _("源端 MySQL {} 未获取到有效的 binlog_row_image，无法确认是否为 FULL").format(source_version)
    return CheckResult(
        ok=ok,
        code="binlog.binlog_row_image",
        message=message,
        level=CheckLevel.FAIL,
        details={"side": "source", "version": source_version, "binlog_row_image": value},
    )


def _check_server_id(variables: dict[str, str]) -> CheckResult:
    value = variables.get("server_id", "")
    try:
        server_id = int(value)
    except (TypeError, ValueError):
        server_id = 0
    ok = server_id != 0
    return CheckResult(
        ok=ok,
        code="binlog.server_id",
        message=_("源端 server_id ≠ 0") if ok else _("源端 server_id 为 0 或无法解析"),
        level=CheckLevel.FAIL,
        details={"side": "source", "server_id": value},
    )


@register("binlog", _("binlog参数检查"))
def run(ctx: CheckContext) -> list[CheckResult]:
    source_version = ctx.source.mysql_version()
    fixed = _fixed_row_image(source_version)
    names = list(_BINLOG_VARS)
    if not fixed:
        names.append("binlog_row_image")
    variables = ctx.source.global_variables(names)
    log_collected_variables(ctx, _("binlog参数检查采集参数 (MySQL {}):").format(source_version), [(_("源端"), names, variables)])
    return [
        _check_log_bin(variables),
        _check_binlog_format(variables),
        _check_binlog_row_image(variables, source_version, fixed=fixed),
        _check_server_id(variables),
    ]
