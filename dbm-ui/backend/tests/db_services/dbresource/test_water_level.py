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

from backend.configuration.constants import DBType, SystemSettingsEnum
from backend.configuration.models import SystemSettings
from backend.db_meta.enums import MachineType
from backend.db_meta.enums.comm import SystemTagEnum, TagType
from backend.db_meta.enums.spec import SpecMachineType
from backend.db_meta.models import BKCity, Machine, Spec, Tag
from backend.db_meta.models.city_map import BKSubzone
from backend.db_services.dbresource.handlers import ResourceHandler

pytestmark = pytest.mark.django_db

SPEC_ID = 8301
OS_NAME = "tlinux 3.2"


def _make_spec() -> Spec:
    spec = Spec.objects.create(
        spec_id=SPEC_ID,
        spec_name="water-level",
        spec_cluster_type=DBType.MySQL.value,
        spec_machine_type=SpecMachineType.BACKEND.value,
        cpu={"max": 8, "min": 8},
        mem={"max": 32, "min": 32},
        storage_spec=[{"min": 100, "max": 500, "type": "ALL", "mount_point": "/data"}],
        device_class=["S5"],
        enable=True,
    )
    tag = Tag.objects.create(key=SystemTagEnum.REPLENISH.value, value="replenish", type=TagType.CLUSTER.value)
    spec.tags.add(tag)
    return spec


def _make_machine(host_id: int, sub_zone: str, cloud_zone: str) -> Machine:
    return Machine.objects.create(
        ip=f"127.0.0.{host_id}",
        bk_biz_id=1,
        bk_host_id=host_id,
        machine_type=MachineType.BACKEND.value,
        bk_city=BKCity.objects.get(bk_idc_city_name="上海"),
        bk_os_name=OS_NAME,
        bk_sub_zone=sub_zone,
        bk_cloud_zone=cloud_zone,
        spec_id=SPEC_ID,
        bk_cloud_id=0,
    )


def _make_subzone(name: str, cloud_zone: str):
    BKSubzone.objects.create(
        bk_sub_zone=name,
        bk_city=BKCity.objects.get(bk_idc_city_name="上海"),
        bk_cloud_region="ap-shanghai",
        bk_cloud_zone=cloud_zone,
    )


@pytest.fixture
def water_level_env():
    """两个园区落在同一可用区，另有一个可用区和一台没有可用区的机器"""
    _make_spec()
    _make_subzone("上海-一区", "ap-shanghai-1")
    _make_subzone("上海-二区", "ap-shanghai-1")
    _make_subzone("上海-三区", "ap-shanghai-2")

    _make_machine(1, "上海-一区", "ap-shanghai-1")
    _make_machine(2, "上海-二区", "ap-shanghai-1")
    _make_machine(3, "上海-三区", "ap-shanghai-2")
    _make_machine(4, "上海-一区", "")

    return [
        {"spec_id": SPEC_ID, "city": "上海", "sub_zone": "上海-一区", "os_name_origin": OS_NAME, "count": 1},
        {"spec_id": SPEC_ID, "city": "上海", "sub_zone": "上海-二区", "os_name_origin": OS_NAME, "count": 2},
        # 园区没登记云可用区，无法归到任何可用区
        {"spec_id": SPEC_ID, "city": "上海", "sub_zone": "上海-九区", "os_name_origin": OS_NAME, "count": 5},
    ]


@pytest.fixture
def replenish_env(water_level_env):
    with patch(
        "backend.db_services.dbresource.handlers.DBResourceApi.water_level", return_value={"data": water_level_env}
    ):
        yield ResourceHandler.calc_resource_water_level(need_replenish=False)


def calc_with_excluded_region(pool_water_level, excluded_region):
    """按给定的补货排除地域配置跑一次水位计算"""

    def fake_setting_value(name, default=None):
        if name == SystemSettingsEnum.REPLENISH_EXCLUDED_CITY:
            return excluded_region
        return default

    with patch(
        "backend.db_services.dbresource.handlers.DBResourceApi.water_level", return_value={"data": pool_water_level}
    ), patch.object(SystemSettings, "get_setting_value", side_effect=fake_setting_value):
        return ResourceHandler.calc_resource_water_level(need_replenish=False)


def test_water_level_grouped_by_cloud_zone(replenish_env):
    """水位按云可用区聚合：同可用区下的两个园区合成一行"""
    rows = {(row["bk_cloud_zone"], row["os_name"]): row for row in replenish_env["water_level"]}

    assert set(rows) == {("ap-shanghai-1", "tlinux3.2"), ("ap-shanghai-2", "tlinux3.2")}
    first_zone = rows[("ap-shanghai-1", "tlinux3.2")]
    assert first_zone["machine_count"] == 2
    # 资源池按园区返回的数量也归到同一个可用区
    assert first_zone["resource_count"] == 3
    assert first_zone["bk_cloud_region"] == "ap-shanghai"


def test_water_level_has_no_city_and_subzone(replenish_env):
    """补货维度是云可用区，行里不再出现城市和园区"""
    for row in replenish_env["water_level"]:
        assert "city" not in row
        assert "subzone" not in row


def test_water_level_drops_zone_less_hosts(replenish_env):
    """没有可用区的机器不进水位列表，单独列在 empty_cloud_zone 里"""
    assert all(row["bk_cloud_zone"] for row in replenish_env["water_level"])
    assert replenish_env["exclusive_machine"]["empty_cloud_zone"] == ["127.0.0.4"]


def test_water_level_excludes_cloud_region(water_level_env):
    """补货排除地域配的是云地域：命中地域下的所有可用区都不参与水位"""
    data = calc_with_excluded_region(water_level_env, ["ap-shanghai"])

    assert data["water_level"] == []


def test_water_level_keeps_unexcluded_region(water_level_env):
    """排除配置命中不到时，水位结果不受影响"""
    data = calc_with_excluded_region(water_level_env, ["ap-nanjing"])

    assert {row["bk_cloud_zone"] for row in data["water_level"]} == {"ap-shanghai-1", "ap-shanghai-2"}
