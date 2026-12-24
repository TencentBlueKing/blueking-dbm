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
import datetime
from typing import Any, Dict, List

from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.configuration.constants import AffinityEnum
from backend.db_meta.enums import ClusterType, MachineType
from backend.db_meta.enums.comm import SystemTagEnum, TagType
from backend.db_meta.models import AppCache, Cluster, Tag
from backend.db_services.dbbase.constants import IpSource
from backend.db_services.dbresource.apply_protocol import cluster_region_label, clusters_share_region, usable_region
from backend.flow.consts import MongoDBClusterDefaultPort
from backend.flow.engine.bamboo.scene.mongodb.sub_task.fetch_backup_record_subtask import FetchBackupRecordSubTask
from backend.flow.engine.controller.mongodb import MongoDBController
from backend.ticket import builders
from backend.ticket.builders.common.base import get_location_zones
from backend.ticket.builders.mongodb.base import (
    BaseMongoDBOperateDetailSerializer,
    BaseMongoDBTicketFlowBuilder,
    DBTableSerializer,
    normalize_mongo_resource_location_v2,
)
from backend.ticket.builders.mongodb.mongo_replicaset_apply import (
    MongoReplicaSetApplyFlowBuilder,
    MongoReplicaSetResourceParamBuilder,
)
from backend.ticket.builders.mongodb.mongo_shard_apply import MongoShardedClusterResourceParamBuilder
from backend.ticket.constants import FlowRetryType, FlowType, TicketType
from backend.ticket.flow_config import FlowNodeDescription
from backend.ticket.models import ClusterOperateRecord, Flow
from backend.utils.time import date2str


class MongoDBRestoreDetailSerializer(BaseMongoDBOperateDetailSerializer):
    cluster_ids = serializers.ListField(help_text=_("集群列表"), child=serializers.IntegerField())
    cluster_type = serializers.ChoiceField(help_text=_("集群类型"), choices=ClusterType.get_choices(), required=False)
    ns_filter = DBTableSerializer(help_text=_("库表选择器"), required=False)
    rollback_time = serializers.JSONField(help_text=_("回档时间"))
    backupinfo = serializers.JSONField(help_text=_("指定备份记录[集群ID: 记录]"), required=False)
    city_code = serializers.CharField(
        help_text=_("部署城市"), required=False, allow_blank=True, allow_null=True, default="default"
    )
    instance_per_host = serializers.IntegerField(help_text=_("每台主机部署的节点数"))
    resource_spec = serializers.JSONField(help_text=_("资源池规格"))

    def validate(self, attrs):
        attrs = super().validate(attrs)
        clusters = Cluster.objects.filter(id__in=attrs["cluster_ids"])
        cluster_type = clusters.first().cluster_type
        attrs["cluster_type"] = cluster_type

        # 分片集群暂不支持批量回档
        if cluster_type == ClusterType.MongoShardedCluster and clusters.count() > 1:
            raise serializers.ValidationError(_("分片集群暂时不支持批量回档"))

        # 副本集批量回档：版本一致。无有效地域的集群不能因为都落到空串就被当成同地域
        if cluster_type == ClusterType.MongoReplicaSet:
            self.validate_cluster_same_attr(clusters, attrs=["major_version"])
            cluster_list = list(clusters)
            if not clusters_share_region(cluster_list):
                labels = sorted({cluster_region_label(cluster) for cluster in cluster_list})
                raise serializers.ValidationError(_("请保证这一批集群的云地域一致，当前地域为{}").format("、".join(labels)))

        # 分片回档：location_spec 带了可用区时，源集群或单据必须有真实云地域
        if cluster_type == ClusterType.MongoShardedCluster:
            self._validate_shard_restore_zones(attrs, clusters.first())

        # 如果是指定回档时间，检查是否有备份记录
        rollback_time = attrs.get("rollback_time")
        if not rollback_time:
            return attrs

        for cluster in clusters:
            cluster_rollback_time = rollback_time[f"{str(cluster.id)}"]
            FetchBackupRecordSubTask.fetch_backup_record(
                cluster_id=cluster.id, shard_name=None, dst_time_str=cluster_rollback_time
            )

        return attrs

    def _validate_shard_restore_zones(self, attrs, cluster):
        zones = []
        region_candidates = [attrs.get("bk_cloud_region"), getattr(cluster, "bk_cloud_region", "")]
        resource_spec = attrs.get("resource_spec") or {}
        if isinstance(resource_spec, dict):
            for role in resource_spec.values():
                if not isinstance(role, dict):
                    continue
                location = role.get("location_spec") or {}
                zones.extend(get_location_zones(location))
                # 角色自己带了真实云地域时，顶层没填也不算「有可用区无云地域」
                region_candidates.append(location.get("bk_cloud_region"))
        if zones and not usable_region(*region_candidates):
            raise serializers.ValidationError(_("指定了可用区但没有云地域"))


