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

import pytest

from backend.db_meta.api.cluster.kafka.create import create as create_kafka_cluster
from backend.db_services.dbbase.constants import IpSource
from backend.db_services.dbresource.apply_protocol import build_v2_apply_params
from backend.dbm_aiagent.mcp_tools.kafka.impl.kafka_bill import submit_kafka_apply_bill
from backend.dbm_aiagent.mcp_tools.kafka.serializers.kafka_bill import SubmitBillKafkaApplyInputSerializer
from backend.flow.utils.kafka.kafka_db_meta import KafkaMeta
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.kafka.kafka_apply import KafkaApplyFlowParamBuilder
from backend.ticket.constants import TicketType


def test_kafka_apply_registered_as_v2_and_scale_replace_stay_v1():
    """仅 KAFKA_APPLY 切 V2，扩容与替换维持 V1"""
    assert BuilderFactory.need_resource_apply_v2(TicketType.KAFKA_APPLY) is True
    assert BuilderFactory.need_resource_apply_v2(TicketType.KAFKA_SCALE_UP) is False
    assert BuilderFactory.need_resource_apply_v2(TicketType.KAFKA_REPLACE) is False


def test_kafka_apply_flow_param_builder_extracts_cloud_zone_list():
    """资源池部署从 broker.location_spec 提取顶层 bk_cloud_zone_list"""
    builder = object.__new__(KafkaApplyFlowParamBuilder)
    builder.ticket = SimpleNamespace(ticket_type=TicketType.KAFKA_APPLY)
    builder.ticket_data = {
        "cluster_name": "kafka01",
        "db_app_abbr": "demo",
        "ip_source": IpSource.RESOURCE_POOL.value,
        "bk_cloud_region": "ap-guangzhou",
        "resource_spec": {
            "broker": {
                "count": 3,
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
        "backend.ticket.builders.kafka.kafka_apply.DBPasswordHandler.get_random_password",
        return_value="test-pwd",
    ):
        builder.format_ticket_data()

    assert builder.ticket_data["bk_cloud_zone_list"] == ["ap-guangzhou-3", "ap-guangzhou-4"]
    assert builder.ticket_data["zone_list"] == []
    assert builder.ticket_data["domain"] == "kafka.kafka01.demo.db"


def test_kafka_apply_flow_param_builder_manual_input_empty_zones():
    """手工录入主机时 bk_cloud_zone_list 与 zone_list 均为空列表"""
    builder = object.__new__(KafkaApplyFlowParamBuilder)
    builder.ticket = SimpleNamespace(ticket_type=TicketType.KAFKA_APPLY)
    builder.ticket_data = {
        "cluster_name": "kafka02",
        "db_app_abbr": "demo",
        "ip_source": IpSource.MANUAL_INPUT.value,
    }

    with patch(
        "backend.ticket.builders.kafka.kafka_apply.DBPasswordHandler.get_random_password",
        return_value="test-pwd",
    ):
        builder.format_ticket_data()

    assert builder.ticket_data["bk_cloud_zone_list"] == []
    assert builder.ticket_data["zone_list"] == []


def test_kafka_db_meta_apply_passes_cloud_region_and_zone_list():
    """KafkaDBMeta.kafka_apply 传递 bk_cloud_region 与 cloud_zone_list，不依赖 city_code"""
    ticket_data = {
        "bk_biz_id": 3,
        "bk_cloud_id": 0,
        "cluster_name": "kafka01",
        "cluster_alias": "alias",
        "domain": "kafka.kafka01.demo.db",
        "db_version": "3.6.0",
        "port": 9092,
        "created_by": "admin",
        "ip_source": IpSource.RESOURCE_POOL.value,
        "disaster_tolerance_level": "MAX_EACH_ZONE_EQUAL",
        "bk_cloud_region": "ap-guangzhou",
        "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
        "nodes": {
            "broker": [{"ip": "127.0.0.1", "bk_cloud_id": 0}],
            "zookeeper": [{"ip": "127.0.0.2", "bk_cloud_id": 0}],
        },
        "resource_spec": {
            "broker": {"id": 1},
            "zookeeper": {"id": 2},
        },
    }
    db_meta = KafkaMeta(ticket_data=ticket_data)

    fake_cluster = MagicMock()
    fake_cluster.storageinstance_set.filter.return_value = []

    with patch("backend.flow.utils.kafka.kafka_db_meta.atomic", return_value=nullcontext()), patch(
        "backend.flow.utils.kafka.kafka_db_meta.api.machine.create"
    ), patch("backend.flow.utils.kafka.kafka_db_meta.api.storage_instance.create"), patch(
        "backend.flow.utils.kafka.kafka_db_meta.api.cluster.kafka.create", return_value=fake_cluster
    ) as mock_create, patch(
        "backend.flow.utils.kafka.kafka_db_meta.KafkaCCTopoOperator"
    ):
        assert db_meta.kafka_apply() is True

    mock_create.assert_called_once()
    kwargs = mock_create.call_args.kwargs
    assert kwargs["bk_cloud_region"] == "ap-guangzhou"
    assert kwargs["cloud_zone_list"] == ["ap-guangzhou-3", "ap-guangzhou-4"]
    assert "region" not in kwargs


def test_kafka_create_writes_cloud_fields_and_resolves_legacy_region_and_zones():
    """api.cluster.kafka.create 写入 bk_cloud_region/cloud_zone_list，并回填 region/zone_list"""
    fake_machines = [
        SimpleNamespace(bk_city=SimpleNamespace(logical_city=SimpleNamespace(name="广州")), bk_sub_zone_id=101),
        SimpleNamespace(bk_city=SimpleNamespace(logical_city=SimpleNamespace(name="广州")), bk_sub_zone_id=102),
    ]
    storages = [
        {"ip": "127.0.0.1", "port": 9092},
        {"ip": "127.0.0.2", "port": 2181},
    ]

    fake_cluster = MagicMock()
    fake_entry = MagicMock()
    fake_broker_qs = MagicMock()
    fake_broker_qs.exists.return_value = False

    with patch(
        "backend.db_meta.api.cluster.kafka.create.common.filter_out_instance_obj",
        side_effect=[[], fake_broker_qs],
    ), patch("backend.db_meta.api.cluster.kafka.create.StorageInstance.objects"), patch(
        "backend.db_meta.api.cluster.kafka.create.Machine.objects.filter"
    ) as mock_machine_filter, patch(
        "backend.db_meta.api.cluster.kafka.create.Cluster.objects.create", return_value=fake_cluster
    ) as mock_cluster_create, patch(
        "backend.db_meta.api.cluster.kafka.create.ClusterEntry.objects.create", return_value=fake_entry
    ):
        mock_machine_filter.return_value.select_related.return_value = fake_machines
        create_kafka_cluster.__wrapped__(
            bk_cloud_id=0,
            bk_biz_id=3,
            name="kafka01",
            alias="alias",
            immute_domain="kafka.kafka01.demo.db",
            db_module_id=0,
            db_version="3.6.0",
            storages=storages,
            creator="admin",
            disaster_tolerance_level="MAX_EACH_ZONE_EQUAL",
            bk_cloud_region="ap-guangzhou",
            cloud_zone_list=["ap-guangzhou-3", "ap-guangzhou-4"],
        )

    create_kwargs = mock_cluster_create.call_args.kwargs
    assert create_kwargs["bk_cloud_region"] == "ap-guangzhou"
    assert create_kwargs["cloud_zone_list"] == ["ap-guangzhou-3", "ap-guangzhou-4"]
    assert create_kwargs["region"] == "广州"
    assert create_kwargs["zone_list"] == [101, 102]


def test_kafka_create_random_region_resolves_default_and_empty_zone_list():
    """随机地域（default）写入 region='default' 且 zone_list=[]"""
    storages = [{"ip": "127.0.0.1", "port": 9092}]
    fake_cluster = MagicMock()
    fake_entry = MagicMock()
    fake_broker_qs = MagicMock()
    fake_broker_qs.exists.return_value = False

    with patch(
        "backend.db_meta.api.cluster.kafka.create.common.filter_out_instance_obj",
        side_effect=[[], fake_broker_qs],
    ), patch("backend.db_meta.api.cluster.kafka.create.StorageInstance.objects"), patch(
        "backend.db_meta.api.cluster.kafka.create.Machine.objects.filter"
    ) as mock_machine_filter, patch(
        "backend.db_meta.api.cluster.kafka.create.Cluster.objects.create", return_value=fake_cluster
    ) as mock_cluster_create, patch(
        "backend.db_meta.api.cluster.kafka.create.ClusterEntry.objects.create", return_value=fake_entry
    ):
        mock_machine_filter.return_value.select_related.return_value = []
        create_kafka_cluster.__wrapped__(
            bk_cloud_id=0,
            bk_biz_id=3,
            name="kafka02",
            alias="",
            immute_domain="kafka.kafka02.demo.db",
            db_module_id=0,
            db_version="3.6.0",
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


def test_submit_kafka_apply_bill_builds_v2_location_spec():
    """MCP 部署提单生成符合 V2 协议的 location_spec，能通过 build_v2_apply_params 校验"""
    fake_spec = SimpleNamespace(capacity=100, cpu={}, mem={}, qps={}, spec_name="test", storage_spec=[])
    fake_ticket = SimpleNamespace(pk=123, url="http://example.com/ticket/123")

    with patch("backend.dbm_aiagent.mcp_tools.kafka.impl.kafka_bill.Spec.objects.get", return_value=fake_spec), patch(
        "backend.dbm_aiagent.mcp_tools.kafka.impl.kafka_bill.DBPasswordHandler.get_random_password",
        return_value="test-pwd",
    ), patch(
        "backend.dbm_aiagent.mcp_tools.kafka.impl.kafka_bill.Ticket.create_ticket", return_value=fake_ticket
    ) as mock_create_ticket:
        result = submit_kafka_apply_bill(
            bk_biz_id=3,
            cluster_name="kafka01",
            db_app_abbr="demo",
            ip_source=IpSource.RESOURCE_POOL.value,
            bk_cloud_region="ap-guangzhou",
            bk_cloud_zone_list=["ap-guangzhou-3", "ap-guangzhou-4"],
            resource_spec={
                "broker": {"spec_id": 1, "count": 3},
                "zookeeper": {"spec_id": 2, "count": 3},
            },
        )

    assert result == {"bill_id": 123, "bill_url": "http://example.com/ticket/123"}
    details = mock_create_ticket.call_args.kwargs["details"]
    assert details["city_code"] == ""
    assert details["bk_cloud_region"] == "ap-guangzhou"
    assert details["bk_cloud_zone_list"] == ["ap-guangzhou-3", "ap-guangzhou-4"]

    for role in ("broker", "zookeeper"):
        assert details["resource_spec"][role]["location_spec"] == {
            "bk_cloud_region": "ap-guangzhou",
            "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
        }

    v2_payload = build_v2_apply_params(
        {
            "bill_id": "123",
            "bill_type": TicketType.KAFKA_APPLY,
            "details": [{"group_mark": role, **details["resource_spec"][role]} for role in ("broker", "zookeeper")],
        }
    )
    assert v2_payload["affinity_dimension"] == "bk_cloud_zone"
    for item in v2_payload["details"]:
        assert item["location_spec"] == {
            "bk_cloud_region": "ap-guangzhou",
            "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
        }


def test_submit_kafka_apply_serializer_accepts_cloud_region_without_city_code():
    """MCP 部署序列化器支持仅传 bk_cloud_region + bk_cloud_zone_list，不要求 city_code"""
    slz = SubmitBillKafkaApplyInputSerializer(
        data={
            "bk_biz_id": 3,
            "cluster_name": "kafka01",
            "db_app_abbr": "demo",
            "bk_cloud_region": "ap-guangzhou",
            "bk_cloud_zone_list": ["ap-guangzhou-3"],
            "ip_source": "resource_pool",
            "resource_spec": {"zookeeper": {"count": 3, "spec_id": 1}, "broker": {"count": 3, "spec_id": 1}},
        }
    )
    assert slz.is_valid(), slz.errors
    assert slz.validated_data["bk_cloud_region"] == "ap-guangzhou"
    assert slz.validated_data["bk_cloud_zone_list"] == ["ap-guangzhou-3"]
    assert slz.validated_data["city_code"] == ""

    slz_blank = SubmitBillKafkaApplyInputSerializer(
        data={
            "bk_biz_id": 3,
            "cluster_name": "kafka01",
            "db_app_abbr": "demo",
            "bk_cloud_region": "",
            "ip_source": "resource_pool",
            "resource_spec": {"zookeeper": {"count": 3, "spec_id": 1}, "broker": {"count": 3, "spec_id": 1}},
        }
    )
    assert slz_blank.is_valid(), slz_blank.errors
    assert slz_blank.validated_data["bk_cloud_region"] == "default"


def test_kafka_db_meta_apply_preserves_legacy_default_region_and_does_not_leak_city_name():
    """在途旧单据仅含 city_code 时：default 保留为随机地域，非 default 中文城市不写入 bk_cloud_region"""

    def _run_meta(city_code: str):
        ticket_data = {
            "bk_biz_id": 3,
            "cluster_name": "kafka-legacy",
            "cluster_alias": "",
            "domain": "kafka.legacy.demo.db",
            "db_version": "3.6.0",
            "created_by": "admin",
            "disaster_tolerance_level": "MAX_EACH_ZONE_EQUAL",
            "city_code": city_code,
            "port": 9092,
            "ip_source": IpSource.MANUAL_INPUT.value,
            "nodes": {
                "broker": [{"ip": "127.0.0.1", "bk_cloud_id": 0}],
                "zookeeper": [{"ip": "127.0.0.2", "bk_cloud_id": 0}],
            },
        }
        fake_cluster = MagicMock()
        fake_cluster.storageinstance_set.filter.return_value = []
        with patch("backend.flow.utils.kafka.kafka_db_meta.atomic", return_value=nullcontext()), patch(
            "backend.flow.utils.kafka.kafka_db_meta.api.machine.create"
        ), patch("backend.flow.utils.kafka.kafka_db_meta.api.storage_instance.create"), patch(
            "backend.flow.utils.kafka.kafka_db_meta.api.cluster.kafka.create", return_value=fake_cluster
        ) as mock_create, patch(
            "backend.flow.utils.kafka.kafka_db_meta.KafkaCCTopoOperator"
        ):
            KafkaMeta(ticket_data=ticket_data).kafka_apply()
        return mock_create.call_args.kwargs

    default_kwargs = _run_meta("default")
    assert default_kwargs["bk_cloud_region"] == "default"

    city_kwargs = _run_meta("广州")
    assert city_kwargs["bk_cloud_region"] == ""


def test_submit_kafka_apply_bill_overrides_role_location_spec_with_top_level_region():
    """MCP 提单以顶层云地域与可用区为唯一真源，覆盖角色内自定义或空的 location_spec"""
    fake_spec = SimpleNamespace(capacity=100, cpu={}, mem={}, qps={}, spec_name="test", storage_spec=[])
    fake_ticket = SimpleNamespace(pk=124, url="http://example.com/ticket/124")

    with patch("backend.dbm_aiagent.mcp_tools.kafka.impl.kafka_bill.Spec.objects.get", return_value=fake_spec), patch(
        "backend.dbm_aiagent.mcp_tools.kafka.impl.kafka_bill.DBPasswordHandler.get_random_password",
        return_value="test-pwd",
    ), patch(
        "backend.dbm_aiagent.mcp_tools.kafka.impl.kafka_bill.Ticket.create_ticket", return_value=fake_ticket
    ) as mock_create_ticket:
        submit_kafka_apply_bill(
            bk_biz_id=3,
            cluster_name="kafka01",
            db_app_abbr="demo",
            ip_source=IpSource.RESOURCE_POOL.value,
            bk_cloud_region="ap-guangzhou",
            bk_cloud_zone_list=["ap-guangzhou-3"],
            resource_spec={
                "broker": {"spec_id": 1, "count": 3, "location_spec": {}},
                "zookeeper": {"spec_id": 2, "count": 3, "location_spec": {"city": "上海"}},
            },
        )

    details = mock_create_ticket.call_args.kwargs["details"]
    for role in ("broker", "zookeeper"):
        assert details["resource_spec"][role]["location_spec"] == {
            "bk_cloud_region": "ap-guangzhou",
            "bk_cloud_zone_list": ["ap-guangzhou-3"],
        }


def test_submit_kafka_apply_rejects_deprecated_non_default_city_code():
    """MCP 传入非 default 的旧 city_code 时明确拒绝，避免静默降级为随机部署"""
    base_data = {
        "bk_biz_id": 3,
        "cluster_name": "kafka01",
        "db_app_abbr": "demo",
        "ip_source": "resource_pool",
        "resource_spec": {"zookeeper": {"count": 3, "spec_id": 1}, "broker": {"count": 3, "spec_id": 1}},
    }
    slz_invalid = SubmitBillKafkaApplyInputSerializer(data={**base_data, "city_code": "广州"})
    assert not slz_invalid.is_valid()
    assert "city_code" in str(slz_invalid.errors)

    slz_default = SubmitBillKafkaApplyInputSerializer(data={**base_data, "city_code": "default"})
    assert slz_default.is_valid(), slz_default.errors

    with pytest.raises(ValueError, match="city_code"):
        submit_kafka_apply_bill(
            bk_biz_id=3,
            cluster_name="kafka01",
            db_app_abbr="demo",
            ip_source=IpSource.RESOURCE_POOL.value,
            city_code="广州",
            resource_spec={"zookeeper": {"count": 3, "spec_id": 1}, "broker": {"count": 3, "spec_id": 1}},
        )


def test_submit_kafka_apply_rejects_cloud_zones_without_cloud_region():
    """MCP 仅传 bk_cloud_zone_list 而未指定非 default 的 bk_cloud_region 时在提单校验阶段拦截"""
    slz = SubmitBillKafkaApplyInputSerializer(
        data={
            "bk_biz_id": 3,
            "cluster_name": "kafka01",
            "db_app_abbr": "demo",
            "bk_cloud_zone_list": ["ap-guangzhou-3"],
            "ip_source": "resource_pool",
            "resource_spec": {"zookeeper": {"count": 3, "spec_id": 1}, "broker": {"count": 3, "spec_id": 1}},
        }
    )
    assert not slz.is_valid()
    assert "bk_cloud_region" in str(slz.errors)

    with pytest.raises(ValueError, match="bk_cloud_region"):
        submit_kafka_apply_bill(
            bk_biz_id=3,
            cluster_name="kafka01",
            db_app_abbr="demo",
            ip_source=IpSource.RESOURCE_POOL.value,
            bk_cloud_region="default",
            bk_cloud_zone_list=["ap-guangzhou-3"],
            resource_spec={"zookeeper": {"count": 3, "spec_id": 1}, "broker": {"count": 3, "spec_id": 1}},
        )


def test_submit_kafka_apply_rejects_deprecated_non_default_region():
    """MCP 传入非 default 的旧 region 参数时明确拒绝，避免静默忽略"""
    base_data = {
        "bk_biz_id": 3,
        "cluster_name": "kafka01",
        "db_app_abbr": "demo",
        "ip_source": "resource_pool",
        "resource_spec": {"zookeeper": {"count": 3, "spec_id": 1}, "broker": {"count": 3, "spec_id": 1}},
    }
    slz_invalid = SubmitBillKafkaApplyInputSerializer(data={**base_data, "region": "ap-guangzhou"})
    assert not slz_invalid.is_valid()
    assert "region" in str(slz_invalid.errors)

    slz_blank = SubmitBillKafkaApplyInputSerializer(data={**base_data, "region": ""})
    assert slz_blank.is_valid(), slz_blank.errors

    with pytest.raises(ValueError, match="region"):
        submit_kafka_apply_bill(
            bk_biz_id=3,
            cluster_name="kafka01",
            db_app_abbr="demo",
            ip_source=IpSource.RESOURCE_POOL.value,
            region="ap-guangzhou",
            resource_spec={"zookeeper": {"count": 3, "spec_id": 1}, "broker": {"count": 3, "spec_id": 1}},
        )


def test_submit_kafka_apply_rejects_cloud_zones_with_manual_hosts():
    """manual_input 或 resource_pool 携带 hosts 时拒绝指定 bk_cloud_zone_list，避免位置约束与实际部署不一致"""
    manual_nodes = {
        "zookeeper": [
            {"bk_host_id": 1, "bk_cloud_id": 0},
            {"bk_host_id": 2, "bk_cloud_id": 0},
            {"bk_host_id": 3, "bk_cloud_id": 0},
        ],
        "broker": [{"bk_host_id": 4, "bk_cloud_id": 0}, {"bk_host_id": 5, "bk_cloud_id": 0}],
    }
    slz_manual = SubmitBillKafkaApplyInputSerializer(
        data={
            "bk_biz_id": 3,
            "cluster_name": "kafka01",
            "db_app_abbr": "demo",
            "ip_source": "manual_input",
            "bk_cloud_region": "ap-guangzhou",
            "bk_cloud_zone_list": ["ap-guangzhou-3"],
            "nodes": manual_nodes,
        }
    )
    assert not slz_manual.is_valid()
    assert "bk_cloud_zone_list" in str(slz_manual.errors)

    hosts_spec = {
        "zookeeper": {"count": 3, "spec_id": 1},
        "broker": {"count": 2, "spec_id": 1, "hosts": [{"bk_host_id": 4, "bk_cloud_id": 0}]},
    }
    slz_hosts = SubmitBillKafkaApplyInputSerializer(
        data={
            "bk_biz_id": 3,
            "cluster_name": "kafka01",
            "db_app_abbr": "demo",
            "ip_source": "resource_pool",
            "bk_cloud_region": "ap-guangzhou",
            "bk_cloud_zone_list": ["ap-guangzhou-3"],
            "resource_spec": hosts_spec,
        }
    )
    assert not slz_hosts.is_valid()
    assert "bk_cloud_zone_list" in str(slz_hosts.errors)

    with pytest.raises(ValueError, match="bk_cloud_zone_list"):
        submit_kafka_apply_bill(
            bk_biz_id=3,
            cluster_name="kafka01",
            db_app_abbr="demo",
            ip_source=IpSource.MANUAL_INPUT.value,
            bk_cloud_region="ap-guangzhou",
            bk_cloud_zone_list=["ap-guangzhou-3"],
            nodes=manual_nodes,
        )

    with pytest.raises(ValueError, match="bk_cloud_zone_list"):
        submit_kafka_apply_bill(
            bk_biz_id=3,
            cluster_name="kafka01",
            db_app_abbr="demo",
            ip_source=IpSource.RESOURCE_POOL.value,
            bk_cloud_region="ap-guangzhou",
            bk_cloud_zone_list=["ap-guangzhou-3"],
            resource_spec=hosts_spec,
        )

    # 仅传非 default 云地域、不传可用区时也应拦截
    slz_manual_region = SubmitBillKafkaApplyInputSerializer(
        data={
            "bk_biz_id": 3,
            "cluster_name": "kafka01",
            "db_app_abbr": "demo",
            "ip_source": "manual_input",
            "bk_cloud_region": "ap-guangzhou",
            "nodes": manual_nodes,
        }
    )
    assert not slz_manual_region.is_valid()
    assert "bk_cloud_region" in str(slz_manual_region.errors)

    slz_hosts_region = SubmitBillKafkaApplyInputSerializer(
        data={
            "bk_biz_id": 3,
            "cluster_name": "kafka01",
            "db_app_abbr": "demo",
            "ip_source": "resource_pool",
            "bk_cloud_region": "ap-guangzhou",
            "resource_spec": hosts_spec,
        }
    )
    assert not slz_hosts_region.is_valid()
    assert "bk_cloud_region" in str(slz_hosts_region.errors)

    # 手工选机不指定地域和可用区时正常通过
    slz_manual_ok = SubmitBillKafkaApplyInputSerializer(
        data={
            "bk_biz_id": 3,
            "cluster_name": "kafka01",
            "db_app_abbr": "demo",
            "ip_source": "manual_input",
            "nodes": manual_nodes,
        }
    )
    assert slz_manual_ok.is_valid(), slz_manual_ok.errors

    with pytest.raises(ValueError, match="bk_cloud_region"):
        submit_kafka_apply_bill(
            bk_biz_id=3,
            cluster_name="kafka01",
            db_app_abbr="demo",
            ip_source=IpSource.MANUAL_INPUT.value,
            bk_cloud_region="ap-guangzhou",
            nodes=manual_nodes,
        )


def test_submit_kafka_apply_rejects_non_dict_resource_spec():
    """resource_spec 为非字典 JSON（如 list）时返回校验错误，不抛 AttributeError"""
    slz = SubmitBillKafkaApplyInputSerializer(
        data={
            "bk_biz_id": 3,
            "cluster_name": "kafka01",
            "db_app_abbr": "demo",
            "ip_source": "resource_pool",
            "bk_cloud_region": "ap-guangzhou",
            "bk_cloud_zone_list": ["ap-guangzhou-3"],
            "resource_spec": [{}],
        }
    )
    assert not slz.is_valid()
    assert "resource_spec" in str(slz.errors)

    with pytest.raises(ValueError, match="resource_spec"):
        submit_kafka_apply_bill(
            bk_biz_id=3,
            cluster_name="kafka01",
            db_app_abbr="demo",
            ip_source=IpSource.RESOURCE_POOL.value,
            bk_cloud_region="ap-guangzhou",
            resource_spec=[{}],
        )
