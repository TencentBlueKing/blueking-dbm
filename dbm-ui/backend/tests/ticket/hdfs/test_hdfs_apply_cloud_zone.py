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

from backend.db_meta.api.cluster.hdfs.create import create as create_hdfs_cluster
from backend.db_services.dbbase.constants import IpSource
from backend.flow.utils.hdfs.hdfs_db_meta import HdfsDBMeta
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.hdfs.hdfs_apply import HdfsApplyFlowParamBuilder
from backend.ticket.constants import TicketType


def test_hdfs_apply_registered_as_v2_and_scale_replace_stay_v1():
    """仅 HDFS_APPLY 切 V2，扩容与替换维持 V1"""
    assert BuilderFactory.need_resource_apply_v2(TicketType.HDFS_APPLY) is True
    assert BuilderFactory.need_resource_apply_v2(TicketType.HDFS_SCALE_UP) is False
    assert BuilderFactory.need_resource_apply_v2(TicketType.HDFS_REPLACE) is False


def test_hdfs_apply_flow_param_builder_extracts_cloud_zone_list():
    """资源池部署从 namenode.location_spec 提取顶层 bk_cloud_zone_list"""
    builder = object.__new__(HdfsApplyFlowParamBuilder)
    builder.ticket = SimpleNamespace(ticket_type=TicketType.HDFS_APPLY)
    builder.ticket_data = {
        "cluster_name": "hdfs01",
        "db_app_abbr": "demo",
        "ip_source": IpSource.RESOURCE_POOL.value,
        "bk_cloud_region": "ap-guangzhou",
        "resource_spec": {
            "datanode": {
                "count": 2,
                "location_spec": {
                    "bk_cloud_region": "ap-guangzhou",
                    "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
                },
            },
            "namenode": {
                "count": 2,
                "location_spec": {
                    "bk_cloud_region": "ap-guangzhou",
                    "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
                },
            },
            "zookeeper": {
                "count": 3,
                "location_spec": {
                    "bk_cloud_region": "ap-guangzhou",
                    "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
                },
            },
        },
    }

    with patch(
        "backend.ticket.builders.hdfs.hdfs_apply.DBPasswordHandler.get_random_password",
        return_value="test-pwd",
    ):
        builder.format_ticket_data()

    assert builder.ticket_data["bk_cloud_zone_list"] == ["ap-guangzhou-3", "ap-guangzhou-4"]
    assert builder.ticket_data["zone_list"] == []
    assert builder.ticket_data["domain"] == "hdfs.hdfs01.demo.db"


def test_hdfs_apply_flow_param_builder_manual_input_empty_zones():
    """手工录入主机时 bk_cloud_zone_list 与 zone_list 均为空列表"""
    builder = object.__new__(HdfsApplyFlowParamBuilder)
    builder.ticket = SimpleNamespace(ticket_type=TicketType.HDFS_APPLY)
    builder.ticket_data = {
        "cluster_name": "hdfs02",
        "db_app_abbr": "demo",
        "ip_source": IpSource.MANUAL_INPUT.value,
    }

    with patch(
        "backend.ticket.builders.hdfs.hdfs_apply.DBPasswordHandler.get_random_password",
        return_value="test-pwd",
    ):
        builder.format_ticket_data()

    assert builder.ticket_data["bk_cloud_zone_list"] == []
    assert builder.ticket_data["zone_list"] == []


