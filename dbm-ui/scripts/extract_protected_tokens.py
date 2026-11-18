#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract_protected_tokens.py — 从 act_name 定义处提取固定英文字面词，生成保护词表候选。

原理：
    节点名 = 模板字面量（开发者写死，语义成分）+ {} 变量注入（参数成分）。
    只收集 act_name 关键字实参中的字符串常量，剔除 {占位符} 后提取英文 token，
    即得到"不该被清洗"的语义词全集（生成机制信号，不受形状同构干扰）。

范围（按约定）：
    - 仅 act_name（ServiceActivity 节点名）；
    - 不提取 sub_name / pipeline_name（子流程/流程名不参与节点清洗）。

用法（dbm-ui 根目录执行）：
    python scripts/extract_protected_tokens.py                          # 扫 backend/flow，控制台打印报告
    python scripts/extract_protected_tokens.py --out scripts/tokens.txt # 词表落盘（每行一个，排序去重）
    python scripts/extract_protected_tokens.py --csv scripts/prov.csv   # token → 出现次数 → 样例位置 明细
    python scripts/extract_protected_tokens.py --root backend           # 扩大扫描根（如需覆盖周期任务目录）

已知局限（脚本会把它们列成人工兜底清单打印）：
    - act_name=<变量> 传入：AST 无法静态解析，输出 file:line 供人工确认；
    - 运行时动态拼接的名称：不经 act_name 字面量，由存量频率统计（桶3）兜底。
"""
import argparse
import ast
import re
import sys
from collections import defaultdict
from pathlib import Path

# 与 NameCleaner 的 token 形状对齐：首字符字母，后随 [A-Za-z0-9_.-]，最少 2 字符
TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{1,63}")
# str.format / f-string 的占位符：{}、{0}、{name}、{{}} 转义等
PLACEHOLDER_RE = re.compile(r"\{[^{}]*\}")


def extract_str_constants(node, out):
    """递归收集表达式节点中的字符串常量（含 f-string 的字面段）。

    覆盖四种形态：
      act_name=_("更新主机system info")                     → Constant
      act_name=_("MongoDB--添加复制集{}关系到meta").format(x) → format 调用，func 内嵌 Constant
      act_name="create temp job account"                   → Constant
      act_name=f"安装{ip}"                                  → JoinedStr（只取字面段，丢弃 {ip}）
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        out.append(node.value)
    elif isinstance(node, ast.JoinedStr):
        for value in node.values:
            extract_str_constants(value, out)
    elif isinstance(node, ast.Call):
        # _("...").format(...) / _("{}: {}".format(x, y)) / _("...", default="...")
        extract_str_constants(node.func, out)
        for arg in node.args:
            extract_str_constants(arg, out)
        for kw in node.keywords:
            extract_str_constants(kw.value, out)
    elif isinstance(node, ast.Attribute):
        # "...".format(...) 的调用方是 Attribute：模板常量在其 .value 里
        extract_str_constants(node.value, out)
    elif isinstance(node, ast.IfExp):
        # 三元表达式：act_name=_(...) if cond else _(...)
        # 只递归 body/orelse，不碰 test（避免条件里的字典键常量泄漏进词表）
        extract_str_constants(node.body, out)
        extract_str_constants(node.orelse, out)
    # ast.Name / ast.Attribute 等变量形态：无字面量可取，由调用方记入人工清单


def tokenize(template):
    """模板字符串 → 英文 token 列表（剔除占位符；剥除首尾 -_. 分隔符残片）。

    例：_("恢复所有remoteDB->spider的权限") → "remoteDB-"（箭头残片）→ 剥尾 → "remoteDB"
        _("升级BE-{}-{}")                    → "BE-"（占位符前分隔符）  → 剥尾 → "BE"
    """
    stripped = PLACEHOLDER_RE.sub(" ", template)
    tokens = (t.strip("-_.") for t in TOKEN_RE.findall(stripped))
    return [t for t in tokens if len(t) >= 2]


