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
from unittest.mock import MagicMock, patch

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import resolve
from rest_framework.test import APIClient

from backend.db_meta.enums import ClusterType, DestroyedStatus
from backend.db_services.redis.rollback.models import TbTendisRollbackTasks
from backend.db_services.redis.rollback.views import BackupBatchViewSet, RollbackViewSet
from backend.iam_app.handlers.drf_perm.base import DBManagePermission

BIZ_ID = 3
ROLLBACK_ROOT = "/apis/redis/bizs/{}/rollback/".format(BIZ_ID)


@pytest.mark.parametrize(
    "path, method, view_cls, action",
    [
        (ROLLBACK_ROOT, "get", RollbackViewSet, "list"),
        (ROLLBACK_ROOT + "12/", "get", RollbackViewSet, "retrieve"),
        (ROLLBACK_ROOT + "check_time/", "post", RollbackViewSet, "check_time"),
        (ROLLBACK_ROOT + "batches/list_batches/", "post", BackupBatchViewSet, "list_batches"),
        (ROLLBACK_ROOT + "batches/batch_details/", "post", BackupBatchViewSet, "batch_details"),
        (ROLLBACK_ROOT + "batches/precheck/", "post", BackupBatchViewSet, "precheck"),
        (ROLLBACK_ROOT + "batches/shard_route/", "post", BackupBatchViewSet, "shard_route"),
    ],
)
def test_rollback_routes_resolve_to_expected_views(path, method, view_cls, action):
    func = resolve(path).func
    assert getattr(func, "cls", None) is view_cls
    assert func.actions.get(method) == action


def _create_task(bk_biz_id=BIZ_ID):
    return TbTendisRollbackTasks.objects.create(
        creator="admin",
        related_rollback_bill_id=1,
        bk_biz_id=bk_biz_id,
        bk_cloud_id=0,
        prod_cluster_type=ClusterType.TendisRedisInstance.value,
        prod_cluster="ins.test.db",
        prod_cluster_id=1,
        prod_instance_range=["1.1.1.1:30000"],
        temp_cluster_type=ClusterType.TendisRedisInstance.value,
        temp_instance_range=["2.2.2.2:30000"],
        temp_cluster_proxy="2.2.2.2:30000",
        prod_temp_instance_pairs=[["1.1.1.1:30000", "2.2.2.2:30000"]],
        host_count=1,
        recovery_time_point="2026-01-01T00:00:00+08:00",
        status=2,
        destroyed_status=DestroyedStatus.NOT_DESTROYED,
    )


def _get(path, params=None):
    user, _ = get_user_model().objects.get_or_create(username="admin")
    client = APIClient()
    client.force_authenticate(user=user)
    with patch.object(settings, "MIDDLEWARE", []), patch.object(RollbackViewSet, "get_permissions", return_value=[]):
        return client.get(path, params)


@pytest.mark.django_db
def test_rollback_list_returns_results():
    task = _create_task()
    _create_task(bk_biz_id=BIZ_ID + 1)

    response = _get(ROLLBACK_ROOT, {"limit": 20, "offset": 0})

    assert response.status_code == 200
    data = response.json()["data"]
    assert [item["id"] for item in data["results"]] == [task.id]
    assert data["count"] == 1


@pytest.mark.django_db
def test_rollback_retrieve_isolated_by_biz():
    task = _create_task()
    other_biz_task = _create_task(bk_biz_id=BIZ_ID + 1)

    assert _get(f"{ROLLBACK_ROOT}{task.id}/").json()["data"]["id"] == task.id
    response = _get(f"{ROLLBACK_ROOT}{other_biz_task.id}/").json()
    assert response["result"] is False
    assert str(response["code"]).endswith("404")


@pytest.mark.parametrize("action", ["list", "retrieve", "check_time"])
def test_rollback_require_biz_permission(action):
    viewset = RollbackViewSet()
    viewset.request = MagicMock()
    viewset.action = action
    assert any(isinstance(perm, DBManagePermission) for perm in viewset.get_permissions())
