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
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.exceptions import ActionNotExistError
from backend.iam_app.handlers.drf_perm.account import AccountPermission
from backend.iam_app.handlers.drf_perm.base import DBManagePermission, get_request_key_id

factory = APIRequestFactory()


def _request(method="post", url_kwargs=None, data=None):
    if method == "get":
        raw = factory.get("/", data or {})
    else:
        raw = getattr(factory, method)("/", data or {}, format="json")
    request = Request(raw, parsers=[JSONParser()], parser_context={"kwargs": url_kwargs or {}})
    request.user = SimpleNamespace(username="normal_user", is_superuser=False)
    return request


class TestGetRequestKeyId:
    @pytest.mark.parametrize("method", ["get", "post", "put", "patch", "delete"])
    def test_reject_biz_id_mismatch(self, method):
        request = _request(method, url_kwargs={"bk_biz_id": 1}, data={"bk_biz_id": 2})
        with patch("backend.iam_app.handlers.drf_perm.base.logger") as logger:
            with pytest.raises(PermissionDenied):
                get_request_key_id(request, "bk_biz_id")
        logger.warning.assert_called_once()

    @pytest.mark.parametrize("value", [None, "", 0])
    def test_reject_explicit_empty_or_zero_biz_id_when_url_differs(self, value):
        request = _request(url_kwargs={"bk_biz_id": 1}, data={"bk_biz_id": value})
        with pytest.raises(PermissionDenied):
            get_request_key_id(request, "bk_biz_id")

    @pytest.mark.parametrize("key", ["bk_biz_id", "cluster_id"])
    def test_check_all_query_ids(self, key):
        request = _request("get", url_kwargs={key: 1}, data={key: [2, 1]})
        with pytest.raises(PermissionDenied):
            get_request_key_id(request, key)

    @pytest.mark.parametrize("value", [2, None])
    def test_reject_cluster_id_mismatch(self, value):
        request = _request(url_kwargs={"cluster_id": "webconsole"}, data={"cluster_id": value})
        with patch("backend.iam_app.handlers.drf_perm.base.logger") as logger:
            with pytest.raises(PermissionDenied, match="cluster_id"):
                get_request_key_id(request, "cluster_id")
        logger.warning.assert_called_once()

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_preserve_param_type_when_consistent(self, method):
        request = _request(method, url_kwargs={"bk_biz_id": 1}, data={"bk_biz_id": "1"})
        with patch("backend.iam_app.handlers.drf_perm.base.logger") as logger:
            assert get_request_key_id(request, "bk_biz_id") == "1"
        logger.warning.assert_not_called()

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_fallback_to_url_kwargs_without_params(self, method):
        request = _request(method, url_kwargs={"bk_biz_id": 1})
        with patch("backend.iam_app.handlers.drf_perm.base.logger") as logger:
            assert get_request_key_id(request, "bk_biz_id") == 1
        logger.warning.assert_not_called()

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_params_without_url_kwargs(self, method):
        request = _request(method, data={"bk_biz_id": 2})
        assert str(get_request_key_id(request, "bk_biz_id")) == "2"

    def test_default(self):
        assert get_request_key_id(_request(), "bk_biz_id", default=0) == 0

    def test_list_body_fallback_to_url_kwargs(self):
        request = _request(url_kwargs={"bk_biz_id": 1}, data=[{"bk_biz_id": 2}])
        assert get_request_key_id(request, "bk_biz_id") == 1
        assert get_request_key_id(_request(data=[{"bk_biz_id": 2}]), "bk_biz_id", default=0) == 0


class TestDBManagePermissionKeyId:
    def test_reject_biz_id_mismatch(self):
        request = _request(url_kwargs={"bk_biz_id": 1}, data={"bk_biz_id": 2})
        view = SimpleNamespace(kwargs=request.parser_context["kwargs"])
        with pytest.raises(PermissionDenied):
            DBManagePermission().instance_biz_id_getter(request, view)

    def test_fallback_to_params_without_url_kwargs(self):
        request = _request(data={"bk_biz_id": 2})
        view = SimpleNamespace(kwargs=request.parser_context["kwargs"])
        assert DBManagePermission().instance_biz_id_getter(request, view) == [2]

    def test_list_body_with_url_kwargs(self):
        request = _request(url_kwargs={"bk_biz_id": 1}, data=[{"bk_biz_id": 2}])
        view = SimpleNamespace(kwargs=request.parser_context["kwargs"])
        assert DBManagePermission().instance_biz_id_getter(request, view) == [1]

    def test_explicit_biz_id(self):
        request = _request(url_kwargs={"bk_biz_id": 1})
        view = SimpleNamespace(kwargs=request.parser_context["kwargs"])
        assert DBManagePermission(bk_biz_id=3).instance_biz_id_getter(request, view) == [3]


class TestAccountPermission:
    @pytest.mark.parametrize("method,action", [("get", "list_account_rules"), ("post", "create_account")])
    def test_reject_biz_id_mismatch(self, method, action):
        request = _request(method, url_kwargs={"bk_biz_id": 1}, data={"bk_biz_id": 2})
        perm = AccountPermission(account_type="mysql", view_action=action)
        with pytest.raises(PermissionDenied):
            perm.instance_id_getter(request, None)

    def test_use_param_biz_id_when_consistent(self):
        request = _request(url_kwargs={"bk_biz_id": 1}, data={"bk_biz_id": "1", "account_type": "mysql"})
        perm = AccountPermission(account_type="mysql", view_action="create_account")
        assert perm.instance_id_getter(request, None) == ["1"]
        assert perm.actions == [ActionEnum.MYSQL_PRIV_MANAGE]

    @pytest.mark.parametrize("account_type", [None, "unknown"])
    def test_invalid_account_type_raise(self, account_type):
        request = _request(url_kwargs={"bk_biz_id": 1})
        perm = AccountPermission(account_type=account_type, view_action="create_account")
        with pytest.raises(ActionNotExistError):
            perm.instance_id_getter(request, None)