class MongoDBRestoreResourceParamBuilder(MongoReplicaSetResourceParamBuilder, MongoShardedClusterResourceParamBuilder):
    def format(self):
        self.ticket_data = self.ticket_data["apply_details"]
        if self.apply_v2 and self.ticket_data["cluster_type"] == ClusterType.MongoShardedCluster:
            normalize_mongo_resource_location_v2(
                self.ticket_data.get("resource_spec") or {}, self.ticket_data.get("bk_cloud_region") or ""
            )
        if self.ticket_data["cluster_type"] == ClusterType.MongoShardedCluster:
            resource_spec = self.ticket_data["resource_spec"]
            self.format_mongo_resource_spec(resource_spec, self.ticket_data["shard_machine_group"], shard_count=1)

    def post_callback(self):
        if self.ticket_data["cluster_type"] == ClusterType.MongoShardedCluster:
            MongoShardedClusterResourceParamBuilder.post_callback(self)
        else:
            MongoReplicaSetResourceParamBuilder.post_callback(self)


class MongoDBRestoreClusterApplyFlowParamBuilder(builders.FlowParamBuilder):
    controller_shard = MongoDBController.cluster_create
    controller_replicaset = MongoDBController.multi_replicaset_create

    def build_controller_info(self) -> dict:
        if self.ticket_data["cluster_type"] == ClusterType.MongoShardedCluster:
            self.controller = self.controller_shard
        else:
            self.controller = self.controller_replicaset
        return super().build_controller_info()

    def format_ticket_data(self):
        bk_biz_id = self.ticket_data["bk_biz_id"]
        self.ticket_data["bk_app_abbr"] = AppCache.objects.get(bk_biz_id=bk_biz_id).db_app_abbr
        self.ticket_data.update(self.ticket_data.pop("apply_details"))


class MongoDBRestoreFlowParamBuilder(builders.FlowParamBuilder):
    controller = MongoDBController.mongo_pitr_restore

    def format_ticket_data(self):
        pass

    def pre_callback(self):
        rollback_flow = self.ticket.current_flow()
        ticket_data = rollback_flow.details["ticket_data"]

        # 查询部署的临时集群
        bk_biz_id, cluster_type = ticket_data["bk_biz_id"], ticket_data["cluster_type"]
        if cluster_type == ClusterType.MongoShardedCluster:
            cluster_names = [self.ticket_data["apply_details"]["cluster_name"]]
        else:
            cluster_names = [s["name"] for s in self.ticket_data["apply_details"]["replica_sets"]]

        tmp_cluster_filters = Q()
        for cluster_name in cluster_names:
            tmp_cluster_filters |= Q(bk_biz_id=bk_biz_id, cluster_type=cluster_type, alias=cluster_name)
        tmp_clusters = Cluster.objects.filter(tmp_cluster_filters)

        # 为临时集群添加临时标志和记录
        temporary_tag, __ = Tag.get_builtin_tag(key=SystemTagEnum.TEMPORARY, value=True, type=TagType.CLUSTER)

        source_cluster_name__cluster: Dict[str, Cluster] = {}
        cluster_records: List[ClusterOperateRecord] = []
        for cluster in tmp_clusters:
            cluster.tags.add(temporary_tag)
            source_cluster_name__cluster[cluster.alias.rsplit("-", 2)[0]] = cluster
            cluster_records.append(ClusterOperateRecord(cluster_id=cluster.id, ticket=self.ticket, flow=rollback_flow))

        # flow重试会重新执行pre_callback，此时临时集群的记录已存在，忽略唯一键冲突
        ClusterOperateRecord.objects.bulk_create(cluster_records, ignore_conflicts=True)

        # 为定点构造的flow填充临时集群的信息
        id__cluster = {cluster.id: cluster for cluster in Cluster.objects.filter(id__in=ticket_data["cluster_ids"])}
        infos: List[Dict[str, Any]] = []
        for cluster_id in ticket_data["cluster_ids"]:
            rollback_time = self.ticket_data.get("rollback_time", None)
            restore_info = {
                "src_cluster_id": cluster_id,
                "dst_cluster_id": source_cluster_name__cluster[id__cluster[cluster_id].name].id,
                "dst_cluster_type": source_cluster_name__cluster[id__cluster[cluster_id].name].cluster_type,
                # "ns_filter": self.ticket_data.get("ns_filter"),f"{str(cluster.id)}"
                "dst_time": rollback_time[f"{str(cluster_id)}"] if rollback_time else None,
                "backupinfo": self.ticket_data.get("backupinfo", {}).get(cluster_id, None),
                "apply_oplog": True,
            }
            infos.append(restore_info)

        ticket_data.update(infos=infos)
        rollback_flow.save(update_fields=["details"])


