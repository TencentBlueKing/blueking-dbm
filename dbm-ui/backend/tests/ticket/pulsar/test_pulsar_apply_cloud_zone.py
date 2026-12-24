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
from rest_framework import serializers

from backend.db_meta.api.cluster.pulsar.create import create as create_pulsar_cluster
from backend.db_services.dbbase.constants import IpSource
from backend.db_services.dbresource.apply_protocol import build_v2_apply_params
from backend.dbm_aiagent.mcp_tools.pulsar.impl.pulsar_bill import submit_pulsar_apply_bill
from backend.dbm_aiagent.mcp_tools.pulsar.serializers.pulsar_bill import SubmitBillPulsarApplyInputSerializer
from backend.flow.engine.bamboo.scene.pulsar.pulsar_base_flow import PulsarBaseFlow
from backend.flow.utils.pulsar.pulsar_db_meta import PulsarDBMeta
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.pulsar.pulsar_apply import PulsarApplyDetailSerializer, PulsarApplyFlowParamBuilder
from backend.ticket.constants import TicketType


def _base_mcp_apply_data():
    return {
        "bk_biz_id": 3,
        "cluster_name": "pulsar01",
        "db_app_abbr": "demo",
        "db_version": "2.10.1",
        "port": 6650,
        "partition_num": 1,
        "retention_hours": 24,
        "replication_num": 2,
        "ack_quorum": 2,
        "ip_source": IpSource.RESOURCE_POOL.value,
        "resource_spec": {
            "zookeeper": {"count": 3, "spec_id": 1},
            "bookkeeper": {"count": 2, "spec_id": 2},
            "broker": {"count": 1, "spec_id": 3},
        },
    }


def test_pulsar_apply_registered_as_v2_and_scale_replace_stay_v1():
    """仅 PULSAR_APPLY 切 V2，扩容与替换维持 V1"""
    assert BuilderFactory.need_resource_apply_v2(TicketType.PULSAR_APPLY) is True
    assert BuilderFactory.need_resource_apply_v2(TicketType.PULSAR_SCALE_UP) is False
    assert BuilderFactory.need_resource_apply_v2(TicketType.PULSAR_REPLACE) is False


def test_pulsar_apply_flow_param_builder_extracts_cloud_zone_list():
    """资源池部署从 broker.location_spec 提取顶层 bk_cloud_zone_list"""
    builder = object.__new__(PulsarApplyFlowParamBuilder)
    builder.ticket = SimpleNamespace(ticket_type=TicketType.PULSAR_APPLY)
    builder.ticket_data = {
        "cluster_name": "pulsar01",
        "db_app_abbr": "demo",
        "ip_source": IpSource.RESOURCE_POOL.value,
        "bk_cloud_region": "ap-guangzhou",
        "resource_spec": {
            "broker": {
                "count": 1,
                "location_spec": {
                    "bk_cloud_region": "ap-guangzhou",
                    "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
                },
            },
            "bookkeeper": {"count": 2},
            "zookeeper": {"count": 3},
        },
    }

    with patch(
        "backend.ticket.builders.pulsar.pulsar_apply.DBPasswordHandler.get_random_password",
        return_value="test-pwd",
    ):
        builder.format_ticket_data()

    assert builder.ticket_data["bk_cloud_zone_list"] == ["ap-guangzhou-3", "ap-guangzhou-4"]
    assert builder.ticket_data["zone_list"] == []
    assert builder.ticket_data["domain"] == "pulsar.pulsar01.demo.db"


def test_pulsar_apply_flow_param_builder_manual_input_empty_zones():
    """手工录入主机时 bk_cloud_zone_list 与 zone_list 均为空列表"""
    builder = object.__new__(PulsarApplyFlowParamBuilder)
    builder.ticket = SimpleNamespace(ticket_type=TicketType.PULSAR_APPLY)
    builder.ticket_data = {
        "cluster_name": "pulsar02",
        "db_app_abbr": "demo",
        "ip_source": IpSource.MANUAL_INPUT.value,
    }

    with patch(
        "backend.ticket.builders.pulsar.pulsar_apply.DBPasswordHandler.get_random_password",
        return_value="test-pwd",
    ):
        builder.format_ticket_data()

    assert builder.ticket_data["bk_cloud_zone_list"] == []
    assert builder.ticket_data["zone_list"] == []


