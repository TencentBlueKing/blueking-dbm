# mysql-priv-tidy

整理 MySQL 账号权限的命令行工具。目前提供 `mergedb` 子命令：把**一个账号**落在目标库模式范围内的多条库级权限（`mysql.db` 里的行），合并成目标模式上的一条 `GRANT`，并回收被并入的那些行。

典型场景：账号在 `dbTest1`、`dbTest2`、... 上各有一条权限，希望统一成 `` `db%`.* `` 一条，减少权限行数、方便后续管理。

**只处理库级权限，且只处理 `--target-user` 指定的那一个账号**。全局权限、表级/列级/例程级权限、其它账号的权限都不参与合并。

本文档分两部分，面向不同读者：

1. **第一部分：使用文档** —— 面向 DBA / 运维人员，如何安全地使用 `mergedb` 整理权限。
2. **第二部分：开发文档** —— 面向开发者，如何编译、测试和维护本模块。

---

# 第一部分：使用文档

## 1. 快速开始

先出方案、确认后再执行：

```bash
# 1. 只输出方案，不改动数据库
mysql-priv-tidy mergedb \
    --host 1.1.1.2 --port 3306 --login-user root --login-password 'xxx' \
    --target-user "demo_user@'1.1.1.1'" --target-db-pattern 'db%' --dry-run

# 2. 确认「整理语句」后执行
mysql-priv-tidy mergedb \
    --host 1.1.1.2 --port 3306 --login-user root --login-password 'xxx' \
    --target-user "demo_user@'1.1.1.1'" --target-db-pattern 'db%' --execute
```

也可以不连数据库，直接拿 `SHOW GRANTS FOR` 的输出做离线计算：

```bash
mysql -h1.1.1.2 -P3306 -uroot -p -N -e "SHOW GRANTS FOR 'demo_user'@'1.1.1.1'" > grants.txt
mysql-priv-tidy mergedb --grants-file grants.txt \
    --target-user "demo_user@'1.1.1.1'" --target-db-pattern 'db%' --dry-run
```

`--grants-file` 只能配 `--dry-run`，不能配 `--execute`。文件支持直接粘贴 mysql 客户端的表格输出，也支持整实例权限导出文件里的语句（行尾分号会被去掉）；但**导出文件含多个账号时会直接报错**，需要先抽出目标账号的行。

## 2. 命令与参数

`--dry-run` 和 `--execute` 必须且只能指定一个，写在子命令前后都可以。

