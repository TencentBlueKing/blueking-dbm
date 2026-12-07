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
import math
import urllib.parse
from collections import defaultdict

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend import env
from backend.bk_web.serializers import AuditedSerializer
from backend.configuration.constants import DBType
from backend.core.notify.constants import MsgType
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import AppCache
from backend.db_monitor import mock_data, tag_policy
from backend.db_monitor.constants import (
    CLUSTER_MACHINE_LOAD_QUERY_TEMPLATE,
    AlertLevelEnum,
    AlertRecoveryStatusEnum,
    AlertStageEnum,
    AlertStatusEnum,
    DetectAlgEnum,
    OperatorEnum,
    PolicyGlobalCode,
    PolicyTargetMode,
    TagMatchType,
    TargetLevel,
)
from backend.db_monitor.exceptions import AutofixException
from backend.db_monitor.mock_data import CALLBACK_REQUEST
from backend.db_monitor.models import ClusterLoadRule, CollectTemplate, MonitorPolicy, NoticeGroup, RuleTemplate
from backend.db_monitor.models.alarm import DutyRule
from backend.db_monitor.utils import extract_shield_infos
from backend.db_periodic_task.constants import NoticeSignalEnum
from backend.ticket.constants import TicketType


class GetDashboardSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"), required=True)
    cluster_type = serializers.ChoiceField(choices=ClusterType.get_choices(), required=True)
    cluster_id = serializers.IntegerField(help_text=_("集群ID"), required=False)
    instance_id = serializers.IntegerField(help_text=_("节点实例ID"), required=False)


class GetBusinessDashboardSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"))


class DashboardUrlSerializer(serializers.Serializer):
    url = serializers.URLField(help_text=_("监控仪表盘地址"))


class NoticeGroupSerializer(AuditedSerializer, serializers.ModelSerializer):
    used_count = serializers.SerializerMethodField()

    def get_used_count(self, obj):
        return self.context["group_used"].get(obj.id, {})

    class Meta:
        model = NoticeGroup
        fields = "__all__"


class NoticeGroupCreateSerializer(NoticeGroupSerializer):
    class Meta:
        model = NoticeGroup
        fields = ["name", "bk_biz_id", "receivers", "details"]
        swagger_schema_fields = {"example": mock_data.CREATE_NOTICE_GROUP}


class NoticeGroupUpdateSerializer(NoticeGroupSerializer):
    class Meta:
        model = NoticeGroup
        fields = ["name", "bk_biz_id", "receivers", "details"]
        swagger_schema_fields = {"example": mock_data.UPDATE_NOTICE_GROUP}


class DutyRuleSerializer(AuditedSerializer, serializers.ModelSerializer):
    biz_config_display = serializers.SerializerMethodField(help_text=_("业务配置信息"))

    @property
    def biz_name_map(self):
        if not hasattr(self, "_biz_name_map"):
            setattr(self, "_biz_name_map", AppCache.get_appcache(key="appcache_dict"))
        return self._biz_name_map

    class Meta:
        model = DutyRule
        fields = "__all__"

    def get_biz_config_display(self, obj):
        biz_config_display = defaultdict(dict)
        for key, bizs in obj.biz_config.items():
            infos = [{"bk_biz_id": biz, "bk_biz_name": self.biz_name_map[str(biz)]["bk_biz_name"]} for biz in bizs]
            biz_config_display[key] = infos
        return biz_config_display


class DutyRuleCreateSerializer(DutyRuleSerializer):
    class Meta:
        model = DutyRule
        fields = "__all__"
        swagger_schema_fields = {"example": mock_data.CREATE_HANDOFF_DUTY_RULE}


class DutyRuleUpdateSerializer(DutyRuleSerializer):
    class Meta:
        model = DutyRule
        fields = "__all__"
        swagger_schema_fields = {"example": mock_data.CREATE_CUSTOM_DUTY_RULE}


