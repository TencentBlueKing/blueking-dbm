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

import io
import json
import traceback
from unittest.mock import Mock, patch

import pytest
import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import resolve
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from backend.bk_web.viewsets import ExternalProxyViewSet
from backend.core.storages.exceptions import TemporaryUploadError
from backend.core.storages.handlers import StorageHandler
from backend.core.storages.storage import MyBKGenericRepoClient
from backend.core.storages.views import StorageViewSet
from backend.utils.http import SizedStream

PROJECT = "system.bkdbm"
REPO = "bkdbm"
FILE_PATH = "mysql/sqlfile/100711/96964_1796097746487_645282/30.47.87.223_SELECT_2026-09-18_11-39-42.sql"
TOKEN = "0123456789abcdef0123456789abcdef"
UPLOAD_URL = f"/apis/core/storage/generic/temporary/upload/{PROJECT}/{REPO}/{FILE_PATH}"
CONTENT = b"SELECT 1;\n"
BKREPO_SUCCESS = {"code": 0, "message": None, "data": {"fullPath": f"/{FILE_PATH}"}}


def build_bkrepo_response(status_code=200, body=None):
    resp = Mock()
    resp.ok = status_code < 400
    resp.status_code = status_code
    resp.headers = {"Content-Type": "application/json"}
    resp.content = json.dumps(body or BKREPO_SUCCESS).encode()
    return resp


def build_handler(bkrepo_response=None):
    storage = Mock()
    storage.client.project = PROJECT
    storage.client.bucket = REPO
    storage.client.temporary_upload.return_value = bkrepo_response or build_bkrepo_response()
    return StorageHandler(storage=storage), storage


class TestSizedStream:
    def test_requests_send_content_length_instead_of_chunked(self):
        prepared = requests.Request("PUT", "http://bkrepo.com", data=SizedStream(io.BytesIO(CONTENT), len(CONTENT)))
        prepared = prepared.prepare()

        assert prepared.headers["Content-Length"] == str(len(CONTENT))
        assert "Transfer-Encoding" not in prepared.headers
        assert "Content-Type" not in prepared.headers
        assert prepared.body.read() == CONTENT


class TestClientTemporaryUpload:
    @patch("backend.core.storages.storage.requests.put")
    def test_upload_with_token_only(self, mock_put):
        client = MyBKGenericRepoClient(
            bucket=REPO, project=PROJECT, username="admin", password="password", endpoint_url="http://bkrepo.com/"
        )
        mock_put.return_value = build_bkrepo_response()

        with patch.object(client, "get_client") as mock_get_client:
            client.temporary_upload(path=f"/{FILE_PATH}", token=TOKEN, content=CONTENT)
            mock_get_client.assert_not_called()

        args, kwargs = mock_put.call_args
        assert args[0] == f"http://bkrepo.com/generic/temporary/upload/{PROJECT}/{REPO}/{FILE_PATH}"
        assert kwargs["params"] == {"token": TOKEN}
        assert kwargs["data"] == CONTENT
        assert kwargs["headers"] == {"X-BKREPO-OVERWRITE": "true"}
        assert "auth" not in kwargs


class TestHandlerTemporaryUpload:
    def test_passthrough_bkrepo_response(self):
        handler, storage = build_handler()

        resp = handler.temporary_upload(project=PROJECT, repo=REPO, path=FILE_PATH, token=TOKEN, content=CONTENT)

        assert resp.status_code == 200
        assert json.loads(resp.content) == BKREPO_SUCCESS
        storage.client.temporary_upload.assert_called_once_with(path=FILE_PATH, token=TOKEN, content=CONTENT)

    @pytest.mark.parametrize("status_code", [401, 403])
    def test_bkrepo_reject_status_kept(self, status_code):
        handler, _ = build_handler(build_bkrepo_response(status_code=status_code, body={"code": 250103}))

        resp = handler.temporary_upload(project=PROJECT, repo=REPO, path=FILE_PATH, token="forged", content=CONTENT)

        assert resp.status_code == status_code

    @pytest.mark.parametrize(
        "project,repo,path",
        [
            ("other.project", REPO, FILE_PATH),
            (PROJECT, "other-repo", FILE_PATH),
            (PROJECT, REPO, "mysql/sqlfile/../../secret"),
        ],
    )
    def test_invalid_target_rejected_before_request(self, project, repo, path):
        handler, storage = build_handler()

        with pytest.raises(TemporaryUploadError):
            handler.temporary_upload(project=project, repo=repo, path=path, token=TOKEN, content=CONTENT)
        storage.client.temporary_upload.assert_not_called()

    def test_request_exception_hides_token(self):
        handler, storage = build_handler()
        storage.client.temporary_upload.side_effect = requests.ConnectionError(f"http://bkrepo.com?token={TOKEN}")

        with pytest.raises(TemporaryUploadError) as exc_info:
            handler.temporary_upload(project=PROJECT, repo=REPO, path=FILE_PATH, token=TOKEN, content=CONTENT)

        assert TOKEN not in "".join(traceback.format_exception(exc_info.value))