### 通用参数（根命令）

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--host` | `127.0.0.1` | MySQL 地址 |
| `--port` | `3306` | MySQL 端口 |
| `--login-user` | `root` | 登录用户 |
| `--login-password` | 空 | 登录密码 |
| `--grants-file` | 空 | 从文件读 `SHOW GRANTS` 输出，不连数据库；仅用于 `--dry-run` |
| `--dry-run` | `false` | 只输出方案，不执行 |
| `--execute` | `false` | 执行方案并展示执行后的权限与校验结果 |
| `--allow-unknown-grant` | `false` | 放行无法识别的 GRANT 行，保持不变并单独展示 |
| `--output` | `line` | 输出格式，`line`（人类可读）或 `json`（结构化结果） |

### `mergedb` 参数

| 参数 | 说明 |
|---|---|
| `--target-user` | 必填，账号，如 `xxx@'1.1.1.1'`、`xxx@1.1.1.1`、``'xxx'@`1.1.1.1` `` |
| `--target-db-pattern` | 必填，目标库模式，如 `db%`、`xiaogTest2%`、`%` |

`version` 子命令输出编译时注入的版本信息；`--help` 查看完整参数。

## 3. 输出解读

`--dry-run` 的输出依次是：

1. **原始权限** —— 本次计算所依据的 `SHOW GRANTS FOR <账号>` 结果。
2. **权限明细** —— 目标库模式；「库级权限(合并后)」表格列出目标行和每条待并入的行；有需要时会单独列出「属于其它账号的 GRANT 行」「对象级权限」「无法识别的 GRANT 行」「权限范围变化」。
3. **整理语句(请确认!)** —— 待执行的 `GRANT` / `REVOKE`。
4. **预期整理结果** —— 执行后的 `SHOW GRANTS` 预期输出。

显示「无需整理」时输出到「整理语句」为止，不再输出预期结果。状态分三种：目标范围内没有库级权限、已收敛（只剩目标行）、仍有未收敛的权限。

在线模式查 `information_schema.SCHEMATA`，如果目标模式会**新增覆盖**账号目前没有权限的现存库，会在「权限范围变化」里列出这些库名；没有新增覆盖时不输出这一节。离线模式无法查询，只提示「无法判断目标模式是否会新增覆盖已有的库」。

`--execute` 会逐条打印 `[OK]` / `[FAIL]`，然后展示整理后的实际权限和收敛校验。执行失败或校验未收敛都以**退出码 1** 结束。

`--output json` 输出一个 JSON 对象，包含 `account`、`target_db_pattern`、`mode`、`original_grants`、`incomplete`、`target_present`、`merged_privileges`、`sources`、`kept_grants`、`object_grants`、`unknown_grants`、`foreign_grants`、`databases_known`、`newly_covered`、`status`、`statements`、`expected_grants`；`--execute` 时还有 `executed`（每条语句的 `ok`/`error`）、`after_grants`、`after_status`、`residual`。运行失败时仍会输出 JSON，`error` 字段为失败原因，同时以非零状态退出。`status` 取值为 `nothing` / `pending` / `settled`。

## 4. 合并规则

- 依据两个库模式的覆盖关系判断是否可合并，目标范围外的已有库级权限不会被吞并。
- **GRANT 在前，REVOKE 在后**，保证回收过程中账号始终保有目标范围内的权限。只有存在待 REVOKE 的权限时才输出 GRANT；目标模式上已有相同权限时也会先执行一遍（幂等），确保目标权限存在。
- `REVOKE` **精确按该行原有的权限项**回收，与「权限明细」表格一一对应，而不是无条件用 `REVOKE ALL PRIVILEGES`（原始行本身就是 `ALL PRIVILEGES` 时，生成的自然也是它）。这样从取权限到执行之间若有人给该行加了新权限，不会被悄悄删掉，执行后的校验会报未收敛。
- 同一库模式在输入里出现多行（例如导出文件里重复的授权、或分成多行授权），会按模式聚合成权限并集，每个模式只生成一条 REVOKE。
- **执行可以重复**：在某条语句之后中断，再次 `--execute` 会补齐剩余语句，最终结果与一次完整执行相同；已收敛的账号不产生任何语句。
- `--target-db-pattern '%'` 是**库级模式**，生成 `` GRANT ... ON `%`.* `` 写入 `mysql.db`，**不会**翻译成全局权限 `*.*`（写入 `mysql.user`）。

## 5. 直接报错、不生成任何语句的情况

| 情况 | 说明 |
|---|---|
| 覆盖冲突 | 已有库级权限的范围超出目标模式（如目标 `db%` 而已有 `` `d%`.* ``），错误信息给出反例库名 |
| `WITH GRANT OPTION` | 待整理的库级权限带 GO，工具的授权模型不处理它 |
| 角色 | 账号有角色授权行，或实例设置了 `mandatory_roles` |
| `partial_revokes` | 实例开启（8.0.16+），或 `SHOW GRANTS` 输出里出现 `REVOKE` 行（权限限制） |
| 对象级权限 | 表级、列级、`FUNCTION` / `PROCEDURE` 例程级权限 |
| 无法识别的 GRANT 行 | 解析失败或解析不出权限层级；可用 `--allow-unknown-grant` 放行 |
| 属于其它账号的 GRANT 行 | 与 `--target-user` 不一致，一律报错，`--allow-unknown-grant` 不能放行 |

后三类会在输出里**单独成节列出行内容**，不会静默跳过。覆盖冲突与不支持的形态可以同时报出。

`partial_revokes` 和 `mandatory_roles` 通过查询 `@@partial_revokes` / `@@mandatory_roles` 判断；低版本没有这两个变量时视为未开启。离线模式查不到实例变量，仍会依据 `SHOW GRANTS` 里的 `REVOKE` 行、角色授权行做检查。

## 6. 注意事项

### 权限会被放大，执行前务必确认

合并的语义是「从现在起，目标模式范围内的**所有**库都拥有合并后的权限集」。这不仅包含被并入的那些库，也包含账号当前**没有任何权限**的库、以及将来新建的符合模式的库。在线模式会列出新增覆盖的现存库，执行前请确认这份清单。

目标模式包含 `ALL PRIVILEGES`、或目标写成 `%` 时尤其要小心（`%` 覆盖所有库，包括系统库）。

### 没有事务，也没有自动回滚

`GRANT` / `REVOKE` 是逐条执行的 DDL，已执行的语句不会回滚。中途失败会停下来、打印当前权限并以非零状态退出，排查后重新 `--execute` 可以继续收敛。

**输出里「原始权限(紧急情况可用于回滚)」的 SQL 不能当作完整回滚脚本**：GRANT 是累加而不是赋值，重放原始权限只能把被 REVOKE 的行加回来，撤不掉整理时新建/提升的目标行。紧急情况下它至多能恢复被回收的源行，目标行仍需手工处理。

若需要完整回滚，必须先撤销目标行（`REVOKE ALL PRIVILEGES ON <target>.* FROM ...`），再重放原始的目标行和源行，并且过滤掉 5.6/5.7 全局行里的 `IDENTIFIED BY PASSWORD` 子句（会把旧密码哈希写回去，8.0 上语法已移除）。

### 输入与账号

- `--target-user` 精确到 `user@host` 一行；`u@'1.1.1.%'` 这类其它账号不受影响，也不会被整理。
- 输入里所有 GRANT 行都必须是 `--target-user` 这个账号的，否则报错。整实例权限导出文件（`CREATE USER` + 多账号 GRANT）需要先抽出目标账号的行。
- `CREATE USER` 行不参与计算，会被跳过；密码不会出现在任何输出里。5.6/5.7 的 `SHOW GRANTS` 全局行常带 `IDENTIFIED BY PASSWORD '*HASH'`，工具按原文保留在「预期整理结果」中，但不会重放它。
- 「预期整理结果」是 `SHOW GRANTS` 的预期输出，不是可直接重放的脚本（尤其 8.0 下含 `IDENTIFIED BY PASSWORD` 时）。
- `--login-password` 走命令行，`ps` 可见，注意使用环境。

### MySQL 版本与语义边界

- 工具只依赖 `SHOW GRANTS` 文本；5.6/5.7 全局行的 `IDENTIFIED BY PASSWORD`、8.0 反引号账号写法、动态权限（`BACKUP_ADMIN` 等）都按「不参与合并、原样保留」处理。
- `mysql.db.Db` 里的 `%` 匹配任意长度、`_` 匹配单个字符；库名里的 `_` 也会被当通配符，容易踩坑。模式的反斜杠转义（`\%` / `\_`）**尚未实现**，`\` 会被当普通字符。
- 模式比较是**大小写敏感**的，且未考虑 `lower_case_table_names`；遇到大小写不一致的行可能报覆盖冲突。
- 生成 `REVOKE` 的前提是 MySQL 按 `Db` **字面值**精确匹配那一行，而不是按 LIKE 模式批量删除。**这一条尚未在真实实例上实测过**，上线前建议验证：给 `` `db%`.* `` 和 `` `db1`.* `` 各授一条权限，`REVOKE ... ON \`db%\`.*` 后确认 `db1` 行仍在。
- MySQL 8.0 手册说明：多个带通配符的库级 GRANT 匹配同一个库时，只取**第一个**匹配的 grant；通配符在 8.0.35 起已标记 deprecated。因此即使 `mysql.db` 行集合一致，逐库生效的权限未必严格等价。
- 工具只会给目标行做加法，不会缩减目标行原有的权限；但目标行权限少于合并结果时会被提升。

