# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

flow 节点耗时基线：常量与配置。

模块职责：
  - 集中定义所有"魔法数、阈值、正则、prompt 模板"，禁止在业务代码内散落硬编码
  - 为 NameCleaner / NameNormalizer / BaselineAggregator / FlowSampleCollector 提供统一常量入口
  - 每个常量都必须带类型注解与语义说明，便于运维/DBA review 与调整

变更约束：
  - 修改常量前需评估对存量基线的影响（如可靠性阈值调整会导致 is_reliable 大量翻转）
  - 新增正则清洗规则时，务必同步补充单元测试用例
"""
import re
from typing import Callable, Dict, FrozenSet, List, Pattern, Tuple, Union

from django.utils.translation import gettext_lazy as _

# =============================================================================
# 一、名称清洗（NameCleaner）用正则规则
# -----------------------------------------------------------------------------
# 设计约束：
#   - 只做"参数化"，不做"合并判断"（合并判断交给 LLM）
#   - 每条规则都是无损、可判定的字符串替换
#   - 顺序敏感：先替换更长/更精确的模式，再替换泛化模式
# =============================================================================

#: IPv4 正则；生产 name 里最常见的漂移来源
#: 边界放宽：使用负向断言 (?<![\d.]) / (?![\d.]) 替代 \b
#: 原因：中文/字母紧邻 IP 时 \b 依赖 \w 定义，某些上下文（如 "v1.1.1.1" / "实例1.1.1.1"）
#: 边界识别不稳定；负向断言只要求两侧不是"数字或点"，能覆盖中文/字母/冒号/方括号等所有场景
_IPV4_PATTERN: Pattern = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")

#: 省略号 IP 区间（形如 1.2.3.4...5.6.7.8）
#: 场景：redis_cluster_data_check_repair.py 用
#:       "{}...{}".format(list(exec_ips)[0], list(exec_ips)[-1]) 拼
#:       "下发介质包,ips:{}" —— 多执行 IP 时渲染为首尾 IP + 省略号
#: 失配原因：_IPV4_PATTERN 两侧点严格断言，首 IP 右侧、尾 IP 左侧均紧邻 '.'，
#:       双双失配 → 撕碎链：首位 2~5 位八段组被端口规则吃成 :<PORT>，其余八段组
#:       逐个被通用数字规则折成 <N>，产出 "ips:<PORT>.<N>.<N>.<N>...<N>.<N>.<N>.<N>"
#:       系残名（三种形态 1100+ 命中，redis_exec_trans_file 组件类别爆炸）
#: 替换为 <IP>（基数无关原则，见下方"列表基数归一"）：源码按 len(exec_ips) > 1
#:       分支渲染单 IP / 首尾区间两种形态，属于同一动作的数量差异，不应分裂类别
#: 顺序要求：必须排在 _IPV4_PATTERN 之前 —— 单 IP 规则的点严格断言无法整体识别
#:           本形态，前置以保形态完整
_IP_RANGE_ELLIPSIS_PATTERN: Pattern = re.compile(
    r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}\s*\.{3,}\s*(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"
)

#: 端口号（形如 :48333、:20000）
#: 边界说明：右侧使用 (?!\d) 而非 \b
#: 原因：Python3 默认 re.UNICODE 模式下，中文字符属于 \w，导致 "48322是否" 中的
#: "2" 和 "是" 之间不是 \b，\b 边界会失效；改用 (?!\d) 只要求右侧不是数字，
#: 覆盖中文/字母/标点/空白/字符串结尾等所有停止场景
#:
#: 值域校验（1~65535 分段精确枚举，生产 REDIS_CLUSTER_SHARD_NUM_UPDATE 样本驱动）：
#:   超出端口值域的冒号数字（如 :99999）不再误折为 <PORT>，交由数字规则兜底
#: 参数后缀边界（关键，防数字开头集群名被拦腰截断）：
#:   场景："集群:32001-qqmigrate禁用任务..." —— 编排把 cluster_name（数字开头的
#:   合法形态，Redis DTS 目标集群形如 "32001-xxxmigrate"）拼在冒号后。旧版把
#:   :32001 吃成 :<PORT>，纯字母尾巴 "-qqmigrate" 无规则可折叠 → 参数残留 →
#:   LLM 对同形残名随机判定，一个组件裂成多类
#:   修正：(?![A-Za-z0-9_.-]*[A-Za-z]) —— 冒号数字后若沿 [A-Za-z0-9_.-] 可达
#:   字母（即 "数字-字母" 连续 token），判定为注入参数而非端口，整体留给
#:   _ASCII_ID_PATTERN 折成 <NAME>（与纯字母集群名走 _COLON_PARAM_PATTERN 的
#:   输出 ":<NAME>" 收敛同形）
#: 已验证真实端口场景不受影响：":27017->" / ":27017-下架任务" / ":27022]" /
#: ":27001 "（后缀字符集不含中文与空格，lookahead 均通过）
#: 列表吸收（基数无关）：":30000,30001" 整体折成 ":<PORT>"，与单端口同形；
#:   旧版只吃首个端口，其余被通用数字规则折成 <N>，产出 ":<PORT>,<N>" 残形
#: 左侧 <IP> 前缀豁免（修复"参数后缀边界"误伤真端口+角色/动作后缀的形态）：
#:   场景：规则表执行顺序中 IP 已先于端口被替换为 <IP>（见 NAME_CLEAN_RULES 顺序 4），
#:   "1.2.3.4:27017-stop" / "1.2.3.4:3306-master" / "1.2.3.4:3306_slave" 这类
#:   **真实 IP:端口 + 连字符角色/动作后缀**的形态，右侧同样"沿 [A-Za-z0-9_.-] 可达字母"，
#:   被上面的参数后缀边界误判为"数字开头集群名"，导致 :27017 不折 → 整段被
#:   _ASCII_ID_PATTERN 兜底吞成 "<IP>:<NAME>"，端口号与 stop/master/slave 角色一并丢失，
#:   不同角色/动作被错误合并（CATEGORIES 爆炸风险同"中文邻接位"问题）
#:   修正：左侧紧邻 <IP>（即 "(?<=<IP>):数字" 形态）时，数字段必为真端口（IP 字面量
#:   不可能是集群名前缀），放行参数后缀边界检查，只保留"右侧非数字"这一基本断言；
#:   无 <IP> 前缀时（如 "集群:32001-qqmigrate"）维持原有严格断言不变
_PORT_VALUE: str = r"(?:[1-9]\d{1,3}|[1-5]\d{4}|6[0-4]\d{3}|65[0-4]\d{2}|655[0-2]\d|6553[0-5])"
_COLON_PORT_PATTERN: Pattern = re.compile(
    rf"(?:(?<=<IP>):{_PORT_VALUE}(?:\s*[,，]\s*{_PORT_VALUE})*(?!\d)"
    rf"|:{_PORT_VALUE}(?:\s*[,，]\s*{_PORT_VALUE})*(?!\d)(?![A-Za-z0-9_.-]*[A-Za-z]))"
)

#: 中括号端口（单个或列表，形如 [30000]、[20000, 20001]、[20000,20001,20002]）→ [<PORT>]
#: 场景：编排层 Python 代码直接用 str(ports_list) / f"{ip}:{ports}" 拼接 name，
#:       把 list 的 repr 原样塞进来，形如 "<IP>:[20000, 20001]"
#: 基数无关：单端口与多端口统一折成 [<PORT>]（端口个数是数量参数，不分裂类别）
#: 分隔符：英文/中文逗号 + 可选空白
_BRACKET_PORT_PATTERN: Pattern = re.compile(r"\[\s*\d{2,5}(?:\s*[,，]\s*\d{2,5})*\s*\]")

#: 被截断的中括号端口列表（无闭合 ']'，形如 "[30000, 30001, 30-写入元数据"）→ [<PORT>]
#: 场景：redis_install.py "{}-{}-写入元数据".format(exec_ip, str(ports)[:17])
#:       —— ≥3 个 5 位端口（或 ≥4 个 4 位端口）时 repr 被 [:17] 拦腰截断；
#:       旧版由通用数字规则折成 "[<N>,<N>,<N>-"，英文版残片 "30-Write" 还会被 ASCII
#:       兜底吃成 <NAME>，同一动作裂成多类
#: 匹配前提：至少含 1 个分隔符（单端口 "[30000]" 仅 7 字符不会被截断），末段数字
#:           可为 0~5 位（截断点任意），右侧紧跟模板分隔符 '-' 或字符串结尾
#: 顺序要求：必须排在 _BRACKET_PORT_PATTERN 之前、通用数字 / ASCII 兜底之前
_BRACKET_PORT_TRUNCATED_PATTERN: Pattern = re.compile(r"\[\s*\d{2,5}(?:\s*[,，]\s*\d{0,5})+(?=-|$)")

#: dbm 集群/实例域名：以 `.db` 结尾的多段域名，形如：
#:   - spider.xxx.db / gamedb.xxx.db                （2 段前缀）
#:   - test2016db.1.jtest.db                        （3 段前缀，含数字段）
#:   - node1.cluster.biz.dbm.db                     （4 段前缀）
#: 段构成：字母/数字/下划线/连字符 组合；总段数 ≥ 2 且以 `.db` 结束
#: 依据：dbm 集群域名规范（backend/db_meta 域名生成规则），末段固定为 `db`
#: 边界说明：使用显式字符集 [A-Za-z0-9_.-] 的负向断言，不用 \w
#: 原因：Python3 默认 re.UNICODE 下中文属于 \w，"集群test..." 中"群"和"t"之间
#: 不是 \b，\w 类边界会失效；显式字符集只匹配 ASCII 域名字符，中文自然不在其中
#: 右边界修正（两阶段）：
#:   阶段一：右断言曾完全排除 '-'，导致 "cache.xxx.yyy.db-更新版本" 这种
#:     "域名-中文动作" 拼接形态失配（域名原样保留，每个集群一个类别，Redis 侧
#:     redis_update_version 等组件类别爆炸至 100+ 触发熔断）—— 因此放开 '-'
#:   阶段二：完全放开 '-' 后产生新的误伤——"a.b.db-prod.tencent.com" 这类**真实
#:     以 .com 结尾、仅在某段恰好以 "db-" 起始的非 dbm 域名**会被误判为在 "a.b.db"
#:     处终止，截断成 "<DOMAIN>-prod.tencent.com"（丢失原域名语义，残片还可能被
#:     后续规则二次误折）。区分信号：dbm 域名的 '-' 后接的是分隔用途（中文动作/
#:     字符串结尾），而非 dbm 域名的 '-' 后接的是**延续的 ASCII 域名字符**
#:   修正：右断言改为 (?![A-Za-z0-9_.]|-[A-Za-z0-9_.]) —— 额外排除"'-' 后紧跟
#:     ASCII 域名字符"的形态，但仍放行"'-' 后接中文/字符串结尾"（阶段一场景不受影响）
_CLUSTER_DOMAIN_PATTERN: Pattern = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:[A-Za-z0-9_-]+\.){2,}db(?![A-Za-z0-9_.]|-[A-Za-z0-9_.])"
)

#: 被截断的域名列表残片（形如 "<DOMAIN>;billi"、"<DOMAIN>;cache01.ii"、"<DOMAIN>;"）→ 删除残片
#: 场景：redis_cluster_scene_auotfix.py "提交下架单-{}".format(str(immute_domain)[:60])
#:       —— immute_domain 是 bill.py 用 ";".join(多个集群域名) 拼出来的，[:60] 截断点
#:       随域名长度随机落在某个域名中间，残片不以 .db 结尾、域名规则不认，产出
#:       "<DOMAIN>;billi" / ";ded" / ";cach" / ";<NAME>" 等 10+ 个类别（REDIS_CLUSTER_AUTOFIX）
#: 处理：删掉残片后剩 "<DOMAIN>" 或 "<DOMAIN>;<DOMAIN>"，后者由末尾"列表基数归一"折成单个，
#:       1 个域名 / N 个域名 / 截断的 N 个域名统一收敛为同一形态
#: 匹配前提（宁漏勿误）：
#:   - 紧跟在 <DOMAIN> 后，以列表分隔符起始 —— 列表上下文的强信号
#:   - 残片由域名字符组成且**直达字符串结尾** —— 截断只会切在末尾；
#:     "<DOMAIN>;abc-更新" 这类残片后还有内容的不处理（无法区分是残片还是独立参数）
#: 顺序要求：紧跟 _CLUSTER_DOMAIN_PATTERN 之后、IP / ASCII 兜底之前
#:           （否则含数字的残片先被兜底折成 <NAME>，产出 "<DOMAIN>;<NAME>"）
_CLUSTER_DOMAIN_TRUNCATED_PATTERN: Pattern = re.compile(r"(?<=<DOMAIN>)\s*[;,，；、]\s*[A-Za-z0-9_.-]*\s*$")

#: hex/hash 长串（≥16 位十六进制字符）；如 MD5 / commit hash
#: 边界说明：使用 (?<![0-9a-fA-F]) / (?![0-9a-fA-F]) 而非 \b
#: 原因：同 _COLON_PORT_PATTERN，Python3 Unicode 下中文属于 \w，"任务abc123..."
#: 中文和 hex 之间不是 \b；显式字符集断言只要求两侧不是 hex 字符
#: 顺序要求：必须排在 _NUMERIC_ID_PATTERN 之前 —— 32 位 MD5 含 ≥6 位连续数字段的
#:           概率约 80%，若 NUM 先行会吃掉 hash 内部数字段，剩余字母片段不足 16 位
#:           无法整体折叠，每个 hash 泄漏成唯一类别
_HEX_HASH_PATTERN: Pattern = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{16,}(?![0-9a-fA-F])")

#: UUID（形如 580ca1b6-87d5-11f1-bea2-525400dc1826）；8-4-4-4-12 的 hex 分段
#: 边界说明：两侧用 (?<![0-9a-fA-F-]) / (?![0-9a-fA-F-]) 避免把更长的 hex-dash 串切错；
#:          不区分大小写：显式写 [0-9a-fA-F]，不用 re.IGNORECASE 以免影响其它规则组合
#: 顺序要求：必须排在 _HEX_HASH_PATTERN 之前；否则连字符虽会隔断，但 UUID 结构语义会丢
_UUID_PATTERN: Pattern = re.compile(
    r"(?<![0-9a-fA-F-])[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?![0-9a-fA-F-])"
)

#: 文件路径（Linux / Windows）
#: Linux 形态：/a/b/c 这种以 '/' 开头、至少 1 个子段的绝对路径（相对路径不吃，避免误伤）
#:   —— 段字符集：字母/数字/下划线/点/连字符；段至少 1 个，整体至少 1 层
#:   —— 右边界 (?![^\s]) 的作用：路径以空白、字符串末尾、中文等非路径字符作为停止
#: Windows 形态：盘符路径（C:\xxx\yyy）或 UNC 路径（\\host\share\...）
#:   —— 盘符：单个字母 + ':' + '\'
#:   —— 段字符集同上
#: 顺序要求：必须排在 _HEX_HASH_PATTERN 之前；否则路径里的 hex 子目录会被先吃成 <HASH>
_LINUX_PATH_PATTERN: Pattern = re.compile(r"(?<![A-Za-z0-9_.\-/])/(?:[A-Za-z0-9_.\-]+/?)+")
_WINDOWS_PATH_PATTERN: Pattern = re.compile(r"(?:[A-Za-z]:\\|\\\\)[A-Za-z0-9_.\-\\]+")

#: ISO 时间戳（形如 2026-07-03 11:15:16 或 2026-07-03T11:15:16）
#: 顺序要求：必须排在 _COLON_PORT_PATTERN 之前 —— 否则时间部分 dd:dd:dd 中的
#:           ":15"/":16" 先被端口规则吃成 :<PORT>，本规则匹配不到完整形态，
#:           日期部分 \d{4}-\d{2}-\d{2} 存活，每天泄漏一个新类别
_ISO_TIMESTAMP_PATTERN: Pattern = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}")

#: 中文批次序号（形如 第1批、第12批）
#: 场景：编排层按批次下发时拼进 name 的进度序号（生产样本：REDIS_CHANGE_BIZ "第1批-下发介质"）
#: 设计说明：批次序号是"进度参数"，对节点耗时无影响 → 折叠；与 "等待N秒"（幅度参数，
#:           直接决定节点耗时）严格区分，后者故意不做任何折叠
_CN_BATCH_NO_PATTERN: Pattern = re.compile(r"第\d+批")

#: N/M 计数器对（形如 批次1/697、批次105/679）
#: 场景：Redis 系统巡检（ROLE/ENTRY/CONF_CHECK）历史编排按批次推进时拼进 name 的进度参数
#:       （新编排已改为组件内部自等待，存量 flow_tree 样本仍含此类节点名）
#: 设计说明：N（当前批次）与 M（总批次数）对节点耗时均无影响，且 M 随集群总数漂移
#:           （679→680→...），因此折叠为单一占位符 <N/M>，避免类别随总数漂移缓慢泄漏
#: 顺序要求：必须排在路径规则之后（真路径已替换为 <PATH>，避免 '/' 被误参与配对）
_BATCH_PAIR_PATTERN: Pattern = re.compile(r"\d+/\d+")

#: =============================================================================
#: 数字统一折叠（通用原则）
#: -----------------------------------------------------------------------------
#: 设计原则（重要）：
#:   - 基线目的是包络异常检测（"耗时是否太长"）。数字参数（计数/序号/主机数/
#:     分片数/批次号）与耗时弱相关或无关 → 一律折叠，避免类别爆炸与 LLM 调用浪费
#:     （生产实测：MongoDB-介质下发(1)~(22) 共 22 个名字，一个组件即吃掉
#:     CATEGORIES_WARN_THRESHOLD=30 的 2/3 预算）
#:   - "等待N秒"类时长数字不做特殊保护：等待类节点的时长即配置值，无耗时统计意义；
#:     如需彻底排除该类节点，应将其组件 code 加入 EXCLUDED_COMPONENT_CODES
#:   - 结构化 token（IP/端口/UUID/HEX/长ID/时间戳/域名/路径/批次对）仍由前置规则
#:     折叠为语义化占位符 —— 它们支撑末尾"列表基数归一"的同类合并，必须先行；
#:     其余所有数字由 _GENERAL_NUM_PATTERN 统一兜底折叠为 <N>
#: =============================================================================

#: 冒号后的对象计数（形如 ":8 ip"、": 12 ip"）；生产样本 "prepare_instance_info:8 ip"
#: 保留原因（通用规则无法覆盖）：通用数字折叠排在端口规则之后，若没有本规则，
#:           ":8 ip"（1 位）由通用规则折成 ":<N> ip"，而 ":12 ip"（2 位）先被端口
#:           规则吃成 ":<PORT> ip"，同一组件的计数被拆成两种占位符、两个类别
#: 边界说明：(?<!<IP>) 排除 "<IP>:27001 ip" 这种 IP 后跟端口再跟文本的形态
#:           （此时数字是真端口，应留给端口规则处理为 <PORT>）
_COLON_COUNT_PATTERN: Pattern = re.compile(r"(?<!<IP>):\s*\d+(?=\s*ip\b)", re.IGNORECASE)

#: 长数字 ID（≥6 位连续数字；如 cluster_id:21046105、紧凑时间戳 20250101120000）
#: 场景：生产样本 MONGODB_EXEC_SCRIPT_APPLY "MongoDB-cluster_id:21046105-<IP>:<PORT>-执行脚本"，
#:       cluster_id 8 位数字无任何规则覆盖，导致每个 cluster 一个类别
#: 设计说明：端口 2~5 位、IP 四段式已由前面规则处理，此处兜住 6 位以上裸数字串；
#:           折叠为 <NUM>（而非通用规则的 <N>）以在清洗结果中区分"长 ID"与"小计数"
#: 顺序要求：必须排在 UUID / HEX 之后（UUID 避免纯数字分段被吃；HEX 先整体折叠
#:           16+ 位 hex 串，避免长数字运行破坏 hash 的整体识别）
_NUMERIC_ID_PATTERN: Pattern = re.compile(r"(?<!\d)\d{6,}(?!\d)")

#: 通用 ASCII 标识符（兜底规则）：同时含字母和数字的 token（顺序不限），或 ≥3 个连字符段的 token
#: 覆盖形态（生产样本）：
#:   - 集群名（含连字符）：lzjd-aqq01-game / moh-test3000 / lszz-newproduct-conf / codepanda-exp-rs（无数字、3 段）
#:   - 点分+连字符混合（Redis DTS）：10001-qq.3218migrate / qq.3218
#:   - 数字在前字母在后（Redis DTS）：10002-qq / 10002-qqmigrate
#: 保护词豁免（回调 _ascii_id_repl，整词精确命中 PROTECTED_TOKENS 才豁免）：
#:   场景：proxy_install.py "Proxy-004-{}-写入元数据" —— "Proxy-004" 是模板字面量（角色 +
#:         步骤序号），旧版被折成 <NAME>，产出 "<NAME><IP>-写入元数据"，丢失 Proxy 角色，
#:         LLM 把它并入 Redis 的 "<IP>-[<PORT>]-写入元数据"（proxy_install / redis_install
#:         两个不同动作混桶，生产 REDIS_CLUSTER_APPLY 约 39% 样本污染）
#:   修正后："Proxy-004" 保留，步骤序号再由通用数字规则折叠 → "Proxy-<N>-<IP>-写入元数据"
#:   只做整词判定，**不做切段判定**（与紧贴位规则不同）：集群名常含 redis / mongodb /
#:   proxy 等语义段（如 redis-test01），切段豁免会让集群名整体泄漏
#: 设计说明（分层策略）：
#:   - "身份/地址类" token 折叠（指哪台机器/哪个集群，不改变动作本身的耗时特征）；
#:     "对象数量"类计数与"等待时长"类数字统一由末位的 _GENERAL_NUM_PATTERN 折叠
#:   - 混合分支用两个 lookahead 断言 "含字母" 且 "含数字"，与出现顺序无关
#:   - 纯字母单词（无数字、连字符段 < 3）不折叠，避免误伤语义词（Redis-、node-、exec 等前缀）
#:   - 已知取舍：MySQL-8.0 类 "产品-版本" token 会被折叠；utf8/sha256 等含数字英文词也会折叠
#:     —— 词表有限，最多产生几个固定类别；MySQL 重跑后若需保留版本语义，
#:     再加 <VERSION> 规则前置保护即可
#: 顺序要求：必须排在 _GENERAL_NUM_PATTERN 之前 —— 先把 "MySQL-8.0" 等字母数字混合
#:           token 整体折成 <NAME>（保留词形），剩余纯数字才交给通用规则；
#:           等前面规则把 IP/端口/域名/路径替换成占位符后再兜底，否则会先吃掉域名与
#:           IP 列表；占位符本身（<IP>/<PORT> 等）不含数字且无 3 段连字符结构，
#:           不会被本规则二次匹配
_ASCII_ID_PATTERN: Pattern = re.compile(
    r"(?<![A-Za-z0-9_.-])"
    r"(?:(?=[A-Za-z0-9_.-]*\d)(?=[A-Za-z0-9_.-]*[A-Za-z])[A-Za-z0-9_.-]+"
    r"|[A-Za-z0-9_.]+(?:-[A-Za-z0-9_.]+){2,})"
    r"(?![A-Za-z0-9_.-])"
)


#: "资源名:[成员列表]"位的标签 → <NAME>
#: 场景：backup.py "act_name": _("{}:[{}:{}]".format(rs.set_name, exec_ip, port))
#:       —— 冒号前是副本集名（漂移参数），方括号内是 ip:port
#: 设计说明：":[ 组合在 dbm 全部 act_name 模板中仅此一形态（资源名:成员列表），
#:           标签位永远是资源名而非语义词，可安全折叠；
#:           与 ASCII 兜底结果一致 —— 含数字的 set_name（yxwd-iwx-s8）由 ASCII
#:           先折成 <NAME>，纯字母 1~2 段（yxwd-iwx）由本规则兜住，两者收敛同形
#: 边界说明：已生成的占位符以 '>' 结尾（如 <NAME>:[），字符集不含 '>'，不会二次匹配；
#:           '恢复全量备份数据[<IP>]' 这类中文紧贴 '[' 的形态无冒号，不受影响
#: 顺序要求：排在 ASCII 兜底之后（含数字 token 先由 ASCII 折叠）、通用数字折叠之前
_COLON_BRACKET_LABEL_PATTERN: Pattern = re.compile(r"[A-Za-z0-9_.-]+(?=:\[)")

#: 冒号后"标签:参数"位 → :<NAME>
#: 场景：历史编排格式（存量 flow 数据，现行代码已无此模板）：
#:       "exec:{cluster}({ip}:{port})" —— 冒号后是集群名，纯字母 1~2 段时
#:       ASCII 兜底（无数字）与中文-参数规则（无中文）均不命中，造成泄漏
#: 安全性（全部现行模板审计，冒号后接字母的只有集群名）：
#:   - "MongoDB-cluster_id:21046105" / "修改meta-port:27017" —— 冒号后是数字，不命中
#:   - "二次确认 maxmemory-policy: {domain}" —— 域名先由规则1折成 <DOMAIN>，':' 后是 '<'，不命中
#:   - "prepare_instance_info:8 ip" —— 冒号计数规则（规则6）先行折成 :<N>，不命中
#:   - "yxwd-iwx:[...]" —— ':' 后是 '['，不命中（由 _COLON_BRACKET_LABEL_PATTERN 处理）
#:   - 已生成占位符（<IP>:<PORT> 等）':' 后是 '<'，天然不命中
#: 收敛性：含数字的 "exec:moh-test3000" 由 ASCII 先折成 <NAME>，本规则输出同形
#: 顺序要求：排在 ASCII 兜底之后（含数字 token 先折，避免双重处理）、通用数字折叠之前
#: 保护词豁免（回调 _colon_param_repl，整词精确命中 PROTECTED_TOKENS 才豁免）：
#:   背景：安全性分析仅审计了"冒号后接字母的现行模板只有集群名"，但未覆盖冒号后接
#:   角色/语义词字面量的模板——如 "下发介质: db-actuator"、"安装: Proxy" / "安装: Redis"、
#:   "role: master" / "role: slave"。若无豁免，这些模板字面量会被整体折成 ":<NAME>"，
#:   与 Prompt 判断准则第 3 条"执行角色一致"冲突（Proxy/Redis、master/slave 是必须保留
#:   区分的角色标识，不是漂移参数）
#:   豁免策略与 _ascii_id_repl 一致（只做整词判定，不做切段判定）：冒号后主要是集群名，
#:   集群名常含语义段（如 redis-test01 的 "redis"），切段豁免会让集群名整体泄漏；
#:   "db-actuator" / "master" / "slave" / "Proxy" / "Redis" 等模板字面量整词命中词表才豁免
_COLON_PARAM_PATTERN: Pattern = re.compile(r":\s*[A-Za-z][A-Za-z0-9_.-]*")


def _colon_param_repl(match: re.Match) -> str:
    """冒号后参数位回调替换：整词命中保护词表则豁免（保留原文，含冒号与空白），否则折叠为 :<NAME>。

    与 _ascii_id_repl 策略一致，详见 _COLON_PARAM_PATTERN 上方"保护词豁免"注释。
    """
    token = match.group(0)
    value = token.split(":", 1)[1].strip()
    core = value.strip("-_.")
    if core and core.lower() in PROTECTED_TOKENS:
        return token
    return ":<NAME>"


#: ---- 中文紧贴位折叠 + 保护词表 ------------------------------------------------
#: 背景：节点名存在 "中文+集群名（零分隔符紧贴）" 形态（如
#:       "MongoDB--添加复制集{set_id}关系到meta"），集群名与语义词（backup-client /
#:       system / meta 等）形状完全同构，纯形状规则无信号区分。
#: 方案：以 act_name 模板字面量为 ground truth 生成保护词表 —— 模板中写死的英文
#:       必为语义词（变量永远经 {} 注入，不会沉淀为字面量）；紧贴位命中保护表则豁免，
#:       否则折叠为 <NAME>。漏折方向安全（仅回到不合并现状），误折方向污染且不可逆。
#: 生成（只增不减；删除词条须先跑 before/after 模拟确认无误折历史）：
#:       python scripts/extract_protected_tokens.py --out scripts/tokens.txt --csv scripts/prov.csv
#: 上线前验证：python manage.py shell < scripts/simulate_tight_fold.py（存量分组模拟，三断言
#:       须全过：复制集收敛成立 / 无污染合并组 / 保护词零误折）
_PROTECTED_TOKEN_SEED: Tuple[str, ...] = (
    "account",
    "actuator",
    "actuator_riak",
    "all",
    "alwayson",
    "api",
    "app",
    "app_setting",
    "appdba",
    "appmonitor",
    "backend",
    "backup",
    "backup-client",
    "backup_client",
    "backup_id",
    "backup_ids",
    "balancer",
    "baselinedisk",
    "be",
    "binlog",
    "bk_cloud_id",
    "bkdbmon",
    "bklog",
    "bookie",
    "bookkeeper",
    "broker",
    "bucket_type",
    "cc",
    "checksum",
    "clb",
    "client",
    "clone",
    "cluster",
    "cluster_module",
    "cmdb",
    "collation",
    "config.system.sessions",
    "configdb",
    "connecting",
    "controller",
    "create",
    "ctl",
    "dataguard",
    "datanode",
    "db",
    "db-actor",
    "db-actuator",
    "db_actuator",
    "db_meta",
    "dba",
    "dbactuator",
    "dbacuator",
    "dbconfig",
    "dbha",
    "dbha-v2",
    "dbm",
    "dbmeta",
    "dbmon",
    "dbtools",
    "ddl",
    "default_node",
    "disable",
    "disk",
    "disk_name",
    "dn",
    "dns",
    "domain",
    "doris",
    "dorisbe",
    "dorisfe",
    "dorisobserver",
    "dr",
    "drop",
    "drop-fe",
    "drop-observer",
    "dts",
    "dts_server",
    "enable",
    "es",
    "etc",
    "exclude",
    "exec",
    "exported_data",
    "exporter",
    "failover",
    "fcv",
    "fe",
    "fix_service_status",
    "flashback",
    "follower",
    "forget",
    "gcs",
    "gh-ost",
    "global",
    "grant",
    "gse",
    "haproxy",
    "hdfs",
    "hello",
    "helper",
    "hosts",
    "id",
    "include",
    "influxdb",
    "info",
    "instance",
    "io",
    "ip",
    "ips",
    "iptables",
    "is_standby",
    "jn",
    "job",
    "jobs",
    "journalnode",
    "json",
    "kafka",
    "kafkabroker",
    "kafkauser",
    "key",
    "kibana",
    "kill",
    "l5agent",
    "ledger",
    "linkserver",
    "machine",
    "manager",
    "master",
    "maxmemory",
    "maxmemory-policy",
    "mcp",
    "meet",
    "meta",
    "meta-port",
    "metadata",
    "mg-checkemptydata",
    "mg-downloadbackup",
    "mg-fetchbackuprecords",
    "mg-import",
    "mg-pitrrestore",
    "mg-prepare",
    "mg-rebuild",
    "mg-restartasstandalone",
    "mg-rsremoveothers",
    "mg-sendmedia",
    "mg-startmongod",
    "mg-startmongos",
    "mg-stopdbmon",
    "mg-stopmongod",
    "mg-stopmongos",
    "migrate",
    "mins",
    "mirroring",
    "module",
    "mongod",
    "mongodb",
    "mongodb--cluster",
    "mongodb--mongos",
    "mongodb-clb",
    "mongodb-cluster_id",
    "mongodb-gse",
    "mongodb-meta",
    "mongodb-mongod",
    "mongodb-mongos",
    "mongodb-rs",
    "mongos",
    "my.cnf",
    "mydumper",
    "mysql",
    "nameserver",
    "namespace",
    "new",
    "new_master",
    "new_slave",
    "newslave",
    "nginx",
    "ngnix",
    "nn",
    "nn1",
    "nn2",
    "no",
    "node",
    "nodes",
    "nosql",
    "observer",
    "offline",
    "old_master",
    "old_slave",
    "oldslave",
    "on",
    "online",
    "oracle",
    "oracle-sql",
    "os",
    "partition",
    "payload",
    "peer",
    "perl",
    "polairs",
    "polaris",
    "predixy",
    "preinstall",
    "primary",
    "probe",
    "proxy",
    "proxy-001",
    "proxy-002",
    "proxy-003",
    "proxy-004",
    "proxy-005",
    "proxys",
    "pulsar",
    "pulsar-broker",
    "pulsar_manager",
    "qdrant",
    "read_only",
    "readonly",
    "rebalance",
    "reblance",
    "redis",
    "redis-301",
    "redis-302",
    "refresh",
    "relay",
    "reload",
    "remote",
    "remotedb",
    "remotedr",
    "remove",
    "rename",
    "repl",
    "replicaset",
    "reset",
    "reshape",
    "resolv.conf",
    "restoring",
    "rewrite",
    "riak",
    "rman",
    "rocksdb",
    "rs",
    "running",
    "sa",
    "sbind_entry",
    "server_id",
    "servers",
    "service_status_check",
    "set",
    "shard",
    "shards",
    "slave",
    "slave-read-only",
    "slaveof",
    "slots",
    "source",
    "sourcedown",
    "spider",
    "spider_ctl",
    "spider_slave",
    "sql",
    "sqlserver",
    "sst",
    "standby",
    "start",
    "status",
    "stop",
    "storageinstance",
    "storageinstance_bind_entry",
    "supervisor",
    "surrealdb",
    "system",
    "target",
    "task",
    "tbinlogdumper",
    "tdbctl",
    "telegraf",
    "temp",
    "tendbha",
    "ticketid",
    "tlinux4",
    "tnsnames",
    "token",
    "tokudb",
    "toolkit",
    "twemproxy",
    "udns",
    "unavailable",
    "upgrade",
    "user",
    "users",
    "v2",
    "version",
    "victoriametrics",
    "vm",
    "vminsert",
    "vmselect",
    "vmstorage",
    "webui",
    "weight",
    "worker",
    "zk",
    "zkfc",
    "zookeeper",
)

#: 运行时保护词表：种子词 + 各词按 -_. 切段展开（"backup-client" 同时提供
#: backup / client 段，配合紧贴替换的切段判定，覆盖合成词捕获形态）
PROTECTED_TOKENS: FrozenSet[str] = frozenset(
    _PROTECTED_TOKEN_SEED
    + tuple(seg for word in _PROTECTED_TOKEN_SEED for seg in re.split(r"[-_.]", word) if len(seg) >= 2)
)

#: 中文邻接参数位（三形态合一）：中文后以「零分隔 / 连字符 / 空格」三种方式跟随的
#: ASCII 标识符 → <NAME>。历史为三条独立规则（_TIGHT_CN_TOKEN / _CN_ACTION_PARAM /
#: _CN_SPACED_PARAM），匹配位互斥（紧随中文的字符分别是字母 / '-' / 空格），语义等价合并。
#: 对应三类生产模板：
#:   A. 紧贴位（零分隔）："添加复制集{set_id}关系到meta"（MongoDB 安装，set_id 紧贴注入）
#:   B. 连字符位："全员就绪检查-{cluster}"（中文 + '-' + ASCII 参数）
#:   C. 空格位（右锚两种形态，锚定信号必须命中其一，防行尾语义词误折）：
#:      C1 中文锚："集群切换完成,写入 {cluster} 的元信息" / "屏蔽集群 {cluster} 告警{N}小时"
#:         （参数右侧是「空格+中文」）
#:      C2 保护词锚："屏蔽集群 {cluster} spider节点告警{N}小时"（TENDBCLUSTER_LOCAL_UPGRADE /
#:         add_alarm_shield）—— 参数右侧是「空格+语义词」（模板字面量 ∈ PROTECTED_TOKENS）；
#:         名首规则 A 形态（"{参数} {语义词}"）的句中镜像：锚整词命中词表才折，锚 token
#:         被 pattern 消费后须原样回吐
#:         （131 万节点全量验证：仅命中 3 处目标集群名、零误折）
#: 三分支豁免策略（逐分支保留，勿统一）：
#:   - A 紧贴：切段豁免（任一段命中保护词即整词豁免）—— 紧贴形态与语义词最同构，最宽松
#:   - B 连字符：**曾设计为无豁免**（'-' 视为强参数信号），但 doris 编排模板审计发现
#:     反例——"集群元数据更新-drop-fe" / "集群元数据更新-drop-observer" /
#:     "集群元数据更新-退役-BE"（doris_base_flow.py:376,396、doris_replace_flow.py:325,565）
#:     均是模板字面量（动作本身，非注入参数），旧版把它们统一折成 "更新<NAME>"，
#:     不同的 drop-fe / drop-observer / 退役-BE 被错误合并为同一类别，与"执行角色/
#:     动作一致才可合并"的核心原则相悖。改为与紧贴位一致的整词/切段豁免判定——
#:     "drop-fe"/"drop-observer" 整词命中保护词表（_PROTECTED_TOKEN_SEED 已收录）豁免，
#:     "退役-BE" 中的 "be" 切段命中词表豁免；真正的集群名参数（无保护词段）维持原折叠行为
#:   - C 空格：整词豁免（不切段）—— 集群名常含语义段（bk-itsm 的 bk），切段会漏折；
#:     两侧空格原样保留（避免与既有空格形态分裂）
#: 不覆盖：名首 token（前一字符非中文，由 _NAMEHEAD_PARAM_PATTERN 处理）、
#:   已生成占位符（'<' 非字母，天然不命中）
#: 顺序要求：排在 ASCII 兜底之后（含数字 / 3+ 段 token 先折成 <NAME>，本规则只兜纯字母
#:   1~2 段漏网）、与名首 / 冒号位规则顺序无关（匹配位互不相交）、通用数字折叠之前
_CN_PARAM_SLOT_PATTERN: Pattern = re.compile(
    r"(?<=[\u4e00-\u9fff])"
    r"(?:(?P<sp1>\s+)(?P<sp_token>[A-Za-z][A-Za-z0-9_.-]*)(?P<sp2>\s+)"
    r"(?:(?=[\u4e00-\u9fff])|(?P<sp_anchor>[A-Za-z][A-Za-z0-9_.-]*))"
    r"|-\s*(?P<hy_token>[A-Za-z][A-Za-z0-9_.-]*)"
    r"|(?P<tight_token>[A-Za-z][A-Za-z0-9_.-]{1,63}))"
)


def _cn_param_slot_repl(match: re.Match) -> str:
    """中文邻接参数位回调：按分隔符分支分派，豁免策略逐分支保留（见 pattern 注释）。"""
    if match.group("sp_token") is not None:
        # 空格位：整词豁免（不切段），两侧空格原样保留；右锚为中文或保护词语义词
        core = match.group("sp_token").strip("-_.")
        if core and core.lower() in PROTECTED_TOKENS:
            return match.group(0)
        anchor = match.group("sp_anchor")
        if anchor is not None:
            # C2 保护词锚：锚整词命中词表才证明左侧 token 是注入参数（名首 A 形态句中镜像）；
            # 锚 token 已被 pattern 消费，须原样回吐；锚非词表词则整体保留（宁漏勿误）
            if anchor.strip("-_.").lower() in PROTECTED_TOKENS:
                return f"{match.group('sp1')}<NAME>{match.group('sp2')}{anchor}"
            return match.group(0)
        # C1 中文锚：参数右侧为中文，直接折
        return f"{match.group('sp1')}<NAME>{match.group('sp2')}"
    if match.group("hy_token") is not None:
        # 连字符位：与紧贴位一致的整词/切段豁免判定（见上方 B 分支注释的反例修正）；
        # 命中保护词则连字符与 token 原样回吐，否则连字符消费不回补，折叠为 <NAME>
        token = match.group("hy_token")
        core = token.strip("-_.")
        if core:
            low = core.lower()
            if low in PROTECTED_TOKENS or any(
                seg in PROTECTED_TOKENS for seg in re.split(r"[-_.]", low) if len(seg) >= 2
            ):
                return match.group(0)
        return "<NAME>"
    # 紧贴位：切段豁免（最宽松；剥首尾分隔残片，与 extract_protected_tokens.py 提取端对齐）
    token = match.group("tight_token")
    core = token.strip("-_.")
    if not core:
        return token
    low = core.lower()
    if low in PROTECTED_TOKENS:
        return token
    segs = [seg for seg in re.split(r"[-_.]", low) if len(seg) >= 2]
    if any(seg in PROTECTED_TOKENS for seg in segs):
        return token
    return "<NAME>"


def _ascii_id_repl(match: re.Match) -> str:
    """ASCII 兜底回调替换：整词命中保护词表则豁免，其余折叠为 <NAME>。

    与 _tight_cn_token_repl 的差异：只做整词判定，不做切段判定 ——
    ASCII 兜底的主要对象是集群名，集群名常含语义段（redis-test01 / mongodb-xxx-01），
    切段豁免会让集群名泄漏；整词命中（Proxy-004 / tlinux4 / slave-read-only）必为模板字面量。
    """
    token = match.group(0)
    core = token.strip("-_.")
    if core and core.lower() in PROTECTED_TOKENS:
        return token
    return "<NAME>"


#: 名首参数位（两种锚定形态，名首 token 折叠为 <NAME>）：
#:   A. ASCII 语义词锚（"{cluster} 语义词" 模板）：redis_cluster_data_copy.py 的
#:      "{} backend下发介质" / "{} proxys下发介质" —— 集群名占名首位，纯字母 1~2 段时
#:      ASCII 兜底（无数字）与中文邻接规则（无中文前缀）均不命中 → 每个集群一个类别
#:      （REDIS_DTS_ONLINE_SWITCH 100+ 类）
#:      判定信号（词表锚定）：第二 token 必须是保护词表词（backend/proxys 等模板
#:      语义词），证明名首 token 是注入的变量参数
#:   B. 中文动作锚（"{user} 中文动作" 模板）：authorize_rules_v2 的 "{} 进行授权"
#:      .format(user) —— 用户名注入名首，后跟空格+中文动作；A 形态（第二 token 非
#:      ASCII）与中文邻接空格位（名首前无中文）均不命中 → 每个用户一个类别
#:      （MYSQL_AUTHORIZE_RULES 实测 126 类 / MYSQL_OPEN_AREA 37 类）
#:      判定信号（头词锚定）：PROTECTED_TOKENS 由 act_name 模板字面量生成 —— 名首
#:      字面词必在表内（如 "MySQL 升级"），注入变量必不在 → 名首 token 整词命中
#:      词表则豁免，否则折叠
#: 反例（全部安全）：
#:   - "redis dts发起任务..." —— 名首 redis ∈ 保护词表，豁免
#:   - "Initial configuration" —— 第二 token 非词表词且非中文，不命中
#:   - "Get <PATH>: <IP>" —— 第二 token 已是占位符（'<' 非字母），不命中
#:   - "create temp job account" —— 第二 token 为 ASCII 但非词表词、后随非中文，
#:     两形态均不命中，原样保留
#: 收敛性：含数字集群名（moh-test3000 ...）已由 ASCII 兜底先折成 <NAME>，
#:       本规则输出同形 "<NAME> backend下发介质" / "<NAME> 进行授权"
#: 验证：127165 节点全量模拟仅命中 X 进行授权 类用户名、保护词零误折
#:       （scripts/simulate_namehead_cn.py）
#: 顺序要求：排在 ASCII 兜底与中文邻接位之后（含数字 token 先折）、通用数字折叠之前
_NAMEHEAD_PARAM_PATTERN: Pattern = re.compile(
    r"^([A-Za-z][A-Za-z0-9_.-]*)(\s+)(?:([A-Za-z][A-Za-z0-9_.-]*)|(?=[\u4e00-\u9fff]))"
)


def _namehead_param_repl(match: re.Match) -> str:
    """名首参数位回调替换：按锚定形态分派，名首 token 折叠为 <NAME>。"""
    head, sep, anchor = match.group(1), match.group(2), match.group(3)
    if head.strip("-_.").lower() in PROTECTED_TOKENS:
        return match.group(0)
    if anchor is not None:
        # A. ASCII 语义词锚：锚是词表词才证明名首是注入参数
        if anchor.lower() in PROTECTED_TOKENS:
            return f"<NAME>{sep}{anchor}"
        return match.group(0)
    # B. 中文动作锚：名首非词表词即注入变量（用户名/集群名）
    return f"<NAME>{sep}"


#: 通用数字折叠（最终兜底）：所有剩余数字串（连同两侧空白）统一折叠为 <N>
#: 覆盖形态（生产样本）：
#:   - 尾部序号："MongoDB-介质下发 1" / "MongoDB-介质下发1" → "MongoDB-介质下发<N>"
#:   - 括号计数："MongoDB-介质下发(22)" → "MongoDB-介质下发(<N>)"
#:   - 中文计数："准备实例信息(共8个IP)" → "准备实例信息(共<N>个IP)"
#:   - 中缀计数："安装 3 个实例" → "安装<N>个实例"、"扩容2分片" → "扩容<N>分片"、
#:     "下发-12-执行" → "下发-<N>-执行"
#:   - 等待时长："等待60秒" → "等待<N>秒"（等待类节点无统计意义，不做保护，
#:     详见上方"数字统一折叠"设计原则）
#: 设计说明：\s* 吸收数字两侧空白，保证 "下发 1" 与 "下发1" 折叠后同为 "下发<N>"，
#:           不会因空格差异分裂类别
#: 顺序要求：必须排在最后 —— 所有结构化规则与 ASCII 兜底完成后，剩余的纯数字
#:           才由本规则统一处理；此时全部占位符（<IP>/<PORT>/<NUM> 等）已生成且不含数字，
#:           不会被二次匹配
_GENERAL_NUM_PATTERN: Pattern = re.compile(r"\s*\d+\s*")

#: =============================================================================
#: 列表基数归一（通用原则）
#: -----------------------------------------------------------------------------
#: 设计原则（重要）：
#:   - 实体个数（1 个 IP / N 个 IP、1 个端口 / N 个端口、1 个集群 / N 个集群）是
#:     数量参数，与 "动作是什么" 无关 → 一律折回**单数占位符**，不设 *_LIST 类占位符
#:   - 旧版对 IP / 端口 / 长 ID 各造一套 "≥2 才折成 <X_LIST>" 的规则，域名 / NAME
#:     则完全无列表规则 —— 同一模板因渲染个数不同裂成 2~N 个类别，靠 LLM 碰运气合并
#:   - 归一放在全部占位符生成之后统一处理，对所有占位符类型一视同仁
#: 不合并的情形（语义差异，非基数差异）：
#:   - "<IP>-><IP>" / "<IP>-<IP>"（源 → 目标）：分隔符 '-' / '->' 不在列表分隔符集内
#:   - "<IP>" vs "<IP>:<PORT>"（机器级 vs 实例级）：反向引用只合并完全相同的单元
#:   - "ips:<IP>" vs "[<IP>]"（不同模板字面量的容器形态）：容器符号保留
#: =============================================================================

#: 列表分隔符：英文/中文逗号、英文/中文分号、顿号 + 两侧可选空白
_LIST_SEP: str = r"\s*[,，;；、]\s*"

#: 列表单元：任意占位符（<IP> / <DOMAIN> / <NAME> / <NUM> / <N/M> ...），可选后缀 :<PORT>
_LIST_UNIT: str = r"<[A-Z_/]+>(?::<PORT>)?"

#: 引号包裹的占位符 → 去引号（形如 '<IP>'、"<DOMAIN>"、'<IP>:<PORT>'）
#: 场景：str(list) / json.dumps(list) 把 repr 原样拼进 name
#: 旧版只处理单引号 '<IP>'，'<IP>:<PORT>' / 双引号 / 其它占位符均残留引号，列表无法合并
_QUOTED_PLACEHOLDER_PATTERN: Pattern = re.compile(rf"(['\"])\s*({_LIST_UNIT})\s*\1")

#: 长 ID 混排列表（含至少一个 <NUM>，其余为通用数字产物 <N>）→ <NUM>
#: 场景：redis_cluster_version_update_online.py "cluster:{} 域名指向修改"
#:       str(cluster_ids) 中混入不足 6 位的短 ID，通用规则折成 <N>
#: 纯 <N> 列表交给下方同类合并处理（折成 <N>）
_NUM_MIXED_LIST_PATTERN: Pattern = re.compile(rf"(?:<NUM>|<N>)(?:{_LIST_SEP}(?:<NUM>|<N>))+")


def _num_mixed_list_repl(match: re.Match) -> str:
    """含 <NUM> 的数字混排列表折成 <NUM>；不含 <NUM> 的原样返回，交给同类合并。"""
    text = match.group(0)
    return "<NUM>" if "<NUM>" in text else text


#: 同类占位符列表 → 单个占位符（"<X>,<X>,<X>" → "<X>"）
#: 右边界 (?!:<)：防止 "<IP>,<IP>:<PORT>" 混排时后一单元只被匹配一半（"<IP>" 部分），
#:               误合并成 "<IP>:<PORT>"
_PLACEHOLDER_LIST_PATTERN: Pattern = re.compile(rf"({_LIST_UNIT})(?:{_LIST_SEP}\1(?!:<))+")

#: 空白分隔的 IP 列表 → 单个（"<IP> <IP>" → "<IP>"）
#: 仅对 IP 类开放：Golang strings.Join(ips, " ") 等拼接形态；<NAME> 等若按空白合并
#: 易误伤 "<NAME> mysql" 这类 "参数 + 语义词" 形态
_IP_WS_LIST_PATTERN: Pattern = re.compile(r"(<IP>(?::<PORT>)?)(?:[ \t\u3000]+\1(?!:<))+")

#: 通用清洗规则表：(pattern, placeholder)；按顺序应用
#: 顺序说明（分层策略：结构化占位符 → 独立 token → 通用兜底 → 列表基数归一）：
#:   1. 先替换集群域名 → <DOMAIN>（域名结构最独特，先吃掉避免被 IP 规则拆错/被兜底规则吃掉），
#:      紧接着删除截断的域名列表残片（见 _CLUSTER_DOMAIN_TRUNCATED_PATTERN）
#:   2. 替换中文批次序号 第N批 → 第<N>批（中文上下文，越早越不易被 ASCII 规则干扰）
#:   3. 替换省略号 IP 区间 → <IP>（必须早于单 IP：首尾 IP 两侧粘连 '.'，
#:       单 IP 规则的点严格断言无法整体识别本形态，先保形态完整）
#:   4. 再替换 IP → <IP>（避免后续规则误伤）
#:   5. 再替换文件路径 → <PATH>（必须早于 HASH / PORT / N-M 对：路径里可能内嵌 hex 子目录、数字段与 '/'）
#:   6. 再替换 N/M 计数器对 → <N/M>（晚于路径；早于端口，避免与端口数字混淆）
#:   7. 替换冒号计数 ":N ip" → ":<N> ip"（唯一保留的计数特例，必须早于端口规则，
#:       否则 ":12 ip" 被端口规则吃成 ":<PORT> ip" 与 ":8 ip" 分裂成两个类别，
#:       见 _COLON_COUNT_PATTERN 注释）
#:   8. 再替换 ISO 时间戳 → <TS>（必须早于端口规则：否则时间部分 dd:dd:dd 先被端口规则
#:       吃成 <PORT>，TS 永远匹配不到完整形态，日期部分存活导致每天泄漏一个新类别）
#:   9. 再替换端口 → :<PORT> / [<PORT>]（含 1~65535 值域校验 + 参数后缀边界，见
#:      _COLON_PORT_PATTERN 注释；单个 / 列表 / 被截断列表统一折成单数，截断形态先行）
#:   10. 再替换 UUID → <UUID>（必须早于 HASH / NUM：避免分段被吃）
#:   11. 再替换 hex → <HASH>（必须早于 NUM：32 位 MD5 中含 ≥6 位连续数字段的概率约 80%，
#:       若 NUM 先行会吃掉 hash 内部数字段，剩余字母片段不足 16 位无法整体折叠，
#:       每个 hash 泄漏成唯一类别）
#:   12. 再替换长数字 ID → <NUM>（晚于 UUID / HEX；兜住 cluster_id / 紧凑时间戳）
#:   13. 通用 ASCII 标识符 → <NAME> 兜底（占位符先生成，且避免先吃域名/IP；
#:       字母数字混合 token 在此整体折叠，保留词形；保护词整词豁免，见 _ascii_id_repl）
#:   14. 中文邻接参数位（紧贴 / 连字符 / 空格三形态合一）→ <NAME>
#:       （保护词豁免，豁免策略逐分支保留，见 _CN_PARAM_SLOT_PATTERN / _cn_param_slot_repl 注释）
#:   15. 名首参数位（ASCII 语义词锚 / 中文动作锚两形态）→ <NAME>
#:       （"{cluster} 语义词" / "{user} 进行授权" 模板，见 _NAMEHEAD_PARAM_PATTERN 注释）
#:   16. "资源名:[成员列表]"标签位 / 冒号后参数位 → <NAME> / :<NAME>
#:       （见 _COLON_BRACKET_LABEL_PATTERN / _COLON_PARAM_PATTERN 注释）
#:   17. 通用数字折叠 → <N>（所有剩余纯数字统一兜底，见 _GENERAL_NUM_PATTERN 注释）
#:   18. 列表基数归一（必须最后：此时全部占位符含 <NAME> / <N> 均已生成）：
#:       去引号 → 长 ID 混排折 <NUM> → 同类占位符列表折单个 → 空白分隔 IP 列表折单个
NAME_CLEAN_RULES: List[Tuple[Pattern, Union[str, Callable[[re.Match], str]]]] = [
    (_CLUSTER_DOMAIN_PATTERN, "<DOMAIN>"),
    (_CLUSTER_DOMAIN_TRUNCATED_PATTERN, ""),
    (_CN_BATCH_NO_PATTERN, "第<N>批"),
    (_IP_RANGE_ELLIPSIS_PATTERN, "<IP>"),
    (_IPV4_PATTERN, "<IP>"),
    (_WINDOWS_PATH_PATTERN, "<PATH>"),
    (_LINUX_PATH_PATTERN, "<PATH>"),
    (_BATCH_PAIR_PATTERN, "<N/M>"),
    (_COLON_COUNT_PATTERN, ":<N>"),
    (_ISO_TIMESTAMP_PATTERN, "<TS>"),
    (_COLON_PORT_PATTERN, ":<PORT>"),
    (_BRACKET_PORT_TRUNCATED_PATTERN, "[<PORT>]"),
    (_BRACKET_PORT_PATTERN, "[<PORT>]"),
    (_UUID_PATTERN, "<UUID>"),
    (_HEX_HASH_PATTERN, "<HASH>"),
    (_NUMERIC_ID_PATTERN, "<NUM>"),
    (_ASCII_ID_PATTERN, _ascii_id_repl),
    (_CN_PARAM_SLOT_PATTERN, _cn_param_slot_repl),
    (_NAMEHEAD_PARAM_PATTERN, _namehead_param_repl),
    (_COLON_BRACKET_LABEL_PATTERN, "<NAME>"),
    (_COLON_PARAM_PATTERN, _colon_param_repl),
    (_GENERAL_NUM_PATTERN, "<N>"),
    (_QUOTED_PLACEHOLDER_PATTERN, r"\2"),
    (_NUM_MIXED_LIST_PATTERN, _num_mixed_list_repl),
    (_PLACEHOLDER_LIST_PATTERN, r"\1"),
    (_IP_WS_LIST_PATTERN, r"\1"),
]

#: name 清洗前的最大处理长度；超长部分先截断，避免 LLM prompt 膨胀
#: 单位：字符；历史值 200 会把 30+ 端口的列表（约 210+ 字符）拦腰截断，闭合 ']'
#: 丢失导致端口列表规则失配（生产样本形如 "1.2.3.4-[30000, 30001, 30-写入元数据"，
#: 每台机器一个唯一类别，redis_db_meta 组件类别爆炸）。清洗后的 name 实际很短，
#: 截断只影响清洗前的正则匹配，1000 是安全上限
MAX_NAME_LENGTH_FOR_NORMALIZE: int = 1000

#: =============================================================================
#: 节点名国际化反查（I18nNameReverser，NameCleaner 正则清洗前执行）
#: -----------------------------------------------------------------------------
#: 背景：act_name 均为 _("中文模板").format(...)，单据在英文环境下渲染出英文节点名
#:       （如 "{}-{}-Write metadata"）。同一动作中英文各成一类，靠 LLM 碰运气合并
#:       （生产 REDIS_CLUSTER_APPLY / redis_db_meta：同样 13 个英文单据，
#:       "Create cluster metadata" 被合并，"Redis establishes master-slave metadata" 走 fallback）
#: 方案：用运行时英文翻译目录（.mo）反查：英文 msgstr → 中文 msgid，模板参数原样回填，
#:       反查后与中文环境的原始名完全一致，后续清洗 / alias 命中自然收敛，不经 LLM
#: 安全约束（宁漏勿误：漏查只是保持现状，错查会把不同动作并组）：
#:   - 只处理不含中文的节点名；中文名一律跳过
#:   - 同一英文译文对应多个中文 msgid（歧义）→ 不反查
#:   - 模板字面字母数 < I18N_TEMPLATE_MIN_LITERAL_LETTERS（过宽，如 "{}:{}"）→ 不参与
#:   - 多个模板同时命中时取字面最长者；并列且结果不同 → 不反查
#:   - 大小写不敏感（历史译文大小写改版，如 "write metadata" / "Write metadata"）
#: =============================================================================

#: 反查的源语言（Django 语言代码，读取 LOCALE_PATHS 下对应的翻译目录）
I18N_REVERSE_LANGUAGES: Tuple[str, ...] = ("en",)

#: 历史译文别名：英文译文（可含 {} 占位）→ 中文 msgid
#: 用途：.po 改版后存量 flow 中残留的旧译文，当前翻译目录已查不到
#: 维护：verify 脚本会列出"未反查的英文节点名"，确认后补到这里（优先级高于翻译目录）
I18N_LEGACY_ALIASES: Dict[str, str] = {
    # 当前译文为 "Redis creates master-slave metadata"
    "Redis establishes master-slave metadata": "redis建立主从 元数据",
}

#: 模板最少字面字母数（去掉占位符后的英文字母个数）；低于此值视为过宽模板，不参与反查
I18N_TEMPLATE_MIN_LITERAL_LETTERS: int = 6


# =============================================================================
# 二、name 归一化（NameNormalizer）行为阈值
# -----------------------------------------------------------------------------
# LLM 服务不可用时的降级行为与恢复手册（重要，运维必读）：
#
#   1. 单次调用失败（超时 / 解析失败）：
#      - 走 LLM_FALLBACK 分支：normalized_name = cleaned_name，needs_review=True
#      - 结果写入 FlowNodeNameAlias，供后续同 cleaned_name 直接命中缓存
#      - 影响范围：仅当条样本对应的 (tt, code, cleaned_name)
#
#   2. LLM 服务整体不可用（长时间维护 / AgentHandler 故障）：
#      - 每个"新出现的 cleaned_name"都会各成一类（normalized_name = cleaned_name）
#      - 基线桶（(tt, bk_biz_id, code, normalized_name)）膨胀，P95/P99 稳定性下降
#      - 已归一化过的旧样本不受影响（alias 表命中即返回，不触发 LLM）
#      - CATEGORIES_WARN_THRESHOLD / CATEGORIES_HARD_LIMIT 是最后一道安全网：
#        超阈值会打告警日志、触发熔断，避免无声膨胀
#
#   3. LLM 服务恢复后的处理策略：
#      - **重跑 rebuild / repair 不会自动纠正**：alias 表命中缓存直接返回旧的
#        LLM_FALLBACK 记录，不会重新触发 LLM。
#      - 正确恢复步骤（DBA 手动介入）：
#        step1. 定位受影响记录：
#               FlowNodeNameAlias.objects.filter(
#                   match_source='llm_fallback', manual_locked=False
#               )
#        step2. 清理这些记录（或按 tt/code 精细化清理）
#        step3. 触发 rebuild（全量）或 repair（业务级）重新归一化
#      - 若无法清理，DBA 也可对受影响记录逐条设置 manual_locked=True + 修正
#        normalized_name，走人工审阅通道兜底
#
#   4. 关于"主动关闭 LLM"开关的说明：
#      - 当前**不提供** DISABLE_LLM_NORMALIZE 之类的运维开关；理由：
#        a) 主动关闭 LLM 与"LLM 全局不可用"效果一致，均触发上述 (2) 的桶膨胀
#        b) 需要主动关闭的场景（LLM 长时维护），直接停用 flow_node_baseline
#           相关定时任务即可，避免污染 alias 表
#        c) manual_locked=True + 修正 normalized_name 已是 DBA 的强兜底通道
# =============================================================================

#: 单个 (ticket_type, code) 下已有 normalized_name 集合的**告警阈值**
#: 业务预期：受 flow 编排代码控制，同一 (tt, code) 的语义类别数应 ≤ 此值
#: 超过时打 warning 日志，提示可能是清洗规则漏了参数或 LLM 误判导致新桶爆炸
#: 依据：dbm 单个组件动作词表实测在 3~15 之间，30 是"合理上限的 2 倍余量"，
#:      为大型编排单据（如 MYSQL_HA_APPLY 等）预留缓冲，避免误报
CATEGORIES_WARN_THRESHOLD: int = 30

#: 单个 (ticket_type, code) 下已有 normalized_name 集合的**熔断上限**
#: 超过此值时抛 ValueError，避免把超大 prompt 丢给 LLM 导致成本 / 延迟失控
#: 触发熔断后需人工介入排查：清洗规则遗漏 / LLM 误判 / flow 编排异常膨胀
#: 依据：LLM prompt 稳态在 2K token 以内；100 条候选 × 平均 40 tokens 已达 4K 边界
CATEGORIES_HARD_LIMIT: int = 100

#: LLM 判定合并的最低置信度门槛：
#:   - confidence >= 此值：采纳合并（needs_review=False）
#:   - confidence <  此值：**拒绝合并**，走"新类别"路径（不再走"合并 + needs_review"）
#: 变更依据：
#:   - 旧策略 "合并 + needs_review" 会污染基线；一旦被合并到错误的 normalized_name，
#:     后续同 cleaned_name 会命中 alias 缓存持续吃错映射，纠正成本高
#:   - 拒绝合并只是多一个类别，最坏情况是 CATEGORIES_WARN_THRESHOLD 触发告警
#:     由 DBA 通过 manual_locked 人工介入，代价远小于污染基线
#: 阈值取 0.8：多次实测 confidence 分布，>=0.8 的判定错误率显著下降
LLM_LOW_CONFIDENCE_THRESHOLD: float = 0.8

#: 单次归一化处理的 LLM 调用超时（秒）；超时降级为"新类别"路径
#: 依据（2026-11 延迟基准实测，scripts/diagnose_llm_timeout.py live 模式）：
#:   - CONTROL 极小 prompt 基线 ~5s（链路健康）；真实 prompt 中位 10~13s、尾部 30s+
#:   - 延迟与 prompt 长度 / 类别数无关（2859字符/32类=10.2s，2026字符/3类=30.8s），
#:     同一 prompt 两次运行 16.2s → 32.6s —— 服务侧方差，非内容驱动
#:   - 旧值 20s 卡在延迟分布尾部 → ~10% 调用双次超时落 llm_fallback（stats 实测）
#:   取 45s：覆盖实测尾部（33s）+ 余量；与重试退避配合，单条最坏 ~100s，
#:   rebuild 单线程串行场景可接受
LLM_CALL_TIMEOUT_SECONDS: int = 45

#: LLM 调用重试退避（秒）：超时后先等待再重试
#: 依据：延迟方差源于服务侧突发拥塞，旧版立即重试大概率撞入同一慢窗口，
#:       双次超时才落 fallback；退避后重试大概率落入正常延迟段
LLM_CALL_RETRY_BACKOFF_SECONDS: int = 10

#: LLM 调用失败重试次数（不含首次调用）
#: 失败超过此次数后，走 LLM_FALLBACK 路径，normalized_name = cleaned_name
LLM_CALL_RETRY_TIMES: int = 1


# =============================================================================
# 三、基线聚合（BaselineAggregator）阈值
# =============================================================================

#: 判定基线可靠所需的最小样本数
#: 依据：统计学上 P95/P99 在 n<30 时抖动剧烈，30 是经验下限
BASELINE_MIN_RELIABLE_SAMPLES: int = 30

#: 分布形态判定阈值：stddev / mean 比值
#: - <= 0.5   → NARROW_UNIMODAL（窄单峰，均值高度可信）
#: - <= 2.0   → WIDE_UNIMODAL  （宽单峰，均值可参考）
#: - >  2.0   → HEAVY_TAILED   （重尾，均值失真，只信分位数）
DIST_NARROW_UNIMODAL_CV: float = 0.5
DIST_WIDE_UNIMODAL_CV: float = 2.0

#: 单条样本耗时上限（秒）；超过视为异常样本，不入基线
#: 依据：生产实测 p99 最大 ~2000s，取 24h 作为宽松上限，可容纳超长回档流程与合法长任务
SAMPLE_MAX_DURATION_SECONDS: int = 24 * 3600

#: 单条样本耗时下限（秒）；< SAMPLE_MIN_DURATION_SECONDS 视为时钟回拨或异常样本，进 reject 表
#: 依据：采集器对真实 delta 使用 math.ceil 向上取整，任何 > 0 的耗时最小都会被拉齐为 1 秒；
#:      因此正常样本恒 >= 1，只有 delta < 0（updated_at 早于 started_at，即时钟回拨）
#:      或 delta == 0 但被判定为异常场景，才会 < 1 命中下界过滤。
#: 说明：亚秒级真实节点（如 sqlserver_add_job_user 通常 0.2~0.6s）经 ceil 后 = 1s，正常入基线。
SAMPLE_MIN_DURATION_SECONDS: int = 1


# =============================================================================
# 四、样本采集（FlowSampleCollector）参数
# =============================================================================

#: FlowTree 迭代 chunk_size；平衡内存与 DB 往返次数
FLOW_TREE_ITER_CHUNK_SIZE: int = 100

#: FlowNode 迭代 chunk_size；单个 flow 下节点数一般 <200，500 已足够
FLOW_NODE_ITER_CHUNK_SIZE: int = 500

#: 存量任务默认按天切片处理，避免单次 SQL 拉取过大
STOCK_TASK_SLICE_DAYS: int = 1

#: 每日增量任务的默认回溯窗口（天）——首次运行且无水位时使用
INCREMENTAL_DEFAULT_LOOKBACK_DAYS: int = 1

#: 存量任务默认回溯天数（当 command 未指定 --since 时使用）
STOCK_DEFAULT_LOOKBACK_DAYS: int = 365

#: 组件 code 黑名单：这些是"人工暂停/等待确认"类节点，天然会有超长耗时（等 DBA/业务确认）。
#: 命中黑名单的节点：既不参与基线聚合，也不写入 reject 表（不属于"异常"，无需排查）。
#: - pause                        : 通用人工暂停节点
#: - pause_with_ticket_lock_check : 带单据锁校验的人工暂停节点
#: - sidecar_check_cluster_alarm_for_ai : 单据值守不做处理
#: - sidecar_check_node_duration_for_ai : 节点耗时值守 sidecar 自身，不参与基线
#: - mysql_dts_poll_confirm_alive : DTS 确认节点（待办 + 存活轮询，等人确认）
EXCLUDED_COMPONENT_CODES: frozenset = frozenset(
    {
        "pause",
        "pause_with_ticket_lock_check",
        "sidecar_check_cluster_alarm_for_ai",
        "sidecar_check_node_duration_for_ai",
        "mysql_dts_poll_confirm_alive",
    }
)

#: reject 样本批量落库的批大小；每积累这么多条 reject 记录就 flush 一次。
#: 依据：平衡内存占用与单次 INSERT 效率；单条 reject 记录约 <1KB，500 条约 500KB 可控。
REJECT_SAMPLE_FLUSH_BATCH_SIZE: int = 500


# =============================================================================
# 五、LLM prompt 模板
# -----------------------------------------------------------------------------
# 设计约束：
#   - prompt 里必须明确"输出 JSON 结构"与"判断准则"，减少解析失败
#   - 使用 {existing_categories} / {cleaned_name} 等占位符，由 NameNormalizer 填充
#   - 保持 prompt 尽可能短，避免 token 消耗
# =============================================================================

#: LLM 语义匹配 prompt 模板
#: 输入：ticket_type / component_code / cleaned_name(新) / existing_categories(已有归一化 name 列表)
#: 输出：严格 JSON，字段 matched / matched_name / reasoning / confidence
#:
#: 设计原则（重要）：
#:   - 归一化的目的是"耗时基线聚合"，而非"字面语义相似"
#:   - 只有【动词一致 且 宾语核心词一致 且 执行角色一致 且 耗时特征相同】才允许合并
#:     （执行角色：生产 REDIS_CLUSTER_AUTOFIX 中 Redis 各安装步骤被 LLM 并入同名 Proxy 步骤，
#:      5 个组件混桶；清洗层保留 Proxy 角色后仍需 prompt 明确禁止跨角色合并）
#:   - 该组件 code 的语义域已由外部 (ticket_type, component_code) 限定，
#:     LLM 只需在此域内判断；不需要泛化到跨组件的"意图相似"
#:   - 合并错误（假阳）会污染 P95/P99；拆分保守（假阴）只是多几个类别，代价小
LLM_NAME_MATCH_PROMPT = _(
    """你是 DBM 系统的运维专家，正在为流程节点耗时统计做名称归一化。

