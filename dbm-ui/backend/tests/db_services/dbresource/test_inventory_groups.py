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
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from django.conf import settings
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.test import APIClient

from backend.db_services.dbresource.inventory import aggregate_inventory, summarize_inventory
from backend.db_services.dbresource.views.resource import DBResourceViewSet
from backend.tests.mock_data.iam_app.permission import PermissionMock

pytestmark = pytest.mark.django_db
client = APIClient()
client.login(username="admin")

STAT_TIME = datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc)


def _host(rs_type, status, create_time, city="上海", sub_zone="光明", device_class="S5"):
    return {
        "rs_type": rs_type,
        "status": status,
        "create_time": create_time,
        "city": city,
        "sub_zone": sub_zone,
        "device_class": device_class,
    }


def _iso(days_ago):
    return (STAT_TIME - timedelta(days=days_ago)).isoformat()


@pytest.fixture(autouse=True)
def set_empty_middleware():
    with patch.object(settings, "MIDDLEWARE", []):
        yield


@pytest.fixture(scope="class", autouse=True)
def setup_class(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        patch.object(DBResourceViewSet, "permission_classes", [AllowAny]).start()
        patch.object(DBResourceViewSet, "get_permissions", lambda x: []).start()
        patch("backend.iam_app.handlers.permission.Permission", PermissionMock).start()
        yield


class TestAggregateInventory:
    def test_group_by_resource_type_counts_idle_buckets(self):
        hosts = [
            _host("mongodb", "Unused", _iso(31)),
            _host("mongodb", "Unused", _iso(61)),
            _host("mongodb", "Unused", _iso(30)),
            _host("mongodb", "UsedByOther", _iso(200)),
            _host("mongodb", "Preselected", _iso(200)),
            _host("mongodb", "Unused", ""),
            _host("mongodb", "Unused", "1970-01-01T00:00:00Z"),
            _host("", "Unused", _iso(181)),
            _host("PUBLIC", "FaultHazard", _iso(10)),
        ]

        result = aggregate_inventory(hosts, "resource_type", STAT_TIME)
        groups = {item["group_value"]: item for item in result["groups"]}

        mongodb = groups["mongodb"]
        assert mongodb["total"] == 6
        assert mongodb["unused"] == 5
        assert mongodb["idle_gt_30"] == 2
        assert mongodb["idle_gt_60"] == 1
        assert mongodb["idle_gt_90"] == 0
        assert mongodb["idle_gt_180"] == 0
        assert mongodb["idle_gt_30_ratio"] == 40.0
        assert mongodb["idle_gt_60_ratio"] == 20.0

        public = groups["PUBLIC"]
        assert public["total"] == 2
        assert public["unused"] == 1
        assert public["idle_gt_180"] == 1
        assert public["idle_gt_30_ratio"] == 100.0

    def test_zero_unused_ratio_is_null_and_empty_city_stays_empty(self):
        hosts = [
            _host("mysql", "FaultHazard", _iso(10), city=""),
            _host("redis", "Unused", _iso(0), city="  "),
        ]

        result = aggregate_inventory(hosts, "city", STAT_TIME)

        assert result["groups"] == [
            {
                "group_value": "",
                "total": 2,
                "unused": 1,
                "idle_gt_30": 0,
                "idle_gt_60": 0,
                "idle_gt_90": 0,
                "idle_gt_180": 0,
                "idle_gt_30_ratio": 0.0,
                "idle_gt_60_ratio": 0.0,
                "idle_gt_90_ratio": 0.0,
                "idle_gt_180_ratio": 0.0,
            }
        ]

    def test_sort_by_idle_gt_30_desc(self):
        hosts = [
            _host("redis", "Unused", _iso(31), device_class="A"),
            _host("mysql", "Unused", _iso(40), device_class="B"),
            _host("mysql", "Unused", _iso(50), device_class="B"),
        ]

        result = aggregate_inventory(hosts, "device_class", STAT_TIME)

        assert [item["group_value"] for item in result["groups"]] == ["B", "A"]

    def test_exact_threshold_is_excluded_and_zero_unused_ratio_is_null(self):
        hosts = [
            _host("mysql", "Unused", _iso(180)),
            _host("mysql", "Unused", (STAT_TIME - timedelta(days=180, seconds=1)).isoformat()),
            _host("redis", "Dissolved", _iso(10)),
        ]

        result = aggregate_inventory(hosts, "resource_type", STAT_TIME)
        groups = {item["group_value"]: item for item in result["groups"]}

        assert groups["mysql"]["idle_gt_30"] == 2
        assert groups["mysql"]["idle_gt_180"] == 1
        assert groups["redis"]["unused"] == 0
        assert groups["redis"]["idle_gt_30_ratio"] is None

    def test_summarize_inventory_is_one_row(self):
        hosts = [
            _host("mongodb", "Unused", _iso(31)),
            _host("mysql", "UsedByOther", _iso(10)),
            _host("redis", "Preselected", _iso(200)),
        ]

        summary = summarize_inventory(hosts, STAT_TIME)

        assert summary["total"] == 2
        assert summary["unused"] == 1
        assert summary["idle_gt_30"] == 1
        assert summary["idle_gt_30_ratio"] == 100.0
        assert "groups" not in summary


class TestInventoryGroupsApi:
    @patch("backend.db_services.dbresource.handlers.DBResourceApi.resource_list")
    def test_inventory_groups(self, mock_resource_list):
        mock_resource_list.return_value = {
            "details": [
                _host("mysql", "Unused", _iso(31), sub_zone=""),
                _host("mysql", "Unused", _iso(10), sub_zone="光明"),
            ]
        }

        response = client.post(
            "/apis/dbresource/resource/inventory_groups/",
            data={"group_by": "sub_zone"},
            content_type="application/json",
        )

        assert response.status_code == status.HTTP_200_OK
        assert mock_resource_list.call_args.kwargs["params"]["status"] == [
            "Unused",
            "UsedByOther",
            "FaultHazard",
            "Dissolved",
        ]
        assert mock_resource_list.call_args.kwargs["params"]["limit"] == -1
        groups = {item["group_value"]: item for item in response.json()["data"]["groups"]}
        assert groups[""]["idle_gt_30"] == 1
        assert groups["光明"]["total"] == 1
        assert groups["光明"]["idle_gt_30"] == 0

    @patch("backend.db_services.dbresource.handlers.DBResourceApi.resource_list")
    def test_inventory_overview(self, mock_resource_list):
        mock_resource_list.return_value = {
            "details": [
                _host("mysql", "Unused", _iso(31)),
                _host("mysql", "FaultHazard", _iso(10)),
            ]
        }

        response = client.post(
            "/apis/dbresource/resource/inventory_overview/",
            data={
                "hosts": "1.1.1.1",
                "for_biz": 0,
                "resource_type": "mysql",
                "city": "上海",
                "subzone_ids": "sz-1",
                "device_class": "S5",
            },
            content_type="application/json",
        )

        assert response.status_code == status.HTTP_200_OK
        params = mock_resource_list.call_args.kwargs["params"]
        assert params["hosts"] == ["1.1.1.1"]
        assert params["for_biz"] == 0
        assert params["resource_type"] == "mysql"
        assert params["city"] == ["上海"]
        assert params["subzone_ids"] == ["sz-1"]
        assert params["device_class"] == ["S5"]
        assert params["status"] == ["Unused", "UsedByOther", "FaultHazard", "Dissolved"]
        assert params["limit"] == -1
        data = response.json()["data"]
        assert data["total"] == 2
        assert data["unused"] == 1
        assert data["idle_gt_30"] == 1
