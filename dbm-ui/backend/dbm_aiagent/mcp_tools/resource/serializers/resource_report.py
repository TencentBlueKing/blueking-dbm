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

MAX_QUERY_DAYS = 366


class ResourceReportQuerySerializer(serializers.Serializer):
    """资源池报表查询入参"""

    data_type = serializers.ChoiceField(
        help_text=_("报表类型: detail=资源池存量(db_report_resource_detail), change=资源池变化(db_report_resource_change_detail)"),
        choices=("detail", "change"),
    )
    start_date = serializers.DateField(help_text=_("统计日期起始(含), 对应 stat_at"))
    end_date = serializers.DateField(help_text=_("统计日期结束(含), 对应 stat_at"))
    rs_type = serializers.CharField(
        help_text=_("资源专用组件类型, 如 mysql/redis, 不传则查询全部"),
        required=False,
        max_length=64,
    )
    limit = serializers.IntegerField(
        help_text=_("返回条数上限, 默认1000, 最大5000"),
        required=False,
        default=1000,
        min_value=1,
        max_value=5000,
    )

    def validate(self, attrs):
        """校验日期区间方向及跨度, 防止反区间静默返回空、超长区间拖垮 report_db"""
        start_date = attrs["start_date"]
        end_date = attrs["end_date"]
        if start_date > end_date:
            raise serializers.ValidationError(_("start_date 不能晚于 end_date"))
        if (end_date - start_date).days > MAX_QUERY_DAYS:
            raise serializers.ValidationError(_("查询跨度不能超过 %(days)s 天") % {"days": MAX_QUERY_DAYS})
        return attrs


class ResourceReportRowSerializer(serializers.Serializer):
    """资源池报表单行数据"""

    bk_biz_id = serializers.IntegerField()
    rs_type = serializers.CharField()
    event = serializers.CharField(required=False, allow_null=True)
    city = serializers.CharField()
    sub_zone = serializers.CharField()
    device_class = serializers.CharField()
    os_name = serializers.CharField()
    cpu_num = serializers.IntegerField()
    dram_cap = serializers.IntegerField()
    total_data_storage_cap = serializers.IntegerField(allow_null=True)
    disk_type = serializers.IntegerField(allow_null=True)
    cnt = serializers.IntegerField()
    create_at = serializers.DateField()
    stat_at = serializers.DateField()


class ResourceReportOutputSerializer(serializers.Serializer):
    """资源池报表查询出参"""

    total = serializers.IntegerField(help_text=_("符合条件的总条数"))
    rows = ResourceReportRowSerializer(many=True, help_text=_("当前页数据"))
