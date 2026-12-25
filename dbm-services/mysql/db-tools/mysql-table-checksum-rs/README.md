# mysql-table-checksum-rs

MySQL 主从数据一致性校验工具，`pt-table-checksum` 的 Rust 替代。全程纯 SELECT + MVCC 一致性快照，校验过程几乎不锁表、不写业务库。

## 核心特性

- **不写业务库**：校验结果只写入独立的工作空间库（默认 `infodba_schema`），业务库只需 SELECT 权限
- **元数据不落业务库**：chunk 进度流式迭代，保存在运行机本地 SQLite（WAL 模式），不在业务库维护 plan 表，也没有对应的 binlog 开销
- **磁盘占用低**：plan 状态每张表只保留一行（不再预生成全部 chunk boundary）；结果表默认只记录不一致的 chunk（`keep_all_result: false`）
- **极少锁**：只在快照对齐时对 source / target 短暂 FTWRL（毫秒级）；校验阶段全部是普通 SELECT（非加锁读），基于一致性快照进行
- **不依赖 binlog_format**：无需 `STATEMENT` 模式，两端各自在一致性快照上查询
- **多目标并行**：filter 模式下，一个 source 同时校验多个 target——lead target 先跑，other targets 通过广播并发跟进同一 chunk
- **DTS 同步链路**：target 的同步由 DTS（数据传输服务）承载时，快照对齐的控制动作改走 DTS 管控接口——自动解析出 source → DTS source → 唯一同步 task，暂停 / 追位点 / 恢复到 `Paused` 到位判定全部由接口完成，无需手工填任务名（详见 [DTS 同步](#dts-同步非原生复制)）
- **过滤规则**：filter 模式下通过 `filter_config` 配置库/表的白名单、黑名单及正则（大小写不敏感，ignore 优先于 include），语义与 pt-table-checksum 一致
- **表名映射**：配置 `table_map_config` 后进入 table-map 模式，显式指定 source → target 的库/表映射（支持精确 `db1.tbl` → `db2.tbl` 和通配 `db1.*` → `db2.*`），适用于库名/表名不同的迁移校验（此模式下只允许单个 target）
- **binary 主键可用**：主键是 `BINARY(16)`（UUID / 哈希键）这类表照常校验；`pt-table-checksum` 在同类表上一旦需要分块就直接失败，整张表算不出来（详见 [binary 主键支持](#binary-主键支持)）
- **负载自适应**：按 lead target 单个 chunk 的耗时决定是否在 source 端二次拆分（`re_split`），耗时越长拆得越细，降低单次查询对 source 的压力
- **断点续跑**：chunk 进度持久化在本地 SQLite，中断后从上次位置继续（`--resume`）
- **三种运行预设**：`config-template` 直接生成 `once`（一次性）/ `ticket`（单据轮次）/ `daily`（日常轮转）配置；`gen-config` 调用平台反向接口按实例生成运行配置
- **只在 source 执行**：`inner_role` 为 `slave` 的实例启动后直接退出；`master` / `repeater` 必须配置 `lead_target`
- **错峰启动**：启动时按端口分 4 组加文件锁，拿到锁后随机等待 3~4 分钟再开始，避免整批实例同时压主从
- **外部停止**：绑定 control socket，可用 `-c config.yml terminate` 优雅停止运行中的实例
- **快照定期刷新**：每张表校验完成后检查快照持有时长，超过 `re_align_interval` 时自动释放并重建快照，避免长事务导致 undo log 膨胀
- **中止安全**：过载、`terminate`、`SIGTERM`、`timeout` 都在 chunk 边界协作式停止，不会把快照对齐打断在 `STOP REPLICA` 与 `START REPLICA` 之间；对齐收尾会回读确认从库复制真的恢复运行
- **可选校验级别**：配置项 `with_crc` 控制是否计算 CRC，`true` 比对 CRC 校验和，`false` 仅比对行数
- **pt 工具链兼容**：结果表结构与 boundary 序列化格式对齐 pt-table-checksum，检出不一致后可直接用 `pt-table-sync` 修复数据（修复链路实测见 [适配 pt-table-sync 修复](#适配-pt-table-sync-修复)，CRC 计算口径差异见 [数据存储](#数据存储)）

## 新旧版本结果表语义差异

- **旧版（checksum-go / pt-table-checksum）**
  - 跳过表不写入结果表；结果表只体现真正执行过校验的结果。
  - 校验判定只看 `this_cnt >= 0` 的行，被跳过的表不参与「不一致」判断。
- **新版（checksum-rs）**
  - 跳过表也会写入结果表，`this_cnt` / `master_cnt` 为相同的负值，与 `keep_all_result` 无关。
  - 负值标记跳过原因：`-1` 非 InnoDB、`-2` 无合适索引、`-3` 表结构不一致、`-4` 无 table status 或表不存在、`-5` 表不可读（详见 [跳过表的结果标记](#跳过表的结果标记)）。
  - 这类记录表示「未实际校验」，并非数据不一致。
- **对 DBHA 的影响**
  - DBHA 判断的是 `this_cnt` 与 `master_cnt`（以及 CRC）是否相等。
  - 跳过表的 `this_cnt` / `master_cnt` 是相同的负值，会按相等判为一致，因此不会触发 DBHA 告警。
- **对迁移、互切等单据的影响**
  - 单据结果检查把 `this_cnt < 0` 也视为校验失败；只要存在被跳过表，整张单据就会判失败。
  - `pt-table-sync` 无法修复：跳过表没有有效的校验数据，修复流程没有可修对象。
- **结论**
  - 新旧版本最关键的兼容性差异在结果表语义：旧版跳过表不落库，新版用负值行落库。
  - 新版让跳过表可观测、可追溯原因；代价是迁移单据和互切单据的失败率会高于旧版本。
- **取舍建议**
  - 若不希望提高失败率：在单据结果检查中把跳过表降级为告警。
  - 若坚持阻断：需要提前处理非 InnoDB、无合适索引等表。

## 工作原理

两端各自开启一个 `REPEATABLE READ` 一致性快照，在快照上按索引把表切成 chunk，分别计算每行 CRC 与行数并比对。source 与各 target 的快照通过 binlog file/pos 对齐，保证比对的是同一时间点的数据（详见 [快照对齐](#快照对齐align_snapshot)）。

![mysql-table-checksum-rs-presentation.png](charts/mysql-table-checksum-rs-presentation.png)

## 注意事项

### 主备结果表数据不一致是原理性的

- 结果表在 source 和所有 target 上都会建，表结构相同，但两边写的内容不同（见 [MySQL 结果表](#mysql-结果表)）：
  - source：只写跳过表行和 marker 行，不写正常 chunk 结果
  - target：写正常 chunk 结果；跳过表行和 marker 行同样会写
- 工具的所有连接统一 `SET SESSION sql_log_bin = 0`，结果表 / history 表的行写入（结果行、归档、清表、marker）都不复制；只有建库建表 DDL 临时打开 binlog。
- 因此主备（以及级联下游）的结果表数据不一致是预期行为，级联下游可能只有空表结构；正常校验本身不会通过复制影响从库。

### source 上操作结果表可能导致同步中断

- 在 source 上手工对结果表执行写操作（`DELETE` / `INSERT` / `REPLACE` 等，普通会话默认写 binlog），ROW 模式下会以行事件复制到从库。
- 从库结果表数据与 source 不同，行事件匹配不上或撞主键时，默认 `slave_exec_mode=STRICT` 下会报 `1032` / `1062`，从库 SQL 线程停止、同步中断。
- 处理方式：在出问题的从库上临时开启幂等同步拉起复制，恢复后再改回 `STRICT`。

  ```sql
  -- 开启（MySQL 5.7）
  STOP SLAVE;
  SET GLOBAL slave_exec_mode = 'IDEMPOTENT';
  START SLAVE;

  -- 开启（MySQL 8.0）
  STOP REPLICA;
  SET GLOBAL replica_exec_mode = 'IDEMPOTENT';
  START REPLICA;

  -- 恢复正常后改回 STRICT（同样执行 STOP / START，5.7 用 SLAVE 与 slave_exec_mode）
  STOP REPLICA;
  SET GLOBAL replica_exec_mode = 'STRICT';
  START REPLICA;
  ```

- `IDEMPOTENT` 会同时忽略 `1062` 和 `1032`，窗口期内的其他数据冲突也会被静默跳过，事后应跑一轮校验确认，不要长期开启。

## 快速开始

```bash
# 编译
cargo build --release

# 按预设生成配置文件（带中文注释）
./mysql-table-checksum config-template daily > config.yml                  # 日常轮转
./mysql-table-checksum config-template ticket --ticket-id 123 > config.yml # 单据轮次
./mysql-table-checksum config-template once > config.yml                   # 一次性

# 调用平台反向接口，按本机实例生成运行配置（写入当前目录）
./mysql-table-checksum gen-config --bk-cloud-id 1 --nginx-address 127.0.0.1:8080

# 使用配置文件运行
./mysql-table-checksum -c config.yml

# 配置文件 + CLI 覆盖密码（避免密码写入文件）
./mysql-table-checksum -c config.yml -p "$MYSQL_PASSWORD"

# 断点续跑
./mysql-table-checksum -c config.yml --resume true

# 停止正在运行的实例
./mysql-table-checksum -c config.yml terminate
```

运行结束后，标准输出会打印本次统计：`done: <完成数>, skipped: <跳过数>`。

> 被过载监控中止时不会打印该统计，而是以非 0 退出码退出，并保留 SQLite 进度（详见 [负载控制（throttle）](#负载控制throttle)）。

## 配置文件

配置文件使用 YAML 格式，所有字段都有默认值，只需配置需要覆盖的部分。

按预设生成配置文件：

```bash
./mysql-table-checksum config-template daily > config.yml                  # 日常轮转
./mysql-table-checksum config-template ticket --ticket-id 123 > config.yml # 单据轮次
./mysql-table-checksum config-template once > config.yml                   # 一次性
```

三个预设的区别：

| 预设 | resume | auto_renew | timeout | result_tbl | chunk_iter_tbl | 日志目录 |
|------|--------|------------|---------|------------|----------------|----------|
| `once` | false | false | 48h | `checksum_once` | `chunk_iter_once` | `logs/checksum_once` |
| `ticket` | true | false | 48h | `checksum_{ticket_id}` | `chunk_iter_{ticket_id}` | `logs/checksum_{ticket_id}` |
| `daily` | true | true | 2h | `checksum` | `chunk_iter` | `logs/checksum` |

- `ticket` 必须带 `--ticket-id`，只允许字母、数字和下划线
- 生成的配置头部会写明预设含义；字段注释由代码中的 doc comments 自动提取，确保文档与代码一致
- 配置默认值：账号密码均为 `checksum_user`，`chunk_size` 为 `50 MiB`，`re_split` 为 `1500ms`

完整字段与默认值如下（`daily` 预设）：

```yaml
# ---- 平台元数据 ----
bk_biz_id: 0             # 业务 ID（gen-config 写入）
cluster:                 # 集群信息（gen-config 写入）
  id: 0
  immute_domain: ""
inner_role: master       # 实例角色：master / slave / repeater；slave 启动后直接退出
schedule: ""             # 调度表达式（gen-config 写入）
api_url: ""              # 平台接口地址（gen-config 写入）

# ---- 运行控制 ----
resume: true             # 断点续跑：中断后从上次位置继续
auto_renew: true         # 每轮结束后归档结果到 *_history 并清空结果表（要求 resume=true）
with_crc: true           # 是否计算 CRC：true=比对 CRC，false=仅比对行数
with_jitter_sleep: true  # 启动时是否做错峰 sleep（默认 true）
keep_all_result: false   # 是否把一致的 chunk 也写入结果表（默认只写不一致）
keep_iter_db: false      # 完成后是否保留本地 SQLite 迭代文件（调试用）
synced: true             # 源和目标是否有同步关系（true 时执行快照对齐）
stoppable: true          # 允许通过 control socket 发送 terminate 停止
index_order: force_asc   # 分块方向：force_asc（默认，pt 兼容）/ native（按索引真实方向）

# ---- 连接信息 ----
username: "checksum_user"
password: "checksum_user"
source:                  # 源端（通常是被复制的 master）
  host: "192.168.0.1"
  port: 3306
lead_target:             # 主目标端（通常是 standby slave）
  host: "192.168.0.2"
  port: 3306
  # 可选：DTS 管控地址。配置后该 target 的同步控制走 DTS 接口（需 synced: true）
  # dts_master_addr:
  #   host: "192.168.9.9"
  #   port: 18301
other_targets:           # 其他目标端（仅 filter 模式支持多目标）
  - host: "192.168.0.3"
    port: 3306
    # dts_master_addr:   # 每个 target 可各自选择原生复制或 DTS
    #   host: "192.168.9.8"
    #   port: 18301

# ---- 校验参数 ----
chunk_size: "50 MiB"     # chunk 目标大小，内部按 AVG_ROW_LENGTH 换算成行数
re_split: "1s 500ms"     # source 端拆分阈值（默认 1500ms，最小 500ms）
re_split_factor: 1.5     # 再切分的安全系数，必须 > 1.0
timeout: "2h"            # 全局超时（once/ticket 预设为 48h）

# ---- 工作空间（元数据存放位置）----
workspace:
  db: "infodba_schema"          # 工作空间库（MySQL 结果表所在库）
  chunk_iter_tbl: "chunk_iter"  # SQLite 迭代表名
  result_tbl: "checksum"        # MySQL 结果表名

# ---- 过滤规则（未配置 table_map_config 时生效）----
filter_config:
  databases: []            # 白名单：只校验这些库
  tables: []               # 白名单：只校验这些表（支持 db.tbl 格式）
  ignore_databases: []     # 黑名单：跳过这些库（与内置默认合并，不能移除默认值）
  ignore_tables: []        # 黑名单：跳过这些表（与内置默认合并）
  databases_regex: null    # 白名单正则
  tables_regex: null       # 白名单正则
  ignore_databases_regex: "stage_truncate.*|.*rollback|bak_.*"  # 黑名单正则
  ignore_tables_regex: null

# ---- 表名映射（配置后自动进入 table-map 模式，此时 other_targets 必须为空）----
# table_map_config:
#   - source: "db1.users"
#     target: "db2.users"
#   - source: "db1.*"
#     target: "db3.*"

# ---- 快照对齐参数（synced=true 时生效）----
align_snapshot:
  lock_wait_timeout: "2s"           # FTWRL 锁等待超时
  wait_slave_until_timeout: "10s"   # 等待从库追到指定位点
  re_align_interval: "30m"          # 快照自动刷新间隔
  commit_timeout: "2s"              # 释放快照时 COMMIT 超时
  stop_slave_wait_timeout: "2s"     # STOP REPLICA 超时

# ---- 负载控制（source 侧）----
throttle:
  wait_timeout: "30s"       # 过载时最多等待恢复的时间
  metrics:
    thread_running: 25      # Threads_running 阈值

# ---- 日志 ----
log_config:
  level: "info"             # trace / debug / info / warn / error
  path: "logs/checksum"     # 日志目录：相对路径 / 绝对路径 / ~ 展开（按预设区分，见「日志」）
  to_console: false         # 是否同时输出到控制台
```

### 关键字段说明

| 字段 | 默认 | 说明 |
|------|------|------|
| `bk_biz_id` / `cluster` / `schedule` / `api_url` | 空 | 平台元数据，`gen-config` 自动填充 |
| `inner_role` | `master` | `master` / `slave` / `repeater`；`slave` 启动即退出，`master`/`repeater` 必须配置 `lead_target` |
| `resume` | `false`（`config-template` 按预设设置） | 断点续跑，详见 [resume 与 auto_renew](#resume-与-auto_renew) |
| `auto_renew` | `false`（`config-template` 按预设设置） | 每轮跑完自动归档结果并清空结果表，需配合 `resume: true`，详见 [resume 与 auto_renew](#resume-与-auto_renew) |
| `with_crc` | `true` | `false` 时只比对行数，更快但不校验内容 |
| `with_jitter_sleep` | `true` | `false` 时跳过启动错峰 sleep，立即开始校验 |
| `keep_all_result` | `false` | `true` 时一致的 chunk 也落结果表（数据量大） |
| `keep_iter_db` | `false` | `true` 时保留本地 SQLite 迭代表，便于排查 |
| `synced` | `true` | `false` 表示源和目标无同步关系，跳过快照对齐 |
| `username` / `password` | `checksum_user` | 建议用 `-p` 覆盖密码，避免明文写入配置 |
| `chunk_size` | `50 MiB` | 支持 `10MB`、`50 MiB` 等人类可读格式 |
| `re_split` | `1500ms` | 默认 1500ms，最小 500ms，小于该值启动会报错 |
| `re_split_factor` | `1.5` | 再切分的安全系数，必须 > 1.0；`ceil(耗时/re_split) * factor` 为拆分份数 |
| `timeout` | `2h` | 到点后优雅停止；`once` / `ticket` 预设为 48h |
| `index_order` | `force_asc` | 分块方向的取值方式，详见 [分块方向（index_order）](#分块方向index_order) |

### 日志

日志默认写入文件，按天滚动，最多保留 7 个文件。日志目录由 `log_config.path` 配置，按预设区分，避免不同轮次/单据的日志混在一起：

| 预设 | 日志目录 |
|------|----------|
| `once` | `logs/checksum_once` |
| `ticket --ticket-id 123` | `logs/checksum_123` |
| `daily` | `logs/checksum` |

`log_config.path` 支持：

- 相对路径：`logs/checksum` → 相对于进程工作目录
- 绝对路径：`/var/log/checksum`
- `~` 展开：`~/logs` → `/home/user/logs`

文件名格式：`checksum-{source.host}-{source.port}-YYYY-MM-DD.log`（同机多实例不会写进同一个文件）。

通过 `log_config.to_console: true` 可同时输出到控制台（带 ANSI 颜色）。

### 表名映射模式

通过 `table_map_config` 配置显式的 source → target 表名映射，适用于源和目标库名/表名不同的迁移校验场景：

```yaml
table_map_config:
  - source: "db1.users"
    target: "db2.users"       # 精确映射
  - source: "db1.*"
    target: "db3.*"           # 通配：db1 下所有表 → db3 下同名表
```

配置后自动进入 table-map 模式，此时 `other_targets` 必须为空（只允许一个目标端）。

### 过滤规则模式

不配置 `table_map_config` 时，使用 `filter_config` 的 include/ignore 规则自动发现需要校验的表：

| 配置项 | 说明 |
|--------|------|
| `databases` | 白名单：只校验这些库 |
| `tables` | 白名单：只校验这些表（支持 `db.tbl` 格式） |
| `ignore_databases` | 黑名单：跳过这些库 |
| `ignore_tables` | 黑名单：跳过这些表 |
| `databases_regex` | 白名单正则 |
| `tables_regex` | 白名单正则 |
| `ignore_databases_regex` | 黑名单正则 |
| `ignore_tables_regex` | 黑名单正则 |

规则优先级：ignore > include。有 include 配置时为白名单模式，匹配大小写不敏感。include 列表和 include 正则是 AND 关系（同时满足才放行），与 pt-table-checksum 语义一致。

#### 内置默认值

即使不提供配置文件，以下规则也会生效：

```yaml
ignore_databases:
  # 平台默认
  - mysql
  - test
  - db_infobase
  - information_schema
  - performance_schema
  - sys
  - infodba_schema
  # pt-table-checksum 硬编码
  - lost+found
  - percona_schema

ignore_tables:
  # pt-table-checksum 硬编码（即使 mysql 库在白名单中也不校验）
  - mysql.general_log
  - mysql.gtid_executed
  - mysql.innodb_index_stats
  - mysql.innodb_table_stats
  - mysql.slave_master_info
  - mysql.slave_relay_log_info
  - mysql.slave_worker_info
  - mysql.slow_log

ignore_databases_regex: "stage_truncate.*|.*rollback|bak_.*"
```

#### 配置合并逻辑

配置文件中的 `filter_config` **不会替换**内置默认值，而是与默认值**合并**：

- 列表字段（`ignore_databases`、`ignore_tables` 等）：用户配置追加到默认值之后
- 正则字段（`ignore_databases_regex` 等）：用户配置与默认值用 `|` 拼接

这意味着用户无法通过配置文件移除内置的保护规则。

#### workspace 表自动注入

工作空间的结果表会自动加入 `ignore_tables`（如 `infodba_schema.checksum`），避免校验自身的元数据表。迭代表位于本地 SQLite，不在 MySQL 中，无需注入。

## 分块方向（index_order）

chunk 边界是顺着索引列顺序逐行取出来的。索引列可以声明降序（MySQL 8.0 的 `KEY idx (a ASC, b DESC)`），
此时"下一行"在值空间里的方向与升序相反。`index_order` 决定用哪种口径切分：

| 取值 | 分块方向 | 结果表 `chunk_index` | 能否交给 `pt-table-sync` | 说明 |
|------|----------|----------------------|--------------------------|------|
| `force_asc`（默认） | 一律按值升序 | 索引原名 | 可以 | 与 pt-table-checksum 一致；全 ASC 正扫、全 DESC 反扫都不排序，只有 ASC/DESC 混合的复合索引会退化为 filesort |
| `native` | 按索引真实方向 | 索引名 + `:native` | **不可以** | 能利用索引顺序，性能更好；产物只能本工具自己用 |

`native` 加后缀是因为 pt-table-sync 只会按升序拼 `WHERE`，拿降序语义的 boundary 去修复会改错行；
后缀让它在 pt 那边直接报"索引不存在"，而不是静默改错数据。

**换模式前必须清理进度。** `force_asc` 与 `native` 切出的 chunk 不是同一批，同一个 `current_bound`
在两种方向下含义相反。resume 时会校验进度记录里的模式，不一致直接报错；此时需要删掉本地 SQLite
进度文件（`{workspace.chunk_iter_tbl}-<host>-<port>.db`）并清空结果表里这些表的行后重跑。

> **升级提示**：`index_order` 默认是 `force_asc`。升级前已按索引真实方向运行的库，升级后方向混合
> （同时含 ASC 和 DESC 列）的复合索引会从"走索引"变成"filesort"；全 ASC 和全 DESC 的索引不受影响。
> 如果这些表数据量大，请显式配置 `index_order: native`，并接受其产物不能交给 pt-table-sync。

## 数据存储

程序涉及两类持久化数据：**MySQL 结果表**（校验结果）和 **SQLite 迭代表**（chunk 进度）。

### MySQL 结果表

结果表建在 source 和所有 target 上（默认 `infodba_schema.checksum`），结构与 pt-table-checksum 兼容。

两边**存的内容不一样**：

- **target 上**：正常的 chunk 校验结果。`this_crc` / `this_cnt` 由该 target 自己算，`master_crc` / `master_cnt` 是 source 算的值，两边比对后落库。
- **source 上**：不写正常 chunk 结果，只写被跳过的表（见 [跳过表的结果标记](#跳过表的结果标记)）和每轮成功后的 marker 行（`_dbm_checksum_marker`）。非 `resume` 启动时，只检查结果表里是否存在当前 source 写入的行，有则拒绝启动；其他 source 写入的行不影响。

结构如下：

```sql
CREATE TABLE `infodba_schema`.`checksum` (
  `master_ip`      char(32)     NOT NULL DEFAULT '0.0.0.0',
  `master_port`    int          NOT NULL DEFAULT '3306',
  `db`             char(64)     NOT NULL,
  `tbl`            char(64)     NOT NULL,
  `chunk`          int          NOT NULL,
  `chunk_time`     float        DEFAULT NULL,
  `chunk_index`    varchar(200) DEFAULT NULL,
  `lower_boundary` blob,
  `upper_boundary` blob,
  `this_crc`       char(40)     NOT NULL,
  `this_cnt`       int          NOT NULL,
  `master_crc`     char(40)     DEFAULT NULL,
  `master_cnt`     int          DEFAULT NULL,
  `ts`             timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`master_ip`,`master_port`,`db`,`tbl`,`chunk`),
  KEY `ts_db_tbl` (`ts`,`db`,`tbl`)
) ENGINE=InnoDB
```

- `*_boundary` 为 **BLOB**，存放按 pt 规则转义后的边界值（`,` → `\,`，`\N` → `\\N`），可直接交给 `pt-table-sync`。
- `chunk_index` 在 `index_order: native` 下会带 `:native` 后缀，标记这些 boundary 不是升序语义，
  **不能**交给 `pt-table-sync`；`force_asc`（默认）下就是索引原名，与 pt 完全一致。
- **CRC 口径与 pt 不同**：pt 生成 16 进制字符串（`LOWER(CONV(BIT_XOR(...),10,16))`），本工具使用整数，且不对字符/大对象列做 `CONVERT(... USING utf8mb4)` 与列级 `CRC32()`。两端 `this_crc`/`master_crc` 都由本工具计算，差异检测不受影响；但**不能与 pt 生成的结果混跑后直接比对 `crc` 值**（boundary 与行数仍然兼容）。
- 默认只写**不一致**的 chunk（`keep_all_result: false`）。查询差异：

  ```sql
  -- 列出所有不一致的 chunk
  SELECT db, tbl, chunk, this_cnt, master_cnt, this_crc, master_crc
  FROM infodba_schema.checksum
  WHERE this_crc <> master_crc OR this_cnt <> master_cnt;
  ```

- 主键含 `master_ip`/`master_port`，因此多个 source 的结果可以共存于同一张表。
- 共享实例（例如 repeater 同时是 source 和其他 master 的 target）上，判空、残留检查、归档、清表都只操作当前 source 的 `master_ip`/`master_port` 行，不会清掉其他 source 的数据。
- 部署时写入的哨兵行（`master_ip='0.0.0.0'` + `test.test`）在判空、归档时会被跳过；首轮真实校验成功后会自动删除。

### history 归档表

开启 `auto_renew` 后，每轮正常结束会把当前结果归档到 `{result_tbl}_history`（默认 `checksum_history`）：列完全相同，但主键额外包含 `ts`，支持多轮结果共存。归档表只保留最近 14 天（按 `ts` 分批淘汰），索引与归档细节见 [归档流程](#归档流程)。

### SQLite 迭代表

chunk 进度存储在运行机本地的 SQLite 文件中：

- **路径**：`{workspace.db}/{chunk_iter_tbl}-{source.host}-{source.port}.db`，相对于进程工作目录。默认（`daily`）即 `infodba_schema/chunk_iter-<host>-<port>.db`（如 `infodba_schema/chunk_iter-127.0.0.1-20000.db`）；`once` / `ticket` 预设的进度表名为 `chunk_iter_once` / `chunk_iter_{ticket_id}`，文件名随之不同。文件名带 source 的 host+port，同机跑多个实例时不会互相锁表或串用进度。
  > 目录名恰好与工作空间库同名，但它是运行机上的**本地目录**，与 MySQL 里那个库无关；同目录下还会有 `-wal` / `-shm` 文件。
- **PRAGMA 调优**：`journal_mode=WAL`、`synchronous=NORMAL`、`busy_timeout=5000`、`temp_store=MEMORY`、`mmap_size=64MiB`、`journal_size_limit=16MiB`。
- **每张表只保留一行**状态，因此文件很小。

```sql
CREATE TABLE IF NOT EXISTS "chunk_iter" (
  db            TEXT    NOT NULL,
  tbl           TEXT    NOT NULL,
  chunk_no      INTEGER NOT NULL DEFAULT 1,
  chunk_index   TEXT    NOT NULL,   -- 用于切分的索引名
  chunk_size    INTEGER NOT NULL,
  chunk_rows    INTEGER NOT NULL,
  current_bound TEXT,               -- 迭代游标（JSON 序列化）
  status        TEXT    NOT NULL DEFAULT 'pending',  -- pending / doing / done / skip
  skip_reason   TEXT,               -- no_table_status / unsupported_engine / no_suitable_index / schema_mismatch / table_unreadable
  remark        TEXT,
  index_order   TEXT    NOT NULL DEFAULT '',  -- force_asc / native；空串表示旧版本遗留、模式未知
  PRIMARY KEY (db, tbl)
)
```

使用说明：

- 可直接用 `sqlite3` 查看进度：

  ```bash
  sqlite3 infodba_schema/chunk_iter-127.0.0.1-20000.db \
    "SELECT db, tbl, chunk_no, status, skip_reason FROM chunk_iter ORDER BY db, tbl;"
  ```

- 校验完成后默认**删除迭代表**（`keep_iter_db: false`）；调试时设 `keep_iter_db: true` 保留。
- 断点续跑依赖该文件，**换运行机续跑需一并带上**。
- 换 `index_order` 前必须删掉该文件，否则 resume 会因为模式不一致报错；详见 [分块方向（index_order）](#分块方向index_order)。
- 升级前生成的老文件缺少 `index_order` 列时，启动会自动补列（值为空串）。空串表示分块模式未知，
  resume 会拒绝续跑，需要删文件重来。
- **降级回滚需删文件**：`skip_reason` 新增了 `table_unreadable` 取值，旧版本反序列化该值会失败，
  回滚到旧二进制前请先删掉 SQLite 进度文件（或改用 `resume: false`）。

## CLI 参数与子命令

优先级：CLI 参数 > 配置文件 > 内置默认值。

```
USAGE:
    mysql-table-checksum [OPTIONS] [COMMAND]

COMMANDS:
    gen-config [PRESET] --bk-cloud-id <ID> --nginx-address <ADDR[,ADDR...]> [--port <P> ...] [--ticket-id <ID>]
        调用平台反向接口生成运行配置，写入当前目录
        PRESET: once（一次性）| ticket（单据轮次）| daily（日常轮转），默认 daily
    reschedule -c/--config <PATH> --staff <NAME>
        向 mysql-crond 重新注册当前实例的定时任务
    config-template [PRESET] [--ticket-id <ID>]
        生成预设配置模板到标准输出
        PRESET: once（一次性）| ticket（单据轮次）| daily（日常轮转），默认 daily
        --ticket-id: ticket 预设必填，只允许字母、数字和下划线
    grant-sql [--workspace-db <DB>]
        输出建号 / 授权 SQL（纯 GRANT 与 CREATE USER + GRANT 两个版本），默认库 infodba_schema
    terminate
        向运行中的实例发送 terminate 指令（需要 -c 指定同一份配置文件）

OPTIONS:
    -c, --config-path <PATH>    配置文件路径（除 config-template / grant-sql 等子命令外必填）
    -u, --username <USERNAME>   MySQL 用户名（覆盖配置文件）
    -p, --password <PASSWORD>   MySQL 密码（覆盖配置文件，避免密码明文写入文件）
        --resume <true|false>   断点续跑（覆盖配置文件）
    -h, --help                  显示帮助
```

> `-c` 写在子命令前面：`mysql-table-checksum -c config.yml terminate`。

### 用法示例

```bash
# 生成预设配置文件
./mysql-table-checksum config-template daily > config.yml
./mysql-table-checksum config-template ticket --ticket-id 123 > config.yml
./mysql-table-checksum config-template once > config.yml

# 调用平台反向接口生成运行配置
./mysql-table-checksum gen-config --bk-cloud-id 1 --nginx-address 127.0.0.1:8080
./mysql-table-checksum gen-config daily --bk-cloud-id 1 --nginx-address 127.0.0.1:8080 --port 3306
./mysql-table-checksum gen-config ticket --ticket-id 123 --bk-cloud-id 1 --nginx-address 127.0.0.1:8080

# 向 mysql-crond 重新注册定时任务
./mysql-table-checksum reschedule -c config.yml --staff admin

# 输出建号 / 授权 SQL
./mysql-table-checksum grant-sql
./mysql-table-checksum grant-sql --workspace-db infodba_schema

# 最简用法：配置文件包含所有参数
./mysql-table-checksum -c config.yml

# 配置文件 + CLI 覆盖密码（避免密码写入配置文件）
./mysql-table-checksum -c config.yml -p "$MYSQL_PASSWORD"

# 覆盖用户名和密码
./mysql-table-checksum -c config.yml -u checksum_user -p "$MYSQL_PASSWORD"

# 断点续跑
./mysql-table-checksum -c config.yml --resume true

# 优雅停止运行中的实例（需该实例 stoppable: true）
./mysql-table-checksum -c config.yml terminate
```

### gen-config

调用平台反向接口，为本机实例生成并写入运行配置：

- 参数：
  - `--bk-cloud-id <ID>`：业务云 ID
  - `--nginx-address <ADDR>`：nginx 反向代理地址，支持重复或逗号分隔
  - `--port <PORT>`：实例端口，支持重复或逗号分隔；不传时取本机全部实例
  - `[PRESET]`：`once` / `ticket` / `daily`，默认 `daily`；`ticket` 需要 `--ticket-id`
- 调用接口：
  - `mysql/checksum_config`：获取每实例的校验配置
  - `mysql/list_instance_info`：获取实例拓扑，填充 source / target
- 生成规则：
  - `master` / `repeater`：`source` 为本实例，target 取 `list_instance_info` 的 `receivers`；优先把 `is_standby` 的从库作为 `lead_target`，其余进 `other_targets`
  - `slave`：仍然生成配置，`source` 为本实例、不填 target；程序启动后按 `inner_role` 直接退出
  - `master` / `repeater` 没有 `receivers`：跳过，不生成配置
  - `filter` 规则按 Go `SetFilter` 处理：含 `*` / `?` / `%` 的转正则并用 `|` 拼接，其余进普通列表；忽略库额外追加 `bak_%`
  - `run-time` 映射到 `timeout`
- 输出目录：当前工作目录，成功 / 跳过信息打印到标准输出
- 文件名：
  - `daily`：`checksum_{port}.yaml`
  - `once`：`checksum_{port}_once.yaml`
  - `ticket`：`checksum_{port}_{ticket_id}.yaml`

## resume 与 auto_renew

程序运行涉及两类持久化状态：

- **SQLite chunk_iter 表**（source 运行机本地文件）：记录每张表的迭代进度（pending / doing / done / skip）
- **MySQL 结果表**（source + 所有 target 的 `infodba_schema.checksum`）：记录校验结果。正常 chunk 结果只写 target，source 上只有跳过表的记录（见 [MySQL 结果表](#mysql-结果表)）

`resume` 决定「中断后能不能接上」，`auto_renew` 决定「跑完之后结果表怎么处理」。日常不需要手拼这两个开关，`config-template` 已按场景打包成预设：

| 预设 | resume | auto_renew | 语义 |
|------|--------|------------|------|
| `daily` | `true` | `true` | 日常轮转：跑完自动归档清空、开下一轮 |
| `ticket` | `true` | `false` | 单据轮次：可续跑，跑完结果留给消费端，再次启动提示 nothing to do |
| `once` | `false` | `false` | 一次性：全新跑一轮，不可续跑 |

两个开关的 4 种组合：

| resume | auto_renew | 适用场景 | 跑完一轮后 | 下次启动 |
|--------|-----------|----------|-----------|----------|
| `true` | `true` | **日常常规校验**：cron 定时跑、无人值守 | 结果归档到 `{result_tbl}_history` 并清空结果表；删除本地进度表 | 直接开新一轮，无需人工介入 |
| `true` | `false` | **一次性校验**：结果要人工确认后再跑下一轮 | 结果留在结果表（含跳过表的行）；删除本地进度表 | 结果表里存在当前 source 的行 → **报错退出**，列出是哪台实例、多少行，人工清空后重跑 |
| `false` | `true` | **无效组合** | — | 配置校验直接拒绝：`auto_renew requires resume=true` |
| `false` | `false` | **干净环境一次性**：交付 / 验收前跑一遍 | 结果留在结果表；删除本地进度表 | 结果表里存在当前 source 的行 → **报错退出**，必须先清空这些行或换 `workspace.result_tbl` 才能再跑 |

补充说明：

- `true` / `true`：唯一能反复自动跑的组合。中断了能续，跑完了能自动归档清空，结果表长期保持"刚跑完那一轮"的状态（归档在 `*_history`）。
- `true` / `false`：适合"看一眼结果再决定下一步"的场景。注意跑完之后**必须手工清结果表**，否则下次启动会被拦下（这是为了防止上一轮的旧行被当成当前的不一致）。
- `false` / `false`：严格模式，要求结果表里没有当前 source 的行、进度表不存在。适合交付、验收这类只跑一次的场景；第二次跑之前必须先清空结果表。
- `false` / `true`：`auto_renew` 只在续跑流程里生效，单独打开没有意义，启动即报错。

启动时按顺序检查 MySQL 结果表和 SQLite chunk_iter 表，根据配置和状态决定行为（结果表只检查当前 source 写入的行，其他 source 的行和哨兵行不算）：

| resume | auto_renew | MySQL 结果表 | SQLite chunk_iter | 有未完成任务 | 行为 |
|--------|-----------|-------------|-------------------|----------|------|
| false | false | 无当前 source 行 | 不存在 | — | 新建两边，初始化任务，开始校验 |
| false | false | 有当前 source 行 | 任意 | — | **报错退出**（提示使用 `--resume`） |
| false | false | 无当前 source 行 | 已存在 | — | **报错退出**（进度表已存在） |
| true | false | 无当前 source 行 | 不存在 | — | 新建进度表，初始化任务，开始校验 |
| true | false | 有当前 source 行 | 不存在 | — | **报错退出**（列出实例/行数，要求先清空结果表） |
| true | false | 任意 | 已存在 | 有 | 从断点继续校验（doing 优先于 pending） |
| true | false | 任意 | 已存在 | 无 | **正常退出**，打印"已全部完成" |
| true | true | 无当前 source 行 | 不存在 | — | 新建进度表，初始化任务，开始校验 |
| true | true | 有当前 source 行 | 不存在 | — | 先归档 + 清空结果表，再新建进度表，开始校验 |
| true | true | 任意 | 已存在 | 有 | 从断点继续校验（doing 优先于 pending） |
| true | true | 任意 | 已存在 | 无 | 归档 + 清空结果表 → 删进度表 → 重新初始化 → 开始新一轮 |
| false | true | 任意 | 任意 | — | **报错退出**（`auto_renew` 要求 `resume=true`） |

> `resume=false` 要求结果表里没有当前 source 的行、进度表不存在，任一命中即报错。`resume=true` 时若进度表不存在，`auto_renew=false` 会要求结果表里没有当前 source 的行（避免旧行被当成当前的不一致），`auto_renew=true` 则先归档清空当前 source 的行再开始；进度表存在时则只看有没有未完成任务。

### 归档流程

`resume: true` + `auto_renew: true` 时，每轮**正常跑完**（不是被中止）就立刻归档，在 source + 所有 target 上各执行一遍：

1. `CREATE TABLE IF NOT EXISTS {result_tbl}_history`（如 `checksum_history`），列与结果表相同，主键额外包含 `ts`
2. 淘汰过期归档：`DELETE FROM ... WHERE ts < NOW() - INTERVAL 14 DAY LIMIT 1000`，循环到删完
3. `INSERT IGNORE INTO {result_tbl}_history SELECT * FROM {result_tbl} WHERE master_ip = source.host AND master_port = source.port` — 只转存当前 source 的结果（跳过哨兵）
4. `DELETE FROM {result_tbl} WHERE master_ip = source.host AND master_port = source.port LIMIT 1000`，循环到删完 — 只清当前 source 的行，不清其他 source 的行
5. 删除本地 SQLite chunk_iter 表

几个约束和取舍：

- **按 source 隔离**：归档和清表都带 `master_ip`/`master_port` 条件，共享实例上 repeater 自己和其他 master 的结果互不影响。
- **不用 `TRUNCATE`**：部分版本 / 中间件上它的行为不一致（隐式提交、表锁、DDL 语义），统一改成分批 `DELETE`。
- **淘汰和清空都按 1000 行一批**：一条语句删全表会变成大事务，长时间持锁、undo 膨胀。
- **`INSERT IGNORE`**：清空结果表是分批的，中途失败会在历史表里留下部分归档；下次重新归档时重复行按主键跳过，不会因为 1062 把启动卡死。
- **归档表保留 14 天**（按 `ts`），写入前先淘汰更早的数据，避免无限增长。
- 被中止（过载 / `timeout` / `terminate`）时**不归档、不删进度表**，下次启动继续跑。

归档表索引：

| 索引 | 用途 |
|------|------|
| `PRIMARY KEY (master_ip, master_port, db, tbl, chunk, ts)` | 归档行唯一，支持多轮结果共存 |
| `KEY ts_db_tbl (ts, db, tbl)` | 按时间淘汰（`WHERE ts < ...` 走最左前缀 `ts`） |
| `KEY db_tbl_ts (db, tbl, ts)` | 按表翻历史（`WHERE db=? AND tbl=? ORDER BY ts`） |

> `CREATE TABLE IF NOT EXISTS` 不会给已存在的表补索引。如果历史表是旧版本或手工建的，需要自行 `ALTER TABLE ... ADD KEY db_tbl_ts (db, tbl, ts)`。

### 典型场景

场景 1：日常常规校验（预设 `daily`），cron 每天跑一次、无人值守：

```yaml
resume: true
auto_renew: true
```

```bash
# 有未完成任务 → 接着跑；全部完成 → 归档 + 清空结果表 + 开新一轮
0 2 * * * /usr/local/bin/mysql-table-checksum -c /etc/checksum.yml
```

场景 2：单据轮次（预设 `ticket`），结果留给消费端，可续跑：

```yaml
resume: true
auto_renew: false
```

```bash
./mysql-table-checksum config-template ticket --ticket-id 123 > ticket.yml
./mysql-table-checksum -c ticket.yml
# 结果表为 infodba_schema.checksum_123，跑完再次启动只提示 nothing to do
```

场景 3：一次性校验（预设 `once`），交付 / 验收前跑一遍：

```yaml
resume: false
auto_renew: false
```

```bash
# 结果表为 checksum_once；要求结果表里没有当前 source 的残留、进度表不存在，否则启动即报错
./mysql-table-checksum config-template once > once.yml
./mysql-table-checksum -c once.yml
```

> `auto_renew: true` + `resume: false` 是无效组合，配置校验会直接拒绝启动。

## 快照对齐（align_snapshot）

### 安全防御预检

对齐前会在每轮尝试之前执行一次只读预检（`align_precheck`），失败直接拦下本轮对齐；预检只读、不加锁、不修改复制状态。

| 检查项 | 对象 | 判据 | 覆盖场景 |
|------|------|------|------|
| 长事务 | source + 所有 target | 未提交事务时长 ≥ 3s（`innodb_trx`，排除自身连接） | 1. 长事务阻塞 FTWRL<br>2. MDL 级联阻塞 |
| 长查询 | source + 所有 target | 活跃语句时长 ≥ 3s（`processlist`，排除 `Sleep` 等非查询命令） | 1. 长查询阻塞 FTWRL<br>2. 等待 MDL 的 DDL、查询 |
| 元数据锁 | source + 所有 target | 1. `processlist` 有等锁会话（`Waiting for table metadata lock` / `table flush` / `global read lock`）<br>2. `metadata_locks` 有 `PENDING` 锁<br>3. 有 `EXCLUSIVE` 锁（活跃 DDL）<br>4. 有 `EXPLICIT` 锁或 `GLOBAL` / `BACKUP LOCK`<br>5. `table_handles.EXTERNAL_LOCK` 非空 | 1. MDL 排队加剧级联<br>2. 正在执行的短 DDL<br>3. 残留全局读锁 / 备份锁<br>4. `LOCK TABLES` 持有者（Sleep 连接） |
| 线程负载 | source + 所有 target | `Threads_running` ≥ 阈值（默认 25） | 高并发下 MDL 排队级联 |
| 同步健康与延迟 | 所有 target | 原生：<br>1. 复制关系指向 source<br>2. IO / SQL 线程 `Yes`、errno 为 0<br>3. 无残留 `Until_Condition`<br>4. 位点同 binlog 文件、差值 ≤ 10MB 且不超前<br>DTS：<br>1. `stage = Running`<br>2. 无残留 `until_position`<br>3. 位点同文件、差值 ≤ 10MB | 1. 复制线程停止或报错<br>2. 复制关系漂移<br>3. 残留 until 条件<br>4. 复制延迟过大 |

#### 失败处理

- 预检失败不会触发 `align_safe_guard`（此时尚未停复制、未加锁、连接未失效），也不重连；按对齐重试的同样退避（1s → 3s → 9s → 10s，最多 5 次）重试，仍失败才终止本轮对齐。
- 命中多个实例 / 多个检查项时先聚合，一次性报错并带出实例、事务 / 查询 / 位点 / 锁的关键信息。

#### 阈值

| 项 | 阈值 | 说明 |
|------|------|------|
| 长事务 | 3s | `LONG_TRX_SECS` |
| 长查询 | 3s | `LONG_QUERY_SECS` |
| 复制位点差值 | 10MB | `MAX_LAG_BYTES`，要求同 binlog 文件且不超前 |
| 线程负载 | `throttle.metrics.thread_running`（默认 25） | 与限流配置共用（见 [负载控制（throttle）](#负载控制throttle)） |

#### 元数据锁检查说明

- `processlist` 等待态：抓 `STATE` 含 `metadata lock` / `global read lock` 或为 `Waiting for table flush` 的会话，5.5+ 通用，作为旧版本 / 探针未开启时的兜底。
- `metadata_locks`：
  - `LOCK_STATUS = 'PENDING'`：已有 MDL 在排队。
  - `LOCK_TYPE = 'EXCLUSIVE'`：DDL 正在执行。
  - `LOCK_DURATION = 'EXPLICIT'` 或 `OBJECT_TYPE` 为 `GLOBAL` / `BACKUP LOCK`：残留全局读锁或备份锁。
  - 排除 `COMMIT`（与 `GLOBAL` 成对出现，避免重复）、`USER LEVEL LOCK`（`GET_LOCK()`）、`LOCKING SERVICE`。
- `table_handles`：`EXTERNAL_LOCK` 非空，抓 `LOCK TABLES ... READ/WRITE` 持有者（连接在 `processlist` 里可能显示为 `Sleep`）。
- 所有查询都通过 `performance_schema.threads` 映射 `processlist_id` 并排除自身连接。

#### 版本兼容

| 能力 | 5.5 / 5.6 | 5.7 | 8.0 |
|------|-----------|-----|-----|
| 长事务 / 长查询 / 线程负载 | 可用 | 可用 | 可用 |
| 同步健康（原生复制） | `SHOW SLAVE STATUS` | `SHOW SLAVE STATUS` | `SHOW REPLICA STATUS`（8.0.22+） |
| 元数据锁：`processlist` 等待态 | 可用 | 可用 | 可用 |
| 元数据锁：`metadata_locks` | 无此表，自动跳过 | 5.7.5+ 有 | 有 |
| 元数据锁：`table_handles` | 无此表，自动跳过 | 5.7.3+ 有 | 有 |
| 元数据锁：`events_statements_current` | 5.5 无（随 `metadata_locks` 一起跳过） | 有 | 有 |

- 查询 `performance_schema` 表报“表 / 库不存在”（错误码 `1146` / `1109` / `1049`）时自动跳过对应子项，不影响其他检查。
- 5.7 上若 `wait/lock/metadata/sql/mdl` 探针未开启，`metadata_locks` 为空（不报错，其余子项照常）。
- 5.5 / 5.6 按 `MySQL57` 方言走旧语法；元数据锁仅有 `processlist` 兜底，`LOCK TABLES` 的 `Sleep` 持有者抓不到。
- 社区版 5.5 / 5.6 不在支持范围；5.5 / 5.6 仅支持 `tmysql`。8.0 需 8.0.22+（`SHOW REPLICA STATUS` / `STOP REPLICA` 语法限制，与对齐流程一致）。

### 启用与前置校验

仅在 `synced: true` 时启用。启动时先做一次同步关系校验（`confirm_sync`），按 target 自身配置分派：未配 `dts_master_addr` 的走原生复制，要求 `SHOW REPLICA STATUS`（5.7 及更早为 `SHOW SLAVE STATUS`）有结果、`Source_Host:Source_Port` 指向 source、`Replica_IO_Running = Yes`；配了 `dts_master_addr` 的走 DTS，要求任务 `stage = Running`（见 [DTS 同步](#dts-同步非原生复制)）。任一不满足直接报错退出。

### 对齐流程

以 MySQL 8.0 为例：

1. 所有 target：`STOP REPLICA`
2. source：`FLUSH TABLES WITH READ LOCK`（受 `lock_wait_timeout` 约束）→ `SHOW MASTER STATUS` 读取当前 file/pos → `START TRANSACTION WITH CONSISTENT SNAPSHOT` → `UNLOCK TABLES`
3. 每个 target：`START REPLICA UNTIL` 到上述 file/pos → 轮询 `SHOW REPLICA STATUS` 直到追上位点 → `FLUSH TABLES WITH READ LOCK` → `START TRANSACTION WITH CONSISTENT SNAPSHOT` → `UNLOCK TABLES` → `START REPLICA`，随后**回读确认** SQL / IO 线程已恢复运行
4. 之后所有校验查询都基于这两个一致性快照，全程无锁

> MySQL 5.7 及更早（含 5.5 / 5.6）使用等价的旧语法：`STOP SLAVE` / `SHOW MASTER STATUS` / `START SLAVE UNTIL` / `SHOW SLAVE STATUS`。

### 异常处理与重试

- **异常保护**：对齐失败时自动清理——`KILL` source 与 target 的快照连接并把复制拉回来，不留全局锁、不让从库停摆。
- **恢复必须确认**：`START REPLICA` 返回成功**不代表**线程在跑（MySQL 文档明确警告该语句不校验接收线程是否连上；8.0.26 之前遇到 MTS gap 时更只回一个 warning、applier 并不会启动）。因此每次拉回复制后都会回读 `SHOW REPLICA STATUS`，确认 `Replica_SQL_Running` 与 `Replica_IO_Running` 都为 `Yes`；未恢复则退避 500ms 重发，最多 3 次。仍然失败时打印 `error!`，并把 `Last_SQL_Errno` / `Last_SQL_Error` / `Until_Condition` 一并写入日志，本轮对齐以失败告终——收尾失败的错误会覆盖原始对齐错误，因为它比对齐失败严重得多。
- **不受中止方式影响**：`STOP REPLICA` 与 `START REPLICA` 总是成对出现。过载中止、`terminate`、`SIGTERM`、`timeout` 到点都只会在 chunk 边界上协作式停下，不会把 future 从中间丢弃，因此不会留下"复制停着跑路"的状态。
- **自动重试**：清理后重建连接并重新对齐，退避间隔 1s → 3s → 9s → 10s（封顶），最多尝试 5 次（含首轮）；全部失败才报错退出。FTWRL 超时多为瞬时 MDL 冲突，重试可避免一次抖动就让整个校验任务作废。

### 快照刷新与释放

- **快照刷新**：每张表校验完成后，若快照持有时长达到 `re_align_interval`，则 `COMMIT` 释放旧快照并重新执行上述对齐，避免长事务撑大 undo log。
- **释放**：整个校验结束时对所有连接 `COMMIT` 释放快照（受 `commit_timeout` 约束）。

### 配置项

| 字段 | 默认 | 说明 |
|------|------|------|
| `lock_wait_timeout` | `2s` | FTWRL 锁等待超时 |
| `wait_slave_until_timeout` | `10s` | 等待从库追上指定位点的超时 |
| `re_align_interval` | `30m` | 快照自动刷新间隔 |
| `commit_timeout` | `2s` | 释放快照时 COMMIT 超时 |
| `stop_slave_wait_timeout` | `2s` | `STOP REPLICA` 超时 |

## DTS 同步（非原生复制）

source 与 target 之间由 DTS 承载同步时，target 上无法用 `STOP REPLICA` / `START REPLICA UNTIL` 控制同步。在 `lead_target` 或 `other_targets` 的任意一项上配置 `dts_master_addr`，该 target 的同步控制就整体切到 DTS 管控接口；未配置的仍走原生复制，两者可以混用。

```yaml
lead_target:
  host: "192.168.0.2"
  port: 3306            # target 自己的 MySQL 端口
  dts_master_addr:      # DTS 管控口，不是 MySQL 端口
    host: "192.168.0.9"
    port: 18301
```

分派依据是 **target 自己**的 `dts_master_addr`，与 source 版本无关——否则「8.0 源 + 5.7 目标」会给目标端发它不认识的 `REPLICA` 语法。

### 启动解析

1. `GET /api/v1/sources`：找出 `host:port` 与 source 一致的 `source_name`（可能有多条候选）
2. `GET /api/v1/tasks`：用「target 的 host/port + 候选 `source_name`」收敛出唯一 task

必须恰好命中 1 条，0 条或多条都直接报错退出——不会猜一个去停，停错任务的代价不可逆。解析出的 task 名与 source 名会写进日志和连接上下文。

### 校验与对齐

| 动作 | 原生复制 | DTS |
|------|---------|-----|
| 同步关系校验 | `SHOW REPLICA STATUS`，检查 `Source_Host` / `Replica_IO_Running` | `GET /tasks/{task}/status`，要求 `stage = Running` |
| 暂停 | `STOP REPLICA` | `POST /tasks/{task}/stop` |
| 追指定位点 | `START REPLICA UNTIL` | `POST /tasks/{task}/start` + `until {binlog_file, binlog_pos}` |
| 到位判定 | 轮询 `SHOW REPLICA STATUS` 看 `Master_Log_File` / `Read_Master_Log_Pos` | 轮询 status，位点相等**且** `stage = Paused` |
| 恢复 | `START REPLICA` + 回读线程状态 | `POST /tasks/{task}/start`（请求体 `{}`）+ 回读 `stage = Running` |

细节：

- **位点归一化**：DTS 汇报的同步位点形如 `binlog20000|000001.000956`，`|` 之后是它自己的序号；工具还原成 `binlog20000.000956` 后与 source 侧 `SHOW MASTER STATUS` 直接比较。
- **必须等到 `Paused`**：位点追上了但任务还在写，快照点会越过目标位点，后续全是对不齐的假差异，所以位点相等之后还要等 `stage = Paused`。
- **越位即报错**：syncer 位点超过目标位点说明任务被别处动过，直接失败，不硬开快照。
- **到位后 `error_msg` 有内容是正常的**：DTS 把「追到 until 位点后暂停」也写在该字段里，成功判据只看 `until_synced` / `stage`。
- **恢复要回读**：接口受理 `start` 不等于任务真的跑起来，回读确认 `stage = Running`；未恢复则 500ms 退避重发，最多 3 次。
- **只对 DTS target 发请求**：未配 `dts_master_addr` 的 target 不产生任何 DTS 请求。

### 配置校验

以下情况启动即报错：

- 配了 `dts_master_addr` 但 `synced: false`（DTS 对齐只在 `synced: true` 时生效，静默失效比报错更难查）
- `dts_master_addr.host` 为空
- `dts_master_addr.port` 超出 `1..=65535`
- `dts_master_addr` 与 target 自身的 `host:port` 完全相同（几乎必然是把 MySQL 端口抄成了管控口）

### 验证结果

静态与动态两轮端到端验证均通过：

- **静态测试**（源无写入）：119 张表、2.99 亿行、3.8 万个 chunk，0 差异
- **动态测试**（源持续 UPDATE / REPLACE，约 175 QPS）：0 差异
- **写入停止后全量复核**：119 张表两端 `CHECKSUM TABLE` + `COUNT(*)` 全部一致
- **DTS 影响**：单轮 17 ~ 18 次对齐，每次停顿 0.1 ~ 0.3 s，`lag` 全为 0，无重试
- **收尾**：两轮结束后任务均为 `Running`，`until_binlog` 为空，没有把任务留在 `Paused`
- 全程 0 WARN / 0 ERROR

## 负载控制（throttle）

在 source 上周期性检查 `SHOW GLOBAL STATUS LIKE 'Threads_running'`：

- `Threads_running >= metrics.thread_running`（默认 `25`）判定为过载；
- 过载时暂停 source 侧校验，每 3 秒复查一次，最长等待 `wait_timeout`（默认 `30s`），负载回落后自动继续；
- 检查本身带 2 秒超时，超时按未过载处理，不阻塞主流程；
- 等待 `wait_timeout` 仍未恢复（或检查本身报错）时**中止本轮**：打 `overload guard aborted this round`，以非 0 退出码退出，**SQLite 进度保留**，下次 `--resume` 可接着跑。

> 中止是**协作式**的：监控跑在后台任务里，只通过取消标志通知主流程，在 chunk 边界生效。它不会丢弃正在执行的校验 future —— 否则若丢弃点正好落在快照对齐的 `STOP REPLICA` 与 `START REPLICA` 之间，从库会永久停在 SQL 线程停止状态。

| 字段 | 默认 | 说明 |
|------|------|------|
| `throttle.wait_timeout` | `30s` | 过载时最长等待恢复时间 |
| `throttle.metrics.thread_running` | `25` | `Threads_running` 阈值 |

## 建号授权（grant-sql）

> **`grant-sql` 只是辅助生成 SQL 文本，不会连接 MySQL、也不会创建账号或授权。**
> 命令只把建议的 SQL 打印到标准输出，具体执行由使用者自己完成（例如复制到 MySQL 客户端手工执行）。

```bash
./mysql-table-checksum grant-sql
# 指定工作空间库（与 workspace.db 一致）
./mysql-table-checksum grant-sql --workspace-db infodba_schema
```

输出两个版本，账号密码用 `<user>` / `<password>` 占位，执行前替换：

- **版本一：纯 GRANT**（账号已存在时，只补授权）
- **版本二：CREATE USER + GRANT**（账号不存在时，建号并授权）

```sql
# ---- 版本一：纯 GRANT（账号已存在）----
GRANT SELECT, PROCESS, RELOAD, REPLICATION CLIENT, SUPER ON *.* TO '<user>'@'%';
GRANT ALL ON `infodba_schema`.* TO '<user>'@'%';

# ---- 版本二：CREATE USER + GRANT（账号不存在）----
CREATE USER IF NOT EXISTS '<user>'@'%' IDENTIFIED WITH mysql_native_password BY '<password>';
GRANT SELECT, PROCESS, RELOAD, REPLICATION CLIENT, SUPER ON *.* TO '<user>'@'%';
GRANT ALL ON `infodba_schema`.* TO '<user>'@'%';
```

权限说明（主从每个实例都要执行）：

| 权限 | 用途 |
|------|------|
| `SELECT` | 读业务表、`SHOW TABLE STATUS` / `SHOW CREATE TABLE` |
| `PROCESS` | `SHOW GLOBAL STATUS` 取 `Threads_running`（限流） |
| `RELOAD` | `FLUSH TABLES WITH READ LOCK`（对齐快照） |
| `REPLICATION CLIENT` | `SHOW MASTER STATUS` / `SHOW SLAVE STATUS`（取位点） |
| `SUPER` | `STOP SLAVE` / `START SLAVE UNTIL`（5.x 必需，8.0 可用但已废弃） |
| `ALL ON <workspace.db>.*` | 建/读写结果表与归档表 |

版本差异（命令输出中也附带说明）：

- MySQL 5.5：无 `CREATE USER`，用 `GRANT ... IDENTIFIED BY '<password>'`
- MySQL 5.6：`CREATE USER '<user>'@'%' IDENTIFIED BY '<password>';`（无 `IF NOT EXISTS` / `IDENTIFIED WITH`）
- MySQL 8.0：不想给 `SUPER` 时换成动态权限 `REPLICATION_SLAVE_ADMIN`

## 启动错峰与外部控制

### 启动错峰（stagger）

所有实例同时被 cron 拉起会一起压主从，因此启动时先错峰再进入校验：

1. 按 `source.port % 4` 把实例分成 4 组，每组共用一把文件锁 `/tmp/.dbm_checksum_stagger_<0..3>.lock`
2. 拿不到锁就每 10 秒重试一次，并打印 `checksum stagger wait`
3. 拿到锁后睡眠 `3min + 0~60s 随机抖动`，睡完释放锁
   - 同组实例被串行错开，间隔至少 3 分钟
   - 同机多实例（3306/3307/...）落到不同组，不会同时压同一台机器
4. 等待期间 control socket 已绑定，收到 `terminate` 会立刻结束等待并退出（打印 `cancelled during stagger wait, exit`）

### 单例与外部控制（control socket）

启动时先绑定 Unix socket：

- 路径：`/tmp/mysql-table-checksum-rs-<source.host>-<source.port>.sock`（host 中的 `:` `/` `\` 替换为 `_`，同机多实例互不影响）

两个作用：

1. **单例保证**：重复启动时 bind 失败，探测到旧实例存活直接报错 `another instance is already running`
2. **外部停止**：`stoppable: true` 时可通过 socket 发送 `terminate` 优雅停止

推荐用子命令发送：

```bash
./mysql-table-checksum -c config.yml terminate
# terminate accepted（退出码 0）
```

- 子命令会读取同一份配置推导 socket 路径，发送 `terminate`
- 读到 `on`：打印 `terminate accepted`，退出码 0
- 实例 `stoppable: false`：打印 `terminate refused: refused: not stoppable`，非 0 退出
- 实例没在跑：报 `connect /tmp/... failed (instance not running?)`，非 0 退出

也可以直接写 socket（协议为单行文本指令）：

```bash
echo terminate | socat - UNIX-CONNECT:/tmp/mysql-table-checksum-rs-192.168.0.1-3306.sock
```

协议应答：

| 指令 | 条件 | 应答 |
|------|------|------|
| `terminate` | `stoppable: true` | `on`，并触发取消 |
| `terminate` | `stoppable: false` | `refused: not stoppable` |
| 其他 | — | `unknown command` |

> 取消是协作式的：在下一个检查点退出，不会把快照对齐打断在 `STOP REPLICA` 与 `START REPLICA` 之间。

## binary 主键支持

有些业务表拿二进制列当主键，典型是 `BINARY(16)` 存 UUID 或哈希值。

这类表 `pt-table-checksum` 跑不了：表只要大到需要分块，它就会在主库上报错退出，一行都算不出来；只有小到能整表一次扫完的表才碰巧能跑完。

本工具没有这个限制：分块、比对都按二进制原值处理，这类表可以正常校验。

### 实际效果

同一批 93 张 `BINARY(16)` 主键表、共 46 万行数据，两边各跑一遍：

| | 本工具 | pt-table-checksum |
|---|---|---|
| 跑完的表 | 93 / 93 | 75 / 93 |
| 分块 | 正常切成 31~60 块 | 需要分块的 18 张全部失败 |
| 给出的结论 | 93 张 0 差异 | 75 张 0 差异，18 张报「不一致」 |
| 那 18 张的真实情况 | 数据一致 | 根本没算，主库侧结果为空 |

- **pt**：18 张「不一致」是假的——报错留空值，被自己的差异查询判成不一致
- **pt**：75 张能跑完只是表小、整表一块；表一大必须分块，一样失败
- **本工具**：93 张全部跑完，主从各算一遍，数据一致

## 适配 pt-table-sync 修复

**结论：本工具的校验结果可以直接交给 `pt-table-sync` 修复，不需要转换产物，也不需要改造表结构。**

完整闭环已实测：构造 204 处差异 → 全部检出 → 生成 225 条修复语句 → 三批执行 0 报错 → 15 / 15 表 `CHECKSUM TABLE` + `COUNT(*)` 与 source 一致。

### 能适配的原因

pt-table-sync 修复数据只依赖三件事：**哪张表**、**哪个 chunk 范围**、**主键值**。本工具的结果表正好按 pt 的结构写这三样：

| 本工具产物 | pt-table-sync 的依赖 | 状态 |
|---|---|---|
| 结果表列（`master_ip/port`、`db`、`tbl`、`chunk`、`lower_boundary`、`upper_boundary`、`this_cnt`、`master_cnt`、`this_crc`、`master_crc`） | 列名与语义需与 pt-table-checksum 一致，才能 `--replicate` 直读 | 完全一致 |
| `lower_boundary` / `upper_boundary` | pt 转义格式（`,` → `\,`），拼成 `WHERE` 定位 chunk | 一致，直接可用 |
| `chunk_index` | 索引名，决定按哪组列定位 | `force_asc`（默认）下为索引原名，一致 |
| `this_cnt` / `master_cnt` | 判断多行 / 少行，决定发 `DELETE` 还是 `REPLACE` | 一致 |
| `this_crc` / `master_crc` | 只用于标记「这个 chunk 有差异」，**不参与定位** | 口径与 pt 不同，不影响修复 |

关键点：**CRC 口径差异不是适配障碍**。检测由本工具完成，修复由 boundary + 主键完成，pt 从不比对 CRC 值（口径差异见 [数据存储](#数据存储)）。

### 实测覆盖面

修复链路在 3 类主键、5 档行宽、5,000 ~ 5,208 万行的表上验证过：

| 主键形态 | 表 | 行数 / 行宽 | 修复结果 |
|---|---|---|---|
| 单列自增 `BIGINT` | `tcs_db1.t1_2k`、`t1_5k`、`t1_10k` | 13.0M ~ 2.6M / 2K ~ 10K | 56 条语句，4 / 4 表一致 |
| 两列复合 `(a, b)` | `tcs_db3.t3_512b` ~ `t3_10k` | 52.1M ~ 2.6M / 512B ~ 10K | 36 条语句，5 / 5 表一致 |
| `BINARY(16)` | 脱敏业务库 6 张 | 5,000 / 张 | 133 条语句，6 / 6 表一致 |
| 多列类型 | `tcs_db1.t1_col_types` | 20,000 / 22 种列类型 | 修复一致 |

两点值得单独说明：

- **`BINARY(16)` 主键**：`pt-table-checksum` 在这类表上一分块就失败，本工具能校验，且 pt 照样能修——主键被写成 `0x...` 十六进制字面量，实测可执行
- **低基数复合主键**：`a` 只有 50 个取值，boundary 里同一首列值反复出现，三角展开定位正确

差异类型覆盖 `UPDATE`（行数同、CRC 异）、`DELETE`（target 少行）、`INSERT`（target 多行），以及同 chunk 内 `DELETE` + `INSERT` 抵消（行数相同、只剩 CRC 差异）——最后这类只靠行数比对会漏，检出与修复都正确。

### 结果

| 检查项 | 期望 | 实际 |
|---|---|---|
| 检出 | 构造多少检出多少 | 204 处全部检出，0 漏报 0 误报 |
| 语句数 | `REPLACE` = UPDATE + DELETE；`DELETE` = INSERT | 155 / 70 / 0，逐表精确对应 |
| 执行 | 无报错，每条命中目标行 | 225 条 0 报错，无 `0 rows` |
| 复核 | 与 source 一致 | 15 / 15 表 CRC + 行数一致 |

`REPLACE` 的 affected rows 全是 `1`（新增）或 `2`（替换），没有 `0 rows`——不存在「定位失败但静默成功」的假修复。行数变化也与构造的操作数吻合：`t1_5k` −1、`t1_10k` +2、`t3_10k` −1、脱敏业务表 +1。

复核用的是 MySQL 原生 `CHECKSUM TABLE` + `COUNT(*)`，不依赖本工具自证。

### 使用约束

- **`index_order` 必须是 `force_asc`**（默认）：`native` 下 `chunk_index` 带 `:native` 后缀，pt 按「索引不存在」报错；这是有意为之，避免拿降序语义的 boundary 去改错行
- **结果表被归档时指向历史表**：`auto_renew: true` 跑完即清空结果表，`--replicate` 指向 `{result_tbl}_history`
- **不能与 pt 的产物混跑比对 `crc`**：boundary 与行数兼容，`crc` 值不兼容
- **只覆盖有差异的 chunk**：`keep_all_result: false` 下一致 chunk 不落库，pt 也就没有可修的（本就不需要）

未做：修复后没有再跑一轮本工具校验（原生 `CHECKSUM TABLE` 复核判定已足够）；字符串主键（`tcs_db2.t2_*`，值含 `,`、`\N`、空格、中文）未构造差异，其 boundary 转义未在修复链路上验证。

## 限制

不满足条件的表会被**主动跳过**（宁可漏校也不误报）。下面先点名会跳过的场景，细则见后续小节：

- **表引擎**：仅支持 InnoDB，其他引擎及 VIEW 全部跳过
- **索引**：无 PRIMARY KEY 且无可用 UNIQUE KEY 时跳过 —— **pt-table-checksum 的分块同样依赖主键 / 唯一索引**
- **索引列类型**：索引列含 TEXT / BLOB / JSON / BIT / SET / YEAR / GEOMETRY 等类型时该索引不可用
- **索引列语义**：UNIQUE KEY 含 ENUM 列或 nullable 列时跳过
- **复制方式**：仅支持 binlog file/pos 位点体系，不支持 GTID；DTS 同步链路已支持（见 [DTS 同步](#dts-同步非原生复制)），其他第三方同步组件未适配
- **表不可用**：校验期间表被 DROP / ALTER，或表在数据字典里存在但引擎读不了（ibd 丢失、tablespace missing、崩溃标记）时跳过，不中断整轮

### 不支持的表引擎

仅支持 **InnoDB**。其他引擎（MyISAM、MEMORY、ARCHIVE、CSV、FEDERATED、MRG_MyISAM 等）以及 VIEW 都会被跳过。

> 与 pt-table-checksum 的差异：pt 默认只排除 `FEDERATED` 和 `MRG_MyISAM`，MyISAM 等也会校验。本工具有意收紧为仅 InnoDB，因为校验基于 MVCC 快照，非事务引擎无法保证一致性读。

### 不支持的索引 / 表结构

chunk 切分依赖主键或唯一索引，以下情况的表会被跳过：

| 场景 | 说明 |
|------|------|
| 无 PRIMARY KEY 且无 UNIQUE KEY | 无法确定 chunk 边界，直接跳过 |
| 索引列包含不支持的数据类型 | 见下方「不支持的索引列类型」 |
| UNIQUE KEY 包含 ENUM 列 | ENUM 的物理存储顺序与字符串排序不一致，会导致 boundary 查询结果错乱，跳过含 ENUM 列的 UK |
| UNIQUE KEY 包含 nullable 列 | nullable UK 不保证唯一性（NULL ≠ NULL），无法作为可靠的 chunk 切分依据，跳过 |
| PK 不可用且无可用 UK | PK 含不支持类型时会 fallback 到 UK；若所有 UK 也不满足条件，跳过该表 |

### 不支持的索引列类型

索引的**所有列**都必须是以下类型之一，否则该索引不可用：

**支持的类型：**

| 类别 | 类型 |
|------|------|
| 整数 | `TINYINT`、`SMALLINT`、`MEDIUMINT`、`INT`、`BIGINT`（含 `UNSIGNED` 变体） |
| 浮点 | `FLOAT`、`DOUBLE`（含 `UNSIGNED` 变体） |
| 定点 | `DECIMAL`、`DEC`、`NUMERIC`（含 `UNSIGNED` 变体） |
| 字符串 | `CHAR`、`VARCHAR` |
| 枚举 | `ENUM`（仅在 PK 中做类型准入，但 PK/UK 中含 ENUM 列的索引仍会被跳过，见上方规则） |
| 二进制 | `BINARY`、`VARBINARY` |
| 时间 | `DATE`、`TIME`、`DATETIME`、`TIMESTAMP` |

**不支持的类型（出现在索引列中会导致该索引被跳过）：**

`TEXT`、`BLOB`、`TINYTEXT`、`TINYBLOB`、`MEDIUMTEXT`、`MEDIUMBLOB`、`LONGTEXT`、`LONGBLOB`、`JSON`、`BIT`、`SET`、`YEAR`、`GEOMETRY` 及其他未列出的类型。

> 这里限制的只是**索引列**。表里的非索引 LOB 列不影响校验，会正常参与 CRC 计算（例如 binary 主键表的 `dataBlob longblob` 列，见 [binary 主键支持](#binary-主键支持)）。

### 其他限制

- **仅支持 file/pos 位点**：当前快照对齐基于传统 binlog file + position，暂不支持 GTID 模式（DTS 同步已支持，见 [DTS 同步](#dts-同步非原生复制)）
- **slave 延迟过大时不适用**：快照对齐需要等待 slave 追到指定位点，延迟过大会导致等待超时
- **长事务影响**：校验期间 source 和 target 各持有一个只读长事务（undo log 无法 purge），通过快照自动刷新（`re_align_interval`）缓解

### 运行期间表消失或读不了

整轮校验是持着一致性快照一口气跑完的，期间业务侧照常 DDL、运维侧也可能在搬文件。以下错误只影响单张表，**不会中断整轮**：表被标记为 skip 后继续下一张，`remark` 里会带上具体 errno。

| MySQL errno | 典型报错 | 归类 |
|---|---|---|
| 1146 | `Table 'db.tbl' doesn't exist` | 表已 DROP |
| 1412 | `Table 'db.tbl' has changed, please retry transaction` | 快照期间被 ALTER / TRUNCATE |
| 1932 | `Table 'db.tbl' doesn't exist in engine` | ibd 文件丢失 |
| 1812 | `Tablespace is missing for table` | tablespace 丢失 |
| 1815 | `Tablespace has been discarded for table` | `DISCARD TABLESPACE` 后忘了 `IMPORT` |
| 145 / 1194 | `Table is marked as crashed and should be repaired` | 崩溃标记 / 修复失败 |

> 这一类在线上很常见：**`SHOW TABLES` 能看到表、`SHOW CREATE TABLE` 也能返回，只有真正 `SELECT` 时才报 1932 / 1812**。

与之相对，**实例级故障仍然直接报错退出**：结果表写不进去（被删、磁盘满、权限不足）、连接断开、SQLite 进度文件损坏等。实现上采「先写结果表、再改计划」的顺序 —— 结果表不可用时跳过流程自身就会失败，不会出现「所有表都跳过、报告全空、退出码 0」的假成功。

> 刻意**没有**纳入 `1030`（`Got error N from storage engine`）：它既可能是单表 ibd 损坏，也可能是磁盘满 / IO 故障，一律跳过会把实例级故障掩盖成几千张表的静默跳过。

### 跳过表的结果标记

被跳过的表会在结果表中写入 `this_cnt` / `master_cnt` 为负值的记录（无论 `keep_all_result` 取值），用于区分原因：

| 值 | `skip_reason` | 含义 |
|------|------|------|
| `-1` | `unsupported_engine` | 引擎不支持（非 InnoDB，如 MyISAM、VIEW） |
| `-2` | `no_suitable_index` | 无合适索引（无 PK/UK 或所有索引列类型不支持） |
| `-3` | `schema_mismatch` | source 与 target 表结构不一致 |
| `-4` | `no_table_status` | 表不可校验：`SHOW TABLE STATUS` 无结果、计划残留（表已 DROP）、快照期间定义变更 |
| `-5` | `table_unreadable` | 表存在但引擎读不了：ibd 丢失 / tablespace missing / discarded / 崩溃标记 |

> `-4` 与 `-5` 的区别：`-4` 是「表已经不在、或定义变了」，`-5` 是「表还在、`SHOW TABLES` 能看到、但读它会报错」。排障时看 `-5` 基本可以直接往 ibd / tablespace 上查。
>
> 跳过记录的 `this_cnt` 与 `master_cnt` 相等、`this_crc` 与 `master_crc` 相等，因此**不会**被 `WHERE this_crc <> master_crc OR this_cnt <> master_cnt` 的差异查询命中；需要单独统计时按负值过滤：`WHERE this_cnt < 0`。

> 跳过记录无论 `keep_all_result` 取值都会写入结果表，便于用负值标记区分跳过原因。
> 每个实例各写一份（source 和所有 target）；正常 chunk 结果只写 target，因此 source 的结果表里通常只有这些跳过行（和每轮成功后的 marker 行）。
