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

from backend.db_meta.enums import AccessLayer
from backend.db_meta.models import Cluster
from backend.db_services.dbbase.constants import IpSource
from backend.flow.engine.controller.spider import SpiderController
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.common.constants import MySQLBackupSource
from backend.ticket.builders.tendbcluster.base import (
    BaseTendbTicketFlowBuilder,
    TendbBaseOperateDetailSerializer,
    TendbBaseOperateResourceParamBuilder,
)
from backend.ticket.constants import TicketType


class TendbNodeRebalanceDetailSerializer(TendbBaseOperateDetailSerializer):
    class NodeRebalanceItemSerializer(serializers.Serializer):
        cluster_id = serializers.IntegerField(help_text=_("集群ID"))
        bk_cloud_id = serializers.IntegerField(help_text=_("云区域ID"))
        cluster_shard_num = serializers.IntegerField(help_text=_("集群分片数"))
        remote_shard_num = serializers.IntegerField(help_text=_("单机分片数"))
        resource_spec = serializers.JSONField(help_text=_("规格要求"))
        # 前端额外需要参数，用于详情展示
        prev_cluster_spec_name = serializers.CharField(help_text=_("变更前的规格名"))
        prev_machine_pair = serializers.CharField(help_text=_("变更前机器组数"))
        spec_id = serializers.IntegerField(help_text=_("变更前的规格id"), required=False)

    infos = serializers.ListSerializer(help_text=_("集群扩缩容信息"), child=NodeRebalanceItemSerializer())
    backup_source = serializers.ChoiceField(
        help_text=_("备份源"), choices=MySQLBackupSource.get_choices(), default=MySQLBackupSource.REMOTE
    )
    ip_source = serializers.ChoiceField(
        help_text=_("主机来源"), choices=IpSource.get_choices(), default=IpSource.RESOURCE_POOL.value
    )
    need_checksum = serializers.BooleanField(help_text=_("执行前是否需要数据校验"), default=True)

    def validate(self, attrs):
        super().validate(attrs)

        # 校验集群分片数匹配单机分片数
        for info in attrs["infos"]:
            super().validate_cluster_shard_num(info)

        return attrs


class TendbNodeRebalanceFlowParamBuilderBuilder(builders.FlowParamBuilder):
    controller = SpiderController.tendb_cluster_remote_rebalance

    def format_ticket_data(self):
        cluster_ids = [info["cluster_id"] for info in self.ticket_data["infos"]]
        cluster__module_id = {
            cluster.id: cluster.db_module_id for cluster in Cluster.objects.filter(id__in=cluster_ids)
        }
        for info in self.ticket_data["infos"]:
            info["db_module_id"] = cluster__module_id[info["cluster_id"]]


class TendbNodeRebalanceResourceParamBuilder(TendbBaseOperateResourceParamBuilder):
    def format(self):
        self.patch_info_common_affinity(role="backend_group")
        self.patch_info_module_os_params(role="backend_group", access_layer=AccessLayer.STORAGE)

    def post_callback(self):
        next_flow = self.ticket.next_flow()
        infos = next_flow.details["ticket_data"]["infos"]
        for info in infos:
            info["resource_spec"]["remote"] = info["resource_spec"].pop("master")
            info["resource_spec"].pop("slave")
            info["remote_group"] = info.pop("backend_group")

        next_flow.save(update_fields=["details"])


@builders.BuilderFactory.register(
    TicketType.TENDBCLUSTER_NODE_REBALANCE,
    is_apply=True,
    is_recycle=True,
    async_build=True,
    iam=ActionEnum.TENDBCLUSTER_MANAGE,
)
class TendbMNTApplyFlowBuilder(BaseTendbTicketFlowBuilder):
    serializer = TendbNodeRebalanceDetailSerializer
    inner_flow_builder = TendbNodeRebalanceFlowParamBuilderBuilder
    resource_batch_apply_builder = TendbNodeRebalanceResourceParamBuilder
    inner_flow_name = _("TendbCluster 集群容量变更")
    need_patch_recycle_cluster_details = True
    # 接入 ParamValidateSerializerMixin 的反射校验链路:
    # @validates_with(TendbClusterNodeRebalanceFlowValidator) 已把校验器挂在 controller 方法上, 这里转引
    validator = SpiderController.tendb_cluster_remote_rebalance.validator

    def patch_recycle_cluster_details(self):
        super().patch_recycle_cluster_details(role="backend")
