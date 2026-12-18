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
from backend.configuration.models import DBAdministrator
from backend.db_dirty.constants import PoolType
from backend.db_dirty.models import DirtyMachine
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Machine

pytestmark = pytest.mark.django_db

TASK_MODULE = "backend.db_periodic_task.local_tasks.update_host_property"


def test_update_host_property_syncs_dirty_machine_cloud_fields():
    from backend.db_periodic_task.local_tasks.update_host_property import update_host_property

    DirtyMachine.objects.create(bk_host_id=10001, bk_cloud_id=0, ip="1.1.1.1", pool=PoolType.Resource)
    events = {
        "bk_watched": True,
        "bk_events": [
            {
                "bk_cursor": "cursor-1",
                "bk_detail": {
                    "bk_host_id": 10001,
                    "bk_os_name": "tlinux",
                    "bk_cloud_region": "ap-shanghai",
                    "bk_cloud_zone": "ap-shanghai-2",
                },
            }
        ],
    }

    with patch(f"{TASK_MODULE}.cache") as mock_cache, patch(
        f"{TASK_MODULE}.CCApi.check_host_event", return_value=events
    ) as mock_check_host_event:
        mock_cache.get.return_value = None
        update_host_property()

    bk_fields = mock_check_host_event.call_args.args[0]["bk_fields"]
    assert "bk_cloud_region" in bk_fields
    assert "bk_cloud_zone" in bk_fields
    dirty = DirtyMachine.objects.get(bk_host_id=10001)
    assert dirty.os_name == "tlinux"
    assert dirty.bk_cloud_region == "ap-shanghai"
    assert dirty.bk_cloud_zone == "ap-shanghai-2"


def test_full_sync_uses_50_minute_window():
    from backend.db_periodic_task.local_tasks.update_host_property import update_all_host_property

    Machine.objects.create(bk_host_id=1, ip="127.0.0.1", bk_city_id=1)
    with (
        patch(f"{TASK_MODULE}.calculate_countdown", return_value=0) as countdown,
        patch(f"{TASK_MODULE}.update_machine_field.apply_async") as enqueue,
    ):
        update_all_host_property()
    countdown.assert_called_once_with(count=1, index=0, duration=50 * 60)
    enqueue.assert_called_once_with(kwargs={"bk_host_ids": [1]}, countdown=0)


def test_full_sync_repairs_only_drifted_operators():
    from backend.db_periodic_task.local_tasks.update_host_property import update_machine_field

    DBAdministrator.objects.create(bk_biz_id=PLAT_BIZ_ID, db_type=DBType.Redis, users=["platform"])
    DBAdministrator.objects.create(bk_biz_id=101, db_type=DBType.Redis, users=["a", "b"])
    DBAdministrator.objects.create(bk_biz_id=103, db_type=DBType.Redis, users=[])
    hosts = []
    for host_id, biz_id, cluster_type in [
        (1, 101, ClusterType.RedisCluster),
        (2, 101, ClusterType.TendisTwemproxyRedisInstance),
        (3, 102, ClusterType.RedisInstance),
        (4, 103, ClusterType.RedisInstance),
        (5, 101, ClusterType.TenDBHA),
        (6, 101, "unknown"),
    ]:
        Machine.objects.create(
            bk_host_id=host_id,
            ip=f"127.0.0.{host_id}",
            bk_city_id=1,
            bk_rack_id=42,
            bk_biz_id=biz_id,
            cluster_type=cluster_type,
        )
        hosts.append(
            {
                "bk_host_id": host_id,
                "bk_os_name": "tlinux",
                "rack_id": "",
                "operator": "a",
                "bk_bak_operator": "b" if host_id == 2 else "old",
            }
        )

    with (
        patch.object(CCApi, "list_hosts_without_biz", return_value={"info": hosts}) as query,
        patch.object(CCApi, "batch_update_host") as update,
    ):
        update_machine_field([host["bk_host_id"] for host in hosts])

    query.assert_called_once()
    assert {"operator", "bk_bak_operator"} <= set(query.call_args.args[0]["fields"])
    machine = Machine.objects.get(bk_host_id=1)
    assert machine.bk_os_name == "tlinux"
    assert machine.bk_city_id == 1
    assert machine.bk_rack_id == 0
    update.assert_called_once_with(
        {
            "update": [
                {"bk_host_id": 1, "properties": {"operator": "a", "bk_bak_operator": "b"}},
                {"bk_host_id": 3, "properties": {"operator": "platform", "bk_bak_operator": "platform"}},
                {"bk_host_id": 4, "properties": {"operator": "platform", "bk_bak_operator": "platform"}},
            ]
        },
        use_admin=True,
    )

    # 下一轮读到校正后的值，不应再产生 CMDB 写请求。
    hosts[0]["bk_bak_operator"] = "b"
    hosts[2].update(operator="platform", bk_bak_operator="platform")
    hosts[3].update(operator="platform", bk_bak_operator="platform")
    with (
        patch.object(CCApi, "list_hosts_without_biz", return_value={"info": hosts}),
        patch.object(CCApi, "batch_update_host") as update,
    ):
        update_machine_field([host["bk_host_id"] for host in hosts])
        update.assert_not_called()
