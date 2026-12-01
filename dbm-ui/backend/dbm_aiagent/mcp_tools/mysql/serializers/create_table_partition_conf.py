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

from backend.ticket.builders.mysql.base import DBTableField

# 与分区服务 mcpPartitionColumnTypes 保持一致。同一字段类型可以对应多种分区类型，不能由字段类型反推。
PARTITION_TYPE_COLUMN_TYPES = {
    0: ("date", "datetime"),
    5: ("timestamp",),
    6: ("int", "bigint"),
    7: ("date", "datetime"),
    8: ("timestamp",),
    101: ("int", "bigint"),
}

PARTITION_TYPE_HELP = _(
    "分区类型，必填。0: RANGE(TO_DAYS)，字段 date/datetime；"
    "5: RANGE(UNIX_TIMESTAMP)，字段 timestamp；"
    "6: 字段 int/bigint；"
    "7: 字段 date/datetime；"
    "8: 字段 timestamp；"
    "101: RANGE(整数日期)，字段 int/bigint。"
    "同一字段类型对应多种分区类型，必须由调用方指定。"
)


class CreateTablePartitionConfInputSerializer(serializers.Serializer):
    cluster_domain = serializers.CharField(help_text=_("集群域名"), required=True)
    db_name = DBTableField(help_text=_("库名，允许 %"), db_field=True)
    table_name = DBTableField(help_text=_("表名，不允许通配"))
    partition_column = serializers.RegexField(
        r"^[A-Za-z_][A-Za-z0-9_]{0,63}$",
        help_text=_("分区字段"),
        error_messages={"invalid": _("分区字段只能由字母、数字和下划线组成，且不能以数字开头")},
    )
    partition_type = serializers.IntegerField(help_text=PARTITION_TYPE_HELP)
    partition_column_type = serializers.CharField(
        help_text=_("分区字段类型。不传则按实例 data_type 补齐；传入则必须与实例 data_type 一致"),
        required=False,
        allow_blank=True,
        allow_null=True,
    )
    partition_time_interval = serializers.IntegerField(help_text=_("分区间隔（天）"), min_value=1)
    expire_time = serializers.IntegerField(help_text=_("数据过期时间（天）"), min_value=1)
    execute = serializers.BooleanField(help_text=_("创建成功后是否立即执行"), required=False, default=False)

    def validate_partition_type(self, value):
        if value not in PARTITION_TYPE_COLUMN_TYPES:
            raise serializers.ValidationError(
                _("不支持的分区类型 {}，仅支持 {}").format(value, "、".join(str(item) for item in PARTITION_TYPE_COLUMN_TYPES))
            )
        return value

    def validate(self, attrs):
        table_name = attrs["table_name"]
        if any(char in table_name for char in ("%", "*", "?")):
            raise serializers.ValidationError(_("分区表不支持通配"))

        column_type = (attrs.get("partition_column_type") or "").strip().lower()
        if column_type:
            allowed = PARTITION_TYPE_COLUMN_TYPES[attrs["partition_type"]]
            if column_type not in allowed:
                raise serializers.ValidationError(
                    _("分区类型 {} 与字段类型 {} 不匹配，允许的字段类型：{}").format(
                        attrs["partition_type"], column_type, "、".join(allowed)
                    )
                )
            attrs["partition_column_type"] = column_type
        else:
            attrs["partition_column_type"] = None

        if attrs["expire_time"] < attrs["partition_time_interval"]:
            raise serializers.ValidationError(_("过期时间必须不小于分区间隔"))
        if attrs["expire_time"] % attrs["partition_time_interval"]:
            raise serializers.ValidationError(_("过期时间必须是分区间隔的整数倍"))
        return attrs


class CreateTablePartitionConfBatchInputSerializer(serializers.Serializer):
    configs = CreateTablePartitionConfInputSerializer(many=True, allow_empty=False, help_text=_("完整分区配置列表"))


class CreatedPartitionConfigSerializer(serializers.Serializer):
    config_id = serializers.IntegerField(help_text=_("分区配置 ID"))
    dblike = serializers.CharField(help_text=_("库匹配规则"))
    tblike = serializers.CharField(help_text=_("表匹配规则"))
    partition_column = serializers.CharField(help_text=_("分区字段"))
    partition_column_type = serializers.CharField(help_text=_("分区字段类型"))
    partition_type = serializers.IntegerField(help_text=_("分区类型"))
    partition_time_interval = serializers.IntegerField(help_text=_("分区间隔（天）"))
    expire_time = serializers.IntegerField(help_text=_("数据过期时间（天）"))
    phase = serializers.CharField(help_text=_("启用状态"))


class CreatedPartitionTicketSerializer(serializers.Serializer):
    ticket_id = serializers.IntegerField(help_text=_("单据 ID"))
    ticket_type = serializers.CharField(help_text=_("单据类型"))
    status = serializers.CharField(help_text=_("单据状态"))


class CreateTablePartitionConfOutputSerializer(serializers.Serializer):
    cluster_domain = serializers.CharField(help_text=_("集群域名"))
    db_name = serializers.CharField(help_text=_("库名"))
    table_name = serializers.CharField(help_text=_("表名"))
    partition_column = serializers.CharField(help_text=_("分区字段"))
    partition_column_type = serializers.CharField(help_text=_("实际写入的分区字段类型"))
    partition_type = serializers.IntegerField(help_text=_("分区类型"))
    created = serializers.BooleanField(help_text=_("是否已创建配置"))
    executed = serializers.BooleanField(help_text=_("是否已发起执行单据"))
    configs = CreatedPartitionConfigSerializer(many=True, help_text=_("已创建的分区配置"))
    tickets = CreatedPartitionTicketSerializer(many=True, help_text=_("执行单据，未执行时为空"))
    warning = serializers.CharField(help_text=_("锁表等提示"), allow_null=True, required=False)
    error = serializers.CharField(help_text=_("本条失败原因，成功时为空"), allow_null=True, allow_blank=True, required=False)


class CreateTablePartitionConfBatchOutputSerializer(serializers.Serializer):
    results = CreateTablePartitionConfOutputSerializer(many=True, help_text=_("按请求顺序返回每条配置的写入结果"))
