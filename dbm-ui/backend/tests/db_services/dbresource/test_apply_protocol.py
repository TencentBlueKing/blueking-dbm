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

from backend.configuration.constants import AffinityEnum
from backend.db_services.dbresource import apply_protocol

pytestmark = pytest.mark.django_db


def build_index():
    """构造一个不带 DB 查询的云可用区索引"""
    index = apply_protocol.CloudZoneIndex.__new__(apply_protocol.CloudZoneIndex)
    index.zones = {"ap-nanjing-1", "ap-nanjing-2", "ap-nanjing-3"}
    return index


@pytest.fixture
def zone_index():
    """把 CloudZoneIndex 换成不带 DB 查询的假索引"""
    with patch.object(apply_protocol, "CloudZoneIndex", return_value=build_index()):
        yield


def apply_params(
    location_spec,
    affinity=AffinityEnum.CROS_SUBZONE.value,
    current_hosts=None,
    count=2,
):
    return {
        "resource_type": "MySQL",
        "for_biz_id": 1,
        "details": [
            {
                "group_mark": "backend_0",
                "count": count,
                "affinity": affinity,
                "location_spec": location_spec,
                "current_hosts": current_hosts or [],
            }
        ],
    }


def test_v2_keeps_cloud_fields(zone_index):
    """云地域 + 云可用区原样下发，老字段一个都不出现"""
    params = apply_params({"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1", "ap-nanjing-2"]})
    payload = apply_protocol.build_v2_apply_params(params)

    detail = payload["details"][0]
    assert detail["location_spec"] == {
        "bk_cloud_region": "ap-nanjing",
        "bk_cloud_zone_list": ["ap-nanjing-1", "ap-nanjing-2"],
    }
    # 位置模式是请求级字段，不再放在 detail 里
    assert "affinity_dimension" not in detail
    assert payload["affinity_dimension"] == apply_protocol.CLOUD_ZONE_DIMENSION
    assert detail["affinity"] == AffinityEnum.CROS_SUBZONE.value


def test_v2_requires_region_when_zones_given(zone_index):
    """只给可用区不给地域直接拒单，不再由可用区反推地域"""
    params = apply_params({"bk_cloud_zone_list": ["ap-nanjing-2"]}, affinity=AffinityEnum.NONE.value)

    with pytest.raises(apply_protocol.ResourceApplyException):
        apply_protocol.build_v2_apply_params(params)


def test_v2_random_region_with_zones_raises(zone_index):
    """地域随机（default）却带了可用区：前端不会产生这种组合，按缺地域拒单"""
    params = apply_params(
        {"bk_cloud_region": "default", "bk_cloud_zone_list": ["ap-nanjing-1"]}, affinity=AffinityEnum.NONE.value
    )

    with pytest.raises(apply_protocol.ResourceApplyException):
        apply_protocol.build_v2_apply_params(params)


def test_v2_keeps_region_when_zone_list_empty(zone_index):
    """跨可用区 + 随机（空列表）：只下发地域，可用区交给资源池决定"""
    params = apply_params({"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": []})
    payload = apply_protocol.build_v2_apply_params(params)

    location_spec = payload["details"][0]["location_spec"]
    assert location_spec["bk_cloud_region"] == "ap-nanjing"
    assert "bk_cloud_zone_list" not in location_spec


def test_v2_exclude_list_passthrough(zone_index):
    """排除可用区原样下发"""
    params = apply_params(
        {"bk_cloud_region": "ap-nanjing", "exclude_bk_cloud_zone_list": ["ap-nanjing-1"]},
        affinity=AffinityEnum.NONE.value,
    )
    payload = apply_protocol.build_v2_apply_params(params)

    location_spec = payload["details"][0]["location_spec"]
    assert location_spec["exclude_bk_cloud_zone_list"] == ["ap-nanjing-1"]
    assert "bk_cloud_zone_list" not in location_spec


def test_v2_omits_location_spec_for_random_region(zone_index):
    """地域选「随机」且没有可用区时，整组不传 location_spec（不能塞 default）"""
    params = apply_params({"bk_cloud_region": "default", "bk_cloud_zone_list": []}, affinity=AffinityEnum.NONE.value)
    payload = apply_protocol.build_v2_apply_params(params)

    detail = payload["details"][0]
    assert "location_spec" not in detail
    assert "affinity_dimension" not in detail
    assert detail["affinity"] == AffinityEnum.NONE.value


def test_v2_keeps_detail_without_location_spec(zone_index):
    """指定主机申请没有位置条件，保持不出现 location_spec"""
    params = apply_params(None)
    payload = apply_protocol.build_v2_apply_params(params)

    assert "location_spec" not in payload["details"][0]


def test_v2_raises_when_cloud_zone_unresolvable(zone_index):
    """可用区不在登记表里直接报错，不能悄悄降级成「不限位置」"""
    params = apply_params({"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-9"]})

    with pytest.raises(apply_protocol.ResourceApplyException):
        apply_protocol.build_v2_apply_params(params)


