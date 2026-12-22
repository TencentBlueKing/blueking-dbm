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
from backend.db_dirty.constants import MachineEventType, PoolType
from backend.ticket.constants import TicketType

# 资源池写接口公共 ActionInfo 字段，全部可选
ACTION_INFO_FIELDS = ("event", "bill_id", "bill_type", "task_id", "operator")


def fill_resource_action_info(params, event="", bill_id="", bill_type="", task_id="", operator=""):
    """把可选 event / ActionInfo 写入资源池请求参数，已有非空值保持不变。"""
    mapping = {
        "event": event,
        "bill_id": "" if bill_id in (None, "") else str(bill_id),
        "bill_type": bill_type,
        "task_id": "" if task_id in (None, "") else str(task_id),
        "operator": operator,
    }
    for key, value in mapping.items():
        if value not in (None, "") and not params.get(key):
            params[key] = value
    return params


def _host_ids_from_import_hosts(hosts):
    host_ids = []
    for host in hosts or []:
        host_id = host.get("host_id") or host.get("bk_host_id")
        if host_id:
            host_ids.append(host_id)
    return host_ids


def resolve_import_event(data):
    """按导入场景解析资源池 event；调用方已传 event 时原样使用。"""
    if data.get("event"):
        return data["event"]

    ticket_type = data.get("ticket_type") or ""
    if ticket_type == TicketType.RESOURCE_HCM_REPLENISH:
        return MachineEventType.HCMReplenish
    if ticket_type == TicketType.RECYCLE_OLD_HOST:
        return MachineEventType.ReturnOffline
    if ticket_type == TicketType.RECYCLE_APPLY_HOST or data.get("reimport"):
        return MachineEventType.ReturnTerminate

    if data.get("return_resource"):
        from backend.db_dirty.models import DirtyMachine

        host_ids = _host_ids_from_import_hosts(data.get("hosts"))
        pools = set(DirtyMachine.objects.filter(bk_host_id__in=host_ids).values_list("pool", flat=True))
        if pools == {PoolType.Fault}:
            return MachineEventType.ReturnFault
        if pools == {PoolType.Recycle}:
            return MachineEventType.ReturnRecycle
        return ""

    return MachineEventType.ImportResource


def fill_import_action_info(data, ticket_data=None):
    """导入 / 重导入请求补齐 event 与 ActionInfo。"""
    ticket_data = ticket_data or {}
    for key in ("ticket_type", "uid", "ticket_id", "created_by", "operator", "task_id"):
        if not data.get(key) and ticket_data.get(key):
            data[key] = ticket_data[key]

    event = resolve_import_event(data)
    fill_resource_action_info(
        data,
        event=event,
        bill_id=data.get("bill_id") or data.get("uid") or data.get("ticket_id") or "",
        bill_type=data.get("bill_type") or data.get("ticket_type") or "",
        task_id=data.get("task_id") or "",
        operator=data.get("operator") or data.get("created_by") or "",
    )
    return data


def build_resource_delete_params(bk_host_ids, event="", bill_id="", bill_type="", task_id="", operator=""):
    """构造资源池删除参数，event 为空时不写进出统计。"""
    params = {"bk_host_ids": bk_host_ids}
    fill_resource_action_info(
        params, event=event, bill_id=bill_id, bill_type=bill_type, task_id=task_id, operator=operator
    )
    return params
