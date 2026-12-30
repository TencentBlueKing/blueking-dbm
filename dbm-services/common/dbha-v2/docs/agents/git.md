# DBHA v2 上游核验与 Git 交付规范

所有命令从仓库根目录执行。Git 检查禁用分页器。
提交和推送分别需要用户明确授权。即使计划列出了这些步骤，批准实施也不授权提交或推送。
批准提交不授权推送。未经单独许可不得破坏性恢复或强推，包括使用 `--force-with-lease`。

## 同步核验

只在用户要求同步上游或检查遗漏时执行。先确认上游引用、目标版本、模块路径及比较范围。
`UPSTREAM_REF` 由任务指定，以下只读示例以当前提交为目标。

```bash
module=dbm-services/common/dbha-v2
base=$(git --no-pager merge-base HEAD "${UPSTREAM_REF:?}")
git --no-pager diff --name-status -M "${base:?}" "$UPSTREAM_REF" -- "$module"
git --no-pager diff --name-status -M "$UPSTREAM_REF" HEAD -- "$module"
git --no-pager log --oneline "$base..$UPSTREAM_REF" -- "$module"
```

1. 上游引用或共同祖先不可用时停止。若目录已迁移，将新旧路径都纳入比较，建立文件和目录对应关系。
2. 对照上游最终文件树检查内容和符号，包括重命名、拆分及等价实现。不要累加历史提交中曾经出现的符号。
   若目标包含工作区，另查未提交差异与未跟踪文件，二者不能互相替代。
3. 逐项核对提交意图，检查仍停留在共同祖先版本的文件及指定区间之前的相关变更。不沿用历史豁免清单。
4. 报告基线、范围、文件统计和验证证据。按已迁移、预期差异、疑似遗漏、无法验证分类列出路径和理由。
   只有差异均有依据且相关验证通过时才能确认对齐。仅核验时不执行移植。

## 提交与推送

仅在用户要求扫描或提交时检测 PreCI。获准提交后只暂存已确认的内容，重新核对完整暂存区。
存在无关暂存项时暂停确认，不自行撤销。

用 `command -v preci` 检测命令。找到时执行下面的范围核对和扫描。
找不到时只输出一行英文警告，跳过扫描相关步骤，继续[提交前核对](dbm-services/common/dbha-v2/docs/agents/git.md#提交前核对)。
跳过不代表扫描通过，也不代表获得提交授权。

### 确定范围

用 `SCOPE` 指定任务目录，禁止用 `git status` 收集扫描路径。

```bash
git --no-pager diff --name-only --diff-filter=ACMR HEAD -- "${SCOPE:?}"
git ls-files --others --exclude-standard -- "${SCOPE:?}"
git --no-pager diff --cached --name-only --diff-filter=ACMR
git --no-pager diff --cached --name-status
```

以暂存区的新增、复制、修改和重命名文件为最终扫描范围。删除项只核对，不扫描。
若仅有删除项且没有可扫描文件，停止提交并说明原因，等待用户确认处理方式。
空范围不视为通过，不擅自扩大范围或绕过 PreCI。

扫描前逐个核对待扫文件的工作区内容与暂存版本。若同一文件还有未暂存改动，暂停提交并确认扫描对象。
不得擅自暂存剩余改动，也不得覆盖或撤销用户修改。确认扫描内容与拟提交版本一致后再继续。

### 执行扫描

以下命令包含检测和警告。找到 `preci` 时，须先将核对过的仓库相对路径用英文逗号连接为 `SCAN_PATHS`。

```bash
if command -v preci >/dev/null 2>&1; then
    preci scan --path "${SCAN_PATHS:?}" && preci scan result
else
    printf '%s\n' 'Warning: PreCI is not installed. Skipping static analysis.' >&2
fi
```

执行扫描后，核实结果属于本次任务。命令失败、结果不明确、不完整或有缺陷时均停止提交。
修复后复扫原范围，文件变化时重新核对并覆盖新范围。仅在明确无缺陷且回归验证通过后继续。

### 提交前核对

提交前核对受影响的关键流程、兼容性及验证记录。对照历史标题时用 `git --no-pager log -8 --format='%s'`。
从当前分支提取工单号，缺失或关联不一致时先确认。提交信息用英文，标题格式为
`type(dbha-v2): English description. issue: #<issue>`。
按改动选择 `fix`、`feat` 或 `chore` 等类型。保留英文句号，整行最多 100 字符。
用 `printf '%s' "${SUBJECT:?}" | wc -m` 核对长度。

提交和合并请求描述均不得加入代理署名、邮箱或归属尾注。提交后用 `git --no-pager log -1 --format=%B` 核对实际消息。
若钩子追加署名，仅修正本次创建且尚未推送的提交，保留原业务说明。其他情况暂停确认。
