# binlogsplitter

把 `mysqlbinlog` 输出里**超大的 `BINLOG '...'` 语句拆成多条小语句**，让单个超大事务 / 超大
单语句（例如一条产生 2GB+ ROW binlog 的 `UPDATE`）可以正常通过管道回放，而不会撞到
`max_allowed_packet` 上限或把目标 `mysqld` 打到 OOM。

```bash
mysqlbinlog mysql-bin.000123 | binlogsplitter --row-event-max-size 100m | mysql -h... -P... -u... -p...
```

问题背景与源码分析见同目录的 [`mysqlbinlog-large-row-event-oom.md`](./mysqlbinlog-large-row-event-oom.md)，
本工具是文档中「**方案二：脚本按批次切分 `BINLOG '...'`**」的实现。

---

## 原理

`mysqlbinlog` 把一条语句的 `Table_map_log_event` + **全部** `Rows_log_event` 合并成**一条**
`BINLOG '...'` SQL，只有遇到 `STMT_END_F` 才闭合引号。于是 2.78GB 的 ROW binlog 会变成
一条约 3.76GB 的单条 SQL，客户端 1 份 + 服务端 3~4 份连续大内存叠加，峰值 10~14GB。

`binlogsplitter` 以**流式**方式改写这条语句：

1. 逐行读取 `BINLOG '` 字面量，用支持 **multi-chunk** 的 base64 解码器还原原始 event 字节
   （`mysqlbinlog` 对每个 event 单独 base64 编码后拼接，每段都带 `=` padding，Go 标准库
   的 base64 无法直接解，这里自己实现）；
2. 按 event header 的 `event_size` 切出一个个完整 event；
3. Rows event 按 `--row-event-max-size` 累积成批；
4. 每批输出成一条独立的 `BINLOG '...'`，批头**重新附带本语句出现过的所有 `Table_map_log_event`**
   （因为每条 `BINLOG` 执行完服务端都会 `slave_close_thread_tables()` 关表）；
5. 给每批**最后一个 Rows event 强制置 `STMT_END_F`（0x0001）**，否则服务端不会
   `cleanup_context()` 清理 `rli->m_table_map`，会留下指向已关闭表的悬空指针；
6. 若源 event 带 CRC32 校验（`binlog_checksum=CRC32`），改完 flags 后**重算末尾 4 字节 CRC32**；
7. 其余所有内容（`SET`、`BEGIN`、`COMMIT`、`SET @@SESSION.GTID_NEXT`、`DELIMITER`、`# at` 注释…）
   **逐字节原样透传**，所以原始事务边界完全保留 —— 拆出来的 N 条 `BINLOG` 仍在同一个
   `BEGIN ... COMMIT` 里。

内存占用只和 `--row-event-max-size` 有关，与输入大小无关。

```text
输入:  BEGIN; BINLOG '<Table_map><Rows_1>...<Rows_N:STMT_END_F>'; COMMIT;
输出:  BEGIN;
       BINLOG '<Table_map><Rows_1>...<Rows_k:STMT_END_F>';
       BINLOG '<Table_map><Rows_k+1>...<Rows_m:STMT_END_F>';
       ...
       BINLOG '<Table_map><Rows_...>...<Rows_N:STMT_END_F>';
       COMMIT;
```

---

## 构建

```bash
cd cmd/binlogspliter
make build          # => build/binlogsplitter
make build-linux    # => build/binlogsplitter-linux-amd64
```

## 用法

```text
Usage:
  binlogsplitter [flags]

Flags:
  -s, --row-event-max-size string   单条 BINLOG '...' 中 rows event 的最大原始(解码后)字节数，
                                    支持 16m / 100m / 1g 等写法 (default "64m")
  -c, --chunk-commit                给每条切分出的 BINLOG '...' 加独立 BEGIN/COMMIT，
                                    并强制 FOREIGN_KEY_CHECKS=0、结束后恢复原值
                                    （放弃原子性，换取小事务）
  -f, --file string                 从文件读取（默认 stdin）
  -r, --result-file string          输出到文件（默认 stdout）
      --base64-line-length int      输出 base64 折行宽度 (default 76)
  -v, --verbose                     每次拆分都打印到 stderr
  -q, --quiet                       不在输出末尾追加统计信息注释
```

> 统计信息以 `-- binlogsplitter: ...` 注释的形式追加在**输出流的最后**（不单独打印），
> 直接 pipe 给 `mysql` 也无副作用；`-v/--verbose` 的逐条拆分日志仍走 stderr。

