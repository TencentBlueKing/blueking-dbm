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
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from backend.db_meta.api.cluster.doris.create import create as create_doris_cluster
from backend.db_services.dbbase.constants import IpSource
from backend.flow.engine.bamboo.scene.doris.doris_base_flow import DorisBaseFlow
from backend.flow.engine.bamboo.scene.doris.doris_resource_flow import DorisResourceFlow
from backend.flow.utils.doris.doris_db_meta import DorisDBMeta
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.doris.doris_apply import DorisApplyFlowParamBuilder
from backend.ticket.constants import TicketType


def test_doris_apply_registered_as_v2_and_scale_replace_stay_v1():
    """仅 DORIS_APPLY 切 V2，扩容与替换维持 V1"""
    assert BuilderFactory.need_resource_apply_v2(TicketType.DORIS_APPLY) is True
    assert BuilderFactory.need_resource_apply_v2(TicketType.DORIS_SCALE_UP) is False
    assert BuilderFactory.need_resource_apply_v2(TicketType.DORIS_REPLACE) is False


def test_doris_apply_flow_param_builder_extracts_cloud_zone_list():
    """资源池部署从 follower.location_spec 提取顶层 bk_cloud_zone_list"""
    builder = object.__new__(DorisApplyFlowParamBuilder)
    builder.ticket = SimpleNamespace(ticket_type=TicketType.DORIS_APPLY)
    builder.ticket_data = {
        "cluster_name": "doris01",
        "db_app_abbr": "demo",
        "ip_source": IpSource.RESOURCE_POOL.value,
        "bk_cloud_region": "ap-guangzhou",
        "resource_spec": {
            "follower": {
                "count": 3,
                "location_spec": {
                    "bk_cloud_region": "ap-guangzhou",
                    "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
                },
            },
            "hot": {
                "count": 2,
                "location_spec": {
                    "bk_cloud_region": "ap-guangzhou",
                    "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
                },
            },
        },
    }

    with patch(
        "backend.ticket.builders.doris.doris_apply.DBPasswordHandler.get_random_password",
        return_value="test-pwd",
    ):
        builder.format_ticket_data()

    assert builder.ticket_data["bk_cloud_zone_list"] == ["ap-guangzhou-3", "ap-guangzhou-4"]
    assert builder.ticket_data["zone_list"] == []
    assert builder.ticket_data["domain"] == "doris.doris01.demo.db"


def test_doris_apply_flow_param_builder_manual_input_empty_zones():
    """手工录入主机时 bk_cloud_zone_list 与 zone_list 均为空列表"""
    builder = object.__new__(DorisApplyFlowParamBuilder)
    builder.ticket = SimpleNamespace(ticket_type=TicketType.DORIS_APPLY)
    builder.ticket_data = {
        "cluster_name": "doris02",
        "db_app_abbr": "demo",
        "ip_source": IpSource.MANUAL_INPUT.value,
    }

    with patch(
        "backend.ticket.builders.doris.doris_apply.DBPasswordHandler.get_random_password",
        return_value="test-pwd",
    ):
        builder.format_ticket_data()

    assert builder.ticket_data["bk_cloud_zone_list"] == []
    assert builder.ticket_data["zone_list"] == []


