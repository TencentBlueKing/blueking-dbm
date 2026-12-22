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

from unittest.mock import Mock, patch

import pytest
from rest_framework.exceptions import ValidationError

from backend.db_services.dbpermission.db_authorize.serializers import PreCheckAuthorizeRulesSerializer
from backend.tests.mock_data.db_services.mysql.permission.authorize import AUTHORIZE_DATA
from backend.ticket.builders.mysql.mysql_authorize_rules import (
    MySQLAuthorizeRulesFlowBuilder,
    MySQLAuthorizeRulesSerializer,
    MySQLExcelAuthorizeDataSerializer,
    MySQLPluginInfoSerializer,
)
from backend.ticket.builders.sqlserver.sqlserver_authorize import (
    SQLServerAuthorizeRulesSerializer,
    SQLServerExcelAuthorizeRulesSerializer,
)


@pytest.mark.parametrize("serializer", [MySQLPluginInfoSerializer, MySQLExcelAuthorizeDataSerializer])
def test_source_ips_only_check_characters(serializer):
    ips = ["1.1.1.1", "localhost", "%", "1.%", "1.1.1.256", "1.%.1", "3.3.3.3/32", "::1", "host_1"]
    slz = serializer(data={**AUTHORIZE_DATA, "bk_biz_id": 1, "source_ips": ips})
    assert slz.is_valid(), slz.errors
    assert slz.validated_data["source_ips"] == ips


@pytest.mark.parametrize("serializer", [MySQLPluginInfoSerializer, MySQLExcelAuthorizeDataSerializer])
def test_empty_source_list_is_rejected(serializer):
    slz = serializer(data={**AUTHORIZE_DATA, "bk_biz_id": 1, "source_ips": []})
    assert not slz.is_valid()
    assert "source_ips" in slz.errors


def test_sqlserver_authorize_allows_empty_source_ips():
    rule = {**AUTHORIZE_DATA, "cluster_type": "sqlserver_ha", "source_ips": []}
    assert PreCheckAuthorizeRulesSerializer(data=rule).is_valid()
    with patch.object(SQLServerAuthorizeRulesSerializer, "validate", side_effect=lambda attrs: attrs):
        form_slz = SQLServerAuthorizeRulesSerializer(data={"authorize_uid": "uid", "authorize_data": [rule]})
        assert form_slz.is_valid(), form_slz.errors
    excel_slz = SQLServerExcelAuthorizeRulesSerializer(
        data={"authorize_uid": "uid", "excel_url": "http://example.com/a.xlsx", "authorize_data_list": [rule]}
    )
    assert excel_slz.is_valid(), excel_slz.errors


@pytest.mark.parametrize(
    "ip", ["", "1.1.1.1,2.2.2.2", "1.1.1.1 extra", "1.1.1.1'", '"', "`", "\\", ";", "#", "--", "/*", "1.\n1"]
)
def test_invalid_source_rejects_authorization(ip):
    info = {**AUTHORIZE_DATA, "bk_biz_id": 1, "source_ips": ["1.1.1.1", ip]}
    ticket = MySQLAuthorizeRulesSerializer(data={"authorize_plugin_infos": [info]})
    assert not ticket.is_valid()
    assert 1 in ticket.errors["authorize_plugin_infos"][0]["source_ips"]

    excel = MySQLExcelAuthorizeDataSerializer(data=info)
    assert not excel.is_valid()
    assert 1 in excel.errors["source_ips"]

    precheck = PreCheckAuthorizeRulesSerializer(data={**AUTHORIZE_DATA, "source_ips": [{"ip": ip}]})
    assert not precheck.is_valid()
    assert "ip" in precheck.errors["source_ips"][0]


@pytest.mark.parametrize("cached", [True, False])
@pytest.mark.parametrize("ips", [[], ["1.1.1.1;"], None])
@patch("backend.ticket.builders.mysql.mysql_authorize_rules.cache.get")
def test_patch_ticket_rejects_invalid_rules(get_cache, cached, ips):
    rules = [{"source_ips": ips}]
    get_cache.return_value = rules if cached else None
    plugin = [{"source_ips": ["%"]}] if cached else rules
    builder = Mock(ticket=Mock(details={"authorize_uid": "uid", "authorize_plugin_infos": plugin}))
    with pytest.raises(ValidationError):
        MySQLAuthorizeRulesFlowBuilder.patch_ticket_detail(builder)
    builder.ticket.update_details.assert_not_called()


@patch("backend.ticket.builders.mysql.mysql_authorize_rules.cache.get")
def test_patch_ticket_preserves_cached_rule_fields(get_cache):
    get_cache.return_value = [{"source_ips": ["1.1.1.1"], "user": "tester"}]
    builder = Mock(ticket=Mock(details={"authorize_uid": "uid"}))
    MySQLAuthorizeRulesFlowBuilder.patch_ticket_detail(builder)
    builder.ticket.update_details.assert_called_once_with(rules_set=[{"source_ips": ["1.1.1.1"], "user": "tester"}])
