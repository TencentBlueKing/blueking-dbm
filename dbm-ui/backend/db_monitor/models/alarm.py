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
import copy
import datetime
import json
import logging
import os
from collections import defaultdict
from typing import Any, Dict, List

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from backend import env
from backend.bk_web.constants import LEN_MIDDLE, LEN_NORMAL, LEN_SHORT
from backend.bk_web.models import AuditedModel
from backend.components import BKMonitorV3Api
from backend.configuration.constants import PLAT_BIZ_ID, DBType, SystemSettingsEnum
from backend.configuration.models import SystemSettings
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import AppCache, AppMonitorTopo, DBModule
from backend.db_monitor.constants import (
    APP_PRIORITY,
    BK_MONITOR_DISPATCH_RULE_MIXIN,
    BK_MONITOR_SAVE_DISPATCH_GROUP_TEMPLATE,
    BK_MONITOR_SAVE_USER_GROUP_TEMPLATE,
    DEFAULT_ALERT_NOTICE,
    PLAT_PRIORITY,
    PRIORITY_KEY_PREFIX,
    TAG_DOMAIN_PLACEHOLDER,
    TARGET_LEVEL_TO_PRIORITY,
    TPLS_ALARM_DIR,
    AlertSourceEnum,
    DutyRuleCategory,
    PolicyGlobalCode,
    PolicyStatus,
    PolicyTag,
    TargetLevel,
    TargetPriority,
)
from backend.db_monitor.exceptions import (
    BkMonitorDeleteAlarmException,
    BkMonitorSaveAlarmException,
    BuiltInNotAllowDeleteException,
    DutyRuleSaveException,
)
from backend.db_monitor.tasks import delete_monitor_duty_rule, update_app_policy, update_db_notice_group
from backend.db_monitor.utils import (
    bkm_delete_alarm_strategy,
    bkm_save_alarm_strategy,
    get_dbm_alarm_callback_actions,
    render_promql_sql_new,
)
from backend.db_services.cmdb.biz import list_cc_obj_user
from backend.exceptions import ApiError
from backend.utils.md5 import count_md5
from backend.utils.time import get_days_range, str2datetime

__all__ = ["NoticeGroup", "AlertRule", "RuleTemplate", "DispatchGroup", "MonitorPolicy", "DutyRule"]

logger = logging.getLogger("root")


class NoticeGroup(AuditedModel):
    """告警通知组：一期粒度仅支持到业务级，可开关是否同步DBA人员数据"""

    bk_biz_id = models.IntegerField(help_text=_("业务ID, 0代表全业务"), default=PLAT_BIZ_ID)
    name = models.CharField(_("告警通知组名称"), max_length=LEN_MIDDLE, default="")
    monitor_group_id = models.BigIntegerField(help_text=_("监控通知组ID"), default=0)
    monitor_duty_rule_id = models.IntegerField(verbose_name=_("监控轮值规则 ID"), default=0)
    db_type = models.CharField(_("数据库类型"), choices=DBType.get_choices(), max_length=LEN_SHORT, default="")
    receivers = models.JSONField(_("告警接收人员/组列表"), default=dict)
    details = models.JSONField(verbose_name=_("通知方式详情"), default=dict)
    is_built_in = models.BooleanField(verbose_name=_("是否内置"), default=False)
    sync_at = models.DateTimeField(_("最近一次的同步时间"), null=True)
    dba_sync = models.BooleanField(help_text=_("自动同步DBA人员配置"), default=True)

    class Meta:
        verbose_name_plural = verbose_name = _("告警通知组(NoticeGroup)")
        unique_together = ("bk_biz_id", "name")

    @classmethod
    def get_monitor_groups(cls, db_type=None, group_ids=None, **kwargs):
        """查询监控告警组id"""
        qs = cls.objects.all()

        if db_type:
            qs = qs.filter(db_type=db_type)

        if group_ids is not None:
            qs = qs.filter(id__in=group_ids)

        # is_built_in/bk_biz_id等
        if kwargs:
            qs = qs.filter(**kwargs)

        # 根据 group_ids 排序 返回 monitor_group_id 列表
        id_monitor_group_id_map = {
            item["id"]: item["monitor_group_id"] for item in qs.values("id", "monitor_group_id")
        }
        return [id_monitor_group_id_map[group_id] for group_id in group_ids]

    @classmethod
    def get_groups(cls, bk_biz_id, id_name="monitor_group_id") -> dict:
        """业务内置"""
        return dict(cls.objects.filter(bk_biz_id=bk_biz_id, is_built_in=True).values_list("db_type", id_name))

    def transfer_receivers(self):
        """转换接收人，主要是把 cc 角色用户打散为具体用户"""
        receivers = []
        obj_id_members = None
        for receiver in self.receivers:
            # 针对 cc 角色，需要转成真实业务的人员
            if receiver.get("type") == "group":
                if obj_id_members is None:
                    biz_obj_user = list_cc_obj_user(self.bk_biz_id)
                    obj_id_members = {obj_user["id"]: obj_user["members"] for obj_user in biz_obj_user}
                members = obj_id_members.get(receiver["id"]) or []
                for member in members:
                    receivers.append({"id": member, "type": "user"})
            else:
                receivers.append(receiver)
        return receivers

    def save_monitor_group(self) -> int:
        # 深拷贝保存用户组的模板
        save_monitor_group_params = copy.deepcopy(BK_MONITOR_SAVE_USER_GROUP_TEMPLATE)
        # 更新差异字段
        bk_monitor_group_name = f"{self.name}_{self.bk_biz_id}"
        save_monitor_group_params.update(
            {
                "name": bk_monitor_group_name,
                "alert_notice": self.details.get("alert_notice") or DEFAULT_ALERT_NOTICE,
                "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
                "channels": self.details.get("channels") or BK_MONITOR_SAVE_USER_GROUP_TEMPLATE["channels"],
            }
        )
        if self.is_built_in:
            # 内置告警组
            # 创建/更新一条轮值规则
            rule_name = f"{self.name}_{self.bk_biz_id}"
            save_duty_rule_params = {
                "name": rule_name,
                "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
                "effective_time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "end_time": "",
                "labels": [self.db_type],
                "enabled": True,
                "category": DutyRuleCategory.REGULAR.value,
                "duty_arranges": [
                    {
                        "duty_time": [{"work_type": "daily", "work_time": ["00:00--23:59"]}],
                        "duty_users": [self.receivers],
                    }
                ],
            }
            if self.monitor_duty_rule_id:
                save_duty_rule_params["id"] = self.monitor_duty_rule_id
            else:
                rules = BKMonitorV3Api.search_duty_rules({"bk_biz_ids": [env.DBA_APP_BK_BIZ_ID], "name": rule_name})
                for rule in rules:
                    if rule["name"].lower() == rule_name.lower():
                        save_duty_rule_params["id"] = rule["id"]
                        self.monitor_duty_rule_id = rule["id"]

            resp = BKMonitorV3Api.save_duty_rule(save_duty_rule_params, use_admin=True, raw=True)
            if resp.get("result"):
                self.monitor_duty_rule_id = resp["data"]["id"]
                duty_rules = DutyRule.get_biz_db_duty_rules(self.bk_biz_id, self.db_type)
                monitor_duty_rule_ids = [rule.monitor_duty_rule_id for rule in duty_rules]
                # 内置告警开启轮值，并且轮值策略设置为不屏蔽，轮值策略 = 内置轮值 + 自定义轮值
                save_monitor_group_params["need_duty"] = True
                save_monitor_group_params["duty_notice"] = {"hit_first_duty": False}
                save_monitor_group_params["duty_rules"] = list(monitor_duty_rule_ids) + [self.monitor_duty_rule_id]
            else:
                if resp.get("code") == BKMonitorV3Api.ErrorCode.DUTY_RULE_NAME_ALREADY_EXISTS:
                    logger.warning(f"duty_rule_name_already_exists,resp:{resp}")
                else:
                    logger.error(f"request monitor api error: {ApiError}")
                save_monitor_group_params["duty_arranges"][0]["users"] = self.receivers

        else:
            receivers = self.transfer_receivers()
            save_monitor_group_params["duty_arranges"][0]["users"] = receivers

        if self.monitor_group_id:
            save_monitor_group_params["id"] = self.monitor_group_id

        # 调用监控接口写入

        resp = BKMonitorV3Api.save_user_group(
            save_monitor_group_params,
            use_admin=True,
            raw=True,
        )
        if resp.get("result"):
            self.sync_at = datetime.datetime.now(timezone.utc)
            return resp["data"]["id"]

        if resp.get("code") == BKMonitorV3Api.ErrorCode.MONITOR_GROUP_NAME_ALREADY_EXISTS:
            bk_monitor_groups = BKMonitorV3Api.search_user_groups(
                {"bk_biz_ids": [env.DBA_APP_BK_BIZ_ID], "name": bk_monitor_group_name}
            )
            for group in bk_monitor_groups:
                if group["name"].lower() == bk_monitor_group_name.lower():
                    save_monitor_group_params["id"] = group["id"]
            resp = BKMonitorV3Api.save_user_group(save_monitor_group_params)
            self.sync_at = datetime.datetime.now(timezone.utc)
            return resp["id"]

        else:
            raise ApiError(f"save_user_group({bk_monitor_group_name}) error, resp:{resp}")

    def save(self, *args, **kwargs):
        """
        保存告警组
        """
        self.monitor_group_id = self.save_monitor_group()
        if self.is_built_in:
            # 更新业务策略绑定的告警组
            update_app_policy.delay(self.bk_biz_id, self.id, self.db_type)
        super().save(*args, **kwargs)

    def delete(self, using=None, keep_parents=False):
        if self.is_built_in:
            raise BuiltInNotAllowDeleteException
        BKMonitorV3Api.delete_user_groups({"ids": [self.monitor_group_id], "bk_biz_ids": [env.DBA_APP_BK_BIZ_ID]})
        super().delete()


