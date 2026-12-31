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

from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from rest_framework.exceptions import ValidationError

from backend.db_monitor.alert_filters import alert_host_ip, pop_alert_conditions
from backend.db_monitor.serializers import ListAlertSerializer
from backend.db_monitor.views.event import AlertView


def validate_filters(**kwargs):
    data = dict(start_time="2026-01-01T00:00:00", end_time="2026-01-02T00:00:00", **kwargs)
    serializer = ListAlertSerializer(data=data)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


def test_merge_hosts():
    params = validate_filters(
        ip="1.1.1.1, 2.2.2.2:3306\r\n1.1.1.1,invalid",
        instance="1.1.1.1:3306,3.3.3.3:6379,2.2.2.2:bad",
    )
    assert "instance" not in params
    assert pop_alert_conditions(params) == [
        '(ip:("1.1.1.1" OR "3.3.3.3") OR tags.instance_host:("1.1.1.1" OR "3.3.3.3") '
        'OR tags.instance:("1.1.1.1:*" OR "3.3.3.3:*") '
        'OR (alert_name.raw:"MySQL 备份执行失败" AND tags.target:("1.1.1.1" OR "3.3.3.3")))'
    ]
    assert "conditions" not in params


@pytest.mark.parametrize("ip", ["1.1.1.1:3306", "::1", "1.1.1.256,invalid", "1.1.1"])
def test_invalid_hosts(ip):
    with pytest.raises(ValidationError) as error:
        validate_filters(ip=ip)
    assert "ip" in error.value.detail


def test_host_limit_after_merge_and_deduplication():
    hosts = [f"1.1.1.{i}" for i in range(1, 101)]
    raw = ",".join(hosts + [hosts[0], "invalid", "2.2.2.2:3306"])
    params = validate_filters(ip=raw, instance="1.1.1.1:3306")
    assert params["ip"] == hosts
    query = pop_alert_conditions(params)[0]
    assert query.count("ip:(") == 1
    assert query.count(":*") == 100
    with pytest.raises(ValidationError) as error:
        validate_filters(ip=raw, instance="1.1.1.1:3306,2.2.2.2:6379")
    assert "100" in str(error.value.detail["ip"])


@patch("backend.db_monitor.alert_filters.Cluster.objects.filter")
def test_filter_groups(mock_filter):
    mock_filter.return_value.values_list.return_value = ["a.B.db", "C.db"]
    params = validate_filters(
        bk_biz_id=7, bk_biz_ids=[7, 8, 7], cluster_domain="a.b\nC,a.b", alert_name="Db", description="MySQL"
    )
    assert pop_alert_conditions(params) == [
        'description: "MySQL"',
        'tags.appid: "7"',
        '(tags.appid: "7" OR tags.appid: "8")',
    ]
    assert params["conditions"] == [
        {"key": "alert_name", "method": "include", "value": ["Db"], "condition": "and"},
        {"key": "tags.cluster_domain", "method": "eq", "value": ["a.B.db", "C.db"], "condition": "and"},
    ]
    assert "bk_biz_ids" not in params


@pytest.mark.parametrize(
    "name, target, ip, expected",
    [
        ("MySQL 备份执行失败", "1.1.1.1", "", "1.1.1.1"),
        ("MySQL 备份执行失败", "1.1.1.1", "2.2.2.2", "2.2.2.2"),
        ("MySQL 备份执行失败", "1.1.1.1:3306", "", ""),
        ("MySQL 备份执行失败", "db.example", "", ""),
        ("MySQL 备份执行失败提醒", "1.1.1.1", "", ""),
        ("MySQL 慢查询数量", "1.1.1.1", "", ""),
    ],
)
def test_target_fallback_only_for_mysql_backup_failure(name, target, ip, expected):
    alert = {"alert_name": name, "ip": ip, "tags": [{"key": "target", "value": target}]}
    assert alert_host_ip(alert) == expected


def test_literal_and_phrase():
    params = validate_filters(alert_name="cpu*?", description='MySQL "连接超时"')
    assert pop_alert_conditions(params) == [r'description: "MySQL \"连接超时\""']
    assert params["conditions"][0]["value"] == [r"cpu\*\?"]


def test_domain_keyword_limit_after_deduplication():
    keywords = [f"domain-{i}" for i in range(100)]
    raw = ",".join(keywords + [keywords[0]])
    assert validate_filters(cluster_domain=raw)["cluster_domain"] == keywords
    with pytest.raises(ValidationError) as error:
        validate_filters(cluster_domain=raw + ",extra")
    assert "100" in str(error.value.detail["cluster_domain"])


@patch("backend.db_monitor.alert_filters.Cluster.objects.filter")
def test_domain_expansion_limit(mock_filter):
    domains = [f"db-{i}.example" for i in range(1000)]
    mock_filter.return_value.values_list.return_value = domains
    params = validate_filters(cluster_domain="db")
    pop_alert_conditions(params)
    assert params["conditions"][0]["value"] == domains


@patch("backend.db_monitor.views.event.BKMonitorV3Api.search_alert")
@patch("backend.db_monitor.alert_filters.Cluster.objects.filter")
def test_domain_overflow_stops_before_monitor(mock_filter, search):
    queryset = mock_filter.return_value.values_list.return_value
    queryset.__getitem__.return_value = [f"db-{i}.example" for i in range(1001)]
    params = validate_filters(cluster_domain="db")
    with pytest.raises(ValidationError) as error:
        unwrap(AlertView.search)(SimpleNamespace(validated_data=params), SimpleNamespace())
    queryset.__getitem__.assert_called_once_with(slice(None, 1001))
    assert "1000" in str(error.value.detail["cluster_domain"])
    search.assert_not_called()