def test_v2_rejects_legacy_city(zone_index):
    """城市口径已下线：还传 city 说明单据是改造前的格式，直接报错"""
    params = apply_params({"city": "南京", "bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1"]})

    with pytest.raises(apply_protocol.ResourceApplyException) as error:
        apply_protocol.build_v2_apply_params(params)
    assert "city" in str(error.value)


def test_v2_rejects_legacy_sub_zone_ids(zone_index):
    """园区 ID 不再反查，出现就报错"""
    params = apply_params({"bk_cloud_region": "ap-nanjing", "sub_zone_ids": ["1109"]})

    with pytest.raises(apply_protocol.ResourceApplyException) as error:
        apply_protocol.build_v2_apply_params(params)
    assert "sub_zone_ids" in str(error.value)


def test_v2_rejects_legacy_include_or_exclue(zone_index):
    """老的是否排除开关不再支持，避免排除语义被静默丢掉"""
    params = apply_params(
        {"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1"], "include_or_exclue": False}
    )

    with pytest.raises(apply_protocol.ResourceApplyException) as error:
        apply_protocol.build_v2_apply_params(params)
    assert "include_or_exclue" in str(error.value)


def test_v2_ignores_default_city_sentinel(zone_index):
    """存量单据里 city=default 表示随机，本身不表达约束，忽略即可"""
    params = apply_params(
        {"city": "default", "bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1"]},
        affinity=AffinityEnum.NONE.value,
    )
    payload = apply_protocol.build_v2_apply_params(params)

    location_spec = payload["details"][0]["location_spec"]
    assert location_spec == {"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1"]}


def test_v2_keeps_current_hosts_cloud_zone(zone_index):
    """current_hosts 带 bk_cloud_zone 时原样保留"""
    params = apply_params(
        {"bk_cloud_region": "ap-nanjing"},
        affinity=AffinityEnum.SAME_SUBZONE.value,
        current_hosts=[{"ip": "1.1.1.1", "bk_host_id": 1, "bk_cloud_zone": "ap-nanjing-1", "rack_id": "rack-a"}],
    )
    payload = apply_protocol.build_v2_apply_params(params)

    assert payload["details"][0]["current_hosts"][0]["bk_cloud_zone"] == "ap-nanjing-1"


def test_v2_drops_current_hosts_without_zone(zone_index):
    """没有可用区的主机直接剔除，不再拿园区 ID 反查"""
    params = apply_params(
        {"bk_cloud_region": "ap-nanjing"},
        affinity=AffinityEnum.SAME_SUBZONE.value,
        current_hosts=[{"ip": "1.1.1.1", "bk_host_id": 1, "sub_zone_id": "1109", "rack_id": "rack-a"}],
    )
    payload = apply_protocol.build_v2_apply_params(params)

    assert payload["details"][0]["current_hosts"] == []


def test_v2_single_host_passes_affinity_through(zone_index):
    """count=1 不做额外补偿：亲和性、容忍度、位置条件原样下发，由资源池按 affinity 选机"""
    params = {
        "resource_type": "MySQL",
        "for_biz_id": 1,
        "details": [
            {
                "group_mark": "backend_0",
                "count": 1,
                "affinity": AffinityEnum.CROS_SUBZONE.value,
                "tolerance": 0.5,
                "location_spec": {"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1"]},
                "current_hosts": [
                    {"ip": "1.1.1.1", "bk_host_id": 1, "bk_cloud_zone": "ap-nanjing-1", "rack_id": "rack-a"}
                ],
            }
        ],
    }
    payload = apply_protocol.build_v2_apply_params(params)

    detail = payload["details"][0]
    assert detail["affinity"] == AffinityEnum.CROS_SUBZONE.value
    assert detail["tolerance"] == 0.5
    assert detail["location_spec"] == {"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1"]}
    assert "exclude_bk_cloud_zone_list" not in detail["location_spec"]


def legacy_params(location_spec, group_mark="backend_0"):
    return {
        "bill_type": "MYSQL_ADD_SLAVE",
        "details": [{"group_mark": group_mark, "location_spec": location_spec}],
    }


def test_v1_passes_legacy_location_through():
    """v1 单据用的是园区口径，原样下发，不做任何换算"""
    params = legacy_params({"city": "南京", "sub_zone_ids": ["1001"]})

    assert apply_protocol.build_v1_apply_params(params) == params


def test_v1_rejects_cloud_location():
    """v1 单据带了云地域/云可用区，说明漏切 V2，直接报错而不是静默丢位置"""
    with pytest.raises(apply_protocol.ResourceApplyException):
        apply_protocol.build_v1_apply_params(legacy_params({"bk_cloud_region": "ap-nanjing"}))


def test_v1_without_details_returns_params():
    params = {"details": []}
    assert apply_protocol.build_v1_apply_params(params) == params
