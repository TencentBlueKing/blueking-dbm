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
import pytest

from backend.db_meta.api.cloud_region import resolve_logical_city
from backend.db_meta.enums import MachineType
from backend.db_meta.models import Machine
from backend.db_meta.models.city_map import BKCity, LogicalCity

pytestmark = pytest.mark.django_db


@pytest.fixture
def njnz_machine():
    """南京逻辑城下的一台机器"""
    city = LogicalCity.objects.create(name="测试-南京")
    bk_city = BKCity.objects.create(bk_idc_city_id=99001, bk_idc_city_name="测试-南京", logical_city=city)
    return Machine.objects.create(
        ip="127.0.0.1",
        bk_biz_id=1,
        bk_host_id=990011,
        machine_type=MachineType.BACKEND.value,
        bk_city=bk_city,
        bk_cloud_id=0,
    )


def test_random_region_returns_default(njnz_machine):
    """地域选随机时，region 直接写 default，不去查机器"""
    assert resolve_logical_city("default", njnz_machine) == "default"


def test_region_uses_machine_logical_city(njnz_machine):
    """地域是真实云地域时，城市取机器的逻辑城市"""
    assert resolve_logical_city("ap-nanjing", njnz_machine) == "测试-南京"


def test_accepts_machine_iterable(njnz_machine):
    """传列表/查询集都行，取第一台机器的逻辑城市"""
    assert resolve_logical_city("ap-nanjing", [njnz_machine]) == "测试-南京"
    assert resolve_logical_city("ap-nanjing", Machine.objects.filter(bk_host_id=990011)) == "测试-南京"


def test_without_machine_returns_empty(njnz_machine):
    """拿不到机器时返回空串，由调用方决定是否留空"""
    assert resolve_logical_city("ap-nanjing") == ""
    assert resolve_logical_city("ap-nanjing", []) == ""
