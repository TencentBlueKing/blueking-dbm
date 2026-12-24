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

import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIRequestFactory, force_authenticate

from backend.db_meta.enums.version_phase import VersionPhase
from backend.db_package.models import DBVersion, Distribution, Package, VersionSeries
from backend.db_package.views import DBPackageViewSet

pytestmark = pytest.mark.django_db

factory = APIRequestFactory()
_AUDIT = {"creator": "admin", "updater": "admin"}
FULL_VERSION = "8.0.30.0.0.1"
FORMAL_PATH = f"/mysql/mysql/TMySQL/{FULL_VERSION}/mysql-8.0.30.tar.gz"
STAGING_PATH = "/staging/mysql/mysql/TMySQL/1790153031593/mysql-8.0.30.tar.gz"


@pytest.fixture
def mysql_db_version():
    distribution = Distribution.objects.create(name="TMySQL", engine="", db_type="mysql", pkg_type="mysql", **_AUDIT)
    series = VersionSeries.objects.create(distribution=distribution, name="8.0", **_AUDIT)
    return DBVersion.objects.create(
        full_version=FULL_VERSION,
        name="mysql_tmysql_8.0.30",
        version_series=series,
        phase=VersionPhase.RELEASE.value,
        **_AUDIT,
    )


@pytest.fixture
def redis_db_version():
    distribution = Distribution.objects.create(name="TRedis", engine="", db_type="redis", pkg_type="redis", **_AUDIT)
    series = VersionSeries.objects.create(distribution=distribution, name="7.0", **_AUDIT)
    return DBVersion.objects.create(
        full_version="7.0.0.0.0.1",
        name="redis_tredis_7.0",
        version_series=series,
        phase=VersionPhase.RELEASE.value,
        **_AUDIT,
    )


@pytest.fixture
def mysql_pkg(mysql_db_version):
    return Package.objects.create(
        name="mysql-8.0.30.tar.gz",
        version="8.0.30",
        pkg_type="mysql",
        db_type="mysql",
        path="/mysql/mysql/TMySQL/8.0.29.0.0.1/mysql-8.0.30.tar.gz",
        size=100,
        md5="old-md5",
        db_version=mysql_db_version,
        priority=0,
        **_AUDIT,
    )


@pytest.fixture
def redis_pkg(redis_db_version):
    return Package.objects.create(
        name="redis-7.0.tar.gz",
        version="7.0",
        pkg_type="redis",
        db_type="redis",
        path="/redis/redis/TRedis/7.0.0.0.0.1/redis-7.0.tar.gz",
        size=100,
        md5="redis-md5",
        db_version=redis_db_version,
        priority=0,
        **_AUDIT,
    )


def _body(response):
    # 项目自定义 drf_exception_handler 以 HTTP 200 + result=False 返回异常
    return json.loads(response.content)


def _call_view(action_map, method, url, data, user, is_allowed=None, **kwargs):
    raw = getattr(factory, method)(url, data, format="json")
    force_authenticate(raw, user=user)
    # 复刻 DRF Router 的行为：将 @action 上的 kwargs（如 serializer_class）注入视图实例
    initkwargs = getattr(getattr(DBPackageViewSet, action_map[method]), "kwargs", {})
    with (
        patch("backend.iam_app.handlers.drf_perm.base.env.BK_IAM_SKIP", False),
        patch("backend.iam_app.handlers.drf_perm.base.Permission.is_allowed", side_effect=is_allowed),
    ):
        return DBPackageViewSet.as_view(action_map, **initkwargs)(raw, **kwargs)


def _replace(mysql_pkg, data, user, is_staging=True, formal_path=None, is_allowed=None):
    handler = Mock()
    handler.is_staging_path.return_value = is_staging
    handler.move_staging_file_to_formal.return_value = formal_path or data.get("path")
    with (
        patch("backend.db_package.views.StorageHandler", return_value=handler),
        patch.object(Package, "clean_unreferenced_files") as clean_mock,
    ):
        response = _call_view(
            {"post": "replace"},
            "post",
            f"/apis/packages/{mysql_pkg.id}/replace/",
            data,
            user,
            is_allowed=is_allowed,
            pk=mysql_pkg.id,
        )
    return response, handler, clean_mock


