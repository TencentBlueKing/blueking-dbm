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
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from backend.iam_app.handlers.drf_perm.ticket import CreateTicketOneResourcePermission
from backend.ticket.builders.common.base import fetch_cluster_ids
from backend.ticket.constants import TicketType
from backend.ticket.views import TicketViewSet

pytestmark = pytest.mark.django_db


def _batch_permissions(tickets):
    view = TicketViewSet()
    view.action = "batch_create_ticket"
    view.request = SimpleNamespace(data={"tickets": tickets})
    return view._get_custom_permissions()


class TestBatchCreateTicketPermission:
    def test_reject_mixed_ticket_types(self):
        tickets = [
            {"ticket_type": TicketType.MYSQL_INSTANCE_CLONE_RULES, "bk_biz_id": 1, "details": {}},
            {"ticket_type": TicketType.MYSQL_HA_DESTROY, "bk_biz_id": 2, "details": {}},
        ]
        with pytest.raises(serializers.ValidationError):
            _batch_permissions(tickets)

    def test_reject_empty_tickets(self):
        with pytest.raises(serializers.ValidationError):
            _batch_permissions([])

    def test_same_ticket_type_uses_batch_permission(self):
        tickets = [
            {"ticket_type": TicketType.MYSQL_HA_DESTROY, "bk_biz_id": 1, "details": {"cluster_ids": [1]}},
            {"ticket_type": TicketType.MYSQL_HA_DESTROY, "bk_biz_id": 2, "details": {"cluster_ids": [2]}},
        ]
        permissions = _batch_permissions(tickets)
        assert len(permissions) == 1
        assert permissions[0].ticket_type == TicketType.MYSQL_HA_DESTROY
        assert permissions[0].batch is True

    def test_batch_cluster_permission_uses_only_ticket_details(self):
        tickets = [
            {"ticket_type": TicketType.MYSQL_HA_DESTROY, "details": {"cluster_ids": [1, 2]}},
            {"ticket_type": TicketType.MYSQL_HA_DESTROY, "details": {"cluster_ids": [2, "3"]}},
        ]
        permission = _batch_permissions(tickets)[0]
        request = SimpleNamespace(data={"tickets": tickets, "details": {"cluster_ids": [99]}})

        assert sorted(permission.get_instance_ids(request, TicketViewSet())) == [1, 2, 3]

    @pytest.mark.parametrize("batch", [True, False])
    def test_normalize_cluster_ids_before_permission(self, batch):
        details = {"cluster_ids": [1, "1", "2", "3.0", 4.0, 5.5, "127.0.0.1"]}
        ticket = {"details": details}
        request = SimpleNamespace(data={"tickets": [ticket]} if batch else ticket)
        permission = CreateTicketOneResourcePermission(TicketType.MYSQL_HA_DESTROY, batch=batch)

        assert fetch_cluster_ids(details) == [1, 2, 3, 4]
        assert permission.get_instance_ids(request, TicketViewSet()) == [1, 2, 3, 4]

    @patch("backend.iam_app.handlers.drf_perm.base.env.BK_IAM_SKIP", False)
    @patch("backend.iam_app.handlers.drf_perm.base.Permission")
    def test_batch_cluster_permission_propagates_iam_denial(self, mock_permission):
        permission = CreateTicketOneResourcePermission(TicketType.MYSQL_HA_DESTROY, batch=True)
        tickets = [{"details": {"infos": [{"cluster_id": 1}]}}, {"details": {"cluster_ids": [2]}}]
        request = SimpleNamespace(
            data={"tickets": tickets, "cluster_id": 99}, user=SimpleNamespace(is_superuser=False)
        )
        permission.resource_meta = SimpleNamespace(batch_create_instances=lambda ids: ids)
        batch_check = mock_permission.return_value.batch_is_allowed
        batch_check.side_effect = PermissionDenied()

        with pytest.raises(PermissionDenied):
            permission.has_permission(request, TicketViewSet())
        assert sorted(batch_check.call_args.kwargs["resources_list"]) == [[1], [2]]
        assert batch_check.call_args.kwargs["is_raise_exception"] is True

    @pytest.mark.parametrize("data", [{"details": {"cluster_ids": [1]}, "cluster_id": 99}, {"cluster_id": 1}])
    def test_single_cluster_permission_supports_ticket_and_sql_simulation(self, data):
        permission = CreateTicketOneResourcePermission(TicketType.MYSQL_HA_DESTROY)
        assert permission.get_instance_ids(SimpleNamespace(data=data), TicketViewSet()) == [1]

    def test_clonepriv_getter_reads_batch_tickets(self):
        permission = CreateTicketOneResourcePermission(TicketType.MYSQL_INSTANCE_CLONE_RULES, batch=True)
        request = SimpleNamespace(data={"tickets": [{"details": {"clone_uid": "not-exist"}}]})
        # 批量结构下逐张读取克隆数据，取不到时拒绝而不是返回空资源放行
        with pytest.raises(PermissionDenied):
            permission.clonepriv_instance_cluster_ids_getter(request, None)
