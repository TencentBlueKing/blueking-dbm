# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

NameCleaner：flow 节点名称的无损正则清洗器。

模块职责：
  - 英文环境渲染的节点名先反查回中文 msgid（I18nNameReverser），保证中英文同一动作同一 key
  - 对原始 component_name 应用一组预编译正则，将 IP / 端口 / hex / 时间戳等易变 token 替换为占位符
  - 只做"参数化"，不做"合并判断"（合并判断由 NameNormalizer 借助 alias 表 + LLM 完成）
  - 纯确定性、无副作用、线程安全

上下游边界：
  - 上游：FlowSampleCollector 传入原始 raw_name（来自 flow_tree.tree activity.name）
  - 下游：NameNormalizer.normalize() 用清洗结果作为 alias 表查询 key
"""
import logging
import re
import threading
from collections import defaultdict
from typing import Callable, Dict, List, NamedTuple, Optional, Pattern, Tuple, Union

from backend.bk_web.constants import LEN_LONG
from backend.db_services.flow_node_baseline.constants import (
    I18N_LEGACY_ALIASES,
    I18N_REVERSE_LANGUAGES,
    I18N_TEMPLATE_MIN_LITERAL_LETTERS,
    MAX_NAME_LENGTH_FOR_NORMALIZE,
    NAME_CLEAN_RULES,
)

logger = logging.getLogger("root")


class _ReverseTemplate(NamedTuple):
    """一条带占位符的英文译文模板。

    :ivar is_legacy: 是否来自 I18N_LEGACY_ALIASES（而非运行时翻译目录）；
        legacy 模板优先级高于 catalog 模板，见 I18nNameReverser._match_template
    """

    pattern: Pattern
    keys: Tuple[str, ...]
    msgid_parts: Tuple[str, ...]
    msgid_keys: Tuple[str, ...]
    literal_letters: int
    is_legacy: bool = False


class I18nNameReverser:
    """英文节点名 → 中文 msgid 反查器。

    职责：
      - 读取运行时翻译目录（I18N_REVERSE_LANGUAGES）+ 历史译文别名（I18N_LEGACY_ALIASES）
      - 精确译文走 dict；带占位符译文编译为正则，命中后把参数原样回填进中文 msgid

    使用方式：
        I18nNameReverser().reverse("1.1.1.1-[30000]-Write metadata")
        # == "1.1.1.1-[30000]-写入元数据"

    线程安全：是（索引首次使用时加锁构建，之后只读）
    边界（宁漏勿误，详见 constants.I18N_* 注释）：
      - 名称含中文 → 原样返回
      - 歧义 / 过宽模板 / 多模板并列冲突 → 原样返回
      - 翻译目录加载失败 → 记录 warning，功能降级为原样返回
    """

    _CJK_RE: Pattern = re.compile(r"[\u4e00-\u9fff]")
    #: Python format / %-format 占位符：{}、{0}、{name}、{:.2f}、%s、%d、%(name)s
    _PLACEHOLDER_RE: Pattern = re.compile(r"\{[^{}]*\}|%(?:\([^)]*\))?[sd]")
    _LETTER_RE: Pattern = re.compile(r"[A-Za-z]")
    #: 前缀 / 后缀索引键长度
    _INDEX_KEY_LEN: int = 3

    def __init__(
        self,
        languages: Tuple[str, ...] = I18N_REVERSE_LANGUAGES,
        legacy_aliases: Optional[Dict[str, str]] = None,
        min_literal_letters: int = I18N_TEMPLATE_MIN_LITERAL_LETTERS,
    ):
        self._languages = languages
        self._legacy_aliases = I18N_LEGACY_ALIASES if legacy_aliases is None else legacy_aliases
        self._min_literal_letters = min_literal_letters
        self._lock = threading.Lock()
        self._built = False
        #: 小写英文 → 中文 msgid；None 表示歧义
        self._exact: Dict[str, Optional[str]] = {}
        self._by_prefix: Dict[str, List[_ReverseTemplate]] = defaultdict(list)
        self._by_suffix: Dict[str, List[_ReverseTemplate]] = defaultdict(list)
        self._floating: List[_ReverseTemplate] = []
        #: 构建统计（verify 脚本展示用）
        self.stats: Dict[str, int] = {}

    # ---------------------------------------------------------------- 对外接口

    def reverse(self, name: str) -> str:
        """英文节点名反查为中文 msgid 渲染结果；无法确定时原样返回。

        边界：exact 与模板匹配统一对 name.strip() 后的文本做判定（之前模板匹配用的是
        未 strip 的原始 name，若 act_name 恰好带首尾空白会因 fullmatch 要求全串匹配而
        漏判，回退到"原样返回"的安全路径；统一后不再有此差异，返回值仍保证不含该空白
        歧义 —— 命中时返回渲染结果，未命中时返回原始 name（不做 strip，保持输入不变）。
        """
        if not name or self._CJK_RE.search(name):
            return name
        self._ensure_built()

        stripped = name.strip()
        key = stripped.lower()
        if key in self._exact:
            return self._exact[key] or name

        return self._match_template(stripped) or name

    # ---------------------------------------------------------------- 模板匹配

    def _match_template(self, name: str) -> Optional[str]:
        """按前缀/后缀索引找候选模板并 fullmatch；legacy 模板优先于 catalog 模板。

        边界：
          - legacy 模板（I18N_LEGACY_ALIASES 来源）命中时直接采用，不与 catalog 模板
            比较字面长度——与 _add_exact(override=True) 的"legacy 优先"语义保持一致；
            多个 legacy 模板命中且渲染结果不同（歧义）→ 不反查（返回 None）
          - 无 legacy 命中时，按原逻辑在 catalog 模板间比较 literal_letters 取字面最长者，
            并列且结果不同 → 不反查
        """
        low = name.lower()
        candidates: List[_ReverseTemplate] = []
        for k in range(1, self._INDEX_KEY_LEN + 1):
            candidates.extend(self._by_prefix.get(low[:k], ()))
            candidates.extend(self._by_suffix.get(low[-k:], ()))
        candidates.extend(self._floating)

        # legacy 优先级高于 catalog：先单独判定 legacy 候选，命中则直接采用
        legacy_results = set()
        for tpl in candidates:
            if not tpl.is_legacy:
                continue
            match = tpl.pattern.fullmatch(name)
            if not match:
                continue
            rendered = self._render(tpl, match)
            if rendered is not None:
                legacy_results.add(rendered)
        if legacy_results:
            return legacy_results.pop() if len(legacy_results) == 1 else None

        best_letters = -1
        results = set()
        for tpl in candidates:
            if tpl.is_legacy:
                continue
            match = tpl.pattern.fullmatch(name)
            if not match:
                continue
            rendered = self._render(tpl, match)
            if rendered is None:
                continue
            if tpl.literal_letters > best_letters:
                best_letters, results = tpl.literal_letters, {rendered}
            elif tpl.literal_letters == best_letters:
                results.add(rendered)

        return results.pop() if len(results) == 1 else None

    @staticmethod
    def _render(tpl: _ReverseTemplate, match: re.Match) -> Optional[str]:
        values: Dict[str, str] = {}
        for key, value in zip(tpl.keys, match.groups()):
            values.setdefault(key, value)
        out = [tpl.msgid_parts[0]]
        for key, literal in zip(tpl.msgid_keys, tpl.msgid_parts[1:]):
            if key not in values:
                return None
            out.append(values[key])
            out.append(literal)
        return "".join(out)

    # ---------------------------------------------------------------- 索引构建

    def _ensure_built(self) -> None:
        if self._built:
            return
        with self._lock:
            if self._built:
                return
            try:
                self._build()
            except Exception as err:  # noqa: BLE001 反查是增强能力，失败降级不影响清洗主流程
                logger.warning("[I18nNameReverser] build index failed, reverse disabled: {}".format(err))
                # _build() 中途抛异常时，_exact / _by_prefix / _by_suffix / _floating
                # 可能已被部分写入（半初始化状态）。docstring 承诺"加载失败 → 功能降级为
                # 原样返回"，必须是**完全**降级而非"部分模板生效、部分未生效"的不可预期
                # 中间态——否则同一进程生命周期内，哪些 name 能被反查取决于异常抛出的
                # 具体位置，行为不可复现、难以排查。失败时清空容器，保证降级彻底
                self._exact = {}
                self._by_prefix = defaultdict(list)
                self._by_suffix = defaultdict(list)
                self._floating = []
            self._built = True

    def _load_catalog_entries(self) -> List[Tuple[str, str]]:
        """读取运行时翻译目录：[(msgstr, msgid)]。"""
        from django.utils.translation import trans_real

        entries: List[Tuple[str, str]] = []
        for lang in self._languages:
            try:
                catalog = getattr(trans_real.translation(lang), "_catalog", None)
            except Exception as err:  # noqa: BLE001 单语言加载失败不影响其它语言
                logger.warning("[I18nNameReverser] load catalog lang={} failed: {}".format(lang, err))
                continue
            if catalog is None:
                continue
            for msgid, msgstr in catalog.items():
                if isinstance(msgid, str) and isinstance(msgstr, str):
                    entries.append((msgstr, msgid))
        return entries

    def _placeholder_keys(self, template: str) -> Tuple[str, ...]:
        """占位符 → 回填键：具名 / 索引占位符用名字，位置占位符按出现顺序编号。"""
        keys: List[str] = []
        position = 0
        for match in self._PLACEHOLDER_RE.finditer(template):
            token = match.group(0)
            if token.startswith("{"):
                name = token[1:-1].split(":", 1)[0].split("!", 1)[0]
            elif token.startswith("%("):
                name = token[2 : token.index(")")]
            else:
                name = ""
            if not name:
                name = "#{}".format(position)
                position += 1
            keys.append(name)
        return tuple(keys)

    def _build(self) -> None:
        stats = defaultdict(int)
        catalog_entries = self._load_catalog_entries()
        legacy_entries = list(self._legacy_aliases.items())
        stats["catalog_entries"] = len(catalog_entries)

        for source, entries in (("catalog", catalog_entries), ("legacy", legacy_entries)):
            for msgstr, msgid in entries:
                if not msgstr.strip() or not self._CJK_RE.search(msgid) or self._CJK_RE.search(msgstr):
                    continue
                str_keys = self._placeholder_keys(msgstr)
                id_keys = self._placeholder_keys(msgid)
                if set(str_keys) != set(id_keys):
                    stats["skip_placeholder_mismatch"] += 1
                    continue
                if not str_keys:
                    self._add_exact(msgstr, msgid, override=(source == "legacy"))
                else:
                    self._add_template(msgstr, msgid, str_keys, id_keys, stats, is_legacy=(source == "legacy"))

        stats["exact"] = sum(1 for v in self._exact.values() if v is not None)
        stats["exact_ambiguous"] = sum(1 for v in self._exact.values() if v is None)
        stats["legacy_aliases"] = len(legacy_entries)
        self.stats = dict(stats)
        logger.info("[I18nNameReverser] index built: {}".format(self.stats))

    def _add_exact(self, msgstr: str, msgid: str, override: bool) -> None:
        key = msgstr.strip().lower()
        if override or key not in self._exact:
            self._exact[key] = msgid
        elif self._exact[key] != msgid:
            self._exact[key] = None

    def _add_template(
        self,
        msgstr: str,
        msgid: str,
        str_keys: Tuple[str, ...],
        id_keys: Tuple[str, ...],
        stats: Dict[str, int],
        is_legacy: bool = False,
    ) -> None:
        """:param is_legacy: 来源是否为 I18N_LEGACY_ALIASES；传递给 _ReverseTemplate.is_legacy，
        供 _match_template 实现"legacy 优先于 catalog"的匹配优先级
        """
        literals = self._PLACEHOLDER_RE.split(msgstr)
        letters = len(self._LETTER_RE.findall("".join(literals)))
        if letters < self._min_literal_letters:
            stats["skip_too_generic"] += 1
            return

        regex = "(.*?)".join(re.escape(part) for part in literals)
        tpl = _ReverseTemplate(
            pattern=re.compile(regex, re.IGNORECASE | re.DOTALL),
            keys=str_keys,
            msgid_parts=tuple(self._PLACEHOLDER_RE.split(msgid)),
            msgid_keys=id_keys,
            literal_letters=letters,
            is_legacy=is_legacy,
        )
        prefix, suffix = literals[0].lower(), literals[-1].lower()
        if prefix:
            self._by_prefix[prefix[: self._INDEX_KEY_LEN]].append(tpl)
        elif suffix:
            self._by_suffix[suffix[-self._INDEX_KEY_LEN :]].append(tpl)
        else:
            self._floating.append(tpl)
        stats["template"] += 1


class NameCleaner:
    """流程节点名称清洗器：英文反查 + 无损正则参数化。

    职责：
      - 英文环境节点名先反查回中文 msgid（I18nNameReverser，进程内共享一份索引）
      - 应用 constants.NAME_CLEAN_RULES 中定义的一组正则
      - 将 IP / 端口 / hex / 时间戳替换为 <IP> / <PORT> / <HASH> / <TS> 占位符
      - 处理 None / 超长输入的边界情况

    使用方式：
        cleaner = NameCleaner()
        cleaned = cleaner.clean("Redis-1.1.1.1-下发介质包")
        # cleaned == "Redis-<IP>-下发介质包"

    线程安全：是（预编译正则只读；反查索引首次使用时加锁构建）
    副作用：无（纯函数式）
    边界：
      - raw_name 为 None / 空串 → 返回空串
      - raw_name 长度超过 MAX_NAME_LENGTH_FOR_NORMALIZE → 反查前先截断，控制正则 fullmatch 规模
      - 清洗结果长度超过 _DB_MAX_LENGTH（DB 列宽 255）→ 清洗后再截断，避免写库 DataError
      - 未匹配任何规则 → 原样返回（截断后）
    """

    #: 清洗规则表引用（模块加载时预编译，避免运行期重复编译）
    #: placeholder 兼容两种形态：字符串 / 回调函数（如中文邻接参数位折叠的 _cn_param_slot_repl，
    #: re.Pattern.sub 原生支持 callable 替换，规则循环无需特判）
    _RULES: List[Tuple[Pattern, Union[str, Callable]]] = NAME_CLEAN_RULES

    #: 清洗前的输入截断上限（字符数）：控制 I18nNameReverser.reverse() 全量模板 fullmatch
    #: 与后续正则匹配的最大规模；取值远大于 DB 列宽，详见 constants.MAX_NAME_LENGTH_FOR_NORMALIZE 注释
    _MAX_LENGTH: int = MAX_NAME_LENGTH_FOR_NORMALIZE

    #: 清洗后的输出截断上限（字符数），与落库字段
    #: FlowNodeNameAlias.cleaned_name / normalized_name、FlowNodeDurationBaseline.normalized_name
    #: 的 max_length=LEN_LONG（VARCHAR(255)）保持一致；防止极端未命中规则的超长残名写库时
    #: 触发 MySQL 严格模式 DataError(1406, "Data too long for column ...")
    _DB_MAX_LENGTH: int = LEN_LONG

    #: 英文反查器（类级共享：NameNormalizer / sidecar 各自 new NameCleaner，索引只建一次）
    _REVERSER: I18nNameReverser = I18nNameReverser()

    def clean(self, raw_name: str) -> str:
        """对单条原始 name 先做英文反查，再应用全部清洗规则，最后按 DB 列宽截断。

        :param raw_name: 原始节点名称，可能包含 IP / 端口 / hex / 时间戳，可能是英文译文
        :return: 清洗后的字符串；异常输入返回空串；长度保证 <= _DB_MAX_LENGTH
        边界：
          - None / 非 str → 返回空串
          - 反查前超长 → 先截断到 _MAX_LENGTH 字符，再做英文反查与正则清洗
            （避免异常超长串进入 I18nNameReverser 全量模板 fullmatch，产生不必要的正则扫描开销）
          - 清洗后仍超长（未命中任何折叠规则的极端残名）→ 按 _DB_MAX_LENGTH 截断，
            保证可安全写入 cleaned_name / normalized_name 两个 DB 字段
          - 未命中任何规则 → 原样返回（截断后）
        """
        if raw_name is None or not isinstance(raw_name, str):
            return ""

        # 空串直接返回；避免后续正则应用产生额外开销
        if not raw_name:
            return ""

        # 反查前先截断，避免异常超长串进入 reverse() 的全量模板 fullmatch
        text: str = raw_name[: self._MAX_LENGTH]
        text = self._REVERSER.reverse(text)

        for pattern, placeholder in self._RULES:
            text = pattern.sub(placeholder, text)

        # 清洗完成后按 DB 列宽兜底截断，防止极端残名写库时抛 DataError
        return text[: self._DB_MAX_LENGTH]

    def clean_many(self, raw_names: List[str]) -> List[str]:
        """批量清洗；顺序保持与输入一致。

        :param raw_names: 原始名称列表
        :return: 清洗后名称列表；元素与输入一一对应
        边界：输入为空 list → 返回空 list
        """
        if not raw_names:
            return []
        return [self.clean(name) for name in raw_names]