> `--row-event-max-size` 是**原始 binlog 字节数**（语义同 MySQL 的 `binlog_row_event_max_size`）。
> base64 编码后 SQL 文本约为它的 **1.35 倍**，所以目标实例的 `max_allowed_packet` 要大于
> `row-event-max-size * 1.35`。社区版 MySQL 8.0 的 `max_allowed_packet` 上限是 1GB，
> 常用取值 `16m` ~ `128m`，默认 `64m`（≈86MB SQL 文本）。

---

## `--chunk-commit`：把一个大事务变成多个小事务

默认（不加 `--chunk-commit`）拆分出的 N 条 `BINLOG` **仍在原来的一个 `BEGIN ... COMMIT` 里**，
原子性完整保留。但事务本身还是大事务：InnoDB 行锁内存、undo、`binlog_cache` 开销一点没减
（见文档 4.4 节）。如果目标端撑不住，可以用 `--chunk-commit` 把它拆成多个独立小事务：

```bash
mysqlbinlog mysql-bin.000123 | binlogsplitter -s 64m --chunk-commit | mysql -h... -P... -u... -p
```

输出结构变成：

```text
/*!50530 SET @@SESSION.PSEUDO_SLAVE_MODE=1*/;                                 ← mysqlbinlog 自带前言
/*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, FOREIGN_KEY_CHECKS=0*/;  ← 仅一次，DELIMITER 之前
DELIMITER /*!*/;
...
SET @@session.foreign_key_checks=0, @@session.unique_checks=1, ...   ← 被改写（原值为 1）
BEGIN                       ← 原始 BEGIN（空事务，被下面的 BEGIN 隐式提交）
BEGIN/*!*/;                 ┐
BINLOG '<Table_map><Rows…>' │ 独立小事务 1
COMMIT/*!*/;                ┘
BEGIN/*!*/;                 ┐
BINLOG '<Table_map><Rows…>' │ 独立小事务 2
COMMIT/*!*/;                ┘
...
COMMIT/*!*/;                ← 原始 COMMIT（此时无活动事务，no-op）
DELIMITER ;
/*!50530 SET @@SESSION.PSEUDO_SLAVE_MODE=0*/;                                 ← mysqlbinlog 自带尾声
/*!40014 SET FOREIGN_KEY_CHECKS=@OLD_FOREIGN_KEY_CHECKS*/;                    ← 恢复原值
```

### 为什么要同时关掉 `foreign_key_checks`

拆成独立事务后，原语句的**中间状态会被真正提交并对外可见**，而中间状态很可能不满足外键约束
（例如先删父行后删子行、或分批插入时子行先落地）。所以 `--chunk-commit` 会自动：

1. 在 `DELIMITER` 行**之前**输出一次
   **`/*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, FOREIGN_KEY_CHECKS=0*/;`**
   （版本注释 + `@OLD_` 存档的写法与 `mysqldump` 一致，老版本直接忽略）；
2. 把流中 `mysqlbinlog` 从 `Query_log_event` status vars 打印的内联
   **`@@session.foreign_key_checks=1` 改写为 `=0`**；
3. 在流的最后输出 **`/*!40014 SET FOREIGN_KEY_CHECKS=@OLD_FOREIGN_KEY_CHECKS*/;`**，
   把会话恢复成原值（位置紧跟 `mysqlbinlog` 自己的 `PSEUDO_SLAVE_MODE=0` 等收尾语句）。

> 第 1 步必须在 `DELIMITER /*!*/;` **之前**：`DELIMITER` 之后行尾的 `;` 不再是语句结束符，
> 这一行会被客户端一直拼接到下一个 `/*!*/;` 为止，导致语法错误或被整段吞掉。
> `mysqlbinlog` 自己的 `PSEUDO_SLAVE_MODE` / `RBR_EXEC_MODE` 等前言也都打在 `DELIMITER` 之前，
> 原因相同。第 1、3 步的结束符都跟随当前生效的 delimiter（正常流在末尾已由
> `DELIMITER ;` 恢复成 `;`）。

> 第 2 步是必须的，不是冗余：`mysqlbinlog` 打印的这行 SET 位于 `DELIMITER` 行**之后**
> （实测在第 17 行，而 `DELIMITER` 在第 5 行），只做第 1 步会被它立刻改回 `1` 而失效。
> 同一行上的 `sql_auto_is_null` / `unique_checks` / `autocommit` 等其他变量保持原值不动。

### `--chunk-commit` 的代价与限制

| 项 | 说明 |
|---|---|
| **原子性丢失** | 中途失败时，**已提交的分块不会回滚**，数据停在中间状态。需要自己记录断点、幂等重做或准备回退方案 |
| **外键约束不再校验** | 由 `FOREIGN_KEY_CHECKS=0` 保证能导入；导入完成后建议自行校验数据一致性 |
| **GTID 不兼容** | 一个 GTID 只能对应一个事务。若流中有具体的 `SET @@SESSION.GTID_NEXT='uuid:n'`，工具会**直接报错退出**，提示改用 `mysqlbinlog --skip-gtids`。`AUTOMATIC` / `ANONYMOUS` 不受影响 |
| **目标端 binlog** | 开了 `log_bin` 时会记录成多个事务，下游从库看到的也是多个事务 |

