# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

资源申请接口分流：单据类型登记了 resource_apply_v2 走 v2，其余一律走 v1。

用「服务端返回错误码」让流程在拿到响应后立刻退出，只校验请求参数，
不涉及选机结果、元数据写入等后续逻辑。
"""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.components.dbresource.client import DBResourceApi
from backend.configuration.constants import AffinityEnum
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import BKCity, Cluster
from backend.db_meta.models.city_map import BKSubzone
from backend.db_services.dbresource.exceptions import ResourceApplyException
from backend.ticket.builders import BuilderFactory, ResourceApplyParamBuilder
from backend.ticket.constants import TicketType
from backend.ticket.flow_manager.resource import ResourceApplyFlow

pytestmark = pytest.mark.django_db

# 服务端直接失败，避免走到选机结果解析
STOP_RESP = {"code": 500, "message": "stop here"}


def make_flow(ticket_type, details):
    """构造一个只跑 apply_resource 的流程对象"""
    flow = object.__new__(ResourceApplyFlow)
    flow.ticket = SimpleNamespace(
        id=1,
        ticket_type=ticket_type,
        group="mysql",
        creator="tester",
        bk_biz_id=0,
        next_flow=lambda: SimpleNamespace(flow_obj_id="root-id"),
    )
    flow.flow_obj = SimpleNamespace(details={})
    flow.fetch_apply_params = lambda ticket_data: details
    return flow


def cloud_details():
    """V2 口径的位置参数：云地域 + 云可用区"""
    return [
        {
            "group_mark": "backend_group",
            "count": 2,
            "affinity": AffinityEnum.CROS_SUBZONE.value,
            "location_spec": {
                "bk_cloud_region": "ap-guangzhou",
                "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
            },
        }
    ]


def legacy_details():
    """V1 口径的位置参数：园区"""
    return [
        {
            "group_mark": "backend_group",
            "count": 2,
            "affinity": AffinityEnum.CROS_SUBZONE.value,
            "location_spec": {"city": "广州", "sub_zone_ids": [1101, 1102]},
        }
    ]


def test_v2_ticket_requests_v2_api():
    """登记了 resource_apply_v2 的部署单走 v2 接口，位置参数转成云口径"""
    flow = make_flow(TicketType.MYSQL_HA_APPLY, cloud_details())

    with patch(
        "backend.ticket.flow_manager.resource.apply_resource_v2", return_value=STOP_RESP
    ) as mocked_v2, patch.object(DBResourceApi, "resource_apply") as mocked_v1:
        with pytest.raises(ResourceApplyException):
            flow.apply_resource({"bk_biz_id": 0, "bk_cloud_id": 0, "resource_spec": {}, "infos": []})

    mocked_v1.assert_not_called()
    params = mocked_v2.call_args.kwargs["params"]
    # 云口径的位置参数原样交给 apply_protocol 适配（转换在 v2 适配层里做）
    assert params["details"][0]["location_spec"] == {
        "bk_cloud_region": "ap-guangzhou",
        "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
    }


def test_v1_ticket_requests_v1_api():
    """没登记 resource_apply_v2 的单据走 v1 接口，园区口径原样下发"""
    flow = make_flow(TicketType.MYSQL_SINGLE_APPLY, legacy_details())

    with patch.object(DBResourceApi, "resource_apply", return_value=STOP_RESP) as mocked_v1, patch(
        "backend.ticket.flow_manager.resource.apply_resource_v2"
    ) as mocked_v2:
        with pytest.raises(ResourceApplyException):
            flow.apply_resource({"bk_biz_id": 0, "bk_cloud_id": 0, "resource_spec": {}, "infos": []})

    mocked_v2.assert_not_called()
    params = mocked_v1.call_args.kwargs["params"]
    # v1 的入参不额外包一层，位置参数保持园区口径
    assert params["details"][0]["location_spec"] == {"city": "广州", "sub_zone_ids": [1101, 1102]}
    assert "affinity_dimension" not in params


def test_v1_ticket_with_cloud_location_fails_fast():
    """走 v1 的单据带了云口径位置参数，直接报错，避免位置约束被静默忽略"""
    flow = make_flow(TicketType.MYSQL_SINGLE_APPLY, cloud_details())

    with patch.object(DBResourceApi, "resource_apply") as mocked_v1:
        with pytest.raises(ResourceApplyException):
            flow.apply_resource({"bk_biz_id": 0, "bk_cloud_id": 0, "resource_spec": {}, "infos": []})

    mocked_v1.assert_not_called()


def register_cloud_zones():
    """云可用区必须在 BKSubzone 里登记过，v2 适配层才认"""
    bk_city = BKCity.objects.first()
    for index, zone in enumerate(["ap-guangzhou-3", "ap-guangzhou-4"], start=1):
        BKSubzone.objects.get_or_create(
            bk_sub_zone_id=890100 + index,
            defaults={
                "bk_sub_zone": f"测试-{zone}",
                "bk_city": bk_city,
                "bk_cloud_region": "ap-guangzhou",
                "bk_cloud_zone": zone,
            },
        )


def test_non_deploy_ticket_switched_to_v2_gets_cloud_params():
    """非部署单据加标记后：公共亲和参数出的云口径能直接过 v2 适配层打到 v2 接口"""
    register_cloud_zones()
    cluster = Cluster.objects.create(
        name="routing-v2",
        bk_biz_id=0,
        cluster_type=ClusterType.TenDBHA.value,
        immute_domain="routing-v2.test.db",
        disaster_tolerance_level=AffinityEnum.CROS_SUBZONE.value,
        region="广州",
        zone_list=[1101, 1102],
        bk_cloud_region="ap-guangzhou",
        cloud_zone_list=["ap-guangzhou-3", "ap-guangzhou-4"],
    )
    machine = SimpleNamespace(
        ip="1.1.1.1",
        bk_host_id=1001,
        bk_sub_zone="广州-园区1",
        bk_sub_zone_id=1101,
        bk_rack_id=11,
        bk_cloud_zone="ap-guangzhou-3",
    )
    info = {"resource_spec": {"new_slave": {"spec_id": 1, "count": 1}}}
    # 与线上一致：位置参数由 patch_common_affinity 补，apply_v2 决定口径
    ResourceApplyParamBuilder.build_common_affinity(
        info, "new_slave", cluster, exclusive_hosts=[machine], apply_v2=True
    )
    details = [{"group_mark": "new_slave", **info["resource_spec"]["new_slave"]}]
    flow = make_flow(TicketType.MYSQL_ADD_SLAVE, details)

    with patch.object(BuilderFactory, "ticket_type__resource_apply_v2", {TicketType.MYSQL_ADD_SLAVE}), patch.object(
        DBResourceApi, "resource_apply_v2", return_value=STOP_RESP
    ) as mocked_v2:
        with pytest.raises(ResourceApplyException):
            flow.apply_resource({"bk_biz_id": 0, "bk_cloud_id": 0, "resource_spec": {}, "infos": []})

    params = mocked_v2.call_args.kwargs["params"]
    # 文档里云模式的位置维度就是 bk_cloud_zone
    assert params["affinity_dimension"] == "bk_cloud_zone"
    assert params["details"][0]["location_spec"] == {
        "bk_cloud_region": "ap-guangzhou",
        "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
    }
    assert params["details"][0]["current_hosts"][0]["bk_cloud_zone"] == "ap-guangzhou-3"
