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
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.configuration.constants import AffinityEnum
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Spec
from backend.db_services.dbbase.constants import IpSource
from backend.db_services.ipchooser.query.resource import ResourceQueryHelper
from backend.flow.engine.controller.mongodb import MongoDBController
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.common.base import (
    DeployClusterTagsField,
    TicketBaseValidateSerializerMixin,
    get_location_zones,
    get_mongodb_cluster_tolerance,
    set_cloud_zone_list,
)
from backend.ticket.builders.mongodb.base import (
    BaseMongoDBOperateResourceParamBuilder,
    BaseMongoReplicaSetTicketFlowBuilder,
)
from backend.ticket.constants import TicketType

# NOTE: 本单据的 detail 字段 / validate 规则被 MCP mongodb-bill 镜像使用。
# 若变更 DetailSerializer、校验逻辑或 Ticket.create_ticket 所需 details 结构，
# 请同步修改：
#   - backend/dbm_aiagent/mcp_tools/mongodb/serializers/mongodb_bill.py
#     (SubmitBillMongoReplicaSetApplyInputSerializer)
#   - backend/dbm_aiagent/mcp_tools/mongodb/impl/mongodb_bill.py
#     (submit_mongodb_replicaset_apply_bill)
#   - backend/dbm_aiagent/mcp_tools/mongodb/views/mongodb_bill_mcp.py
#     (submit_bill_replicaset_apply)


def replicaset_v2_location_spec(ticket_data, machine_set_location, keep_zones) -> dict:
    """副本集选机位置：真实云地域，以及资源池模式下调用方给出的云可用区。

    和分片部署一样，`disaster_tolerance_level=NONE` 时也不丢弃已传入的可用区。
    可用区条数不够亲和性要求时，由 V2 申请校验显式拒绝。
    """
    from backend.db_services.dbresource.apply_protocol import usable_region

    location = {}
    region = usable_region(ticket_data.get("bk_cloud_region"))
    if region:
        location["bk_cloud_region"] = region
    if keep_zones:
        zones = get_location_zones(machine_set_location)
        if zones:
            location["bk_cloud_zone_list"] = zones
    return location


