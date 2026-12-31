from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.http import QueryDict
from rest_framework.response import Response

from backend.bk_web.viewsets import AuditedModelViewSet
from backend.db_report.views.mysql.mysql_config_consistency_view import MysqlConfigConsistencyReportViewSet


@pytest.mark.parametrize(
    "query, expected",
    [
        ("", 7),
        ("state__in=normal,warning,abnormal", 7),
        ("state__in=abnormal,warning", 3),
        ("state__in=warning&cluster=missing", 2),
        ("state__in=normal", 4),
        ("manage=todo", 3),
        ("manage=assist&state__in=", 3),
        ("manage=todo&state__in=normal,warning", 2),
        ("manage=assist&state__in=abnormal", 1),
    ],
)
def test_state_counts_before_search(query, expected):
    view = MysqlConfigConsistencyReportViewSet()
    view.request = SimpleNamespace(query_params=QueryDict(query))
    counts = {"abnormal": 1, "warning": 2, "normal": 4}
    with patch.object(AuditedModelViewSet, "list", return_value=Response({"count": 0})), patch.object(
        view, "summary_state_count", return_value=counts
    ):
        data = view.list(view.request).data
    assert data["matched_count"] == expected
    assert data["total_count"] == 7
    assert data["total_abnormal_count"] == 3
    assert data["state_count"] == counts


@pytest.mark.parametrize("warnings", [0, 3])
def test_empty_group_and_state_mismatch(warnings):
    view = MysqlConfigConsistencyReportViewSet()
    view.request = SimpleNamespace(query_params=QueryDict("state__in=abnormal"))
    counts = {"abnormal": 0, "warning": warnings, "normal": 0}
    with patch.object(AuditedModelViewSet, "list", return_value=Response({"count": 0})), patch.object(
        view, "summary_state_count", return_value=counts
    ):
        data = view.list(view.request).data
    assert data["total_count"] == warnings
    assert data["matched_count"] == 0


def test_warning_only_queryset():
    view = MysqlConfigConsistencyReportViewSet()
    view.request = SimpleNamespace(query_params=QueryDict("state__in=warning"))
    with patch("backend.db_report.report_baseview.SystemSettings.get_setting_value", return_value=[]):
        queryset = view.filter_queryset(view.get_queryset())
    _, params = queryset.query.sql_with_params()
    assert "warning" in params and "abnormal" not in params and "normal" not in params


@pytest.mark.parametrize("manage", ["todo", "assist"])
def test_todo_queryset_excludes_normal_without_state_filter(manage):
    view = MysqlConfigConsistencyReportViewSet()
    view.request = SimpleNamespace(
        query_params=QueryDict(f"manage={manage}"), user=SimpleNamespace(username="tester"), path="/report/mysql/"
    )
    with patch("backend.db_report.filters.DBAdministrator.get_manage_bizs", return_value=([1], [2])), patch(
        "backend.db_report.report_baseview.SystemSettings.get_setting_value", return_value=[]
    ):
        queryset = view.filter_queryset(view.get_queryset())
    _, params = queryset.query.sql_with_params()
    assert "warning" in params and "abnormal" in params and "normal" not in params