class DutyRule(AuditedModel):
    """
    轮值规则，仅为平台设置，启用后默认应用到所有内置告警组
    duty_arranges:
    交替轮值（category=handoff）
    [
        {
            "duty_number": 2,
            "duty_day": 1,
            "members": ["admin"],
            "work_type": "weekly",
            "work_days": [6, 7],
            "work_times": ["00:00--11:59", "12:00--23:59"]
        }
    ]
    常规轮值/自定义（category=regular）
    [
        {
            "date": "2023-10-01",
            "work_times": ["00:00--11:59", "12:00--23:59"],
            "members": ["admin"]
        },
        {
            "date": "2023-10-02",
            "work_times": ["08:00--18:00"],
            "members": ["admin"]
        },
        {
            "date": "2023-10-03",
            "work_times": ["00:00--11:59", "12:00--23:59"],
            "members": ["admin"]
        }
    ]
    """

    name = models.CharField(verbose_name=_("轮值规则名称"), max_length=LEN_MIDDLE)
    monitor_duty_rule_id = models.IntegerField(verbose_name=_("监控轮值规则 ID"), default=0)
    priority = models.PositiveIntegerField(verbose_name=_("优先级"))
    is_enabled = models.BooleanField(verbose_name=_("是否启用"), default=True)
    effective_time = models.DateTimeField(verbose_name=_("生效时间"))
    end_time = models.DateTimeField(verbose_name=_("截止时间"), blank=True, null=True)
    category = models.CharField(verbose_name=_("轮值类型"), choices=DutyRuleCategory.get_choices(), max_length=LEN_SHORT)
    db_type = models.CharField(_("数据库类型"), choices=DBType.get_choices(), max_length=LEN_SHORT)
    duty_arranges = models.JSONField(_("轮值人员设置"))
    biz_config = models.JSONField(_("业务设置(包含业务include/排除业务exclude)"), default=dict)

    def save(self, *args, **kwargs):
        """
        保存轮值
        """
        # 0. (前置校验)不允许同时存在包含业务和排除业务两个设置
        if self.biz_config.get("include") and self.biz_config.get("exclude"):
            raise DutyRuleSaveException(_("不允许通知存在包含业务和排除业务配置"))
        # 1. 新建监控轮值
        params = {
            "name": f"{self.db_type}_{self.name}",
            "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
            "effective_time": self.effective_time
            if isinstance(self.effective_time, str)
            else self.effective_time.strftime("%Y-%m-%d %H:%M:%S"),
            "end_time": self.end_time.strftime("%Y-%m-%d %H:%M:%S") if self.end_time else "",
            "labels": [self.db_type],
            "enabled": self.is_enabled,
            "category": self.category,
        }
        if self.category == DutyRuleCategory.REGULAR.value:
            params["duty_arranges"] = [
                {
                    "duty_time": [
                        {
                            "work_type": "monthly",
                            "work_days": [int(arrange["date"].split("-")[-1])],
                            "work_time": arrange["work_times"],
                        }
                    ],
                    "duty_users": [[{"id": member, "type": "user"} for member in arrange["members"]]],
                }
                for arrange in self.duty_arranges
            ]
        else:
            try:
                group_number = self.duty_arranges[0]["duty_number"]
            except (IndexError, ValueError):
                group_number = 1
            params.update(
                **{
                    "duty_arranges": [
                        {
                            "duty_time": [
                                {
                                    "work_type": arrange["work_type"],
                                    "work_days": arrange["work_days"],
                                    "work_time": arrange["work_times"],
                                    "period_settings": {
                                        "window_unit": "day",
                                        "duration": self.duty_arranges[0]["duty_day"],
                                    },
                                }
                            ],
                            "duty_users": [[{"id": member, "type": "user"} for member in arrange["members"]]],
                            "group_type": "auto",
                            "group_number": group_number,
                        }
                        for arrange in self.duty_arranges
                    ],
                }
            )
        #  2. 判断是否存量的轮值规则，如果是，则走更新流程
        is_old_rule = bool(self.monitor_duty_rule_id)
        if bool(self.monitor_duty_rule_id):
            params["id"] = self.monitor_duty_rule_id
        resp = BKMonitorV3Api.save_duty_rule(params)
        self.monitor_duty_rule_id = resp["id"]
        # 3. 判断是否需要变更用户组
        # 3.1 非老规则（即新建的规则）
        need_update_user_group = not is_old_rule
        # 3.2 调整了优先级的规则，或者调整了业务配置
        if self.pk:
            old_rule = DutyRule.objects.get(pk=self.pk)
            if old_rule.priority != self.priority or old_rule.biz_config != self.biz_config:
                need_update_user_group = True
        # 4. 保存本地轮值规则
        super().save(*args, **kwargs)
        # 5. 变更告警组-异步执行
        if need_update_user_group:
            update_db_notice_group.delay(self.db_type)

    def delete(self, using=None, keep_parents=False):
        """删除轮值"""
        super().delete()
        delete_monitor_duty_rule.delay(self.db_type, self.monitor_duty_rule_id)

    def person_schedule(self) -> List:
        """获取人员排班"""
        arranges = self.duty_arranges

        # 固定轮值，则直接返回duty_arranges，即是排班规则
        if self.category == DutyRuleCategory.REGULAR.value:
            return arranges

        duty_number, members = arranges[0]["duty_number"], arranges[0]["members"]
        work_days, duty_day = arranges[0]["work_days"], arranges[0]["duty_day"]
        # 将轮值人员破环成链，便于索引计算
        persons = members + members[:-1]

        # 交替轮值，需要根据轮值时间和轮值人员计算
        duty_arranges = []
        for index, dt in enumerate(get_days_range(self.effective_time, self.end_time, weekdays=work_days)):
            st = ((index // duty_day) * duty_number) % len(members)
            on_duty = persons[st : st + duty_number]
            duty_arranges.append({"date": dt, "work_times": arranges[0]["work_times"], "members": on_duty})

        return duty_arranges

    def get_date_schedule(self, date: str, after: int) -> list:
        """获取指定日期后x天的排班"""
        duty_arranges = self.person_schedule()
        if not duty_arranges:
            return []

        start = str2datetime(date, aware_check=False).astimezone()
        end = start + datetime.timedelta(days=after)
        days_range = get_days_range(start, end)

        arrange_map = {arrange["date"]: arrange for arrange in duty_arranges}
        duty_arranges = [arrange_map[day] for day in days_range if day in arrange_map]
        return duty_arranges

    @classmethod
    def priority_distinct(cls) -> list:
        return list(cls.objects.values_list("priority", flat=True).distinct().order_by("-priority"))

    @classmethod
    def get_biz_db_duty_rules(cls, bk_biz_id: int, db_type: str):
        """获取指定业务DB组件的轮值策略"""
        duty_rules = DutyRule.objects.filter(db_type=db_type).exclude(monitor_duty_rule_id=0).order_by("-priority")
        active_biz_duty_rules: list = []

        for rule in duty_rules:
            # 如果业务不在包含名单，或者业务在排除名单，则本策略不属于该业务下
            if rule.biz_config:
                include, exclude = rule.biz_config.get("include"), rule.biz_config.get("exclude")
                if (include and bk_biz_id not in include) or (exclude and bk_biz_id in exclude):
                    continue
            # 添加该业务下的轮值策略
            active_biz_duty_rules.append(rule)

        return active_biz_duty_rules

    class Meta:
        verbose_name_plural = verbose_name = _("轮值规则(DutyRule)")


class RuleTemplate(AuditedModel):
    """告警策略模板：just for export"""

    bk_biz_id = models.IntegerField(help_text=_("业务ID, 0代表全业务"), default=PLAT_BIZ_ID)
    monitor_strategy_id = models.IntegerField(help_text=_("监控策略ID"), default=0)

    name = models.CharField(verbose_name=_("策略名称监控侧要求唯一"), max_length=LEN_MIDDLE, unique=True)
    db_type = models.CharField(
        _("DB类型"), choices=DBType.get_choices(), max_length=LEN_NORMAL, default=DBType.MySQL.value
    )

    details = models.JSONField(verbose_name=_("模板详情"), default=dict)
    is_enabled = models.BooleanField(_("是否启用"), default=True)

    class Meta:
        verbose_name = _("告警策略模板")


class AlertRule(AuditedModel):
    """TODO: 告警策略实例：deprecated"""

    bk_biz_id = models.IntegerField(help_text=_("业务ID, 0代表全业务"), default=PLAT_BIZ_ID)

    template_id = models.IntegerField(help_text=_("监控模板ID"), default=0)
    monitor_strategy_id = models.IntegerField(help_text=_("监控策略ID"), default=0)

    name = models.CharField(verbose_name=_("策略名称"), max_length=LEN_MIDDLE, default="")
    db_type = models.CharField(
        _("DB类型"), choices=DBType.get_choices(), max_length=LEN_NORMAL, default=DBType.MySQL.value
    )

    details = models.JSONField(verbose_name=_("实例详情"), default=dict)
    is_enabled = models.BooleanField(_("是否启用"), default=True)

    @classmethod
    def clear(cls, ids=None):
        """清理所有平台告警策略"""

        ids = list(cls.objects.all().values_list("monitor_policy_id", flat=True)) if not ids else ids.split(",")
        params = {"bk_biz_id": env.DBA_APP_BK_BIZ_ID, "ids": ids}
        response = BKMonitorV3Api.delete_alarm_strategy(params, use_admin=True, raw=True)
        if not response.get("result"):
            logger.error("bkm_delete_alarm_strategy failed: params: %s\n response: %s", params, response)
            raise BkMonitorDeleteAlarmException(message=response.get("message"))

        cls.objects.all().delete()

    class Meta:
        verbose_name = _("告警策略实例")


class DispatchGroup(AuditedModel):
    """分派策略组"""

    bk_biz_id = models.IntegerField(verbose_name=_("业务ID, 0代表全业务"), default=PLAT_BIZ_ID, unique=True)
    monitor_dispatch_id = models.IntegerField(verbose_name=_("蓝鲸监控分派策略组ID"), default=0)
    # name = models.CharField(verbose_name=_("策略名称，全局唯一"), max_length=LEN_MIDDLE)
    # priority = models.PositiveIntegerField(verbose_name=_("监控策略优先级，跟随targets调整"))
    details = models.JSONField(verbose_name=_("策略模板详情"), default=dict)
    rules = models.JSONField(verbose_name=_("规则列表"), default=list)
    # is_synced = models.BooleanField(verbose_name=_("是否已同步到监控"), default=False)
    sync_at = models.DateTimeField(_("最近一次的同步时间"), null=True)

    class Meta:
        verbose_name = _("分派策略组")

    @classmethod
    def save_dispatch_group(cls, params):
        return BKMonitorV3Api.save_rule_group(params)

    @classmethod
    def get_rules_by_dbtype(cls, db_type, bk_biz_id) -> List[Dict[str, Any]]:
        """根据db类型生成规则"""
        rules = []

        user_groups = [NoticeGroup.get_groups(bk_biz_id).get(db_type)]
        # 特殊策略需要独立分派
        dispatch_policies = MonitorPolicy.get_dispatch_policies()
        # 按 cluster_type 维度分派特殊策略，覆盖所有可映射到 cluster_type 的组件
        # （特殊策略的告警必须上报 cluster_type 维度，否则无法命中分派规则）
        cluster_types = ClusterType.db_type_to_cluster_types(db_type)
        if dispatch_policies and cluster_types:
            conditions = [
                {"field": "alert.strategy_id", "method": "eq", "value": dispatch_policies, "condition": "and"},
                {
                    "field": "cluster_type",
                    "method": "eq",
                    "value": cluster_types,
                    "condition": "and",
                },
            ]
            if bk_biz_id != PLAT_BIZ_ID:
                conditions.append({"field": "appid", "method": "eq", "value": [str(bk_biz_id)], "condition": "and"})
            elif bk_biz_id == PLAT_BIZ_ID:
                all_managed_biz = AppCache.objects.filter(status="managed").values_list("bk_biz_id", flat=True)
                conditions.append(
                    {
                        "field": "appid",
                        "method": "eq",
                        "value": [str(managed_biz) for managed_biz in all_managed_biz],
                        "condition": "and",
                    }
                )
            rules.append(
                {
                    "user_groups": user_groups,
                    "conditions": conditions,
                    **BK_MONITOR_DISPATCH_RULE_MIXIN,
                }
            )

        # 仅分派平台策略，排除掉需要特殊分派的策略
        policies = list(set(MonitorPolicy.get_policies(db_type)) - set(dispatch_policies))
        if policies:
            conditions = [{"field": "alert.strategy_id", "value": policies, "method": "eq", "condition": "and"}]

            # 业务级分派策略
            if bk_biz_id != PLAT_BIZ_ID:
                conditions.append({"field": "appid", "value": [str(bk_biz_id)], "method": "eq", "condition": "and"})
            elif bk_biz_id == PLAT_BIZ_ID:
                all_managed_biz = AppCache.objects.filter(status="managed").values_list("bk_biz_id", flat=True)
                conditions.append(
                    {
                        "field": "appid",
                        "method": "eq",
                        "value": [str(managed_biz) for managed_biz in all_managed_biz],
                        "condition": "and",
                    }
                )

            rules.append(
                {
                    "user_groups": user_groups,
                    "conditions": conditions,
                    **BK_MONITOR_DISPATCH_RULE_MIXIN,
                }
            )

        return rules

    @classmethod
    def get_rules(cls, bk_biz_id=PLAT_BIZ_ID):
        rules = []

        notify_groups = NoticeGroup.objects.filter(is_built_in=True, bk_biz_id=bk_biz_id)
        for db_type in notify_groups.values_list("db_type", flat=True):
            db_type_rules = cls.get_rules_by_dbtype(db_type, bk_biz_id)

            if not db_type_rules:
                continue

            rules.extend(db_type_rules)

        return rules

    def save(self, *args, **kwargs):
        """
        保存分派规则组
        """

        data = copy.deepcopy(BK_MONITOR_SAVE_DISPATCH_GROUP_TEMPLATE)
        data.update(
            {
                "name": _("DBM平台规则_勿动_{}").format(self.bk_biz_id),
                "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
                # 请求参数格式错误：(priority) 当前业务下已经存在优先级别为(100)的分派规则组
                # 优先级必能重复，故叠加业务id作为优先级调整
                "priority": PLAT_PRIORITY if self.bk_biz_id == PLAT_BIZ_ID else APP_PRIORITY + self.bk_biz_id,
                "rules": self.rules,
            }
        )

        if self.monitor_dispatch_id:
            data["id"] = self.monitor_dispatch_id
            data["assign_group_id"] = self.monitor_dispatch_id

            # 复用旧的rule_id
            for index, rule_id in enumerate(self.details.get("rules", [])[: len(self.rules)]):
                data["rules"][index]["id"] = rule_id

        # 调用监控接口写入
        resp = self.save_dispatch_group(data)
        self.monitor_dispatch_id = resp.get("assign_group_id", 0)

        self.details = resp
        self.sync_at = datetime.datetime.now(timezone.utc)

        super().save(*args, **kwargs)


class MonitorPolicy(AuditedModel):
    """监控策略"""

    KEEPED_FIELDS = [*AuditedModel.AUDITED_FIELDS, "id", "monitor_policy_id", "policy_status"]

    parent_id = models.IntegerField(verbose_name=_("父级策略ID，0代表父级"), default=0)
    # TODO: 设计上是保存最初版本的快照信息用于恢复策略，现在暂时没用到
    parent_details = models.JSONField(verbose_name=_("父级策略模板详情，可用于还原"), default=dict)

    name = models.CharField(verbose_name=_("策略名称，全局唯一"), max_length=LEN_MIDDLE, unique=True)
    bk_biz_id = models.IntegerField(verbose_name=_("业务ID, 0代表全业务"), default=PLAT_BIZ_ID)

    db_type = models.CharField(
        _("DB类型"), choices=DBType.get_choices(), max_length=LEN_NORMAL, default=DBType.MySQL.value
    )

    details = models.JSONField(verbose_name=_("当前策略详情，可用于patch"), default=dict)
    monitor_indicator = models.CharField(verbose_name=_("监控指标名"), max_length=LEN_MIDDLE, default="")

    # 拆解部分details中的字段到外层
    # TODO: MethodEnum: eq|neq|include|exclude|regex|nregex
    # item[*].query_configs[*].agg_condition[*]
    # {
    #     "agg_condition": [
    #         {
    #             "key": "appid",
    #             "dimension_name": "dbm_meta app id",
    #             "value": [
    #                 "2"
    #             ],
    #             "method": "eq",
    #             "condition": "and"
    #         },
    #         {
    #             "key": "db_module",
    #             "dimension_name": "dbm_meta db module",
    #             "value": [
    #                 "zookeeper"
    #             ],
    #             "method": "eq",
    #             "condition": "and"
    #         }
    #         {
    #             "key": "cluster_domain",
    #             "dimension_name": "dbm_meta cluster domain",
    #             "value": [
    #                 "spider.spidertest.db"
    #             ],
    #             "method": "eq",
    #             "condition": "and"
    #         },
    #     ]
    # }
    # [{"level": platform, "rule":{"key": "appid/db_module/cluster_domain", "method": "eq", "value": ["aa", "bb"]}}]
    targets = models.JSONField(verbose_name=_("监控目标"), default=list)
    # 按集群标签圈选监控目标（配置态）。空列表代表「按对象条件」
    # [{"key": "level", "values": ["core"], "match_type": "eq"}]
    # 生效态由 tag_conditions 编译成 targets 中的 cluster_domain，详见 db_monitor/tag_policy.py
    tag_conditions = models.JSONField(verbose_name=_("集群标签条件"), default=list)
    target_level = models.CharField(
        verbose_name=_("监控目标级别，跟随targets调整"),
        choices=TargetLevel.get_choices(),
        max_length=LEN_NORMAL,
        default=TargetLevel.APP.value,
    )
    target_priority = models.PositiveIntegerField(verbose_name=_("监控策略优先级，跟随targets调整"))
    target_keyword = models.TextField(verbose_name=_("监控目标检索冗余字段"), default="")
    priority_group_key = models.CharField(verbose_name=_("策略分组ID"), max_length=LEN_MIDDLE, default="")

    # [{"key": "abc", "method": "eq", "value": ["aa", "bb"], "condition": "and", "dimension_name": "abc"}]
    custom_conditions = models.JSONField(verbose_name=_("自定义过滤列表"), default=list)

    # Type 目前仅支持 Threshold
    # level: 1（致命）、2（预警）、3(提醒)
    # item[*].algorithms[*]:
    # {
    #    "id": 6212,
    #    "type": "Threshold",
    #    "level": 1,
    #    "config": [
    #      [
    #        {
    #          "method": "gte",
    #          "threshold": 90
    #        }
    #      ]
    #    ],
    #    "unit_prefix": "%"
    # }
    # [{"level": 1, "config": [[{"method": "gte", "threshold": 90}]], "unit_prefix": "%"}]
    test_rules = models.JSONField(verbose_name=_("检测规则"), default=list)
    # NoticeSignalEnum: notice.signal -> ["recovered", "abnormal", "closed", "ack", "no_data"]
    # item[*].no_data_config.is_enabled
    notify_rules = models.JSONField(verbose_name=_("通知规则"), default=list)
    # [1,2,3]
    notify_groups = models.JSONField(verbose_name=_("通知组"), default=list)
    # .notice.options.assign_mode = ["by_rule", "only_notice"]
    # assign_mode = models.JSONField(verbose_name=_("通知模式-分派|直接通知"), default=list)
    notify_config = models.JSONField(verbose_name=_("通知间隔"), default=dict)

    # 判断条件配置
    detects_config = models.JSONField(verbose_name=_("触发配置"), default=dict)
    # 判断条件的数据信息
    no_data_config = models.JSONField(verbose_name=_("数据信息"), default=dict)
    is_enabled = models.BooleanField(verbose_name=_("是否已启用"), default=True)

    # 当 is_synced=True时，才有效
    sync_at = models.DateTimeField(_("最近一次的同步时间"), null=True)
    event_count = models.IntegerField(verbose_name=_("告警事件数量，初始值设置为-1"), default=-1)

    # 意义不大
    policy_status = models.CharField(
        verbose_name=_("策略状态"),
        choices=PolicyStatus.get_choices(),
        max_length=LEN_NORMAL,
        default=PolicyStatus.VALID.value,
    )
    agg_info = models.JSONField(verbose_name=_("汇聚方式和周期配置"), default=list)

    monitor_policy_id = models.BigIntegerField(verbose_name=_("蓝鲸监控策略ID"), default=0)

    # 支持版本管理
    version = models.IntegerField(verbose_name=_("版本"), default=0)

    alert_source = models.CharField(
        verbose_name=_("告警数据来源"),
        max_length=LEN_SHORT,
        choices=AlertSourceEnum.get_choices(),
        default=AlertSourceEnum.TIME_SERIES,
    )
    policy_tag = models.CharField(
        verbose_name=_("策略类型"),
        choices=PolicyTag.get_choices(),
        max_length=LEN_NORMAL,
        default="",
    )
    policy_code = models.CharField(
        verbose_name=_("策略代号"),
        choices=PolicyGlobalCode.get_choices(),
        max_length=LEN_MIDDLE,
        default="",
    )

    class Meta:
        verbose_name = _("告警策略(MonitorPolicy)")

    def apply_tag_conditions(self):
        """把集群标签条件编译成 cluster_domain 监控目标

        仅在内存中改写 self.targets，随 save 落库。
        业务维度(appid)与域名(cluster_domain)都以标签条件为准重建，前端传的旧值会被覆盖。
        """
        # tag_policy 反过来依赖本模块的模型，放模块顶层会造成循环导入，只能此处导入
        from backend.db_monitor import tag_policy

        if not self.tag_conditions:
            return

        self.targets = tag_policy.build_tag_targets(self, tag_policy.resolve_policy_domains(self))

    def calc_from_targets(self):
        """根据目标计算优先级"""

        # 根据监控目标获取策略优先级
        target_levels = list(map(lambda x: x["level"], self.targets))

        if TargetLevel.CUSTOM.value in target_levels:
            target_level = TargetLevel.CUSTOM.value
        elif TargetLevel.CLUSTER.value in target_levels:
            target_level = TargetLevel.CLUSTER.value
        elif TargetLevel.MODULE.value in target_levels:
            target_level = TargetLevel.MODULE.value
        elif TargetLevel.APP.value in target_levels:
            target_level = TargetLevel.APP.value
        else:
            target_level = TargetLevel.PLATFORM.value

        self.target_level = target_level
        self.target_priority = (
            TargetPriority.CLUSTER_TAG.value
            if self.tag_conditions
            else TARGET_LEVEL_TO_PRIORITY.get(target_level).value
        )

        # 生成监控目标检索冗余字段
        db_module_map = DBModule.db_module_map()
        keywords = [
            db_module_map.get(int(value), value) if t["rule"]["key"] == TargetLevel.MODULE.value else value
            for t in self.targets
            for value in t["rule"]["value"]
            # 标签未命中任何集群时的占位域名仅用于下发监控，不作为检索关键词
            if value != TAG_DOMAIN_PLACEHOLDER
        ]
        # 按集群标签配置时，列表搜索需要能按标签键、标签值命中，摘要文本一并纳入检索
        if self.tag_conditions:
            from backend.db_monitor import tag_policy

            keywords.extend(tag_policy.build_summaries(self))
        self.target_keyword = ",".join(keywords)

        # self.local_save()

    @staticmethod
    def patch_bk_biz_id(details):
        """策略要跟随主机所属的cc业务，默认为dba业务"""
        details["bk_biz_id"] = env.DBA_APP_BK_BIZ_ID
        return details

    def patch_target_and_metric_id(self, details, db_type):
        """监控目标/自定义事件和指标需要渲染
        metric_id: {bk_biz_id}_bkmoinitor_event_{event_data_id}
        """

        bkm_dbm_report: dict = SystemSettings.get_setting_value(key=SystemSettingsEnum.BKM_DBM_REPORT.value)

        items = details["items"]
        # 监控返回的标签带//，因此转化一下
        labels = [label.strip("/") for label in details["labels"]]
        # 事件类告警，无需设置告警目标，否则要求上报的数据必须携带服务实例id（告警目标匹配依据）
        for item in items:
            # 更新监控目标为db_type对应的cmdb拓扑，其中标签 NO_MONITOR_TARGET 的策略，无需添加监控目标
            # 如果是克隆策略(业务自定义策略)，不主动更新监控目标(继承父类监控目标)
            objs = AppMonitorTopo.get_set_by_dbtype(db_type=db_type)
            if objs and "NO_MONITOR_TARGET" not in labels and not self.bk_biz_id:
                item["target"] = [
                    [
                        {
                            "field": "host_topo_node",
                            "method": "eq",
                            "value": [{"bk_inst_id": obj["bk_set_id"], "bk_obj_id": "set"} for obj in objs],
                        }
                    ]
                ]

            for query_config in item["query_configs"]:
                # data_type_label: time_series | event(自定义上报，需要填充data_id)
                # 自定义事件/指标类告警，需要渲染模板变量
                bkm_dbm_report_event = bkm_dbm_report["event"]
                bkm_dbm_report_metric = bkm_dbm_report["metric"]
                if "metric_id" in query_config:
                    try:
                        query_config["metric_id"] = query_config["metric_id"].format(
                            bk_biz_id=env.DBA_APP_BK_BIZ_ID,
                            event_data_id=bkm_dbm_report_event["data_id"],
                            metric_data_id=bkm_dbm_report_metric["data_id"],
                        )
                    except ValueError:
                        logger.exception(f"format metric_id error, {query_config['metric_id']}")
                if "result_table_id" in query_config:
                    query_config["result_table_id"] = query_config["result_table_id"].format(
                        bk_biz_id=env.DBA_APP_BK_BIZ_ID,
                        event_data_id=bkm_dbm_report_event["data_id"],
                        metric_data_id=bkm_dbm_report_metric["data_id"],
                    )

        return details

    def patch_priority_and_agg_conditions(self, details, skip_tag_compile=False):
        """将监控目标映射为所有查询的where条件

        skip_tag_compile=True 表示 targets 已按标签条件编译好（同步任务场景），跳过再次编译。
        """
        parent_policy = MonitorPolicy.objects.filter(id=self.parent_id).first()

        # 按集群标签配置时，先用标签条件编译出集群域名目标
        if not skip_tag_compile:
            self.apply_tag_conditions()
        self.calc_from_targets()

        # patch priority
        # 按集群标签圈选目标的子策略固定使用较低优先级(80)，保证同一集群同时命中
        # 「按对象条件」与「按集群标签」时，监控侧优先使用按对象条件的子策略
        details["priority"] = TargetPriority.CLUSTER_TAG.value if self.tag_conditions else self.target_priority
        # 平台策略首次生成分组key，所有子策略继承同一个key
        # 先有平台策略才有子策略， 平台策略的details存了priority_group_key，子策略克隆的时候一定带有priority_group_key
        if not self.parent_id and not self.priority_group_key:
            self.priority_group_key = f"{PRIORITY_KEY_PREFIX}_{count_md5(self.name)}"
            details["priority_group_key"] = self.priority_group_key

        # patch agg conditions
        agg_conditions = []
        for target in self.targets:
            if target["level"] == TargetLevel.PLATFORM.value:
                continue

            target_rule = target["rule"]
            agg_conditions.append(
                {
                    "key": target_rule["key"],
                    "dimension_name": TargetLevel.get_choice_label(target_rule["key"]),
                    "value": target_rule["value"],
                    "method": target_rule["method"],
                    "condition": "and",
                }
            )

        # dbm 仅允许修改子策略的阈值，因此有修改时，需要先同步父亲的，再进行后续的 patch
        if self.parent_id != 0:
            details["items"] = copy.deepcopy(parent_policy.details["items"])

        for item in details["items"]:
            for query_config in item["query_configs"]:
                if "agg_condition" in query_config:
                    # remove same type conditions
                    exclude_keys = list(map(lambda x: x["key"], self.custom_conditions)) + TargetLevel.get_values()
                    query_config_agg_condition = list(
                        filter(lambda cond: cond["key"] not in exclude_keys, query_config["agg_condition"])
                    )
                    query_config_agg_condition.extend(agg_conditions)

                    # overwrite agg_condition
                    query_config["agg_condition"] = query_config_agg_condition
                else:
                    key_values = []
                    for target in self.targets:
                        if target["level"] == TargetLevel.PLATFORM.value:
                            continue

                        target_rule = target["rule"]
                        key_values.append(target_rule)
                        # key, values = target_rule["key"], target_rule["value"]
                        # key_values[key] = values

                    query_config["promql"] = render_promql_sql_new(query_config["promql"], key_values)
                    logger.info("query_config.promql: %s", query_config["promql"])

        return details

    def patch_algorithms(self, details):
        """检测条件"""

        for rule in self.test_rules:
            rule["type"] = "Threshold"
            rule.pop("id", None)

        for item in details["items"]:
            item["algorithms"] = self.test_rules

        return details

    def patch_detects(self, details):

        for detect in details["detects"]:
            detect["trigger_config"] = self.detects_config.get("trigger_config")
            detect["recovery_config"] = self.detects_config.get("recovery_config")

        return details

    def patch_no_data_config(self, details):

        for item in details["items"]:
            item["no_data_config"] = self.no_data_config

        return details

    def patch_agg_info(self, details):
        agg_info = self.agg_info
        id_agg_info_map = {info["metric_id"]: info for info in agg_info}
        promql_map = {}
        if not id_agg_info_map:
            return details
        for item in details["items"]:
            for query_config in item["query_configs"]:

                metric_id = query_config["metric_id"]
                if "agg_condition" in query_config:
                    # 非promsql的才有汇聚方式
                    query_config["agg_method"] = id_agg_info_map.get(metric_id, {}).get("agg_method")
                query_config["agg_interval"] = id_agg_info_map.get(metric_id, {}).get("agg_interval")
                if query_config.get("promql"):
                    promql_map[metric_id] = query_config.get("promql")
        if promql_map:
            for info in agg_info:
                info["promql"] = promql_map[info["metric_id"]]
            self.agg_info = agg_info

        return details

    def patch_notice(self, details):
        """通知规则和通知对象"""
        # notify_rules -> notice.signal
        details["notice"]["signal"] = self.notify_rules

        # 克隆出来的策略，固定通知模式为：直接通知
        if self.parent_id:
            details["notice"]["options"]["assign_mode"] = ["only_notice"]

        # notice_groups -> notice.user_groups
        # 如果没传告警组默认获取当前业务的内置告警组，当前业务没有则获取平台业务的
        if self.parent_id and not self.notify_groups:
            expected_groups = NoticeGroup.get_groups(bk_biz_id=self.bk_biz_id)
            if not expected_groups.get(self.db_type):
                expected_groups = NoticeGroup.get_groups(bk_biz_id=PLAT_BIZ_ID)
            monitor_group_id = expected_groups.get(self.db_type)
            details["notice"]["user_groups"] = [monitor_group_id]
        else:
            details["notice"]["user_groups"] = NoticeGroup.get_monitor_groups(group_ids=self.notify_groups)

        # notify_config -> notice.config.interval_notify_mode  notice.config. notify_interval
        # increasing or standard
        details["notice"]["config"]["interval_notify_mode"] = self.notify_config.get("interval_notify_mode")
        details["notice"]["config"]["notify_interval"] = self.notify_config.get("notify_interval")
        details["notice"]["config"]["voice_notice"] = self.notify_config.get("voice_notice")

        return details

    def cover_agg_info(self, items):
        if not items:
            return self.agg_info

        agg_info = []
        for query_config in items[0]["query_configs"]:
            agg_info.append(
                {
                    "metric_id": query_config["metric_id"],
                    "agg_interval": query_config.get("agg_interval"),
                    "agg_method": query_config.get("agg_method"),
                    "metric_field": query_config.get("metric_field"),
                    "promql": query_config.get("promql"),
                }
            )
        return agg_info

    def sync_inner_policy(self, sub_policy, agg_interval_map):
        """同步全局策略和业务父策略脱钩字段， 即真内置和假内置脱钩字段要保持统一"""
        sub_policy.test_rules = self.test_rules
        sub_policy.no_data_config = self.no_data_config
        sub_policy.detects_config = self.detects_config
        sub_policy.notify_rules = self.notify_rules
        sub_policy.notify_config = self.notify_config
        sub_policy.is_enabled = self.is_enabled
        sub_policy.details.update(is_enabled=self.is_enabled)
        old_agg_info = sub_policy.agg_info
        for info in old_agg_info:
            info["agg_interval"] = agg_interval_map[info["metric_id"]]
        sub_policy.agg_info = old_agg_info
        return sub_policy

    def sync_policy_common_field(self, sub_policy):
        """同步全局策略和子策略的非脱钩字段，保持一致"""
        labels = list(set(self.details["labels"]))
        if self.details.get("actions"):
            callbacks = self.details["actions"]
        else:
            callback_actions = get_dbm_alarm_callback_actions()
            callbacks = self.get_callbacks(labels, callback_actions)
        sub_policy.priority_group_key = self.priority_group_key
        sub_policy.policy_code = self.policy_code
        sub_policy.details.update(labels=labels, actions=callbacks, priority_group_key=self.priority_group_key)
        return sub_policy

    def sync_platform_policy(self):
        """同步平台策略的属性"""

        agg_interval_map = {info["metric_id"]: info["agg_interval"] for info in self.agg_info}
        for sub_policy in MonitorPolicy.objects.filter(parent_id=self.id):
            # 真内置和假内置需要同步的信息
            if sub_policy.policy_tag == PolicyTag.INNER and sub_policy.target_level == TargetLevel.APP:
                # 同步全局脱钩字段
                sub_policy = self.sync_inner_policy(sub_policy, agg_interval_map)
            # 同步全局非脱钩字段
            sub_policy = self.sync_policy_common_field(sub_policy)
            sub_policy.save()

    def local_save(self, *args, **kwargs):
        """仅保存到本地，不同步到监控"""
        super().save(*args, **kwargs)

    def patch_all(self, skip_tag_compile=False):
        # model.targets -> agg_condition
        details = self.patch_priority_and_agg_conditions(self.details, skip_tag_compile=skip_tag_compile)

        # model.test_rules -> algorithms
        details = self.patch_algorithms(details)

        # model.detects_config -> detects
        details = self.patch_detects(details)

        # model.no_data_config -> no_data_config
        details = self.patch_no_data_config(details)

        # model.notify_xxx -> notice
        details = self.patch_notice(details)

        #
        details = self.patch_agg_info(details)

        # other
        details = self.patch_bk_biz_id(details)
        details = self.patch_target_and_metric_id(details, self.db_type)

        return details

    def save(self, force_insert=False, force_update=False, using=None, update_fields=None, skip_tag_compile=False):
        """保存策略对象的同时，同步记录到监控

        skip_tag_compile=True 用于同步任务：调用方已按标签条件编译好 targets，
        保存时不再重复查库编译。
        """

        # step1. sync to model
        # 启停操作(["is_enabled"]) -> 跳过重复的patch
        details = (
            self.details
            if update_fields == ["is_enabled", "update_at", "details"]
            else self.patch_all(skip_tag_compile=skip_tag_compile)
        )

        # step2. sync to bkm
        res = bkm_save_alarm_strategy(details)

        # overwrite by bkm strategy details
        self.details = res
        self.monitor_policy_id = self.details["id"]
        self.sync_at = datetime.datetime.now(timezone.utc)

        # 重新覆盖agg_info, 自定义事件的metric_id会变化
        self.agg_info = self.cover_agg_info(self.details.get("items"))

        # 平台内置策略支持保存初始版本，用于恢复默认设置
        if self.pk is None and self.bk_biz_id == env.DBA_APP_BK_BIZ_ID:
            self.parent_details = self.details

        # step3. save to db
        super().save(force_insert, force_update, using, update_fields)

        # 父策略有变更时，把子策略也刷新一遍
        # 以保证子策略的配置与父策略的分组、指标、维度、周期一致，
        if self.parent_id == 0:
            self.sync_platform_policy()

    def delete(self, using=None, keep_parents=False):
        """删除策略的同时，同步删除监控策略"""
        if self.monitor_policy_id:
            bkm_delete_alarm_strategy(self.monitor_policy_id)

        # 当业务策略恢复默认的时候， 更新一下父类的更新时间
        if self.parent_id and self.target_level == TargetLevel.APP:
            MonitorPolicy.objects.filter(id=self.parent_id).update(update_at=timezone.now())

        super().delete(using, keep_parents)

    def enable(self) -> bool:
        """启用：
        is_enabled:true -> save
        监控提供了批量启停的接口，若我们需要批量操作，这里可以切换接口为：
        推荐：update_partial_strategy_v3({
            "bk_biz_id":1,
            "ids":[23121],
            "edit_data":{
                "is_enabled":true,
                "notice_group_list":[4644]
            }
        })
        switch_alarm_strategy({"ids": [1], "is_enalbed": true/false})
        """
        self.is_enabled = True
        self.details.update(is_enabled=self.is_enabled)
        self.save(update_fields=["is_enabled", "update_at", "details"])

        return self.is_enabled

    def disable(self) -> bool:
        """禁用：is_enabled:false -> save"""
        self.is_enabled = False
        self.details.update(is_enabled=self.is_enabled)
        self.save(update_fields=["is_enabled", "update_at", "details"])

        return self.is_enabled

    @classmethod
    def clone(cls, params, username="system") -> dict:
        """克隆：patch -> create"""
        from backend.db_monitor import tag_policy

        get_data_time = params.pop("get_data_time", None)

        if params.get("tag_conditions"):
            tag_policy.validate_tag_conditions(
                bk_biz_id=params["bk_biz_id"],
                parent_id=params.get("parent_id") or 0,
                tag_conditions=params["tag_conditions"],
            )
        # params -> model
        policy = cls(**params)

        # transfer details from parent to self
        parent = cls.objects.get(id=policy.parent_id)
        if get_data_time:
            if parent.update_at.replace(microsecond=0) > get_data_time.replace(microsecond=0):
                raise ApiError(_("全局策略已变更，当前页面数据已过期，请刷新后重试"))

        policy.parent_details = copy.deepcopy(parent.details)
        policy.db_type = parent.db_type
        policy.priority_group_key = parent.priority_group_key
        policy.policy_code = parent.policy_code
        policy.monitor_indicator = parent.monitor_indicator

        policy.details = copy.deepcopy(parent.details)
        policy.details.pop("id", None)
        policy.details.update(name=policy.name, is_enabled=policy.is_enabled)

        policy.creator = policy.updater = username
        policy.id = None

        policy.save()

        # 重新获取policy
        policy.refresh_from_db()

        return {"local_id": policy.id, "bkm_id": policy.monitor_policy_id}

    def update(self, params, username="system") -> dict:
        """更新：patch -> update"""
        from backend.db_monitor import tag_policy

        update_fields = [
            "is_enabled",
            "policy_tag",
            "targets",
            "tag_conditions",
            "test_rules",
            "notify_rules",
            "notify_groups",
            "detects_config",
            "no_data_config",
            "notify_config",
            "agg_info",
        ]

        if params.get("tag_conditions"):
            tag_policy.validate_tag_conditions(
                bk_biz_id=self.bk_biz_id,
                parent_id=self.parent_id,
                tag_conditions=params["tag_conditions"],
                policy_id=self.id,
            )

        # param -> model
        for key in update_fields:
            if key in params:
                setattr(self, key, params[key])

        # 可选参数
        if "custom_conditions" in params:
            self.custom_conditions = params["custom_conditions"]

        if "name" in params:
            self.name = params["name"]
            self.details.update(name=params["name"])

        if "is_enabled" in params:
            self.is_enabled = params["is_enabled"]
            self.details.update(is_enabled=params["is_enabled"])

        if "get_data_time" in params:
            parent = MonitorPolicy.objects.get(id=self.parent_id)
            if parent.update_at.replace(microsecond=0) > params["get_data_time"].replace(microsecond=0):
                raise ApiError(_("全局策略已变更，当前页面数据已过期，请刷新后重试"))

        # update -> overwrite details
        self.creator = self.updater = username
        self.save()

        return {"local_id": self.id, "bkm_id": self.monitor_policy_id}

    def parse_details(self, details=None):
        """从模板反向提取部分参数"""

        details = details or self.details
        result = defaultdict()

        result["test_rules"] = [
            {
                "level": alg["level"],
                "config": alg["config"],
                "type": alg["type"],
                "unit_prefix": alg["unit_prefix"],
            }
            # 这里假设item长度恒为1
            for alg in details["items"][0]["algorithms"]
        ]

        query_configs = details["items"][0]["query_configs"]

        first_query_config = query_configs[0]
        target_conditions = (
            list(filter(lambda cond: cond["key"] in TargetLevel.get_values(), first_query_config["agg_condition"]))
            if "agg_condition" in first_query_config
            else []
        )

        result["targets"] = [
            {
                "level": condition["key"],
                "rule": {"key": condition["key"], "value": condition["value"], "method": condition["method"]},
            }
            for condition in target_conditions
        ]

        # 默认填充平台级目标
        if not result["targets"]:
            data_source_label = first_query_config.get("data_source_label")
            result["targets"].append(
                {
                    "level": TargetLevel.PLATFORM.value,
                    "rule": {
                        "key": TargetLevel.PLATFORM.value,
                        "method": "==" if data_source_label == "prometheus" else "eq",
                        "value": [],
                    },
                }
            )

        result["notify_rules"] = details["notice"]["signal"]
        result["notify_groups"] = list(
            NoticeGroup.objects.filter(monitor_group_id__in=details["notice"]["user_groups"])
            .values_list("id", flat=True)
            .distinct()
        )
        result["detects_config"] = {
            "trigger_config": details["detects"][0]["trigger_config"],
            "recovery_config": details["detects"][0]["recovery_config"],
        }

        result["no_data_config"] = details["items"][0]["no_data_config"]

        result["detects_config"] = {
            "trigger_config": details["detects"][0]["trigger_config"],
            "recovery_config": details["detects"][0]["recovery_config"],
        }

        result["no_data_config"] = details["items"][0]["no_data_config"]

        result["notify_config"] = {
            "interval_notify_mode": details["notice"]["config"]["interval_notify_mode"],
            "notify_interval": details["notice"]["config"]["notify_interval"],
            "voice_notice": details["notice"]["config"].get("voice_notice") or "parallel",
        }

        agg_info = []
        for query_config in details["items"][0]["query_configs"]:
            agg_info.append(
                {
                    "metric_id": query_config["metric_id"],
                    "agg_interval": query_config.get("agg_interval"),
                    "agg_method": query_config.get("agg_method"),
                    "metric_field": query_config.get("metric_field"),
                    "promql": query_config.get("promql"),
                }
            )
        result["agg_info"] = agg_info
        result["policy_tag"] = PolicyTag.INNER.value

        return result

    def reset(self) -> dict:
        """恢复默认：parent_details -> save"""

        # patch by parent details
        self.details = self.parent_details
        self.details["id"] = self.monitor_policy_id
        self.details["name"] = self.name

        # fetch targets/test_rules/notify_rules/notify_groups from parent details
        for attr, value in self.parse_details().items():
            setattr(self, attr, value)

        self.save()

        return {"local_id": self.id, "bkm_id": self.monitor_policy_id}

    @classmethod
    def get_policies(cls, db_type, bk_biz_id=PLAT_BIZ_ID):
        """获取监控策略id列表"""
        policy_ids = list(
            cls.objects.filter(db_type=db_type, bk_biz_id=bk_biz_id).values_list("monitor_policy_id", flat=True)
        )
        # MySQL 需额外补充
        if db_type == DBType.MySQL:
            policy_ids.extend(
                list(
                    cls.objects.filter(details__labels__contains=["/DBM_TBINLOGDUMPER/"]).values_list(
                        "monitor_policy_id", flat=True
                    )
                )
            )
        return policy_ids

    @classmethod
    def get_dispatch_policies(cls):
        """获取需独立分派的特殊策略"""
        return list(
            cls.objects.filter(details__labels__contains=["/DBM_NEED_DISPATCH/"]).values_list(
                "monitor_policy_id", flat=True
            )
        )

    @classmethod
    def get_callbacks(cls, labels, callback_actions):
        callbacks = []
        for label in labels:
            # 可以注册多个 callbacks
            for callback_name, callback in callback_actions.items():
                # label 与 label_starts 比较时忽略大小写
                label_starts = tuple(prefix.lower() for prefix in callback["label_starts"] or [])
                if (
                    label_starts
                    and label.lower().startswith(label_starts)
                    and callback.get("action_id", None) is not None
                ):
                    callbacks.append(
                        {
                            "config_id": callback["action_id"],
                            "signal": ["abnormal"],
                            "user_groups": [],
                            "options": {
                                "converge_config": {
                                    "is_enabled": False,
                                    "converge_func": "skip_when_success",
                                    "timedelta": 60,
                                    "count": 1,
                                }
                            },
                        }
                    )
        return callbacks

    @classmethod
    def sync_plat_monitor_policy(cls, callback_actions=None, db_type=None, force=False, specified_name=None):
        if not callback_actions:
            callback_actions = get_dbm_alarm_callback_actions()

        skip_dir = "v1"
        now = datetime.datetime.now(timezone.utc)
        logger.warning("[sync_plat_monitor_policy] sync bkm alarm policy start: %s", now)

        # 逐个json导入，本地+远程
        updated_policies = 0
        for root, dirs, files in os.walk(TPLS_ALARM_DIR):
            if skip_dir in dirs:
                dirs.remove(skip_dir)

            for alarm_tpl in files:
                with (open(os.path.join(root, alarm_tpl), "r", encoding="utf-8") as f):
                    try:
                        template_dict = json.loads(f.read())
                        # 监控API不支持传入额外的字段
                        template_dict.pop("export_at", "")
                        policy_name = template_dict["name"]
                    except json.decoder.JSONDecodeError:
                        logger.error("[sync_plat_monitor_policy] load template failed: %s", alarm_tpl)
                        continue

                    # 如指定db_type，只同步指定db_type的策略(跳过非指定db_type的策略)
                    if db_type is not None and template_dict.get("db_type") != db_type:
                        continue

                    if specified_name is not None and policy_name != specified_name:
                        continue

                    deleted = template_dict.pop("deleted", False)

                    if not template_dict.get("details"):
                        logger.error(("[sync_plat_monitor_policy] template %s has no details" % alarm_tpl))
                        continue

                    logger.info("[sync_plat_monitor_policy] start sync bkm alarm tpl: %s " % alarm_tpl)
                    template_dict["is_enabled"] = template_dict["details"]["is_enabled"]
                    # patch template
                    labels = list(set(template_dict["details"]["labels"]))
                    template_dict["details"]["labels"] = labels
                    template_dict["details"]["name"] = policy_name
                    template_dict["details"]["priority"] = TargetPriority.PLATFORM.value
                    # 平台策略仅开启基于分派通知
                    template_dict["details"]["notice"]["options"]["assign_mode"] = ["by_rule"]

                    template_dict["details"]["actions"] = cls.get_callbacks(labels, callback_actions)
                    policy = MonitorPolicy(**template_dict)

                policy_name = policy.name
                logger.info("[sync_plat_monitor_policy] start sync bkm alarm policy: %s " % policy_name)
                try:
                    synced_policy = MonitorPolicy.objects.get(bk_biz_id=policy.bk_biz_id, name=policy_name)

                    if deleted:
                        logger.info("[sync_plat_monitor_policy] delete old alarm: %s " % policy_name)
                        synced_policy.delete()
                        continue

                    if synced_policy.version >= policy.version and not force:
                        logger.info("[sync_plat_monitor_policy] skip same version alarm: %s " % policy_name)
                        continue

                    for keeped_field in MonitorPolicy.KEEPED_FIELDS:
                        setattr(policy, keeped_field, getattr(synced_policy, keeped_field))

                    policy.details["id"] = synced_policy.monitor_policy_id
                    logger.info("[sync_plat_monitor_policy] update bkm alarm policy: %s " % policy_name)
                except MonitorPolicy.DoesNotExist:
                    logger.info("[sync_plat_monitor_policy] create bkm alarm policy: %s " % policy_name)

                try:
                    # fetch targets/test_rules/notify_rules/notify_groups from parent details
                    for attr, value in policy.parse_details().items():
                        setattr(policy, attr, value)

                    policy.save()
                    updated_policies += 1
                    logger.error("[sync_plat_monitor_policy] save bkm alarm policy success: %s", policy_name)
                except BkMonitorSaveAlarmException as e:
                    logger.error("[sync_plat_monitor_policy] save bkm alarm policy failed: %s, %s ", policy_name, e)

        logger.warning(
            "[sync_plat_monitor_policy] finish sync bkm alarm policy end: %s, update_cnt: %s",
            datetime.datetime.now(timezone.utc) - now,
            updated_policies,
        )

    @staticmethod
    def bkm_search_event(
        bk_biz_ids: list,
        strategy_id: list,
        event_status: list = None,
        days=7,
        level=None,
        data_source=None,
        time_range=None,
        group_count=True,
    ):
        """事件搜索
        bk_biz_ids:[2] 必填

        id: 事件ID
        strategy_id: 事件关联的策略ID
        days: 查询最近几天内的时间，这个参数存在，time_range则失效
        time_range:"2020-02-26 00:00:00 -- 2020-02-28 23:59:59"
        conditions:
            level - 告警级别
                1 - 致命
                2 - 预警
                3 - 提醒
            event_status - 事件状态
                ABNORMAL - 未恢复
                CLOSED - 已关闭
                RECOVERED - 已恢复
            data_source: ["bk_monitor|time_series"]
                数据类型:
                time_series - 时序数据
                event - 事件
                log - 日志关键字
        返回格式:
         {
            "status": "ABNORMAL",
            "bk_biz_id": 2,
            "is_ack": false,
            "level": 1,
            "origin_alarm": {
              "data": {
                "record_id": "d751713988987e9331980363e24189ce.1574439900",
                "values": {
                  "count": 10,
                  "dtEventTimeStamp": 1574439900
                },
                "dimensions": {},
                "value": 10,
                "time": 1574439900
              },
              "trigger": {
                "level": "1",
                "anomaly_ids": [
                  "d751713988987e9331980363e24189ce.15744396",
                ]
              },
              "anomaly": {
                "1": {
                  "anomaly_message": "count >= 1.0, 当前值10.0",
                  "anomaly_time": "2019-11-22 16:31:06",
                  "anomaly_id": "d751713988987e9331980363e24189ce.1574439"
                }
              },
              "dimension_translation": {},
              "strategy_snapshot_key": "bk_bkmonitor.ee.cache.strategy.snapshot.88."
            },
            "target_key": "",
            "strategy_id": 88,
            "id": 1364253,
            "is_shielded": false,
            "event_id": "d751713988987e9331980363e24189ce.15744396",
            "create_time": "2019-11-22 16:31:07",
            "end_time": null,
            "begin_time": "2019-11-22 16:25:00",
            "origin_config": {},
            "p_event_id": ""
          }
        ]
        """

        # 默认搜索未恢复
        event_status = event_status or ["ABNORMAL"]
        condition_kwargs = {
            "strategy_id": strategy_id,
            "event_status": event_status,
            "level": level,
            "data_source": data_source,
        }

        # TODO: 单次查询上限5000条，若需要突破上限，需要循环查询
        params = {
            "bk_biz_ids": bk_biz_ids,
            "conditions": [
                {"key": cond_key, "value": cond_value}
                for cond_key, cond_value in condition_kwargs.items()
                if cond_value
            ],
            "days": days,
            "page": 1,
            "page_size": 5000,
        }

        # 精确范围查找
        if time_range:
            params["time_range"] = time_range
            params.pop("days")

        events = BKMonitorV3Api.search_event(params)

        # 需要根据app_id来拆分全局内置策略的告警数量
        if group_count:
            tmp = defaultdict(int)
            for event in events:
                app_id = event["origin_alarm"]["data"]["dimensions"].get("appid") or 0
                # 缺少业app_id维度的策略
                if not app_id:
                    logger.error("find bad appid event: %s", json.dumps(event))

                tmp[(event["strategy_id"], app_id)] += 1

            event_counts = defaultdict(dict)
            for (strategy_id, appid), event_count in tmp.items():
                event_counts[strategy_id][appid] = event_count
            return event_counts

        return events

    @staticmethod
    def flatten_parent_policy():
        """打平监控策略，所有的子策略都是指向平台策略"""

        def _get_root_policy(p):
            while p.parent_id:
                if p.parent_id not in policy_map:
                    print(f"{p.name} find parent id error: {p.parent_id}")
                    break
                p = policy_map[p.parent_id]
            return p.id

        policy_map = {p.id: p for p in MonitorPolicy.objects.all()}
        sub_policy_list = MonitorPolicy.objects.exclude(parent_id=0)
        for sub_policy in sub_policy_list:
            parent_id = _get_root_policy(sub_policy)
            if parent_id != sub_policy.parent_id:
                print(f"{sub_policy.name} update parent id: {parent_id}")
                sub_policy.parent_id = parent_id
                sub_policy.save()