def test_hdfs_db_meta_apply_passes_cloud_region_and_zone_list():
    """HdfsDBMeta.hdfs_apply 传递 bk_cloud_region 与 cloud_zone_list，不依赖 city_code"""
    ticket_data = {
        "ticket_type": TicketType.HDFS_APPLY,
        "bk_biz_id": 3,
        "bk_cloud_id": 0,
        "cluster_name": "hdfs01",
        "cluster_alias": "alias",
        "domain": "hdfs.hdfs01.demo.db",
        "db_version": "2.6.0",
        "rpc_port": 9000,
        "created_by": "admin",
        "ip_source": IpSource.RESOURCE_POOL.value,
        "disaster_tolerance_level": "MAX_EACH_ZONE_EQUAL",
        "bk_cloud_region": "ap-guangzhou",
        "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
        "nodes": {
            "namenode": [{"ip": "127.0.0.1", "bk_cloud_id": 0}, {"ip": "127.0.0.2", "bk_cloud_id": 0}],
            "zookeeper": [
                {"ip": "127.0.0.3", "bk_cloud_id": 0},
                {"ip": "127.0.0.4", "bk_cloud_id": 0},
                {"ip": "127.0.0.5", "bk_cloud_id": 0},
            ],
            "datanode": [{"ip": "127.0.0.6", "bk_cloud_id": 0}, {"ip": "127.0.0.7", "bk_cloud_id": 0}],
        },
        "resource_spec": {
            "namenode": {"id": 1},
            "zookeeper": {"id": 2},
            "datanode": {"id": 3},
        },
    }
    db_meta = HdfsDBMeta(ticket_data=ticket_data)

    fake_cluster = MagicMock()

    with patch("backend.flow.utils.hdfs.hdfs_db_meta.atomic", return_value=nullcontext()), patch(
        "backend.flow.utils.hdfs.hdfs_db_meta.api.machine.create"
    ), patch("backend.flow.utils.hdfs.hdfs_db_meta.api.storage_instance.create", return_value=[]), patch(
        "backend.flow.utils.hdfs.hdfs_db_meta.api.cluster.hdfs.create", return_value=fake_cluster
    ) as mock_create, patch(
        "backend.flow.utils.hdfs.hdfs_db_meta.HdfsCCTopoOperator"
    ):
        assert db_meta.hdfs_apply() is True

    mock_create.assert_called_once()
    kwargs = mock_create.call_args.kwargs
    assert kwargs["bk_cloud_region"] == "ap-guangzhou"
    assert kwargs["cloud_zone_list"] == ["ap-guangzhou-3", "ap-guangzhou-4"]
    assert kwargs["disaster_tolerance_level"] == "MAX_EACH_ZONE_EQUAL"
    assert "region" not in kwargs


def test_hdfs_db_meta_apply_preserves_legacy_default_region_and_does_not_leak_city_name():
    """在途旧单据仅含 city_code 时：default 保留为随机地域，非 default 中文城市不写入 bk_cloud_region"""

    def _run_meta(city_code: str):
        ticket_data = {
            "ticket_type": TicketType.HDFS_APPLY,
            "bk_biz_id": 3,
            "bk_cloud_id": 0,
            "cluster_name": "hdfs-legacy",
            "cluster_alias": "",
            "domain": "hdfs.legacy.demo.db",
            "db_version": "2.6.0",
            "rpc_port": 9000,
            "created_by": "admin",
            "disaster_tolerance_level": "MAX_EACH_ZONE_EQUAL",
            "city_code": city_code,
            "ip_source": IpSource.MANUAL_INPUT.value,
            "nodes": {
                "namenode": [{"ip": "127.0.0.1", "bk_cloud_id": 0}, {"ip": "127.0.0.2", "bk_cloud_id": 0}],
                "zookeeper": [{"ip": "127.0.0.3", "bk_cloud_id": 0}],
                "datanode": [{"ip": "127.0.0.6", "bk_cloud_id": 0}],
            },
        }
        fake_cluster = MagicMock()
        with patch("backend.flow.utils.hdfs.hdfs_db_meta.atomic", return_value=nullcontext()), patch(
            "backend.flow.utils.hdfs.hdfs_db_meta.api.machine.create"
        ), patch("backend.flow.utils.hdfs.hdfs_db_meta.api.storage_instance.create", return_value=[]), patch(
            "backend.flow.utils.hdfs.hdfs_db_meta.api.cluster.hdfs.create", return_value=fake_cluster
        ) as mock_create, patch(
            "backend.flow.utils.hdfs.hdfs_db_meta.HdfsCCTopoOperator"
        ):
            HdfsDBMeta(ticket_data=ticket_data).hdfs_apply()
        return mock_create.call_args.kwargs

    default_kwargs = _run_meta("default")
    assert default_kwargs["bk_cloud_region"] == "default"

    city_kwargs = _run_meta("广州")
    assert city_kwargs["bk_cloud_region"] == ""


