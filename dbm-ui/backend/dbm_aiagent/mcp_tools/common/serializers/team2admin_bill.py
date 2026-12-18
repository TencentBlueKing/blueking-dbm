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

from backend.dbm_aiagent.mcp_tools.common.impl.team2admin_bill import TEAM2ADMIN_ALLOWED_TICKET_TYPES


class DescribeBillSchemaInputSerializer(serializers.Serializer):
    ticket_type = serializers.CharField(
        help_text=_(
            "单据类型。team2admin-mcp 仅支持白名单内的类型，当前："
            "REDIS_CLUSTER_APPLY（Redis 集群部署）、REDIS_SCALE_UPDOWN（Redis 集群容量变更）、"
            "REDIS_KEYSTAT（Redis 内存分析）。"
            "字段结构请通过本工具按 ticket_type 查询，勿猜测。"
        )
    )

    def validate_ticket_type(self, value):
        if value not in TEAM2ADMIN_ALLOWED_TICKET_TYPES:
            raise serializers.ValidationError(
                _("ticket_type {ticket_type} is not allowed. allowed={allowed}").format(
                    ticket_type=value, allowed=sorted(TEAM2ADMIN_ALLOWED_TICKET_TYPES)
                )
            )
        return value


class DescribeBillSchemaOutputSerializer(serializers.Serializer):
    ticket_type = serializers.CharField(help_text=_("单据类型"))
    ticket_type_display = serializers.CharField(help_text=_("单据类型展示名"))
    details_fields = serializers.ListField(child=serializers.DictField(), help_text=_("details 字段说明"))


class SubmitBillInputSerializer(serializers.Serializer):
    ticket_type = serializers.CharField(
        help_text=_(
            "单据类型。team2admin-mcp 仅支持白名单内的类型，当前："
            "REDIS_CLUSTER_APPLY、REDIS_SCALE_UPDOWN、REDIS_KEYSTAT。"
            "提交前请先调用 describe_bill_schema 获取 details 字段结构。"
        )
    )
    bk_biz_id = serializers.IntegerField(help_text=_("业务 ID"))
    remark = serializers.CharField(help_text=_("备注"), required=False, allow_blank=True, default="")
    details = serializers.JSONField(help_text=_("单据 details，结构与页面提单一致，由官方单据 Serializer 校验"))
    helpers = serializers.ListField(
        child=serializers.CharField(),
        help_text=_("单据协助人"),
        required=False,
        default=list,
    )

    def validate_ticket_type(self, value):
        if value not in TEAM2ADMIN_ALLOWED_TICKET_TYPES:
            raise serializers.ValidationError(
                _("ticket_type {ticket_type} is not allowed. allowed={allowed}").format(
                    ticket_type=value, allowed=sorted(TEAM2ADMIN_ALLOWED_TICKET_TYPES)
                )
            )
        return value


class SubmitBillOutputSerializer(serializers.Serializer):
    bill_id = serializers.IntegerField(help_text=_("单据 ID"))
    bill_url = serializers.CharField(help_text=_("单据链接"))
