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
from unittest.mock import MagicMock, patch

from backend.db_dirty.constants import MachineEventType, PoolType
from backend.db_services.dbresource.action_info import (
    fill_import_action_info,
    fill_resource_action_info,
    resolve_import_event,
)
from backend.ticket.constants import TicketType


def test_fill_resource_action_info_skips_empty_and_keeps_existing():
    params = {"event": MachineEventType.ImportResource, "operator": "admin"}
    fill_resource_action_info(params, event=MachineEventType.ApplyResource, bill_id=123, operator="other")

    assert params["event"] == MachineEventType.ImportResource
    assert params["operator"] == "admin"
    assert params["bill_id"] == "123"
    assert "bill_type" not in params


def test_resolve_import_event_by_ticket_type():
    assert resolve_import_event({"ticket_type": TicketType.RESOURCE_HCM_REPLENISH}) == MachineEventType.HCMReplenish
    assert resolve_import_event({"ticket_type": TicketType.RECYCLE_OLD_HOST}) == MachineEventType.ReturnOffline
    assert resolve_import_event({"ticket_type": TicketType.RECYCLE_APPLY_HOST}) == MachineEventType.ReturnTerminate
    assert resolve_import_event({"reimport": True}) == MachineEventType.ReturnTerminate
    assert resolve_import_event({}) == MachineEventType.ImportResource
    assert resolve_import_event({"event": "custom_event"}) == "custom_event"


def _mock_dirty_pools(pools):
    qs = MagicMock()
    qs.values_list.return_value = pools
    manager = MagicMock()
    manager.filter.return_value = qs
    return manager


def test_resolve_import_event_from_dirty_pool():
    with patch("backend.db_dirty.models.DirtyMachine.objects", _mock_dirty_pools([PoolType.Fault])):
        assert (
            resolve_import_event({"return_resource": True, "hosts": [{"host_id": 101}]})
            == MachineEventType.ReturnFault
        )
    with patch("backend.db_dirty.models.DirtyMachine.objects", _mock_dirty_pools([PoolType.Recycle])):
        assert (
            resolve_import_event({"return_resource": True, "hosts": [{"bk_host_id": 102}]})
            == MachineEventType.ReturnRecycle
        )


def test_fill_import_action_info_maps_ticket_fields():
    data = {"hosts": [{"host_id": 1}], "ticket_type": TicketType.RESOURCE_IMPORT}
    fill_import_action_info(data, {"uid": 88, "operator": "admin", "task_id": "flow-1"})

    assert data["event"] == MachineEventType.ImportResource
    assert data["bill_id"] == "88"
    assert data["bill_type"] == TicketType.RESOURCE_IMPORT
    assert data["task_id"] == "flow-1"
    assert data["operator"] == "admin"
