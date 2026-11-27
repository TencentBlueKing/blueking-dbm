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
from unittest.mock import patch

import pytest
from django.conf import settings
from rest_framework.test import APIRequestFactory

from backend.db_proxy.views.jobapi.views import JobApiProxyPassViewSet
from backend.iam_app.handlers.drf_perm.proxypass import ProxyPassPermission

factory = APIRequestFactory()
CLOUD_TOKEN = "cloud-1-token"
APP_TOKEN = f"{settings.APP_CODE}:{settings.APP_TOKEN}"


@pytest.fixture(autouse=True)
def mock_token_and_job():
    with patch.object(ProxyPassPermission, "_ensure_token_verified", return_value=True), patch(
        "backend.db_proxy.views.jobapi.views.JobApi"
    ) as job_api:
        job_api.fast_execute_script.return_value = {}
        job_api.batch_get_job_instance_ip_log.return_value = {}
        job_api.fast_transfer_file.return_value = {}
        yield job_api


def _call(action, data, token=CLOUD_TOKEN, bk_cloud_id=1, internal_call=False):
    request = factory.post(
        f"/apis/proxypass/{action}/", {**data, "db_cloud_token": token, "bk_cloud_id": bk_cloud_id}, format="json"
    )
    if internal_call:
        request.internal_call = True
    method = {
        "fast_execute_script": "fast_execute_script",
        "batch_get_job_instance_ip_log": "get_job_instance_ip_log",
        "fast_transfer_file": "transfer_file",
    }[action]
    initkwargs = getattr(JobApiProxyPassViewSet, method).kwargs
    return JobApiProxyPassViewSet.as_view({"post": method}, **initkwargs)(request)


def _script_data(cloud_id):
    return {
        "ip_list": [{"bk_cloud_id": cloud_id, "ip": "127.0.0.1"}],
        "script_content": "id",
        "script_language": 1,
        "account": "mysql",
        "timeout": 60,
    }


def _ip_log_data(cloud_id):
    return {"job_instance_id": 1, "step_instance_id": 1, "ip_list": [{"bk_cloud_id": cloud_id, "ip": "127.0.0.1"}]}


def _transfer_data(source_cloud_id, target_cloud_id):
    return {
        "source_list": [{"bk_cloud_id": source_cloud_id, "ip": "127.0.0.1", "account": "mysql", "file_list": ["/a"]}],
        "target_account": "mysql",
        "target_dir": "/data",
        "target_ip_list": [{"bk_cloud_id": target_cloud_id, "ip": "127.0.0.2"}],
        "timeout": 60,
    }


class TestJobApiProxyPassCloudBoundary:
    def test_execute_script_same_cloud(self, mock_token_and_job):
        _call("fast_execute_script", _script_data(1))
        mock_token_and_job.fast_execute_script.assert_called_once()

    def test_execute_script_cross_cloud_rejected(self, mock_token_and_job):
        _call("fast_execute_script", _script_data(0))
        mock_token_and_job.fast_execute_script.assert_not_called()

    def test_ip_log_cross_cloud_rejected(self, mock_token_and_job):
        _call("batch_get_job_instance_ip_log", _ip_log_data(0))
        mock_token_and_job.batch_get_job_instance_ip_log.assert_not_called()

    def test_ip_log_same_cloud(self, mock_token_and_job):
        _call("batch_get_job_instance_ip_log", _ip_log_data(1))
        mock_token_and_job.batch_get_job_instance_ip_log.assert_called_once()

    @pytest.mark.parametrize("source_cloud_id, target_cloud_id", [(0, 1), (1, 0)])
    def test_transfer_file_cross_cloud_rejected(self, mock_token_and_job, source_cloud_id, target_cloud_id):
        _call("fast_transfer_file", _transfer_data(source_cloud_id, target_cloud_id))
        mock_token_and_job.fast_transfer_file.assert_not_called()

    def test_transfer_file_same_cloud(self, mock_token_and_job):
        _call("fast_transfer_file", _transfer_data(1, 1))
        mock_token_and_job.fast_transfer_file.assert_called_once()

    def test_app_token_not_bound_to_cloud(self, mock_token_and_job):
        _call("fast_execute_script", _script_data(3), token=APP_TOKEN, bk_cloud_id=0)
        mock_token_and_job.fast_execute_script.assert_called_once()

    def test_internal_call_not_bound_to_cloud(self, mock_token_and_job):
        _call("fast_execute_script", _script_data(3), internal_call=True)
        mock_token_and_job.fast_execute_script.assert_called_once()
