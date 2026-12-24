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
from backend.db_meta.models import AppCache
from backend.db_services.dbbase.constants import IpSource
from backend.flow.engine.controller.mongodb import MongoDBController
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.common.base import get_mongodb_cluster_tolerance
from backend.ticket.builders.mongodb.base import (
    BaseMongoDBOperateDetailSerializer,
    BaseMongoDBOperateResourceParamBuilder,
    BaseMongoDBTicketFlowBuilder,
)
from backend.ticket.constants import TicketType


class MongoDBAddShardDetailSerializer(BaseMongoDBOperateDetailSerializer):
    class AddShardDetailSerializer(serializers.Serializer):
        cluster_id = serializers.IntegerField(help_text=_("集群ID"))
        db_version = serializers.CharField(help_text=_("DB版本"))
        add_shards_num = serializers.IntegerField(help_text=_("新增分片数"))
        current_shard_nodes_num = serializers.IntegerField(help_text=_("当前每分片节点数"))
        node_replicaset_count = serializers.IntegerField(help_text=_("单机部署实例数"))
        disaster_tolerance_level = serializers.ChoiceField(
            help_text=_("容灾级别"), choices=AffinityEnum.get_choices(), required=False, default=AffinityEnum.NONE.value
        )
        city_code = serializers.CharField(
            help_text=_("城市"), required=False, allow_blank=True, allow_null=True, default=""
        )
        resource_spec = serializers.JSONField(help_text=_("资源规格"))
        current_shards_num = serializers.IntegerField(help_text=_("当前的分片数"), required=False)
        single_host_shard_num = serializers.IntegerField(help_text=_("单节点主机分片数"), required=False)

    ip_source = serializers.ChoiceField(
        help_text=_("主机来源"), choices=IpSource.get_choices(), default=IpSource.RESOURCE_POOL
    )
    infos = serializers.ListSerializer(help_text=_("扩容shard节点数申请信息"), child=AddShardDetailSerializer())


class MongoDBAddShardFlowParamBuilder(builders.FlowParamBuilder):
    controller = MongoDBController.cluster_add_shard

    def format_ticket_data(self):
        bk_biz_id = self.ticket_data["bk_biz_id"]
        self.ticket_data["bk_app_abbr"] = AppCache.objects.get(bk_biz_id=bk_biz_id).db_app_abbr


class MongoDBAddShardResourceParamBuilder(BaseMongoDBOperateResourceParamBuilder):
    def format(self):
        # 资源申请的一些参数补充
        self.patch_info_common_affinity(
            role="mongodb", tolerance=get_mongodb_cluster_tolerance, tolerance_type="mongodb"
        )
        for info in self.ticket_data["infos"]:
            add_group = int(info["add_shards_num"] / info["node_replicaset_count"])  # 新增组数
            origin_group_info = info["resource_spec"].pop("mongodb")
            origin_group_info["count"] = int(origin_group_info["count"] / add_group)
            for i in range(add_group):
                info["resource_spec"][f"mongodb_{i}"] = origin_group_info

    def post_callback(self):
        with self.next_flow_manager() as next_flow:
            for info in next_flow.details["ticket_data"]["infos"]:
                add_group = int(info["add_shards_num"] / info["node_replicaset_count"])  # 新增组数
                info["mongo_add_shards"] = []
                for i in range(add_group):
                    info["mongo_add_shards"].append(info.pop(f"mongodb_{i}"))


@builders.BuilderFactory.register(
    TicketType.MONGODB_ADD_SHARD, is_apply=True, iam=ActionEnum.MONGODB_MANAGE, resource_apply_v2=True
)
class MongoDBAddShardFlowBuilder(BaseMongoDBTicketFlowBuilder):
    serializer = MongoDBAddShardDetailSerializer
    inner_flow_builder = MongoDBAddShardFlowParamBuilder
    inner_flow_name = _("MongoDB 分片集群增加分片")
    resource_batch_apply_builder = MongoDBAddShardResourceParamBuilder
