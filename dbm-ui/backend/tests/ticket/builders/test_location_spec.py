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
from backend.db_meta.models import Cluster
from backend.db_services.dbbase.constants import IpSource
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.common.base import set_cloud_zone_list
from backend.ticket.builders.mysql.dts.mysql_dts_tickets import _patch_resource_location_spec
from backend.ticket.builders.mysql.mysql_rollback_new_host import MySQLRollbackNewHostResourceParamBuilder
from backend.ticket.builders.tendbcluster.tendb_rollback_new_host import TendbRollbackNewHostResourceParamBuilder
from backend.ticket.constants import TicketType

pytestmark = pytest.mark.django_db


def _ticket_data(location_spec, affinity=AffinityEnum.CROS_SUBZONE):
    return {
        "ip_source": IpSource.RESOURCE_POOL,
        "disaster_tolerance_level": affinity,
        "resource_spec": {"backend_group": {"location_spec": location_spec}},
    }


def test_cloud_zone_list_written_to_separate_field():
    """部署时按可用区部署，可用区写到独立字段，zone_list 保持园区口径置空"""
    data = _ticket_data(
        {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"]}
    )
    set_cloud_zone_list(data, ticket_type=TicketType.MYSQL_HA_APPLY)
    assert data["bk_cloud_zone_list"] == ["ap-guangzhou-3", "ap-guangzhou-4"]
    assert data["zone_list"] == []


def test_cloud_zone_list_ignores_legacy_field():
    """老单据的位置参数不再被识别，写元数据取不到可用区"""
    data = _ticket_data({"city": "广州", "sub_zone_ids": ["ap-guangzhou-3"]})
    set_cloud_zone_list(data, ticket_type=TicketType.MYSQL_HA_APPLY)
    assert data["bk_cloud_zone_list"] == []
    assert data["zone_list"] == []


def test_cloud_zone_list_keeps_zones_for_mongo_cross_zone_affinity():
    """可用区由前端按容灾级别决定：MongoDB 跨可用区强/弱选了可用区就采信"""
    data = _ticket_data(
        {"bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"]},
        affinity=AffinityEnum.CROSS_SUBZONE_STRONG,
    )
    data["resource_spec"] = {"mongo_machine_set": {"location_spec": {"bk_cloud_zone_list": ["ap-guangzhou-3"]}}}
    # 模拟 MongoDB 部署单切 V2
    with patch.object(BuilderFactory, "ticket_type__resource_apply_v2", {TicketType.MONGODB_REPLICASET_APPLY}):
        set_cloud_zone_list(data, role="mongo_machine_set", ticket_type=TicketType.MONGODB_REPLICASET_APPLY)

    assert data["bk_cloud_zone_list"] == ["ap-guangzhou-3"]


def test_cloud_zone_list_empty_for_manual_input():
    """手动录入的机器没有 location_spec，可用区留空（不再读顶层字段兜底）"""
    data = _ticket_data({})
    data["ip_source"] = IpSource.MANUAL_INPUT
    data["bk_cloud_zone_list"] = ["ap-guangzhou-3"]
    set_cloud_zone_list(data, ticket_type=TicketType.MYSQL_HA_APPLY)
    assert data["bk_cloud_zone_list"] == []
    assert data["zone_list"] == []


def test_cloud_zone_list_skips_missing_role():
    """分组名对不上时不报错，按随机可用区处理"""
    data = _ticket_data({"bk_cloud_zone_list": ["ap-guangzhou-3"]})
    data["resource_spec"] = {"spider": {"location_spec": {"bk_cloud_zone_list": ["ap-guangzhou-3"]}}}
    set_cloud_zone_list(data, ticket_type=TicketType.MYSQL_HA_APPLY)
    assert data["bk_cloud_zone_list"] == []


def test_cloud_zone_list_clears_zone_list_for_v2_ticket():
    """走 V2 的部署单：可用区写独立字段，园区口径的 zone_list 置空"""
    data = _ticket_data({"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": ["ap-guangzhou-3"]})
    data["zone_list"] = [1101]

    set_cloud_zone_list(data, ticket_type=TicketType.MYSQL_HA_APPLY)

    assert data["bk_cloud_zone_list"] == ["ap-guangzhou-3"]
    assert data["zone_list"] == []


def test_cloud_zone_list_keeps_zone_list_for_v1_ticket():
    """走 V1 的部署单沿用园区口径：zone_list 仍由 location_spec 的园区列表推出"""
    data = _ticket_data({"city": "广州", "sub_zone_ids": [1101]})

    # 未注册 resource_apply_v2 的单据类型
    set_cloud_zone_list(data, ticket_type="LEGACY_APPLY_TICKET")

    assert data["zone_list"] == [1101]
    assert "bk_cloud_zone_list" not in data


def test_v1_ticket_zone_list_empty_for_non_zone_affinity():
    """V1 部署单只有可用区级容灾才限定园区，其余级别 zone_list 为空"""
    data = _ticket_data({"city": "广州", "sub_zone_ids": [1101]}, affinity=AffinityEnum.CROSS_RACK)

    set_cloud_zone_list(data, ticket_type="LEGACY_APPLY_TICKET")

    assert data["zone_list"] == []


