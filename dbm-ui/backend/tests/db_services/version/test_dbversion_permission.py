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

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.http import Http404
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIRequestFactory, force_authenticate

from backend.configuration.constants import DBType
from backend.db_meta.enums.version_phase import VersionPhase
from backend.db_meta.models import DBVersion, Distribution, VersionSeries
from backend.db_package.models import Package
from backend.db_services.version.views.dbversion import DBVersionViewSet
from backend.iam_app.dataclass import ActionEnum

pytestmark = pytest.mark.django_db


def _series(db_type):
    dist = Distribution.objects.create(name=db_type, db_type=db_type, pkg_type=db_type)
    return VersionSeries.objects.create(name="test", distribution=dist)


@pytest.fixture
def version():
    return DBVersion.objects.create(name="v1", full_version="1.0.0.0.0.0", version_series=_series(DBType.MySQL))


def _permission(action, data, pk=None):
    view = DBVersionViewSet()
    view.action = action
    view.kwargs = {"pk": pk} if pk is not None else {}
    request = SimpleNamespace(
        data=data, method="POST", parser_context={"kwargs": view.kwargs}, user=SimpleNamespace(is_superuser=False)
    )
    return view.get_permission_class_with_action(action)[0], request, view


def _ids(*args):
    perm, request, view = _permission(*args)
    return perm.get_instance_ids(request, view)


@pytest.mark.parametrize("action", ["retrieve", "update", "partial_update", "destroy"])
def test_detail_uses_stored_db_type(version, action):
    perm, request, view = _permission(action, {"db_type": DBType.Redis}, version.pk)
    assert perm.get_instance_ids(request, view) == [DBType.MySQL]
    assert perm.actions == [ActionEnum.PACKAGE_VIEW if action == "retrieve" else ActionEnum.PACKAGE_MANAGE]


def test_create_and_update_use_source_db_type(version):
    assert _ids("create", {"version_series": version.version_series_id}) == [DBType.MySQL]
    target = _series(DBType.Redis)
    assert _ids("update", {"version_series": target.pk}, version.pk) == [DBType.MySQL]


@pytest.mark.parametrize("method, action", [("put", "update"), ("patch", "partial_update")])
def test_reject_cross_db_type_before_package_update(version, bk_user, method, action):
    target = _series(DBType.Redis)
    data = {
        "version_series": target.pk,
        "enable": False,
        "phase": VersionPhase.RELEASE.value,
        "full_version": version.full_version,
    }
    request = getattr(APIRequestFactory(), method)("/", data, format="json")
    force_authenticate(request, user=bk_user)
    view = DBVersionViewSet.as_view({method: action})

    def reraise(exc):
        raise exc

    # 即使权限校验通过，也不允许跨 DB 类型修改归属。
    with patch.object(DBVersionViewSet, "get_permissions", return_value=[]), patch.object(
        DBVersionViewSet, "handle_exception", side_effect=reraise
    ), patch.object(Package.objects, "filter") as packages:
        with pytest.raises(ValidationError, match="不允许跨 DB 类型"):
            view(request, pk=version.pk)
        packages.assert_not_called()
    original_series_id = version.version_series_id
    version.refresh_from_db()
    assert version.version_series_id == original_series_id
    assert version.enable is True


@pytest.mark.parametrize("method, action", [("put", "update"), ("patch", "partial_update")])
def test_allow_change_series_within_db_type(version, bk_user, method, action):
    target = VersionSeries.objects.create(name="another", distribution=version.version_series.distribution)
    data = {"version_series": target.pk, "enable": False, "recommend": True}
    if method == "put":
        data.update(phase=VersionPhase.RELEASE.value, full_version=version.full_version, name=version.name)
    request = getattr(APIRequestFactory(), method)("/", data, format="json")
    force_authenticate(request, user=bk_user)
    with patch.object(DBVersionViewSet, "get_permissions", return_value=[]), patch.object(
        Package.objects, "filter"
    ) as packages:
        DBVersionViewSet.as_view({method: action})(request, pk=version.pk)
        packages.return_value.update.assert_any_call(enable=False)
        packages.return_value.update.assert_any_call(priority=0)
    version.refresh_from_db()
    assert version.version_series_id == target.pk
    assert not version.enable and not version.recommend


@patch("backend.iam_app.handlers.drf_perm.base.env.BK_IAM_SKIP", False)
@patch("backend.iam_app.handlers.drf_perm.base.Permission")
def test_patch_checks_source_db_type_before_write(mock_permission, version, bk_user):
    request = APIRequestFactory().patch("/", {"enable": False}, format="json")
    force_authenticate(request, user=bk_user)
    check = mock_permission.return_value.is_allowed
    check.side_effect = PermissionDenied()
    with patch.object(DBVersionViewSet, "partial_update") as update:
        DBVersionViewSet.as_view({"patch": "partial_update"})(request, pk=version.pk)
        update.assert_not_called()
    assert check.call_args.kwargs["action"] == ActionEnum.PACKAGE_MANAGE
    assert [row.id for row in check.call_args.kwargs["resources"]] == [DBType.MySQL]
    assert check.call_args.kwargs["is_raise_exception"] is True


def test_missing_db_type_rejected(version):
    orphan = VersionSeries.objects.create(name="legacy", distribution=None)
    with pytest.raises(PermissionDenied):
        _ids("create", {"version_series": orphan.pk})
    DBVersion.objects.filter(pk=version.pk).update(version_series=None)
    with pytest.raises(PermissionDenied):
        _ids("partial_update", {"enable": False}, version.pk)
    with pytest.raises(Http404):
        _ids("partial_update", {}, 0)


def test_package_type_and_unmapped_actions():
    assert _ids("update_pkg_types", {"db_type": DBType.Redis}) == [DBType.Redis]
    for action in ["update_pkg_types", "unknown_action"]:
        with pytest.raises(PermissionDenied):
            _ids(action, {})
