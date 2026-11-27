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
from rest_framework.test import APIRequestFactory, force_authenticate

from backend.configuration.models.ip_whitelist import IPWhitelist
from backend.configuration.views.ip_whitelist import IPWhitelistViewSet

pytestmark = pytest.mark.django_db

factory = APIRequestFactory()


@pytest.fixture
def whitelists():
    return (
        IPWhitelist.objects.create(bk_biz_id=1, remark="biz1", ips=["1.1.1.1"]),
        IPWhitelist.objects.create(bk_biz_id=2, remark="biz2", ips=["2.2.2.2"]),
    )


class TestIPWhitelistInstGetter:
    @pytest.mark.parametrize("action", ["update", "partial_update", "destroy"])
    def test_use_url_pk(self, whitelists, action):
        target, other = whitelists
        request = SimpleNamespace(data={"id": other.id, "bk_biz_id": other.bk_biz_id})
        view = SimpleNamespace(action=action, kwargs={"pk": target.id})
        assert IPWhitelistViewSet.inst_getter(request, view) == [target.bk_biz_id]

    def test_not_found(self):
        view = SimpleNamespace(action="update", kwargs={"pk": 0})
        with pytest.raises(Http404):
            IPWhitelistViewSet.inst_getter(SimpleNamespace(data={}), view)


class TestIPWhitelistUpdate:
    @pytest.fixture(autouse=True)
    def skip_permissions(self):
        with patch.object(IPWhitelistViewSet, "get_permissions", return_value=[]):
            yield

    def _update(self, user, pk, data):
        request = factory.put(f"/apis/conf/ip_whitelist/{pk}/", data, format="json")
        force_authenticate(request, user=user)
        return IPWhitelistViewSet.as_view({"put": "update"})(request, pk=pk)

    def test_reject_change_biz(self, whitelists, bk_admin):
        target, _ = whitelists
        self._update(bk_admin, target.id, {"bk_biz_id": 2, "ips": ["3.3.3.3"], "remark": "moved"})
        target.refresh_from_db()
        assert target.bk_biz_id == 1
        assert target.ips == ["1.1.1.1"]

    def test_update_same_biz(self, whitelists, bk_admin):
        target, _ = whitelists
        self._update(bk_admin, target.id, {"bk_biz_id": 1, "ips": ["3.3.3.3"], "remark": "updated"})
        target.refresh_from_db()
        assert target.ips == ["3.3.3.3"]
