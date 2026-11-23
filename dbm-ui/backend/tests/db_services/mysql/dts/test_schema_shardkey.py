# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
    10|"""
from unittest.mock import patch

from django.test import SimpleTestCase

from backend.exceptions import ApiResultError, ValidationError
from backend.flow.utils.mysql.dts.schema_file import parse_schema_shardkey

_API = "backend.flow.utils.mysql.dts.schema_file.SQLSimulationApi.parse_file_schema_shardkey"


class ParseSchemaShardkeyTest(SimpleTestCase):
    def test_returns_simulation_data(self):
        payload = {
            "db_tables": [
                {
                    "db_name": "dbm20261020",
                    "table_count": 1,
                    "tables": [{"table_name": "orders", "shard_key": "order_id", "line": 14}],
                }
            ],
            "db_count": 1,
            "total_table_count": 1,
        }
        with patch(_API, return_value={"code": 0, "message": "OK", "data": payload}) as api:
            result = parse_schema_shardkey(123, "/mysql/dts_schema/123", "schema.sql")

        self.assertEqual(result, payload)
        api.assert_called_once_with({"path": "mysql/dts_schema/123", "file": "schema.sql"}, raw=True)

    def test_strips_trailing_slash_from_path(self):
        with patch(_API, return_value={"code": 0, "message": "OK", "data": {}}) as api:
            parse_schema_shardkey(123, "/mysql/dts_schema/123/", "schema.sql")
        api.assert_called_once_with({"path": "mysql/dts_schema/123", "file": "schema.sql"}, raw=True)

    def test_raises_simulation_message_when_code_not_zero(self):
        message = "file schema.sql line 18 query_id 4 parse failed: syntax error"
        with patch(_API, return_value={"code": 10001, "message": message, "data": None}):
            with self.assertRaises(ApiResultError) as ctx:
                parse_schema_shardkey(123, "mysql/dts_schema/123", "schema.sql")

        self.assertEqual(ctx.exception.code, 10001)
        self.assertEqual(ctx.exception.message, message)
        self.assertIsNone(ctx.exception.data)

    def test_rejects_path_outside_current_biz(self):
        with patch(_API) as api:
            with self.assertRaises(ValidationError):
                parse_schema_shardkey(123, "mysql/dts_schema/999", "schema.sql")
        api.assert_not_called()