class CollectTemplateSerializer(AuditedSerializer, serializers.ModelSerializer):
    class Meta:
        model = CollectTemplate
        fields = "__all__"


class RuleTemplateSerializer(AuditedSerializer, serializers.ModelSerializer):
    class Meta:
        model = RuleTemplate
        fields = "__all__"


class ClusterLoadRuleSerializer(AuditedSerializer, serializers.ModelSerializer):
    class Meta:
        model = ClusterLoadRule
        fields = "__all__"

    def validate(self, attrs):
        instance = self.instance
        tag_key = attrs.get("tag_key", getattr(instance, "tag_key", ""))
        tag_value = attrs.get("tag_value", getattr(instance, "tag_value", ""))
        if tag_value and not tag_key:
            raise serializers.ValidationError(_("配置了标签值时，标签键不能为空"))

        bk_biz_id = attrs.get("bk_biz_id", getattr(instance, "bk_biz_id", 0))
        if bk_biz_id is not None and bk_biz_id < 0:
            raise serializers.ValidationError(_("业务ID bk_biz_id 不能小于 0"))

        db_type = attrs.get("db_type", getattr(instance, "db_type", DBType.Redis.value))
        db_type_value = getattr(db_type, "value", db_type)
        cluster_type = attrs.get("cluster_type", getattr(instance, "cluster_type", ""))
        if cluster_type:
            if cluster_type not in ClusterType.get_values():
                raise serializers.ValidationError(_("不支持的集群类型 {}").format(cluster_type))
            try:
                actual_db_type = ClusterType.cluster_type_to_db_type(cluster_type)
            except ValueError:
                actual_db_type = None
            if getattr(actual_db_type, "value", actual_db_type) != db_type_value:
                raise serializers.ValidationError(_("集群类型 {} 不属于数据库类型 {}").format(cluster_type, db_type_value))

        machine_type = attrs.get("machine_type", getattr(instance, "machine_type", ""))
        machine_type_value = getattr(machine_type, "value", machine_type)
        metric = attrs.get("metric", getattr(instance, "metric", ""))
        supported_metrics = set()
        for machine, metrics in CLUSTER_MACHINE_LOAD_QUERY_TEMPLATE.items():
            if getattr(machine, "value", machine) == machine_type_value:
                supported_metrics = set(metrics)
                break
        if metric not in supported_metrics:
            raise serializers.ValidationError(
                _("机器类型 {} 不支持的指标 {}，可选: {}").format(machine_type_value, metric, ",".join(sorted(supported_metrics)))
            )

        max_value = attrs.get("max_value", getattr(instance, "max_value", None))
        min_value = attrs.get("min_value", getattr(instance, "min_value", None))
        for field_name, value in (("max_value", max_value), ("min_value", min_value)):
            if value is None:
                continue
            if not math.isfinite(value):
                raise serializers.ValidationError(_("阈值 {} 必须是有效数字").format(field_name))
            if value < 0:
                raise serializers.ValidationError(_("阈值 {} 不能小于 0").format(field_name))
        if min_value is not None and max_value is not None and min_value > max_value:
            raise serializers.ValidationError(_("低负载阈值 min_value 不能大于高负载阈值 max_value"))
        return attrs


