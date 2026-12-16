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

from backend.flow.engine.controller.mysql import MySQLController
from backend.ticket import builders
from backend.ticket.builders.common.field import DBTimezoneField
from backend.ticket.builders.mysql.base import (
    BaseMySQLTicketFlowBuilder,
    DBTableField,
    MySQLBaseOperateDetailSerializer,
)
from backend.ticket.constants import FlowRetryType, TicketType


class SyncToSpiderChecksumDetailSerializer(MySQLBaseOperateDetailSerializer):
    class SyncToSpiderChecksumInfoSerializer(serializers.Serializer):
        source_cluster_id = serializers.IntegerField(help_text=_("源集群id"))
        target_address = serializers.CharField(help_text=_("目标实例地址 ip:port"))
        db_patterns = serializers.ListField(help_text=_("匹配DB列表"), child=DBTableField(db_field=True))
        ignore_dbs = serializers.ListField(help_text=_("忽略DB列表"), child=DBTableField(db_field=True))
        table_patterns = serializers.ListField(help_text=_("匹配Table列表"), child=DBTableField())
        ignore_tables = serializers.ListField(help_text=_("忽略Table列表"), child=DBTableField())

    runtime_hour = serializers.IntegerField(help_text=_("超时时间"))
    timing = DBTimezoneField(help_text=_("定时触发时间"))
    infos = serializers.ListField(help_text=_("数据校验信息列表"), child=SyncToSpiderChecksumInfoSerializer())
    need_manual_confirm = serializers.BooleanField(help_text=_("是否需要人工确认"), default=False)

    def validate(self, attrs):
        """验证库表数据库的数据"""
        super().validate(attrs)

        # 库表选择器校验
        super().validate_database_table_selector(attrs)


class SyncToSpiderChecksumParamBuilder(builders.FlowParamBuilder):
    controller = MySQLController.sync_to_spider_checksum_scene


@builders.BuilderFactory.register(TicketType.SYNC_TO_SPIDER_CHECKSUM)
class SyncToSpiderChecksumBuilder(BaseMySQLTicketFlowBuilder):
    serializer = SyncToSpiderChecksumDetailSerializer
    inner_flow_builder = SyncToSpiderChecksumParamBuilder
    inner_flow_name = _("同步到 spider 的数据校验")
    retry_type = FlowRetryType.MANUAL_RETRY

    @property
    def need_timer(self):
        return not self.ticket.details.get("need_manual_confirm")

    @property
    def need_manual_confirm(self):
        return self.ticket.details.get("need_manual_confirm")

    @property
    def need_itsm(self):
        return True
