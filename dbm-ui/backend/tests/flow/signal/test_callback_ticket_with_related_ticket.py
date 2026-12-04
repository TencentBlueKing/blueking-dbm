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
from unittest.mock import patch

import pytest

from backend.configuration.constants import DBType
from backend.flow.consts import StateType
from backend.flow.models import FlowTree
from backend.flow.signal.handlers import callback_ticket
from backend.tests.mock_data import constant
from backend.ticket.constants import FlowType, TicketFlowStatus, TicketStatus, TicketType
from backend.ticket.models import Flow, Ticket

pytestmark = pytest.mark.django_db

ROOT_ID = "related_ticket_root_id_001"


def _create_ticket(ticket_type, status):
    return Ticket.objects.create(
        bk_biz_id=constant.BK_BIZ_ID,
        ticket_type=ticket_type,
        status=status,
        creator="admin",
        updater="admin",
        remark="",
        details={},
        group=DBType.Redis.value,
    )


@patch("backend.ticket.flow_manager.manager.add_ticket_audit_event")
@patch("backend.ticket.flow_manager.manager.notify")
def test_inner_flow_finished_after_related_ticket_added(mock_notify, mock_audit):
    """内置流程运行中关联子单据(done=True)，主流程结束后单据仍能流转为已完成并发送通知"""
    parent = _create_ticket(TicketType.REDIS_BACKUP, TicketStatus.RUNNING)
    inner_flow = Flow.objects.create(
        ticket=parent,
        flow_type=FlowType.INNER_FLOW,
        flow_obj_id=ROOT_ID,
        status=TicketFlowStatus.RUNNING,
        details={
            "callback_info": {
                "post_callback_module": "backend.ticket.builders",
                "post_callback_class": "CallBackBuilderMixin",
            }
        },
    )
    FlowTree.objects.create(
        bk_biz_id=constant.BK_BIZ_ID,
        uid=str(parent.id),
        ticket_type=parent.ticket_type,
        root_id=ROOT_ID,
        status=StateType.RUNNING,
    )
    child = _create_ticket(TicketType.REDIS_BACKUP_AUTO, TicketStatus.TODO)

    # 流程最后一个节点自动提单并关联到父单据
    parent.add_related_ticket(child, done=True)
    # 流程树结束，触发单据回调
    FlowTree.objects.filter(root_id=ROOT_ID).update(status=StateType.FINISHED)
    callback_ticket(parent.id, ROOT_ID)

    parent.refresh_from_db()
    inner_flow.refresh_from_db()
    delivery_flow = Flow.objects.get(ticket=parent, flow_type=FlowType.DELIVERY)
    assert inner_flow.status == TicketFlowStatus.SUCCEEDED
    assert delivery_flow.status == TicketFlowStatus.SUCCEEDED
    assert parent.status == TicketStatus.SUCCEEDED
    mock_notify.send_msg.apply_async.assert_called_once_with(args=(parent.id,))
