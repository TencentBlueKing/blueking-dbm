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

from backend.db_meta.api.cloud_region import resolve_cluster_location, resolve_logical_city, resolve_zone_list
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


@pytest.fixture
def zone_machines(njnz_machine):
    """同一集群的三台机器，分布在两个园区"""
    return [
        Machine.objects.create(
            ip=f"127.0.1.{index}",
            bk_biz_id=1,
            bk_host_id=990020 + index,
            machine_type=MachineType.BACKEND.value,
            bk_city=njnz_machine.bk_city,
            bk_cloud_id=0,
            bk_cloud_zone=zone,
            bk_sub_zone_id=zone_id,
        )
        for index, (zone, zone_id) in enumerate(
            [("ap-nanjing-1", 1001), ("ap-nanjing-2", 1002), ("ap-nanjing-2", 1002)], start=1
        )
    ]


def test_zone_list_empty_when_location_random():
    """可用区随机/跨园区：不限定园区"""
    assert resolve_zone_list([{"sub_zone_id": 1001}]) == []


def test_zone_list_follows_machines_for_cloud_zones(zone_machines):
    """指定云可用区：机器落在哪些园区就记哪些，去重"""
    assert resolve_zone_list(zone_machines, cloud_zone_list=["ap-nanjing-1", "ap-nanjing-2"]) == [1001, 1002]


def test_zone_list_single_cloud_zone_equals_specified_sub_zone():
    """只选一个可用区等价于指定园区：任取一台机器的园区，不做去重"""
    machines = [{"sub_zone_id": 1002}, {"sub_zone_id": 1002}]
    assert resolve_zone_list(machines, cloud_zone_list=["ap-nanjing-2"]) == [1002]


def test_zone_list_accepts_nodes_dict():
    """db_meta 里能直接拿 ticket_data["nodes"] 的机器信息"""
    nodes = [{"sub_zone_id": 1001}, {"sub_zone_id": 1002}]
    assert resolve_zone_list(nodes, cloud_zone_list=["ap-nanjing-1", "ap-nanjing-2"]) == [1001, 1002]


def test_zone_list_without_machines_returns_empty():
    assert resolve_zone_list(None, cloud_zone_list=["ap-nanjing-1"]) == []


def test_resolve_cluster_location_keeps_legacy_when_cloud_omitted():
    """没传云字段时保留调用方的城市和园区，避免旧入口把存量值写丢"""
    assert resolve_cluster_location(region="广州", zone_list=[11]) == {
        "bk_cloud_region": "",
        "cloud_zone_list": [],
        "region": "广州",
        "zone_list": [11],
    }


def test_resolve_cluster_location_backfills_from_machines(njnz_machine):
    """传了云地域和云可用区时写入云字段，并用机器回填旧的 region / zone_list"""
    machines = [
        Machine.objects.create(
            ip="127.0.0.2",
            bk_biz_id=1,
            bk_host_id=990031,
            machine_type=MachineType.BACKEND.value,
            bk_city=njnz_machine.bk_city,
            bk_cloud_id=0,
            bk_cloud_zone="ap-nanjing-1",
            bk_sub_zone_id=2001,
        ),
        Machine.objects.create(
            ip="127.0.0.3",
            bk_biz_id=1,
            bk_host_id=990032,
            machine_type=MachineType.BACKEND.value,
            bk_city=njnz_machine.bk_city,
            bk_cloud_id=0,
            bk_cloud_zone="ap-nanjing-2",
            bk_sub_zone_id=2002,
        ),
    ]
    location = resolve_cluster_location(
        bk_cloud_region="ap-nanjing",
        cloud_zone_list=["ap-nanjing-1", "ap-nanjing-2", ""],
        machines=machines,
        region="should-not-keep",
        zone_list=[9],
    )
    assert location["bk_cloud_region"] == "ap-nanjing"
    assert location["cloud_zone_list"] == ["ap-nanjing-1", "ap-nanjing-2"]
    assert location["region"] == "测试-南京"
    assert location["zone_list"] == [2001, 2002]


def test_resolve_cluster_location_keeps_region_when_city_missing():
    """机器还没有逻辑城市时，不把原来的 region 覆盖成空串"""
    location = resolve_cluster_location(
        bk_cloud_region="ap-nanjing",
        cloud_zone_list=[],
        machines=[],
        region="广州",
        zone_list=[11],
    )
    assert location["bk_cloud_region"] == "ap-nanjing"
    assert location["region"] == "广州"
    assert location["zone_list"] == []


def test_resolve_cluster_location_infers_default_region_from_machines():
    """部署选了 default 时，不把 default 写入 bk_cloud_region，改从机器反推"""
    location = resolve_cluster_location(
        bk_cloud_region="default",
        cloud_zone_list=[],
        machines=[{"bk_cloud_region": "default"}, {"bk_cloud_region": "ap-nanjing"}],
    )
    assert location["bk_cloud_region"] == "ap-nanjing"
    assert location["region"] == "default"


def test_resolve_cluster_location_leaves_default_region_empty_without_machine_region():
    """机器上也没有真实云地域时，bk_cloud_region 留空"""
    location = resolve_cluster_location(
        bk_cloud_region="default",
        cloud_zone_list=[],
        machines=[{"bk_cloud_region": ""}],
    )
    assert location["bk_cloud_region"] == ""