上下文：
- 单据类型：{ticket_type}
- 组件代码：{component_code}

已有的归一化名称（每个代表一个独立的运维动作）：
{existing_categories}

新出现的节点名称（已做过 IP / 端口 / 域名 / 哈希等参数化处理）：
"{cleaned_name}"

请判断上述新名称是否与已有的某个名称在【耗时基线聚合意义上是同一个动作】。
注意：这里判断的不是"字面语义相似"，而是"是否应聚合到同一个耗时分布"。

判断准则（严格遵循，任一不满足即视为不匹配）：

1. 动词一致
   - 动词不同一律不合并。
   - 例：'安装MySQL实例' vs '卸载MySQL实例' —— 不合并。
   - 例：'启动backup jobs' vs '禁用backup jobs' —— 不合并。

2. 宾语核心词一致（仅参数化差异可以忽略）
   - 宾语指向的"操作对象类型"必须一致；对象体量 / 内容不同一律不合并。
   - ✅ 可合并：'安装Sqlserver实例:<IP>' 与 '安装Sqlserver实例' —— 仅参数差异。
   - ✅ 可合并：'恢复全量备份数据[<IP>]' 与 '恢复全量备份数据[<IP>:<PORT>]' —— 仅参数差异。
   - ✅ 可合并：宾语为**同一技术对象的拼写 / 缩写 / 中英文变体** —— 分隔符差异
        （连字符 / 下划线 / 空格 / 无分隔）、少量字母省略、中英互译，不改变对象本身：
        actuator / dbactuator / db-actuator / db-actor / 执行器 同指 DBM 执行器二进制，
        故 '下发 actuator'、'下发 dbactuator'、'下发db-actor到节点<IP>' 应合并为同一动作。
        判定方法：剥去 - _ 与空格后核心字母基本重合（db-actor 是 db-actuator 的缩写），
        或为常见中英互译（执行器=actuator、备份客户端=backup-client）。
        注意：变体规则只限"确定是同一对象"；不同对象（如 SQL 文件 vs 执行器）仍不合并。
   - ❌ 不合并：'下发db-actuator介质' 与 '下发SQL文件'
        —— 前者是几十 MB 的固定执行器二进制，后者是用户 SQL 文本（可能几百 MB 至 GB），
           传输体量与耗时特征差异巨大。
   - ❌ 不合并：'下发执行器' 与 '下发SQL文件' —— 传输对象类型不同。
   - ❌ 不合并：'初始化配置' 与 '初始化数据库' —— 对象类型不同，耗时量级不同。
   - ❌ 不合并：'克隆Users' / '克隆Jobs' / '克隆LinkServer' —— 各自是独立对象类型。

