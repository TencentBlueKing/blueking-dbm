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

from backend import env
from backend.db_services.dbbase.instances.handlers import InstanceHandler
from backend.db_services.mysql.permission.clone.utils import get_clone_addresses, get_clone_data_list
from backend.db_services.mysql.permission.constants import CloneClusterType, CloneType
from backend.db_services.mysql.permission.exceptions import CloneDataHasExpiredException, DBPermissionBaseException
from backend.flow.engine.controller.mysql import MySQLController
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.mysql.base import BaseMySQLTicketFlowBuilder, MySQLBaseOperateDetailSerializer
from backend.ticket.constants import TicketType


class MySQLCloneRulesPluginSerializer(serializers.Serializer):
    """这里是专用于插件权限克隆的serializer"""

    source = serializers.CharField(help_text=_("源IP"))
    target = serializers.ListField(help_text=_("目标IP列表"), child=serializers.CharField())
    bk_cloud_id = serializers.IntegerField(help_text=_("云区域ID"))
    user = serializers.CharField(help_text=_("用户名"), required=False)
    target_instances = serializers.ListField(help_text=_("目标域名"), child=serializers.CharField(), required=False)


class MySQLCloneRulesSerializer(MySQLBaseOperateDetailSerializer):
    clone_plugin_infos = serializers.ListSerializer(
        help_text=_("插件的权限克隆信息"), child=MySQLCloneRulesPluginSerializer(), required=False
    )

    clone_uid = serializers.CharField(help_text=_("权限克隆数据缓存uid"), required=False)
    clone_type = serializers.ChoiceField(help_text=_("权限克隆类型"), choices=CloneType.get_choices())
    clone_cluster_type = serializers.ChoiceField(
        help_text=_("克隆集群类型"), choices=CloneClusterType.get_choices(), required=False, default=CloneClusterType.MYSQL
    )

    def validate(self, attrs):
        attrs = super().validate(attrs)
        self.validate_clone_data(attrs)
        return attrs

    def validate_clone_data(self, attrs):
        """
        校验实际会执行的数据，避免「鉴权/校验用一份数据、执行用另一份」：
        1. 必须能取到实际执行的克隆数据（clone_uid 缓存或 clone_plugin_infos，与 patch_ticket_detail 一致）
        2. 实例克隆的源和目标实例都必须属于单据所属业务
        """
        clone_data_list = get_clone_data_list(attrs)
        if not clone_data_list:
            raise serializers.ValidationError(_("权限克隆数据不存在或已过期，请重新提交权限克隆表单或excel文件"))

        # 客户端克隆的 source/target 是客户端IP，不是数据库实例，无需按业务校验归属
        if attrs.get("clone_type") != CloneType.INSTANCE:
            return

        bk_biz_id = self.context.get("bk_biz_id")
        if not bk_biz_id:
            raise serializers.ValidationError(_("缺少单据业务信息，无法校验权限克隆数据"))

        addresses = get_clone_addresses(clone_data_list)
        invalid_format_addresses = [address for address in addresses if ":" not in address]
        if invalid_format_addresses:
            raise serializers.ValidationError(
                _("权限克隆数据格式错误，实例地址需为 IP:PORT：{}").format(",".join(invalid_format_addresses))
            )

        address__machine_map = InstanceHandler(int(bk_biz_id)).get_machine_by_instances(addresses)
        invalid_addresses = [address for address in addresses if address not in address__machine_map]
        if invalid_addresses:
            raise serializers.ValidationError(_("以下实例不属于单据所属业务，不允许跨业务克隆：{}").format(",".join(invalid_addresses)))


class MySQLCloneRulesFlowParamBuilder(builders.FlowParamBuilder):
    controller = MySQLController.mysql_clone_rules

    def format_ticket_data(self):
        pass

    def post_callback(self):
        excel_url = (
            f"{env.BK_SAAS_HOST}/apis/mysql/bizs/{self.ticket.bk_biz_id}/permission/clone/"
            f"get_clone_info_excel/?ticket_id={self.ticket.id}&clone_type={self.ticket.details['clone_type']}"
        )
        flow = self.ticket.current_flow()
        flow.details.update({"clone_result_excel_url": excel_url})
        flow.save(update_fields=["details"])


@builders.BuilderFactory.register(TicketType.MYSQL_CLIENT_CLONE_RULES, iam=ActionEnum.MYSQL_PRIV_MANAGE)
class MySQLClientCloneRulesFlowBuilder(BaseMySQLTicketFlowBuilder):
    serializer = MySQLCloneRulesSerializer
    inner_flow_builder = MySQLCloneRulesFlowParamBuilder
    inner_flow_name = _("客户端权限克隆执行")
    default_need_itsm = False
    default_need_manual_confirm = False

    def patch_ticket_detail(self):
        # 与鉴权、单据校验保持同一数据源：clone_uid 缓存优先，其次插件传入的 clone_plugin_infos
        details = self.ticket.details
        clone_data = get_clone_data_list(details)
        if not clone_data:
            if "clone_uid" in details:
                raise CloneDataHasExpiredException(_("权限克隆数据已过期，请重新提交权限克隆表单或excel文件"))
            raise DBPermissionBaseException(_("权限克隆数据不合法！请检查"))

        # 权限克隆插件专用：数据已落到 clone_data，原始入参不再保留
        details.pop("clone_plugin_infos", None)
        self.ticket.update_details(clone_data=clone_data)


@builders.BuilderFactory.register(TicketType.MYSQL_INSTANCE_CLONE_RULES, iam=ActionEnum.MYSQL_AUTHORIZE)
class MySQLInstanceCloneRulesFlowBuilder(MySQLClientCloneRulesFlowBuilder):
    inner_flow_name = _("DB实例权限克隆执行")
