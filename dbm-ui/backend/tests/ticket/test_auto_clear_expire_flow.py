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

import pytest
from django.db import connection

from backend.tests.mock_data.ticket.ticket_flow import FLOW_DATA, TICKET_CONFIG_DATA, TICKET_DATA, TODO_DATA
from backend.ticket.constants import TicketStatus
from backend.ticket.models import Flow, Ticket, TicketFlowsConfig, Todo
from backend.ticket.tasks.ticket_tasks import TicketTask

logger = logging.getLogger("test")
pytestmark = pytest.mark.django_db


@pytest.fixture(scope="module")
def query_fixture(django_db_blocker):
    with django_db_blocker.unblock():
        ticket = Ticket.objects.create(**TICKET_DATA)
        FLOW_DATA[0]["ticket"] = ticket
        FLOW_DATA[1]["ticket"] = ticket
        FLOW_DATA[2]["ticket"] = ticket
        FLOW_DATA[3]["ticket"] = ticket
        flows = Flow.objects.bulk_create([Flow(**data) for data in FLOW_DATA])
        TODO_DATA[0]["ticket"] = ticket
        TODO_DATA[0]["flow"] = flows[0]
        TODO_DATA[1]["ticket"] = ticket
        TODO_DATA[1]["flow"] = flows[1]
        Todo.objects.bulk_create([Todo(**data) for data in TODO_DATA])
        # 超时以等待环节待办的 create_at 计时，将待确认待办创建时间置为过期
        with connection.cursor() as cursor:
            cursor.execute("UPDATE ticket_todo SET create_at = %s WHERE id = %s", ["2025-06-28 10:05:48", 522])

        # 同一单据存在多条候选待办时，以最新创建的一条为当前等待环节，不应超时
        multi_ticket = Ticket.objects.create(**{**TICKET_DATA, "id": 586})
        multi_flow = Flow.objects.bulk_create(
            [
                Flow(
                    id=848,
                    ticket=multi_ticket,
                    flow_type="PAUSE",
                    flow_obj_id="pause_multi",
                    details={},
                    status="RUNNING",
                    context={"ack": True},
                )
            ]
        )[0]
        old_todo = Todo.objects.create(ticket=multi_ticket, flow=multi_flow, name="old", type="APPROVE", status="TODO")
        Todo.objects.create(ticket=multi_ticket, flow=multi_flow, name="new", type="APPROVE", status="TODO")
        with connection.cursor() as cursor:
            cursor.execute("UPDATE ticket_todo SET create_at = %s WHERE id = %s", ["2025-06-28 10:05:48", old_todo.id])

        # 已失败的任务流程即使没有 INNER_FAILED 待办，也应按失败 Flow 的 update_at 计时终止
        failed_ticket = Ticket.objects.create(**{**TICKET_DATA, "id": 587})
        failed_flow = Flow.objects.bulk_create(
            [
                Flow(
                    id=849,
                    ticket=failed_ticket,
                    flow_type="INNER_FLOW",
                    details={},
                    status="FAILED",
                    context={},
                )
            ]
        )[0]
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE ticket_flow SET update_at = %s WHERE id = %s", ["2025-06-28 10:05:48", failed_flow.id]
            )

        # 非运行中 PAUSE 流程上的残留旧待办不参与计时，应取运行中流程对应当前待办
        stale_ticket = Ticket.objects.create(**{**TICKET_DATA, "id": 588})
        stale_flow, current_flow = Flow.objects.bulk_create(
            [
                Flow(
                    id=850,
                    ticket=stale_ticket,
                    flow_type="PAUSE",
                    flow_obj_id="pause_stale",
                    details={},
                    status="SUCCEEDED",
                    context={"ack": True},
                ),
                Flow(
                    id=851,
                    ticket=stale_ticket,
                    flow_type="PAUSE",
                    flow_obj_id="pause_current",
                    details={},
                    status="RUNNING",
                    context={"ack": True},
                ),
            ]
        )
        Todo.objects.create(ticket=stale_ticket, flow=stale_flow, name="stale", type="APPROVE", status="TODO")
        current_todo = Todo.objects.create(
            ticket=stale_ticket, flow=current_flow, name="current", type="APPROVE", status="TODO"
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE ticket_todo SET create_at = %s WHERE id = %s", ["2025-06-28 10:05:48", current_todo.id]
            )

        # Todo 驱动类型(待继续)单次聚合取最新 create_at
        flow_todo_ticket = Ticket.objects.create(**{**TICKET_DATA, "id": 589})
        flow_todo_flow = Flow.objects.bulk_create(
            [
                Flow(
                    id=852,
                    ticket=flow_todo_ticket,
                    flow_type="INNER_FLOW",
                    details={},
                    status="FAILED",
                    context={},
                )
            ]
        )[0]
        flow_todo = Todo.objects.create(
            ticket=flow_todo_ticket, flow=flow_todo_flow, name="flow_todo", type="INNER_APPROVE", status="TODO"
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE ticket_todo SET create_at = %s WHERE id = %s", ["2025-06-28 10:05:48", flow_todo.id]
            )

        tk_config = TicketFlowsConfig.objects.get(ticket_type=TICKET_DATA["ticket_type"])
        tk_config.configs = TICKET_CONFIG_DATA
        tk_config.save()
        yield
        Todo.objects.all().delete()
        Flow.objects.all().delete()
        Ticket.objects.all().delete()


class TestAutoClearExpireFlow(object):
    def test_auto_clear_expire_flow(self, query_fixture, db):
        TicketTask.auto_clear_expire_flow()
        revoke_ticket = Ticket.objects.get(id=TICKET_DATA["id"])
        assert revoke_ticket.status == TicketStatus.TERMINATED
        multi_ticket = Ticket.objects.get(id=586)
        assert multi_ticket.status == TicketStatus.TODO
        failed_ticket = Ticket.objects.get(id=587)
        assert failed_ticket.status == TicketStatus.TERMINATED
        stale_ticket = Ticket.objects.get(id=588)
        assert stale_ticket.status == TicketStatus.TERMINATED
        flow_todo_ticket = Ticket.objects.get(id=589)
        assert flow_todo_ticket.status == TicketStatus.TERMINATED
