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

from django.utils.translation import gettext_lazy as _

from backend.flow.utils.mysql.cluster_variables.diff import normalize_charset_collation
from backend.flow.utils.mysql.dts.precheck.base import (
    CheckContext,
    CheckLevel,
    CheckResult,
    emit_log,
    log_collected_variables,
    register,
)
from backend.flow.utils.mysql.dts.precheck.constants import DTS_PRECHECK_ONE_GB


def _raw(variables: dict[str, str], name: str) -> str:
    value = variables.get(name, "")
    return "" if value is None else str(value).strip()


def _as_int(value: str, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _mode_set(raw: str) -> set[str]:
    return {part.strip().upper() for part in str(raw or "").split(",") if part.strip()}


def _packet_gt_source(source_vars: dict[str, str], target_vars: dict[str, str]) -> CheckResult:
    source_raw = _raw(source_vars, "max_allowed_packet")
    target_raw = _raw(target_vars, "max_allowed_packet")
    source_value = _as_int(source_raw)
    target_value = _as_int(target_raw)
    # 两端都空是合法采集结果，按一致处理；只有一端为空才告警。
    if not source_raw and not target_raw:
        ok = True
    elif not source_raw or not target_raw:
        ok = False
    else:
        ok = target_value >= source_value
    if ok and not source_raw and not target_raw:
        message = _("源端与目标端 max_allowed_packet 均为空")
    elif ok:
        message = _("目标端 max_allowed_packet 不小于源端")
    elif not source_raw or not target_raw:
        message = _("源端或目标端 max_allowed_packet 为空")
    else:
        message = _("目标端 max_allowed_packet 小于源端")
    return CheckResult(
        ok=ok,
        code="warnings.max_allowed_packet_ge_source",
        message=message,
        level=CheckLevel.WARN,
        details={
            "source": source_value if source_raw else "",
            "target": target_value if target_raw else "",
        },
    )


def _packet_gt_one_gb(target_vars: dict[str, str]) -> CheckResult:
    target_value = _as_int(target_vars.get("max_allowed_packet", "0"))
    ok = target_value > DTS_PRECHECK_ONE_GB
    return CheckResult(
        ok=ok,
        code="warnings.max_allowed_packet_gt_1gb",
        message=_("目标端 max_allowed_packet > 1GB") if ok else _("目标端 max_allowed_packet 未大于 1GB"),
        level=CheckLevel.WARN,
        details={"target": target_value, "required_gt": DTS_PRECHECK_ONE_GB},
    )


def _charset_same(source_vars: dict[str, str], target_vars: dict[str, str]) -> CheckResult:
    source_value = _raw(source_vars, "character_set_server")
    target_value = _raw(target_vars, "character_set_server")
    ok = normalize_charset_collation(source_value) == normalize_charset_collation(target_value)
    if ok and not source_value:
        message = _("源端与目标端 character_set_server 均为空")
    elif ok:
        message = _("源端与目标端 character_set_server 一致")
    else:
        message = _("源端与目标端 character_set_server 不一致")
    return CheckResult(
        ok=ok,
        code="warnings.character_set_server",
        message=message,
        level=CheckLevel.WARN,
        details={"source": source_value, "target": target_value},
    )


def _sql_mode_same(source_vars: dict[str, str], target_vars: dict[str, str]) -> CheckResult:
    source_value = _raw(source_vars, "sql_mode")
    target_value = _raw(target_vars, "sql_mode")
    ok = _mode_set(source_value) == _mode_set(target_value)
    if ok and not source_value and not target_value:
        message = _("源端与目标端 sql_mode 均为空")
    elif ok:
        message = _("源端与目标端 sql_mode 一致")
    else:
        message = _("源端与目标端 sql_mode 不一致")
    return CheckResult(
        ok=ok,
        code="warnings.sql_mode",
        message=message,
        level=CheckLevel.WARN,
        details={"source": source_value, "target": target_value},
    )


_RULES = {
    "max_allowed_packet": ("warnings.max_allowed_packet_ge_source", _packet_gt_source),
    "character_set_server": ("warnings.character_set_server", _charset_same),
    "sql_mode": ("warnings.sql_mode", _sql_mode_same),
}


@register("warnings", _("警告项检查"))
def run(ctx: CheckContext) -> list[CheckResult]:
    emit_log(ctx, _("警告项检查子项:\n{}").format("\n".join(f"  - {code}" for code, _rule in _RULES.values())))
    names = list(_RULES)
    source_vars = ctx.source.global_variables(names)
    target_vars = ctx.target.global_variables(names)
    log_collected_variables(
        ctx,
        _("警告项检查采集参数:"),
        [(_("源端"), names, source_vars), (_("目标端"), names, target_vars)],
    )
    results = []
    for name, (code, rule) in _RULES.items():
        if name in source_vars and name in target_vars:
            results.append(rule(source_vars, target_vars))
            continue
        results.append(
            CheckResult(
                ok=False,
                code=code,
                message=_("源端或目标端未返回 {}，无法比较").format(name),
                level=CheckLevel.WARN,
                details={"source": source_vars.get(name), "target": target_vars.get(name)},
            )
        )
    return results
