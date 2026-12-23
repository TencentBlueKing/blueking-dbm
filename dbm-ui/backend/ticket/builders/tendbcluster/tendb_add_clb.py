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

from backend.db_meta.enums import ClusterEntryRole, ClusterEntryType, TenDBClusterSpiderRole
from backend.db_meta.models import Cluster, ClusterEntry
from backend.flow.engine.controller.mysql_clb_operation import MySQLClbController
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.tendbcluster.base import BaseTendbTicketFlowBuilder, TendbSingleOpsBaseDetailSerializer
from backend.ticket.constants import TicketType


class TendbAddCLBDetailSerializer(TendbSingleOpsBaseDetailSerializer):
    """TenDBCluster 创建 CLB 单据参数校验序列化器"""

    def validate(self, attrs):
        """校验 spider_slave 创建 CLB 时实例与从库 DNS 入口均存在"""
        attrs = super().validate(attrs)
        if attrs.get("spider_role") == TenDBClusterSpiderRole.SPIDER_SLAVE:
            cluster = Cluster.objects.get(id=attrs["cluster_id"])
            if not cluster.proxyinstance_set.filter(
                tendbclusterspiderext__spider_role=TenDBClusterSpiderRole.SPIDER_SLAVE
            ).exists():
                raise serializers.ValidationError(
                    _("集群[{}]不存在 spider_slave 实例，无法创建 CLB").format(cluster.immute_domain)
                )
            if not ClusterEntry.objects.filter(
                cluster=cluster,
                cluster_entry_type=ClusterEntryType.DNS.value,
                role=ClusterEntryRole.SLAVE_ENTRY,
            ).exists():
                raise serializers.ValidationError(
                    _("集群[{}]不存在从库 DNS 入口，无法创建 spider_slave CLB").format(cluster.immute_domain)
                )
        return attrs


class TendbAddCLBFlowParamBuilder(builders.FlowParamBuilder):
    controller = MySQLClbController.clb_create

    def format_ticket_data(self):
        super().format_ticket_data()


@builders.BuilderFactory.register(TicketType.TENDBCLUSTER_ADD_CLB, iam=ActionEnum.TENDBCLUSTER_LOADBALANCE_MANAGE)
class TendbAddCLBFlowBuilder(BaseTendbTicketFlowBuilder):
    serializer = TendbAddCLBDetailSerializer
    inner_flow_builder = TendbAddCLBFlowParamBuilder
    inner_flow_name = _("创建CLB")
    default_need_itsm = False
