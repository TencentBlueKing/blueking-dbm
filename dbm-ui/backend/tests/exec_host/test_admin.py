# -*- coding: utf-8 -*-
from unittest.mock import patch

import pytest
from django.contrib.admin.sites import site
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from backend import env
from backend.db_meta.constants import AppManagedStatus
from backend.db_meta.enums.spec import SpecMachineType
from backend.db_meta.models import AppCache, Spec
from backend.exec_host.admin import ExecHostAdmin, ExecHostApplyAdminForm, platform_bk_biz_id
from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostLeaseStatus, ExecHostStatus
from backend.ticket.constants import TicketType
from backend.ticket.handler import TicketHandler
from backend.ticket.models import Ticket

pytestmark = pytest.mark.django_db

APPLY_URL = "/admin/exec_host/apply/"
APP_LIST_URL = "/admin/exec_host/"
ADMIN_INDEX_URL = "/admin/"
CHANGELIST_URL = "/admin/exec_host/exechost/"


@pytest.fixture(autouse=True)
def bypass_bk_login():
    # blueapps 登录中间件校验 bk_token，Admin 单测改走 Django session 登录。
    with patch("backend.bk_web.middleware.DBMLoginRequiredMiddleware.process_view", return_value=None):
        yield


@pytest.fixture(autouse=True)
def admin_plain_staticfiles_storage(settings):
    # CI 使用 config.prod + ManifestStaticFilesStorage，且不会跑 collectstatic。
    settings.STATICFILES_STORAGE = "django.contrib.staticfiles.storage.StaticFilesStorage"


@pytest.fixture
def admin_user():
    return get_user_model().objects.create(
        username="admin",
        is_staff=True,
        is_superuser=True,
    )


@pytest.fixture
def admin_client(admin_user):
    client = Client()
    client.force_login(admin_user)
    return client


@pytest.fixture
def managed_biz():
    platform_biz = platform_bk_biz_id()
    AppCache.objects.update_or_create(
        bk_biz_id=platform_biz,
        defaults={"bk_biz_name": "dbm", "db_app_abbr": "dbm", "status": AppManagedStatus.MANAGED.value},
    )
    TicketHandler.ticket_flow_config_init()
    return platform_biz


@pytest.fixture
def apply_spec():
    return Spec.objects.create(
        spec_name="admin_exec_host_spec",
        spec_cluster_type="mongodb",
        spec_machine_type=SpecMachineType.MONGODB.value,
        cpu={"max": 8, "min": 8},
        mem={"max": 16, "min": 16},
        storage_spec=[{"min": 100, "max": 500, "type": "ALL", "mount_point": "/data"}],
        device_class=["S5"],
        enable=True,
    )


def _create_host(**kwargs):
    defaults = {
        "name": "exec-host-127.0.0.1",
        "bk_biz_id": 99,
        "bk_cloud_id": 0,
        "bk_host_id": 200101,
        "status": ExecHostStatus.RUNNING.value,
        "ip": "127.0.0.1",
        "max_slots": 4,
        "used_slots": 0,
        "creator": "admin",
        "updater": "admin",
    }
    defaults.update(kwargs)
    return ExecHost.objects.create(**defaults)


def _apply_payload(spec, **kwargs):
    payload = {
        "name_prefix": "exec-host",
        "resource_type": "PUBLIC",
        "bk_cloud_id": 0,
        "spec_id": spec.spec_id,
        "count": 1,
        "max_slots": 4,
        "affinity": "NONE",
        "city": "",
        "sub_zone_ids": "",
        "region": "",
        "labels": "",
        "remark": "admin apply",
    }
    payload.update(kwargs)
    return payload


def test_admin_index_and_app_list_show_apply_entry(admin_client):
    index_resp = admin_client.get(ADMIN_INDEX_URL)
    app_resp = admin_client.get(APP_LIST_URL)
    assert index_resp.status_code == 200
    assert app_resp.status_code == 200
    for resp in (index_resp, app_resp):
        content = resp.content.decode()
        assert "ExecHost" in content or "exechost" in content
        assert "执行机申领" in content
        assert APPLY_URL in content


def test_apply_form_has_no_bk_biz_id_field():
    assert "bk_biz_id" not in ExecHostApplyAdminForm().fields


def test_apply_page_get_returns_200(admin_client, apply_spec):
    resp = admin_client.get(APPLY_URL)
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "执行机申领" in content
    assert 'name="bk_biz_id"' not in content
    assert str(apply_spec.spec_id) in content


def test_apply_page_stays_local_when_external_proxy_enabled(admin_client, apply_spec):
    original_enable_external_proxy = env.ENABLE_EXTERNAL_PROXY
    env.ENABLE_EXTERNAL_PROXY = True
    try:
        resp = admin_client.get(APPLY_URL)
        assert resp.status_code == 200
        content = resp.content.decode()
        assert "执行机申领" in content
        assert "8718002" not in content
        assert str(apply_spec.spec_id) in content
    finally:
        env.ENABLE_EXTERNAL_PROXY = original_enable_external_proxy