class MonitorPolicySerializer(AuditedSerializer, serializers.ModelSerializer):
    event_url = serializers.SerializerMethodField(method_name="get_event_url")
    config_mode = serializers.SerializerMethodField(method_name="get_config_mode")
    tag_condition_status = serializers.SerializerMethodField(method_name="get_tag_condition_status")
    target_summary = serializers.SerializerMethodField(method_name="get_target_summary")

    def get_event_url(self, obj):
        """
        监控事件跳转链接
        """

        bk_biz_id = obj.bk_biz_id or env.DBA_APP_BK_BIZ_ID
        query_string = urllib.parse.urlencode(
            {
                "queryString": _("策略ID : {} AND 状态 : {}").format(obj.monitor_policy_id, _("未恢复")),
                "from": "now-30d",
                "to": "now",
                # -2 代表有告警的空间
                "bizIds": -2,
            }
        )

        return f"{env.BKMONITOR_URL}/?bizId={bk_biz_id}#/event-center?{query_string}"

    def get_config_mode(self, obj):
        """监控目标的配置方式：按对象条件 / 按集群标签"""
        return PolicyTargetMode.TAG.value if obj.tag_conditions else PolicyTargetMode.OBJECT.value

    def get_tag_condition_status(self, obj):
        """标签条件有效性，用于列表置灰、删除线与 tooltip；按对象条件时恒为 valid

        列表序列化会预加载 tag_values_cache，避免每条策略各查一次标签表。
        """
        return tag_policy.build_condition_status(
            obj.bk_biz_id, obj.tag_conditions, tag_values_cache=self.context.get("tag_values_cache")
        )

    def get_target_summary(self, obj):
        """监控目标摘要文本，前端直接展示，不要用 targets 渲染"""
        return tag_policy.build_summaries(obj)

    class Meta:
        model = MonitorPolicy
        fields = "__all__"


class MonitorPolicyCreateSerializer(MonitorPolicySerializer):
    """创建策略：平台级策略只由后台同步监控模板生成，接口侧只允许创建业务级策略"""

    bk_biz_id = serializers.IntegerField(
        help_text=_("业务ID"), min_value=1, error_messages={"min_value": _("不支持通过接口创建平台级告警策略")}
    )


class MonitorPolicyListSerializer(MonitorPolicySerializer):
    event_count = serializers.SerializerMethodField(method_name="get_event_count")

    def get_event_count(self, obj):
        bk_biz_id = int(self.context["request"].query_params.get("bk_biz_id"))
        policy_events = self.context["events"].get(str(obj.monitor_policy_id), {})
        if bk_biz_id > 0:
            return int(policy_events.get(str(bk_biz_id), 0))
        return sum(map(lambda x: int(x), policy_events.values()))

    class Meta:
        model = MonitorPolicy
        exclude = ["parent_details"]


