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

from backend.flow.engine.controller.spider import SpiderController
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.tendbcluster.base import BaseTendbTicketFlowBuilder, TendbBaseOperateDetailSerializer
from backend.ticket.builders.tendbcluster.tendb_master_slave_switch import TendbMasterSlaveSwitchDetailSerializer
from backend.ticket.constants import TicketType


class TendbMasterFailOverDetailSerializer(TendbMasterSlaveSwitchDetailSerializer):
    force = serializers.BooleanField(help_text=_("是否强制执行(互切不强制，故障切强制)"), required=False, default=True)
    serializers.BooleanField(help_text=_("是否检测数据同步延时情况"))

    def validate(self, attrs):
        attrs = super(TendbBaseOperateDetailSerializer, self).validate(attrs)
        # 校验集群是否可用，集群类型为tendbcluster
        super(TendbBaseOperateDetailSerializer, self).validate_cluster_can_access(attrs)
        if not attrs["force"]:
            raise serializers.ValidationError(_("主故障切换场景需要强制执行"))

        return attrs


class TendbMasterFailOverParamBuilder(builders.FlowParamBuilder):
    controller = SpiderController.tendbcluster_remote_fail_over_scene


@builders.BuilderFactory.register(TicketType.TENDBCLUSTER_MASTER_FAIL_OVER, iam=ActionEnum.TENDBCLUSTER_MANAGE)
class TendbMasterFailOverFlowBuilder(BaseTendbTicketFlowBuilder):
    serializer = TendbMasterFailOverDetailSerializer
    inner_flow_builder = TendbMasterFailOverParamBuilder
    inner_flow_name = _("TendbCluster 主故障切换")


class TendbInstanceFailOverDetailSerializer(TendbMasterFailOverDetailSerializer):
    """主库实例故障切换单据序列化, master 必须携带端口"""

    def validate(self, attrs):
        attrs = super().validate(attrs)
        for info in attrs["infos"]:
            for switch_tuple in info["switch_tuples"]:
                if not switch_tuple["master"].get("port"):
                    raise serializers.ValidationError(_("主库实例故障切换需要指定主库端口"))
        # 主库故障后从库 IO 线程必然中断, 延迟检测一定失败, 实例级故障切换固定不检测延迟
        attrs["is_check_delay"] = False
        return attrs


class TendbInstanceFailOverParamBuilder(builders.FlowParamBuilder):
    controller = SpiderController.tendbcluster_inst_failover_scene


@builders.BuilderFactory.register(TicketType.TENDBCLUSTER_INSTANCE_FAIL_OVER, iam=ActionEnum.TENDBCLUSTER_MANAGE)
class TendbInstanceFailOverFlowBuilder(BaseTendbTicketFlowBuilder):
    """主库实例故障切换走独立流程, 与主机级故障切换/主从互切互不依赖"""

    serializer = TendbInstanceFailOverDetailSerializer
    inner_flow_builder = TendbInstanceFailOverParamBuilder
    inner_flow_name = _("TendbCluster 主库实例故障切换")
