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

from backend.db_meta.enums import ClusterType
from backend.db_services.dbbase.constants import IpSource
from backend.flow.engine.controller.spider import SpiderController
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.common.base import HostInfoSerializer
from backend.ticket.builders.common.constants import MySQLBackupSource
from backend.ticket.builders.mysql.mysql_restore_slave import (
    MysqlRestoreSlaveDetailSerializer,
    MysqlRestoreSlaveResourceParamBuilder,
)
from backend.ticket.builders.tendbcluster.base import BaseTendbTicketFlowBuilder, TendbBaseOperateDetailSerializer
from backend.ticket.constants import TicketType


class TendbClusterRestoreSlaveDetailSerializer(MysqlRestoreSlaveDetailSerializer, TendbBaseOperateDetailSerializer):
    class RestoreInfoSerializer(serializers.Serializer):
        class OldSlaveSerializer(serializers.Serializer):
            old_slave = serializers.ListSerializer(child=HostInfoSerializer(help_text=_("旧从库 IP")))

        new_slave = HostInfoSerializer(help_text=_("新从库 IP"), required=False)
        old_nodes = OldSlaveSerializer(help_text=_("旧从库信息"))
        resource_spec = serializers.JSONField(help_text=_("新从库资源池参数"), required=False)
        cluster_id = serializers.IntegerField(help_text=_("集群ID"))

    ip_source = serializers.ChoiceField(
        help_text=_("机器来源"), choices=IpSource.get_choices(), required=False, default=IpSource.MANUAL_INPUT
    )
    backup_source = serializers.ChoiceField(help_text=_("备份源"), choices=MySQLBackupSource.get_choices())
    infos = serializers.ListField(help_text=_("集群重建信息"), child=RestoreInfoSerializer())
    disable_manual_confirm = serializers.BooleanField(help_text=(_("自愈单据禁用人工确认")), default=False)

    def validate(self, attrs):
        attrs = super(TendbBaseOperateDetailSerializer, self).validate(attrs)
        # 校验集群是否可用，集群类型为tendbcluster
        super(TendbBaseOperateDetailSerializer, self).validate_cluster_can_access(attrs)
        super(MysqlRestoreSlaveDetailSerializer, self).validated_cluster_type(attrs, ClusterType.TenDBCluster)
        # 校验新机器的云区域与集群一致
        if attrs["ip_source"] == IpSource.MANUAL_INPUT:
            super(MysqlRestoreSlaveDetailSerializer, self).validate_hosts_clusters_in_same_cloud_area(
                attrs, host_key=["new_slave"], cluster_key=["cluster_id"]
            )
        return attrs


class TendbClusterRestoreSlaveParamBuilder(builders.FlowParamBuilder):
    controller = SpiderController.tendb_cluster_remote_slave_recover

    def format_ticket_data(self):
        if self.ticket_data["ip_source"] == IpSource.RESOURCE_POOL:
            for info in self.ticket_data["infos"]:
                info["resource_spec"]["remote"] = info["resource_spec"]["new_slave"]
            return

        for info in self.ticket_data["infos"]:
            info["old_slave_ip"], info["new_slave_ip"] = info["old_slave"]["ip"], info["new_slave"]["ip"]
            info["bk_old_slave"], info["bk_new_slave"] = info.pop("old_slave"), info.pop("new_slave")


class TendbClusterRestoreSlaveResourceParamBuilder(MysqlRestoreSlaveResourceParamBuilder):
    pass


@builders.BuilderFactory.register(
    TicketType.TENDBCLUSTER_RESTORE_SLAVE,
    is_apply=True,
    is_recycle=True,
    async_build=True,
    iam=ActionEnum.TENDBCLUSTER_MANAGE,
)
class TendbClusterRestoreSlaveFlowBuilder(BaseTendbTicketFlowBuilder):
    serializer = TendbClusterRestoreSlaveDetailSerializer
    inner_flow_builder = TendbClusterRestoreSlaveParamBuilder
    inner_flow_name = _("TenDB Cluster Slave重建")
    resource_batch_apply_builder = TendbClusterRestoreSlaveResourceParamBuilder
    need_patch_recycle_host_details = True
    need_patch_machine_details = True
    # 接入 ParamValidateSerializerMixin 的反射校验链路:
    # @validates_with(TendbClusterSlaveRecoverFlowValidator) 已把校验器挂在 controller 方法上, 这里转引
    validator = SpiderController.tendb_cluster_remote_slave_recover.validator