### 离线模式的局限

`--grants-file` 模式下查不到实例上的现存库、`@@partial_revokes`、`@@mandatory_roles`。因此：无法列出新增覆盖的库；实例开启了 `partial_revokes` 但账号没有权限限制行、或账号只通过 mandatory role 获得角色时，离线模式识别不出来。

---

# 第二部分：开发文档

## 1. 工程环境

本工具位于 dbactuator 模块内（`dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql-priv-tidy`），**不是独立的 Go module**，没有自己的 `go.mod`，依赖沿用 dbactuator 的 `go.mod`。

它有两种使用方式：

1. **单独编译成命令行工具**：`cmd/` 是一个 `package main`，用下面的 Makefile 单独构建出 `mysql-priv-tidy` 二进制。
2. **作为库被 dbactuator 调用**：dbactuator 的 `mysql priv-mergedb` 子命令（`pkg/components/mysql/priv_merge.go`）直接 import `pkg/dbmerge`，调用 `dbmerge.Run`。

直接依赖：`go-sql-driver/mysql`、`jmoiron/sqlx`、`spf13/cobra`，以及 `dbm-services/common/go-pubpkg`（只用 `cmutil`）。注意 `dbm-services/go.work` 把 `go-sql-driver/mysql` 统一 replace 到 `v1.7.1`，工作区内编译时以它为准。

