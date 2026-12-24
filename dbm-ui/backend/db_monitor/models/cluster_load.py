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
from django.db import models
from django.utils.translation import gettext_lazy as _

from backend.bk_web.constants import LEN_LONG, LEN_NORMAL, LEN_SHORT
from backend.bk_web.models import AuditedModel
from backend.configuration.constants import DBType
from backend.db_meta.enums import MachineType
from backend.db_monitor.constants import CLUSTER_LOAD_RULE_TAG_KEY


class ClusterLoadRule(AuditedModel):
    """集群负载判定规则

    按 DB 组件、集群类型、集群标签维度覆盖负载判定阈值。
    匹配优先级：
      1. 业务级规则 > 平台默认规则(bk_biz_id=0)
      2. 指定 cluster_type 规则 > 通用规则(cluster_type="")
      3. 指定 tag_value 规则 > 默认规则(tag_value="")
      4. 以上都相同时按 priority 降序，再按 id 升序稳定选取
    """

    bk_biz_id = models.IntegerField(help_text=_("业务ID, 0代表平台默认规则"), default=0)
    db_type = models.CharField(
        _("数据库类型"), choices=DBType.get_choices(), max_length=LEN_SHORT, default=DBType.Redis.value
    )
    cluster_type = models.CharField(
        _("集群类型"), max_length=LEN_NORMAL, default="", blank=True, help_text=_("为空表示该DB组件下的全部集群类型")
    )
    tag_key = models.CharField(
        _("标签键"), max_length=LEN_NORMAL, default=CLUSTER_LOAD_RULE_TAG_KEY, help_text=_("匹配的集群标签键")
    )
    tag_value = models.CharField(
        _("标签值"), max_length=LEN_LONG, default="", blank=True, help_text=_("为空表示未命中标签时使用的默认规则")
    )
    machine_type = models.CharField(_("机器类型"), choices=MachineType.get_choices(), max_length=LEN_NORMAL)
    metric = models.CharField(_("指标名"), max_length=LEN_SHORT, help_text=_("cpu/mem/connections/disk/io等"))
    max_value = models.FloatField(_("高负载阈值"))
    min_value = models.FloatField(_("低负载阈值"), null=True, blank=True, help_text=_("为空时回退默认低负载阈值"))
    priority = models.IntegerField(_("规则优先级"), default=0, help_text=_("值越大越优先"))
    is_enabled = models.BooleanField(_("是否启用"), default=True)

    class Meta:
        verbose_name = _("集群负载判定规则(ClusterLoadRule)")
        verbose_name_plural = _("集群负载判定规则(ClusterLoadRule)")
        ordering = ("-priority", "id")
        unique_together = (
            "bk_biz_id",
            "db_type",
            "cluster_type",
            "tag_key",
            "tag_value",
            "machine_type",
            "metric",
        )
        indexes = [
            models.Index(fields=["db_type", "cluster_type", "is_enabled"], name="db_monitor_cl_rule_query_idx"),
        ]

    @classmethod
    def init_default_rules(cls):
        """初始化默认的 P2 负载判定规则（幂等，仅创建缺失项）。

        若存量 SystemSettings(CLUSTER_LOAD_RULE) 已配置对应 (machine_type, metric) 的自定义阈值，
        默认规则继承该阈值落库，避免迁移后存量配置被代码默认值覆盖。
        """
        from backend.configuration.constants import SystemSettingsEnum
        from backend.configuration.models import SystemSettings
        from backend.db_monitor.constants import DEFAULT_CLUSTER_LOAD_RULES, build_default_cluster_load_rule_defaults

        legacy_cluster_load_rule = SystemSettings.get_setting_value(
            SystemSettingsEnum.CLUSTER_LOAD_RULE.value, default={}
        )
        existing_keys = set(
            cls.objects.filter(
                bk_biz_id=0,
                db_type__in={rule["db_type"] for rule in DEFAULT_CLUSTER_LOAD_RULES},
                cluster_type="",
                tag_key__in={rule["tag_key"] for rule in DEFAULT_CLUSTER_LOAD_RULES},
                tag_value__in={rule["tag_value"] for rule in DEFAULT_CLUSTER_LOAD_RULES},
            ).values_list("db_type", "cluster_type", "tag_key", "tag_value", "machine_type", "metric")
        )
        new_rules = []
        for rule in DEFAULT_CLUSTER_LOAD_RULES:
            rule_key = (
                rule["db_type"],
                "",
                rule["tag_key"],
                rule["tag_value"],
                rule["machine_type"],
                rule["metric"],
            )
            if rule_key in existing_keys:
                continue
            new_rules.append(
                cls(
                    bk_biz_id=0,
                    db_type=rule["db_type"],
                    cluster_type="",
                    tag_key=rule["tag_key"],
                    tag_value=rule["tag_value"],
                    machine_type=rule["machine_type"],
                    metric=rule["metric"],
                    **build_default_cluster_load_rule_defaults(rule, legacy_cluster_load_rule),
                )
            )
        if not new_rules:
            return 0
        cls.objects.bulk_create(new_rules, ignore_conflicts=True)
        return len(new_rules)
