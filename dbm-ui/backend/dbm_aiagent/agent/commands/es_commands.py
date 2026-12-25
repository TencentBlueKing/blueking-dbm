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
from aidev_agent.services.command_handler import CommandHandler
from django.utils.translation import gettext as _

from ..constants import DBMAgentCode
from .register import command

# ES 告警分析 skill 名称，托管在 AIDev 平台，ES_INSPECT agent 需绑定该 skill
ES_ALARM_ANALYZER_SKILL = "dbm-es-alarm-analyzer"
# 要求 ES 告警分析 agent 输出控制在该字符数以内，避免企微推送过长
ES_ALARM_OUTPUT_MAX_CHARS = 1800


@command
class CheckEsClusterCommand(CommandHandler):
    name = _("查询单据运行期间这批ES集群的是否存在风险性")
    command = "check_es_cluster_operating_status"
    agent_code = DBMAgentCode.ES_TASK_GUARDIAN

    def get_template(self) -> str:
        return """
        查询单据运行期间这批ES集群的是否存在风险性:
        业务ID：{{ bk_biz_id }}
        集群主域名列表：{{ cluster_domains }}
        查询起始时间点：{{ start_time }}
        查询截止时间点：{{ end_time }}
        """


@command
class EsAlarmAnalyzerCommand(CommandHandler):
    name = _("ES集群状态red告警分析")
    command = "es_alarm_analyzer"
    agent_code = DBMAgentCode.ES_INSPECT

    def get_template(self) -> str:
        # ES 集群状态 red 告警分析提示词仅此一份，告警回调通过 ask_agent_with_command 渲染后使用。
        # 含模板变量的行是普通字符串而非 f-string，故 {{xxx}} 原样保留，无需额外转义
        return (
            f"/{ES_ALARM_ANALYZER_SKILL} 使用告警分析 skill 来分析 ES 集群状态为 red 的原因"
            f"（如未分配的主分片、节点离线、磁盘水位、索引异常等），并给出处理建议，"
            f"返回输出控制在 {ES_ALARM_OUTPUT_MAX_CHARS} 字符以内。\n"
            "集群域名: {{cluster_domain}}\n"
            "告警内容:\n"
            "{{alarm_content}}"
        )