@patch("backend.ticket.flow_manager.manager.TicketFlowManager.run_next_flow")
def test_apply_page_post_creates_ticket(mock_run, admin_client, managed_biz, apply_spec):
    resp = admin_client.post(APPLY_URL, data=_apply_payload(apply_spec), follow=True)
    assert resp.status_code == 200
    ticket = Ticket.objects.get(ticket_type=TicketType.EXEC_HOST_APPLY)
    content = resp.content.decode()
    assert str(ticket.id) in content
    assert ticket.url in content
    assert ticket.bk_biz_id == managed_biz
    assert ticket.bk_biz_id == int(env.DBA_APP_BK_BIZ_ID)
    assert ticket.details["resource_spec"]["exechost"]["spec_id"] == apply_spec.spec_id
    mock_run.assert_called()


def test_apply_page_post_invalid_params_are_friendly(admin_client, managed_biz, apply_spec):
    resp = admin_client.post(APPLY_URL, data=_apply_payload(apply_spec, count=0, spec_id=""))
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "申领参数校验失败" in content or "This field is required" in content or "必填" in content
    assert Ticket.objects.filter(ticket_type=TicketType.EXEC_HOST_APPLY).count() == 0


def test_apply_page_empty_post_lists_required_field_errors(admin_client):
    resp = admin_client.post(APPLY_URL, data={})
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "申领参数校验失败:" in content
    assert "申领参数校验失败: </" not in content
    assert "申领参数校验失败: \n" not in content
    for field in ("spec_id", "count", "bk_cloud_id"):
        assert field in content
    assert "This field is required" in content or "必填" in content or "这个字段是必填项" in content
    assert Ticket.objects.filter(ticket_type=TicketType.EXEC_HOST_APPLY).count() == 0


def test_exechost_changelist_returns_200_and_has_apply_shortcut(admin_client):
    resp = admin_client.get(CHANGELIST_URL)
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "执行机申领" in content
    assert APPLY_URL in content
    assert "delete_selected" not in content


def test_delete_selected_removed_and_has_delete_permission_false(admin_user, rf):
    request = rf.get(CHANGELIST_URL)
    request.user = admin_user
    model_admin = ExecHostAdmin(ExecHost, site)
    assert model_admin.has_delete_permission(request) is False
    assert "delete_selected" not in model_admin.get_actions(request)
    assert "destroy_exec_hosts" in model_admin.get_actions(request)
    assert "bk_biz_id" not in model_admin.list_display
    assert "bk_biz_id" not in model_admin.search_fields
    assert "bk_biz_id" not in model_admin.list_filter


@patch("backend.ticket.flow_manager.manager.TicketFlowManager.run_next_flow")
def test_destroy_action_creates_ticket(mock_run, admin_client, managed_biz):
    host = _create_host()
    resp = admin_client.post(
        CHANGELIST_URL,
        data={"action": "destroy_exec_hosts", "_selected_action": [str(host.id)], "index": 0},
        follow=True,
    )
    assert resp.status_code == 200
    ticket = Ticket.objects.get(ticket_type=TicketType.EXEC_HOST_DESTROY)
    content = resp.content.decode()
    assert str(ticket.id) in content
    assert ticket.url in content
    assert ticket.details["exec_host_ids"] == [host.id]
    assert host.bk_biz_id == 99
    assert ticket.bk_biz_id == managed_biz
    assert ticket.bk_biz_id == int(env.DBA_APP_BK_BIZ_ID)
    mock_run.assert_called()


def test_destroy_action_rejects_used_slots(admin_client, managed_biz):
    host = _create_host(used_slots=1)
    resp = admin_client.post(
        CHANGELIST_URL,
        data={"action": "destroy_exec_hosts", "_selected_action": [str(host.id)], "index": 0},
        follow=True,
    )
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "used_slots" in content or "占用" in content
    assert Ticket.objects.filter(ticket_type=TicketType.EXEC_HOST_DESTROY).count() == 0


def test_destroy_action_rejects_active_lease(admin_client, managed_biz):
    host = _create_host(ip="127.0.0.2", name="exec-host-127.0.0.2", bk_host_id=200102)
    ExecHostLease.objects.create(
        exec_host=host,
        root_id="aabbccddeeff00",
        cluster_id=1,
        status=ExecHostLeaseStatus.ACQUIRED.value,
        creator="admin",
        updater="admin",
    )
    resp = admin_client.post(
        CHANGELIST_URL,
        data={"action": "destroy_exec_hosts", "_selected_action": [str(host.id)], "index": 0},
        follow=True,
    )
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "租约" in content or "lease" in content.lower()
    assert Ticket.objects.filter(ticket_type=TicketType.EXEC_HOST_DESTROY).count() == 0


def test_apply_url_reverse_does_not_break_admin():
    assert reverse("admin:exec_host_apply") == APPLY_URL
    assert reverse("admin:index") == ADMIN_INDEX_URL
    assert reverse("admin:app_list", kwargs={"app_label": "exec_host"}) == APP_LIST_URL
    assert reverse("admin:exec_host_exechost_changelist") == CHANGELIST_URL
