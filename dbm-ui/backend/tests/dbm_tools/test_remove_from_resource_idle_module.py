# -*- coding: utf-8 -*-
from unittest.mock import patch

import pytest
from django.contrib.admin.sites import site
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.core.management import CommandError, call_command
from django.test import RequestFactory
from django.urls import reverse

from backend.dbm_tools.admin import RemoveFromResourceIdleModuleForm, remove_from_resource_idle_module_view
from backend.dbm_tools.management.commands.remove_from_resource_idle_module import (
    parse_ips,
    remove_hosts_from_resource_idle_module,
)

CMD = "backend.dbm_tools.management.commands.remove_from_resource_idle_module"


def test_parse_ips_splits_and_deduplicates():
    assert parse_ips(raw_ips=["127.0.0.1, 127.0.0.2", "127.0.0.1;127.0.0.3"]) == [
        "127.0.0.1",
        "127.0.0.2",
        "127.0.0.3",
    ]


def test_parse_ips_from_file(tmp_path):
    ip_file = tmp_path / "ips.txt"
    ip_file.write_text("127.0.0.1\n127.0.0.2,127.0.0.1\n", encoding="utf-8")
    assert parse_ips(ip_file=str(ip_file)) == ["127.0.0.1", "127.0.0.2"]


@patch(f"{CMD}.get_or_create_resource_module", return_value=306)
@patch(f"{CMD}.CCApi.transfer_host_module")
@patch(f"{CMD}.CCApi.find_host_biz_relations")
@patch(f"{CMD}.CCApi.list_hosts_without_biz")
def test_remove_only_when_host_in_idle_and_other_modules(mock_list, mock_rel, mock_transfer, _mock_idle):
    mock_list.return_value = {
        "info": [
            {"bk_host_id": 11, "bk_host_innerip": "127.0.0.1", "bk_cloud_id": 0},
            {"bk_host_id": 12, "bk_host_innerip": "127.0.0.2", "bk_cloud_id": 0},
            {"bk_host_id": 13, "bk_host_innerip": "127.0.0.3", "bk_cloud_id": 0},
        ]
    }
    mock_rel.return_value = [
        {"bk_host_id": 11, "bk_biz_id": 3, "bk_module_id": 306},
        {"bk_host_id": 11, "bk_biz_id": 3, "bk_module_id": 401},
        {"bk_host_id": 12, "bk_biz_id": 3, "bk_module_id": 306},
        {"bk_host_id": 13, "bk_biz_id": 3, "bk_module_id": 401},
    ]

    result = remove_hosts_from_resource_idle_module(
        ips=["127.0.0.1", "127.0.0.2", "127.0.0.3", "127.0.0.4"],
        bk_cloud_id=0,
    )

    assert result["not_found"] == ["127.0.0.4"]
    assert [item["ip"] for item in result["removed"]] == ["127.0.0.1"]
    assert {item["ip"]: item["reason"] for item in result["skipped"]} == {
        "127.0.0.2": "only in resource.idle.module",
        "127.0.0.3": "not in resource.idle.module",
    }
    mock_transfer.assert_called_once_with(
        {"bk_biz_id": 3, "bk_host_id": [11], "bk_module_id": [401], "is_increment": False},
        use_admin=True,
    )


@patch(f"{CMD}.get_or_create_resource_module", return_value=306)
@patch(f"{CMD}.CCApi.transfer_host_module")
@patch(f"{CMD}.CCApi.find_host_biz_relations")
@patch(f"{CMD}.CCApi.list_hosts_without_biz")
def test_dry_run_does_not_transfer(mock_list, mock_rel, mock_transfer, _mock_idle):
    mock_list.return_value = {"info": [{"bk_host_id": 11, "bk_host_innerip": "127.0.0.1", "bk_cloud_id": 0}]}
    mock_rel.return_value = [
        {"bk_host_id": 11, "bk_biz_id": 3, "bk_module_id": 306},
        {"bk_host_id": 11, "bk_biz_id": 3, "bk_module_id": 401},
    ]

    result = remove_hosts_from_resource_idle_module(ips=["127.0.0.1"], dry_run=True)

    assert [item["ip"] for item in result["removed"]] == ["127.0.0.1"]
    mock_transfer.assert_not_called()


def test_command_requires_ips():
    with pytest.raises(CommandError):
        call_command("remove_from_resource_idle_module")


def test_admin_form_requires_ips():
    form = RemoveFromResourceIdleModuleForm(data={"ip": "  ", "bk_cloud_id": 0, "dry_run": True})
    assert not form.is_valid()


@pytest.mark.django_db
def test_admin_view_dry_run_lists_result():
    user = get_user_model().objects.create(username="idle_admin", is_staff=True, is_superuser=True)
    request = RequestFactory().post(
        reverse("admin:remove_from_resource_idle_module"),
        {"ip": "127.0.0.1", "bk_cloud_id": 0, "dry_run": "on"},
    )
    request.user = user
    request.session = SessionStore()
    request._messages = FallbackStorage(request)

    with patch(
        "backend.dbm_tools.admin.remove_hosts_from_resource_idle_module",
        return_value={
            "removed": [{"ip": "127.0.0.1"}],
            "skipped": [],
            "not_found": [],
            "failed": [],
        },
    ) as mock_remove:
        response = remove_from_resource_idle_module_view(request)

    assert response.status_code == 200
    mock_remove.assert_called_once_with(
        ips=["127.0.0.1"],
        bk_cloud_id=0,
        resource_module_id=None,
        dry_run=True,
    )
    assert "removed=1" in response.context_data["logs"]
    app_list = site.get_app_list(request)
    dbm_tools = next(app for app in app_list if app["app_label"] == "dbm_tools")
    assert any(
        model["admin_url"] == reverse("admin:remove_from_resource_idle_module") for model in dbm_tools["models"]
    )