def test_hdfs_create_writes_cloud_fields_and_resolves_legacy_region_and_zones():
    """api.cluster.hdfs.create 写入 bk_cloud_region/cloud_zone_list，并回填 region/zone_list"""
    fake_machines = [
        SimpleNamespace(bk_city=SimpleNamespace(logical_city=SimpleNamespace(name="广州")), bk_sub_zone_id=101),
        SimpleNamespace(bk_city=SimpleNamespace(logical_city=SimpleNamespace(name="广州")), bk_sub_zone_id=102),
    ]
    storages = [
        {"ip": "127.0.0.1", "port": 9000},
        {"ip": "127.0.0.2", "port": 50010},
    ]

    fake_cluster = MagicMock()
    fake_entry = MagicMock()
    fake_dn_qs = MagicMock()
    fake_dn_qs.exists.return_value = False

    with patch(
        "backend.db_meta.api.cluster.hdfs.create.common.filter_out_instance_obj",
        side_effect=[[], fake_dn_qs],
    ), patch("backend.db_meta.api.cluster.hdfs.create.StorageInstance.objects"), patch(
        "backend.db_meta.api.cluster.hdfs.create.Machine.objects.filter"
    ) as mock_machine_filter, patch(
        "backend.db_meta.api.cluster.hdfs.create.Cluster.objects.create", return_value=fake_cluster
    ) as mock_cluster_create, patch(
        "backend.db_meta.api.cluster.hdfs.create.ClusterEntry.objects.create", return_value=fake_entry
    ):
        mock_machine_filter.return_value.select_related.return_value = fake_machines
        create_hdfs_cluster.__wrapped__(
            bk_cloud_id=0,
            bk_biz_id=3,
            name="hdfs01",
            alias="alias",
            immute_domain="hdfs.hdfs01.demo.db",
            major_version="2.6.0",
            db_module_id=0,
            storages=storages,
            creator="admin",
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


def test_hdfs_create_random_region_resolves_default_and_empty_zone_list():
    """随机地域（default）写入 region='default' 且 zone_list=[]"""
    storages = [{"ip": "127.0.0.1", "port": 9000}]
    fake_cluster = MagicMock()
    fake_entry = MagicMock()
    fake_dn_qs = MagicMock()
    fake_dn_qs.exists.return_value = False

    with patch(
        "backend.db_meta.api.cluster.hdfs.create.common.filter_out_instance_obj",
        side_effect=[[], fake_dn_qs],
    ), patch("backend.db_meta.api.cluster.hdfs.create.StorageInstance.objects"), patch(
        "backend.db_meta.api.cluster.hdfs.create.Machine.objects.filter"
    ) as mock_machine_filter, patch(
        "backend.db_meta.api.cluster.hdfs.create.Cluster.objects.create", return_value=fake_cluster
    ) as mock_cluster_create, patch(
        "backend.db_meta.api.cluster.hdfs.create.ClusterEntry.objects.create", return_value=fake_entry
    ):
        mock_machine_filter.return_value.select_related.return_value = []
        create_hdfs_cluster.__wrapped__(
            bk_cloud_id=0,
            bk_biz_id=3,
            name="hdfs02",
            alias="",
            immute_domain="hdfs.hdfs02.demo.db",
            major_version="2.6.0",
            db_module_id=0,
            storages=storages,
            creator="admin",
            disaster_tolerance_level="MAX_EACH_ZONE_EQUAL",
            bk_cloud_region="default",
            cloud_zone_list=[],
        )

    create_kwargs = mock_cluster_create.call_args.kwargs
    assert create_kwargs["bk_cloud_region"] == "default"
    assert create_kwargs["cloud_zone_list"] == []
    assert create_kwargs["region"] == "default"
    assert create_kwargs["zone_list"] == []
