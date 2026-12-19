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

import pytest

from backend.db_services.dbpermission.db_authorize.serializers import PreCheckAuthorizeRulesSerializer
from backend.tests.mock_data.db_services.mysql.permission.authorize import AUTHORIZE_DATA
from backend.ticket.builders.mysql.mysql_authorize_rules import (
    MySQLAuthorizeRulesSerializer,
    MySQLExcelAuthorizeDataSerializer,
    MySQLPluginInfoSerializer,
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