def test_pulsar_apply_serializer_syncs_missing_role_region_and_rejects_conflicts():
    """普通部署单据校验：补齐缺失的角色云地域，拒绝顶层与角色冲突或跨角色可用区不一致"""
    # 1. 仅顶层指定云地域，角色缺失 location_spec 时自动补齐
    attrs_backfill = {
        "bk_cloud_region": "ap-guangzhou",
        "resource_spec": {
            "zookeeper": {"count": 3, "location_spec": {}},
            "bookkeeper": {"count": 2, "location_spec": {}},
            "broker": {"count": 1, "location_spec": {}},
        },
    }
    PulsarApplyDetailSerializer._validate_and_sync_location_spec(attrs_backfill)
    for role in ("zookeeper", "bookkeeper", "broker"):
        assert attrs_backfill["resource_spec"][role]["location_spec"]["bk_cloud_region"] == "ap-guangzhou"

    # 2. 顶层广州、角色上海 -> 拒绝
    attrs_conflict_region = {
        "bk_cloud_region": "ap-guangzhou",
        "resource_spec": {
            "zookeeper": {"count": 3, "location_spec": {"bk_cloud_region": "ap-guangzhou"}},
            "bookkeeper": {"count": 2, "location_spec": {"bk_cloud_region": "ap-shanghai"}},
            "broker": {"count": 1, "location_spec": {"bk_cloud_region": "ap-guangzhou"}},
        },
    }
    with pytest.raises(serializers.ValidationError, match="云地域"):
        PulsarApplyDetailSerializer._validate_and_sync_location_spec(attrs_conflict_region)

    # 3. 顶层显式 default、角色指定广州 -> 拒绝
    attrs_default_vs_region = {
        "bk_cloud_region": "default",
        "resource_spec": {
            "zookeeper": {"count": 3, "location_spec": {"bk_cloud_region": "ap-guangzhou"}},
            "bookkeeper": {"count": 2, "location_spec": {}},
            "broker": {"count": 1, "location_spec": {}},
        },
    }
    with pytest.raises(serializers.ValidationError, match="云地域"):
        PulsarApplyDetailSerializer._validate_and_sync_location_spec(attrs_default_vs_region)

    # 4. 顶层未传但各角色云地域一致 -> 反推补齐顶层与缺省角色
    attrs_infer = {
        "resource_spec": {
            "zookeeper": {"count": 3, "location_spec": {"bk_cloud_region": "ap-guangzhou"}},
            "bookkeeper": {"count": 2, "location_spec": {}},
            "broker": {"count": 1, "location_spec": {"bk_cloud_region": "ap-guangzhou"}},
        },
    }
    PulsarApplyDetailSerializer._validate_and_sync_location_spec(attrs_infer)
    assert attrs_infer["bk_cloud_region"] == "ap-guangzhou"
    assert attrs_infer["resource_spec"]["bookkeeper"]["location_spec"]["bk_cloud_region"] == "ap-guangzhou"

    # 5. 角色间可用区不一致 -> 拒绝
    attrs_conflict_zones = {
        "bk_cloud_region": "ap-guangzhou",
        "resource_spec": {
            "zookeeper": {
                "count": 3,
                "location_spec": {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": ["ap-guangzhou-3"]},
            },
            "bookkeeper": {
                "count": 2,
                "location_spec": {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": ["ap-guangzhou-4"]},
            },
            "broker": {
                "count": 1,
                "location_spec": {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": ["ap-guangzhou-3"]},
            },
        },
    }
    with pytest.raises(serializers.ValidationError, match="云可用区"):
        PulsarApplyDetailSerializer._validate_and_sync_location_spec(attrs_conflict_zones)


def test_pulsar_apply_serializer_strips_legacy_city_default_and_rejects_legacy_constraints():
    """清理残留 city='default' 避免下游 spec.py 清空 location_spec，有实际约束的旧字段明确拒绝"""
    attrs_city_default = {
        "bk_cloud_region": "ap-guangzhou",
        "resource_spec": {
            "zookeeper": {
                "count": 3,
                "location_spec": {"city": "default", "bk_cloud_region": "ap-guangzhou"},
            },
            "bookkeeper": {"count": 2, "location_spec": {"city": "default"}},
            "broker": {
                "count": 1,
                "location_spec": {
                    "city": "default",
                    "bk_cloud_region": "ap-guangzhou",
                    "bk_cloud_zone_list": ["ap-guangzhou-3"],
                },
            },
        },
    }
    # 角色可用区一致时验证 city="default" 被清理
    attrs_city_default["resource_spec"]["zookeeper"]["location_spec"]["bk_cloud_zone_list"] = ["ap-guangzhou-3"]
    attrs_city_default["resource_spec"]["bookkeeper"]["location_spec"]["bk_cloud_zone_list"] = ["ap-guangzhou-3"]
    PulsarApplyDetailSerializer._validate_and_sync_location_spec(attrs_city_default)
    for role in ("zookeeper", "bookkeeper", "broker"):
        loc = attrs_city_default["resource_spec"][role]["location_spec"]
        assert "city" not in loc
        assert loc["bk_cloud_region"] == "ap-guangzhou"
        assert loc["bk_cloud_zone_list"] == ["ap-guangzhou-3"]

    # 残留有实际约束的旧字段（city="深圳" 或 sub_zone_ids）直接拒绝
    attrs_legacy_city = {
        "bk_cloud_region": "ap-guangzhou",
        "resource_spec": {
            "zookeeper": {"count": 3, "location_spec": {"city": "深圳"}},
            "bookkeeper": {"count": 2, "location_spec": {}},
            "broker": {"count": 1, "location_spec": {}},
        },
    }
    with pytest.raises(serializers.ValidationError, match="园区口径"):
        PulsarApplyDetailSerializer._validate_and_sync_location_spec(attrs_legacy_city)

    # 非空 exclude_bk_cloud_zone_list 与 MCP 统一拒绝，空列表按无约束清理
    attrs_exclude_zones = {
        "bk_cloud_region": "ap-guangzhou",
        "resource_spec": {
            "zookeeper": {
                "count": 3,
                "location_spec": {"bk_cloud_region": "ap-guangzhou", "exclude_bk_cloud_zone_list": ["ap-guangzhou-4"]},
            },
            "bookkeeper": {"count": 2, "location_spec": {"bk_cloud_region": "ap-guangzhou"}},
            "broker": {"count": 1, "location_spec": {"bk_cloud_region": "ap-guangzhou"}},
        },
    }
    with pytest.raises(serializers.ValidationError, match="exclude_bk_cloud_zone_list"):
        PulsarApplyDetailSerializer._validate_and_sync_location_spec(attrs_exclude_zones)

    attrs_empty_exclude = {
        "bk_cloud_region": "ap-guangzhou",
        "resource_spec": {
            "zookeeper": {
                "count": 3,
                "location_spec": {"bk_cloud_region": "ap-guangzhou", "exclude_bk_cloud_zone_list": []},
            },
            "bookkeeper": {"count": 2, "location_spec": {"bk_cloud_region": "ap-guangzhou"}},
            "broker": {"count": 1, "location_spec": {"bk_cloud_region": "ap-guangzhou"}},
        },
    }
    PulsarApplyDetailSerializer._validate_and_sync_location_spec(attrs_empty_exclude)
    assert "exclude_bk_cloud_zone_list" not in attrs_empty_exclude["resource_spec"]["zookeeper"]["location_spec"]


def test_pulsar_apply_serializer_rejects_manual_hosts_with_location_and_invalid_types():
    """手选 hosts 角色携带位置约束或嵌套字段类型非法时返回 ValidationError，不抛 AttributeError/TypeError"""
    # broker 手选 hosts 却带上海可用区 -> 拒绝
    attrs_hosts_zone = {
        "bk_cloud_region": "ap-guangzhou",
        "resource_spec": {
            "zookeeper": {"count": 3, "location_spec": {"bk_cloud_region": "ap-guangzhou"}},
            "bookkeeper": {"count": 2, "location_spec": {"bk_cloud_region": "ap-guangzhou"}},
            "broker": {
                "count": 1,
                "hosts": [{"bk_host_id": 6, "bk_cloud_id": 0}],
                "location_spec": {"bk_cloud_region": "ap-shanghai", "bk_cloud_zone_list": ["ap-shanghai-1"]},
            },
        },
    }
    with pytest.raises(serializers.ValidationError, match="hosts"):
        PulsarApplyDetailSerializer._validate_and_sync_location_spec(attrs_hosts_zone)

    # 混合选机：broker 手选 hosts（无位置）+ zookeeper 指定可用区 -> 拒绝
    attrs_mixed_hosts = {
        "bk_cloud_region": "ap-guangzhou",
        "resource_spec": {
            "zookeeper": {
                "count": 3,
                "location_spec": {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": ["ap-guangzhou-3"]},
            },
            "bookkeeper": {
                "count": 2,
                "location_spec": {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": ["ap-guangzhou-3"]},
            },
            "broker": {"count": 1, "hosts": [{"bk_host_id": 6, "bk_cloud_id": 0}], "location_spec": {}},
        },
    }
    with pytest.raises(serializers.ValidationError, match="hosts"):
        PulsarApplyDetailSerializer._validate_and_sync_location_spec(attrs_mixed_hosts)

    # 全角色手选 hosts 但顶层指定云地域 -> 拒绝
    attrs_all_hosts_region = {
        "bk_cloud_region": "ap-guangzhou",
        "resource_spec": {
            "zookeeper": {"count": 3, "hosts": [{"bk_host_id": 1, "bk_cloud_id": 0}], "location_spec": {}},
            "bookkeeper": {"count": 2, "hosts": [{"bk_host_id": 2, "bk_cloud_id": 0}], "location_spec": {}},
            "broker": {"count": 1, "hosts": [{"bk_host_id": 3, "bk_cloud_id": 0}], "location_spec": {}},
        },
    }
    with pytest.raises(serializers.ValidationError, match="hosts"):
        PulsarApplyDetailSerializer._validate_and_sync_location_spec(attrs_all_hosts_region)

    # 指定可用区但顶层与角色均未指定非 default 云地域 -> 提单校验阶段提前拒绝
    attrs_zones_without_region = {
        "bk_cloud_region": "default",
        "resource_spec": {
            "zookeeper": {"count": 3, "location_spec": {"bk_cloud_zone_list": ["ap-guangzhou-3"]}},
            "bookkeeper": {"count": 2, "location_spec": {"bk_cloud_zone_list": ["ap-guangzhou-3"]}},
            "broker": {"count": 1, "location_spec": {"bk_cloud_zone_list": ["ap-guangzhou-3"]}},
        },
    }
    with pytest.raises(serializers.ValidationError, match="云地域"):
        PulsarApplyDetailSerializer._validate_and_sync_location_spec(attrs_zones_without_region)

    # 角色值为非字典时在 super().validate() 之前拦截，避免 remove_useless_spec 抛 AttributeError
    slz = PulsarApplyDetailSerializer(context={"bk_biz_id": 3, "ticket_type": TicketType.PULSAR_APPLY})
    with pytest.raises(serializers.ValidationError, match="resource_spec"):
        slz.validate(
            {
                "ip_source": IpSource.RESOURCE_POOL,
                "resource_spec": {
                    "zookeeper": {"count": 3},
                    "bookkeeper": {"count": 2},
                    "broker": "bad",
                },
            }
        )

    # 非法类型：location_spec 为字符串、bk_cloud_zone_list 为整数/字符串
    for bad_loc in (
        "ap-guangzhou",
        {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": 123},
        {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": "ap-guangzhou-3"},
    ):
        attrs_bad = {
            "bk_cloud_region": "ap-guangzhou",
            "resource_spec": {
                "zookeeper": {"count": 3, "location_spec": bad_loc},
                "bookkeeper": {"count": 2, "location_spec": {}},
                "broker": {"count": 1, "location_spec": {}},
            },
        }
        with pytest.raises(serializers.ValidationError):
            PulsarApplyDetailSerializer._validate_and_sync_location_spec(attrs_bad)


def test_pulsar_apply_serializer_manual_input_region_validation():
    """普通提单 manual_input 模式与 MCP 一致：拒绝非 default 云地域，允许 default/空值"""
    base_attrs = {
        "ip_source": IpSource.MANUAL_INPUT,
        "cluster_name": "pulsar01",
        "db_app_abbr": "demo",
        "replication_num": 2,
        "ack_quorum": 1,
        "nodes": {
            "zookeeper": [
                {"ip": "127.0.0.1", "bk_cloud_id": 0},
                {"ip": "127.0.0.2", "bk_cloud_id": 0},
                {"ip": "127.0.0.3", "bk_cloud_id": 0},
            ],
            "bookkeeper": [
                {"ip": "127.0.0.4", "bk_cloud_id": 0},
                {"ip": "127.0.0.5", "bk_cloud_id": 0},
            ],
            "broker": [
                {"ip": "127.0.0.6", "bk_cloud_id": 0},
            ],
        },
    }
    slz = PulsarApplyDetailSerializer(context={"bk_biz_id": 3, "ticket_type": TicketType.PULSAR_APPLY})

    with patch(
        "backend.ticket.builders.common.bigdata.BigDataApplyDetailsSerializer.validate", side_effect=lambda a: a
    ), patch("backend.ticket.builders.common.bigdata.BigDataApplyDetailsSerializer.validate_domain"):
        with pytest.raises(serializers.ValidationError, match="手工录入"):
            slz.validate({**base_attrs, "bk_cloud_region": "ap-guangzhou"})

        res_default = slz.validate({**base_attrs, "bk_cloud_region": "default"})
        assert res_default["bk_cloud_region"] == "default"

        res_empty = slz.validate({**base_attrs, "bk_cloud_region": ""})
        assert res_empty["bk_cloud_region"] == ""

        # 普通提单拦截顶层已废弃的非 default city_code，防止静默降级为随机地域部署
        with pytest.raises(serializers.ValidationError, match="city_code"):
            slz.validate({**base_attrs, "city_code": "深圳"})

        res_city_default = slz.validate({**base_attrs, "city_code": "default"})
        assert res_city_default["city_code"] == "default"


def test_pulsar_db_meta_apply_passes_cloud_region_and_zone_list():
    """PulsarDBMeta.pulsar_apply 传递 bk_cloud_region 与 cloud_zone_list，不依赖 city_code"""
    ticket_data = {
        "bk_biz_id": 3,
        "bk_cloud_id": 0,
        "cluster_name": "pulsar01",
        "cluster_alias": "alias",
        "domain": "pulsar.pulsar01.demo.db",
        "db_version": "2.10.1",
        "created_by": "admin",
        "disaster_tolerance_level": "MAX_EACH_ZONE_EQUAL",
        "city_code": "default",
        "bk_cloud_region": "ap-guangzhou",
        "bk_cloud_zone_list": ["ap-guangzhou-3"],
        "port": 6650,
        "ip_source": IpSource.MANUAL_INPUT.value,
        "nodes": {
            "zookeeper": [{"ip": "127.0.0.1", "bk_cloud_id": 0}],
            "bookkeeper": [{"ip": "127.0.0.2", "bk_cloud_id": 0}],
            "broker": [{"ip": "127.0.0.3", "bk_cloud_id": 0}],
        },
    }

    with patch("backend.flow.utils.pulsar.pulsar_db_meta.atomic", return_value=nullcontext()), patch(
        "backend.flow.utils.pulsar.pulsar_db_meta.api.machine.create"
    ), patch("backend.flow.utils.pulsar.pulsar_db_meta.api.storage_instance.create"), patch(
        "backend.flow.utils.pulsar.pulsar_db_meta.api.cluster.pulsar.create"
    ) as mock_create:
        assert PulsarDBMeta(ticket_data=ticket_data).pulsar_apply() is True

    kwargs = mock_create.call_args.kwargs
    # 已指定 bk_cloud_region 时，不用旧 city_code 污染兜底 region
    assert kwargs["region"] == ""
    assert kwargs["bk_cloud_region"] == "ap-guangzhou"
    assert kwargs["cloud_zone_list"] == ["ap-guangzhou-3"]


def test_pulsar_db_meta_apply_preserves_legacy_default_region_and_does_not_leak_city_name():
    """在途旧单据仅含 city_code 时：default 保留为随机地域，中文城市名透传到兜底 region 而不写入 bk_cloud_region"""

    def _run_meta(city_code: str):
        ticket_data = {
            "bk_biz_id": 3,
            "bk_cloud_id": 0,
            "cluster_name": "pulsar-legacy",
            "cluster_alias": "",
            "domain": "pulsar.legacy.demo.db",
            "db_version": "2.10.1",
            "created_by": "admin",
            "disaster_tolerance_level": "MAX_EACH_ZONE_EQUAL",
            "city_code": city_code,
            "port": 6650,
            "ip_source": IpSource.MANUAL_INPUT.value,
            "nodes": {
                "zookeeper": [{"ip": "127.0.0.1", "bk_cloud_id": 0}],
                "bookkeeper": [{"ip": "127.0.0.2", "bk_cloud_id": 0}],
                "broker": [{"ip": "127.0.0.3", "bk_cloud_id": 0}],
            },
        }
        with patch("backend.flow.utils.pulsar.pulsar_db_meta.atomic", return_value=nullcontext()), patch(
            "backend.flow.utils.pulsar.pulsar_db_meta.api.machine.create"
        ), patch("backend.flow.utils.pulsar.pulsar_db_meta.api.storage_instance.create"), patch(
            "backend.flow.utils.pulsar.pulsar_db_meta.api.cluster.pulsar.create"
        ) as mock_create:
            PulsarDBMeta(ticket_data=ticket_data).pulsar_apply()
        return mock_create.call_args.kwargs

    default_kwargs = _run_meta("default")
    assert default_kwargs["bk_cloud_region"] == "default"
    assert default_kwargs["region"] == ""

    legacy_city_kwargs = _run_meta("深圳")
    assert legacy_city_kwargs["bk_cloud_region"] == ""
    assert legacy_city_kwargs["region"] == "深圳"


def test_pulsar_create_writes_cloud_fields_and_resolves_legacy_region_and_zones():
    """api.cluster.pulsar.create 写入云地域/可用区，并按机器反查回填旧 region/zone_list"""
    fake_machine = SimpleNamespace(
        bk_city=SimpleNamespace(logical_city=SimpleNamespace(name="广州")),
        bk_sub_zone_id=301,
    )
    fake_cluster = MagicMock()
    fake_entry = MagicMock()
    fake_storage_qs = MagicMock()
    fake_storage_qs.__iter__.return_value = iter([])
    fake_broker_qs = MagicMock()
    fake_broker_qs.exists.return_value = False
    storages = [
        {"ip": "127.0.0.1", "port": 2181},
        {"ip": "127.0.0.2", "port": 3181},
        {"ip": "127.0.0.3", "port": 6650},
    ]

    with patch(
        "backend.db_meta.api.cluster.pulsar.create.request_validator.validated_integer", side_effect=lambda x: x
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.request_validator.validated_domain", side_effect=lambda x: x
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.request_validator.validated_storage_list", return_value=storages
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.common.filter_out_instance_obj",
        side_effect=[fake_storage_qs, fake_broker_qs],
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.StorageInstance.objects.all"
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.StorageInstance.objects.filter"
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.Machine.objects.filter"
    ) as mock_machine_filter, patch(
        "backend.db_meta.api.cluster.pulsar.create.Cluster.objects.create", return_value=fake_cluster
    ) as mock_cluster_create, patch(
        "backend.db_meta.api.cluster.pulsar.create.add_cluster_tag_keys"
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.ClusterEntry.objects.create", return_value=fake_entry
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.PulsarCCTopoOperator"
    ):
        mock_machine_filter.return_value.select_related.return_value = [fake_machine]
        create_pulsar_cluster.__wrapped__(
            bk_cloud_id=0,
            bk_biz_id=3,
            name="pulsar01",
            alias="",
            immute_domain="pulsar.pulsar01.demo.db",
            major_version="2.10.1",
            db_module_id=0,
            storages=storages,
            creator="admin",
            disaster_tolerance_level="MAX_EACH_ZONE_EQUAL",
            bk_cloud_region="ap-guangzhou",
            cloud_zone_list=["ap-guangzhou-3"],
        )

    mock_machine_filter.assert_called_once_with(
        ip__in=["127.0.0.1", "127.0.0.2", "127.0.0.3"],
        bk_cloud_id=0,
    )
    create_kwargs = mock_cluster_create.call_args.kwargs
    assert create_kwargs["bk_cloud_region"] == "ap-guangzhou"
    assert create_kwargs["cloud_zone_list"] == ["ap-guangzhou-3"]
    assert create_kwargs["region"] == "广州"
    assert create_kwargs["zone_list"] == [301]


def test_pulsar_create_random_region_resolves_default_and_empty_zone_list():
    """随机地域（default）部署时，region 回填 default，zone_list 为空列表"""
    fake_cluster = MagicMock()
    fake_entry = MagicMock()
    fake_storage_qs = MagicMock()
    fake_storage_qs.__iter__.return_value = iter([])
    fake_broker_qs = MagicMock()
    fake_broker_qs.exists.return_value = False
    storages = [{"ip": "127.0.0.1", "port": 6650}]

    with patch(
        "backend.db_meta.api.cluster.pulsar.create.request_validator.validated_integer", side_effect=lambda x: x
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.request_validator.validated_domain", side_effect=lambda x: x
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.request_validator.validated_storage_list", return_value=storages
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.common.filter_out_instance_obj",
        side_effect=[fake_storage_qs, fake_broker_qs],
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.StorageInstance.objects.all"
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.StorageInstance.objects.filter"
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.Machine.objects.filter"
    ) as mock_machine_filter, patch(
        "backend.db_meta.api.cluster.pulsar.create.Cluster.objects.create", return_value=fake_cluster
    ) as mock_cluster_create, patch(
        "backend.db_meta.api.cluster.pulsar.create.add_cluster_tag_keys"
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.ClusterEntry.objects.create", return_value=fake_entry
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.PulsarCCTopoOperator"
    ):
        mock_machine_filter.return_value.select_related.return_value = []
        create_pulsar_cluster.__wrapped__(
            bk_cloud_id=0,
            bk_biz_id=3,
            name="pulsar02",
            alias="",
            immute_domain="pulsar.pulsar02.demo.db",
            major_version="2.10.1",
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


def test_pulsar_create_keeps_legacy_region_param_as_fallback():
    """兼容旧关键字参数 region：当机器未关联 logical_city 且无 bk_cloud_region 时用传入 region 兜底"""
    fake_cluster = MagicMock()
    fake_entry = MagicMock()
    fake_storage_qs = MagicMock()
    fake_storage_qs.__iter__.return_value = iter([])
    fake_broker_qs = MagicMock()
    fake_broker_qs.exists.return_value = False
    storages = [{"ip": "127.0.0.1", "port": 6650}]

    with patch(
        "backend.db_meta.api.cluster.pulsar.create.request_validator.validated_integer", side_effect=lambda x: x
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.request_validator.validated_domain", side_effect=lambda x: x
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.request_validator.validated_storage_list", return_value=storages
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.common.filter_out_instance_obj",
        side_effect=[fake_storage_qs, fake_broker_qs],
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.StorageInstance.objects.all"
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.StorageInstance.objects.filter"
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.Machine.objects.filter"
    ) as mock_machine_filter, patch(
        "backend.db_meta.api.cluster.pulsar.create.Cluster.objects.create", return_value=fake_cluster
    ) as mock_cluster_create, patch(
        "backend.db_meta.api.cluster.pulsar.create.add_cluster_tag_keys"
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.ClusterEntry.objects.create", return_value=fake_entry
    ), patch(
        "backend.db_meta.api.cluster.pulsar.create.PulsarCCTopoOperator"
    ):
        mock_machine_filter.return_value.select_related.return_value = [SimpleNamespace(bk_city=None)]
        create_pulsar_cluster.__wrapped__(
            bk_cloud_id=0,
            bk_biz_id=3,
            name="pulsar03",
            alias="",
            immute_domain="pulsar.pulsar03.demo.db",
            major_version="2.10.1",
            db_module_id=0,
            storages=storages,
            creator="admin",
            disaster_tolerance_level="MAX_EACH_ZONE_EQUAL",
            region="深圳",
            bk_cloud_region="",
            cloud_zone_list=[],
        )

    create_kwargs = mock_cluster_create.call_args.kwargs
    assert create_kwargs["bk_cloud_region"] == ""
    assert create_kwargs["region"] == "深圳"
    assert create_kwargs["zone_list"] == []


def test_pulsar_base_flow_populates_bk_cloud_region_and_city_code():
    """PulsarBaseFlow 新建集群时正确读取 bk_cloud_region 并兼容缺省 city_code"""
    with patch(
        "backend.flow.engine.bamboo.scene.pulsar.pulsar_base_flow.SystemSettings.get_setting_value",
        return_value=True,
    ):
        v2_flow = PulsarBaseFlow(
            root_id="root-1",
            data={
                "ticket_type": TicketType.PULSAR_APPLY.value,
                "bk_cloud_region": "ap-guangzhou",
                "bk_cloud_id": 0,
                "cluster_name": "pulsar01",
            },
        )
        legacy_flow = PulsarBaseFlow(
            root_id="root-2",
            data={
                "ticket_type": TicketType.PULSAR_APPLY.value,
                "city_code": "深圳",
                "bk_cloud_id": 0,
                "cluster_name": "pulsar02",
            },
        )

    assert (v2_flow.bk_cloud_region or v2_flow.city_code) == "ap-guangzhou"
    assert v2_flow.city_code == ""
    assert (legacy_flow.bk_cloud_region or legacy_flow.city_code) == "深圳"


def test_submit_pulsar_apply_bill_builds_v2_location_spec():
    """MCP 部署提单为三个角色生成符合 V2 协议的 location_spec，且不修改调用方入参"""
    fake_ticket = SimpleNamespace(pk=201, url="http://example.com/ticket/201")
    caller_spec = {
        "zookeeper": {"spec_id": 1, "count": 3},
        "bookkeeper": {"spec_id": 2, "count": 2},
        "broker": {"spec_id": 3, "count": 1},
    }

    with patch(
        "backend.dbm_aiagent.mcp_tools.pulsar.impl.pulsar_bill.Ticket.create_ticket", return_value=fake_ticket
    ) as mock_create_ticket:
        result = submit_pulsar_apply_bill(
            bk_biz_id=3,
            cluster_name="pulsar01",
            db_app_abbr="demo",
            db_version="2.10.1",
            port=6650,
            partition_num=1,
            retention_hours=24,
            replication_num=2,
            ack_quorum=2,
            bk_cloud_region="ap-guangzhou",
            bk_cloud_zone_list=["ap-guangzhou-3", "ap-guangzhou-4"],
            resource_spec=caller_spec,
        )

    assert result == {"bill_id": 201, "bill_url": "http://example.com/ticket/201"}
    # 调用方字典未被原地修改
    assert "location_spec" not in caller_spec["broker"]

    details = mock_create_ticket.call_args.kwargs["details"]
    assert details["city_code"] == ""
    assert details["bk_cloud_region"] == "ap-guangzhou"
    assert details["bk_cloud_zone_list"] == ["ap-guangzhou-3", "ap-guangzhou-4"]
    assert details["disaster_tolerance_level"] == "MAX_EACH_ZONE_EQUAL"

    for role in ("zookeeper", "bookkeeper", "broker"):
        assert details["resource_spec"][role]["location_spec"] == {
            "bk_cloud_region": "ap-guangzhou",
            "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
        }

    v2_payload = build_v2_apply_params(
        {
            "bill_id": "201",
            "bill_type": TicketType.PULSAR_APPLY,
            "details": [
                {"group_mark": role, **details["resource_spec"][role]}
                for role in ("zookeeper", "bookkeeper", "broker")
            ],
        }
    )
    assert v2_payload["affinity_dimension"] == "bk_cloud_zone"
    for item in v2_payload["details"]:
        assert item["location_spec"] == {
            "bk_cloud_region": "ap-guangzhou",
            "bk_cloud_zone_list": ["ap-guangzhou-3", "ap-guangzhou-4"],
        }


def test_submit_pulsar_apply_bill_fills_empty_and_matching_role_location_spec():
    """MCP 提单对空或与顶层一致的角色 location_spec 统一用顶层参数填充"""
    fake_ticket = SimpleNamespace(pk=202, url="http://example.com/ticket/202")

    with patch(
        "backend.dbm_aiagent.mcp_tools.pulsar.impl.pulsar_bill.Ticket.create_ticket", return_value=fake_ticket
    ) as mock_create_ticket:
        submit_pulsar_apply_bill(
            bk_biz_id=3,
            cluster_name="pulsar01",
            db_app_abbr="demo",
            db_version="2.10.1",
            port=6650,
            partition_num=1,
            retention_hours=24,
            replication_num=2,
            ack_quorum=2,
            bk_cloud_region="ap-guangzhou",
            bk_cloud_zone_list=["ap-guangzhou-3"],
            resource_spec={
                "zookeeper": {"spec_id": 1, "count": 3, "location_spec": {}},
                "bookkeeper": {"spec_id": 2, "count": 2},
                "broker": {
                    "spec_id": 3,
                    "count": 1,
                    "location_spec": {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": ["ap-guangzhou-3"]},
                },
            },
        )

    details = mock_create_ticket.call_args.kwargs["details"]
    for role in ("zookeeper", "bookkeeper", "broker"):
        assert details["resource_spec"][role]["location_spec"] == {
            "bk_cloud_region": "ap-guangzhou",
            "bk_cloud_zone_list": ["ap-guangzhou-3"],
        }


def test_submit_pulsar_apply_rejects_conflicting_or_legacy_role_location_spec():
    """MCP 顶层未指定或与角色内 location_spec 冲突（含旧版 city）时明确报错，不静默降级"""
    # 1. 顶层未指定地域，角色内指定了云地域
    spec_role_region = {
        "zookeeper": {"spec_id": 1, "count": 3},
        "bookkeeper": {"spec_id": 2, "count": 2},
        "broker": {"spec_id": 3, "count": 1, "location_spec": {"bk_cloud_region": "ap-guangzhou"}},
    }
    slz_role_region = SubmitBillPulsarApplyInputSerializer(
        data={**_base_mcp_apply_data(), "resource_spec": spec_role_region}
    )
    assert not slz_role_region.is_valid()
    assert "location_spec" in str(slz_role_region.errors)
    with pytest.raises(serializers.ValidationError, match="location_spec"):
        submit_pulsar_apply_bill(**{**_base_mcp_apply_data(), "resource_spec": spec_role_region})

    # 2. 角色内传旧版 city 字段
    spec_legacy_city = {
        "zookeeper": {"spec_id": 1, "count": 3},
        "bookkeeper": {"spec_id": 2, "count": 2, "location_spec": {"city": "深圳"}},
        "broker": {"spec_id": 3, "count": 1},
    }
    slz_legacy = SubmitBillPulsarApplyInputSerializer(
        data={**_base_mcp_apply_data(), "resource_spec": spec_legacy_city}
    )
    assert not slz_legacy.is_valid()
    assert "location_spec" in str(slz_legacy.errors)
    with pytest.raises(serializers.ValidationError, match="location_spec"):
        submit_pulsar_apply_bill(**{**_base_mcp_apply_data(), "resource_spec": spec_legacy_city})

    # 3. 顶层广州、角色内上海
    spec_conflict = {
        "zookeeper": {"spec_id": 1, "count": 3},
        "bookkeeper": {"spec_id": 2, "count": 2},
        "broker": {"spec_id": 3, "count": 1, "location_spec": {"bk_cloud_region": "ap-shanghai"}},
    }
    slz_conflict = SubmitBillPulsarApplyInputSerializer(
        data={**_base_mcp_apply_data(), "bk_cloud_region": "ap-guangzhou", "resource_spec": spec_conflict}
    )
    assert not slz_conflict.is_valid()
    with pytest.raises(serializers.ValidationError, match="location_spec"):
        submit_pulsar_apply_bill(
            **{**_base_mcp_apply_data(), "bk_cloud_region": "ap-guangzhou", "resource_spec": spec_conflict}
        )

    # 4. 顶层未指定可用区，角色内指定了可用区
    spec_role_zone = {
        "zookeeper": {"spec_id": 1, "count": 3},
        "bookkeeper": {"spec_id": 2, "count": 2},
        "broker": {
            "spec_id": 3,
            "count": 1,
            "location_spec": {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": ["ap-guangzhou-3"]},
        },
    }
    slz_role_zone = SubmitBillPulsarApplyInputSerializer(
        data={**_base_mcp_apply_data(), "bk_cloud_region": "ap-guangzhou", "resource_spec": spec_role_zone}
    )
    assert not slz_role_zone.is_valid()
    with pytest.raises(serializers.ValidationError, match="location_spec"):
        submit_pulsar_apply_bill(
            **{**_base_mcp_apply_data(), "bk_cloud_region": "ap-guangzhou", "resource_spec": spec_role_zone}
        )


def test_submit_pulsar_apply_serializer_accepts_cloud_region_and_blank_region():
    """MCP 部署序列化器支持云地域/可用区且兼容空字符串归一为 default"""
    slz = SubmitBillPulsarApplyInputSerializer(
        data={
            **_base_mcp_apply_data(),
            "bk_cloud_region": "ap-guangzhou",
            "bk_cloud_zone_list": ["ap-guangzhou-3"],
        }
    )
    assert slz.is_valid(), slz.errors
    assert slz.validated_data["bk_cloud_region"] == "ap-guangzhou"
    assert slz.validated_data["bk_cloud_zone_list"] == ["ap-guangzhou-3"]
    assert slz.validated_data["city_code"] == ""

    slz_blank = SubmitBillPulsarApplyInputSerializer(data={**_base_mcp_apply_data(), "bk_cloud_region": ""})
    assert slz_blank.is_valid(), slz_blank.errors
    assert slz_blank.validated_data["bk_cloud_region"] == "default"


def test_submit_pulsar_apply_rejects_deprecated_non_default_city_code():
    """MCP 传入非 default 的旧 city_code 时明确拒绝，避免静默降级为随机部署"""
    slz_invalid = SubmitBillPulsarApplyInputSerializer(data={**_base_mcp_apply_data(), "city_code": "深圳"})
    assert not slz_invalid.is_valid()
    assert "city_code" in str(slz_invalid.errors)

    slz_default = SubmitBillPulsarApplyInputSerializer(data={**_base_mcp_apply_data(), "city_code": "default"})
    assert slz_default.is_valid(), slz_default.errors

    with pytest.raises(serializers.ValidationError, match="city_code"):
        submit_pulsar_apply_bill(**{**_base_mcp_apply_data(), "city_code": "深圳"})


def test_submit_pulsar_apply_rejects_cloud_zones_without_cloud_region():
    """MCP 仅传 bk_cloud_zone_list 而未指定非 default 的 bk_cloud_region 时在校验阶段拦截"""
    slz = SubmitBillPulsarApplyInputSerializer(
        data={**_base_mcp_apply_data(), "bk_cloud_zone_list": ["ap-guangzhou-3"]}
    )
    assert not slz.is_valid()
    assert "bk_cloud_region" in str(slz.errors)

    with pytest.raises(serializers.ValidationError, match="bk_cloud_region"):
        submit_pulsar_apply_bill(
            **{**_base_mcp_apply_data(), "bk_cloud_region": "default", "bk_cloud_zone_list": ["ap-guangzhou-3"]}
        )


def test_submit_pulsar_apply_rejects_location_with_manual_hosts():
    """manual_input 或 resource_pool 携带 hosts 时拒绝指定非 default 云地域或可用区"""
    manual_nodes = {
        "zookeeper": [
            {"bk_host_id": 1, "bk_cloud_id": 0},
            {"bk_host_id": 2, "bk_cloud_id": 0},
            {"bk_host_id": 3, "bk_cloud_id": 0},
        ],
        "bookkeeper": [{"bk_host_id": 4, "bk_cloud_id": 0}, {"bk_host_id": 5, "bk_cloud_id": 0}],
        "broker": [{"bk_host_id": 6, "bk_cloud_id": 0}],
    }
    base_manual = {
        **{k: v for k, v in _base_mcp_apply_data().items() if k != "resource_spec"},
        "ip_source": IpSource.MANUAL_INPUT.value,
        "nodes": manual_nodes,
    }

    slz_manual_ok = SubmitBillPulsarApplyInputSerializer(data=base_manual)
    assert slz_manual_ok.is_valid(), slz_manual_ok.errors

    slz_manual_region = SubmitBillPulsarApplyInputSerializer(data={**base_manual, "bk_cloud_region": "ap-guangzhou"})
    assert not slz_manual_region.is_valid()
    assert "bk_cloud_region" in str(slz_manual_region.errors)

    hosts_spec = {
        "zookeeper": {"count": 3, "spec_id": 1},
        "bookkeeper": {"count": 2, "spec_id": 2},
        "broker": {"count": 1, "spec_id": 3, "hosts": [{"bk_host_id": 6, "bk_cloud_id": 0}]},
    }
    slz_hosts_region = SubmitBillPulsarApplyInputSerializer(
        data={**_base_mcp_apply_data(), "bk_cloud_region": "ap-guangzhou", "resource_spec": hosts_spec}
    )
    assert not slz_hosts_region.is_valid()
    assert "bk_cloud_region" in str(slz_hosts_region.errors)

    with pytest.raises(serializers.ValidationError, match="bk_cloud_region"):
        submit_pulsar_apply_bill(**{**base_manual, "bk_cloud_region": "ap-guangzhou"})

    with pytest.raises(serializers.ValidationError, match="bk_cloud_region"):
        submit_pulsar_apply_bill(
            **{
                **_base_mcp_apply_data(),
                "bk_cloud_region": "ap-guangzhou",
                "bk_cloud_zone_list": ["ap-guangzhou-3"],
                "resource_spec": hosts_spec,
            }
        )

    # 顶层为 default 时，携带 hosts 的角色通过校验且不注入 location_spec / affinity
    with patch("backend.dbm_aiagent.mcp_tools.pulsar.impl.pulsar_bill._submit") as mock_submit:
        mock_submit.return_value = {"bill_id": 1003, "bill_url": "http://example/1003"}
        submit_pulsar_apply_bill(
            **{
                **_base_mcp_apply_data(),
                "bk_cloud_region": "default",
                "resource_spec": hosts_spec,
            }
        )
    submitted_spec = mock_submit.call_args[0][4]["resource_spec"]
    assert "location_spec" not in submitted_spec["broker"]
    assert "affinity" not in submitted_spec["broker"]
    assert submitted_spec["zookeeper"]["location_spec"] == {"bk_cloud_region": "default"}
    assert submitted_spec["bookkeeper"]["location_spec"] == {"bk_cloud_region": "default"}


def test_submit_pulsar_apply_rejects_non_dict_resource_spec():
    """resource_spec 为非字典 JSON（如 list）时返回校验错误，不抛 AttributeError"""
    slz = SubmitBillPulsarApplyInputSerializer(
        data={
            **_base_mcp_apply_data(),
            "bk_cloud_region": "ap-guangzhou",
            "bk_cloud_zone_list": ["ap-guangzhou-3"],
            "resource_spec": [{}],
        }
    )
    assert not slz.is_valid()
    assert "resource_spec" in str(slz.errors)

    with pytest.raises(serializers.ValidationError, match="resource_spec"):
        submit_pulsar_apply_bill(
            **{**_base_mcp_apply_data(), "bk_cloud_region": "ap-guangzhou", "resource_spec": [{}]}
        )

    # MCP 角色内嵌套类型异常（location_spec 为字符串、bk_cloud_zone_list 为浮点数/字符串）
    for bad_loc in (
        "ap-guangzhou",
        {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": 1.5},
        {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": "ap-guangzhou-3"},
    ):
        bad_spec = {
            "zookeeper": {"count": 3, "spec_id": 1, "location_spec": bad_loc},
            "bookkeeper": {"count": 2, "spec_id": 2},
            "broker": {"count": 1, "spec_id": 3},
        }
        slz_bad = SubmitBillPulsarApplyInputSerializer(
            data={**_base_mcp_apply_data(), "bk_cloud_region": "ap-guangzhou", "resource_spec": bad_spec}
        )
        assert not slz_bad.is_valid()
        with pytest.raises(serializers.ValidationError):
            submit_pulsar_apply_bill(
                **{**_base_mcp_apply_data(), "bk_cloud_region": "ap-guangzhou", "resource_spec": bad_spec}
            )