不确定是否需要时，**优先不加** `--chunk-commit`；只有在确认大事务本身撑不住（undo 暴涨、
行锁内存、复制延迟）时才启用。

---

## 典型场景

```bash
# 1. 直接管道回放（保留原事务原子性）
mysqlbinlog --start-position=4 mysql-bin.000123 \
  | binlogsplitter -s 100m \
  | mysql -h10.0.0.1 -P3306 -uroot -p

# 2. 大事务撑不住，拆成小事务（放弃原子性）
mysqlbinlog --skip-gtids mysql-bin.000123 \
  | binlogsplitter -s 64m --chunk-commit \
  | mysql -h10.0.0.1 -P3306 -uroot -p

# 3. 先落盘再导入（便于复查 / 重试）
mysqlbinlog mysql-bin.000123 | binlogsplitter -s 64m -r /data/replay.sql
mysql -h10.0.0.1 -P3306 -uroot -p < /data/replay.sql

# 4. 只看统计，确认是否存在超大语句
mysqlbinlog mysql-bin.000123 | binlogsplitter -s 1g > /dev/null
# binlogsplitter: read 10 BINLOG statements (520.84MB), split 1 of them into 15 statements, 74642 events
# binlogsplitter: largest input BINLOG statement was 508.49MB (raw)
```

---

## MySQL 版本兼容性

工具**不靠硬编码猜测**，而是解析 `mysqlbinlog` 输出的第一条 `BINLOG '...'`
（即 `FORMAT_DESCRIPTION_EVENT`），从中读取 server 版本、`binlog_checksum` 算法
和每个 event type 的 `post_header_len`，再据此决定改哪个字节、要不要重算 CRC32。

| 源端版本 | 支持 | 说明 |
|---|:--:|---|
| MySQL 5.5 | ✅ | binlog v4、ROWS v1。5.5 **无 `binlog_checksum`**，工具识别后不会去动 event 尾部 4 字节 |
| MySQL 5.6 | ✅ | 已用真实 binlog 验证（`5.6.24-tmysql`，CRC32，74642 events 逐字节比对通过） |
| MySQL 5.7 | ✅ | ROWS v2 + CRC32 |
| MySQL 8.0 | ✅ | 含 `PARTIAL_UPDATE_ROWS_EVENT`（JSON 部分更新） |
| MariaDB 5.3+ | ⚠️ | FDE/checksum 判定已按 MariaDB 版本门槛处理，但未实测；MariaDB 专有 event（`ANNOTATE_ROWS` 等）会原样透传 |
| MySQL 4.x | ❌ | binlog v3，**直接报错退出**（`unsupported binlog version 3`） |

### 具体做了哪些版本适配

1. **`binlog_checksum`（5.6.1+ 才有）**
   从 FDE 读取算法：`CRC32` 才重算校验和；`NONE` 或 5.5 则**绝不触碰尾部 4 字节**。
   早期实现靠"尝试校验 CRC 是否匹配"来猜，对 5.5 有 2⁻³² 概率把真实数据误判成校验和并覆盖 —— 现已消除。

2. **rows event 的 `table_id` 宽度**
   `flags` 字段偏移 = `19 + table_id 宽度`。MySQL 5.1.4 起是 6 字节（偏移 25），
   但 `post_header_len == 6` 的早期开发树是 4 字节（偏移 23）。
   现在偏移由 FDE 推导，与 `replication` 包的 `newRowsEvent` 逻辑一致。

3. **ROWS v1 / v2 / `PARTIAL_UPDATE_ROWS_EVENT`** 都识别为 rows event；
   **PRE_GA（v0，5.1.0~5.1.15 开发树）** 的 rows event 布局不同，**不识别**，会被当作普通 event 透传（不会损坏，但也不会拆分）。

### 已知限制

- **压缩 binlog（8.0.20+ `binlog_transaction_compression=ON`）**：
  正常情况下 `mysqlbinlog` 会解压并输出内部 event，工具照常工作。若遇到未解压的
  `Transaction_payload_log_event`，工具会**原样透传并打印警告**——不会损坏数据，但那一坨无法拆分。
  此时需要换用能解压的 `mysqlbinlog`，或在源端关闭压缩。
- **缺少 FDE 的输入**（例如用 `sed`/`tail` 截取过的片段）：
  工具会打印警告，回退到"6 字节 `table_id` + 逐 event 探测 CRC32"。请尽量喂完整的 `mysqlbinlog` 输出。