class TestReplacePackage:
    def test_replace_success_and_clean_old_file(self, mysql_pkg, mysql_db_version, bk_user):
        old_path = mysql_pkg.path
        data = {
            "name": "mysql-8.0.30-new.tar.gz",
            "path": STAGING_PATH,
            "size": 200,
            "md5": "new-md5",
            "db_version": mysql_db_version.id,
            "priority": 5,
        }

        response, handler, clean_mock = _replace(mysql_pkg, data, bk_user, formal_path=FORMAL_PATH)

        assert response.status_code == 200
        mysql_pkg.refresh_from_db()
        assert mysql_pkg.name == "mysql-8.0.30-new.tar.gz"
        assert mysql_pkg.path == FORMAL_PATH
        assert mysql_pkg.size == 200
        assert mysql_pkg.md5 == "new-md5"
        assert mysql_pkg.db_type == "mysql"
        assert mysql_pkg.db_version_id == mysql_db_version.id
        assert mysql_pkg.priority == 0
        handler.move_staging_file_to_formal.assert_called_once_with(STAGING_PATH, FORMAL_PATH)
        clean_mock.assert_called_once_with([old_path])

    def test_replace_rejects_shared_staging_target_before_move(self, mysql_pkg, mysql_db_version, bk_user):
        Package.objects.create(
            name="other.tar.gz",
            version="8.0.30",
            pkg_type="mysql",
            db_type="mysql",
            path=FORMAL_PATH,
            size=300,
            md5="other-md5",
            db_version=mysql_db_version,
            **_AUDIT,
        )
        old_path, old_md5 = mysql_pkg.path, mysql_pkg.md5
        data = {
            "name": "mysql-8.0.30-new.tar.gz",
            "path": STAGING_PATH,
            "size": 200,
            "md5": "new-md5",
        }

        response, handler, clean_mock = _replace(mysql_pkg, data, bk_user)
        body = _body(response)
        assert body["result"] is False
        assert "已被其他介质包引用" in body["message"]
        handler.move_staging_file_to_formal.assert_not_called()
        clean_mock.assert_not_called()

        mysql_pkg.refresh_from_db()
        assert mysql_pkg.path == old_path
        assert mysql_pkg.md5 == old_md5

    def test_replace_rejects_shared_formal_target(self, mysql_pkg, mysql_db_version, bk_user):
        Package.objects.create(
            name="other.tar.gz",
            version="8.0.30",
            pkg_type="mysql",
            db_type="mysql",
            path=FORMAL_PATH,
            size=300,
            md5="other-md5",
            db_version=mysql_db_version,
            **_AUDIT,
        )
        old_path = mysql_pkg.path
        data = {"name": "mysql-8.0.30-new.tar.gz", "path": FORMAL_PATH, "size": 200, "md5": "new-md5"}

        response, handler, _ = _replace(mysql_pkg, data, bk_user, is_staging=False)
        body = _body(response)
        assert body["result"] is False
        assert "已被其他介质包引用" in body["message"]
        handler.move_staging_file_to_formal.assert_not_called()

        mysql_pkg.refresh_from_db()
        assert mysql_pkg.path == old_path

    def test_replace_ignores_cross_component_db_version(self, mysql_pkg, mysql_db_version, redis_db_version, bk_user):
        data = {
            "name": "mysql-8.0.30-new.tar.gz",
            "path": FORMAL_PATH,
            "size": 200,
            "md5": "new-md5",
            "db_version": redis_db_version.id,
            "priority": 5,
        }

        response, _, _ = _replace(mysql_pkg, data, bk_user, is_staging=False)

        assert response.status_code == 200
        mysql_pkg.refresh_from_db()
        assert mysql_pkg.db_version_id == mysql_db_version.id
        assert mysql_pkg.priority == 0

    def test_clean_unreferenced_files_skips_shared_old_path(self, mysql_pkg, mysql_db_version):
        Package.objects.create(
            name="shared.tar.gz",
            version="8.0.30",
            pkg_type="mysql",
            db_type="mysql",
            path=mysql_pkg.path,
            size=100,
            md5="shared-md5",
            db_version=mysql_db_version,
            **_AUDIT,
        )
        with patch("backend.core.storages.handlers.StorageHandler") as handler_cls:
            deleted = Package.clean_unreferenced_files([mysql_pkg.path])

        assert deleted == []
        handler_cls.return_value.delete_file.assert_not_called()


