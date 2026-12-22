# -*- coding: utf-8 -*-
from unittest.mock import patch

import pytest
from django.contrib.admin.sites import site
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.urls import NoReverseMatch, reverse

from backend.dbm_tools.deploy_exporter import deploy_exporter, parse_ip_list


def test_parse_ip_list_supports_comma_separated_ips():
    assert parse_ip_list("127.0.0.1, 127.0.0.2;127.0.0.1") == ["127.0.0.1", "127.0.0.2"]
    assert parse_ip_list("") == []
    assert parse_ip_list(None) == []


def test_cluster_domain_and_ip_are_mutex():
    lines = deploy_exporter(ip="127.0.0.1", cluster_domain="demo.db")
    assert lines == ["error: --cluster_domain and --ip cannot be specified at the same time"]


@patch("backend.dbm_tools.deploy_exporter._deploy_exporter_one_ip")
def test_deploy_exporter_by_ip_list_runs_each_ip(mock_one):
    mock_one.side_effect = lambda ip, port, bk_cloud_id: [f"ok:{ip}"]
    lines = deploy_exporter(ip="127.0.0.1,127.0.0.2", port=0, bk_cloud_id=0)
    assert lines == ["ok:127.0.0.1", "ok:127.0.0.2"]
    assert mock_one.call_count == 2


@patch("backend.dbm_tools.deploy_exporter.deploy_exporter_by_cluster_domain")
def test_deploy_exporter_by_cluster_domain(mock_domain):
    mock_domain.return_value = ["ok:domain"]
    assert deploy_exporter(cluster_domain=" demo.db ") == ["ok:domain"]
    mock_domain.assert_called_once_with("demo.db", 0)


@pytest.mark.django_db
def test_admin_app_list_uses_deploy_exporter_url():
    with pytest.raises(NoReverseMatch):
        reverse("admin:app_list", kwargs={"app_label": "dbm_tools"})

    user = get_user_model().objects.create(username="exporter_admin", is_staff=True, is_superuser=True)
    request = RequestFactory().get("/admin/")
    request.user = user
    app_list = site.get_app_list(request)
    dbm_tools = next(app for app in app_list if app["app_label"] == "dbm_tools")
    admin_urls = {model["admin_url"] for model in dbm_tools["models"]}
    assert dbm_tools["app_url"] == reverse("admin:deploy_exporter")
    assert reverse("admin:deploy_exporter") in admin_urls
    assert reverse("admin:remove_from_resource_idle_module") in admin_urls