def test_doris_base_flow_apply_passthroughs_cloud_fields_and_disaster_tolerance():
    """DorisBaseFlow 在 DORIS_APPLY 场景透传 bk_cloud_region、bk_cloud_zone_list 与 disaster_tolerance_level"""
    ticket_data = {
        "ticket_type": TicketType.DORIS_APPLY,
        "bk_biz_id": 3,
        "bk_cloud_id": 0,
        "uid": "100",
        "created_by": "admin",
        "ip_source": IpSource.RESOURCE_POOL.value,
        "cluster_name": "doris01",
        "db_version": "2.0.4",
        "domain": "doris.doris01.demo.db",
        "http_port": 8030,
        "query_port": 9030,
        "city_code": "",
        "bk_cloud_region": "ap-guangzhou",
        "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
        "disaster_tolerance_level": "MAX_EACH_ZONE_EQUAL",
        "username": "user",
        "password": "pwd",
        "nodes": {},
        "resource_spec": {},
    }
    fake_dbconf = {"content": {"be": {}, "fe": {}}}
    fake_runtime = {"content": {}}

    with patch(
        "backend.flow.engine.bamboo.scene.doris.doris_base_flow.DBConfigApi.query_conf_item",
        side_effect=[fake_dbconf, fake_runtime],
    ):
        base_flow = DorisBaseFlow(root_id="root-1", data=ticket_data)
        flow_data = base_flow.get_flow_base_data()

    assert flow_data["bk_cloud_region"] == "ap-guangzhou"
    assert flow_data["bk_cloud_zone_list"] == ["ap-guangzhou-3", "ap-guangzhou-4"]
    assert flow_data["disaster_tolerance_level"] == "MAX_EACH_ZONE_EQUAL"


def test_doris_resource_flow_resolves_cos_region():
    """DorisResourceFlow 兼容配置映射、直用非 default 云地域、旧 city_code 及随机地域"""

    def _resolve(data, setting_map):
        fake_dbconf = {"content": {"be": {}, "fe": {}}}
        fake_runtime = {"content": {}}
        base_data = {
            "ticket_type": TicketType.DORIS_APPLY,
            "bk_biz_id": 3,
            "bk_cloud_id": 0,
            "cluster_name": "doris01",
            "db_version": "2.0.4",
            "domain": "doris.doris01.demo.db",
            "http_port": 8030,
            "query_port": 9030,
            "nodes": {},
            **data,
        }
        with patch(
            "backend.flow.engine.bamboo.scene.doris.doris_base_flow.DBConfigApi.query_conf_item",
            side_effect=[fake_dbconf, fake_runtime],
        ), patch(
            "backend.flow.engine.bamboo.scene.doris.doris_resource_flow.SystemSettings.get_setting_value",
            return_value=setting_map,
        ), patch(
            "backend.flow.engine.bamboo.scene.doris.doris_resource_flow.DorisResource.objects.filter"
        ) as mock_filter:
            mock_filter.return_value.first.return_value = None
            res_flow = DorisResourceFlow(root_id="root-1", data=base_data)
        return res_flow.data["cos_region"]

    # 1. DORIS_COS_REGION 显式配置了云地域映射时优先命中
    assert (
        _resolve({"bk_cloud_region": "ap-shenzhen-fsi", "city_code": ""}, {"ap-shenzhen-fsi": "ap-guangzhou"})
        == "ap-guangzhou"
    )
    # 2. 未在映射表中配置云地域时，非 default 云地域直接作为 cos_region
    assert _resolve({"bk_cloud_region": "ap-shanghai", "city_code": ""}, {"深圳": "ap-guangzhou"}) == "ap-shanghai"
    # 3. 存量集群或在途旧单仅有 city_code 时沿用旧映射
    assert _resolve({"bk_cloud_region": "", "city_code": "深圳"}, {"深圳": "ap-guangzhou"}) == "ap-guangzhou"
    # 4. 随机地域 default 不直接作为 COS region；命中 default 映射才返回
    assert _resolve({"bk_cloud_region": "default", "city_code": ""}, {"深圳": "ap-guangzhou"}) == ""
    assert _resolve({"bk_cloud_region": "default", "city_code": ""}, {"default": "ap-guangzhou"}) == "ap-guangzhou"


