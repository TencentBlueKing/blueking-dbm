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
from datetime import datetime, timezone

from backend.db_services.redis.redis_dts.models import TbTendisDtsTask, dts_task_format_time
from backend.db_services.redis.redis_dts.models.tb_tendis_dts_task import db_wallclock_as_local


def test_update_time_wallclock_is_beijing_time():
    """库里存北京时间墙钟 13:18:31，Django 按 UTC 读出，展示时应还原为 13:18:31+08:00"""
    read_from_db = datetime(2026, 12, 3, 13, 18, 31, tzinfo=timezone.utc)
    task = TbTendisDtsTask(create_time=read_from_db, update_time=read_from_db)

    json_data = {}
    dts_task_format_time(json_data, task)

    assert json_data["update_time"] == "2026-12-03T13:18:31+08:00"


def test_create_time_is_not_shifted():
    """create_time 由 Django 写入，仍按 UTC 转东八区，不受 update_time 修正影响"""
    read_from_db = datetime(2026, 12, 3, 13, 18, 31, tzinfo=timezone.utc)
    task = TbTendisDtsTask(create_time=read_from_db, update_time=read_from_db)

    json_data = {}
    dts_task_format_time(json_data, task)

    assert json_data["create_time"] == "2026-12-03T21:18:31+08:00"


def test_db_wallclock_as_local_empty():
    assert db_wallclock_as_local(None) is None
