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

from backend.db_meta.models import Cluster
from backend.db_services.dbbase.constants import IpSource
from backend.flow.engine.controller.spider import SpiderController
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.common.base import BaseOperateResourceParamBuilder
from backend.ticket.builders.tendbcluster.base import BaseTendbTicketFlowBuilder, TendbBaseOperateDetailSerializer
from backend.ticket.constants import TicketType


class TendbMNTApplyDetailSerializer(TendbBaseOperateDetailSerializer):
    class MNTApplySerializer(serializers.Serializer):
        cluster_id = serializers.IntegerField(help_text=_("集群ID"))
        bk_cloud_id = serializers.IntegerField(help_text=_("云区域ID"))
        spider_ip_list = serializers.ListField(help_text=_("运维节点信息"), child=serializers.DictField(), required=False)
        resource_spec = serializers.JSONField(help_text=_("资源规格参数"), required=False)

    infos = serializers.ListField(help_text=_("添加spider运维节点信息"), child=MNTApplySerializer())
    ip_source = serializers.ChoiceField(
        help_text=_("机器导入类型"), choices=IpSource.get_choices(), required=False, default=IpSource.RESOURCE_POOL
    )

    def validate(self, attrs):
        super().validate(attrs)
        self.validate_max_spider_master_mnt_count(attrs)
        return attrs


class TendbMNTApplyParamBuilder(builders.FlowParamBuilder):
    controller = SpiderController.add_spider_mnt_scene

    def format_ticket_data(self):
        cluster_ids = [info["cluster_id"] for info in self.ticket_data["infos"]]
        cluster_id__domain = {
            cluster.id: cluster.immute_domain for cluster in Cluster.objects.filter(id__in=cluster_ids)
        }
        for info in self.ticket_data["infos"]:
            info.update(immutable_domain=cluster_id__domain[info["cluster_id"]])


class TendbMNTApplyResourceParamBuilder(BaseOperateResourceParamBuilder):
    def post_callback(self):
        next_flow = self.ticket.next_flow()
        for info in next_flow.details["ticket_data"]["infos"]:
            info["resource_spec"]["spider"] = info["resource_spec"].pop("spider_ip_list")
        next_flow.save(update_fields=["details"])


@builders.BuilderFactory.register(
    TicketType.TENDBCLUSTER_SPIDER_MNT_APPLY, is_apply=True, iam=ActionEnum.TENDBCLUSTER_MANAGE
)
class TendbMNTApplyFlowBuilder(BaseTendbTicketFlowBuilder):
    serializer = TendbMNTApplyDetailSerializer
    inner_flow_builder = TendbMNTApplyParamBuilder
    resource_batch_apply_builder = TendbMNTApplyResourceParamBuilder
    inner_flow_name = _("TendbCluster 添加运维节点")
    # 接入 ParamValidateSerializerMixin 的反射校验链路:
    # @validates_with(TendbClusterAddSpiderMntFlowValidator) 已把校验器挂在 controller 方法上, 这里转引
    validator = SpiderController.add_spider_mnt_scene.validator
