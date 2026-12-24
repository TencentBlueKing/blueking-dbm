# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

v2 适配层只做协议归一（随机地域不下发、空列表不下发、位置为空不出现 location_spec）；
参数合法性交给服务端，`validate_v2_apply_params` 是灰度期护栏，单独可删。
"""
import pytest

from backend.configuration.constants import AffinityEnum
from backend.db_services.dbresource import apply_protocol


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


def test_v2_keeps_cloud_fields():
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


def test_v2_keeps_region_when_zone_list_empty():
    """跨可用区 + 随机（空列表）：只下发地域，可用区交给资源池决定"""
    params = apply_params({"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": []})
    payload = apply_protocol.build_v2_apply_params(params)

    location_spec = payload["details"][0]["location_spec"]
    assert location_spec["bk_cloud_region"] == "ap-nanjing"
    assert "bk_cloud_zone_list" not in location_spec


def test_v2_exclude_list_passthrough():
    """排除可用区原样下发"""
    params = apply_params(
        {"bk_cloud_region": "ap-nanjing", "exclude_bk_cloud_zone_list": ["ap-nanjing-1"]},
        affinity=AffinityEnum.NONE.value,
    )
    payload = apply_protocol.build_v2_apply_params(params)

    location_spec = payload["details"][0]["location_spec"]
    assert location_spec["exclude_bk_cloud_zone_list"] == ["ap-nanjing-1"]
    assert "bk_cloud_zone_list" not in location_spec


def test_v2_omits_location_spec_for_random_region():
    """地域选「随机」且没有可用区时，整组不传 location_spec（不能塞 default）"""
    params = apply_params({"bk_cloud_region": "default", "bk_cloud_zone_list": []}, affinity=AffinityEnum.NONE.value)
    payload = apply_protocol.build_v2_apply_params(params)

    detail = payload["details"][0]
    assert "location_spec" not in detail
    assert "affinity_dimension" not in detail
    assert detail["affinity"] == AffinityEnum.NONE.value


def test_v2_keeps_detail_without_location_spec():
    """指定主机申请没有位置条件，保持不出现 location_spec"""
    params = apply_params(None)
    payload = apply_protocol.build_v2_apply_params(params)

    assert "location_spec" not in payload["details"][0]


def test_v2_passes_zone_through_without_registry_check():
    """可用区不再做登记表校验：合法性由资源池判断，适配层只负责归一"""
    params = apply_params({"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-9"]}, count=1)
    payload = apply_protocol.build_v2_apply_params(params)

    assert payload["details"][0]["location_spec"]["bk_cloud_zone_list"] == ["ap-nanjing-9"]


def test_v2_keeps_current_hosts_as_is():
    """current_hosts 原样透传：剔除无可用区的主机在单据侧（build_common_affinity）完成"""
    hosts = [
        {"ip": "127.0.0.1", "bk_host_id": 1, "sub_zone_id": "1109", "rack_id": "rack-a"},
        {"ip": "127.0.0.2", "bk_host_id": 2, "bk_cloud_zone": "ap-nanjing-1", "rack_id": "rack-a"},
    ]
    params = apply_params(
        {"bk_cloud_region": "ap-nanjing"}, affinity=AffinityEnum.SAME_SUBZONE.value, current_hosts=hosts
    )
    payload = apply_protocol.build_v2_apply_params(params)

    assert payload["details"][0]["current_hosts"] == hosts


def test_v2_single_host_passes_affinity_through():
    """count=1 且没有存活机器时，短可用区列表可以下发；亲和性和容忍度原样透传"""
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
                "current_hosts": [],
            }
        ],
    }
    payload = apply_protocol.build_v2_apply_params(params)

    detail = payload["details"][0]
    assert detail["affinity"] == AffinityEnum.CROS_SUBZONE.value
    assert detail["tolerance"] == 0.5
    assert detail["location_spec"] == {"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1"]}
    assert "exclude_bk_cloud_zone_list" not in detail["location_spec"]


def test_v2_zone_count_uses_count_plus_current_hosts():
    """3 节点跨可用区坏 1 台：count=1 且 current_hosts=2，只给 1 个可用区会被拒"""
    params = apply_params(
        {"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1"]},
        affinity=AffinityEnum.CROSS_SUBZONE_STRONG.value,
        count=1,
        current_hosts=[
            {"ip": "127.0.0.8", "bk_host_id": 8, "bk_cloud_zone": "ap-nanjing-2"},
            {"ip": "127.0.0.9", "bk_host_id": 9, "bk_cloud_zone": "ap-nanjing-3"},
        ],
    )

    with pytest.raises(apply_protocol.ResourceApplyException):
        apply_protocol.validate_v2_apply_params(params)


def test_v2_cros_subzone_zero_tolerance_requires_zone_per_host():
    """CROS_SUBZONE 且 tolerance=0 时，可用区数不能少于 count + current_hosts"""
    params = apply_params(
        {"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1", "ap-nanjing-2"]},
        affinity=AffinityEnum.CROS_SUBZONE.value,
        count=1,
        current_hosts=[
            {"ip": "127.0.0.8", "bk_host_id": 8, "bk_cloud_zone": "ap-nanjing-1"},
            {"ip": "127.0.0.9", "bk_host_id": 9, "bk_cloud_zone": "ap-nanjing-2"},
        ],
    )
    params["details"][0]["tolerance"] = 0

    with pytest.raises(apply_protocol.ResourceApplyException):
        apply_protocol.validate_v2_apply_params(params)


def test_v2_rejects_zone_in_both_include_and_exclude_lists():
    """包含列表和排除列表相交时，本地先按服务端互斥规则拒单"""
    params = apply_params(
        {
            "bk_cloud_region": "ap-nanjing",
            "bk_cloud_zone_list": ["ap-nanjing-1", "ap-nanjing-2"],
            "exclude_bk_cloud_zone_list": ["ap-nanjing-1"],
        },
        affinity=AffinityEnum.NONE.value,
    )

    with pytest.raises(apply_protocol.ResourceApplyException) as error:
        apply_protocol.validate_v2_apply_params(params)
    assert "ap-nanjing-1" in str(error.value)


def test_v2_requires_region_when_zones_given():
    """只给可用区不给地域直接拒单，不再由可用区反推地域"""
    params = apply_params({"bk_cloud_zone_list": ["ap-nanjing-2"]}, affinity=AffinityEnum.NONE.value)

    with pytest.raises(apply_protocol.ResourceApplyException):
        apply_protocol.validate_v2_apply_params(params)


def test_v2_random_region_with_zones_raises():
    """地域随机（default）却带了可用区：前端不会产生这种组合，按缺地域拒单"""
    params = apply_params(
        {"bk_cloud_region": "default", "bk_cloud_zone_list": ["ap-nanjing-1"]}, affinity=AffinityEnum.NONE.value
    )

    with pytest.raises(apply_protocol.ResourceApplyException):
        apply_protocol.validate_v2_apply_params(params)


def test_v2_same_affinity_requires_region():
    """同可用区亲和必须有地域，否则服务端必然拒绝，本地先给可读报错"""
    params = apply_params({"bk_cloud_region": "default"}, affinity=AffinityEnum.SAME_SUBZONE.value)

    with pytest.raises(apply_protocol.ResourceApplyException):
        apply_protocol.validate_v2_apply_params(params)


def test_v2_zone_count_below_affinity_minimum():
    """跨 3 可用区强亲和只给了 2 个可用区，本地先拦"""
    params = apply_params(
        {"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1", "ap-nanjing-2"]},
        affinity=AffinityEnum.CROSS_SUBZONE_STRONG.value,
        count=3,
    )

    with pytest.raises(apply_protocol.ResourceApplyException):
        apply_protocol.validate_v2_apply_params(params)


def test_v2_rejects_legacy_city():
    """城市口径已下线：还传 city 说明单据是改造前的格式，直接报错"""
    params = apply_params({"city": "南京", "bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1"]})

    with pytest.raises(apply_protocol.ResourceApplyException) as error:
        apply_protocol.validate_v2_apply_params(params)
    assert "city" in str(error.value)


def test_v2_rejects_legacy_sub_zone_ids():
    """园区 ID 不再反查，出现就报错"""
    params = apply_params({"bk_cloud_region": "ap-nanjing", "sub_zone_ids": ["1109"]})

    with pytest.raises(apply_protocol.ResourceApplyException) as error:
        apply_protocol.validate_v2_apply_params(params)
    assert "sub_zone_ids" in str(error.value)


def test_v2_rejects_legacy_include_or_exclue():
    """老的是否排除开关不再支持，避免排除语义被静默丢掉"""
    params = apply_params(
        {"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1"], "include_or_exclue": False}
    )

    with pytest.raises(apply_protocol.ResourceApplyException) as error:
        apply_protocol.validate_v2_apply_params(params)
    assert "include_or_exclue" in str(error.value)


def test_v2_ignores_default_city_sentinel():
    """存量单据里 city=default 表示随机，本身不表达约束，忽略即可"""
    params = apply_params(
        {"city": "default", "bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1"]},
        affinity=AffinityEnum.NONE.value,
    )
    payload = apply_protocol.build_v2_apply_params(params)

    location_spec = payload["details"][0]["location_spec"]
    assert location_spec == {"bk_cloud_region": "ap-nanjing", "bk_cloud_zone_list": ["ap-nanjing-1"]}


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