class TestInstanceGetter:
    @pytest.mark.parametrize("action", ["retrieve", "destroy", "update", "partial_update", "replace"])
    def test_detail_actions_use_real_package_db_type(self, mysql_pkg, action):
        view = SimpleNamespace(action=action, kwargs={"pk": str(mysql_pkg.id)})
        assert DBPackageViewSet.instance_getter(SimpleNamespace(), view) == ["mysql"]

    @pytest.mark.parametrize("pk", ["999999", "not-an-int"])
    def test_invalid_pk_returns_empty_instead_of_500(self, pk):
        view = SimpleNamespace(action="replace", kwargs={"pk": pk})
        assert DBPackageViewSet.instance_getter(SimpleNamespace(), view) == []


class TestPutProtection:
    @staticmethod
    def _put_data(pkg, **overrides):
        data = {
            "name": pkg.name,
            "version": pkg.version,
            "pkg_type": pkg.pkg_type,
            "path": pkg.path,
            "size": pkg.size,
            "md5": pkg.md5,
        }
        data.update(overrides)
        return data

    def test_put_rejects_cross_component_db_type(self, mysql_pkg, bk_user):
        data = self._put_data(mysql_pkg, db_type="redis", md5="hacked-md5")
        response = _call_view(
            {"put": "update"},
            "put",
            f"/apis/packages/{mysql_pkg.id}/",
            data,
            bk_user,
            pk=mysql_pkg.id,
        )

        body = _body(response)
        assert body["result"] is False
        assert "db_type 与请求的 db_type 不一致" in body["message"]
        mysql_pkg.refresh_from_db()
        assert mysql_pkg.db_type == "mysql"
        assert mysql_pkg.md5 == "old-md5"

    def test_put_without_db_type_keeps_original_db_type(self, redis_pkg, bk_user):
        data = self._put_data(redis_pkg, md5="updated-md5")
        response = _call_view(
            {"put": "update"},
            "put",
            f"/apis/packages/{redis_pkg.id}/",
            data,
            bk_user,
            pk=redis_pkg.id,
        )

        assert response.status_code == 200
        redis_pkg.refresh_from_db()
        assert redis_pkg.db_type == "redis"
        assert redis_pkg.md5 == "updated-md5"

    def test_replace_auth_denied_for_other_component(self, mysql_pkg, redis_pkg, bk_user):
        def only_mysql_allowed(action, resources=None, is_raise_exception=False):
            for resource in resources or []:
                if resource.attribute.get("id") != "mysql":
                    raise PermissionDenied("无该组件权限")

        allowed_data = {
            "name": "mysql-8.0.30-new.tar.gz",
            "path": FORMAL_PATH,
            "size": 200,
            "md5": "new-md5",
        }
        ok_response, _, _ = _replace(mysql_pkg, allowed_data, bk_user, is_staging=False, is_allowed=only_mysql_allowed)
        with patch("backend.db_package.views.StorageHandler"):
            denied_response = _call_view(
                {"post": "replace"},
                "post",
                f"/apis/packages/{redis_pkg.id}/replace/",
                allowed_data,
                bk_user,
                is_allowed=only_mysql_allowed,
                pk=redis_pkg.id,
            )

        assert ok_response.status_code == 200
        denied_body = _body(denied_response)
        assert denied_body["result"] is False
        assert "无该组件权限" in denied_body["message"]
        redis_pkg.refresh_from_db()
        assert redis_pkg.md5 == "redis-md5"