class MonitorPolicyUpdateSerializer(AuditedSerializer, serializers.ModelSerializer):
    class TargetSerializer(serializers.Serializer):
        """
        告警目标
        """

        class TargetRuleSerializer(serializers.Serializer):
            key = serializers.CharField(help_text=_("指标名"))
            value = serializers.ListSerializer(child=serializers.CharField(), allow_empty=True)
            method = serializers.CharField(help_text=_("条件符号"))

        level = serializers.ChoiceField(choices=TargetLevel.get_choices())
        rule = TargetRuleSerializer()

    class TagConditionSerializer(serializers.Serializer):
        """
        集群标签条件，每条子策略最多一个标签键
        """

        key = serializers.CharField(help_text=_("标签键"))
        values = serializers.ListField(
            child=serializers.CharField(), help_text=_("标签值，任意值时不填"), required=False, default=list
        )
        match_type = serializers.ChoiceField(
            help_text=_("匹配方式"), choices=TagMatchType.get_choices(), required=False, default=TagMatchType.IN.value
        )

        def validate(self, attrs):
            values, match_type = attrs.get("values") or [], attrs["match_type"]
            # 具体值与任意值互斥
            if match_type == TagMatchType.EXISTS.value and values:
                raise serializers.ValidationError(_("选择任意值时不能同时选择具体标签值"))
            if match_type != TagMatchType.EXISTS.value and not values:
                raise serializers.ValidationError(_("请选择标签值"))
            if match_type == TagMatchType.EQ.value and len(values) > 1:
                raise serializers.ValidationError(_("单值匹配只允许选择一个标签值"))
            return attrs

    class TestRuleSerializer(serializers.Serializer):
        """
        检测规则
        """

        class TestRuleConfigSerializer(serializers.Serializer):
            method = serializers.ChoiceField(choices=OperatorEnum.get_choices())
            threshold = serializers.FloatField()

        type = serializers.ChoiceField(choices=DetectAlgEnum.get_choices(), required=False)
        level = serializers.ChoiceField(choices=AlertLevelEnum.get_choices())
        config = serializers.ListSerializer(
            child=serializers.ListField(child=TestRuleConfigSerializer()), allow_empty=False
        )
        unit_prefix = serializers.CharField(allow_blank=True)

    class DetectsConfigSerializer(serializers.Serializer):
        class TriggerConfigSerializer(serializers.Serializer):
            count = serializers.IntegerField(help_text=_("触发次数"))
            check_window = serializers.IntegerField(help_text=_("检测周期（分钟）"))
            uptime = serializers.JSONField(help_text=_("生效时间配置"))

        class RecoveryConfigSerializer(serializers.Serializer):
            check_window = serializers.IntegerField(help_text=_("检测周期（分钟）"))
            status_setter = serializers.ChoiceField(
                help_text=_("告警恢复目标状态"),
                default=AlertRecoveryStatusEnum.RECOVERY,
                choices=AlertRecoveryStatusEnum.get_choices(),
            )

        trigger_config = TriggerConfigSerializer()
        recovery_config = RecoveryConfigSerializer()

    class NoDataConfigSerializer(serializers.Serializer):
        level = serializers.ChoiceField(choices=AlertLevelEnum.get_choices(), help_text=_("告警级别"))
        continuous = serializers.IntegerField(help_text=_("周期"))
        is_enabled = serializers.BooleanField(help_text=_("无数据开关"), default=False)
        agg_dimension = serializers.ListSerializer(help_text=_("维度"), child=serializers.CharField(), allow_empty=True)

    class NotifyConfigSerializer(serializers.Serializer):
        interval_notify_mode = serializers.CharField(help_text=_("通知间隔类型"))
        notify_interval = serializers.IntegerField(help_text=_("通知间隔时间（秒）"))
        voice_notice = serializers.CharField(help_text=_("拨打语音方式"), required=False)

    class AggInfoSerializer(serializers.Serializer):
        metric_id = serializers.CharField(help_text=_("metric id"))
        agg_interval = serializers.IntegerField(help_text=_("周期"), required=False, allow_null=True)
        agg_method = serializers.CharField(help_text=_("汇聚方式"), required=False, allow_null=True)
        metric_field = serializers.CharField(help_text=_("指标名称"), required=False, allow_null=True)
        promql = serializers.CharField(help_text=_("sql语句"), required=False, allow_null=True)

    # 按对象条件时必填；按集群标签时由后端重建，允许不传
    targets = serializers.ListField(child=TargetSerializer(), required=False, allow_empty=True)
    # 按集群标签圈选监控目标。为空代表按对象条件，一次提交只允许一种配置方式
    tag_conditions = serializers.ListField(
        child=TagConditionSerializer(), help_text=_("集群标签条件"), required=False, allow_empty=True
    )
    test_rules = serializers.ListField(child=TestRuleSerializer(), allow_empty=False)
    detects_config = DetectsConfigSerializer()
    no_data_config = NoDataConfigSerializer()
    notify_config = NotifyConfigSerializer()
    agg_info = serializers.ListField(child=AggInfoSerializer(), allow_empty=False)
    notify_rules = serializers.ListField(
        child=serializers.ChoiceField(choices=NoticeSignalEnum.get_choices()), allow_empty=False
    )
    notify_groups = serializers.ListField(child=serializers.IntegerField(), allow_empty=True)
    name = serializers.CharField(help_text=_("策略名称"), required=False)
    get_data_time = serializers.DateTimeField(help_text=_("获取到数据的时间"), required=False)

    def validate(self, attrs):
        """校验监控目标的配置方式：按对象条件 与 按集群标签 互斥

        按集群标签时 targets 全部由后端重建：appid 取策略所属业务，域名按标签条件编译。
        前端传什么都会被覆盖（包括回显带回的旧域名、切换配置方式时残留的对象条件），
        """
        tag_conditions = attrs.get("tag_conditions") or []
        if len(tag_conditions) > 1:
            raise serializers.ValidationError(_("每条子策略最多只能配置一个标签键"))

        if tag_conditions:
            return attrs

        # 按对象条件时 targets 是唯一的配置来源，必须显式提供
        if not attrs.get("targets"):
            raise serializers.ValidationError(_("请选择监控目标"))
        return attrs

    class Meta:
        model = MonitorPolicy
        fields = [
            "name",
            "is_enabled",
            "policy_tag",
            "targets",
            "tag_conditions",
            "test_rules",
            "notify_rules",
            "notify_groups",
            "custom_conditions",
            "detects_config",
            "no_data_config",
            "notify_config",
            "agg_info",
            "get_data_time",
        ]


