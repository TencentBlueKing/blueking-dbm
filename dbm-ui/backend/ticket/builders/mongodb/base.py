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

from collections import defaultdict
from contextlib import contextmanager
from typing import Dict, List

from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.configuration.constants import AffinityEnum, DBType
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster, Machine
from backend.db_services.dbresource.handlers import ResourceHandler
from backend.db_services.mongodb.resources.query import MongoDBListRetrieveResource
from backend.flow.utils.mongodb.db_table_filter import MongoDbTableFilter
from backend.flow.utils.mongodb.os_constraint import apply_mongodb_os_constraint
from backend.ticket import builders
from backend.ticket.builders import TicketFlowBuilder
from backend.ticket.builders.common.base import (
    BaseOperateResourceParamBuilder,
    MongoDBTicketFlowBuilderPatchMixin,
    ParamValidateSerializerMixin,
    SkipToRepresentationMixin,
    TicketBaseValidateSerializerMixin,
)

MONGODB_SHARD_GROUP_COUNT = 3
MONGODB_JS_FILE_PREFIX = "mongodb/script_result/{biz}/{uid}.{cluster_name}"
MONGODB_JS_FILE_STORE_PREFIX = "mongodb/scriptfile/{bk_biz_id}"


def assign_recycle_hosts(details: dict, hosts: list) -> None:
    """写入 recycle_hosts。CMDB 失败时抛出，建单事务回滚，重试会重新标准化。"""

    if not hosts:
        details["recycle_hosts"] = []
        return
    details["recycle_hosts"] = ResourceHandler.standardized_resource_host(hosts)


class DBTableSerializer(serializers.Serializer):
    db_patterns = serializers.ListField(help_text=_("匹配DB列表"), child=serializers.CharField())
    ignore_dbs = serializers.ListField(help_text=_("忽略DB列表"), child=serializers.CharField())
    table_patterns = serializers.ListField(help_text=_("匹配Table列表"), child=serializers.CharField())
    ignore_tables = serializers.ListField(help_text=_("忽略Table列表"), child=serializers.CharField())

    def validate(self, attrs):
        MongoDbTableFilter(attrs["db_patterns"], attrs["table_patterns"], attrs["ignore_dbs"], attrs["ignore_tables"])
        return attrs


class BaseMongoDBTicketFlowBuilder(MongoDBTicketFlowBuilderPatchMixin, TicketFlowBuilder):
    group = DBType.MongoDB.value
    cluster_types = [ClusterType.MongoReplicaSet.value, ClusterType.MongoShardedCluster.value]


class BaseMongoReplicaSetTicketFlowBuilder(MongoDBTicketFlowBuilderPatchMixin, TicketFlowBuilder):
    group = DBType.MongoDB.value
    cluster_types = [ClusterType.MongoReplicaSet.value]


class BaseMongoShardedTicketFlowBuilder(MongoDBTicketFlowBuilderPatchMixin, TicketFlowBuilder):
    group = DBType.MongoDB.value
    cluster_types = [ClusterType.MongoShardedCluster.value]


class BaseMongoDBOperateDetailSerializer(
    TicketBaseValidateSerializerMixin, ParamValidateSerializerMixin, SkipToRepresentationMixin, serializers.Serializer
):
    @staticmethod
    def _cloud_zone(machine: Machine) -> str:
        return str(getattr(machine, "bk_cloud_zone", None) or "").strip()

    @classmethod
    def validate_shrink_spec_machine_affinity(
        cls, cluster: Cluster, machines: List[Machine], spec_id: int, count: int
    ):
        """在缩容指定规格的机器后，剩余的机器仍能满足亲和性要求"""
        if cluster.disaster_tolerance_level != AffinityEnum.CROS_SUBZONE:
            return

        # 空可用区不参与判定。其他规格已经跨了多个可用区，则合法
        other_machine_zones = {
            cls._cloud_zone(machine) for machine in machines if machine.spec_id != spec_id and cls._cloud_zone(machine)
        }
        if len(other_machine_zones) > 1:
            return

        # 如果缩容指定规格的机器不是全部裁掉，并且与其他机器的可用区有差集，则合法
        shrink_machines = [machine for machine in machines if machine.spec_id == spec_id]
        shrink_machine_zones = {cls._cloud_zone(machine) for machine in shrink_machines if cls._cloud_zone(machine)}
        if len(shrink_machines) != count and (shrink_machine_zones - other_machine_zones):
            return

        raise serializers.ValidationError(_("缩容规格: {} 的台数: {} 后不满足容灾要求!").format(spec_id, count))

    @classmethod
    def validate_shrink_ip_machine_affinity(cls, cluster: Cluster, machines: List[Machine], ips: List[str]):
        """在缩容指定ip的机器后，剩余的机器仍能满足亲和性要求"""
        if cluster.disaster_tolerance_level != AffinityEnum.CROS_SUBZONE:
            return

        remain_machine_zones = [
            cls._cloud_zone(machine) for machine in machines if machine.ip not in ips and cls._cloud_zone(machine)
        ]
        if len(set(remain_machine_zones)) < 2:
            raise serializers.ValidationError(_("缩容机器: {} 后不满足容灾要求!").format(ips))

    def validate_machine_in_different_shard(cls, machines: List[Machine]):
        """校验这一批机器对应的shard节点在不同的分片"""
        storages, storage_id__shard = MongoDBListRetrieveResource.query_storage_shard(Q(machine__in=machines))
        shard_set = set()
        unique_shard_dict = defaultdict(list)
        for storage in storages:
            shard = storage_id__shard[storage.id]
            unique_shard_name = f"{storage.cluster.first().id}_{storage.machine.machine_type}_{shard}"
            unique_shard_dict[unique_shard_name].append(storage.machine.ip)
            if unique_shard_name in shard_set:
                raise serializers.ValidationError(
                    _("{}属于同一个分片{}, 不能同时做整机替换").format(unique_shard_dict[unique_shard_name], shard)
                )
            shard_set.add(unique_shard_name)

    @classmethod
    def validate_cluster_same_attr(cls, clusters: List[Cluster], attrs: List[str]):
        """校验一批集群的属性一致"""
        for attr in attrs:
            attr_set = set([getattr(cluster, attr, None) for cluster in clusters])
            if len(attr_set) > 1:
                raise serializers.ValidationError(_("请保证这一批集群的属性: {}是一致的").format(attr))

    def validate(self, attrs):
        attrs = super().validate(attrs)
        attrs = super().validated_params(attrs=attrs)
        return attrs


