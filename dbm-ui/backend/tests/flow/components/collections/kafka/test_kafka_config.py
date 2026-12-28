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

from backend.flow.plugins.components.collections.kafka import kafka_config as mod


class FakeData:
    def __init__(self, inputs):
        self.inputs = inputs

    def get_one_of_inputs(self, key):
        return self.inputs.get(key)


class TestKafkaConfigService:
    @patch.object(mod, "DBPrivManagerApi")
    @patch.object(mod, "DBConfigApi")
    def test_does_not_overwrite_transaction_state_log_min_isr(self, mock_dbconfig_api, mock_priv_api):
        mock_dbconfig_api.query_conf_item.return_value = {
            "content": {
                "log.retention.hours": "168",
                "num.partitions": "1",
                "default.replication.factor": "2",
                "offsets.topic.replication.factor": "2",
                "transaction.state.log.replication.factor": "2",
                "transaction.state.log.min.isr": "1",
                "log.retention.bytes": "-1",
            }
        }
        data = FakeData(
            {
                "global_data": {
                    "bk_biz_id": 100,
                    "bk_cloud_id": 0,
                    "db_version": "4.1.0",
                    "domain": "kafka.test.local",
                    "retention_hours": 72,
                    "partition_num": 6,
                    "replication_num": 3,
                    "factor": 3,
                    "retention_bytes": -1,
                    "username": "testuser",
                    "password": "testpass",
                }
            }
        )

        svc = mod.KafkaConfigService()
        svc.log_info = MagicMock()
        assert svc._execute(data, None) is True

        mock_dbconfig_api.upsert_conf_item.assert_called_once()
        payload = mock_dbconfig_api.upsert_conf_item.call_args[0][0]
        written = {item["conf_name"]: item["conf_value"] for item in payload["conf_items"]}

        assert written["default.replication.factor"] == "3"
        assert written["offsets.topic.replication.factor"] == "3"
        assert written["transaction.state.log.replication.factor"] == "3"
        assert "transaction.state.log.min.isr" not in written
        assert mock_priv_api.modify_password.call_count == 2