class BatchUpdateMonitorPolicyNotifySerializer(serializers.Serializer):
    class NoticeGroupInfoSerializer(serializers.Serializer):
        policy_id = serializers.IntegerField(help_text=_("策略ID"))
        groups = serializers.ListField(help_text=_("告警组ID列表"), child=serializers.IntegerField())

    notify_groups = serializers.ListSerializer(help_text=_("告警组ID列表"), child=NoticeGroupInfoSerializer())
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"), min_value=1)
    voice_notice = serializers.CharField(help_text=_("语音拨打类型"), required=False)

    def validate(self, attrs):
        """补充校验: 仅允许操作平台策略(会克隆到当前业务)或当前业务下的策略, 避免跨业务修改告警组"""
        bk_biz_id = attrs["bk_biz_id"]
        policy_ids = [info["policy_id"] for info in attrs["notify_groups"]]
        policy_map = MonitorPolicy.objects.in_bulk(id_list=policy_ids)

        illegal_policy_ids = [
            policy_id
            for policy_id in policy_ids
            if policy_id not in policy_map
            or (
                policy_map[policy_id].target_level != TargetLevel.PLATFORM.value
                and policy_map[policy_id].bk_biz_id != bk_biz_id
            )
        ]
        if illegal_policy_ids:
            raise serializers.ValidationError(
                _("以下策略不存在或不属于当前业务，无法修改告警组：{}").format(", ".join(map(str, illegal_policy_ids)))
            )

        return attrs


class MonitorPolicyCloneSerializer(MonitorPolicyUpdateSerializer):
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"), min_value=1)
    custom_conditions = serializers.ListSerializer(child=serializers.JSONField(), allow_empty=True)

    def validate(self, attrs):
        """补充校验
        1. 非平台级告警必须指定目标业务
        2. 监控目标的配置方式校验
        """
        attrs = super().validate(attrs)

        # 按集群标签时业务维度由后端按 bk_biz_id 重建，不要求前端传 appid
        if attrs.get("tag_conditions"):
            return attrs

        bk_biz_id = str(attrs["bk_biz_id"])
        target_app = list(
            filter(
                lambda x: x["level"] == TargetLevel.APP.value and x["rule"]["value"] == [bk_biz_id],
                attrs["targets"],
            )
        )

        if not target_app:
            raise serializers.ValidationError(_("请确认告警目标包含当前业务"))

        return attrs

    class Meta:
        model = MonitorPolicy
        fields = [
            "name",
            "is_enabled",
            "policy_tag",
            "bk_biz_id",
            "parent_id",
            "targets",
            "tag_conditions",
            "test_rules",
            "notify_rules",
            "notify_groups",
            "custom_conditions",
            "detects_config",
            "no_data_config",
            "notify_config",
            "agg_info",
            "get_data_time",
        ]


class MonitorPolicyEmptySerializer(serializers.Serializer):
    pass


class MonitorPolicyResetSerializer(serializers.Serializer):
    policy_id = serializers.IntegerField(help_text=_("策略ID"))

    def validate(self, attrs):
        policy = MonitorPolicy.objects.filter(id=attrs["policy_id"], target_level=TargetLevel.PLATFORM.value).first()
        if not policy:
            raise serializers.ValidationError(_("此策略id非平台策略，不可重置"))
        return attrs


