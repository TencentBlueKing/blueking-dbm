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
from unittest.mock import MagicMock, patch

import pytest
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework.views import exception_handler

from backend.db_services.taskflow.stuck_doctor_types import SAFE_RECOVERY_KINDS
from backend.db_services.taskflow.views.doctor import StuckDoctorViewSet


def call(action, data, admin=True):
    request = APIRequestFactory().post("/", data, format="json")
    force_authenticate(request, user=SimpleNamespace(is_authenticated=True, is_superuser=admin, username="operator"))
    with patch.object(StuckDoctorViewSet, "get_exception_handler", return_value=exception_handler):
        # 路由器会将 action 的参数类注入视图，直接构造视图时也要保留该行为。
        serializer = getattr(StuckDoctorViewSet, action).kwargs.get(
            "serializer_class", StuckDoctorViewSet.serializer_class
        )
        return StuckDoctorViewSet.as_view({"post": action}, serializer_class=serializer)(request)


@pytest.mark.parametrize("action", ["diagnose", "summary", "recover", "scan", "recover_all", "check_dup"])
def test_all_endpoints_require_superuser(action):
    with patch("backend.db_services.taskflow.views.doctor.StuckFlowDoctor") as service:
        assert call(action, {}, admin=False).status_code == 403
        service.assert_not_called()


@pytest.mark.parametrize(
    "action,data",
    [
        ("diagnose", {}),
        ("recover", {"any_id": "root", "kinds": ["forced_fail"]}),
        ("recover", {"any_id": "root", "stuck_seconds": 1}),
        ("scan", {"start": "bad", "end": "bad"}),
        ("scan", {"start": "2026-11-11 04:00", "end": "2026-11-11 03:00"}),
        ("recover_all", {"root_ids": []}),
        ("recover_all", {"root_ids": ["root"] * 101}),
    ],
)
def test_invalid_parameters_do_not_call_service(action, data):
    with patch("backend.db_services.taskflow.views.doctor.StuckFlowDoctor") as service:
        assert call(action, data).status_code == 400
        service.assert_not_called()


def test_recover_defaults_to_preview():
    with patch("backend.db_services.taskflow.views.doctor.StuckFlowDoctor") as service:
        service.return_value.recover.return_value.to_dict.return_value = {"dry_run": True}
        response = call("recover", {"any_id": "node"})
        assert response.status_code == 200
        service.return_value.recover.assert_called_once_with("node", True, SAFE_RECOVERY_KINDS)


def test_summary_groups_verdicts():
    with patch("backend.db_services.taskflow.views.doctor.StuckFlowDoctor") as service:
        service.return_value.summary.return_value = [dict(action=None, verdict="需人工确认")] * 2
        assert call("summary", {"any_id": "node"}).data["groups"][0]["count"] == 2


def test_batch_plan_is_generated_by_service():
    with patch("backend.db_services.taskflow.views.doctor.StuckFlowDoctor") as service:
        service.return_value.diagnose.return_value = [dict(action=("forced_fail", 1, "node", "root"))]
        report = MagicMock()
        report.to_dict.return_value = {"skipped_unsafe": True}
        service.return_value.recover_all.return_value = {"root": report}
        response = call("recover_all", {"root_ids": ["root", "root"]})
        assert response.data["root"]["skipped_unsafe"]
        service.return_value.diagnose.assert_called_once_with("root")
        assert service.return_value.recover_all.call_args.args[0] == {"root": {"forced_fail": 1}}


def test_routes():
    from django.urls import resolve

    for name in ("diagnose", "summary", "recover", "scan", "recover_all", "check_dup"):
        assert resolve(f"/apis/taskflow/doctor/{name}/").func.actions["post"] == name
