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
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.configuration.constants import AffinityEnum
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import BKCity, Cluster
from backend.db_meta.models.city_map import BKSubzone
from backend.db_services.dbbase.constants import IpSource
from backend.ticket.builders.common.base import get_location_zones, set_cloud_zone_list
from backend.ticket.builders.mysql.dts.mysql_dts_tickets import _patch_resource_location_spec
from backend.ticket.builders.redis.redis_rollback import RedisRollbackResourceParamBuilder
from backend.ticket.builders.tendbcluster.tendb_rollback_new_host import (
    TendbRollbackNewHostResourceParamBuilder,
    get_apply_cloud_zone_list,
)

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


def test_cloud_zone_list_written_to_separate_field():
    """部署时按可用区部署，可用区写到独立字段，zone_list 保持园区口径置空"""
    data = _ticket_data(
        {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"]}
    )
    set_cloud_zone_list(data)
    assert data["bk_cloud_zone_list"] == ["ap-guangzhou-3", "ap-guangzhou-4"]
    assert data["zone_list"] == []


def test_cloud_zone_list_ignores_legacy_field():
    """老单据的位置参数不再被识别，写元数据取不到可用区"""
    data = _ticket_data({"city": "广州", "sub_zone_ids": ["ap-guangzhou-3"]})
    set_cloud_zone_list(data)
    assert data["bk_cloud_zone_list"] == []
    assert data["zone_list"] == []


def test_cloud_zone_list_ignores_location_for_cross_rack():
    """跨机架/无 这类级别不限定可用区，取空"""
    data = _ticket_data({"bk_cloud_zone_list": ["ap-guangzhou-3"]}, affinity=AffinityEnum.CROSS_RACK)
    set_cloud_zone_list(data)
    assert data["bk_cloud_zone_list"] == []


def test_cloud_zone_list_keeps_frontend_value_for_manual_input():
    """手动录入的机器由用户指定，不按 location_spec 覆盖前端的可用区"""
    data = _ticket_data({})
    data["ip_source"] = IpSource.MANUAL_INPUT
    data["bk_cloud_zone_list"] = ["ap-guangzhou-3"]
    set_cloud_zone_list(data)
    assert data["bk_cloud_zone_list"] == ["ap-guangzhou-3"]
    assert data["zone_list"] == []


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


def _make_rollback_cluster(cluster_type, disaster_tolerance_level=AffinityEnum.CROS_SUBZONE, **kwargs):
    name = f"rb-{uuid.uuid4().hex[:8]}"
    return Cluster.objects.create(
        name=name,
        bk_biz_id=0,
        cluster_type=cluster_type,
        immute_domain=f"{name}.test.db",
        disaster_tolerance_level=disaster_tolerance_level,
        **kwargs,
    )


def test_redis_rollback_location_spec_keeps_only_region():
    """Redis 回档只要求与源集群同地域，不限定可用区"""
    cluster = _make_rollback_cluster(
        ClusterType.TendisPredixyRedisCluster.value,
        bk_cloud_region="ap-guangzhou",
        cloud_zone_list=["ap-guangzhou-3"],
    )
    builder = object.__new__(RedisRollbackResourceParamBuilder)
    builder.ticket_data = {"infos": [{"cluster_id": cluster.id, "resource_spec": {"redis": {}}}]}
    builder.ticket = SimpleNamespace(bk_biz_id=0)

    builder.format()

    redis_spec = builder.ticket_data["infos"][0]["resource_spec"]["redis"]
    assert redis_spec["affinity"] == AffinityEnum.NONE.value
    assert redis_spec["location_spec"] == {"bk_cloud_region": "ap-guangzhou"}


@patch("backend.ticket.builders.tendbcluster.tendb_rollback_new_host.get_cluster_role_resource_spec")
def test_tendb_rollback_location_spec_uses_cloud_zone(mock_role_spec):
    """TenDBCluster 回档按源集群的云地域 + 云可用区申请，不再拼 city / sub_zone_ids"""
    mock_role_spec.return_value = {"spider_master": {"spec_id": 1, "count": 1}}
    cluster = _make_rollback_cluster(
        ClusterType.TenDBCluster.value,
        bk_cloud_region="ap-guangzhou",
        cloud_zone_list=["ap-guangzhou-3", "ap-guangzhou-4"],
        zone_list=[1101, 1102],
    )
    builder = object.__new__(TendbRollbackNewHostResourceParamBuilder)
    builder.ticket_data = {"infos": [{"cluster_id": cluster.id, "label": {}}]}
    builder.ticket = SimpleNamespace(bk_biz_id=0)

    builder.format()

    location_spec = builder.ticket_data["resource_spec"]["spider_master"]["location_spec"]
    assert location_spec == {
        "bk_cloud_region": "ap-guangzhou",
        "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
    }
    assert "city" not in location_spec
    assert "sub_zone_ids" not in location_spec


def test_tendb_rollback_zone_list_only_for_zone_affinity():
    """非可用区级容灾不下发可用区列表，交给资源池按地域打散"""
    cluster = _make_rollback_cluster(
        ClusterType.TenDBCluster.value,
        disaster_tolerance_level=AffinityEnum.NONE,
        bk_cloud_region="ap-guangzhou",
        cloud_zone_list=["ap-guangzhou-3", "ap-guangzhou-4"],
    )
    assert get_apply_cloud_zone_list(cluster) == []
