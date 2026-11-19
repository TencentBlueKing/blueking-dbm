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

from backend.flow.plugins.components.collections.mysql.check_slaves_delay import CheckSlavesDelayService


def _make_drs_ok(rows):
    return [{"error_msg": "", "cmd_results": [{"table_data": rows}]}]


class TestCheckSlavesDelayService(SimpleTestCase):
    def _build_service_and_data(self, slave_addrs, allow_delay_sec=60):
        service = CheckSlavesDelayService()
        service.log_info = MagicMock()
        service.log_error = MagicMock()
        data = MagicMock()
        data.get_one_of_inputs.return_value = {
            "bk_cloud_id": 0,
            "slave_addr_tuples": slave_addrs,
            "allow_delay_sec": allow_delay_sec,
        }
        return service, data

    @patch("backend.flow.plugins.components.collections.mysql.check_slaves_delay.DRSApi")
    def test_heartbeat_aggregate_null_row_returns_false_without_type_error(self, mock_drs):
        """心跳表无匹配行时 SQL 聚合返回单行 None，应友好返回 False 而非抛 int(None) TypeError。"""
        mock_drs.rpc_mysql_replica_compat.return_value = _make_drs_ok(
            [{"Slave_IO_Running": "Yes", "Slave_SQL_Running": "Yes", "Seconds_Behind_Master": 0}]
        )
        mock_drs.rpc.return_value = _make_drs_ok([{"delay_sec": None, "beat_sec": None}])

        service, data = self._build_service_and_data(["1.1.1.1:20000"])
        self.assertFalse(service._execute(data, None))
        service.log_error.assert_called_once()
        self.assertIn("master_slave_heartbeat", service.log_error.call_args[0][0])

    @patch("backend.flow.plugins.components.collections.mysql.check_slaves_delay.DRSApi")
    def test_checks_all_slaves_instead_of_returning_on_first(self, mock_drs):
        """多从库场景下必须逐台校验，不能第一台通过就提前 return True 跳过后续从库。"""
        mock_drs.rpc_mysql_replica_compat.side_effect = [
            _make_drs_ok([{"Slave_IO_Running": "Yes", "Slave_SQL_Running": "Yes", "Seconds_Behind_Master": 0}]),
            _make_drs_ok([{"Slave_IO_Running": "Yes", "Slave_SQL_Running": "No", "Seconds_Behind_Master": None}]),
        ]
        mock_drs.rpc.side_effect = [
            _make_drs_ok([{"delay_sec": 1, "beat_sec": 5}]),
            _make_drs_ok([{"delay_sec": 1, "beat_sec": 5}]),
        ]

        service, data = self._build_service_and_data(["1.1.1.1:20000", "1.1.1.1:20001"], allow_delay_sec=60)
        self.assertFalse(service._execute(data, None))
        self.assertEqual(mock_drs.rpc_mysql_replica_compat.call_count, 2)
        # 第 2 台在 show slave status 已失败，短路跳过无效心跳查询
        self.assertEqual(mock_drs.rpc.call_count, 1)
        self.assertIn("1.1.1.1:20001", service.log_error.call_args[0][0])

    @patch("backend.flow.plugins.components.collections.mysql.check_slaves_delay.DRSApi")
    def test_continues_checking_remaining_slaves_when_first_fails(self, mock_drs):
        """首台从库检查失败时不能短路退出，应继续检查剩余从库并输出全部异常，最后统一返回 False。"""
        mock_drs.rpc_mysql_replica_compat.side_effect = [
            _make_drs_ok([{"Slave_IO_Running": "Yes", "Slave_SQL_Running": "No", "Seconds_Behind_Master": None}]),
            _make_drs_ok([{"Slave_IO_Running": "Yes", "Slave_SQL_Running": "No", "Seconds_Behind_Master": None}]),
        ]

        service, data = self._build_service_and_data(["1.1.1.1:20000", "1.1.1.1:20001"], allow_delay_sec=60)
        self.assertFalse(service._execute(data, None))
        self.assertEqual(mock_drs.rpc_mysql_replica_compat.call_count, 2)
        self.assertEqual(mock_drs.rpc.call_count, 0)
        self.assertEqual(service.log_error.call_count, 2)
        error_msgs = [call.args[0] for call in service.log_error.call_args_list]
        self.assertIn("1.1.1.1:20000", error_msgs[0])
        self.assertIn("1.1.1.1:20001", error_msgs[1])

    @patch("backend.flow.plugins.components.collections.mysql.check_slaves_delay.DRSApi")
    def test_all_slaves_healthy_returns_true(self, mock_drs):
        """所有从库心跳和复制延迟均正常时返回 True。"""
        mock_drs.rpc_mysql_replica_compat.return_value = _make_drs_ok(
            [{"Slave_IO_Running": "Yes", "Slave_SQL_Running": "Yes", "Seconds_Behind_Master": 2}]
        )
        mock_drs.rpc.return_value = _make_drs_ok([{"delay_sec": 2, "beat_sec": 10}])

        service, data = self._build_service_and_data(["1.1.1.1:20000", "1.1.1.1:20001"], allow_delay_sec=60)
        self.assertTrue(service._execute(data, None))
        self.assertEqual(mock_drs.rpc_mysql_replica_compat.call_count, 2)
        service.log_error.assert_not_called()