def test_domain_rejects_query_syntax():
    with pytest.raises(ValidationError):
        pop_alert_conditions(validate_filters(cluster_domain="db*) OR (*"))


@patch("backend.db_monitor.views.event.MonitorPolicy.objects.filter", return_value=[])
@patch("backend.db_monitor.views.event.DBAdministrator.objects.filter", return_value=[])
@patch("backend.db_monitor.views.event.BKMonitorV3Api.search_alert")
def test_search_delegates_pagination(search, _admins, _policies):
    params = validate_filters(ip="1.1.1.1", alert_name="Db", offset=20, limit=10, bk_biz_id=7)
    request = SimpleNamespace(user=SimpleNamespace(username="admin"))
    search.return_value = {
        "alerts": [{"tags": [{"key": "instance", "value": "1.1.1.1:3306"}]}, {"tags": []}],
        "total": 42,
    }
    response = unwrap(AlertView.search)(SimpleNamespace(validated_data=params), request)
    search.assert_called_once()
    payload = search.call_args[0][0]
    assert (payload["page"], payload["page_size"]) == (3, 10)
    assert payload["query_string"] == (
        '(ip:("1.1.1.1") OR tags.instance_host:("1.1.1.1") OR tags.instance:("1.1.1.1:*") '
        'OR (alert_name.raw:"MySQL 备份执行失败" AND tags.target:("1.1.1.1"))) AND tags.appid: "7"'
    )
    assert payload["conditions"] == [
        {"key": "alert_name", "method": "include", "value": ["Db"], "condition": "and"},
    ]
    assert "show_aggs" not in payload
    assert "show_overview" not in payload
    assert response.data["total"] == 42
    assert [alert["ip"] for alert in response.data["alerts"]] == ["1.1.1.1", ""]


@pytest.mark.parametrize(
    "alert, expected",
    [
        ({"ip": "1.1.1.1", "tags": [{"key": "instance_host", "value": "2.2.2.2"}]}, "1.1.1.1"),
        ({"tags": [{"key": "instance_host", "value": "2.2.2.2"}]}, "2.2.2.2"),
        ({"ip": "--", "tags": [{"key": "bk_target_ip", "value": "2.2.2.2"}]}, "2.2.2.2"),
        ({"dimensions": [{"key": "instance", "value": "1.1.1.1:3306"}]}, "1.1.1.1"),
        ({"tags": [{"key": "ip", "value": "1.1.1.1"}]}, ""),
        ({"ip": "2001:db8::1", "tags": [{"key": "instance_host", "value": "1.1.1.1"}]}, "2001:db8::1"),
        ({"tags": [{"key": "tags.instance_host", "value": "1.1.1.1"}]}, "1.1.1.1"),
        ({"tags": [None, {}, {"display_key": "instance", "value": "1.1.1.1:3306"}]}, "1.1.1.1"),
        ({"tags": [{"key": "tags.bk_target_ip", "value": "2.2.2.2"}]}, "2.2.2.2"),
        ({"assign_tags": [{"key": "ip", "value": "3.3.3.3"}]}, "3.3.3.3"),
        ({"tags": [{"key": "instance", "value": "bad:3306"}]}, ""),
    ],
)
def test_alert_host_ip(alert, expected):
    assert alert_host_ip(alert) == expected


@patch("backend.db_monitor.views.event.BKMonitorV3Api.search_alert")
@patch("backend.db_monitor.alert_filters.Cluster.objects.filter")
def test_unmatched_domain_returns_empty(mock_filter, search):
    mock_filter.return_value.values_list.return_value = []
    params = validate_filters(cluster_domain="unknown")
    response = unwrap(AlertView.search)(SimpleNamespace(validated_data=params), SimpleNamespace())
    assert response.data == {"alerts": [], "total": 0, "overview": {}, "aggs": []}
    search.assert_not_called()


@pytest.mark.parametrize("scope, biz_id", [("self_manage", 7), ("self_assist", 8)])
@patch("backend.db_monitor.views.event.MonitorPolicy.objects.filter", return_value=[])
@patch("backend.db_monitor.views.event.DBAdministrator.objects.filter")
@patch("backend.db_monitor.views.event.BKMonitorV3Api.search_alert")
def test_todo_scope(search, admins, _policies, scope, biz_id):
    admins.return_value = [
        SimpleNamespace(bk_biz_id=7, db_type="mysql", users=["admin"]),
        SimpleNamespace(bk_biz_id=8, db_type="mysql", users=["other", "admin"]),
    ]
    search.return_value = {
        "alerts": [{"tags": [None, {}, {"key": "tags.appid", "value": str(biz_id)}]}, {"tags": None}],
        "total": 2,
        "overview": {"count": 2},
    }
    params = validate_filters(ip="1.1.1.1", **{scope: True})
    request = SimpleNamespace(user=SimpleNamespace(username="admin"))
    response = unwrap(AlertView.search)(SimpleNamespace(validated_data=params), request)
    assert "show_overview" not in search.call_args[0][0]
    assert response.data["overview"]["count"] == 2
    assert [item["dbm_event"] for item in response.data["alerts"]] == [True, False]
    query = search.call_args[0][0]["query_string"]
    assert query.endswith(f' AND ((tags.appid : "{biz_id}" AND labels: "DBM_MYSQL"))')
    assert query.count("tags.appid") == 1
