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
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from rest_framework import serializers

from backend.configuration.constants import AffinityEnum
from backend.db_meta.enums import ClusterType
from backend.db_services.dbbase.constants import IpSource
from backend.db_services.dbresource.apply_protocol import build_v2_apply_params, clusters_share_region
from backend.db_services.mongodb.autofix.mongodb_autofix_ticket import (
    cloud_replace_location_spec,
    majority_exclude_cloud_zones,
)
from backend.dbm_aiagent.mcp_tools.mongodb.impl.mongodb_bill import _fill_cloud_location
from backend.dbm_aiagent.mcp_tools.mongodb.serializers.mongodb_bill import (
    SubmitBillMongoReplicaSetApplyInputSerializer,
    SubmitBillMongoShardApplyInputSerializer,
)
from backend.flow.engine.bamboo.scene.mongodb.validate.mongodb_instance_migrate_validate import (
    MongodbInstanceMigrateValidator,
)
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.mongodb.base import (
    BaseMongoDBOperateDetailSerializer,
    normalize_mongo_resource_location_v2,
)
from backend.ticket.builders.mongodb.mongo_replicaset_apply import (
    MongoReplicaSetApplyFlowBuilder,
    MongoReplicaSetApplyFlowParamBuilder,
)
from backend.ticket.builders.mongodb.mongo_restore import MongoDBRestoreDetailSerializer
from backend.ticket.constants import TicketType

MONGODB_V2_TICKETS = [
    TicketType.MONGODB_REPLICASET_APPLY,
    TicketType.MONGODB_SHARD_APPLY,
    TicketType.MONGODB_PITR_RESTORE,
    TicketType.MONGODB_ADD_MONGOS,
    TicketType.MONGODB_ADD_SHARD,
    TicketType.MONGODB_REPLICA_ADD_SHARD_NODES,
    TicketType.MONGODB_SHARD_ADD_SHARD_NODES,
    TicketType.MONGODB_REPLICASET_CUTOFF,
    TicketType.MONGODB_SHARD_CUTOFF,
    TicketType.MONGODB_REPLICASET_MIGRATE,
    TicketType.MONGODB_SHARD_MIGRATE,
    TicketType.MONGODB_SCALE_UPDOWN,
    TicketType.MONGODB_ADD_SHARD_NODES,
    TicketType.MONGODB_AUTOFIX,
    TicketType.MONGODB_DTS,
]


def test_mongodb_machine_apply_tickets_registered_as_v2():
    """申请机器的 MongoDB 单据全部走 V2 资源池协议"""
    for ticket_type in MONGODB_V2_TICKETS:
        assert BuilderFactory.need_resource_apply_v2(ticket_type) is True