3. 执行角色一致
   - 名称中标明的执行角色（Proxy / Redis / master / slave / spider / remote 等）不同，
     即使动词、宾语完全相同也不合并 —— 不同角色的机器安装 / 下发 / 写入的内容不同。
   - 一方标明了角色、另一方没有标明，同样视为角色不同，不合并。
   - ❌ 不合并：'Proxy-<N>-<IP>-初始化机器' 与 'Redis-<IP>-初始化机器'。
   - ❌ 不合并：'Proxy-<N>-<IP>-写入元数据' 与 '<IP>-[<PORT>]-写入元数据'（后者是存储实例）。
   - ❌ 不合并：'Proxy-<N>-<IP>-下发介质包' 与 '<IP>-下发介质包'。

4. 耗时特征需可预期地相近
   - 若两个动作在物理执行上（IO 量、锁范围、外部依赖）显著不同，即使字面接近也不合并。
   - 有任何"体量 / 数据源 / 目标不同"的合理怀疑，一律不合并。

5. 边界原则
   - 拿不准 → matched=false（保守拆分）。
   - 合并错的代价 >> 拆分错的代价。
   - 只有对合并有 ≥0.8 的把握，才输出 matched=true 且 confidence≥0.8。

请**只输出**严格的 JSON，不要输出任何额外文字或代码块标记：
{{"matched": true 或 false, "matched_name": "已有名称原文" 或 null, "reasoning": "简短理由（不超过 60 字）", "confidence": 0.0 到 1.0 的浮点数}}
"""
)

#: LLM 返回 JSON 提取正则；容忍 LLM 输出前后有解释性文字或 markdown 代码块
LLM_JSON_EXTRACT_PATTERN: Pattern = re.compile(
    r"\{[^{}]*\"matched\"[^{}]*\}",
    re.DOTALL,
)


# =============================================================================
# 六、其它常量
# =============================================================================

#: 全局基线的 bk_biz_id 占位值；查询兜底时使用
GLOBAL_BASELINE_BK_BIZ_ID: int = 0

#: 首次出现且未匹配到已有类别时，match_source 记为此值
#: 与 NameMatchSource.FIRST_SEEN 保持一致（避免循环 import 常量在此重复定义）
DEFAULT_MATCH_SOURCE_FIRST_SEEN: str = "first_seen"