def _make_source_cluster(region="", **kwargs):
    name = f"dts-src-{uuid.uuid4().hex[:8]}"
    return Cluster.objects.create(
        name=name,
        bk_biz_id=0,
        cluster_type=ClusterType.TenDBHA.value,
        immute_domain=f"{name}.test.db",
        region=region,
        **kwargs,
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


def test_dts_location_spec_inherits_source_city():
    """前端没填位置时，按行用源集群的 region 补 city"""
    cluster = _make_source_cluster("广州")
    details = _dts_details(cluster.id)
    _patch_resource_location_spec(details)

    for role_spec in details["infos"][0]["resource_spec"].values():
        assert role_spec["location_spec"] == {"city": "广州"}


def test_dts_location_spec_fills_missing_city():
    """前端只给了园区，只补 city，不动前端的 sub_zone_ids"""
    cluster = _make_source_cluster("广州")
    details = _dts_details(cluster.id, {"sub_zone_ids": [1001]})
    _patch_resource_location_spec(details)

    assert details["infos"][0]["resource_spec"]["worker"]["location_spec"] == {
        "city": "广州",
        "sub_zone_ids": [1001],
    }


def test_dts_location_spec_keeps_frontend_city():
    """前端显式给了城市，以它为准"""
    cluster = _make_source_cluster("广州")
    details = _dts_details(cluster.id, {"city": "深圳"})
    _patch_resource_location_spec(details)

    assert details["infos"][0]["resource_spec"]["worker"]["location_spec"] == {"city": "深圳"}


def test_dts_location_spec_skipped_for_random_region():
    """源集群是随机地域（region=default）或没回填时不塞位置条件"""
    cluster = _make_source_cluster("default")
    details = _dts_details(cluster.id)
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


def test_rollback_new_host_tickets_registered_as_v2():
    """回档新主机、定点构造到新集群这四张单直接走资源池 V2"""
    for ticket_type in [
        TicketType.MYSQL_ROLLBACK_NEW_HOST,
        TicketType.TENDBCLUSTER_ROLLBACK_NEW_HOST,
        TicketType.MYSQL_FIXPOINT_NEW_CLUSTER,
        TicketType.TENDBCLUSTER_FIXPOINT_NEW,
    ]:
        assert BuilderFactory.need_resource_apply_v2(ticket_type) is True


@patch("backend.ticket.builders.tendbcluster.tendb_rollback_new_host.get_cluster_role_resource_spec")
def test_tendb_rollback_location_spec_uses_cloud_region(mock_role_spec):
    """TenDBCluster 新机构造回档按源集群的云地域 + 云可用区申请"""
    mock_role_spec.return_value = {"spider_master": {"spec_id": 1, "count": 1}}
    cluster = _make_rollback_cluster(
        ClusterType.TenDBCluster.value,
        region="广州",
        bk_cloud_region="ap-guangzhou",
        cloud_zone_list=["ap-guangzhou-3", "ap-guangzhou-4"],
    )
    builder = object.__new__(TendbRollbackNewHostResourceParamBuilder)
    builder.ticket_data = {"infos": [{"cluster_id": cluster.id, "label": {}}]}
    builder.ticket = SimpleNamespace(bk_biz_id=0, ticket_type=TicketType.TENDBCLUSTER_ROLLBACK_NEW_HOST)

    builder.format()

    location_spec = builder.ticket_data["resource_spec"]["spider_master"]["location_spec"]
    assert location_spec == {
        "bk_cloud_region": "ap-guangzhou",
        "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
    }


@patch("backend.ticket.builders.mysql.mysql_rollback_new_host.get_cluster_resource_spec")
def test_mysql_rollback_location_spec_uses_cloud_region(mock_resource_spec):
    """MySQL 新机构造回档按源集群的云地域 + 云可用区申请"""
    mock_resource_spec.return_value = {
        "backend_group": {"spec_id": 1, "count": 1},
        "proxy": {"spec_id": 2, "count": 2, "group_count": 2},
    }
    cluster = _make_rollback_cluster(
        ClusterType.TenDBHA.value,
        region="广州",
        bk_cloud_region="ap-guangzhou",
        cloud_zone_list=["ap-guangzhou-3"],
    )
    builder = object.__new__(MySQLRollbackNewHostResourceParamBuilder)
    builder.ticket_data = {"infos": [{"cluster_id": cluster.id, "label": {}}]}
    builder.ticket = SimpleNamespace(
        bk_biz_id=0, ticket_type=TicketType.MYSQL_ROLLBACK_NEW_HOST, details={"apply_details": {}}
    )

    builder.format()

    for role in ("backend_group", "proxy"):
        assert builder.ticket_data["resource_spec"][role]["location_spec"] == {
            "bk_cloud_region": "ap-guangzhou",
            "bk_cloud_zone_list": ["ap-guangzhou-3"],
        }