## 2. 编译与测试

在本目录执行 `make`（Makefile 会自动 `cd` 到 dbactuator 模块根目录，再构建 `./pkg/components/mysql-priv-tidy/cmd`）：

```bash
make test                    # 单元测试
make dev-bin                 # 本机编译，产出 build/mysql-priv-tidy 和 build/mysql-priv-tidy.tar.gz
make release-bin VERSION=1.0.0 GITHASH=$(git rev-parse --short HEAD) GITDATE=$(date +%y%m%d%H%M)
                             # linux/amd64 静态二进制，产出 build/mysql-priv-tidy.tar.gz
make clean
```

也可以不走 Makefile，直接在 dbactuator 目录下构建：

```bash
cd dbm-services/mysql/db-tools/dbactuator
go build -o /tmp/mysql-priv-tidy ./pkg/components/mysql-priv-tidy/cmd
```

`release-bin` 必须给 `VERSION`、`GITHASH`、`GITDATE`；`-ldflags -X main.version/-X main.gitHash` 注入 `version` 子命令的输出（变量定义在 `main` 包里）。`touch -t` + `gzip -n` 保证同一 GITDATE 下重复打包的 md5 一致。


在 `dbm-services` 工作区根目录直接跑 `go vet ./...` 会命中 `mysql-monitor` 提交的 ANTLR 生成文件（`mysql_parser.go`）报大量 unreachable code；本目录内执行 `go vet ./pkg/components/mysql-priv-tidy/...` 是干净的。

## 3. 目录结构

```
Makefile                     单独构建 mysql-priv-tidy 二进制 / 跑单测
cmd/main.go                  入口，调用 Execute()
cmd/root.go                  根命令、通用参数
cmd/subcmd_mergedb.go        mergedb 子命令，把参数透传给 pkg/dbmerge
cmd/subcmd_version.go        version 子命令
pkg/dbmerge/dbmerge.go       dbmerge 执行/校验流程与 Run 入口
pkg/dbmerge/result.go        json 输出结构
pkg/dbmerge/conn.go          连接实例、查询实例信息、读取离线输入
pkg/merger/grant.go          SHOW GRANTS 行的解析、账号解析
pkg/merger/pattern.go        库模式匹配与覆盖关系
pkg/merger/plan.go           方案计算与语句生成
pkg/merger/render.go         输出渲染
```

