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

from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.db_services.dbbase.constants import IpSource
from backend.flow.consts import RollbackType
from backend.flow.engine.controller.mysql import MySQLController
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.common.base import BaseOperateResourceParamBuilder, HostInfoSerializer
from backend.ticket.builders.common.constants import MySQLBackupSource, RollbackBuildClusterType
from backend.ticket.builders.common.field import DBTimezoneField
from backend.ticket.builders.mysql.base import (
    BaseMySQLTicketFlowBuilder,
    DBTableField,
    MySQLBaseOperateDetailSerializer,
)
from backend.ticket.constants import FlowRetryType, TicketType
from backend.utils.time import str2datetime


class MySQLFixPointRollbackDetailSerializer(MySQLBaseOperateDetailSerializer):
    class FixPointRollbackSerializer(serializers.Serializer):
        cluster_id = serializers.IntegerField(help_text=_("集群ID"))
        target_cluster_id = serializers.IntegerField(help_text=_("回档集群ID"), default=False)
        rollback_host = HostInfoSerializer(help_text=_("备份新机器"), default=False)
        resource_spec = serializers.JSONField(help_text=_("资源规格"), required=False)
        backup_source = serializers.ChoiceField(help_text=_("备份源"), choices=MySQLBackupSource.get_choices())
        rollback_type = serializers.ChoiceField(help_text=_("回档类型"), choices=RollbackType.get_choices())
        rollback_time = DBTimezoneField(
            help_text=_("回档时间"), required=False, allow_blank=True, allow_null=True, default=""
        )
        backupinfo = serializers.DictField(
            help_text=_("备份文件信息"), required=False, allow_null=True, allow_empty=True, default={}
        )
        databases = serializers.ListField(help_text=_("目标库列表"), child=DBTableField(db_field=True))
        databases_ignore = serializers.ListField(help_text=_("忽略库列表"), child=DBTableField(db_field=True))
        tables = serializers.ListField(help_text=_("目标table列表"), child=DBTableField())
        tables_ignore = serializers.ListField(help_text=_("忽略table列表"), child=DBTableField())

        affect_database_list = serializers.ListField(
            help_text=_("影响的DB"), child=serializers.CharField(), allow_null=True, required=False
        )

    rollback_cluster_type = serializers.ChoiceField(
        help_text=_("回档集群类型"), choices=RollbackBuildClusterType.get_choices()
    )
    ignore_check_db = serializers.BooleanField(help_text=_("是否忽略业务库"), required=False, default=False)
    ip_source = serializers.ChoiceField(help_text=_("机器来源"), choices=IpSource.get_choices(), required=False)
    infos = serializers.ListSerializer(help_text=_("定点构造信息"), child=FixPointRollbackSerializer())

    @classmethod
    def validate_rollback_info(cls, rollback_cluster_type, info, now):
        # 校验回档集群类型参数
        if rollback_cluster_type == RollbackBuildClusterType.BUILD_INTO_NEW_CLUSTER and not (
            info.get("rollback_host") or info.get("resource_spec")
        ):
            raise serializers.ValidationError(_("请提供部署新集群的机器信息"))

        if rollback_cluster_type != RollbackBuildClusterType.BUILD_INTO_NEW_CLUSTER and not info.get(
            "target_cluster_id"
        ):
            raise serializers.ValidationError(_("请提供部署新集群的机器信息"))

        # 校验rollback_time和backupinfo参数至少存在一个
        if not info["rollback_time"] and not info["backupinfo"]:
            raise serializers.ValidationError(_("请保证rollback_time或backupinfo参数至少存在一个"))

        if not info["rollback_time"]:
            return

        # 校验定点回档时间不能大于当前时间
        rollback_time = str2datetime(info["rollback_time"])
        if rollback_time > now:
            raise serializers.ValidationError(_("定点时间{}不能晚于当前时间{}").format(rollback_time, now))

        # 指定时间构造需要检查binlog是否完整 todo
        # backup_handler = MySQLBackupHandler(cluster_id=info["cluster_id"])
        # backup_info = backup_handler.get_tendb_latest_backup_info(latest_time=rollback_time)
        # if backup_info is None:
        #     raise serializers.ValidationError(_("最近一次备份时间：{}没有备份信息").format(rollback_time))
        # backup_time = str2datetime(backup_info["backup_time"])
        # binlog_result = backup_handler.get_binlog_for_rollback(backup_info, backup_time, rollback_time)
        # if "query_binlog_error" in binlog_result.keys():
        #     raise serializers.ValidationError(
        #         _("{} binlog sql: {}").format(binlog_result["query_binlog_error"], backup_handler.query)
        #     )

    def validate_cluster_can_access(self, attrs):
        # 回档单据不校验集群状态
        return attrs

    def validate(self, attrs):
        attrs = super().validate(attrs)

        now = datetime.datetime.now(timezone.utc)
        for info in attrs["infos"]:
            self.validate_rollback_info(attrs["rollback_cluster_type"], info, now)

        # TODO: 库表校验

        return attrs


