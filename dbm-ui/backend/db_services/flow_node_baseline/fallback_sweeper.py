# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

FallbackAliasSweeper：llm_fallback 别名记录的离线修复重试器（方案 C）。

模块职责：
  - 扫出 alias 表中 match_source='llm_fallback' 且未人工锁定的记录
  - 逐条绕过缓存重新跑 LLM 归一化决策（NameNormalizer.renormalize_cleaned_name）
  - LLM 恢复 → 记录被改写为 llm_matched / llm_new_cluster，needs_review 清零
  - LLM 仍失败 → 保持 llm_fallback，留待下一轮 sweep（天然退避）

设计要点：
  - 只改 alias 表，**不碰 baseline**：修正后的 normalized_name 由下一次 rebuild
    自然读入并重算 baseline（rebuild 会整段 purge 旧桶），sweeper 无需感知 baseline
  - 与 rebuild 主链路解耦：rebuild 保持"全命中、快"，LLM 重试成本由本 sweeper 承担
  - 单条失败只告警，不中断整轮

上下游边界：
  - 上游：定时任务薄壳调用 FallbackAliasSweeper().sweep()
  - 下游：FlowNodeNameAlias（读写）、NameNormalizer（复用归一化决策）
"""
import logging
from dataclasses import dataclass, field
from typing import List, Optional

from backend.db_report.models import FlowNodeNameAlias, NameMatchSource
from backend.db_services.flow_node_baseline.name_normalizer import NameNormalizer

logger = logging.getLogger("root")


@dataclass
class SweepSummary:
    """一轮 sweep 的结果统计（观测用）。"""

    scanned: int = 0  #: 实际处理的 fallback 记录数
    resolved_merged: int = 0  #: 重试后并入已有类别（llm_matched）
    resolved_new_cluster: int = 0  #: 重试后判为独立新类别（llm_new_cluster）
    still_fallback: int = 0  #: LLM 仍失败，保持 fallback 待下轮
    failed: int = 0  #: 处理中抛异常（如候选超硬上限）
    failures: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        """转为可打印 dict；与 BaselineRunSummary 风格一致，failures 只留计数 + 前 20 条样本。"""
        return {
            "scanned": self.scanned,
            "resolved_merged": self.resolved_merged,
            "resolved_new_cluster": self.resolved_new_cluster,
            "still_fallback": self.still_fallback,
            "failed": self.failed,
            "failures": self.failures[:20],
        }


class FallbackAliasSweeper:
    """扫描并重试 llm_fallback 别名记录，使其在 LLM 恢复后自动归位。"""

    def __init__(self, normalizer: Optional[NameNormalizer] = None) -> None:
        self._normalizer: NameNormalizer = normalizer or NameNormalizer()

    def sweep(self, limit: Optional[int] = None, ticket_types: Optional[List[str]] = None) -> SweepSummary:
        """执行一轮修复重试。

        :param limit: 单轮最多处理多少条（控制 LLM 调用量与耗时）；None 表示不限
        :param ticket_types: 仅处理这些单据类型；None 表示全部
        :return: SweepSummary
        边界：
          - manual_locked=True 的记录永不处理（人工设定优先级最高）
          - 单条失败仅记 failed + 告警，不影响其它记录
        """
        summary = SweepSummary()

        # 先物化成列表：避免"边遍历游标边改写同表行"的问题；按最久未更新优先修复
        records = self._load_fallback_records(limit, ticket_types)

        for record in records:
            # 每条记录处理前都清一次缓存，而非只在整轮开始前清一次：
            # NameNormalizer._get_existing_categories 已排除 match_source=LLM_FALLBACK
            # 记录作为候选，是"幽灵类别"问题的根因修复；但本轮内若同 (tt, code) 下有
            # 多条 fallback 记录，前一条被成功合并/确认后，_local_categories_cache 仍是
            # 处理前的旧快照（_persist_alias 只做 append，不会反映"某条记录 match_source
            # 从 fallback 变为已确认"这一跃迁）。按条清缓存强制下一条重新查库，
            # 确保看到的候选集合始终是最新 DB 状态，作为二次防御（成本：sweeper 为低频
            # 运维任务，按条多一次 DB 查询可接受）
            self._normalizer.clear_cache()

            summary.scanned += 1
            try:
                result = self._normalizer.renormalize_cleaned_name(
                    record.ticket_type, record.component_code, record.cleaned_name
                )
                self._tally(summary, result.match_source)
            except Exception as err:  # noqa: BLE001 单条失败不应中断整轮
                summary.failed += 1
                summary.failures.append(f"{record.ticket_type}/{record.component_code}/{record.cleaned_name}")
                logger.warning(
                    "[FallbackSweeper] retry failed, tt=%s code=%s name=%s err=%s",
                    record.ticket_type,
                    record.component_code,
                    record.cleaned_name,
                    err,
                )

        logger.info("[FallbackSweeper] sweep done, summary=%s", summary.as_dict())
        return summary

    @staticmethod
    def _load_fallback_records(limit: Optional[int], ticket_types: Optional[List[str]]) -> List[FlowNodeNameAlias]:
        """拉取待修复的 fallback 记录（未人工锁定），按最久未更新优先。"""
        qs = FlowNodeNameAlias.objects.filter(
            match_source=NameMatchSource.LLM_FALLBACK.value,
            manual_locked=False,
        )
        if ticket_types:
            qs = qs.filter(ticket_type__in=ticket_types)
        qs = qs.only("ticket_type", "component_code", "cleaned_name").order_by("update_at")
        if limit:
            qs = qs[:limit]
        return list(qs)

    @staticmethod
    def _tally(summary: SweepSummary, match_source: str) -> None:
        """按重试结果的 match_source 归类计数。"""
        if match_source == NameMatchSource.LLM_MATCHED.value:
            summary.resolved_merged += 1
        elif match_source == NameMatchSource.LLM_FALLBACK.value:
            summary.still_fallback += 1
        else:
            # LLM_NEW_CLUSTER：重试成功但判为独立类别
            summary.resolved_new_cluster += 1