class MongoReplicaSetApplyDetailSerializer(TicketBaseValidateSerializerMixin, serializers.Serializer):
    """副本集部署单据 details。改动时须同步 mongodb-bill MCP（见文件头 NOTE）。"""

    class ReplicaSet(serializers.Serializer):
        set_id = serializers.CharField(help_text=_("复制集群ID（英文数字及下划线）"))
        name = serializers.CharField(help_text=_("集群别名"), allow_blank=True, allow_null=True)
        domain = serializers.CharField(help_text=_("集群域名"))
        tags = DeployClusterTagsField()

    bk_cloud_id = serializers.IntegerField(help_text=_("云区域ID"))
    db_app_abbr = serializers.CharField(help_text=_("业务英文缩写"))
    city_code = serializers.CharField(
        help_text=_("城市代码"), required=False, allow_blank=True, allow_null=True, default=""
    )
    disaster_tolerance_level = serializers.ChoiceField(
        help_text=_("容灾级别"), choices=AffinityEnum.get_choices(), required=False, default=AffinityEnum.NONE.value
    )

    cluster_type = serializers.CharField(help_text=_("集群类型"))
    db_version = serializers.CharField(help_text=_("版本号"))
    start_port = serializers.IntegerField(help_text=_("起始端口"))
    replica_count = serializers.IntegerField(help_text=_("副本集数量"))
    node_count = serializers.IntegerField(help_text=_("副本集节点数量"))
    node_replica_count = serializers.IntegerField(help_text=_("每组主机部署副本集数量"))
    replica_sets = serializers.ListSerializer(help_text=_("副本集列表"), child=ReplicaSet(), allow_empty=False)
    spec_id = serializers.IntegerField(help_text=_("规格ID"))
    oplog_percent = serializers.IntegerField(help_text=_("oplog容量占比"))

    ip_source = serializers.ChoiceField(help_text=_("主机来源"), choices=IpSource.get_choices())
    nodes = serializers.JSONField(help_text=_("部署节点"), required=False)

    # display fields
    bk_cloud_name = serializers.SerializerMethodField(help_text=_("云区域"), read_only=True)
    city_name = serializers.SerializerMethodField(help_text=_("城市名"), read_only=True)
    resource_spec = serializers.JSONField(help_text=_("资源规格"), required=False)

    def get_bk_cloud_name(self, obj):
        clouds = ResourceQueryHelper.search_cc_cloud(get_cache=True)
        return clouds[str(obj["bk_cloud_id"])]["bk_cloud_name"]

    def get_city_name(self, obj):
        city_code = obj.get("city_code") or ""
        return self.context["ticket_ctx"].city_map.get(city_code, city_code)

    def get_resource_spec(self, obj):
        # 任取一个replica_set来作为单据的规格描述
        return obj["infos"][0]["resource_spec"]

    def validate(self, attrs):
        attrs = super().validate(attrs)
        replica_count = attrs["replica_count"]
        node_replica_count = attrs["node_replica_count"]
        node_count = attrs["node_count"]
        if node_replica_count <= 0:
            raise serializers.ValidationError(_("每组主机部署副本集数量(node_replica_count)必须大于 0"))
        if replica_count <= 0:
            raise serializers.ValidationError(_("副本集数量(replica_count)必须大于 0"))
        if node_count <= 0:
            raise serializers.ValidationError(_("副本集节点数量(node_count)必须大于 0"))
        if replica_count % node_replica_count != 0:
            raise serializers.ValidationError(
                _(
                    "副本集数量(replica_count={replica_count})必须能被每组主机部署副本集数量" "(node_replica_count={node_replica_count})整除"
                ).format(replica_count=replica_count, node_replica_count=node_replica_count)
            )
        if len(attrs["replica_sets"]) != replica_count:
            raise serializers.ValidationError(
                _("replica_sets 数量({})与 replica_count({})不一致").format(len(attrs["replica_sets"]), replica_count)
            )
        return attrs


class MongoReplicaSetApplyFlowParamBuilder(builders.FlowParamBuilder):
    controller = MongoDBController.multi_replicaset_create

    def format_ticket_data(self):
        self.ticket_data["bk_app_abbr"] = self.ticket_data["db_app_abbr"]
        # 补充云可用区数据。资源池模式下 location_spec 给了可用区就保留，和分片部署一致；
        # 手动录入由 set_cloud_zone_list 清空，这里不再用残留的 location_spec 覆盖回去。
        set_cloud_zone_list(self.ticket_data, "mongo_machine_set", self.ticket.ticket_type)
        if (
            builders.BuilderFactory.need_resource_apply_v2(self.ticket.ticket_type)
            and self.ticket_data.get("ip_source") == IpSource.RESOURCE_POOL
        ):
            location = ((self.ticket_data.get("resource_spec") or {}).get("mongo_machine_set") or {}).get(
                "location_spec"
            ) or {}
            self.ticket_data["bk_cloud_zone_list"] = get_location_zones(location)


class MongoReplicaSetResourceParamBuilder(BaseMongoDBOperateResourceParamBuilder):
    def format(self):
        for info in self.ticket_data["infos"]:
            info["resource_spec"]["mongo_machine_set"]["tolerance"] = get_mongodb_cluster_tolerance(
                info["resource_spec"]["mongo_machine_set"]["affinity"], "mongodb"
            )

    def post_callback(self):
        next_flow = self.ticket.next_flow()
        for info in next_flow.details["ticket_data"]["infos"]:
            info["resource_spec"]["spec_config"] = info["resource_spec"].pop("mongo_machine_set")
        next_flow.save(update_fields=["details"])