`cmd/` 整个目录是 `package main`，用 `PersistentFlags` 放通用参数，子命令一个 `subcmd_<name>.go` 在 `init()` 里注册；库代码放 `pkg/`。Makefile 的 `build` / `release-bin` / `dev-bin` / `clean` 目标名与同级 `db-tools/*` 项目一致，外部发布流水线按同样方式调用。

`--dry-run` / `--execute` 的二选一没有用 cobra 的 `MarkFlagsOneRequired` / `MarkFlagsMutuallyExclusive`：这些标记只对标在本命令上的参数生效，子命令在 `init()` 时还没挂到根命令上、看不到继承的通用参数，会 panic。因此由 `pkg/dbmerge` 的 `Run` 入口显式校验；新增子命令时也要做同样的校验。

`pkg/dbmerge` 是对外可复用的入口（dbactuator 的 `mysql priv-mergedb` 直接调用 `dbmerge.Run`），`cmd` 只负责把命令行参数转成 `dbmerge.Options`。

## 4. 实现要点

- **输入契约**：解析器面对的是 `SHOW GRANTS` 的输出（MySQL 规范化生成的窄子集），不是官方 GRANT 语法全集。因此用 `pkg/merger/grant.go` 的正则 + 手写 token 解析，而不是复用 `mysql-monitor/privcheck` 的 ANTLR grammar（后者在另一个 module 的 `internal/` 下不可 import，且 `privilege` 规则是硬编码枚举，对新版本动态权限反而更脆弱）。权限名用 `^[A-Z_]+( [A-Z_]+)*$` 接受任意多词大写权限。
- **模式代数**：`pattern.go` 把 `%` / `_` 当作 NFA，用两个模式的乘积自动机做 BFS，判断覆盖关系（仅 A / 仅 B / 交集 / 是否 A 超出目标），并给出能体现差异的示例库名（witness）；BFS 起点常给出空串，会优先选非空可打印字符，输出时用 `strconv.Quote` 转义。
- **方案计算**：`plan.go` 的 `BuildPlan` 把输入分类为库级（`Sources`）、全局/无关（`Kept`）、对象级（`ObjectGrants`）、无法识别（`UnknownGrants`）、其它账号（`ForeignGrants`），再按库模式聚合权限并集、生成语句。错误用 `CoverageError` / `UnsupportedError` 承载，`errors.Join` 合并后一次报全；`Incomplete` 时清掉分类中间结果，只保留可展示字段。
- **语句顺序与幂等**：`GRANT` 先于 `REVOKE`；只有存在待 REVOKE 的权限时才输出 GRANT。执行中断后重新计算方案时会再输出同一条幂等 GRANT，REVOKE 只剩未执行的部分。`Status` 区分「没有可整理项」「已收敛」「未收敛」。
- **解析与合并的护栏**：账号校验通过 `grantAccount` 解析 `TO` 后面的账号（限定在 `ON` 之后找 `TO`，避免库名里出现 ` to ` 误判）；行尾分号统一去掉；同一库模式多行聚合。

`pkg/merger` 不依赖具体命令，可独立测试：单元测试覆盖模式关系与 witness、方案生成与幂等性、各类拒绝形态、渲染输出边界；另有 `cmd` 包的参数与子命令接线测试。

## 5. 已知前提与待验证项

- **`REVOKE ... ON \`db%\`.*` 按 `Db` 字面值精确匹配单行**，而不是按 LIKE 模式批量删除 —— 这是生成 REVOKE 语句的核心前提，**尚未在真实 MySQL 实例上实测**。
- **`--execute` 连真实实例的路径未做过端到端验证**：离线 `--dry-run` 和单元测试已覆盖，但语句实际执行、重复执行收敛、`@@partial_revokes` / `@@mandatory_roles` 查询、以及 5.7 上不认识系统变量时的降级，都需要在测试实例上跑一遍。
- 模式的反斜杠转义（`\%` / `\_`）和 `lower_case_table_names` 相关的大小写语义尚未实现/处理。
- 连接参数没有 `Timeout` / `ReadTimeout`，不支持 socket 连接。