def test_replicaset_apply_location_uses_cloud_zone():
    """副本集部署只下发云地域和云可用区，空 city_code 不再按键取值"""
    spec = SimpleNamespace(spec_name="mongo-test", get_spec_info=lambda: {"cpu": {"max": 2}})
    ticket_data = {
        "spec_id": 1,
        "bk_cloud_id": 0,
        "bk_cloud_region": "ap-guangzhou",
        "city_code": "",
        "ip_source": IpSource.RESOURCE_POOL,
        "disaster_tolerance_level": AffinityEnum.SAME_SUBZONE,
        "replica_count": 1,
        "node_replica_count": 1,
        "node_count": 3,
        "resource_spec": {
            "mongo_machine_set": {
                "location_spec": {
                    "city": "广州",
                    "sub_zone_ids": [1],
                    "bk_cloud_zone_list": ["ap-guangzhou-3"],
                }
            }
        },
    }
    with patch(
        "backend.ticket.builders.mongodb.mongo_replicaset_apply.Spec.objects.get",
        return_value=spec,
    ):
        infos = MongoReplicaSetApplyFlowBuilder.get_replicaset_resource_spec(ticket_data)

    location = infos[0]["resource_spec"]["mongo_machine_set"]["location_spec"]
    assert location == {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": ["ap-guangzhou-3"]}


def test_normalize_mongo_resource_location_drops_legacy_fields():
    """分片部署把前端的园区字段换成云口径，手工录入的角色不动"""
    resource_spec = {
        "mongodb": {
            "count": 3,
            "location_spec": {
                "city": "广州",
                "sub_zone_ids": [1],
                "include_or_exclue": False,
                "bk_cloud_zone_list": ["ap-guangzhou-3", ""],
            },
        },
        "mongos": {"hosts": [{"ip": "127.0.0.8"}]},
    }
    normalize_mongo_resource_location_v2(resource_spec, "ap-guangzhou")
    assert resource_spec["mongodb"]["location_spec"] == {
        "bk_cloud_region": "ap-guangzhou",
        "bk_cloud_zone_list": ["ap-guangzhou-3"],
    }
    assert resource_spec["mongos"] == {"hosts": [{"ip": "127.0.0.8"}]}

    params = {
        "details": [
            {
                "group_mark": "mongodb",
                "count": 3,
                "affinity": AffinityEnum.NONE,
                "location_spec": resource_spec["mongodb"]["location_spec"],
            }
        ]
    }
    built = build_v2_apply_params(params)
    assert built["affinity_dimension"] == "bk_cloud_zone"
    assert built["details"][0]["location_spec"] == {
        "bk_cloud_region": "ap-guangzhou",
        "bk_cloud_zone_list": ["ap-guangzhou-3"],
    }


def _machine(ip, spec_id, cloud_zone, sub_zone_id):
    return SimpleNamespace(ip=ip, spec_id=spec_id, bk_cloud_zone=cloud_zone, bk_sub_zone_id=sub_zone_id)


def test_shrink_affinity_uses_cloud_zone_not_sub_zone_id():
    """同一园区、不同云可用区的剩余机器满足跨可用区；空可用区不参与"""
    cluster = SimpleNamespace(disaster_tolerance_level=AffinityEnum.CROS_SUBZONE)
    machines = [
        _machine("127.0.0.2", 1, "ap-guangzhou-3", 100),
        _machine("127.0.0.3", 1, "ap-guangzhou-4", 100),
        _machine("127.0.0.4", 2, "ap-guangzhou-3", 100),
    ]
    BaseMongoDBOperateDetailSerializer.validate_shrink_ip_machine_affinity(cluster, machines, ["127.0.0.4"])
    BaseMongoDBOperateDetailSerializer.validate_shrink_spec_machine_affinity(cluster, machines, spec_id=2, count=1)

    blank_zone_machines = [
        _machine("127.0.0.2", 1, "ap-guangzhou-3", 100),
        _machine("127.0.0.3", 1, "", 200),
        _machine("127.0.0.4", 1, "ap-guangzhou-3", 100),
    ]
    with pytest.raises(serializers.ValidationError):
        BaseMongoDBOperateDetailSerializer.validate_shrink_ip_machine_affinity(
            cluster, blank_zone_machines, ["127.0.0.4"]
        )


def test_autofix_excludes_majority_cloud_zone():
    """健康机器占比达到一半的云可用区写入排除列表，空串跳过，不再使用园区排除字段"""
    assert majority_exclude_cloud_zones(["ap-guangzhou-3", "", None, "ap-guangzhou-3", "ap-guangzhou-4"]) == [
        "ap-guangzhou-3"
    ]
    assert majority_exclude_cloud_zones(["", None, " "]) == []

    location = cloud_replace_location_spec("ap-guangzhou", ["ap-guangzhou-3"])
    assert location == {
        "bk_cloud_region": "ap-guangzhou",
        "exclude_bk_cloud_zone_list": ["ap-guangzhou-3"],
    }
    assert "include_or_exclue" not in location
    assert "city" not in location
    assert "sub_zone_ids" not in location
    assert cloud_replace_location_spec("default", []) == {}


def test_fill_cloud_location_writes_zones_when_spec_has_no_location():
    """默认 resource_spec 没有 location_spec 时，传入的云地域和云可用区仍要写回去"""
    details = {"resource_spec": {"mongo_machine_set": {"spec_id": 1, "count": 3}}}
    _fill_cloud_location(details, "ap-guangzhou", ["ap-guangzhou-3", ""], ["mongo_machine_set"])
    assert details["bk_cloud_region"] == "ap-guangzhou"
    assert details["bk_cloud_zone_list"] == ["ap-guangzhou-3"]
    assert details["resource_spec"]["mongo_machine_set"]["location_spec"] == {
        "bk_cloud_region": "ap-guangzhou",
        "bk_cloud_zone_list": ["ap-guangzhou-3"],
    }


def test_fill_cloud_location_drops_legacy_fields_without_zones():
    """没传可用区时也要清掉残留的城市和园区，避免 V2 申请被旧字段拦住"""
    details = {
        "resource_spec": {
            "mongo_machine_set": {
                "spec_id": 1,
                "location_spec": {"city": "广州", "sub_zone_ids": [1], "bk_cloud_region": "default"},
            }
        }
    }
    _fill_cloud_location(details, "default", [], ["mongo_machine_set"])
    assert "bk_cloud_region" not in details
    assert "location_spec" not in details["resource_spec"]["mongo_machine_set"]


def _replicaset_apply_ticket(**overrides):
    ticket_data = {
        "spec_id": 1,
        "bk_cloud_id": 0,
        "bk_cloud_region": "ap-guangzhou",
        "city_code": "",
        "ip_source": IpSource.RESOURCE_POOL,
        "disaster_tolerance_level": AffinityEnum.NONE,
        "replica_count": 1,
        "node_replica_count": 1,
        "node_count": 3,
        "resource_spec": {
            "mongo_machine_set": {
                "location_spec": {"bk_cloud_zone_list": ["ap-guangzhou-3"]},
            }
        },
    }
    ticket_data.update(overrides)
    return ticket_data


def test_replicaset_none_keeps_cloud_zones():
    """副本集 NONE 与分片部署一样保留调用方传入的云可用区，不静默丢弃"""
    spec = SimpleNamespace(spec_name="mongo-test", get_spec_info=lambda: {"cpu": {"max": 2}})
    ticket_data = _replicaset_apply_ticket()
    with patch(
        "backend.ticket.builders.mongodb.mongo_replicaset_apply.Spec.objects.get",
        return_value=spec,
    ):
        infos = MongoReplicaSetApplyFlowBuilder.get_replicaset_resource_spec(ticket_data)

    location = infos[0]["resource_spec"]["mongo_machine_set"]["location_spec"]
    assert location == {"bk_cloud_region": "ap-guangzhou", "bk_cloud_zone_list": ["ap-guangzhou-3"]}

    builder = MongoReplicaSetApplyFlowParamBuilder.__new__(MongoReplicaSetApplyFlowParamBuilder)
    builder.ticket = SimpleNamespace(ticket_type=TicketType.MONGODB_REPLICASET_APPLY)
    builder.ticket_data = {**ticket_data, "db_app_abbr": "dba"}
    builder.format_ticket_data()
    assert builder.ticket_data["bk_cloud_zone_list"] == ["ap-guangzhou-3"]


def test_replicaset_manual_input_does_not_restore_leftover_zones():
    """手动录入时残留的 location_spec 可用区不能覆盖 set_cloud_zone_list 已清空的值"""
    builder = MongoReplicaSetApplyFlowParamBuilder.__new__(MongoReplicaSetApplyFlowParamBuilder)
    builder.ticket = SimpleNamespace(ticket_type=TicketType.MONGODB_REPLICASET_APPLY)
    builder.ticket_data = _replicaset_apply_ticket(
        ip_source=IpSource.MANUAL_INPUT,
        db_app_abbr="dba",
        bk_cloud_zone_list=["ap-guangzhou-3"],
    )
    builder.format_ticket_data()
    assert builder.ticket_data["bk_cloud_zone_list"] == []


def test_mcp_rejects_resource_spec_zones_without_region():
    """MCP 创单时 resource_spec 里的可用区也必须带真实云地域"""
    payload = {
        "bk_biz_id": 3,
        "db_app_abbr": "dba",
        "db_version": "mongodb-6.0.27",
        "spec_id": 11,
        "replica_count": 1,
        "node_count": 3,
        "node_replica_count": 1,
        "replica_sets": [{"set_id": "rs0", "domain": "m1.rs0.dba.db"}],
        "resource_spec": {
            "mongo_machine_set": {"spec_id": 11, "location_spec": {"bk_cloud_zone_list": ["ap-guangzhou-3"]}}
        },
    }
    with patch(
        "backend.dbm_aiagent.mcp_tools.mongodb.serializers.mongodb_bill.filter_disallowed_spec_ids",
        return_value=[],
    ):
        serializer = SubmitBillMongoReplicaSetApplyInputSerializer(data=payload)
        assert serializer.is_valid() is False
        assert "bk_cloud_region" in str(serializer.errors)

        shard = SubmitBillMongoShardApplyInputSerializer(
            data={
                "bk_biz_id": 3,
                "db_app_abbr": "dba",
                "cluster_name": "shard0",
                "db_version": "mongodb-6.0.27",
                "shard_num": 2,
                "shard_machine_group": 2,
                "resource_spec": {
                    "mongodb": {
                        "spec_id": 11,
                        "count": 6,
                        "location_spec": {"bk_cloud_zone_list": ["ap-guangzhou-3"]},
                    },
                    "mongo_config": {"spec_id": 12, "count": 3},
                    "mongos": {"spec_id": 13, "count": 2},
                },
            }
        )
        assert shard.is_valid() is False
        assert "bk_cloud_region" in str(shard.errors)


def test_clusters_share_region_boundaries():
    """无有效地域不能互相放行；云地域和中文城市在逻辑城市相同时视为一致"""
    unknown_a = SimpleNamespace(bk_cloud_region="default", region="")
    unknown_b = SimpleNamespace(bk_cloud_region="", region="default")
    assert clusters_share_region([unknown_a, unknown_b]) is False

    cloud = SimpleNamespace(bk_cloud_region="ap-guangzhou", region="广州")
    city_only = SimpleNamespace(bk_cloud_region="", region="广州")
    assert clusters_share_region([cloud, city_only]) is True

    other_city = SimpleNamespace(bk_cloud_region="", region="深圳")
    assert clusters_share_region([cloud, other_city]) is False

    unknown = SimpleNamespace(bk_cloud_region="default", region="")
    assert clusters_share_region([unknown]) is True
    assert clusters_share_region([]) is True


def test_migrate_region_check_rejects_unknown_and_accepts_mixed_city():
    validator = object.__new__(MongodbInstanceMigrateValidator)
    validator.row_replica_set_clusster_info = [
        SimpleNamespace(name="rs-a", bk_cloud_region="default", region=""),
        SimpleNamespace(name="rs-b", bk_cloud_region="", region="default"),
    ]
    errors = validator._MongodbInstanceMigrateValidator__check_replica_set_region({"row_key": "r1"}, 0)
    assert errors
    assert "地域为的集群" not in errors[0]["errors"]
    assert "未指定" in errors[0]["errors"]

    validator.row_replica_set_clusster_info = [
        SimpleNamespace(name="rs-a", bk_cloud_region="ap-guangzhou", region="广州"),
        SimpleNamespace(name="rs-b", bk_cloud_region="", region="广州"),
    ]
    assert validator._MongodbInstanceMigrateValidator__check_replica_set_region({"row_key": "r1"}, 0) == []

    validator.row_replica_set_clusster_info = [
        SimpleNamespace(name="rs-a", bk_cloud_region="", region="default"),
    ]
    assert validator._MongodbInstanceMigrateValidator__check_replica_set_region({"row_key": "r1"}, 0) == []


def _restore_clusters(clusters):
    queryset = MagicMock()
    queryset.first.return_value = clusters[0]
    queryset.count.return_value = len(clusters)
    queryset.__iter__.side_effect = lambda: iter(clusters)
    return queryset


def test_restore_batch_rejects_unknown_regions_and_allows_mixed_city():
    serializer = MongoDBRestoreDetailSerializer()
    unknown = [
        SimpleNamespace(
            id=1,
            name="rs-a",
            cluster_type=ClusterType.MongoReplicaSet,
            major_version="6.0",
            bk_cloud_region="default",
            region="",
        ),
        SimpleNamespace(
            id=2,
            name="rs-b",
            cluster_type=ClusterType.MongoReplicaSet,
            major_version="6.0",
            bk_cloud_region="",
            region="default",
        ),
    ]
    attrs = {"cluster_ids": [1, 2], "resource_spec": {}, "instance_per_host": 1}
    with patch(
        "backend.ticket.builders.mongodb.base.BaseMongoDBOperateDetailSerializer.validate",
        side_effect=lambda value: value,
    ), patch(
        "backend.ticket.builders.mongodb.mongo_restore.Cluster.objects.filter",
        return_value=_restore_clusters(unknown),
    ), patch.object(
        serializer, "validate_cluster_same_attr"
    ):
        with pytest.raises(serializers.ValidationError):
            serializer.validate(dict(attrs))

    mixed = [
        SimpleNamespace(
            id=1,
            name="rs-a",
            cluster_type=ClusterType.MongoReplicaSet,
            major_version="6.0",
            bk_cloud_region="ap-guangzhou",
            region="广州",
        ),
        SimpleNamespace(
            id=2,
            name="rs-b",
            cluster_type=ClusterType.MongoReplicaSet,
            major_version="6.0",
            bk_cloud_region="",
            region="广州",
        ),
    ]
    with patch(
        "backend.ticket.builders.mongodb.base.BaseMongoDBOperateDetailSerializer.validate",
        side_effect=lambda value: value,
    ), patch(
        "backend.ticket.builders.mongodb.mongo_restore.Cluster.objects.filter",
        return_value=_restore_clusters(mixed),
    ), patch.object(
        serializer, "validate_cluster_same_attr"
    ):
        result = serializer.validate(dict(attrs))
    assert result["cluster_type"] == ClusterType.MongoReplicaSet

    single = [
        SimpleNamespace(
            id=1,
            name="rs-a",
            cluster_type=ClusterType.MongoReplicaSet,
            major_version="6.0",
            bk_cloud_region="",
            region="default",
        )
    ]
    with patch(
        "backend.ticket.builders.mongodb.base.BaseMongoDBOperateDetailSerializer.validate",
        side_effect=lambda value: value,
    ), patch(
        "backend.ticket.builders.mongodb.mongo_restore.Cluster.objects.filter",
        return_value=_restore_clusters(single),
    ), patch.object(
        serializer, "validate_cluster_same_attr"
    ):
        result = serializer.validate({"cluster_ids": [1], "resource_spec": {}, "instance_per_host": 1})
    assert result["cluster_type"] == ClusterType.MongoReplicaSet


def test_shard_restore_rejects_zones_without_cloud_region():
    serializer = MongoDBRestoreDetailSerializer()
    cluster = SimpleNamespace(
        id=3,
        cluster_type=ClusterType.MongoShardedCluster,
        bk_cloud_region="",
        region="广州",
    )
    attrs = {
        "cluster_ids": [3],
        "resource_spec": {
            "mongo_config": {"location_spec": {"bk_cloud_zone_list": ["ap-guangzhou-3"]}},
        },
        "instance_per_host": 1,
    }
    with patch(
        "backend.ticket.builders.mongodb.base.BaseMongoDBOperateDetailSerializer.validate",
        side_effect=lambda value: value,
    ), patch(
        "backend.ticket.builders.mongodb.mongo_restore.Cluster.objects.filter",
        return_value=_restore_clusters([cluster]),
    ):
        with pytest.raises(serializers.ValidationError) as error:
            serializer.validate(dict(attrs))
    assert "云地域" in str(error.value)

    attrs["bk_cloud_region"] = "ap-guangzhou"
    with patch(
        "backend.ticket.builders.mongodb.base.BaseMongoDBOperateDetailSerializer.validate",
        side_effect=lambda value: value,
    ), patch(
        "backend.ticket.builders.mongodb.mongo_restore.Cluster.objects.filter",
        return_value=_restore_clusters([cluster]),
    ):
        result = serializer.validate(dict(attrs))
    assert result["cluster_type"] == ClusterType.MongoShardedCluster


def test_shard_restore_accepts_role_location_cloud_region():
    """顶层没填云地域时，角色 location_spec 里的真实云地域也算有效"""
    serializer = MongoDBRestoreDetailSerializer()
    cluster = SimpleNamespace(
        id=3,
        cluster_type=ClusterType.MongoShardedCluster,
        bk_cloud_region="default",
        region="广州",
    )
    attrs = {
        "cluster_ids": [3],
        "resource_spec": {
            "mongo_config": {
                "location_spec": {
                    "bk_cloud_region": "ap-guangzhou",
                    "bk_cloud_zone_list": ["ap-guangzhou-3"],
                }
            },
        },
        "instance_per_host": 1,
    }
    with patch(
        "backend.ticket.builders.mongodb.base.BaseMongoDBOperateDetailSerializer.validate",
        side_effect=lambda value: value,
    ), patch(
        "backend.ticket.builders.mongodb.mongo_restore.Cluster.objects.filter",
        return_value=_restore_clusters([cluster]),
    ):
        result = serializer.validate(dict(attrs))
    assert result["cluster_type"] == ClusterType.MongoShardedCluster
