# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

ES 告警回调：集群状态 red 告警触发 AI 分析 red 原因，并将分析结果通过消息推送给ES DBA。

整体链路：蓝鲸监控回调 -> AlarmCallback.dispatch -> ESAlarm.callback
（按集群限频）-> celery 异步任务调用 agent -> 推送。
"""
import json
import logging
import re
import struct
import time
import zlib
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from celery import shared_task
from django.utils.translation import gettext as _

from backend import env
from backend.configuration.constants import DBType
from backend.configuration.models.dba import DBAdministrator
from backend.core.notify.handlers import NotifyAdapter
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.db_monitor.views.callbacks.base import AlarmCallback
from backend.dbm_aiagent.agent.commands.es_commands import ES_ALARM_OUTPUT_MAX_CHARS, EsAlarmAnalyzerCommand
from backend.dbm_aiagent.agent.constants import DBMAgentCode

logger = logging.getLogger("root")

LOG_TAG = "es_alarm_analyzer"

# agent 输出超过该长度或表格数超过 SUMMARY_MAX_TABLES 时需要摘要
# 长度阈值与提示词里要求的输出上限用同一个常量，避免正常长度的输出也被多调一次摘要 agent
SUMMARY_MAX_LENGTH = ES_ALARM_OUTPUT_MAX_CHARS
SUMMARY_MAX_TABLES = 1

SUMMARY_PROMPT = (
    "Please summarize the following analysis report concisely.\n"
    "Keep the key findings or conclusions or the root cause within 800 characters.\n"
    "The summary will be sent as a WeCom/Markdown notification, so it must be easy to read on mobile, "
    "and do not write one long paragraph, markdown bullet lines is preferred.\n"
    "Return strictly in the following JSON format wrapped by <output></output>:\n"
    "<output>\n"
    '{"share_url": "<if have one>", "summary": "<your summary>"}'
    "</output>\n\n"
    "Original content:\n"
)

CST_TZ = dt_timezone(timedelta(hours=8))
MARKDOWN_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$")
AGENT_OUTPUT_RE = re.compile(r"<output>\s*(.*?)\s*</output>", re.DOTALL)


def _utc_to_cst_tz(utc_time_str: str, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    """将 UTC 时间字符串转换为东八区（CST）时间字符串，带时区后缀"""
    utc_time = datetime.strptime(utc_time_str, fmt).replace(tzinfo=dt_timezone.utc)
    return utc_time.astimezone(CST_TZ).strftime(f"{fmt}%z")


def _parse_agent_output(text: str) -> dict:
    """从 agent 返回文本中提取 <output>...</output> 内的 JSON；未找到或解析失败返回空字典。"""
    match = AGENT_OUTPUT_RE.search(text)
    if not match:
        logger.warning("[%s] <output>...</output> tag not found in agent output", LOG_TAG)
        return {}

    json_str = match.group(1).strip()
    try:
        result = json.loads(json_str)
        return result if isinstance(result, dict) else {}
    except json.JSONDecodeError as e:
        logger.warning("[%s] Failed to parse agent output json: %s, raw: %s", LOG_TAG, e, json_str)
        return {}


def _extract_callback_key_info(callback_data: dict) -> dict:
    """提取告警上下文，在限频前校验并转换任务所用的时间字段。"""
    callback_message = callback_data["callback_message"]
    latest_anomaly_record = callback_message["latest_anomaly_record"]
    anomalies = latest_anomaly_record.get("origin_alarm", {}).get("anomaly", {})
    anomaly_info = {}
    if anomalies or latest_anomaly_record.get("create_time") is not None:
        anomaly_info["create_time"] = _utc_to_cst_tz(latest_anomaly_record.get("create_time"))
    for anomaly_detail in anomalies.values():
        anomaly_info["anomaly_message"] = anomaly_detail.get("anomaly_message", "")
        anomaly_info["anomaly_time"] = _utc_to_cst_tz(anomaly_detail.get("anomaly_time"))
        break

    event = callback_message["event"].copy()
    translations = event.get("dimension_translation")
    if isinstance(translations, dict) and "appid" in translations:
        event["dimension_translation"] = {k: v for k, v in translations.items() if k != "appid"}
    event.pop("agg_dimensions", None)
    event["begin_time"] = _utc_to_cst_tz(event.get("begin_time", ""))
    event["create_time"] = _utc_to_cst_tz(event.get("create_time", ""))

    return {
        "appointees": callback_data.get("appointees", []),
        "callback_message": {
            "current_value": callback_message.get("current_value", ""),
            "description": callback_message.get("description", ""),
            "type": callback_message.get("type", ""),
            "latest_anomaly_record": anomaly_info,
            "event": event,
            "strategy": callback_message.get("strategy", {}),
            "related_info": callback_message.get("related_info", {}),
        },
        "alert_info": {},
    }


def _build_alarm_base_info(callback_data: dict, cluster: Cluster) -> dict:
    """报告与通知的业务归属以集群元数据为准。"""
    callback_message = callback_data.get("callback_message", {})
    event = callback_message.get("event", {})
    appid = event.get("dimensions", {}).get("appid")
    if appid is not None and str(appid) != str(cluster.bk_biz_id):
        logger.warning(
            "[ESAlarm] %s: alarm appid=%s, cluster bk_biz_id=%s", cluster.immute_domain, appid, cluster.bk_biz_id
        )

    return {
        "bk_biz_id": cluster.bk_biz_id,
        "cluster_type": cluster.cluster_type,
        "cluster_domain": cluster.immute_domain,
        "strategy_name": callback_message.get("strategy", {}).get("name", ""),
        "level": event.get("level"),
        "alarm_time": callback_message["latest_anomaly_record"].get("create_time"),
    }


def _count_markdown_tables(text: str) -> int:
    """统计 markdown 正文中的表格数量（忽略 fenced code block），企微 markdown 不支持表格渲染。"""
    table_count = 0
    in_code_block = False
    prev_line = ""

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            in_code_block = not in_code_block
            prev_line = ""
            continue
        if in_code_block:
            continue
        if not stripped:
            prev_line = ""
            continue
        if "|" in prev_line and "|" in stripped and MARKDOWN_TABLE_SEPARATOR_RE.match(stripped):
            table_count += 1
            prev_line = ""
            continue
        prev_line = line

    return table_count


def _needs_summary(text: str, max_length: int = SUMMARY_MAX_LENGTH, max_tables: int = SUMMARY_MAX_TABLES) -> bool:
    """判断 agent 输出是否需要摘要：文本长度超限或 markdown 表格数量超限。"""
    if len(text) > max_length:
        return True
    return _count_markdown_tables(text) > max_tables


class ESAlarm(AlarmCallback):
    """ES 告警回调处理器"""

    SUPPORTED_CLUSTER_TYPES = {ClusterType.Es.value}

    @classmethod
    def callback(cls, callback_data: dict):
        cluster_domain = None
        try:
            message = callback_data["callback_message"]
            if not any(label.strip("/").upper() == "DBM_ES_CALLBACK" for label in message.get("labels", [])):
                return

            cluster_domain = message["event"].get("dimensions", {}).get("cluster_domain")
            if not cluster_domain:
                logger.warning("[ESAlarm] 告警事件中缺少 cluster_domain，跳过 AI 分析")
                return
            user_prompt = _extract_callback_key_info(callback_data)
        except (KeyError, TypeError, ValueError, OverflowError) as e:
            logger.warning("[ESAlarm] 集群 %s 告警字段缺失或时间格式无效，跳过 AI 分析: %s", cluster_domain, e)
            return
        if cls.check_rate_limit(cluster_domain, LOG_TAG, keyword="", ratelimit="1 / 2"):
            call_es_alarm_analyzer.delay(user_prompt, cluster_domain)


def _summarize(agent_output: str) -> tuple:
    """调用摘要 agent 对过长的输出做摘要，返回 (summary, share_url)。

    摘要 agent 要求以 <output>{"share_url": "", "summary": ""}</output> 格式返回；
    摘要失败或格式不符时降级：格式不符用摘要原文，调用失败用原始输出。
    """
    from backend.dbm_aiagent.agent.handlers import AgentHandler

    try:
        summary_result = AgentHandler.ask_agent_with_content(
            agent_code=DBMAgentCode.DBM_AGENT_SUMMARY,
            content=SUMMARY_PROMPT + agent_output,
        )
    except Exception as e:
        logger.exception("[%s] Failed to generate summary, using original: %s", LOG_TAG, e)
        return agent_output, ""

    if not isinstance(summary_result, str) or not summary_result.strip():
        logger.warning("[%s] Summary agent returned no text, using original output", LOG_TAG)
        return agent_output, ""

    result_json = _parse_agent_output(summary_result)
    summary = result_json.get("summary")
    if isinstance(summary, str) and summary.strip():
        logger.info("[%s] Summary generated successfully, length: %d", LOG_TAG, len(summary))
        share_url = result_json.get("share_url")
        return summary, share_url.strip() if isinstance(share_url, str) else ""

    logger.info("[%s] Summary output not in expected format, using raw summary result", LOG_TAG)
    return summary_result, ""


def _write_report(agent_output: str, summary: str, alarm_base_info: dict, cluster_domain: str) -> str:
    """将 agent 的完整输出写入 AI 分析报告，返回分享链接；写入失败返回空串。"""
    try:
        from backend.db_report.models.ai_analysis_report import AiAnalysisReport

        content_bytes = agent_output.encode("utf-8")
        compressed_content = struct.pack("<I", len(content_bytes)) + zlib.compress(content_bytes)
        report = AiAnalysisReport.objects.create(
            ai_agent=DBMAgentCode.ES_INSPECT,
            format="markdown",
            bk_biz_id=alarm_base_info.get("bk_biz_id", 0),
            cluster_domain=cluster_domain,
            title=_("「DBM」：ES 集群 {} 状态 red 告警 AI 分析报告").format(cluster_domain),
            summary=summary,
            content=compressed_content,
            creator="system",
        )
        share_url = f"{env.BK_SAAS_HOST}/ai-chat/share/{str(report.id)}/"
        logger.info("[%s] Wrote agent output to AiReport, share_url: %s", LOG_TAG, share_url)
        return share_url
    except Exception as e:
        logger.exception("[%s] Failed to write agent output to AiReport: %s", LOG_TAG, e)
        return ""


def _summarize_and_write_report(agent_output: str, alarm_base_info: dict, cluster_domain: str) -> tuple:
    """对过长的 agent 输出做摘要并写入报告，返回 (summary, share_url)。

    摘要 agent 若已返回 share_url 则直接使用，不重复写报告；否则将原文写入报告并生成 share_url。
    """
    summary, share_url = _summarize(agent_output)
    if share_url:
        logger.info("[%s] Got share_url from summary result, skip writing report: %s", LOG_TAG, share_url)
    else:
        share_url = _write_report(agent_output, summary, alarm_base_info, cluster_domain)
    return summary, share_url


@shared_task
def call_es_alarm_analyzer(user_prompt: dict, cluster_domain: str):
    """
    异步任务：ES 集群状态 red 告警触发 AI 分析 red 原因，并将结果通过消息推送给 ES DBA。
    当 agent 输出过长（超过 SUMMARY_MAX_LENGTH 字符或 >1 个表格）时，自动做摘要并写入报告。
    """
    if not env.ENABLE_DBM_AI:
        logger.info(_("[{}] ENABLE_DBM_AI 未开启，跳过 AI 分析").format(LOG_TAG))
        return

    cluster = Cluster.objects.filter(immute_domain=cluster_domain, cluster_type=ClusterType.Es.value).first()
    if cluster is None:
        logger.warning(_("[{}] 未找到 ES 集群: {}，跳过 AI 分析").format(LOG_TAG, cluster_domain))
        return

    try:
        from backend.dbm_aiagent.agent.handlers import AgentHandler

        alarm_base_info = _build_alarm_base_info(user_prompt, cluster)
        user_prompt["callback_message"]["event"]["dimensions"]["appid"] = cluster.bk_biz_id
        logger.info(_("[{}] 告警触发 AI 分析开始，集群: {}. user prompt: {}").format(LOG_TAG, cluster_domain, user_prompt))

        start_time = time.monotonic()
        # 提示词统一由 EsAlarmAnalyzerCommand 的模板提供，agent_code 也由该指令自身声明。
        # SDK 的 context_type="text" 只支持字符串值，dict 会导致模板变量渲染为空，故先序列化
        agent_output = AgentHandler.ask_agent_with_command(
            command=EsAlarmAnalyzerCommand.command,
            command_params={
                "cluster_domain": cluster_domain,
                "alarm_content": json.dumps(user_prompt, ensure_ascii=False),
            },
        )
        cost_ms = int((time.monotonic() - start_time) * 1000)
        logger.info(
            _("[{}] 集群 {} 策略 '{}' AI 分析耗时: {} ms").format(
                LOG_TAG, cluster_domain, alarm_base_info.get("strategy_name", ""), cost_ms
            )
        )

        if not agent_output:
            logger.info(_("[{}] 集群 {} AI 分析无结果，跳过通知").format(LOG_TAG, cluster_domain))
            return

        if _needs_summary(agent_output):
            logger.info(
                "[%s] Agent output too long (len=%d) for cluster %s, generating summary",
                LOG_TAG,
                len(agent_output),
                cluster_domain,
            )
            ai_result, share_url = _summarize_and_write_report(agent_output, alarm_base_info, cluster_domain)
        else:
            ai_result, share_url = agent_output, ""

        # 推送给 ES 平台 DBA（业务 > 平台配置，均未配置时由 get_biz_db_type_admins 回退默认管理员）
        receivers = DBAdministrator.get_biz_db_type_admins(bk_biz_id=alarm_base_info["bk_biz_id"], db_type=DBType.Es)
        logger.info(_("[{}] 集群 {} AI 分析完成，开始推送通知").format(LOG_TAG, cluster_domain))
        NotifyAdapter.send_msg_for_ai_report(
            bk_biz_id=alarm_base_info["bk_biz_id"],
            base_info=alarm_base_info,
            title=_("「DBM」：ES 集群 {} 状态 red 告警 AI 分析结果").format(cluster_domain),
            ai_result=ai_result,
            share_url=share_url,
            receivers=receivers,
        )
    except Exception as e:
        logger.exception(_("[{}] 告警触发 AI 分析失败: {}").format(LOG_TAG, e))
