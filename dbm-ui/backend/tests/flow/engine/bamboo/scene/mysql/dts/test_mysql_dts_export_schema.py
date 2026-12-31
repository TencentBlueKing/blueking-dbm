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

from django.test import SimpleTestCase

from backend.db_meta.enums import ClusterType
from backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema import MysqlDtsExportSchemaFlow
from backend.flow.plugins.components.collections.mysql.dts.rewrite_schema import MysqlDtsRewriteSchemaComponent
from backend.flow.plugins.components.collections.mysql.exec_actuator_script import ExecuteDBActuatorScriptComponent


class MysqlDtsExportSchemaFlowTest(SimpleTestCase):
    def _mock_cluster(self):
        return SimpleNamespace(
            id=42,
            bk_biz_id=100,
            bk_cloud_id=0,
            db_module_id=7,
            cluster_type=ClusterType.TenDBHA,
        )

    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.add_db_actuator_download_act")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.Builder")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.get_version_and_charset")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.expand_scope_tables")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.resolve_cluster_master_endpoint")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.Cluster.objects.filter")
    def test_export_and_rewrite_acts_wired_in_order(
        self,
        mock_filter,
        mock_resolve_master,
        mock_expand,
        mock_charset,
        mock_builder,
        mock_download_act,
    ):
        mock_filter.return_value.first.return_value = self._mock_cluster()
        mock_resolve_master.return_value = ("127.0.0.10", 20000)
        mock_expand.return_value = {"app_db": ["orders", "users"], "empty_db": []}
        mock_charset.return_value = ("utf8mb4", "MySQL-5.7")
        pipeline = MagicMock()
        mock_builder.return_value = pipeline

        MysqlDtsExportSchemaFlow(
            root_id="root123",
            data={
                "bk_biz_id": 100,
                "cluster_id": 42,
                "sync_scope": {"db_patterns": ["app_db"], "table_patterns": ["*"]},
                "file_name": "biz_export.sql",
                "created_by": "admin",
            },
        ).run_flow()

        pipeline.add_parallel_acts.assert_called_once()
        self.assertEqual(pipeline.add_act.call_count, 2)

        export_call, rewrite_call = pipeline.add_act.call_args_list
        self.assertEqual(export_call.kwargs["act_component_code"], ExecuteDBActuatorScriptComponent.code)
        self.assertEqual(
            export_call.kwargs["kwargs"]["cluster"],
            {
                "port": 20000,
                "charset": "utf8mb4",
                "dump_dbs": ["app_db", "empty_db"],
                "special_tbls": [{"db_name": "app_db", "tbls": ["orders", "users"]}],
                "backup_file_name": "root123_raw.sql",
                "upload_path": "mysql/dts_schema/100",
            },
        )

        self.assertEqual(rewrite_call.kwargs["act_component_code"], MysqlDtsRewriteSchemaComponent.code)
        self.assertEqual(
            rewrite_call.kwargs["kwargs"],
            {
                "bk_repo_base_path": "mysql/dts_schema/100",
                "sql_file": "root123_raw.sql",
                "upload_path": "mysql/dts_schema/100",
                "upload_file_name": "biz_export.sql",
                "version": "MySQL-5.7",
            },
        )
        pipeline.run_pipeline.assert_called_once_with(is_drop_random_user=True)

    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.add_db_actuator_download_act")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.Builder")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.get_version_and_charset")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.expand_scope_tables")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.resolve_cluster_master_endpoint")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.Cluster.objects.filter")
    def test_default_file_name_uses_root_id(
        self,
        mock_filter,
        mock_resolve_master,
        mock_expand,
        mock_charset,
        mock_builder,
        mock_download_act,
    ):
        mock_filter.return_value.first.return_value = self._mock_cluster()
        mock_resolve_master.return_value = ("127.0.0.10", 20000)
        mock_expand.return_value = {"app_db": ["orders"]}
        mock_charset.return_value = ("utf8mb4", "MySQL-5.7")
        pipeline = MagicMock()
        mock_builder.return_value = pipeline

        MysqlDtsExportSchemaFlow(
            root_id="root999",
            data={
                "bk_biz_id": 100,
                "cluster_id": 42,
                "sync_scope": {"db_patterns": ["app_db"], "table_patterns": ["*"]},
            },
        ).run_flow()

        export_call, rewrite_call = pipeline.add_act.call_args_list
        self.assertEqual(export_call.kwargs["kwargs"]["cluster"]["backup_file_name"], "root999_raw.sql")
        self.assertEqual(rewrite_call.kwargs["kwargs"]["sql_file"], "root999_raw.sql")
        self.assertEqual(rewrite_call.kwargs["kwargs"]["upload_file_name"], "root999_schema.sql")

    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.expand_scope_tables")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.resolve_cluster_master_endpoint")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.Cluster.objects.filter")
    def test_invalid_file_name_raises_value_error(
        self,
        mock_filter,
        mock_resolve_master,
        mock_expand,
    ):
        mock_filter.return_value.first.return_value = self._mock_cluster()
        mock_resolve_master.return_value = ("127.0.0.10", 20000)
        mock_expand.return_value = {"app_db": ["orders"]}

        with self.assertRaises(ValueError):
            MysqlDtsExportSchemaFlow(
                root_id="root123",
                data={
                    "bk_biz_id": 100,
                    "cluster_id": 42,
                    "sync_scope": {"db_patterns": ["app_db"], "table_patterns": ["*"]},
                    "file_name": "../bad.txt",
                },
            ).run_flow()

    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.Builder")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.Cluster.objects.filter")
    def test_rejects_cluster_outside_biz(self, mock_filter, mock_builder):
        cluster = self._mock_cluster()
        cluster.bk_biz_id = 200
        mock_filter.return_value.first.return_value = cluster

        with self.assertRaises(ValueError) as ctx:
            MysqlDtsExportSchemaFlow(
                root_id="root123",
                data={
                    "bk_biz_id": "100",
                    "cluster_id": 42,
                    "sync_scope": {"db_patterns": ["app_db"], "table_patterns": ["*"]},
                },
            ).run_flow()

        self.assertIn("不属于业务", str(ctx.exception))
        mock_builder.assert_not_called()

    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.Cluster.objects.filter")
    def test_rejects_missing_cluster(self, mock_filter):
        mock_filter.return_value.first.return_value = None

        with self.assertRaises(ValueError) as ctx:
            MysqlDtsExportSchemaFlow(
                root_id="root123",
                data={
                    "bk_biz_id": 100,
                    "cluster_id": 42,
                    "sync_scope": {"db_patterns": ["app_db"], "table_patterns": ["*"]},
                },
            ).run_flow()

        self.assertIn("不属于业务", str(ctx.exception))

    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.add_db_actuator_download_act")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.Builder")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.get_version_and_charset")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.expand_scope_tables")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.resolve_cluster_master_endpoint")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.Cluster.objects.filter")
    def test_tendbsingle_source_is_allowed(
        self,
        mock_filter,
        mock_resolve_master,
        mock_expand,
        mock_charset,
        mock_builder,
        mock_download_act,
    ):
        cluster = self._mock_cluster()
        cluster.cluster_type = ClusterType.TenDBSingle
        mock_filter.return_value.first.return_value = cluster
        mock_resolve_master.return_value = ("127.0.0.10", 20000)
        mock_expand.return_value = {"app_db": ["orders"]}
        mock_charset.return_value = ("utf8mb4", "MySQL-5.7")
        mock_builder.return_value = MagicMock()

        MysqlDtsExportSchemaFlow(
            root_id="root-single",
            data={
                "bk_biz_id": 100,
                "cluster_id": 42,
                "sync_scope": {"db_patterns": ["app_db"], "table_patterns": ["*"]},
            },
        ).run_flow()

        mock_builder.return_value.run_pipeline.assert_called_once_with(is_drop_random_user=True)

    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.Cluster.objects.filter")
    def test_rejects_tendbcluster_source(self, mock_filter):
        cluster = self._mock_cluster()
        cluster.cluster_type = ClusterType.TenDBCluster
        mock_filter.return_value.first.return_value = cluster

        with self.assertRaises(ValueError) as ctx:
            MysqlDtsExportSchemaFlow(
                root_id="root123",
                data={
                    "bk_biz_id": 100,
                    "cluster_id": 42,
                    "sync_scope": {"db_patterns": ["app_db"], "table_patterns": ["*"]},
                },
            ).run_flow()

        self.assertIn("TenDBHA/TenDBSingle", str(ctx.exception))

    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.add_db_actuator_download_act")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.Builder")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.get_version_and_charset")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.expand_scope_tables")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.resolve_cluster_master_endpoint")
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_export_schema.Cluster.objects.filter")
    def test_rewrite_prefers_cluster_major_version_over_db_version(
        self,
        mock_filter,
        mock_resolve_master,
        mock_expand,
        mock_charset,
        mock_builder,
        mock_download_act,
    ):
        cluster = self._mock_cluster()
        cluster.major_version = "MySQL-8.0"
        mock_filter.return_value.first.return_value = cluster
        mock_resolve_master.return_value = ("127.0.0.10", 20000)
        mock_expand.return_value = {"app_db": ["t2"]}
        mock_charset.return_value = ("utf8mb4", "MySQL-5.7")
        pipeline = MagicMock()
        mock_builder.return_value = pipeline

        MysqlDtsExportSchemaFlow(
            root_id="root-v8",
            data={
                "bk_biz_id": 100,
                "cluster_id": 42,
                "sync_scope": {"db_patterns": ["app_db"], "table_patterns": ["*"]},
            },
        ).run_flow()

        _, rewrite_call = pipeline.add_act.call_args_list
        self.assertEqual(rewrite_call.kwargs["kwargs"]["version"], "MySQL-8.0")
