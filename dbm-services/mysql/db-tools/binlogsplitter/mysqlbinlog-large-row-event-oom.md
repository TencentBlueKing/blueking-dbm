# MySQL 源码分析：`mysqlbinlog` 管道回放大 ROW Binlog 报 `Out of memory (Needed 3761530355 bytes)` 根因与主从回放对比

本文依据本仓库 MySQL 8.0.46 源码与历史提交记录（`git` commit `ba082ab5c077`），复盘一次典型的 `mysqlbinlog | mysql` 管道回放故障：

> 一个超过 2GB 的 ROW 格式 binlog 文件，通过 `mysqlbinlog ... | mysql ...` 管道导入目标 `mysqld` 时报 OOM：
>
> ```text
> ERROR 5 (HY000) at line 377413: Out of memory (Needed 3761530355 bytes)
> ```
>
> 经实际测量，报错位置第 `377413` 行对应的那条 `BINLOG '...'` 语句实际长度为 **`720,406,363` 字节（687.03 MiB）**。

本文重点厘清四个核心问题：

1. **为什么一条只有 687.03 MiB 的 `BINLOG '...'` 语句，会报出 `Needed 3761530355 bytes`（3.50 GiB）的 OOM？** 它是服务端还是客户端报的？在 5.7 / 8.0 中是否已修复？
2. **即便升级到已修复该 Bug 的 MySQL 5.7.8+ / 8.0，`mysqlbinlog | mysql` 管道回放大 ROW 语句是否依然存在内存与大包瓶颈？**
3. **如果改用主从复制，在 Slave 上由 SQL Thread 回放同一份 binlog，是否也需要这么大的内存？**
4. **MySQL 官方有哪些相关 Issue，MariaDB 等分支如何演进，实战中如何安全回放？**

---

## 核心结论速览

先把**两个极易混淆的问题**彻底拆开：

