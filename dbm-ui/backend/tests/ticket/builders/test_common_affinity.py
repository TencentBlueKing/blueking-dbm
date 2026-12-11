# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

扩容/替换/迁移的公共亲和参数：同一份代码按单据类型出 V1 园区口径或 V2 云口径。
"""
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.configuration.constants import AffinityEnum
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.ticket.builders import BuilderFactory, ResourceApplyParamBuilder
from backend.ticket.constants import TicketType

pytestmark = pytest.mark.django_db


def make_cluster(**kwargs):
    name = f"affinity-{uuid.uuid4().hex[:8]}"
    params = {
        "bk_biz_id": 0,
        "cluster_type": ClusterType.TenDBHA.value,
        "immute_domain": f"{name}.test.db",
        "disaster_tolerance_level": AffinityEnum.CROS_SUBZONE.value,
        # 园区口径
        "region": "广州",
        "zone_list": [1101, 1102],
        # 云口径
        "bk_cloud_region": "ap-guangzhou",
        "cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
    }
    params.update(kwargs)
    return Cluster.objects.create(name=name, **params)


def make_machine(**kwargs):
    params = {
        "ip": "1.1.1.1",
        "bk_host_id": 1001,
        "bk_sub_zone": "广州-园区1",
        "bk_sub_zone_id": 1101,
        "bk_rack_id": 11,
        "bk_cloud_zone": "ap-guangzhou-3",
    }
    params.update(kwargs)
    return SimpleNamespace(**params)


def make_info(role="new_slave"):
    """一份待补充亲和参数的申请信息"""
    return {"resource_spec": {role: {"spec_id": 1, "count": 1}}}


def test_v1_keeps_legacy_location():
    """V1 单据：位置仍是 city + 园区，current_hosts 不带云可用区"""
    cluster, machine, info = make_cluster(), make_machine(), make_info()

    ResourceApplyParamBuilder.build_common_affinity(
        info, "new_slave", cluster, exclusive_hosts=[machine], tolerance=0.5, apply_v2=False
    )

    role_spec = info["resource_spec"]["new_slave"]
    assert role_spec["location_spec"] == {"city": "广州", "sub_zone_ids": [1101, 1102]}
    assert role_spec["affinity"] == AffinityEnum.CROS_SUBZONE.value
    assert role_spec["tolerance"] == 0.5
    assert role_spec["current_hosts"][0]["sub_zone_id"] == "1101"
    assert "bk_cloud_zone" not in role_spec["current_hosts"][0]
    assert info["bk_cloud_id"] == cluster.bk_cloud_id


def test_v2_uses_cloud_location_and_zone():
    """V2 单据：位置换成云地域 + 云可用区，current_hosts 带 bk_cloud_zone"""
    cluster, machine, info = make_cluster(), make_machine(), make_info()

    ResourceApplyParamBuilder.build_common_affinity(
        info, "new_slave", cluster, exclusive_hosts=[machine], apply_v2=True
    )

    role_spec = info["resource_spec"]["new_slave"]
    assert role_spec["location_spec"] == {
        "bk_cloud_region": "ap-guangzhou",
        "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
    }
    # 云口径的亲和按云可用区算，必须带上
    assert role_spec["current_hosts"][0]["bk_cloud_zone"] == "ap-guangzhou-3"


def test_v2_no_need_affinity_only_keeps_region():
    """不需要亲和性时只限定地域，不下发可用区列表"""
    cluster, info = make_cluster(), make_info()

    ResourceApplyParamBuilder.build_common_affinity(info, "new_slave", cluster, no_need_affinity=True, apply_v2=True)

    role_spec = info["resource_spec"]["new_slave"]
    assert role_spec["location_spec"] == {"bk_cloud_region": "ap-guangzhou"}
    assert role_spec["affinity"] == AffinityEnum.NONE


def test_v1_no_need_affinity_keeps_empty_zone_list():
    """V1 语义保持不变：只限定城市，园区列表为空"""
    cluster, info = make_cluster(), make_info()

    ResourceApplyParamBuilder.build_common_affinity(info, "new_slave", cluster, no_need_affinity=True, apply_v2=False)

    assert info["resource_spec"]["new_slave"]["location_spec"] == {"city": "广州", "sub_zone_ids": []}


def test_v2_without_cloud_meta_has_no_location():
    """集群没刷云元数据时不塞位置条件（等价不限位置），由资源池校验兜底"""
    cluster = make_cluster(bk_cloud_region="", cloud_zone_list=[])
    info = make_info()

    ResourceApplyParamBuilder.build_common_affinity(info, "new_slave", cluster, apply_v2=True)

    assert info["resource_spec"]["new_slave"]["location_spec"] is None


def test_apply_v2_follows_ticket_type():
    """协议跟随单据类型：MySQL 主从、TenDB 部署单都已切 V2，未登记的单据类型仍是 V1"""
    builder = object.__new__(ResourceApplyParamBuilder)
    builder.ticket = SimpleNamespace(ticket_type=TicketType.MYSQL_HA_APPLY)
    assert builder.apply_v2 is True

    builder.ticket = SimpleNamespace(ticket_type=TicketType.TENDBCLUSTER_APPLY)
    assert builder.apply_v2 is True

    # 未登记 resource_apply_v2 的单据类型走 V1
    with patch.object(BuilderFactory, "ticket_type__resource_apply_v2", set()):
        assert builder.apply_v2 is False


def test_v2_skips_exclusive_host_without_cloud_zone():
    """V2：没有云可用区的存量机不参与亲和计算，否则整单会被资源池拒绝"""
    cluster = make_cluster()
    info = make_info()
    host = make_machine(bk_cloud_zone="")

    ResourceApplyParamBuilder.build_common_affinity(info, "new_slave", cluster, exclusive_hosts=[host], apply_v2=True)

    assert info["resource_spec"]["new_slave"]["current_hosts"] == []


def test_v1_keeps_exclusive_host_without_cloud_zone():
    """V1 只看园区，缺云可用区不影响"""
    cluster = make_cluster()
    info = make_info()
    host = make_machine(bk_cloud_zone="")

    ResourceApplyParamBuilder.build_common_affinity(info, "new_slave", cluster, exclusive_hosts=[host], apply_v2=False)

    assert info["resource_spec"]["new_slave"]["current_hosts"][0]["sub_zone_id"] == "1101"


def test_v2_random_region_is_not_passed_through():
    """集群地域是 default（随机哨兵）时不下发地域，不能当地域去过滤"""
    cluster = make_cluster(bk_cloud_region="default", cloud_zone_list=[])
    info = make_info()

    ResourceApplyParamBuilder.build_common_affinity(info, "new_slave", cluster, apply_v2=True)

    assert info["resource_spec"]["new_slave"]["location_spec"] is None