def test_doris_db_meta_apply_passes_cloud_region_zone_list_and_disaster_tolerance():
    """DorisDBMeta.doris_apply 传递 bk_cloud_region、cloud_zone_list 与 disaster_tolerance_level，不依赖 city_code"""
    ticket_data = {
        "ticket_type": TicketType.DORIS_APPLY,
        "bk_biz_id": 3,
        "bk_cloud_id": 0,
        "cluster_name": "doris01",
        "cluster_alias": "alias",
        "domain": "doris.doris01.demo.db",
        "db_version": "2.0.4",
        "query_port": 9030,
        "created_by": "admin",
        "ip_source": IpSource.RESOURCE_POOL.value,
        "disaster_tolerance_level": "MAX_EACH_ZONE_EQUAL",
        "bk_cloud_region": "ap-guangzhou",
        "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
        "nodes": {
            "follower": [{"ip": "127.0.0.1", "bk_cloud_id": 0}],
            "hot": [{"ip": "127.0.0.2", "bk_cloud_id": 0}],
        },
        "resource_spec": {
            "follower": {"id": 1},
            "hot": {"id": 2},
        },
    }
    db_meta = DorisDBMeta(ticket_data=ticket_data)

    with patch("backend.flow.utils.doris.doris_db_meta.atomic", return_value=nullcontext()), patch(
        "backend.flow.utils.doris.doris_db_meta.api.machine.create"
    ), patch("backend.flow.utils.doris.doris_db_meta.api.storage_instance.create"), patch(
        "backend.flow.utils.doris.doris_db_meta.api.cluster.doris.create"
    ) as mock_create:
        assert db_meta.doris_apply() is True

    mock_create.assert_called_once()
    kwargs = mock_create.call_args.kwargs
    assert kwargs["bk_cloud_region"] == "ap-guangzhou"
    assert kwargs["cloud_zone_list"] == ["ap-guangzhou-3", "ap-guangzhou-4"]
    assert kwargs["disaster_tolerance_level"] == "MAX_EACH_ZONE_EQUAL"
    assert "region" not in kwargs


def test_doris_db_meta_apply_preserves_legacy_default_region_and_does_not_leak_city_name():
    """在途旧单据仅含 city_code 时：default 保留为随机地域，非 default 中文城市不写入 bk_cloud_region"""

    def _run_meta(city_code: str):
        ticket_data = {
            "ticket_type": TicketType.DORIS_APPLY,
            "bk_biz_id": 3,
            "bk_cloud_id": 0,
            "cluster_name": "doris-legacy",
            "cluster_alias": "",
            "domain": "doris.legacy.demo.db",
            "db_version": "2.0.4",
            "query_port": 9030,
            "created_by": "admin",
            "city_code": city_code,
            "ip_source": IpSource.MANUAL_INPUT.value,
            "nodes": {
                "follower": [{"ip": "127.0.0.1", "bk_cloud_id": 0}],
                "hot": [{"ip": "127.0.0.2", "bk_cloud_id": 0}],
            },
        }
        with patch("backend.flow.utils.doris.doris_db_meta.atomic", return_value=nullcontext()), patch(
            "backend.flow.utils.doris.doris_db_meta.api.machine.create"
        ), patch("backend.flow.utils.doris.doris_db_meta.api.storage_instance.create"), patch(
            "backend.flow.utils.doris.doris_db_meta.api.cluster.doris.create"
        ) as mock_create:
            DorisDBMeta(ticket_data=ticket_data).doris_apply()
        return mock_create.call_args.kwargs

    default_kwargs = _run_meta("default")
    assert default_kwargs["bk_cloud_region"] == "default"
    assert default_kwargs["disaster_tolerance_level"] == ""

    city_kwargs = _run_meta("广州")
    assert city_kwargs["bk_cloud_region"] == ""