@builders.BuilderFactory.register(TicketType.MONGODB_PITR_RESTORE, is_apply=True, resource_apply_v2=True)
class MongoDBRestoreApplyFlowBuilder(BaseMongoDBTicketFlowBuilder):
    serializer = MongoDBRestoreDetailSerializer

    @classmethod
    def get_common_apply_details(cls, cluster, ticket_data):
        """回去回档集群的通用部署参数"""
        db_app_abbr = AppCache.get_app_attr(cluster.bk_biz_id)
        apply_details = {}
        apply_details.update(
            bk_cloud_id=cluster.bk_cloud_id,
            cluster_type=cluster.cluster_type,
            db_app_abbr=db_app_abbr,
            city_code=ticket_data.get("city_code") or "",
            # 临时集群跟源集群同一云地域。可用区由各集群类型的选机参数决定，不在这里继承源集群
            bk_cloud_region=usable_region(ticket_data.get("bk_cloud_region"), cluster.bk_cloud_region),
            disaster_tolerance_level=AffinityEnum.NONE.value,
            db_version=cluster.major_version,
            # start_port默认为27001, oplog_percent=5
            start_port=MongoDBClusterDefaultPort.SHARD_START_PORT.value,
            oplog_percent=5,
            ip_source=IpSource.RESOURCE_POOL,
        )
        return apply_details

    @classmethod
    def get_replicaset_apply_details(cls, ticket_id, ticket_data):
        """补充副本集回档的部署参数"""
        # 任取一个集群来补充信息(所有副本集回档的集群属性一致)
        id__cluster = {cluster.id: cluster for cluster in Cluster.objects.filter(id__in=ticket_data["cluster_ids"])}
        cluster = id__cluster[ticket_data["cluster_ids"][0]]
        db_app_abbr = AppCache.get_app_attr(cluster.bk_biz_id)

        # 生成replica_sets
        replica_sets = []
        for cluster_id in ticket_data["cluster_ids"]:
            cluster_name = id__cluster[cluster_id].name
            set_id = name = f"{cluster_name}-tmp{date2str(datetime.date.today(), '%Y%m%d')}-{ticket_id}"
            domain = f"m1.{set_id}.{db_app_abbr}.db"
            replica_sets.append({"set_id": set_id, "name": name, "domain": domain})

        # 生成部署信息
        apply_details = cls.get_common_apply_details(cluster, ticket_data)
        apply_details.update(
            replica_sets=replica_sets,
            node_replica_count=ticket_data["instance_per_host"],
            replica_count=len(ticket_data["cluster_ids"]),
            # 每个副本集只有一个节点
            node_count=1,
            spec_id=ticket_data["resource_spec"]["mongodb"]["spec_id"],
        )
        # 回档容灾级别固定 NONE，选机不限定可用区，落库同样留空
        apply_details["bk_cloud_zone_list"] = []
        return apply_details

    @classmethod
    def get_shard_apply_details(cls, ticket_id, ticket_data, apply_details=None):
        """补充分片集回档的部署参数"""
        # 分片集暂时只支持单个回档，因此cluster_ids只有一个元素
        cluster = Cluster.objects.get(id=ticket_data["cluster_ids"][0])
        shard_num = cluster.nosqlstoragesetdtl_set.filter(instance__machine__machine_type=MachineType.MONGODB).count()
        cluster_name = cluster_alias = f"{cluster.name}-tmp{date2str(datetime.date.today(), '%Y%m%d')}-{ticket_id}"

        # 生成部署信息
        apply_details = cls.get_common_apply_details(cluster, ticket_data)
        apply_details.update(
            cluster_name=cluster_name,
            cluster_alias=cluster_alias,
            # 分片回档集群的shard节点数固定为1，因此机器组数等于机器数量
            shard_machine_group=int(shard_num / ticket_data["instance_per_host"]),
            shard_num=shard_num,
            resource_spec=ticket_data["resource_spec"],
            proxy_port=cluster.access_port,
        )
        # 和分片部署单一样，落库可用区取 mongo_config 上实际会下发的云可用区
        config_location = ((ticket_data.get("resource_spec") or {}).get("mongo_config") or {}).get(
            "location_spec"
        ) or {}
        apply_details["bk_cloud_zone_list"] = get_location_zones(config_location)
        return apply_details

    def patch_ticket_detail(self):
        """补充单据信息，在这里主要是补充回档集群的部署信息"""
        if self.ticket.details["cluster_type"] == ClusterType.MongoReplicaSet:
            apply_details = self.get_replicaset_apply_details(self.ticket.id, self.ticket.details)
            apply_details["infos"] = MongoReplicaSetApplyFlowBuilder.get_replicaset_resource_spec(apply_details)
        else:
            apply_details = self.get_shard_apply_details(self.ticket.id, self.ticket.details)

        self.ticket.update_details(apply_details=apply_details)
        super().patch_ticket_detail()

    def custom_ticket_flows(self):
        cluster_type = self.ticket.details["cluster_type"]
        flow_infix = "_" if cluster_type == ClusterType.MongoShardedCluster else "_BATCH_"
        resource_apply_flow_type = getattr(FlowType, f"RESOURCE{flow_infix}APPLY")

        flows = [
            Flow(
                ticket=self.ticket,
                flow_type=resource_apply_flow_type,
                details=MongoDBRestoreResourceParamBuilder(self.ticket).get_params(),
                flow_alias=_("资源申请"),
            ),
            Flow(
                ticket=self.ticket,
                flow_type=FlowType.INNER_FLOW.value,
                details=MongoDBRestoreClusterApplyFlowParamBuilder(self.ticket).get_params(),
                flow_alias=_("[{}]回档临时集群部署".format(ClusterType.get_choice_label(cluster_type))).format(),
                retry_type=FlowRetryType.MANUAL_RETRY.value,
            ),
            Flow(
                ticket=self.ticket,
                flow_type=FlowType.INNER_FLOW.value,
                details=MongoDBRestoreFlowParamBuilder(self.ticket).get_params(),
                flow_alias=_("MongoDB 回档执行"),
                retry_type=FlowRetryType.MANUAL_RETRY.value,
            ),
        ]
        return flows

    @classmethod
    def describe_ticket_flows(cls, flow_config_map):
        flow_desc = cls._add_itsm_pause_describe(flow_desc=[], flow_config_map=flow_config_map)
        flow_desc.extend(
            [
                FlowNodeDescription(FlowType.RESOURCE_APPLY, _("资源申请")),
                FlowNodeDescription(FlowType.INNER_FLOW, _("回档临时集群部署")),
                FlowNodeDescription(FlowType.INNER_FLOW, _("MongoDB 回档执行")),
            ]
        )
        return flow_desc
