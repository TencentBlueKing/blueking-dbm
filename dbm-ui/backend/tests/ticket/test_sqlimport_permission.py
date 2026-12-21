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
from unittest.mock import MagicMock, patch

import pytest
from rest_framework.exceptions import ValidationError

from backend.db_services.mysql.sql_import.handlers import SQLHandler
from backend.db_services.mysql.sql_import.mock_data import SQL_SEMANTIC_CHECK_REQUEST_DATA
from backend.db_services.mysql.sql_import.serializers import SQLSemanticCheckSerializer
from backend.db_services.mysql.sql_import.views import SQLImportViewSet
from backend.iam_app.handlers.drf_perm.ticket import CreateTicketOneResourcePermission
from backend.ticket.constants import TicketType


def _fake_view(action):
    return SimpleNamespace(action=action, lookup_url_kwarg=None, lookup_field=None, kwargs={})


class TestSqlImportTicketPermission:
    @pytest.mark.parametrize("ticket_type", [TicketType.MYSQL_IMPORT_SQLFILE, TicketType.TENDBCLUSTER_IMPORT_SQLFILE])
    @patch("backend.db_services.mysql.sql_import.handlers.BambooEngine")
    @patch("backend.db_services.mysql.sql_import.handlers.FlowNode")
    def test_create_ticket_resolves_cluster_ids_from_root_id(self, mock_flow_node, mock_engine, ticket_type):
        mock_flow_node.objects.filter.return_value.first.return_value = SimpleNamespace(node_id="node_1")
        mock_engine.return_value.get_node_input_data.return_value = SimpleNamespace(
            data={"global_data": {"cluster_ids": [101, 102]}}
        )

        permission = CreateTicketOneResourcePermission(ticket_type)
        # 即使请求体伪造了 cluster_ids，建单鉴权也必须以 root_id 的 global_data 为准
        request = SimpleNamespace(data={"details": {"root_id": "root_abc", "cluster_ids": [999]}})

        assert permission.get_instance_ids(request, _fake_view("create")) == [101, 102]
        mock_flow_node.objects.filter.assert_called_once_with(root_id="root_abc")
        mock_engine.assert_called_once_with(root_id="root_abc")

    @patch("backend.db_services.mysql.sql_import.handlers.BambooEngine")
    @patch("backend.db_services.mysql.sql_import.handlers.FlowNode")
    def test_batch_create_merges_cluster_ids_from_each_root_id(self, mock_flow_node, mock_engine):
        mock_flow_node.objects.filter.side_effect = [
            MagicMock(first=MagicMock(return_value=SimpleNamespace(node_id="n1"))),
            MagicMock(first=MagicMock(return_value=SimpleNamespace(node_id="n2"))),
        ]
        mock_engine.return_value.get_node_input_data.side_effect = [
            SimpleNamespace(data={"global_data": {"cluster_ids": [1, 2]}}),
            SimpleNamespace(data={"global_data": {"cluster_ids": [2, 3]}}),
        ]

        permission = CreateTicketOneResourcePermission(TicketType.MYSQL_IMPORT_SQLFILE, batch=True)
        request = SimpleNamespace(data={"tickets": [{"details": {"root_id": "r1"}}, {"details": {"root_id": "r2"}}]})

        assert permission.get_instance_ids(request, _fake_view("batch_create_ticket")) == [1, 2, 3]

    @pytest.mark.parametrize("cluster_type", ["mysql", "tendbcluster"])
    @patch.object(SQLHandler, "get_semantic_global_data")
    def test_semantic_check_uses_validated_cluster_ids(self, get_data, cluster_type):
        data = {
            **SQL_SEMANTIC_CHECK_REQUEST_DATA,
            "cluster_type": cluster_type,
            "ticket_type": f"{cluster_type.upper()}_IMPORT_SQLFILE",
            "ticket_mode": {"mode": "manual"},
            "cluster_ids": ["11", 12],
            "root_id": "ignored",
            "details": {"cluster_ids": [13]},
        }
        request = SimpleNamespace(method="POST", data=data, user=SimpleNamespace(username="tester"))
        view = SQLImportViewSet(request=request, serializer_class=SQLSemanticCheckSerializer)
        view.action = "semantic_check"
        permission = view._get_custom_permissions()[0]
        cluster_ids = permission.get_instance_ids(request, view)
        with patch.object(SQLHandler, "semantic_check", autospec=True, return_value={}) as check:
            view.semantic_check(request, bk_biz_id=1)
        assert cluster_ids == check.call_args.kwargs["cluster_ids"] == [11, 12]
        get_data.assert_not_called()

    def test_semantic_check_requires_clusters(self):
        with pytest.raises(ValidationError):
            SQLSemanticCheckSerializer().fields["cluster_ids"].run_validation([])

    def test_missing_root_id_on_create_raises_validation_error(self):
        permission = CreateTicketOneResourcePermission(TicketType.MYSQL_IMPORT_SQLFILE)
        request = SimpleNamespace(data={"details": {}})

        with pytest.raises(ValidationError):
            permission.get_instance_ids(request, _fake_view("create"))

    @patch("backend.db_services.mysql.sql_import.handlers.FlowNode")
    def test_nonexistent_flow_node_raises_validation_error(self, mock_flow_node):
        mock_flow_node.objects.filter.return_value.first.return_value = None

        assert SQLHandler.get_semantic_global_data("missing_root") == {}

        permission = CreateTicketOneResourcePermission(TicketType.TENDBCLUSTER_IMPORT_SQLFILE)
        request = SimpleNamespace(data={"details": {"root_id": "missing_root"}})

        with pytest.raises(ValidationError):
            permission.get_instance_ids(request, _fake_view("create"))

    @pytest.mark.parametrize(
        "node_input",
        [
            SimpleNamespace(data={}),
            SimpleNamespace(data={"global_data": {}}),
            SimpleNamespace(data={"global_data": {"cluster_ids": []}}),
        ],
    )
    @patch("backend.db_services.mysql.sql_import.handlers.BambooEngine")
    @patch("backend.db_services.mysql.sql_import.handlers.FlowNode")
    def test_missing_global_data_cluster_ids_raises_validation_error(self, mock_flow_node, mock_engine, node_input):
        mock_flow_node.objects.filter.return_value.first.return_value = SimpleNamespace(node_id="n1")
        mock_engine.return_value.get_node_input_data.return_value = node_input

        permission = CreateTicketOneResourcePermission(TicketType.MYSQL_IMPORT_SQLFILE)
        request = SimpleNamespace(data={"details": {"root_id": "root_empty"}})

        with pytest.raises(ValidationError):
            permission.get_instance_ids(request, _fake_view("create"))

    @patch("backend.db_services.mysql.sql_import.handlers.BambooEngine")
    @patch("backend.db_services.mysql.sql_import.handlers.FlowNode")
    def test_bamboo_engine_exception_raises_validation_error(self, mock_flow_node, mock_engine):
        mock_flow_node.objects.filter.return_value.first.return_value = SimpleNamespace(node_id="n1")
        mock_engine.return_value.get_node_input_data.side_effect = KeyError("global_data")

        permission = CreateTicketOneResourcePermission(TicketType.MYSQL_IMPORT_SQLFILE)
        request = SimpleNamespace(data={"details": {"root_id": "root_err"}})

        with pytest.raises(ValidationError):
            permission.get_instance_ids(request, _fake_view("create"))