def scan_file(path, tokens, unresolvable):
    """解析单文件：收集 (token → 位置) 与不可静态解析的 act_name。"""
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
    except (SyntaxError, UnicodeDecodeError, ValueError) as err:
        unresolvable.append((str(path), 0, "parse error: {}".format(err)))
        return

    for node in ast.walk(tree):
        # 形态补充：act_name = <字面量表达式> 先赋值、再 add_act(act_name=act_name) 传入
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "act_name":
                    templates = []
                    extract_str_constants(node.value, templates)
                    for tok in tokenize(" ".join(templates)):
                        tokens[tok].append("{}:{}".format(path, node.lineno))
        # 形态补充：spec dict 模式 {"act_name": _("字面量"), ...} → add_act(act_name=spec["act_name"])
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == "act_name" and value is not None:
                    templates = []
                    extract_str_constants(value, templates)
                    for tok in tokenize(" ".join(templates)):
                        tokens[tok].append("{}:{}".format(path, node.lineno))
        if not isinstance(node, ast.Call):
            continue
        for kw in node.keywords:
            if kw.arg != "act_name":
                continue
            line = getattr(kw.value, "lineno", node.lineno)
            templates = []
            extract_str_constants(kw.value, templates)
            if not templates:
                unresolvable.append((str(path), line, "act_name 为变量/表达式，无法静态提取"))
                continue
            for tok in tokenize(" ".join(templates)):
                tokens[tok].append("{}:{}".format(path, line))


def main():
    parser = argparse.ArgumentParser(description="从 act_name 定义提取保护词表候选")
    parser.add_argument("--root", default="backend/flow", help="扫描根目录（默认 backend/flow）")
    parser.add_argument("--out", help="词表输出文件：每行一个 token，小写排序去重")
    parser.add_argument("--csv", help="provenance 明细输出：token,出现次数,样例位置")
    args = parser.parse_args()

    tokens = defaultdict(list)  # token（原样大小写） → [file:line, ...]
    unresolvable = []           # (file, line, reason) 人工兜底清单

    files = sorted(Path(args.root).rglob("*.py"))
    for path in files:
        scan_file(path, tokens, unresolvable)

    # 小写归并（保留 provenance 合并）
    merged = defaultdict(set)
    for tok, locs in tokens.items():
        merged[tok.lower()].update(locs)
    vocab = sorted(merged)

    # ---- 报告 ----
    total_defs = sum(len(locs) for locs in tokens.values())
    print("=" * 60)
    print("扫描文件数              : {}".format(len(files)))
    print("act_name 定义处(可解析) : {} 处".format(total_defs))
    print("保护词表 token 数       : {}".format(len(vocab)))
    print("不可静态解析 act_name   : {} 处（见下方人工清单）".format(len(unresolvable)))
    print("=" * 60)

    if unresolvable:
        print("\n[人工兜底清单] 以下 act_name 为变量传入，需人工确认其字面词：")
        for file, line, reason in unresolvable:
            print("  {}:{}  {}".format(file, line, reason))

    print("\n[词表预览] 按出现次数降序的 TOP 50：")
    for tok in sorted(vocab, key=lambda t: -len(merged[t]))[:50]:
        print("  {:<40} x{}".format(tok, len(merged[tok])))

    if args.out:
        Path(args.out).write_text("\n".join(vocab) + "\n", encoding="utf-8")
        print("\n词表已写入: {}".format(args.out))
    if args.csv:
        with open(args.csv, "w", encoding="utf-8") as fp:
            fp.write("token,count,locations\n")
            for tok in vocab:
                locs = sorted(merged[tok])
                fp.write("{},{},{}\n".format(tok, len(locs), ";".join(locs[:5])))
        print("provenance 明细已写入: {}".format(args.csv))

    if not vocab:
        print("未提取到任何 token，请检查 --root 路径", file=sys.stderr)


if __name__ == "__main__":
    main()