class TestTemporaryUploadRouting:
    def test_resolve_without_trailing_slash_and_keep_extension(self):
        match = resolve(UPLOAD_URL)

        assert match.func.cls is StorageViewSet
        assert match.func.actions["put"] == "temporary_upload"
        assert match.kwargs == {"project": PROJECT, "repo": REPO, "path": FILE_PATH}


@pytest.mark.django_db
class TestTemporaryUploadView:
    @pytest.fixture(autouse=True)
    def set_empty_middleware(self):
        with patch.object(settings, "MIDDLEWARE", []):
            yield

    @pytest.fixture
    def storage(self):
        handler, storage = build_handler()
        storage.client.temporary_upload.side_effect = lambda path, token, content: (
            content.read(),
            build_bkrepo_response(),
        )[1]
        with patch("backend.core.storages.views.StorageHandler", return_value=handler):
            yield storage

    @pytest.fixture
    def api_client(self):
        user, _ = get_user_model().objects.get_or_create(username="admin")
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def test_upload_with_token(self, api_client, storage):
        resp = api_client.put(f"{UPLOAD_URL}?token={TOKEN}", data=CONTENT, content_type="application/octet-stream")

        assert resp.status_code == 200
        assert json.loads(resp.content) == BKREPO_SUCCESS
        kwargs = storage.client.temporary_upload.call_args.kwargs
        assert kwargs["path"] == FILE_PATH
        assert kwargs["token"] == TOKEN
        assert len(kwargs["content"]) == len(CONTENT)

    def test_upload_error_not_200(self, api_client, storage):
        storage.client.temporary_upload.side_effect = requests.Timeout()

        resp = api_client.put(f"{UPLOAD_URL}?token={TOKEN}", data=CONTENT, content_type="application/octet-stream")

        assert resp.status_code == 400
        assert resp.json()["result"] is False


@pytest.mark.django_db
class TestExternalProxyTemporaryUpload:
    PROXY_PATH = f"/external{UPLOAD_URL}"

    def build_request(self):
        request = APIRequestFactory().put(
            f"{self.PROXY_PATH}?token={TOKEN}", data=CONTENT, content_type="application/octet-stream"
        )
        user, _ = get_user_model().objects.get_or_create(username="admin")
        force_authenticate(request, user=user)
        view = ExternalProxyViewSet.as_view({"put": "external_proxy"})
        return view, request

    @pytest.mark.parametrize("status_code", [200, 401])
    @patch("backend.bk_web.viewsets.DBConsoleApi")
    def test_forward_raw_body_and_keep_status(self, mock_api, status_code):
        received = {}

        def fake_put(url_path, params, headers):
            received["url_path"] = url_path
            received["content"] = params["content"].read()
            received["length"] = len(params["content"])
            return build_bkrepo_response(status_code=status_code)

        mock_api.put.side_effect = fake_put
        view, request = self.build_request()

        resp = view(request, path=UPLOAD_URL.lstrip("/"))

        assert resp.status_code == status_code
        assert received == {
            "url_path": f"{UPLOAD_URL.lstrip('/')}?token={TOKEN}",
            "content": CONTENT,
            "length": len(CONTENT),
        }
