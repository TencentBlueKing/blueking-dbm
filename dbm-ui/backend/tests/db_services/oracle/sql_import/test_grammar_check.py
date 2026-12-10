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
from unittest.mock import patch

import pytest
from django.conf import settings
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.test import APIClient

from backend.db_services.oracle.sql_import.views import SQLImportViewSet
from backend.tests.mock_data import constant
from backend.tests.mock_data.iam_app.permission import PermissionMock

pytestmark = pytest.mark.django_db
client = APIClient()
client.login(username="admin")


@pytest.fixture(autouse=True)
def set_empty_middleware():
    """禁用中间件以简化测试"""
    with patch.object(settings, "MIDDLEWARE", []):
        yield


@pytest.fixture(autouse=True)
def setup_permissions():
    """设置权限 - 禁用权限验证"""
    patch.object(SQLImportViewSet, "permission_classes", [AllowAny]).start()
    patch.object(SQLImportViewSet, "get_permissions", lambda x: []).start()
    patch("backend.iam_app.handlers.permission.Permission", PermissionMock).start()
    yield


class TestOracleGrammarCheck:
    """Oracle 语法检查：sql_filenames 由 sql 执行插件直调传入制品库对象路径"""

    def test_grammar_check_with_repo_path(self):
        """插件传入完整制品库路径必须正常放行"""
        url = f"/apis/oracle/bizs/{constant.BK_BIZ_ID}/sql_import/grammar_check/"
        repo_path = f"oracle/sqlfile/{constant.BK_BIZ_ID}/change.sql"
        response = client.post(url, data={"sql_filenames": [repo_path]}, content_type="application/json")

        body = response.json()
        assert response.status_code == status.HTTP_200_OK
        assert body["result"] is True, body["message"]
        assert body["data"]["change.sql"]["sql_path"] == repo_path

    def test_grammar_check_with_file_name_only(self):
        """只传文件名时后端补全业务目录"""
        url = f"/apis/oracle/bizs/{constant.BK_BIZ_ID}/sql_import/grammar_check/"
        response = client.post(url, data={"sql_filenames": ["change.sql"]}, content_type="application/json")

        body = response.json()
        assert response.status_code == status.HTTP_200_OK
        assert body["result"] is True, body["message"]
        # oracle 的制品库路径常量带尾斜杠，不能拼出双斜杠
        assert body["data"]["change.sql"]["sql_path"] == f"oracle/sqlfile/{constant.BK_BIZ_ID}/change.sql"

    def test_grammar_check_reject_cross_biz_path(self):
        """指向其它业务的制品库路径仍需拦截"""
        url = f"/apis/oracle/bizs/{constant.BK_BIZ_ID}/sql_import/grammar_check/"
        data = {"sql_filenames": [f"oracle/sqlfile/{constant.BK_BIZ_ID + 1}/change.sql"]}
        response = client.post(url, data=data, content_type="application/json")

        body = response.json()
        assert response.status_code == status.HTTP_200_OK
        assert body["result"] is False
        assert "必须位于" in body["message"]

    def test_grammar_check_reject_path_traversal(self):
        """路径穿越仍需拦截"""
        url = f"/apis/oracle/bizs/{constant.BK_BIZ_ID}/sql_import/grammar_check/"
        data = {"sql_filenames": [f"oracle/sqlfile/{constant.BK_BIZ_ID}/../../../etc/passwd"]}
        response = client.post(url, data=data, content_type="application/json")

        body = response.json()
        assert response.status_code == status.HTTP_200_OK
        assert body["result"] is False
        assert "'..'" in body["message"]
