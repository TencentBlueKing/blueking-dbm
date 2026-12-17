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

from celery.schedules import crontab
from django.utils import timezone
from django.utils.translation import gettext as _

from backend import env
from backend.core.notify.handlers import CmsiHandler
from backend.db_periodic_task.local_tasks import register_periodic_task
from backend.db_periodic_task.local_tasks.mysql_failover_drill_v1.record import collect_today_summary

logger = logging.getLogger("celery")

# 15:00 把当天总结发到企微。改成 False 则只记日志，不推送。
ALERT_ENABLED = True

_REASON_TEXT = {
    "done": _("完成"),
    "not_started": _("今天还没发起"),
    "running": _("还在执行"),
    "failed": _("执行失败"),
    "hosts_held": _("失败且机器未退回"),
    "attempt_limit": _("已到重试次数，仍未成功"),
    "switch_off": _("DBHA v2 总开关未打开"),
}

_PHASE_TEXT = {
    "resource_apply": _("申请资源"),
    "apply": _("上架"),
    "dbha": _("DBHA切换"),
    "teardown": _("下架"),
    "return_resource": _("退回资源"),
    "done": _("完成"),
    "skip": _("跳过"),
}

_FLOW_RESULT_TEXT = {
    "running": _("执行中"),
    "failed": _("失败"),
    "passed": _("成功"),
    "passed_with_skips": _("成功(有忽略)"),
    "skipped": _("已跳过"),
}

_DBHA_RESULT_TEXT = {
    "unknown": _("未知"),
    "switched": _("已切换"),
    "timeout": _("超时"),
    "query_error": _("查询失败"),
}

_VERSION_TEXT = {
    "v1": "DBHA v1",
    "v2": "DBHA v2",
}

_CLUSTER_TYPE_TEXT = {
    "tendbha": "TenDBHA",
    "tendbcluster": "TenDBCluster",
}

_VERSION_ORDER = ("v1", "v2")
_CLUSTER_TYPE_ORDER = ("tendbha", "tendbcluster")


def _label(mapping, value) -> str:
    text = "{}".format(value or "").strip()
    if not text:
        return "-"
    return mapping.get(text, text)


def _clip(message, limit=80) -> str:
    text = "{}".format(message or "").replace("\n", " ").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "..."


def _order_rank(value, order) -> int:
    try:
        return order.index(value)
    except ValueError:
        return len(order)


def _group_rows(rows):
    """先按 DBHA 版本，再按集群类型。组内保持原顺序。"""
    grouped = {}
    for row in rows:
        key = (row.get("version") or "-", row.get("cluster_type") or "-")
        grouped.setdefault(key, []).append(row)
    return sorted(
        grouped.items(),
        key=lambda item: (
            _order_rank(item[0][0], _VERSION_ORDER),
            _order_rank(item[0][1], _CLUSTER_TYPE_ORDER),
            item[0],
        ),
    )


def _row_line(row) -> str:
    reason = _REASON_TEXT.get(row.get("reason"), row.get("reason") or "")
    detail = reason
    error_message = _clip(row.get("error_message"))
    if error_message:
        detail = "{} {}".format(reason, error_message)
    return "{} {} {} {} {}".format(
        row.get("city") or "",
        _label(_PHASE_TEXT, row.get("phase")),
        _label(_FLOW_RESULT_TEXT, row.get("flow_result")),
        _label(_DBHA_RESULT_TEXT, row.get("dbha_result")),
        detail,
    )


def _summary_line(rows) -> str:
    done = sum(1 for row in rows if row.get("reason") == "done")
    running = sum(1 for row in rows if row.get("reason") == "running")
    not_started = sum(1 for row in rows if row.get("reason") == "not_started")
    switch_off = sum(1 for row in rows if row.get("reason") == "switch_off")
    failed = len(rows) - done - running - not_started - switch_off
    return _("启用 {}，完成 {}，失败 {}，进行中 {}，未发起 {}，开关关闭 {}").format(
        len(rows), done, failed, running, not_started, switch_off
    )


def build_alert_body(rows) -> str:
    """按 DBHA 版本、集群类型分组。每个版本单独统计。"""
    lines = []
    header = _("城市 阶段 流程结果 DBHA 说明")
    current_version = None
    for (version, cluster_type), group in _group_rows(rows):
        if version != current_version:
            if current_version is not None:
                lines.append("")
            lines.append(_VERSION_TEXT.get(version, version))
            same_version = [row for row in rows if (row.get("version") or "-") == version]
            lines.append(_summary_line(same_version))
            current_version = version
        else:
            lines.append("")
        lines.append(_CLUSTER_TYPE_TEXT.get(cluster_type, cluster_type))
        lines.append(header)
        lines.extend(_row_line(row) for row in group)
    return "\n".join(lines)


def _cut_content(content: str):
    parts = content.split("\n")
    chunks = []
    current = ""
    for index, line in enumerate(parts):
        current += line + "\n"
        if len(current) > 1024 or index == len(parts) - 1:
            chunks.append(current)
            current = ""
    return chunks


@register_periodic_task(run_every=crontab(minute=0, hour=15))
def mysql_failover_drill_v1_alert_task():
    """15:00 用当天每个城市、每种集群类型的最新结果发总结。开关关闭时只记日志。"""
    if not ALERT_ENABLED:
        logger.info("failover drill v1 alert is disabled")
        return
    rows = collect_today_summary()
    if env.MYSQL_CHATID == "" or env.WECOM_ROBOT == "":
        logger.error("failover drill v1 alert skipped: MYSQL_CHATID or WECOM_ROBOT is empty")
        return
    day_text = timezone.localdate().isoformat()
    title = _("【DBM】容灾演练当天总结")
    body = build_alert_body(rows) if rows else _("当天没有启用的演练城市")
    chat_ids = env.MYSQL_CHATID.split(",")
    for msg in _cut_content(body):
        content = _("【DBM】容灾演练当天总结 {}\n{}").format(day_text, msg)
        CmsiHandler(title, content, chat_ids).send_wecom_robot()