class MySQLFixPointRollbackFlowParamBuilder(builders.FlowParamBuilder):
    rollback_to_new_controller = MySQLController.mysql_rollback_data_cluster_scene
    rollback_to_exist_controller = MySQLController.mysql_rollback_to_cluster_scene

    def format_ticket_data(self):
        rollback_cluster_type = self.ticket_data["rollback_cluster_type"]
        for info in self.ticket_data["infos"]:
            # 格式化定点回档部署的信息
            if rollback_cluster_type == RollbackBuildClusterType.BUILD_INTO_NEW_CLUSTER:
                if self.ticket_data["ip_source"] == IpSource.MANUAL_INPUT:
                    info["rollback_ip"] = info["rollback_host"]["ip"]
                    info["bk_rollback"] = info.pop("rollback_host")
            else:
                info["rollback_cluster_id"] = info.pop("target_cluster_id")

    def build_controller_info(self) -> dict:
        if self.ticket_data["rollback_cluster_type"] == RollbackBuildClusterType.BUILD_INTO_NEW_CLUSTER:
            self.controller = self.rollback_to_new_controller
        else:
            self.controller = self.rollback_to_exist_controller
        return super().build_controller_info()


class MysqlFixPointRollbackResourceParamBuilder(BaseOperateResourceParamBuilder):
    def format(self):
        self.patch_info_common_affinity(role="rollback_host")

    def post_callback(self):
        next_flow = self.ticket.next_flow()
        for info in next_flow.details["ticket_data"]["infos"]:
            info["rollback_ip"] = info["rollback_host"][0]["ip"]
            info["bk_rollback"] = info.pop("rollback_host")[0]
            info["resource_spec"]["single"] = info["resource_spec"].pop("rollback_host")
        next_flow.save(update_fields=["details"])


@builders.BuilderFactory.register(
    TicketType.MYSQL_ROLLBACK_CLUSTER,
    is_apply=True,
    async_build=True,
    iam=ActionEnum.MYSQL_ROLLBACK_CLUSTER,
    resource_apply_v2=True,
)
class MysqlFixPointRollbackFlowBuilder(BaseMySQLTicketFlowBuilder):
    serializer = MySQLFixPointRollbackDetailSerializer
    inner_flow_builder = MySQLFixPointRollbackFlowParamBuilder
    resource_batch_apply_builder = MysqlFixPointRollbackResourceParamBuilder
    inner_flow_name = _("定点构造执行")
    retry_type = FlowRetryType.MANUAL_RETRY
    validator = MySQLController.mysql_rollback_to_cluster_scene.validator


@builders.BuilderFactory.register(
    TicketType.MYSQL_FIXPOINT_NEW_CLUSTER,
    is_apply=True,
    async_build=True,
    iam=ActionEnum.MYSQL_ROLLBACK_CLUSTER,
    resource_apply_v2=True,
)
class MysqlFixPointFlowNewClusterBuilder(MysqlFixPointRollbackFlowBuilder):
    inner_flow_name = _("定点构造执行")


@builders.BuilderFactory.register(
    TicketType.MYSQL_FIXPOINT_EXIST_CLUSTER,
    is_apply=True,
    async_build=True,
    iam=ActionEnum.MYSQL_ROLLBACK_CLUSTER,
)
class MysqlFixPointFlowExistClusterBuilder(MysqlFixPointRollbackFlowBuilder):
    inner_flow_name = _("定点构造执行")


@builders.BuilderFactory.register(
    TicketType.MYSQL_ROLLBACK, is_apply=True, async_build=True, iam=ActionEnum.MYSQL_ROLLBACK
)
class MysqlRollbackFlowBuilder(MysqlFixPointRollbackFlowBuilder):
    inner_flow_name = _("定点回档执行")