- **跨大版本回放本身的兼容性**不在本工具职责内（例如 5.6 的 binlog 灌到 8.0，
  需自行确认表结构、字符集、`sql_mode` 等兼容）。本工具只保证**不改变 event 语义**。

---

## 性能：不需要拆分时走零开销快速路径

**如果所有语句都小于 `--row-event-max-size`，工具不做任何 base64 解码/编码**，
直接把原始文本透传，输出与输入**逐字节完全相同**。

### 原理

base64 解码后的字节数有精确上界：`decoded ≤ chars / 4 * 3`。
所以只要数一下字符数就能证明"这条语句不可能超过阈值"，无需解码：

1. 读到 `BINLOG '` 后，**先缓冲原始文本行**，同时累加 base64 字符数；
2. 若累计上界 ≤ 阈值且语句结束 → **原样吐出缓冲**（零解码、零编码、零 event 拷贝）；
3. 若中途上界超过阈值 → 把缓冲回放进解码路径，按正常流程拆分。

之所以能逐字节还原，是因为 `mysqlbinlog` 和本工具都按"每个 event 独立 base64 + 76 列折行"输出。

### 实测（707MB 文本，360 条语句，全部 < 16m）

| | real | CPU (user) |
|---|---|---|
| 快速路径（默认） | **0.47s** | **0.44s** |
| `--no-fast-path`（强制解码） | 0.71s | 0.69s |

**快 34%，CPU 省 36%**，吞吐约 1.5 GB/s。输出经 `cmp` 验证与输入逐字节相同。

统计信息会说明走了多少快速路径：

```
-- binlogsplitter: read 360 BINLOG statements (5.35KB), split 0 of them into 360 statements, 40 events
-- binlogsplitter: 320 statements (667.33MB of SQL text) were already small enough
--                 and were copied through verbatim, without a base64 round trip
```

### 快速路径的禁用条件

以下情况会自动退回解码路径（**正确性优先**）：

| 条件 | 原因 |
|---|---|
| 还没解析到 `FORMAT_DESCRIPTION_EVENT` | 不知道 checksum 算法和 flags 偏移 |
| 语句以 FDE 开头 | 必须解码以更新/刷新 format（多个 dump 拼接时版本可能变） |
| 语句以 `Transaction_payload_log_event` 开头 | 需要识别并告警 |
| 启用了 `--chunk-commit` | 需要知道语句是否含 rows event 才能决定包不包事务 |
| 缓冲超过 32MB | 见下 |

> **内存上界**：快速路径缓冲 ≤ `min(阈值×4/3, 32MB)`。
> 加 32MB 硬上限是必要的——否则 `-s 1g` 会缓冲 1.37GB 文本。
> 实测早期无上限版本在 `-s 1g` 下反而**慢到 2.15s**，加上限后回到 0.85s。

`--no-fast-path` 可强制全部走解码路径（调试用，会慢约 50%）。

---

## 注意事项

- 需要 `mysqlbinlog` 的 **base64 输出**（默认行为）。如果加了 `--base64-output=DECODE-ROWS`，
  输出里没有 `BINLOG '...'`，本工具只会原样透传。
- 拆分会把**一条语句变成多条语句**。因此：
  - 对普通单表 DML 完全等价；
  - 如果原语句中间有触发器 / 外键级联写其他表，`Table_map` 会被重新下发，
    语句边界发生变化，请先评估再使用；
  - 目标端 `log_bin` 打开时，binlog 里会记录成多条语句。
- **事务边界**：默认模式下事务完全不变（N 条 `BINLOG` 仍在同一 `BEGIN ... COMMIT` 内）；
  加 `--chunk-commit` 后变成 N 个独立事务，原子性丢失。
- 想要 100% 保持原语句语义，优先用文档里的**方案一：伪装 relay log + `START REPLICA SQL_THREAD`**。
- 幂等：对已经拆过的输出再跑一次不会有任何变化（默认模式）。

---

## 测试

```bash
cd cmd/binlogspliter
make test

# 用真实的 mysqlbinlog dump 做事件级比对：逐 event 校验 CRC32、STMT_END_F 位置、
# Table_map 是否补齐、event 流是否与输入完全一致，并同时跑 plain / chunk-commit 两种模式
mysqlbinlog /path/to/mysql-bin.000123 > /tmp/orig.sql
BINLOGSPLITTER_TEST_DUMP=/tmp/orig.sql go test -run TestRealBinlogFile -v -timeout 30m .
```

> 该测试以**输入自身的 event 流**作为基准，所以必须喂原始的 `mysqlbinlog` dump。
> 喂一个已经拆分过的文件会因为（预期内的）重复 `Table_map` 而报 event 数不匹配。
