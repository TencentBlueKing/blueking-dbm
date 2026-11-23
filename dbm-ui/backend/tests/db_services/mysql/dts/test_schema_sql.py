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

from django.test import SimpleTestCase
from rest_framework.exceptions import ValidationError

from backend.db_services.mysql.dts.schema_sql import build_hetero_schema_sql
from backend.flow.utils.mysql.dts.schema_file import is_dts_schema_file_path
from backend.ticket.constants import TicketType

# 函数内部 import，patch 目标为 flow 模块里的类
_FLOW_CLASS = "backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.MysqlDtsExportSchemaFlow"
_CLUSTER_FILTER = "backend.db_services.mysql.dts.schema_sql.Cluster.objects.filter"


class BuildHeteroSchemaSqlTest(SimpleTestCase):
    def setUp(self):
        self.payload = {
            "cluster_id": 1000293,
            "db_patterns": ["test_db"],
            "ignore_dbs": ["test_db_bak"],
            "table_patterns": ["*"],
            "ignore_tables": ["skip_*"],
        }

    def _own_cluster(self, bk_biz_id=3, cluster_id=1000293):
        return SimpleNamespace(id=cluster_id, bk_biz_id=bk_biz_id)

    @patch(_CLUSTER_FILTER)
    @patch(_FLOW_CLASS)
    def test_starts_export_flow_with_created_by_and_sync_scope(self, flow_cls, mock_filter):
        mock_filter.return_value.first.return_value = self._own_cluster()
        payload = {**self.payload, "created_by": "forged"}
        result = build_hetero_schema_sql(3, payload, created_by="admin")

        self.assertEqual(len(result["root_id"]), 14)
        self.assertEqual(result["file_path"], f"mysql/dts_schema/3/{result['root_id']}_schema.sql")
        self.assertTrue(is_dts_schema_file_path(result["file_path"], 3))
        flow_cls.assert_called_once()
        root_id, flow_data = flow_cls.call_args.args
        self.assertEqual(root_id, result["root_id"])
        self.assertEqual(flow_data["bk_biz_id"], 3)
        self.assertEqual(flow_data["cluster_id"], 1000293)
        self.assertEqual(flow_data["created_by"], "admin")
        self.assertEqual(flow_data["ticket_type"], TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO)
        self.assertEqual(
            flow_data["sync_scope"],
            {
                "db_patterns": ["test_db"],
                "ignore_dbs": ["test_db_bak"],
                "table_patterns": ["*"],
                "ignore_tables": ["skip_*"],
            },
        )
        flow_cls.return_value.run_flow.assert_called_once_with()

    @patch(_CLUSTER_FILTER)
    @patch(_FLOW_CLASS)
    def test_defaults_optional_filters_when_absent(self, flow_cls, mock_filter):
        mock_filter.return_value.first.return_value = self._own_cluster(cluster_id=1)
        payload = {"cluster_id": 1, "db_patterns": ["db"], "table_patterns": ["*"]}
        build_hetero_schema_sql(3, payload, created_by="ops")

        flow_data = flow_cls.call_args.args[1]
        self.assertEqual(flow_data["sync_scope"]["ignore_dbs"], [])
        self.assertEqual(flow_data["sync_scope"]["ignore_tables"], [])
        self.assertEqual(flow_data["created_by"], "ops")
        flow_cls.return_value.run_flow.assert_called_once_with()

    @patch(_CLUSTER_FILTER)
    @patch(_FLOW_CLASS)
    def test_created_by_falls_back_to_empty_string(self, flow_cls, mock_filter):
        mock_filter.return_value.first.return_value = self._own_cluster(cluster_id=1)
        payload = {"cluster_id": 1, "db_patterns": ["db"], "table_patterns": ["*"]}
        build_hetero_schema_sql(3, payload)

        self.assertEqual(flow_cls.call_args.args[1]["created_by"], "")

    @patch(_CLUSTER_FILTER)
    @patch(_FLOW_CLASS)
    def test_rejects_cluster_outside_current_biz(self, flow_cls, mock_filter):
        mock_filter.return_value.first.return_value = self._own_cluster(bk_biz_id=9)
        with self.assertRaises(ValidationError):
            build_hetero_schema_sql(3, self.payload)
        flow_cls.assert_not_called()

    @patch(_CLUSTER_FILTER)
    @patch(_FLOW_CLASS)
    def test_rejects_missing_cluster(self, flow_cls, mock_filter):
        mock_filter.return_value.first.return_value = None
        with self.assertRaises(ValidationError):
            build_hetero_schema_sql(3, self.payload)
        flow_cls.assert_not_called()
