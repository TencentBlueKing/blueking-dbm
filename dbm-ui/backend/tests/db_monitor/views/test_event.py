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

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from django.conf import settings
from rest_framework.permissions import AllowAny
from rest_framework.test import APIClient

from backend.configuration.models import DBAdministrator
from backend.db_monitor.views.event import AlertView, extract_alert_appid

pytestmark = pytest.mark.django_db
client = APIClient()
client.login(username="admin")


@pytest.fixture(autouse=True)
def set_empty_middleware():
    """移除中间件"""
    with patch.object(settings, "MIDDLEWARE", []):
        yield


@pytest.fixture(autouse=True)
def setup_permissions():
    """设置权限"""
    from backend.tests.mock_data.iam_app.permission import PermissionMock

    patch.object(AlertView, "permission_classes", [AllowAny]).start()
    patch.object(AlertView, "get_permissions", lambda x: []).start()
    patch("backend.iam_app.handlers.permission.Permission", PermissionMock).start()
    yield


class TestAlertView:
    """测试告警事件视图"""

    @patch("backend.components.BKMonitorV3Api.search_alert")
    def test_search_alert(self, mock_search_alert, django_db_blocker):
        """测试搜索告警事件"""
        # Mock BKMonitorV3Api返回
        mock_search_alert.return_value = {
            "alerts": [
                {
                    "id": "123",
                    "alert_name": "测试告警",
                    "tags": [
                        {"key": "appid", "value": "1"},
                        {"key": "cluster_domain", "value": "test.db"},
                    ],
                    "status": "ABNORMAL",
                    "severity": 1,
                }
            ],
            "total": 1,
            "overview": {},
            "aggs": [],
        }

        # 准备测试数据
        with django_db_blocker.unblock():
            DBAdministrator.objects.filter(bk_biz_id=1).delete()
            DBAdministrator.objects.create(
                bk_biz_id=1,
                db_type="mysql",
                users=["admin", "user1"],
            )

        # 构造请求数据
        start_time = datetime.now() - timedelta(days=1)
        end_time = datetime.now()
        url = "/apis/monitor/event/search/"
        data = {
            "start_time": start_time.isoformat(),
            "end_time": end_time.isoformat(),
            "offset": 0,
            "limit": 10,
            "self_manage": False,
            "self_assist": False,
        }

        # 发送请求
        response = client.post(url, data=data, format="json")

        # 验证响应
        assert response.status_code == 200
        result = response.json()
        assert result["code"] == 0
        assert "alerts" in result["data"]
        assert "total" in result["data"]
        assert mock_search_alert.call_args[0][0]["ordering"] == ["-create_time", "status", "-seq_id"]

        # 清理测试数据
        with django_db_blocker.unblock():
            DBAdministrator.objects.filter(bk_biz_id=1).delete()

    @pytest.mark.parametrize(
        "alert,expected",
        [
            ({"tags": [{"key": "appid", "value": "398"}]}, 398),
            ({"tags": [{"key": "tags.appid", "display_key": "appid", "value": "398"}]}, 398),
            ({"tags": [{"key": "tags.appid", "value": "398"}]}, 398),
            ({"tags": [{"key": "other", "display_key": "appid", "value": "398"}]}, 398),
            ({"tags": [{"key": "cluster_domain", "value": "test.db"}]}, 0),
            ({"tags": [{"key": "tags.appid", "value": ""}]}, 0),
            ({"tags": [{"key": "tags.appid", "value": "invalid"}]}, 0),
            ({"tags": [{"key": "tags.appid", "value": "0"}]}, 0),
            ({"tags": None}, 0),
            ({}, 0),
        ],
    )
    def test_extract_alert_appid(self, alert, expected):
        assert extract_alert_appid(alert) == expected

    @patch("backend.iam_app.handlers.permission.Permission.batch_is_allowed")
    @patch("backend.components.BKMonitorV3Api.search_alert")
    def test_search_alert_tags_appid_compatibility(self, mock_search_alert, mock_batch_is_allowed):
        """测试 tags.appid 前缀告警的 dbm_event 标记与行级权限填充"""
        mock_batch_is_allowed.return_value = {
            "1": {"alert_shield_manage": True},
            "398": {"alert_shield_manage": True},
        }
        mock_search_alert.return_value = {
            "alerts": [
                {
                    "id": "alert-plain-appid",
                    "alert_name": "普通 appid 告警",
                    "tags": [{"key": "appid", "value": "1"}],
                    "status": "ABNORMAL",
                    "severity": 2,
                },
                {
                    "id": "alert-prefixed-appid",
                    "alert_name": "MySQL 主机 CPU 负载",
                    "tags": [
                        {"key": "tags.cluster_domain", "display_key": "cluster_domain", "value": "test.db"},
                        {"key": "tags.appid", "display_key": "appid", "value": "398"},
                    ],
                    "status": "ABNORMAL",
                    "severity": 2,
                },
                {
                    "id": "alert-without-appid",
                    "alert_name": "无业务维度告警",
                    "tags": [{"key": "ip", "value": "127.0.0.1"}],
                    "status": "ABNORMAL",
                    "severity": 2,
                },
            ],
            "total": 3,
            "overview": {},
            "aggs": [],
        }

        start_time = datetime.now() - timedelta(days=1)
        end_time = datetime.now()
        response = client.post(
            "/apis/monitor/event/search/",
            data={
                "start_time": start_time.isoformat(),
                "end_time": end_time.isoformat(),
                "offset": 0,
                "limit": 10,
                "self_manage": False,
                "self_assist": False,
            },
            format="json",
        )

        assert response.status_code == 200
        result = response.json()
        assert result["code"] == 0
        alerts_by_id = {item["id"]: item for item in result["data"]["alerts"]}

        assert alerts_by_id["alert-plain-appid"]["dbm_event"] is True
        assert alerts_by_id["alert-plain-appid"]["permission"]["alert_shield_manage"] is True

        assert alerts_by_id["alert-prefixed-appid"]["dbm_event"] is True
        assert alerts_by_id["alert-prefixed-appid"]["permission"]["alert_shield_manage"] is True

        assert alerts_by_id["alert-without-appid"]["dbm_event"] is False
        assert "alert_shield_manage" not in alerts_by_id["alert-without-appid"].get("permission", {})
