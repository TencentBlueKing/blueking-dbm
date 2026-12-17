# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and limitations under the License.
"""
from datetime import datetime, timedelta, timezone

# 仍在资源池内的四类状态。预选、预占用、已使用不计入主机总数。
INVENTORY_STATUSES = ("Unused", "UsedByOther", "FaultHazard", "Dissolved")
UNUSED_STATUS = "Unused"
PUBLIC_RESOURCE_TYPE = "PUBLIC"
IDLE_DAY_BUCKETS = (30, 60, 90, 180)
GROUP_FIELD = {
    "resource_type": "rs_type",
    "city": "city",
    "sub_zone": "sub_zone",
    "device_class": "device_class",
}


def aggregate_inventory(hosts, group_by, stat_time):
    """按列表字段分组，统计主机总数、可申领和四档闲置。"""
    stat_time = _as_utc(stat_time)
    buckets = {}
    for host in hosts or []:
        group_value = _group_value(host, group_by)
        bucket = buckets.get(group_value)
        if bucket is None:
            bucket = _empty_counts()
            bucket["group_value"] = group_value
            buckets[group_value] = bucket
        _accumulate(bucket, host, stat_time)

    groups = [_with_ratio(bucket) for bucket in buckets.values() if bucket["total"]]
    groups.sort(key=lambda item: (-item["idle_gt_30"], -item["unused"], item["group_value"]))
    return {
        "stat_time": stat_time.isoformat(),
        "group_by": group_by,
        "groups": groups,
    }


def summarize_inventory(hosts, stat_time):
    """把一批主机收成概览的一行计数。"""
    stat_time = _as_utc(stat_time)
    summary = _empty_counts()
    for host in hosts or []:
        _accumulate(summary, host, stat_time)
    _with_ratio(summary)
    summary["stat_time"] = stat_time.isoformat()
    return summary


def _as_utc(stat_time):
    if stat_time.tzinfo is None:
        return stat_time.replace(tzinfo=timezone.utc)
    return stat_time.astimezone(timezone.utc)


def _empty_counts():
    bucket = {"total": 0, "unused": 0}
    for days in IDLE_DAY_BUCKETS:
        bucket[f"idle_gt_{days}"] = 0
    return bucket


def _accumulate(bucket, host, stat_time):
    if host.get("status") not in INVENTORY_STATUSES:
        return
    bucket["total"] += 1
    if host.get("status") != UNUSED_STATUS:
        return
    bucket["unused"] += 1
    create_time = _parse_create_time(host.get("create_time"))
    if create_time is None:
        return
    idle_for = stat_time - create_time
    for days in IDLE_DAY_BUCKETS:
        if idle_for > timedelta(days=days):
            bucket[f"idle_gt_{days}"] += 1


def _with_ratio(bucket):
    unused = bucket["unused"]
    for days in IDLE_DAY_BUCKETS:
        count = bucket[f"idle_gt_{days}"]
        bucket[f"idle_gt_{days}_ratio"] = None if unused == 0 else round(count * 100 / unused, 1)
    return bucket


def _group_value(host, group_by):
    value = str(host.get(GROUP_FIELD[group_by]) or "").strip()
    if group_by == "resource_type" and value in ("", PUBLIC_RESOURCE_TYPE):
        return PUBLIC_RESOURCE_TYPE
    return value


def _parse_create_time(value):
    if isinstance(value, datetime):
        parsed = value
    elif not value:
        return None
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    if parsed.year <= 1970:
        return None
    return parsed.astimezone(timezone.utc)