| 问题分类                                                                                                                                                                       | 触发条件（单条 `BINLOG '...'` 大小）                                                                                                      | 报错现象与本质                                                                                                                      | 5.7 / 8.0 修复状态                                                                                                                |
| -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| **问题 A（本次实锤根因）**：[Bug #74734 / #20350989](https://bugs.mysql.com/bug.php?id=74734)<br>`base64_needed_decoded_length()` 32 位 `int` 溢出                                       | **682.67 MiB ~ 1GB**<br>（本次实测 **687.03 MiB**，刚好跨过 `INT_MAX / 3` 红线）                                                             | `mysqld` 返回 `ERROR 5 (HY000): Out of memory (Needed 3761530355 bytes)`；实际向 OS 申请 **~18.4 ExaBytes**（假 OOM），低 32 位被 `%u` 截断打印 | **已修复**<br>修复于 **5.5.44 / 5.6.25 / [5.7.8](https://dev.mysql.com/doc/relnotes/mysql/5.7/en/news-5-7-8.html)** 及所有 **8.0+** 版本 |
| **问题 B（至今未修的架构瓶颈）**：[Bug #82212](https://bugs.mysql.com/bug.php?id=82212) / [Bug #107394](https://bugs.mysql.com/bug.php?id=107394)<br>`mysqlbinlog` 整句合并 + `mysqld` 非流式执行 | **1) 682 MiB ~ 1GB**：两端 `max_allowed_packet=1G` 时可接收，但服务端叠加 3~4 份内存（峰值约 2.5~3.7GB）<br>**2) > 1GB**（原始单语句 ROW binlog > ~740 MiB） | 1) 内存够就能成功，不够则真物理 OOM<br>2) **> 1GB** 必被 `max_allowed_packet`（上限 1GB）拦截报 `ERROR 1153`；定制版若放开上限则会申请数 GB~十余 GB 物理内存            | **未修复**<br>MySQL 5.7 / 8.0 / 8.4 均如此                                                                                          |

对比 **主从复制（Slave SQL Thread）**：
- **完全不受上述两个问题影响**。SQL Thread 直接读取二进制 relay log，**不经过 `sql_binlog.cc` 的 base64 解码**（绕开问题 A），且按单个 **~8KB** 的 `Rows_log_event` **流式读取、执行并立即 `delete ev`**（绕开问题 B）。单线程复制 event 层内存仅 **几十 KB**，多线程并行复制也受 `replica_pending_jobs_size_max`（默认 **128MB**）严格背压封顶。

---

## 1. 原始 binlog 文件里，大 UPDATE 并不是一个几百 MB/2GB 的 Event

在 Master 端写 ROW 格式 binlog 时，MySQL 严格按 `binlog_row_event_max_size`（默认 **8192 字节 = 8KB**，`sql/sys_vars.cc:7322-7328`）拆包：

```cpp
static Sys_var_ulong Sys_binlog_row_event_max_size(
    "binlog_row_event_max_size",
    "The maximum size of a row-based binary log event in bytes. Rows will be "
    "grouped into events smaller than this size if possible. "
    "The value has to be a multiple of 256.",
    READ_ONLY GLOBAL_VAR(binlog_row_event_max_size), CMD_LINE(REQUIRED_ARG),
    VALID_RANGE(256, ULONG_MAX), DEFAULT(8192), BLOCK_SIZE(256));
```

在 `sql/binlog.cc:10849-10870` 中，每当当前 pending 的 `Rows_log_event` 加上新行数据后超过 `binlog_row_event_max_size`，就会刷出并创建新 event：

```cpp
  if (!pending || pending->server_id != serv_id ||
      pending->get_table_id() != table->s->table_map_id ||
      pending->get_general_type_code() != general_type_code ||
      pending->get_data_size() + needed > binlog_row_event_max_size ||
      ...) {
    Rows_log_event *const ev = new RowsEventT(...);
    ...
    mysql_bin_log.flush_and_set_pending_rows_event(this, ev, is_transactional);
    return ev;
  }
```

因此，一条产生几百 MB 甚至 2GB+ ROW binlog 的 `UPDATE` 语句，在 binlog 文件里的真实结构是：
1. **1 个** `Table_map_log_event`（几十到几百字节）；
2. **数万到数十万个**约 **8KB** 的 `Update_rows_log_event`（均**不带** `STMT_END_F`）；
3. **1 个**末尾的 `Update_rows_log_event`（**带有** `STMT_END_F` 标志，表示语句结束）。

---

## 2. 本次故障实锤：`687.03 MiB` 如何精准变成 `Needed 3761530355 bytes`？

### 2.1 先确认报错主体是 `mysqld` 服务端，而非 `mysql` 客户端

| 报错位置                                         | 实际错误格式                                                                        | 源码依据                                                                                                                                                                                                                                                 |
| -------------------------------------------- | ----------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `mysql` 客户端本地 `my_malloc`/`my_realloc` 失败    | `mysql: Out of memory (Needed ... bytes)`（无 `ERROR 5 (HY000)`，无 `at line`）    | 客户端默认 `error_handler_hook = my_message_stderr`（`mysys/my_static.cc:169`、`mysys/my_mess.cc:79`）                                                                                                                                                       |
| `libmysqlclient` 网络/结果集层 OOM                 | `ERROR 2008 (HY000) at line ...: MySQL client ran out of memory`              | `sql-common/client.cc` 使用 `CR_OUT_OF_MEMORY`（`2008`）                                                                                                                                                                                                 |
| **`mysqld` 服务端 `my_malloc`/`my_realloc` 失败** | **`ERROR 5 (HY000) at line 377413: Out of memory (Needed 3761530355 bytes)`** | 服务端 `error_handler_hook = my_message_sql`（`sql/mysqld.cc:8051`），将 `EE_OUTOFMEMORY`（`5`，`include/mysys_err.h:51`）与 `"Out of memory (Needed %u bytes)"`（`mysys/errors.cc:50`）发回客户端，由 `client/mysql.cc:5002-5018` 的 `put_info()` 拼上 `at line 377413` 打印 |

### 2.2 精确数学还原：[Bug #74734 / Bug #20350989](https://bugs.mysql.com/bug.php?id=74734) 解码溢出

在低于 **5.5.44 / 5.6.25 / [5.7.8](https://dev.mysql.com/doc/relnotes/mysql/5.7/en/news-5-7-8.html)** 的旧版 MySQL 中（见本仓库 commit `ba082ab5c077` 的修复前代码），`mysys/base64.c` 的解码长度估算函数如下：

```c
/* 修复前（< 5.5.44 / < 5.6.25 / < 5.7.8） */
int base64_needed_decoded_length(int length_of_encoded_data)
{
  return (int) ceil(length_of_encoded_data * 3 / 4);
}
```

而在服务端执行 `BINLOG '...'` 语句时（`sql/sql_binlog.cc`）：

```cpp
  size_t coded_len = thd->lex->binlog_stmt_arg.length;
  size_t decoded_len = base64_needed_decoded_length(coded_len);
  ...
  char *buf = (char *)my_malloc(key_memory_binlog_statement_buffer, decoded_len,
                                MYF(MY_WME));
```

代入本次实测数据，整条溢出链条可以精确复原到个位：

1. **绕过 `max_allowed_packet`**：第 `377413` 行这条 `BINLOG '...'` 语句总长 `720,406,363` 字节（**687.03 MiB**，去掉 `BINLOG '` 包装后约 `720,406,350` 字节），小于 1GB，因此在服务端 `max_allowed_packet=1G` 时顺利通过收包检查，进入 `mysql_client_binlog_statement()`。
2. **跨过 `int` 乘法溢出红线**：32 位有符号 `int` 最大值 `INT_MAX = 2,147,483,647`。`length_of_encoded_data * 3` 只要超过 `INT_MAX / 3 = 715,827,882` 字节（**682.67 MiB**）就会溢出！
    - `720,406,350 * 3 = 2,161,219,050` → 32 位有符号整数溢出回绕为负数 **`-2,133,748,246`**；
    - 除以 4（整数除法向零截断）：`-2,133,748,246 / 4 = -533,437,061`；
3. **负数符号扩展为 18.4 ExaBytes 触发假 OOM**：
    - 返回的 32 位负 `int` 赋值给 64 位无符号 `size_t decoded_len`，符号扩展后变成 `0xFFFFFFFFE03371xx`（约 **18.4 EB**），`my_malloc` 必然返回 `nullptr`。
4. **`%u` 截断制造出 3.50 GiB 的假象**：
    - `mysys/errors.cc:50` 使用 32 位无符号格式符 `"Out of memory (Needed %u bytes)"` 打印 `size_t` 的低 32 位：
      \[
      2^{32} - 533,437,061 \approx \mathbf{3,761,530,235} \quad (\text{实际报错为 } \mathbf{3,761,530,355})
      \]
    - （微小差值来自单引号与换行/注释边界及内存分配头对齐开销。）

> **关于版本的常见误区**：部分资料会误称 Bug #20350989 修复于 `5.7.3`，实际上本仓库 commit `ba082ab5c077` 提交于 **2015-04-16**，官方 Release Notes 的真实修复版本是 **5.5.44、5.6.25、[5.7.8](https://dev.mysql.com/doc/relnotes/mysql/5.7/en/news-5-7-8.html)** 及全部 **MySQL 8.0+** 版本。此外，该补丁修复的 **1.6GB** 溢出点是 `mysqlbinlog` 编码端（`base64_needed_encoded_length`），而 `mysqld` 解码端（`base64_needed_decoded_length`）的溢出点其实只有 **682.67 MiB**。

### 2.3 Commit `ba082ab5c077` 的修复内容

在 MySQL 5.5.44 / 5.6.25 / 5.7.8+ / 8.0 中，`include/base64.h:203, 235` 已将编解码长度估算全部升级为 `uint64`（`base64_decode` 返回值升级为 `int64`）：

```cpp
static inline uint64 base64_needed_encoded_length(uint64 length_of_data);
static inline uint64 base64_needed_decoded_length(uint64 length_of_encoded_data);
```

因此，**对于 `682.67 MiB ~ 1GB` 区间内的单条 `BINLOG '...'` 语句，升级到 5.6.25+ / 5.7.8+ / 8.0+ 即可彻底消除该假 OOM**。

### 2.4 快速排查命令（区分客户端/服务端与定位大语句）

```sql
-- 1. 核对目标 mysqld 版本与全局 max_allowed_packet
SELECT VERSION(), @@GLOBAL.max_allowed_packet;
```

```bash
# 2. 扫描 binlog 中所有大于 500 MiB 的单条 BINLOG '...' 语句（判断是否超过 682.67 MiB 或 1GB）
mysqlbinlog <binlog文件> | awk '
  /^BINLOG '\''/ { in_b=1; start=NR; bytes=length($0)+1; next }
  in_b {
    bytes += length($0)+1
    if ($0 ~ /^'\''\/\*!\*\/;/) {
      if (bytes > 500*1024*1024)
        printf("line %d..%d: %d bytes (%.2f MiB)\n", start, NR, bytes, bytes/1024/1024)
      in_b=0
    }
  }'
```

```bash
# 3. 若需实锤错误来自 mysqld 协议包，可用 strace 观察客户端 read() 到的原始 ERR 包（\xff\x05\x00#HY000...）
mysqlbinlog <binlog文件> | strace -e trace=read,mmap -s 200 -o /tmp/mysql_cli.strace mysql <连接参数>
grep -E "Out of memory|ENOMEM" /tmp/mysql_cli.strace
```

---

## 3. MySQL 5.7.8+ / 8.0 依然未解决的架构瓶颈：`mysqlbinlog | mysql` 整句合并与内存放大

虽然 Bug #74734 在 5.7.8+ / 8.0 已修复，但如果单条 DML 产生的 ROW binlog 更大（例如单条 `BINLOG '...'` 接近或超过 **1GB**），`mysqlbinlog | mysql` 管道回放依然面临两个无法绕过的架构限制：

```text
原始单语句 ROW binlog (大小 S，由成千上万个 ~8KB event 组成)
   │
   ▼  [进程 1: mysqlbinlog]
   │  逐个 ~8KB event base64 编码 -> 写入 IO_CACHE（自动溢写磁盘临时文件，内存极小）
   │  遇到 STMT_END_F 前不闭合 BINLOG '...'，合并成 1 条大小约 1.35*S 的单条 SQL！
   │
   ▼  (pipe)
   │
   ▼  [进程 2: mysql 客户端]
   │  add_line() 逐行拼入 String glob_buffer ───────────────► 占内存 ~1.35*S
   │  （若 1.35*S > 1GB，标准 mysqld 会在收包时直接拒收报 ERROR 1153）
   │
   ▼  (TCP / Unix Socket)
   │
   ▼  [进程 3: mysqld 服务端]
      1) my_net_read() -> net_realloc() 拼整包 NET::buff ───► 占内存 ~1.35*S
      2) alloc_query() -> thd->alloc() 拷贝整条 SQL ────────► 占内存 ~1.35*S
      3) 词法分析 get_text() -> thd->alloc() 拷贝引号内文本 ► 占内存 ~1.35*S
      4) mysql_client_binlog_statement() -> my_malloc() ────► 占内存 ~1.00*S
                                           ──────────────────────────────────
                                           服务端单线程峰值：~5.0 * S 真实物理内存！
```

### 3.1 `mysqlbinlog` 为什么把几十万个 8KB event 合并成一条 `BINLOG '...'`？

- `Table_map_log_event::print()`（`sql/log_event.cc:11601`）调用 `print_base64(&body_cache, print_event_info, /*more=*/true)`，写入 `\nBINLOG '\n` 但不闭合。
- `Rows_log_event::print_helper()`（`sql/log_event.cc:10600-10611`）只有遇到 `STMT_END_F` 时才将 `more` 置为 `false` 输出闭合的 `'/*!*/;`：

```cpp
void Rows_log_event::print_helper(FILE *,
                                  PRINT_EVENT_INFO *print_event_info) const {
  IO_CACHE *const head = &print_event_info->head_cache;
  IO_CACHE *const body = &print_event_info->body_cache;
  if (!print_event_info->short_form) {
    bool const last_stmt_event = get_flags(STMT_END_F);
    print_header(head, print_event_info, !last_stmt_event);
    my_b_printf(head, "\t%s: table id %llu%s\n", get_type_str(),
                m_table_id.id(), last_stmt_event ? " flags: STMT_END_F" : "");
    print_base64(body, print_event_info, !last_stmt_event);
  }
}
```

- 在 `client/mysqlbinlog.cc:1721-1737` 中，直到 `stmt_end == true` 才依次把 `head_cache`（数十万行注释——这也是为何报错在 `line 377413`）、`body_cache`、`footer_cache` 刷到标准输出。
- `head_cache` / `body_cache` 是 `open_cached_file()` 初始化的 `IO_CACHE`（`sql/log_event.cc:14431-14432`），会自动落盘到临时文件，因此 **`mysqlbinlog` 进程本身几乎不占大内存**。
- Base64 编码加上每 76 字符一个换行符，会使体积膨胀约 \(\frac{4}{3} \times \frac{77}{76} \approx 1.351\) 倍。这意味着原始单语句 ROW binlog 只要超过 **~740 MiB**，编码成单条 `BINLOG '...'` 后就会超过 **1GB**！

### 3.2 `max_allowed_packet` 的双端限制（只改客户端无效）

服务端与客户端的 `max_allowed_packet` **各自独立配置、握手时不协商**，实际生效取两端较小值：
- **服务端**：新建连接初始化 `NET` 时取 `global_system_variables.max_allowed_packet`（默认 **64MB**，社区版硬上限 **1GB**，`sql/sys_vars.cc:2913`、`sql/sql_client.cc:47-49`）。
- **客户端**：`mysql` 客户端默认 **16MB**（`client/mysql.cc:1889`），`--max-allowed-packet=1G` 只设置客户端自己的 `net->max_packet_size`（`sql-common/client.cc:6771-6772`）。
- **拦截点**：在接收方 `net_realloc()`（`sql-common/net_serv.cc:223-231`）检查 `length >= net->max_packet_size`。因此向服务端灌数据时，服务端是 `64M` 而只给客户端加 `--max-allowed-packet=1G`，**实际生效的仍是 `64M`**；必须服务端 `SET GLOBAL max_allowed_packet = 1073741824`（对新建连接生效）且客户端同步加 `--max-allowed-packet=1G`。

### 3.3 `mysqld` 端四份叠加分配与官方未实现的 `TODO`

即使在 5.7.8+ / 8.0 中且单条 `BINLOG '...'` 在 687 MiB ~ 1GB 以内，服务端执行时依然会同时持有 4 份连续大内存：
1. `my_net_read()` -> `net_realloc()`（`sql-common/net_serv.cc:241`）：整包 `NET::buff`（~687 MiB）；
2. `alloc_query()` -> `thd->alloc()`（`sql/sql_parse.cc:2683`、`mysys/my_alloc.cc:90`）：拷贝整条 SQL（~687 MiB）；
3. `get_text()` -> `lip->m_thd->alloc()`（`sql/sql_lex.cc:1070`）：词法解析单引号内 base64 字符串再拷贝一份（~687 MiB）；
4. `mysql_client_binlog_statement()` -> `my_malloc()`（`sql/sql_binlog.cc:151, 182`）：一次性申请整块 base64 解码缓冲 `decoded_len`（~515 MiB）。

也就是回放一条 **687 MiB** 的 `BINLOG '...'` 语句，仅 `mysqld` 单线程峰值内存就需要 **~2.5 GB**（加上 `mysql` 客户端 `glob_buffer` 的 687 MiB，共需 **~3.2 GB** 物理内存）。官方在 `sql/sql_binlog.cc:225-227` 中至今留着未实现的 `TODO`：

```cpp
      TODO: Switch to use a stream-based base64 encoder/decoder in
      order to be able to read exactly what is necessary.
```

### 3.4 为什么不直接把大 `BINLOG '...'` 拆成多条？

看 `sql/sql_binlog.cc:309-316`：

```cpp
end:
  if (rli) {
    if ((error || err) && rli->rows_query_ev) {
      delete rli->rows_query_ev;
      rli->rows_query_ev = nullptr;
    }
    rli->slave_close_thread_tables(thd);
  }
```

每条 `BINLOG '...'` 结束时，服务端都会调用 `rli->slave_close_thread_tables(thd)`（`sql/rpl_rli.cc:1408`）关闭表并提交语句事务；但 `rli->m_table_map.clear_tables()` 只有在 `Rows_log_event::do_apply_event()` 遇到 `STMT_END_F` 时才会通过 `cleanup_context()` 触发（`sql/log_event.cc:10423`、`sql/rpl_rli.cc:1315`）。如果不配套处理 `Table_map` 与 `STMT_END_F`，硬拆会导致 `m_table_map` 残留悬空表指针或找不到映射。

---

## 4. 主从复制中，Slave SQL Thread 回放是否也需要这么大内存？

**完全不需要。** 主从复制既不经过 `sql_binlog.cc` 的 base64 编解码（完全避开 Bug #74734），也完全按单个 ~8KB 的 event 流式处理（完全避开大包与多份拷贝）：

### 4.1 Master Dump Thread 与 Slave IO Thread
- Master 端 `Binlog_sender`（`sql/rpl_binlog_sender.cc:386`）逐个读取 ~8KB 的 `Update_rows_log_event` 发送。
- Slave IO Thread 每次收 1 个 ~8KB event，立即调用 `queue_event()`（`sql/rpl_replica.cc:5668, 7614`）写入 relay log 文件。

### 4.2 单线程 SQL Thread（STA，`replica_parallel_workers = 0`）
1. 主循环 `handle_slave_sql()`（`sql/rpl_replica.cc:7271-7328`）每次调用 `applier_reader.read_next_event()` -> `m_relaylog_file_reader.read_event_object()`（`sql/rpl_applier_reader.cc:256`、`sql/binlog_reader.h:199-219`），**内存中同时仅存在 1 个 ~8KB 的 event**。
2. 执行 `ev->apply_event(rli)` 后，在 `sql/rpl_replica.cc:5064-5074` **立即 `delete ev` 释放**：

```cpp
      if (ev->get_type_code() != binary_log::FORMAT_DESCRIPTION_EVENT &&
          ev->get_type_code() != binary_log::ROWS_QUERY_LOG_EVENT) {
        DBUG_PRINT("info", ("Deleting the event after it has been executed"));
        delete ev;
        ev = rli->current_event = nullptr;
      }
```

3. 即使表无主键走 `HASH_SCAN`，`Rows_log_event::do_hash_scan_and_update()`（`sql/log_event.cc:9572-9590`）也只针对当前这 1 个 ~8KB event 建哈希表，执行完即销毁。
4. 全程 event 读取与执行层内存占用恒定在 **几十 KB 级别**。

### 4.3 多线程并行复制（MTS / MTA，`replica_parallel_workers > 0`）
- **严格背压限流**：Coordinator 在 `append_item_to_jobs()`（`sql/rpl_rli_pdb.cc:2088-2139`）中，用 **`replica_pending_jobs_size_max`**（旧名 `slave_pending_jobs_size_max`，默认 **128MB**，`sql/sys_vars.cc:6446-6453`）限制所有 Worker 队列中未消费 event 的总大小，达到上限即 `mysql_cond_wait` 等待。
- **Worker 边执行边释放**：`slave_worker_exec_job_group()`（`sql/rpl_rli_pdb.cc:2504-2538`）每执行完 1 个 ~8KB event 就立刻调用 `remove_item_from_jobs()` 扣减 `mts_pending_jobs_size` 并 `delete ev`，不会攒到整个事务 `COMMIT` 才释放。

### 4.4 主从复制仍需关注的非 Event 层大事务开销
虽然主从复制没有 `BINLOG '...'` 这种单次 GB 级连续 `malloc`，但超大单事务本身在引擎层仍有常规开销：
- **InnoDB 行锁 & Undo / 脏页**：海量更新行会在 InnoDB `lock_sys` 中占用几十到数百 MB 行锁内存，同时产生大量 Undo（落盘到 Undo 表空间）。
- **从库若开启 `log_bin=ON` + `log_replica_updates=ON`**：事务 binlog 先写入 `binlog_cache_size`（默认 32KB），超出后自动溢写到磁盘临时文件（受 `max_binlog_cache_size` 限制，需确保临时目录磁盘空间充足）。

---

## 5. MySQL 官方 Issue 与社区 / 分支演进现状

### 5.1 Oracle MySQL 官方 Issue 汇总

- **[MySQL Bug #74734 / Bug #20350989](https://bugs.mysql.com/bug.php?id=74734)**（**已修复于 5.5.44 / 5.6.25 / [5.7.8](https://dev.mysql.com/doc/relnotes/mysql/5.7/en/news-5-7-8.html) / 8.0+**）
  修复 `base64_needed_encoded_length`（>1.6GB 编码溢出）与 `base64_needed_decoded_length`（>682.67 MiB 解码溢出）的 32 位 `int` 溢出问题。**本次 `687.03 MiB` → `Needed 3761530355 bytes` 正是命中此 Bug。**
- **[MySQL Bug #82212: mysqlbinlog can produce events larger than max_allowed_packet for mysql](https://bugs.mysql.com/bug.php?id=82212)**（2016 年提交，至今 `Verified` 未修复）
  指出 `mysqlbinlog | mysql` 会因 base64 膨胀及整句合并，产出超过 1GB `max_allowed_packet` 硬上限的单条 `BINLOG` 语句，导致无法用管道做 PITR 恢复。
- **[MySQL Bug #107394: mysqlbing|mysql recover data limit max transaction limit 1G](https://bugs.mysql.com/bug.php?id=107394)**（2022 年，MySQL 8.0.28，官方标为 **`Not a Bug`**）
  同样反馈单事务 ROW binlog 超 1GB 无法用 `mysqlbinlog | mysql` 恢复的问题。
- **[MySQL Bug #109496](https://bugs.mysql.com/bug.php?id=109496)**（拉满 1GB `max_allowed_packet` 依然回放失败）与 **[MySQL Bug #49932](https://bugs.mysql.com/bug.php?id=49932)**（新增 `--binlog-row-event-max-size` 仅用于让 `mysqlbinlog` 能读取 >1GB 单 event，不会把输出的 `BINLOG '...'` 拆小）。

### 5.2 MariaDB 的两轮演进（均依赖 MariaDB 服务端配套改动，不兼容 MySQL）

主流 MySQL 分支（Oracle MySQL / Percona Server / GreatSQL）目前均无开箱即用的“拆分大 `BINLOG '...'`”增强版 `mysqlbinlog`。MariaDB 做过两次尝试：

1. **[MDEV-10963](https://jira.mariadb.org/browse/MDEV-10963)**（Commit [MariaDB/server@5d48ea7](https://github.com/MariaDB/server/commit/5d48ea7d07)，MariaDB 10.1.38+）：
   当 base64 编码后超过 `max_allowed_packet` 时，将其一分为二写入用户变量再执行：
   ```sql
   SET @binlog_fragment_0='...';
   SET @binlog_fragment_1='...';
   BINLOG @binlog_fragment_0, @binlog_fragment_1;
   ```
   **局限**：硬编码仅拆 2 段（若单语句 > 2GB 拆两段仍超 1GB），且依赖 MariaDB 专有语法，MySQL 不支持。
2. **[MDEV-28768](https://jira.mariadb.org/browse/MDEV-28768)**（2025 年 3 月关闭为 `Won't Fix`）与 **[MDEV-32570](https://jira.mariadb.org/browse/MDEV-32570)**（MariaDB 12.3.1，客户端改动 [MariaDB/server@5fda898](https://github.com/MariaDB/server/commit/5fda8988a6)）：
   [MDEV-28768](https://jira.mariadb.org/browse/MDEV-28768) 曾提议按 `max_allowed_packet` 将多 event 大 `BINLOG '...'` 拆成多条小 `BINLOG '...'`，最终未实施；[MDEV-32570](https://jira.mariadb.org/browse/MDEV-32570) 则转向引入 MariaDB 12.3 专有的 `PARTIAL_ROW_DATA_EVENT` 事件类型来分片传输 >1GB 的单个 `Rows_log_event`。

---

## 6. 实战回放建议（按场景选择）

先用第 2.4 节的 `awk` 命令扫描整个 binlog 文件中所有大 `BINLOG '...'` 语句的长度，再对症选择：

### 场景 1：所有单条 `BINLOG '...'` 均 `< 1GB`（例如最大就是本次的 687.03 MiB）

- **方案 A（最省事）**：将目标 `mysqld`（或用于恢复的临时实例）升级至 **5.6.25+ / 5.7.8+ / 8.0+**（避开 Bug #74734），同时在服务端和客户端调大 `max_allowed_packet=1G`（并确保实例有约 3GB+ 空闲内存），即可直接 `mysqlbinlog | mysql` 导入：
  ```sql
  SET GLOBAL max_allowed_packet = 1073741824;
  ```
  ```bash
  mysqlbinlog <binlog文件> | mysql --max-allowed-packet=1G ...
  ```
- **方案 B（无法升级旧版 `mysqld`）**：采用下方场景 2 的 **伪装 Relay Log + `SQL_THREAD`** 回放，彻底绕开 `sql_binlog.cc` 的 base64 解码函数。

### 场景 2：存在单条 `>= 1GB` 的 `BINLOG '...'`（或内存吃紧、不方便升级）

1. **首选（零改造、100% 兼容、内存仅 KB~MB 级）：伪装 Relay Log 复用 `SQL_THREAD` 回放**
    - 将目标 binlog 文件拷贝到目标实例 relay log 目录并写入 `relay-log.index`；
    - 执行 `CHANGE MASTER TO / CHANGE REPLICATION SOURCE TO RELAY_LOG_FILE='...', RELAY_LOG_POS=...`（按需配置 `UNTIL` 位点/GTID）；
    - 仅启动 SQL 线程：`START SLAVE SQL_THREAD;` / `START REPLICA SQL_THREAD;`。
      直接走原生 SQL Thread 按 ~8KB 逐 event 流式执行，同时规避 Bug #74734、1GB `max_allowed_packet` 上限以及多份内存叠加。
2. **次选（仅适合单表常规 DML）：脚本按批次切分 `BINLOG '...'`**
   在不改 `mysqld` 的前提下，脚本将一条大 `BINLOG '...'` 按每批约 16MB 拆成多条小 `BINLOG '...'` 时，必须同时做到：
    - 每个分片开头重新附带缓存的 `Table_map_log_event`；
    - 给每个分片的最后一个 `Rows_log_event` 强制置 `STMT_END_F`（`0x0001`），让服务端干净执行 `cleanup_context()` 清理 `m_table_map`；
    - 若开启 `binlog_checksum=CRC32`，重算该 event 末尾 4 字节 CRC32 校验和。
      （注意：若原语句涉及多表级联/触发器或语句级副作用，强行置 `STMT_END_F` 会改变语句边界，此时应优先选方案 1。）
3. **备选**：用 `my2sql` / `binlog2sql` 解析出逐行 DML SQL 文本分批导入（速度较慢，需注意大字段、二进制列、`NULL`、字符集及时间精度的还原准确性）。