class BaseMongoDBPluginDetailSerializer(BaseMongoDBOperateDetailSerializer):
    cluster_id = serializers.IntegerField(help_text=_("集群ID"))

    def validate(self, attrs):
        attrs = super().validate(attrs)
        return attrs


class BaseMongoOperateFlowParamBuilder(builders.FlowParamBuilder):
    @classmethod
    def scatter_cluster_id_info(cls, infos):
        """打散集群ID，拆成一个个的item"""
        scattered_infos: List[Dict] = []
        for info in infos:
            cluster_ids = info.pop("cluster_ids")
            scattered_infos.extend([{**info, "cluster_id": cluster_id} for cluster_id in cluster_ids])
        return scattered_infos

    @classmethod
    def add_cluster_type_info(cls, infos):
        """给每个info加上集群类型"""
        cluster_ids = [info["cluster_id"] for info in infos]
        id__cluster = {cluster.id: cluster for cluster in Cluster.objects.filter(id__in=cluster_ids)}
        for info in infos:
            info["cluster_type"] = id__cluster[info["cluster_id"]].cluster_type
        return infos

    @classmethod
    def add_cluster_info(cls, infos):
        """给每个info加上集群类型、版本信息、名称"""
        cluster_ids = [info["cluster_id"] for info in infos]
        id__cluster = {cluster.id: cluster for cluster in Cluster.objects.filter(id__in=cluster_ids)}
        for info in infos:
            info["cluster_type"] = id__cluster[info["cluster_id"]].cluster_type
            info["db_version"] = id__cluster[info["cluster_id"]].major_version
            info["cluster_name"] = id__cluster[info["cluster_id"]].name
        return infos


class BaseMongoDBOperateResourceParamBuilder(BaseOperateResourceParamBuilder):
    @classmethod
    def format_mongo_resource_spec(cls, resource_spec, shard_machine_group, shard_count=None):
        mongodb_resource_spec = resource_spec.pop("mongodb")
        # mongodb的一组默认为三台，如果集群进行shard节点的扩缩容，则优先以集群的为准
        mongodb_resource_spec["count"] = shard_count or MONGODB_SHARD_GROUP_COUNT
        for group in range(shard_machine_group):
            resource_spec[f"mongodb_nodes_{group}"] = mongodb_resource_spec

    @classmethod
    def format_mongo_node_infos(cls, node_infos):
        # 重新组合mongodb的资源信息, 将mongodb_1, mongodb_2聚合为mongodb: [[...], [...], [...]]
        node_infos["mongodb"] = []
        mongodb_node_infos = {role: node_info for role, node_info in node_infos.items() if "mongodb_nodes_" in role}
        for group, node_info in mongodb_node_infos.items():
            node_infos.pop(group)
            node_infos["mongodb"].append(node_info)
        return node_infos

    @classmethod
    def format_machine_specs(cls, resource_spec):
        # 格式化资源池申请信息
        machine_specs = {}
        for role, info in resource_spec.items():
            spec_info = {"spec_id": info["id"], "spec_config": info}
            machine_specs[role] = spec_info
        return machine_specs

    @classmethod
    def format_machine_specs_info(cls, resource_spec):
        # 格式化资源池申请信息 返回spec_id,count
        machine_specs = {}
        for role, info in resource_spec.items():
            spec_info = {"spec_id": info["id"], "spec_config": info, "count": info["count"]}
            machine_specs[role] = spec_info
        return machine_specs

    @contextmanager
    def next_flow_manager(self):
        # 回调更新next flow的上下文管理器
        next_flow = self.ticket.next_flow()
        yield next_flow
        next_flow.save(update_fields=["details"])

    def format(self):
        super().format()

    def get_params(self):
        # 子类 format() 往往不调用 super()，操作系统条件在格式化完成后再写入申请参数。
        ticket_data = super().get_params()
        apply_mongodb_os_constraint(ticket_data)
        return ticket_data

    def post_callback(self):
        pass


def normalize_mongo_resource_location_v2(resource_spec: dict, bk_cloud_region: str) -> None:
    """部署单的 location_spec 只保留云地域和云可用区，丢掉园区口径字段

    可用区沿用前端按容灾级别放进 location_spec 的值；地域优先用角色上的，否则用单据顶层。
    """
    from backend.db_services.dbresource.apply_protocol import usable_region
    from backend.ticket.builders.common.base import get_location_zones

    region = str(bk_cloud_region or "").strip()
    for spec in (resource_spec or {}).values():
        if not isinstance(spec, dict) or spec.get("hosts"):
            continue
        location = spec.get("location_spec") or {}
        zones = get_location_zones(location)
        role_region = usable_region(location.get("bk_cloud_region"), region)
        new_location = {}
        if role_region:
            new_location["bk_cloud_region"] = role_region
        if zones:
            new_location["bk_cloud_zone_list"] = zones
        if new_location:
            spec["location_spec"] = new_location
        else:
            spec.pop("location_spec", None)
