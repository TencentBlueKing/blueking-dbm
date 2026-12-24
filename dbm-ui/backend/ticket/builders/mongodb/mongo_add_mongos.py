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

from backend.db_meta.enums import ClusterType, MachineType
from backend.db_meta.models import AppCache
from backend.db_services.dbbase.constants import IpSource
from backend.flow.engine.controller.mongodb import MongoDBController
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.common.base import CommonValidate, get_mongodb_cluster_tolerance
from backend.ticket.builders.mongodb.base import (
    BaseMongoDBOperateDetailSerializer,
    BaseMongoDBOperateResourceParamBuilder,
    BaseMongoOperateFlowParamBuilder,
    BaseMongoShardedTicketFlowBuilder,
)
from backend.ticket.constants import TicketType


class MongoDBAddMongosDetailSerializer(BaseMongoDBOperateDetailSerializer):
    class AddMongosDetailSerializer(serializers.Serializer):
        cluster_id = serializers.IntegerField(help_text=_("集群ID"))
        role = serializers.CharField(help_text=_("接入层角色"), required=False, default=MachineType.MONGOS)
        resource_spec = serializers.JSONField(help_text=_("资源规格"))
        current_mongos_num = serializers.IntegerField(help_text=_("当前数量"), required=False)
        add_mongos_num = serializers.IntegerField(help_text=_("扩容数量"), required=False)

    is_safe = serializers.BooleanField(help_text=_("是否做安全检测"), default=True, required=False)
    ip_source = serializers.ChoiceField(
        help_text=_("主机来源"), choices=IpSource.get_choices(), default=IpSource.RESOURCE_POOL
    )
    infos = serializers.ListSerializer(help_text=_("扩容接入层申请信息"), child=AddMongosDetailSerializer())

    def validate(self, attrs):
        attrs = super().validate(attrs)
        cluster_ids = [info["cluster_id"] for info in attrs["infos"]]
        CommonValidate.validated_cluster_type(cluster_ids, ClusterType.MongoShardedCluster)
        return attrs


class MongoDBAddMongosFlowParamBuilder(BaseMongoOperateFlowParamBuilder):
    controller = MongoDBController.increase_mongos

    def format_ticket_data(self):
        bk_biz_id = self.ticket_data["bk_biz_id"]
        self.ticket_data["db_app_abbr"] = AppCache.objects.get(bk_biz_id=bk_biz_id).db_app_abbr
        self.ticket_data["infos"] = self.add_cluster_info(self.ticket_data["infos"])


class MongoDBAddMongosResourceParamBuilder(BaseMongoDBOperateResourceParamBuilder):
    def format(self):
        # 扩容接入层亲和性需要和集群亲和性保持一致
        self.patch_info_common_affinity(
            role="mongos",
            remain_machine_type=MachineType.MONGOS,
            tolerance=get_mongodb_cluster_tolerance,
            tolerance_type="mongos",
        )
        super().format()

    def post_callback(self):
        with self.next_flow_manager() as next_flow:
            for info in next_flow.details["ticket_data"]["infos"]:
                # 格式化mongodb节点信息和machine_specs规格信息
                self.format_mongo_node_infos(info)
                info["machine_specs"] = self.format_machine_specs(info["resource_spec"])


@builders.BuilderFactory.register(
    TicketType.MONGODB_ADD_MONGOS, is_apply=True, iam=ActionEnum.MONGODB_MANAGE, resource_apply_v2=True
)
class MongoDBAddMongosApplyFlowBuilder(BaseMongoShardedTicketFlowBuilder):
    serializer = MongoDBAddMongosDetailSerializer
    inner_flow_builder = MongoDBAddMongosFlowParamBuilder
    inner_flow_name = _("MongoDB 扩容接入层执行")
    resource_batch_apply_builder = MongoDBAddMongosResourceParamBuilder
