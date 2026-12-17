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

from backend.components import CCApi
from backend.configuration.constants import PLAT_BIZ_ID, DBType
from backend.configuration.handlers.dba import DBAdministratorHandler
from backend.configuration.models import DBAdministrator
from backend.configuration.tasks.host_operators import sync_host_operators
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Machine
from backend.exceptions import ApiError
from backend.flow.utils.cc_manage import CcManage

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("users, expected", [(["a", "b", "c"], False), (["b", "a"], True), ([], True)])
def test_enqueue_only_for_primary_or_standby(users, expected):
    DBAdministrator.objects.create(bk_biz_id=101, db_type=DBType.Redis, users=["a", "b"])
    with (
        patch("backend.db_monitor.tasks.update_dba_notice_group.apply_async"),
        patch("backend.iam_app.tasks.sync_dba_role.apply_async"),
        patch.object(sync_host_operators, "apply_async") as enqueue,
        patch.object(CCApi, "batch_update_host") as update,
    ):
        DBAdministratorHandler.upsert_biz_admins(101, [{"db_type": DBType.Redis.value, "users": users}])
        if expected:
            enqueue.assert_called_once_with(kwargs={"bk_biz_id": 101, "db_type": DBType.Redis.value})
        else:
            enqueue.assert_not_called()
        update.assert_not_called()


def test_cleared_business_inherits_current_platform_operators():
    DBAdministrator.objects.create(bk_biz_id=101, db_type=DBType.Redis, users=[])
    Machine.objects.create(
        bk_host_id=1, ip="127.0.0.1", bk_city_id=1, bk_biz_id=101, cluster_type=ClusterType.RedisInstance
    )
    with patch.object(CCApi, "batch_update_host") as update:
        sync_host_operators(101, DBType.Redis.value)
        update.assert_not_called()
        DBAdministrator.objects.create(bk_biz_id=PLAT_BIZ_ID, db_type=DBType.Redis, users=["primary", "standby"])
        for biz_id in (101, PLAT_BIZ_ID):
            sync_host_operators(biz_id, DBType.Redis.value)
            update.assert_called_once_with(
                {"update": [{"bk_host_id": 1, "properties": {"operator": "primary", "bk_bak_operator": "standby"}}]},
                use_admin=True,
            )
            update.reset_mock()


def test_host_transfer_uses_platform_when_business_admins_cleared():
    DBAdministrator.objects.create(bk_biz_id=101, db_type=DBType.Redis, users=[])
    DBAdministrator.objects.create(bk_biz_id=PLAT_BIZ_ID, db_type=DBType.Redis, users=["a", "b"])
    Machine.objects.create(
        bk_host_id=1, ip="127.0.0.1", bk_city_id=1, bk_biz_id=101, cluster_type=ClusterType.RedisInstance
    )
    with (
        patch("backend.flow.utils.cc_manage.BizSettings.get_exact_hosting_biz", return_value=101),
        patch("backend.flow.utils.cc_manage.Services.init_cc_dbm_meta"),
        patch("backend.flow.utils.cc_manage.BKBaseApi.report_dbm_host_dimensions"),
        patch.object(CCApi, "batch_update_host") as update,
    ):
        CcManage(101, ClusterType.RedisInstance).update_host_properties([1])
    properties = update.call_args.args[0]["update"][0]["properties"]
    assert (properties["operator"], properties["bk_bak_operator"]) == ("a", "b")


def test_sync_host_operators_scopes_and_batches(django_assert_num_queries):
    DBAdministrator.objects.create(bk_biz_id=101, db_type=DBType.Redis, users=["a", "b", "c"])
    DBAdministrator.objects.create(bk_biz_id=PLAT_BIZ_ID, db_type=DBType.Redis, users=["platform"])
    Machine.objects.bulk_create(
        [
            Machine(
                bk_host_id=i,
                ip=f"127.0.0.{i}",
                bk_city_id=1,
                bk_biz_id=102 if i == 4 else 101,
                cluster_type=ClusterType.TenDBHA if i == 5 else ClusterType.RedisInstance,
            )
            for i in range(1, 6)
        ]
    )
    with (
        patch.object(CCApi, "batch_update_host") as update,
        patch("backend.configuration.tasks.host_operators.HOST_BATCH_SIZE", 2),
    ):
        with django_assert_num_queries(2):
            sync_host_operators(101, DBType.Redis.value)
        batches = [call.args[0]["update"] for call in update.call_args_list]
        assert [len(batch) for batch in batches] == [2, 1]
        assert sorted(item["bk_host_id"] for batch in batches for item in batch) == [1, 2, 3]
        assert all(
            item["properties"] == {"operator": "a", "bk_bak_operator": "b"} for batch in batches for item in batch
        )
        update.reset_mock()
        sync_host_operators(PLAT_BIZ_ID, DBType.Redis.value)
        update.assert_called_once_with(
            {"update": [{"bk_host_id": 4, "properties": {"operator": "platform", "bk_bak_operator": "platform"}}]},
            use_admin=True,
        )


def test_sync_host_operators_retries_failed_batch():
    DBAdministrator.objects.create(bk_biz_id=101, db_type=DBType.Redis, users=["a"])
    for i in (1, 2):
        Machine.objects.create(
            bk_host_id=i, ip=f"127.0.0.{i}", bk_city_id=1, bk_biz_id=101, cluster_type=ClusterType.RedisCluster
        )
    with (
        patch("backend.configuration.tasks.host_operators.HOST_BATCH_SIZE", 1),
        patch.object(CCApi, "batch_update_host", side_effect=[ApiError("CMDB error"), None]) as update,
        patch.object(sync_host_operators, "retry", side_effect=ApiError("retry")) as retry,
        pytest.raises(ApiError),
    ):
        sync_host_operators(101, DBType.Redis.value)
    assert update.call_count == 2
    retry.assert_called_once()
