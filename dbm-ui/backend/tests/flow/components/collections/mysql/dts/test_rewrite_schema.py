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

from django.test import SimpleTestCase
from pipeline.component_framework.library import ComponentLibrary

from backend.flow.plugins.components.collections.mysql.dts.rewrite_schema import (
    MysqlDtsRewriteSchemaComponent,
    MysqlDtsRewriteSchemaService,
)


class MysqlDtsRewriteSchemaServiceTest(SimpleTestCase):
    def _make_service(self):
        service = MysqlDtsRewriteSchemaService()
        service.log_info = MagicMock()
        service.log_warning = MagicMock()
        service.log_error = MagicMock()
        return service

    def _make_data(self, kwargs: dict):
        data = MagicMock()
        data.get_one_of_inputs.side_effect = lambda key: kwargs if key == "kwargs" else None
        data.outputs = MagicMock()
        return data

    @patch("backend.flow.plugins.components.collections.mysql.dts.rewrite_schema.SQLSimulationApi.rewrite_sql_file")
    def test_rewrite_success_with_missing_shard_key_warning(self, mock_rewrite):
        mock_rewrite.return_value = {
            "code": 0,
            "message": "",
            "data": {
                "source_file": "root1_schema_raw.sql",
                "rewritten_file": "root1_schema.sql",
                "create_table_count": 2,
                "tables": [
                    {"table_name": "t_with_pk", "line": 10, "shard_key": "id", "changed": True},
                    {"table_name": "t_no_key", "line": 25, "shard_key": None, "changed": False},
                ],
                "syntax": {"passed": True, "parsed_statement_count": 4, "failures": []},
                "upload": {
                    "status": "success",
                    "full_path": "mysql/dts_schema/100/root1_schema.sql",
                    "sha256": "abc",
                    "size": 256,
                },
            },
        }
        service = self._make_service()
        data = self._make_data(
            {
                "bk_repo_base_path": "mysql/dts_schema/100",
                "sql_file": "root1_schema_raw.sql",
                "upload_path": "mysql/dts_schema/100",
                "upload_file_name": "root1_schema.sql",
            }
        )

        ok = service._execute(data, parent_data=None)

        self.assertTrue(ok)
        mock_rewrite.assert_called_once_with(
            {
                "bk_repo_base_path": "mysql/dts_schema/100",
                "sql_file": "root1_schema_raw.sql",
                "upload_path": "mysql/dts_schema/100",
                "upload_file_name": "root1_schema.sql",
            },
            raw=True,
        )
        service.log_info.assert_called_once()
        service.log_warning.assert_called_once()
        self.assertIn("t_no_key", service.log_warning.call_args[0][0])
        service.log_error.assert_not_called()

    @patch("backend.flow.plugins.components.collections.mysql.dts.rewrite_schema.SQLSimulationApi.rewrite_sql_file")
    def test_rewrite_skipped_upload_is_accepted_for_idempotent_retry(self, mock_rewrite):
        mock_rewrite.return_value = {
            "code": 0,
            "message": "",
            "data": {
                "source_file": "s_raw.sql",
                "rewritten_file": "s.sql",
                "create_table_count": 1,
                "tables": [{"table_name": "t1", "line": 1, "shard_key": "id", "changed": True}],
                "syntax": {"passed": True, "parsed_statement_count": 1, "failures": []},
                "upload": {
                    "status": "skipped",
                    "full_path": "mysql/dts_schema/100/s.sql",
                    "message": "target already exists with identical sha256",
                },
            },
        }
        service = self._make_service()
        data = self._make_data(
            {
                "bk_repo_base_path": "mysql/dts_schema/100",
                "sql_file": "s_raw.sql",
                "upload_file_name": "s.sql",
            }
        )

        ok = service._execute(data, parent_data=None)

        self.assertTrue(ok)
        service.log_warning.assert_not_called()
        service.log_error.assert_not_called()

    @patch("backend.flow.plugins.components.collections.mysql.dts.rewrite_schema.SQLSimulationApi.rewrite_sql_file")
    def test_rewrite_syntax_failure_logs_details_and_returns_false(self, mock_rewrite):
        mock_rewrite.return_value = {
            "code": 1,
            "message": "rewrite sql syntax check failed",
            "data": {
                "syntax": {
                    "passed": False,
                    "parsed_statement_count": 1,
                    "failures": [
                        {
                            "line": 12,
                            "error_code": 1064,
                            "error_msg": "You have an error in your SQL syntax",
                            "sql_text": "CREATE TABLE broken (",
                        }
                    ],
                },
                "upload": {"status": "failed", "message": "syntax check failed, not uploaded"},
            },
        }
        service = self._make_service()
        data = self._make_data({"bk_repo_base_path": "mysql/dts_schema/100", "sql_file": "s_raw.sql"})

        ok = service._execute(data, parent_data=None)

        self.assertFalse(ok)
        self.assertGreaterEqual(service.log_error.call_count, 2)
        logged = "\n".join(call.args[0] for call in service.log_error.call_args_list)
        self.assertIn("1064", logged)
        self.assertIn("CREATE TABLE broken (", logged)

    @patch("backend.flow.plugins.components.collections.mysql.dts.rewrite_schema.SQLSimulationApi.rewrite_sql_file")
    def test_rewrite_unknown_upload_status_returns_false(self, mock_rewrite):
        mock_rewrite.return_value = {
            "code": 0,
            "message": "",
            "data": {
                "syntax": {"passed": True, "parsed_statement_count": 1, "failures": []},
                "upload": {"status": "unknown", "message": "post-upload sha256 verification inconclusive"},
            },
        }
        service = self._make_service()
        data = self._make_data({"bk_repo_base_path": "mysql/dts_schema/100", "sql_file": "s_raw.sql"})

        ok = service._execute(data, parent_data=None)

        self.assertFalse(ok)
        service.log_error.assert_called_once()

    @patch("backend.flow.plugins.components.collections.mysql.dts.rewrite_schema.SQLSimulationApi.rewrite_sql_file")
    def test_rewrite_api_exception_returns_false(self, mock_rewrite):
        mock_rewrite.side_effect = RuntimeError("simulation unreachable")
        service = self._make_service()
        data = self._make_data({"bk_repo_base_path": "mysql/dts_schema/100", "sql_file": "s_raw.sql"})

        ok = service._execute(data, parent_data=None)

        self.assertFalse(ok)
        service.log_error.assert_called_once()

    def test_missing_required_params_returns_false(self):
        service = self._make_service()
        data = self._make_data({"bk_repo_base_path": "mysql/dts_schema/100"})

        ok = service._execute(data, parent_data=None)

        self.assertFalse(ok)
        service.log_error.assert_called_once()

    def test_component_registered_in_library(self):
        comp_cls = ComponentLibrary.get_component_class("mysql_dts_rewrite_schema")
        self.assertIs(comp_cls, MysqlDtsRewriteSchemaComponent)

    @patch("backend.flow.plugins.components.collections.mysql.dts.rewrite_schema.SQLSimulationApi.rewrite_sql_file")
    def test_rewrite_forwards_version_when_provided(self, mock_rewrite):
        mock_rewrite.return_value = {
            "code": 0,
            "message": "",
            "data": {
                "source_file": "s_raw.sql",
                "rewritten_file": "s.sql",
                "create_table_count": 1,
                "tables": [{"table_name": "t2", "line": 30, "shard_key": "id", "changed": True}],
                "syntax": {"passed": True, "parsed_statement_count": 1, "failures": []},
                "upload": {"status": "success", "full_path": "mysql/dts_schema/100/s.sql"},
            },
        }
        service = self._make_service()
        data = self._make_data(
            {
                "bk_repo_base_path": "mysql/dts_schema/100",
                "sql_file": "s_raw.sql",
                "upload_path": "mysql/dts_schema/100",
                "upload_file_name": "s.sql",
                "version": " MySQL-8.0 ",
            }
        )

        ok = service._execute(data, parent_data=None)

        self.assertTrue(ok)
        mock_rewrite.assert_called_once_with(
            {
                "bk_repo_base_path": "mysql/dts_schema/100",
                "sql_file": "s_raw.sql",
                "upload_path": "mysql/dts_schema/100",
                "upload_file_name": "s.sql",
                "version": "MySQL-8.0",
            },
            raw=True,
        )