@builders.BuilderFactory.register(
    TicketType.MONGODB_REPLICASET_APPLY,
    is_apply=True,
    cluster_type=ClusterType.MongoReplicaSet,
    iam=ActionEnum.MONGODB_APPLY,
    resource_apply_v2=True,
)
class MongoReplicaSetApplyFlowBuilder(BaseMongoReplicaSetTicketFlowBuilder):
    serializer = MongoReplicaSetApplyDetailSerializer
    inner_flow_builder = MongoReplicaSetApplyFlowParamBuilder
    inner_flow_name = _("MongoDB 副本集集群部署执行")
    resource_batch_apply_builder = MongoReplicaSetResourceParamBuilder

    @classmethod
    def get_replicaset_resource_spec(cls, ticket_data):
        """获取副本集部署的资源池规格信息"""
        spec = Spec.objects.get(spec_id=ticket_data["spec_id"])
        machine_set_spec = (ticket_data.get("resource_spec") or {}).get("mongo_machine_set") or {}
        # infos的组数 = 副本集数量 / 单机部署副本集数
        replica_count = ticket_data["replica_count"]
        node_replica_count = ticket_data["node_replica_count"]
        if replica_count <= 0 or node_replica_count <= 0 or replica_count % node_replica_count != 0:
            raise ValueError(
                _(
                    "非法副本集部署参数: replica_count={} node_replica_count={}，"
                    "要求二者均大于 0 且 replica_count 能被 node_replica_count 整除"
                ).format(replica_count, node_replica_count)
            )
        groups = int(replica_count / node_replica_count)
        # V1 仍只有「指定可用区」才带园区。V2 资源池模式保留调用方给出的云可用区，NONE 也不丢弃。
        resource_pool = ticket_data["ip_source"] == IpSource.RESOURCE_POOL
        same_zone_only = (
            cls.ticket_type == TicketType.MONGODB_REPLICASET_APPLY
            and resource_pool
            and ticket_data["disaster_tolerance_level"]
            in [
                AffinityEnum.SAME_SUBZONE,
                AffinityEnum.SAME_SUBZONE_CROSS_SWTICH,
            ]
        )
        keep_cloud_zones = cls.ticket_type == TicketType.MONGODB_REPLICASET_APPLY and resource_pool
        machine_set_location = (ticket_data.get("resource_spec") or {}).get("mongo_machine_set", {}).get(
            "location_spec"
        ) or {}
        if builders.BuilderFactory.need_resource_apply_v2(cls.ticket_type):
            # 和 format_ticket_data 落库的 bk_cloud_zone_list 用同一份可用区；default 不下发
            location_spec = replicaset_v2_location_spec(ticket_data, machine_set_location, keep_cloud_zones)
        else:
            # 未切 V2 的单据沿用前端的园区口径
            location_spec = {
                "city": ticket_data["city_code"],
                "sub_zone_ids": (machine_set_location.get("sub_zone_ids") or []) if same_zone_only else [],
            }

        infos = [
            {
                "bk_cloud_id": ticket_data["bk_cloud_id"],
                "resource_spec": {
                    "mongo_machine_set": {
                        **spec.get_spec_info(),
                        "spec_name": spec.spec_name,
                        "affinity": ticket_data["disaster_tolerance_level"],
                        "location_spec": dict(location_spec),
                        # # 副本集的亲和性要求至少跨两个机房
                        "count": ticket_data["node_count"],
                        "spec_id": ticket_data["spec_id"],
                        "labels": machine_set_spec.get("labels") or [],
                        "label_names": machine_set_spec.get("label_names") or [],
                    }
                },
            }
            for _ in range(groups)
        ]
        return infos

    def patch_ticket_detail(self):
        # 补充资源池的申请参数
        self.ticket.details["infos"] = self.get_replicaset_resource_spec(self.ticket.details)
        self.ticket.save(update_fields=["details"])
