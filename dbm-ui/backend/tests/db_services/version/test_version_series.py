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
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory, force_authenticate

from backend.configuration.constants import DBType
from backend.db_meta.models import Distribution, VersionSeries
from backend.db_services.version.views.version_series import VersionSeriesViewSet, instance_getter

pytestmark = pytest.mark.django_db

factory = APIRequestFactory()


@pytest.fixture
def distributions():
    return {
        db_type: Distribution.objects.create(name=f"dist-{db_type}", db_type=db_type, pkg_type=db_type)
        for db_type in [DBType.MySQL, DBType.Redis]
    }


@pytest.fixture
def mysql_series(distributions):
    return VersionSeries.objects.create(name="8.0", distribution=distributions[DBType.MySQL])


def _get_instances(action, data=None, pk=None, is_superuser=False):
    request = Request(
        factory.post("/", data or {}, format="json"), parsers=[JSONParser()], parser_context={"kwargs": {}}
    )
    request.user = SimpleNamespace(username="normal_user", is_superuser=is_superuser)
    view = SimpleNamespace(action=action, kwargs={} if pk is None else {"pk": pk})
    return instance_getter(request, view)


class TestVersionSeriesInstanceGetter:
    def test_create_with_distribution(self, distributions):
        assert _get_instances("create", {"distribution": distributions[DBType.MySQL].id}) == [DBType.MySQL]

    @pytest.mark.parametrize("data", [{}, {"distribution": None}, {"distribution": "abc"}, {"distribution": 0}])
    def test_create_without_valid_distribution_rejected(self, data):
        with pytest.raises(PermissionDenied):
            _get_instances("create", data)

    def test_superuser_without_distribution(self):
        assert _get_instances("create", {}, is_superuser=True) == []

    @pytest.mark.parametrize("action", ["retrieve", "update", "partial_update", "destroy"])
    def test_detail_use_object_distribution(self, distributions, mysql_series, action):
        data = {"distribution": distributions[DBType.Redis].id}
        assert _get_instances(action, data, pk=mysql_series.id) == [DBType.MySQL]

    def test_detail_object_without_distribution_rejected(self):
        series = VersionSeries.objects.create(name="legacy", distribution=None)
        with pytest.raises(PermissionDenied):
            _get_instances("partial_update", {"name": "x"}, pk=series.id)

    def test_detail_not_found(self):
        with pytest.raises(Http404):
            _get_instances("update", pk=0)


class TestVersionSeriesUpdate:
    @pytest.fixture(autouse=True)
    def skip_permissions(self):
        with patch.object(VersionSeriesViewSet, "get_permissions", return_value=[]):
            yield

    def _update(self, user, pk, data, partial=False):
        method = "patch" if partial else "put"
        request = getattr(factory, method)(f"/apis/version/version_series/{pk}/", data, format="json")
        force_authenticate(request, user=user)
        action = "partial_update" if partial else "update"
        return VersionSeriesViewSet.as_view({method: action})(request, pk=pk)

    @pytest.mark.parametrize("distribution_key", [DBType.Redis, None])
    def test_reject_change_distribution(self, distributions, mysql_series, bk_admin, distribution_key):
        distribution = distributions[distribution_key].id if distribution_key else None
        self._update(bk_admin, mysql_series.id, {"distribution": distribution, "name": "moved"}, partial=True)
        mysql_series.refresh_from_db()
        assert mysql_series.distribution_id == distributions[DBType.MySQL].id
        assert mysql_series.name == "8.0"

    def test_update_same_distribution(self, distributions, mysql_series, bk_admin):
        data = {"distribution": distributions[DBType.MySQL].id, "name": "8.4"}
        self._update(bk_admin, mysql_series.id, data)
        mysql_series.refresh_from_db()
        assert mysql_series.name == "8.4"