def test_doris_create_writes_cloud_fields_disaster_tolerance_and_resolves_legacy_region_and_zones():
    """api.cluster.doris.create 写入 bk_cloud_region/cloud_zone_list/disaster_tolerance_level，并回填 region/zone_list"""
    fake_machines = [
        SimpleNamespace(bk_city=SimpleNamespace(logical_city=SimpleNamespace(name="广州")), bk_sub_zone_id=101),
        SimpleNamespace(bk_city=SimpleNamespace(logical_city=SimpleNamespace(name="广州")), bk_sub_zone_id=102),
    ]
    storages = [
        {"ip": "127.0.0.1", "port": 9030},
        {"ip": "127.0.0.2", "port": 8040},
    ]

    fake_cluster = MagicMock()
    fake_entry = MagicMock()
    fake_observer_qs = MagicMock()
    fake_observer_qs.exists.return_value = False
    fake_follower_qs = MagicMock()

    with patch(
        "backend.db_meta.api.cluster.doris.create.common.filter_out_instance_obj",
        side_effect=[[], fake_observer_qs, fake_follower_qs],
    ), patch("backend.db_meta.api.cluster.doris.create.StorageInstance.objects"), patch(
        "backend.db_meta.api.cluster.doris.create.Machine.objects.filter"
    ) as mock_machine_filter, patch(
        "backend.db_meta.api.cluster.doris.create.Cluster.objects.create", return_value=fake_cluster
    ) as mock_cluster_create, patch(
        "backend.db_meta.api.cluster.doris.create.ClusterEntry.objects.create", return_value=fake_entry
    ), patch(
        "backend.db_meta.api.cluster.doris.create.DorisCCTopoOperator"
    ):
        mock_machine_filter.return_value.select_related.return_value = fake_machines
        create_doris_cluster.__wrapped__(
            bk_cloud_id=0,
            bk_biz_id=3,
            name="doris01",
            alias="alias",
            immute_domain="doris.doris01.demo.db",
            db_module_id=0,
            storages=storages,
            creator="admin",
            major_version="2.0.4",
            disaster_tolerance_level="MAX_EACH_ZONE_EQUAL",
            bk_cloud_region="ap-guangzhou",
            cloud_zone_list=["ap-guangzhou-3", "ap-guangzhou-4"],
        )

    create_kwargs = mock_cluster_create.call_args.kwargs
    assert create_kwargs["bk_cloud_region"] == "ap-guangzhou"
    assert create_kwargs["cloud_zone_list"] == ["ap-guangzhou-3", "ap-guangzhou-4"]
    assert create_kwargs["disaster_tolerance_level"] == "MAX_EACH_ZONE_EQUAL"
    assert create_kwargs["region"] == "广州"
    assert create_kwargs["zone_list"] == [101, 102]


def test_doris_create_random_region_resolves_default_and_empty_zone_list():
    """随机地域（default）写入 region='default' 且 zone_list=[]"""
    storages = [{"ip": "127.0.0.1", "port": 9030}]
    fake_cluster = MagicMock()
    fake_entry = MagicMock()
    fake_observer_qs = MagicMock()
    fake_observer_qs.exists.return_value = False
    fake_follower_qs = MagicMock()

    with patch(
        "backend.db_meta.api.cluster.doris.create.common.filter_out_instance_obj",
        side_effect=[[], fake_observer_qs, fake_follower_qs],
    ), patch("backend.db_meta.api.cluster.doris.create.StorageInstance.objects"), patch(
        "backend.db_meta.api.cluster.doris.create.Machine.objects.filter"
    ) as mock_machine_filter, patch(
        "backend.db_meta.api.cluster.doris.create.Cluster.objects.create", return_value=fake_cluster
    ) as mock_cluster_create, patch(
        "backend.db_meta.api.cluster.doris.create.ClusterEntry.objects.create", return_value=fake_entry
    ), patch(
        "backend.db_meta.api.cluster.doris.create.DorisCCTopoOperator"
    ):
        mock_machine_filter.return_value.select_related.return_value = []
        create_doris_cluster.__wrapped__(
            bk_cloud_id=0,
            bk_biz_id=3,
            name="doris02",
            alias="",
            immute_domain="doris.doris02.demo.db",
            db_module_id=0,
            storages=storages,
            creator="admin",
            major_version="2.0.4",
            disaster_tolerance_level="MAX_EACH_ZONE_EQUAL",
            bk_cloud_region="default",
            cloud_zone_list=[],
        )

    create_kwargs = mock_cluster_create.call_args.kwargs
    assert create_kwargs["bk_cloud_region"] == "default"
    assert create_kwargs["cloud_zone_list"] == []
    assert create_kwargs["disaster_tolerance_level"] == "MAX_EACH_ZONE_EQUAL"
    assert create_kwargs["region"] == "default"
    assert create_kwargs["zone_list"] == []
