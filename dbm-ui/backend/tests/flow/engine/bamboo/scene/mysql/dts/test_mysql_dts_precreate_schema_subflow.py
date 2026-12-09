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
from backend.flow.consts import PrivRole
from backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_precreate_schema_subflow import (
    mysql_dts_precreate_schema_subflow,
)
from backend.flow.plugins.components.collections.mysql.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.utils.mysql.common.random_job_with_ticket_map import get_instance_with_random_job
from backend.flow.utils.mysql.dts.migrate_plan import DtsTaskConfig, DtsTaskSpec
from backend.ticket.constants import TicketType


class MysqlDtsPrecreateSchemaSubflowTest(SimpleTestCase):
    def _mock_cluster(self):
        cluster = MagicMock()
        cluster.id = 88
        cluster.bk_biz_id = 100
        cluster.bk_cloud_id = 0
        cluster.db_module_id = 9
        cluster.cluster_type = ClusterType.TenDBCluster
        cluster.tendbcluster_ctl_primary_address.return_value = "127.0.0.10:26000"
        return cluster

    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_precreate_schema_subflow.GetFileList")
    @patch(
        "backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_precreate_schema_subflow.add_db_actuator_download_act"
    )
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_precreate_schema_subflow.SubBuilder")
    @patch(
        "backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_precreate_schema_subflow.get_spider_version_and_charset"
    )
    @patch("backend.flow.engine.bamboo.scene.mysql.dts.mysql_dts_precreate_schema_subflow.Cluster.objects.get")
    def test_creates_and_drops_temp_account_for_tdbctl_primary(
        self,
        mock_cluster_get,
        mock_charset,
        mock_sub_builder,
        mock_download_act,
        mock_get_file_list,
    ):
        cluster = self._mock_cluster()
        mock_cluster_get.return_value = cluster
        mock_charset.return_value = ("utf8mb4", "Spider-3.7")
        mock_get_file_list.return_value.mysql_import_sqlfile.return_value = ["mysql/dts_schema/100/schema.sql"]
        sub = MagicMock()
        mock_sub_builder.return_value = sub

        task_spec = DtsTaskSpec(
            task_name="task_1",
            sources=[],
            target_cluster_id=cluster.id,
            dts_task_config=DtsTaskConfig(schema_file_path="mysql/dts_schema/100/schema.sql"),
        )
        migrate_plan = SimpleNamespace(bk_cloud_id=0)

        ret = mysql_dts_precreate_schema_subflow(
            root_id="2e701198f39911",
            bk_biz_id=100,
            ticket_id=1234,
            task_spec=task_spec,
            migrate_plan=migrate_plan,
            creator="admin",
        )

        self.assertIs(ret, sub)
        mock_sub_builder.assert_called_once()
        builder_kwargs = mock_sub_builder.call_args.kwargs
        self.assertEqual(builder_kwargs["need_random_pass_cluster_ids"], [cluster.id])
        self.assertEqual(builder_kwargs["data"]["ticket_type"], TicketType.TENDBCLUSTER_IMPORT_SQLFILE.value)

        sub.add_parallel_acts.assert_called_once()
        sub.add_act.assert_called_once()
        self.assertEqual(sub.add_act.call_args.kwargs["act_component_code"], ExecuteDBActuatorScriptComponent.code)
        sub.reduce_random_pass_act.assert_called_once_with()

        # 确认编排顺序：下载文件 -> 执行预建表 -> 立即回收临时账号
        call_names = [call[0] for call in sub.method_calls]
        self.assertEqual(call_names, ["add_parallel_acts", "add_act", "reduce_random_pass_act"])

    def test_ticket_type_targets_only_tdbctl_primary(self):
        cluster = SimpleNamespace(
            cluster_type=ClusterType.TenDBCluster,
            tendbcluster_ctl_primary_address=lambda: "127.0.0.10:26000",
        )
        instances = get_instance_with_random_job(
            cluster=cluster,
            ticket_type=TicketType.TENDBCLUSTER_IMPORT_SQLFILE.value,
        )
        self.assertEqual(len(instances), 1)
        self.assertEqual(instances[0]["instance"], "127.0.0.10:26000")
        self.assertEqual(instances[0]["priv_role"], PrivRole.TDBCTL.value)