class GetPolicyThreshold(serializers.Serializer):
    db_type = serializers.ChoiceField(help_text=_("数据库类型"), choices=DBType.get_choices())
    policy_code = serializers.ChoiceField(help_text=_("策略代码"), choices=PolicyGlobalCode.get_choices())
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"))
    cluster_id = serializers.CharField(help_text=_("集群ID"))
    consumergroup = serializers.CharField(help_text=_("消费组"), required=False)
    topic = serializers.CharField(help_text=_("topic"), required=False)
    alert_level = serializers.IntegerField(help_text=_("告警级别"), required=False)


class ListClusterSerializer(serializers.Serializer):
    dbtype = serializers.ChoiceField(help_text=_("数据库类型"), choices=DBType.get_choices(), required=False)
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"))


class ListModuleSerializer(ListClusterSerializer):
    pass


class AlarmStrategySerializer(serializers.Serializer):
    monitor_policy_id = serializers.IntegerField(help_text=_("监控策略id"), min_value=1)


class AlarmCallBackDataSerializer(serializers.Serializer):
    """
    告警回调数据
    """

    class CallBackMessageSerializer(serializers.Serializer):
        event = serializers.DictField(help_text=_("告警事件"))
        strategy = serializers.DictField(help_text=_("监控策略"))
        latest_anomaly_record = serializers.DictField(help_text=_("最新异常点信息"))
        labels = serializers.ListSerializer(help_text=_("标签"), child=serializers.CharField())

        class Meta:
            ref_name = "AlarmCallBackMessage"

    appointees = serializers.CharField(help_text=_("告警负责人"))
    callback_message = CallBackMessageSerializer(help_text=_("回调消息体"))

    class Meta:
        swagger_schema_fields = {"example": CALLBACK_REQUEST}

    def to_internal_value(self, data):
        data = super().to_internal_value(data)
        ticket_types = []

        # 取关联的的故障自愈处理单据
        for label in data["callback_message"].get("labels") or []:
            if label.upper().startswith("NEED_AUTOFIX"):
                ticket_type = label.split("/")[1]
                if ticket_type in TicketType.get_values():
                    ticket_types.append(ticket_type)

        # 未匹配到故障自愈处理单据
        if not ticket_types:
            raise AutofixException(_("未匹配到对应的故障自愈处理单据，请确认是否配置正确"))

        data.update({"ticket_types": ticket_types, "creator": "bkmonitor"})
        return data


class MySQLAlarmCallbackDataSerializer(serializers.Serializer):
    """
    告警回调数据（处理套餐），不含故障自愈的 NEED_AUTOFIX 校验逻辑
    """

    class AlertCallBackMessageSerializer(serializers.Serializer):
        event = serializers.DictField(help_text=_("告警事件"))
        strategy = serializers.DictField(help_text=_("监控策略"))
        latest_anomaly_record = serializers.DictField(help_text=_("最新异常点信息"))
        labels = serializers.ListSerializer(help_text=_("标签"), child=serializers.CharField(), required=False)

        class Meta:
            ref_name = "MySQLAlarmCallBackMessage"

    appointees = serializers.CharField(help_text=_("告警负责人"))
    callback_message = AlertCallBackMessageSerializer(help_text=_("回调消息体"))


class ListAlertSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"), required=False)
    self_manage = serializers.BooleanField(help_text=_("是否待我处理"), default=False)
    self_assist = serializers.BooleanField(help_text=_("是否待我协助"), default=False)
    db_types = serializers.ListSerializer(help_text=_("数据库类型"), child=serializers.CharField(), required=False)
    cluster_domain = serializers.CharField(help_text=_("告警集群"), required=False)
    instance = serializers.CharField(help_text=_("告警实例"), required=False)
    ip = serializers.CharField(help_text=_("告警IP"), required=False)
    alert_name = serializers.CharField(help_text=_("告警名称"), required=False)
    description = serializers.CharField(help_text=_("告警内容"), required=False)
    severity = serializers.ChoiceField(help_text=_("告警级别"), choices=AlertLevelEnum.get_choices(), required=False)
    stage = serializers.ChoiceField(help_text=_("处理阶段"), choices=AlertStageEnum.get_choices(), required=False)
    status = serializers.ChoiceField(help_text=_("状态"), choices=AlertStatusEnum.get_choices(), required=False)
    offset = serializers.IntegerField(help_text=_("分页偏移量"), default=0)
    limit = serializers.IntegerField(help_text=_("每页数量"), default=100)
    ordering = serializers.ListSerializer(help_text=_("排序字段"), child=serializers.CharField(), required=False)
    start_time = serializers.DateTimeField(help_text=_("开始时间"))
    end_time = serializers.DateTimeField(help_text=_("结束时间"))

    class Meta:
        swagger_schema_fields = {
            "example": {
                "bk_biz_id": 3,
                "self_manage": True,
                "self_assist": False,
                "offset": 0,
                "limit": 10,
                "stage": "is_handled",
                "status": "ABNORMAL",
                "start_time": None,
                "end_time": None,
            }
        }


class MetricListSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(help_text=_("业务id"))
    conditions = serializers.JSONField(help_text=_("查询条件"))


class CreateAlarmShieldSerializer(serializers.Serializer):
    category = serializers.CharField(help_text=_("屏蔽类型"))
    dimension_config = serializers.DictField(help_text=_("屏蔽维度配置"))
    shield_notice = serializers.BooleanField(help_text=_("告警屏蔽通知"), default=False)
    begin_time = serializers.CharField(help_text=_("开始时间"))
    end_time = serializers.CharField(help_text=_("结束时间"))
    description = serializers.CharField(help_text=_("屏蔽原因"))

    def to_internal_value(self, data):
        return data

    def validate(self, attrs):
        # 取维度中的 appid 维度作为业务，这里要求屏蔽策略的维度一定要且仅能包含单个业务
        appids, methods = extract_shield_infos(attrs.get("dimension_config"))
        if any(method not in (None, "", "eq") for method in methods):
            raise serializers.ValidationError(_("暂不支持业务维度使用非等于(eq)条件屏蔽告警"))
        if not appids:
            raise serializers.ValidationError(_("暂不支持屏蔽[不包含业务]维度的告警"))
        if len(appids) > 1:
            raise serializers.ValidationError(_("暂不支持同时屏蔽多个业务维度的告警"))
        attrs["bk_biz_id"] = appids[0]
        return attrs

    class Meta:
        swagger_schema_fields = {"example": mock_data.CREATE_ALARM_SHIELD_FOR_DIMENSION}


class UpdateAlarmShieldSerializer(serializers.Serializer):
    begin_time = serializers.CharField(help_text=_("开始时间"))
    end_time = serializers.CharField(help_text=_("结束时间"))
    description = serializers.CharField(help_text=_("屏蔽原因"))
    cycle_config = serializers.DictField(help_text=_("屏蔽周期"))
    level = serializers.ListField(required=False, label=_("策略的屏蔽等级"))
    shield_notice = serializers.BooleanField(help_text=_("是否有屏蔽通知"), default=False)

    class Meta:
        swagger_schema_fields = {"example": mock_data.UPDATE_ALARM_SHIELD}


class DisableAlarmShieldSerializer(serializers.Serializer):
    id = serializers.IntegerField(help_text=_("屏蔽 ID"))


class PatchDestroySerializer(serializers.Serializer):
    ids = serializers.ListSerializer(child=serializers.IntegerField(), help_text=_("策略id列表"))


class ListAlarmShieldSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"))
    is_active = serializers.BooleanField(help_text=_("是否生效"), default=True)
    time_range = serializers.CharField(help_text=_("时间范围"), required=False)
    category = serializers.CharField(help_text=_("屏蔽类型"), required=False)
    conditions = serializers.ListSerializer(help_text=_("查询条件"), child=serializers.DictField(), required=False)

    class Meta:
        swagger_schema_fields = {"example": mock_data.LIST_ALARM_SHIELD}


class UpdateDutyNoticeSerializer(serializers.Serializer):
    class DutyCrontabSerializer(serializers.Serializer):
        minute = serializers.CharField(help_text=_("分钟"))
        hour = serializers.CharField(help_text=_("小时"))
        day_of_week = serializers.CharField(help_text=_("每周几天(eg: 1,4,5 表示一周的周一，周四，周五)"), required=False)
        day_of_month = serializers.CharField(help_text=_("每月几天(eg: 1, 11, 13 表示每月的1号，11号，13号)"), required=False)

    db_type = serializers.ChoiceField(help_text=_("数据库类型"), choices=DBType.get_choices())
    cron = DutyCrontabSerializer(help_text=_("值班通知周期"))
    after = serializers.IntegerField(help_text=_("通知几天后的排班表"))
    enabled = serializers.BooleanField(help_text=_("是否启用"))
    channels = serializers.JSONField(help_text=_("通知渠道"))

    class Meta:
        swagger_schema_fields = {"example": mock_data.DUTY_NOTICE_RULE_DATA}


class SendDutyNoticeScheduleSerializer(serializers.Serializer):
    db_type = serializers.ChoiceField(help_text=_("数据库类型"), choices=DBType.get_choices())


class SaveMonitorSubscribeSerializer(serializers.Serializer):
    class SubscribeClusterInfo(serializers.Serializer):
        cluster_domain = serializers.CharField(help_text=_("集群域名"))
        cluster_type = serializers.ChoiceField(help_text=_("集群类型"), choices=ClusterType.get_choices())

    clusters = serializers.ListField(help_text=_("订阅集群"), child=SubscribeClusterInfo())
    alert_level = serializers.ListField(help_text=_("告警级别"), child=serializers.IntegerField())
    notice_ways = serializers.ListField(
        help_text=_("通知方式"), child=serializers.ChoiceField(choices=MsgType.get_choices())
    )

    def validate(self, attrs):
        cluster_types = {cluster["cluster_type"] for cluster in attrs["clusters"]}
        db_type = [ClusterType.cluster_type_to_db_type(cluster_type) for cluster_type in cluster_types]
        if len(set(db_type)) != 1:
            raise serializers.ValidationError(_("订阅集群组件类型不一致"))
        return attrs


class DeleteMonitorSubscribeSerializer(serializers.Serializer):
    ids = serializers.ListField(help_text=_("订阅ID列表"), child=serializers.IntegerField())

    def validate(self, attrs):
        return attrs


class ListMonitorSubscribeSerializer(serializers.Serializer):
    pass


class SyncCollectStrategySerializer(serializers.Serializer):
    """加载/同步采集策略参数"""

    db_type = serializers.ChoiceField(help_text=_("数据库类型，不传则同步全部类型"), choices=DBType.get_choices(), required=False)
    force = serializers.BooleanField(help_text=_("是否强制执行(采集对象有变更时使用)"), default=False, required=False)
    bk_biz_id = serializers.IntegerField(help_text=_("业务ID，不传则使用默认DBA业务"), required=False)


class ListCollectPluginSerializer(serializers.Serializer):
    """查询采集插件列表参数"""

    bk_biz_id = serializers.IntegerField(help_text=_("业务ID，不传则使用默认DBA业务"), required=False)


class ImportCollectPluginSerializer(serializers.Serializer):
    """导入采集插件参数"""

    bk_biz_id = serializers.IntegerField(help_text=_("业务ID，不传则使用默认DBA业务"), required=False)
    file = serializers.FileField(help_text=_("插件包文件(.tgz), 以 multipart 方式上传到监控平台"), required=True)
