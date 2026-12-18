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

from backend.dbm_aiagent.mcp_tools.common.impl import redis_keystat_report as mod
from backend.dbm_aiagent.mcp_tools.common.serializers.redis_keystat_report import (
    QueryKeyStatDetailsInputSerializer,
    QueryKeyStatRankInputSerializer,
    QueryKeyStatRecordsInputSerializer,
)


class TestRedisKeyStatReportImpl:
    @patch.object(mod, "ReportRecord")
    def test_query_keystat_records(self, mock_model):
        qs = MagicMock()
        mock_model.objects.all.return_value = qs
        qs.filter.return_value = qs
        qs.order_by.return_value = qs
        qs.count.return_value = 1
        qs.values.return_value = [{"record_id": 10, "ticket_id": 99, "status": "FINISHED"}]

        result = mod.query_keystat_records(
            bk_biz_id=3,
            cluster_id=101,
            immute_domain="cache.test.db",
            ticket_id=99,
            status="FINISHED",
            offset=0,
            limit=20,
        )

        assert result["total"] == 1
        assert result["items"] == [{"record_id": 10, "ticket_id": 99, "status": "FINISHED"}]
        qs.order_by.assert_called_once_with("-create_at", "-record_id")

    @patch.object(mod, "ReportItem")
    def test_query_keystat_details(self, mock_model):
        qs = MagicMock()
        mock_model.objects.filter.return_value = qs
        qs.filter.return_value = qs
        qs.order_by.return_value = qs
        qs.count.return_value = 2
        qs.values.return_value = [
            {"id": 1, "record_id": 10, "key_type": "string", "mem_used_bytes": 2048},
            {"id": 2, "record_id": 10, "key_type": "string", "mem_used_bytes": 1024},
        ]

        result = mod.query_keystat_details(record_id=10, key_type="string", key_class="user:*", offset=0, limit=10)

        assert result["total"] == 2
        assert len(result["items"]) == 2
        mock_model.objects.filter.assert_called_once_with(record_id=10)
        qs.order_by.assert_called_once_with("-mem_used_bytes", "id")

    @patch.object(mod, "RankItem")
    def test_query_keystat_rank(self, mock_model):
        qs = MagicMock()
        mock_model.objects.filter.return_value = qs
        qs.filter.return_value = qs
        qs.order_by.return_value = qs
        qs.count.return_value = 1
        qs.values.return_value = [{"id": 5, "record_id": 10, "key_name": "big:key", "memory_size": 999999}]

        result = mod.query_keystat_rank(record_id=10, key_type="hash", offset=0, limit=10)

        assert result["total"] == 1
        assert result["items"][0]["key_name"] == "big:key"
        mock_model.objects.filter.assert_called_once_with(record_id=10)
        qs.order_by.assert_called_once_with("-memory_size", "id")


class TestRedisKeyStatReportSerializers:
    def test_records_serializer_validates_time_and_offset(self):
        ok = QueryKeyStatRecordsInputSerializer(data={"bk_biz_id": 3, "offset": 0, "limit": 50})
        assert ok.is_valid(), ok.errors

        bad_offset = QueryKeyStatRecordsInputSerializer(data={"offset": 10001})
        assert not bad_offset.is_valid()

        bad_time = QueryKeyStatRecordsInputSerializer(
            data={"start_time": "2026-12-18T12:00:00Z", "end_time": "2026-12-18T11:00:00Z"}
        )
        assert not bad_time.is_valid()

    def test_details_and_rank_serializers_require_record_id(self):
        assert not QueryKeyStatDetailsInputSerializer(data={}).is_valid()
        assert QueryKeyStatDetailsInputSerializer(data={"record_id": 10, "limit": 100}).is_valid()
        assert not QueryKeyStatRankInputSerializer(data={}).is_valid()
        assert QueryKeyStatRankInputSerializer(data={"record_id": 10, "limit": 100}).is_valid()
