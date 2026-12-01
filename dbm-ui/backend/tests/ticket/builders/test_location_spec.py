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
import copy
import uuid

import pytest

from backend.configuration.constants import AffinityEnum
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import BKCity, Cluster
from backend.db_meta.models.city_map import BKSubzone
from backend.db_services.dbbase.constants import IpSource
from backend.ticket.builders.common.base import get_location_zones, get_ticket_zone_list
from backend.ticket.builders.mysql.dts.mysql_dts_tickets import _patch_resource_location_spec

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def guangzhou_subzones():
    """可用区必须在 BKSubzone 里登记过，否则会被判为解析失败"""
    bk_city = BKCity.objects.first()
    for index, zone in enumerate(["ap-guangzhou-3", "ap-guangzhou-4"], start=1):
        BKSubzone.objects.get_or_create(
            bk_sub_zone_id=880100 + index,
            defaults={
                "bk_sub_zone": f"测试-{zone}",
                "bk_city": bk_city,
                "bk_cloud_region": "ap-guangzhou",
                "bk_cloud_zone": zone,
            },
        )


def _ticket_data(location_spec, affinity=AffinityEnum.CROS_SUBZONE):
    return {
        "ip_source": IpSource.RESOURCE_POOL,
        "disaster_tolerance_level": affinity,
        "resource_spec": {"backend_group": {"location_spec": location_spec}},
    }


def test_location_zones_prefers_new_protocol_field():
    """部署单据前端传的是 bk_cloud_zone_list"""
    assert get_location_zones({"bk_cloud_zone_list": ["ap-guangzhou-3"]}) == ["ap-guangzhou-3"]


def test_location_zones_ignores_legacy_sub_zone_ids():
    """园区口径已下线：sub_zone_ids 不再反查，取不到可用区"""
    assert get_location_zones({"sub_zone_ids": ["ap-guangzhou-4"]}) == []


def test_location_zones_handles_missing():
    assert get_location_zones({}) == []
    assert get_location_zones(None) == []


def test_ticket_zone_list_reads_new_protocol_field():
    """部署时按可用区部署，集群元数据要记住这几个可用区，不能因为 key 变了丢成空列表"""
    data = _ticket_data(
        {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"]}
    )
    assert get_ticket_zone_list(data) == ["ap-guangzhou-3", "ap-guangzhou-4"]


def test_ticket_zone_list_ignores_legacy_field():
    """老单据的位置参数不再被识别，写元数据取不到可用区"""
    data = _ticket_data({"city": "广州", "sub_zone_ids": ["ap-guangzhou-3"]})
    assert get_ticket_zone_list(data) == []


def test_ticket_zone_list_ignores_location_for_cross_rack():
    """跨机架/无 这类级别不限定可用区，取空"""
    data = _ticket_data({"bk_cloud_zone_list": ["ap-guangzhou-3"]}, affinity=AffinityEnum.CROSS_RACK)
    assert get_ticket_zone_list(data) == []


def _make_source_cluster(bk_cloud_region="", cloud_zone_list=None):
    name = f"dts-src-{uuid.uuid4().hex[:8]}"
    return Cluster.objects.create(
        name=name,
        bk_biz_id=0,
        cluster_type=ClusterType.TenDBHA.value,
        immute_domain=f"{name}.test.db",
        bk_cloud_region=bk_cloud_region,
        cloud_zone_list=cloud_zone_list or [],
    )


def _dts_details(cluster_id, location_spec=None):
    """一行 DTS 资源池部署：worker/master 各一份规格，位置按行独立"""
    role_spec = {"spec_id": 1, "count": 1}
    if location_spec is not None:
        role_spec["location_spec"] = location_spec
    return {
        "infos": [
            {
                "migrate": {"one_to_one": {"source": {"cluster_id": cluster_id}}},
                "resource_spec": {"worker": copy.deepcopy(role_spec), "master": copy.deepcopy(role_spec)},
            }
        ]
    }


def test_dts_location_spec_inherits_source_cloud_zone():
    """前端没填位置时，按源集群的云地域 + 云可用区补齐（v2 只认这两个字段）"""
    cluster = _make_source_cluster("ap-guangzhou", ["ap-guangzhou-3", "ap-guangzhou-4"])
    details = _dts_details(cluster.id)
    _patch_resource_location_spec(details)

    expected = {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"]}
    for role_spec in details["infos"][0]["resource_spec"].values():
        assert role_spec["location_spec"] == expected


def test_dts_location_spec_drops_legacy_city():
    """老口径的 city / sub_zone_ids / include_or_exclue 被剔除，否则 v2 适配器整单 4xx"""
    cluster = _make_source_cluster("ap-guangzhou", ["ap-guangzhou-3"])
    details = _dts_details(cluster.id, {"city": "广州", "sub_zone_ids": [1001], "include_or_exclue": False})
    _patch_resource_location_spec(details)

    location_spec = details["infos"][0]["resource_spec"]["worker"]["location_spec"]
    assert "city" not in location_spec
    assert "sub_zone_ids" not in location_spec
    assert "include_or_exclue" not in location_spec
    assert location_spec["bk_cloud_region"] == "ap-guangzhou"
    assert location_spec["bk_cloud_zone_list"] == ["ap-guangzhou-3"]


def test_dts_location_spec_keeps_frontend_zone_choice():
    """前端已经按新口径选过可用区，只补空缺的云地域，不覆盖"""
    cluster = _make_source_cluster("ap-guangzhou", ["ap-guangzhou-3", "ap-guangzhou-4"])
    details = _dts_details(cluster.id, {"bk_cloud_zone_list": ["ap-guangzhou-4"]})
    _patch_resource_location_spec(details)

    location_spec = details["infos"][0]["resource_spec"]["worker"]["location_spec"]
    assert location_spec["bk_cloud_zone_list"] == ["ap-guangzhou-4"]
    assert location_spec["bk_cloud_region"] == "ap-guangzhou"


def test_dts_location_spec_omitted_without_cloud_location():
    """源集群还没回填云口径时不塞位置条件，也不能把 city 留下来"""
    cluster = _make_source_cluster()
    details = _dts_details(cluster.id, {"city": "广州"})
    _patch_resource_location_spec(details)

    for role_spec in details["infos"][0]["resource_spec"].values():
        assert "location_spec" not in role_spec
