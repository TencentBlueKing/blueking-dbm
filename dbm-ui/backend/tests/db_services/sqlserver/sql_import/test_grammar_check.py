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

from backend.db_services.sqlserver.sql_import.views import SQLImportViewSet
from backend.tests.mock_data import constant
from backend.tests.mock_data.components.sql_import import SQLSimulationApiMock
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


class TestSQLServerGrammarCheck:
    """SQLServer 语法检查：sql_filenames 由 sql 执行插件直调传入制品库对象路径"""

    @patch("backend.db_services.sqlserver.sql_import.handlers.SQLSimulationApi", SQLSimulationApiMock)
    def test_grammar_check_with_repo_path(self):
        """回归用例：插件传入完整制品库路径 (sqlserver/sqlfile/198/x.sql) 必须正常放行"""
        url = f"/apis/sqlserver/bizs/{constant.BK_BIZ_ID}/sql_import/grammar_check/"
        repo_path = f"sqlserver/sqlfile/{constant.BK_BIZ_ID}/CH_GlobalDB_CraftLimitStats_delete_EV_261210.sql"
        response = client.post(url, data={"sql_filenames": [repo_path]}, content_type="application/json")

        # 接口层校验失败会被统一包装成 HTTP 200 + result=false，不能只看状态码
        body = response.json()
        assert response.status_code == status.HTTP_200_OK
        assert body["result"] is True, body["message"]
        assert body["code"] == 0
        # 结果按 basename 归档，且 sql_path 保持为原始制品库路径
        file_name = repo_path.split("/")[-1]
        assert file_name in body["data"]
        assert body["data"][file_name]["sql_path"] == repo_path

    @patch("backend.db_services.sqlserver.sql_import.handlers.SQLSimulationApi", SQLSimulationApiMock)
    def test_grammar_check_with_file_name_only(self):
        """插件只传文件名时，后端要自己拼上业务目录，保证下游能定位到文件"""
        url = f"/apis/sqlserver/bizs/{constant.BK_BIZ_ID}/sql_import/grammar_check/"
        response = client.post(url, data={"sql_filenames": ["change.sql"]}, content_type="application/json")

        body = response.json()
        assert response.status_code == status.HTTP_200_OK
        assert body["result"] is True, body["message"]
        assert body["data"]["change.sql"]["sql_path"] == f"sqlserver/sqlfile/{constant.BK_BIZ_ID}/change.sql"

    @patch("backend.db_services.sqlserver.sql_import.handlers.SQLSimulationApi", SQLSimulationApiMock)
    def test_grammar_check_reject_cross_biz_path(self):
        """指向其它业务的制品库路径仍需拦截"""
        url = f"/apis/sqlserver/bizs/{constant.BK_BIZ_ID}/sql_import/grammar_check/"
        data = {"sql_filenames": [f"sqlserver/sqlfile/{constant.BK_BIZ_ID + 1}/change.sql"]}
        response = client.post(url, data=data, content_type="application/json")

        body = response.json()
        assert response.status_code == status.HTTP_200_OK
        assert body["result"] is False
        assert "必须位于" in body["message"]

    @patch("backend.db_services.sqlserver.sql_import.handlers.SQLSimulationApi", SQLSimulationApiMock)
    def test_grammar_check_reject_multi_dir(self):
        """同批次跨目录必须报错：下游只接受一个 path，否则会出现漏检但显示通过"""
        url = f"/apis/sqlserver/bizs/{constant.BK_BIZ_ID}/sql_import/grammar_check/"
        data = {
            "sql_filenames": [
                f"sqlserver/sqlfile/{constant.BK_BIZ_ID}/x/a.sql",
                f"sqlserver/sqlfile/{constant.BK_BIZ_ID}/y/a.sql",
            ]
        }
        response = client.post(url, data=data, content_type="application/json")

        body = response.json()
        assert response.status_code == status.HTTP_200_OK
        assert body["result"] is False
        assert "同一目录" in body["message"]

    @patch("backend.db_services.sqlserver.sql_import.handlers.SQLSimulationApi", SQLSimulationApiMock)
    def test_grammar_check_reject_other_db_type_path(self):
        """经 sqlserver 接口读 mysql 目录也要拦截：目录归属只认本集群类型的前缀"""
        url = f"/apis/sqlserver/bizs/{constant.BK_BIZ_ID}/sql_import/grammar_check/"
        for path in (
            f"mysql/sqlfile/{constant.BK_BIZ_ID}/change.sql",
            # 嵌套包含本业务目录也不能放行
            f"mysql/sqlfile/{constant.BK_BIZ_ID}/sqlfile/{constant.BK_BIZ_ID}/change.sql",
            f"anything/else/sqlfile/{constant.BK_BIZ_ID}/change.sql",
        ):
            response = client.post(url, data={"sql_filenames": [path]}, content_type="application/json")
            body = response.json()
            assert response.status_code == status.HTTP_200_OK
            assert body["result"] is False, path
            assert "必须位于" in body["message"]
            assert f"sqlserver/sqlfile/{constant.BK_BIZ_ID}" in body["message"]

    @patch("backend.db_services.sqlserver.sql_import.handlers.SQLSimulationApi", SQLSimulationApiMock)
    def test_grammar_check_reject_path_traversal(self):
        """路径穿越仍需拦截"""
        url = f"/apis/sqlserver/bizs/{constant.BK_BIZ_ID}/sql_import/grammar_check/"
        data = {"sql_filenames": [f"sqlserver/sqlfile/{constant.BK_BIZ_ID}/../../../etc/passwd"]}
        response = client.post(url, data=data, content_type="application/json")

        body = response.json()
        assert response.status_code == status.HTTP_200_OK
        assert body["result"] is False
        assert "'..'" in body["message"]
