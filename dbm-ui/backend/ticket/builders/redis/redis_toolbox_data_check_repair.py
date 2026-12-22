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

from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.db_services.redis.redis_dts.enums import DtsBillType, DtsCopyType, ExecuteMode
from backend.db_services.redis.redis_dts.models import TbTendisDTSJob, TbTendisDtsTask
from backend.flow.engine.controller.redis import RedisController
from backend.ticket import builders
from backend.ticket.builders.common.base import BaseOperateResourceParamBuilder
from backend.ticket.builders.common.field import DBTimezoneField
from backend.ticket.builders.redis.base import BaseRedisTicketFlowBuilder, RedisBaseOperateDetailSerializer
from backend.ticket.constants import TicketType
from backend.utils.time import str2datetime


class RedisDataCheckRepairDetailSerializer(RedisBaseOperateDetailSerializer):
    """数据校验与修复"""

    class InfoSerializer(serializers.Serializer):
        bill_id = serializers.IntegerField(help_text=_("任务ID"))
        src_cluster = serializers.CharField(help_text=_("源集群访问入口"))
        dst_cluster = serializers.CharField(help_text=_("目标集群访问入口"))
        key_white_regex = serializers.CharField(help_text=_("包含key"))
        key_black_regex = serializers.CharField(help_text=_("排除key"), allow_blank=True, default="")
        dts_copy_type = serializers.CharField(help_text=_("复制方向"), read_only=True)

        def validate(self, attrs):
            lookup = {key: attrs[key] for key in ("bill_id", "src_cluster", "dst_cluster")}
            job = TbTendisDTSJob.objects.filter(
                app=str(self.context["bk_biz_id"]), dts_bill_type=DtsBillType.REDIS_CLUSTER_DATA_COPY.value, **lookup
            ).first()
            if not job:
                raise serializers.ValidationError(_("关联复制记录不存在"))
            if not TbTendisDtsTask.objects.filter(**lookup).exists():
                raise serializers.ValidationError(_("关联复制记录没有复制子任务"))
            if attrs["key_black_regex"] and job.dts_copy_type not in (
                DtsCopyType.ONE_APP_DIFF_CLUSTER,
                DtsCopyType.DIFF_APP_DIFF_CLUSTER,
                DtsCopyType.COPY_TO_OTHER_SYSTEM,
            ):
                raise serializers.ValidationError({"key_black_regex": _("该复制方向不支持排除 Key")})
            attrs["dts_copy_type"] = job.dts_copy_type
            return attrs

    execute_mode = serializers.ChoiceField(
        help_text=_("执行模式"), choices=ExecuteMode.get_choices(), default=ExecuteMode.AUTO_EXECUTION.value
    )
    specified_execution_time = DBTimezoneField(help_text=_("指定执行时间"), required=False, allow_blank=True)
    infos = serializers.ListField(help_text=_("批量校验列表"), child=InfoSerializer(), allow_empty=False)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if attrs["execute_mode"] == ExecuteMode.SCHEDULED_EXECUTION:
            if not attrs.get("specified_execution_time"):
                raise serializers.ValidationError({"specified_execution_time": _("定时执行必须指定执行时间")})
            if str2datetime(attrs["specified_execution_time"]) < timezone.now():
                raise serializers.ValidationError({"specified_execution_time": _("指定执行时间不能早于当前时间")})
            attrs["trigger_time"] = attrs["specified_execution_time"]
        else:
            attrs.pop("specified_execution_time", None)
        return attrs


class RedisDataCheckRepairParamBuilder(builders.FlowParamBuilder):
    controller = RedisController.redis_cluster_data_check_repair

    def format_ticket_data(self):
        # 旧单保留原有定时、实例选择和修复策略。复制自动发起时直接调用 Flow。
        if "data_repair_enabled" in self.ticket_data:
            return
        # 平台已处理定时，子流程无需再等待原定时间。
        self.ticket_data["execute_mode"] = ExecuteMode.AUTO_EXECUTION.value
        self.ticket_data["data_repair_enabled"] = False
        for info in self.ticket_data["infos"]:
            info["src_instances"] = ["all"]
            if info["key_black_regex"]:
                # 执行器对全为 ^key$ 的列表直接生成文件，跳过排除过滤。
                # 用等价分组走常规匹配路径，仅转换下发参数，保留单据原值。
                patterns = [line.strip() for line in info["key_white_regex"].splitlines() if line.strip()]
                if all(line.startswith("^") and line.endswith("$") for line in patterns):
                    info["key_white_regex"] = "\n".join(f"^({line[1:]})" for line in patterns)
                # 部分执行器将 .* 视为未设置过滤条件，分组后仍匹配全部 Key。
                if info["key_black_regex"] in ("*", ".*", "^.*$"):
                    info["key_black_regex"] = "^(*)$"


class RedisDataCheckRepairResourceParamBuilder(BaseOperateResourceParamBuilder):
    def post_callback(self):
        super().post_callback()


@builders.BuilderFactory.register(TicketType.REDIS_DATACOPY_CHECK_REPAIR)
class RedisDataCheckRepairFlowBuilder(BaseRedisTicketFlowBuilder):
    serializer = RedisDataCheckRepairDetailSerializer
    inner_flow_builder = RedisDataCheckRepairParamBuilder
    inner_flow_name = _("Redis 数据校验与修复")
    resource_batch_apply_builder = RedisDataCheckRepairResourceParamBuilder

    default_need_manual_confirm = False
    editable_need_manual_confirm = False

    @property
    def need_manual_confirm(self):
        return False

    @property
    def need_timer(self):
        return bool(self.ticket.details.get("trigger_time"))
