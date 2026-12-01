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

from blue_krill.data_types.enum import EnumField, StrStructuredEnum


class DBHASwitchResult(StrStructuredEnum):
    """切换结果类型枚举"""

    INFO = EnumField("info", _("切换中？"))
    FAIL = EnumField("failed", _("切换失败"))
    SUCC = EnumField("success", _("切换成功"))


class AutofixItem(StrStructuredEnum):
    """切换控制"""

    AUTOFIX_ENABLE = EnumField("enable", _("自愈开关"))
    AUTOFIX_V2_ENABLE = EnumField("enable_v2", _("dbha-v2 自愈开关"))
    DBHA_ID = EnumField("last_id", _("监控到的id"))
    DBHA_V2_ID = EnumField("last_id_v2", _("监控到的dbha-v2 id"))
    CHAT_IDS = EnumField("chat_ids", _("群消息IDS"))
    REDIS_HELPERS = EnumField("redis_helpers", _("Redis自愈协助人列表"))
    IGNORE_APPS = EnumField("ignore_apps", _("忽略自愈的APP列表"))
    IGNORE_DOMAINS = EnumField("ignore_domains", _("忽略自愈的集群列表"))
    PROBE_DEPLOY_BIZS = EnumField("probe_deploy_bizs", _("探针部署业务白名单: ALL 表示所有业务, 否则为 bk_biz_id 的 json 数组"))


class SwitchSource(StrStructuredEnum):
    """切换事件来源，用于自愈落表/消息/单据备注上的来源标识"""

    DBHA_V1 = EnumField("dbha-v1", _("dbha-v1"))
    DBHA_V2 = EnumField("dbha-v2", _("dbha-v2"))
    OTHER = EnumField("other", _("其他来源"))


class SwitchStage(StrStructuredEnum):
    """切换完成度分类（watch 阶段按主机聚合后判定）"""

    COMPLETE = EnumField("complete", _("完整切换"))
    PARTIAL = EnumField("partial", _("部分切换"))
    FAILED = EnumField("failed", _("切换失败"))
    WAITING = EnumField("waiting", _("等待切换完成"))
    TIMEOUT = EnumField("timeout", _("等待超时"))


class AutofixStatus(StrStructuredEnum):
    """自愈状态"""

    AF_INIT = EnumField("initautofix", _("初始化"))
    AF_START = EnumField("start", _("开始自愈"))
    AF_TICKET = EnumField("initticket", _("创建单据"))
    AF_REUSE = EnumField("reuse_host", _("尝试复用"))
    AF_REUSE_SUCCESS = EnumField("reuse_succ", _("复用搞定"))
    AF_REUSE_FAILED = EnumField("reuse_fail", _("尝试失败"))
    AF_WFLOW = EnumField("watchflow", _("监控状态"))
    AF_IGNORE = EnumField("ignore", _("不理解类型"))
    AF_SUCC = EnumField("success", _("自愈成功"))
    AF_RUNNING = EnumField("running", _("拼命干活中"))
    AF_FAIL = EnumField("fail", _("自愈失败"))
    AF_UNKOWN = EnumField("unkown", _("未至之境"))


class MsgPriority(StrStructuredEnum):
    """自愈消息优先级"""

    L0 = EnumField("L0", _("紧急消息-发起自愈/自愈失败/忽略自愈等"))
    L1 = EnumField("L1", _("普通消息-自愈成功/一般状态通知等"))
