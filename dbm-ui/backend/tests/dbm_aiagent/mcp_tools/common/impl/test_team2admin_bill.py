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

import pytest

from backend.dbm_aiagent.mcp_tools.common.impl import team2admin_bill as mod
from backend.dbm_aiagent.mcp_tools.exceptions import DBMMcpTicketTypeNotAllowedException
from backend.ticket.constants import TicketType


class TestAssertTicketTypeAllowed:
    def test_whitelist_ok(self):
        mod.assert_ticket_type_allowed(TicketType.REDIS_CLUSTER_APPLY.value)
        mod.assert_ticket_type_allowed(TicketType.REDIS_SCALE_UPDOWN.value)
        mod.assert_ticket_type_allowed(TicketType.REDIS_KEYSTAT.value)

    def test_non_whitelist_raises(self):
        with pytest.raises(DBMMcpTicketTypeNotAllowedException):
            mod.assert_ticket_type_allowed(TicketType.REDIS_BACKUP.value)


class TestSubmitBill:
    @patch.object(mod, "TicketContext")
    @patch.object(mod, "BuilderFactory")
    @patch.object(mod, "Ticket")
    def test_submit_validates_and_passes_validated_details(self, mock_ticket, mock_factory, mock_ctx):
        from rest_framework import serializers

        class DummyDetailSerializer(serializers.Serializer):
            cluster_name = serializers.CharField()
            cluster_type = serializers.CharField()

        mock_factory.get_serializer.return_value = DummyDetailSerializer()
        tk = MagicMock()
        tk.pk = 42
        tk.url = "http://example/ticket/42"
        mock_ticket.create_ticket.return_value = tk

        details = {"cluster_name": "demo", "cluster_type": "TendisTwemproxyRedisInstance"}
        result = mod.submit_bill(
            ticket_type=TicketType.REDIS_CLUSTER_APPLY.value,
            bk_biz_id=3,
            creator="admin",
            details=details,
            remark="from team2admin",
        )

        assert result == {"bill_id": 42, "bill_url": "http://example/ticket/42"}
        mock_ticket.create_ticket.assert_called_once_with(
            ticket_type=TicketType.REDIS_CLUSTER_APPLY.value,
            creator="admin",
            bk_biz_id=3,
            remark="from team2admin",
            details=details,
            helpers=[],
        )

    @patch.object(mod, "TicketContext")
    @patch.object(mod, "BuilderFactory")
    @patch.object(mod, "Ticket")
    def test_submit_rejects_malformed_details(self, mock_ticket, mock_factory, mock_ctx):
        from rest_framework import serializers

        class DummyDetailSerializer(serializers.Serializer):
            cluster_name = serializers.CharField()

        mock_factory.get_serializer.return_value = DummyDetailSerializer()
        with pytest.raises(serializers.ValidationError):
            mod.submit_bill(
                ticket_type=TicketType.REDIS_CLUSTER_APPLY.value,
                bk_biz_id=3,
                creator="admin",
                details={},
            )
        mock_ticket.create_ticket.assert_not_called()

    @patch.object(mod, "Ticket")
    def test_submit_rejects_non_whitelist(self, mock_ticket):
        with pytest.raises(DBMMcpTicketTypeNotAllowedException):
            mod.submit_bill(
                ticket_type=TicketType.MYSQL_HA_APPLY.value,
                bk_biz_id=3,
                creator="admin",
                details={},
            )
        mock_ticket.create_ticket.assert_not_called()

    def test_team2admin_mcp_registered_in_apigw_config(self):
        from backend.dbm_aiagent.config import BK_APIGW_STAGE_MCP_SERVERS

        names = [s["name"] for s in BK_APIGW_STAGE_MCP_SERVERS]
        assert "team2admin-mcp" in names


class TestDescribeBillSchema:
    @patch.object(mod, "BuilderFactory")
    def test_describe_whitelist(self, mock_factory):
        from rest_framework import serializers

        class DummyDetailSerializer(serializers.Serializer):
            cluster_name = serializers.CharField(help_text="cluster name")
            shard_num = serializers.IntegerField(required=False, default=3)

        mock_factory.get_serializer.return_value = DummyDetailSerializer()
        result = mod.describe_bill_schema(TicketType.REDIS_SCALE_UPDOWN.value)

        assert result["ticket_type"] == TicketType.REDIS_SCALE_UPDOWN.value
        names = [f["name"] for f in result["details_fields"]]
        assert "cluster_name" in names
        assert "shard_num" in names

    def test_describe_rejects_non_whitelist(self):
        with pytest.raises(DBMMcpTicketTypeNotAllowedException):
            mod.describe_bill_schema(TicketType.REDIS_KEYS_DELETE.value)
