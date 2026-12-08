# 设计：receiver 写 t_dbha_status 的 binlog 模式

receiver 把探测结果写入 `t_dbha_status`。配置项 `binlogMode` 决定这些写入在会话里怎么记 binlog。本文说明三种取值、启动预检，以及失败时 receiver 是退出还是跳过该 sink。

采集链路见 [采集与上报](probe-harvest-and-report.md)。过期行删除见 [过期数据清理设计](data-retention-design.md)。指标见 [receiver 指标](../observability/receiver-metrics.md)。

实现入口是 [internal/receiver/sink/mysql.go](../../internal/receiver/sink/mysql.go) 的 `newMySql`，预检在 [mysql_preflight.go](../../internal/receiver/sink/mysql_preflight.go)，模式映射在 [binlog_mode.go](../../internal/receiver/sink/binlog_mode.go)。DSN 拼接在 [pkg/storage/hamysql/options.go](../../pkg/storage/hamysql/options.go) 的 `OptionSessionVariables`。渲染缺省值在 [scripts/render_configs.py](../../scripts/render_configs.py) 的 `apply_receiver_sink_mysql_binlog_mode_default`。

## 1. 目标

### 1.1 问题

`t_dbha_status` 的写入是按主键覆盖的 upsert，同一行会被反复更新。服务端若使用 `ROW`，每次更新都把整行前后镜像写入 binlog，存储库的 binlog 增长与采集频率成正比。

直接在库上把 `binlog_format` 改成 `STATEMENT` 会影响这条实例上的其他业务。receiver 只应改变自己的会话。

### 1.2 目标

- 默认在每个新连接上执行 `SET binlog_format = 'STATEMENT'`，只影响 receiver 自己的写入。
- 允许改为关闭本会话 binlog，或完全沿用服务端设置。
- 配置不合法或预检不通过时，receiver 启动失败，避免带着错误的 binlog 行为继续写库。

### 1.3 约束

- 只改 receiver 的 MySQL sink。analysis 删除过期行仍使用自己的连接，不读 `binlogMode`。
- 会话变量通过 DSN 交给 `go-sql-driver/mysql`。驱动在每次新建连接后执行 `SET`。`SET` 失败则该连接建立失败。
- 不开放任意会话变量。只允许 `binlog_format` 与 `sql_log_bin` 这两个由模式映射出来的名字。

### 1.4 非目标

- 不修改 analysis、probe 或 migrator 的写库会话。
- 不把 `binlog_format` 设成全局变量。
- 不检测下游 binlog 消费组件、复制通道的 `REQUIRE_ROW_FORMAT`，也不检测代理是否按连接复用会话。

## 2. 工作原理

### 2.1 配置项、模式映射与渲染默认值

配置有两处，取值同一套。

| 位置 | 键 | 说明 |
| --- | --- | --- |
| server rc | `RECEIVER_SINK_MYSQL_BINLOG_MODE` | 渲染进 sink 模板 |
| receiver YAML | `service.sink[].binlogMode` | 进程实际读取的字段 |

`normalizeBinlogMode` 先去掉首尾空白再转成小写。空字符串当作 `statement`。只接受 `statement`、`off`、`server`。其他值返回 `ErrSinkConfig`。

| 模式 | 会话变量 | 效果 |
| --- | --- | --- |
| `statement` | `binlog_format='STATEMENT'` | 本会话写入按语句格式记入 binlog |
| `off` | `sql_log_bin=OFF` | 本会话写入不进 binlog |
| `server` | 不设置 | 与改动前相同，沿用服务端配置 |

渲染脚本只补缺省值，不判断枚举是否合法。server 模块里这个键缺失或去掉空白后为空时，写入 `statement`，并向 stderr 输出：

```text
RECEIVER_SINK_MYSQL_BINLOG_MODE not set, using statement
```

模板行是 `binlogMode: "{{RECEIVER_SINK_MYSQL_BINLOG_MODE}}"`。rc 解析会去掉外层双引号，因此 rc 里写 `off` 或 `"off"` 都会渲染成 `binlogMode: "off"`。

手工改 YAML 时，`off` 必须加双引号。YAML 1.1 会把不带引号的 `off` 读成布尔值，`binlogMode` 就不再是字符串 `off`。

### 2.2 连接池生效机制

`server` 不附加会话变量。另外两种模式把变量交给 `buildMySQLOptions`，再由 `OptionSessionVariables` 写入 DSN。

变量名必须匹配 `^[a-z_][a-z0-9_]*$`。值必须匹配 `^([A-Za-z0-9_.\-]+|'[A-Za-z0-9_.\-]+')$`。名字如果落在驱动的全小写 DSN 键上，会被拒绝。这些键是 `charset`、`collation`、`compress`、`loc`、`strict`、`timeout`、`tls`。其中 `strict` 在驱动解析 DSN 时会直接 panic，所以在拼 DSN 之前就拒绝。

通过校验的键按名字排序，值用 `url.QueryEscape` 编码后追加到 DSN。驱动 `ParseDSN` 把不认识的键放进 `mysql.Config.Params`。每次新建连接时，驱动的 `handleParams` 执行对应的 `SET`。

单条 `Save` 走 `writeSaveEndpoint`。批量 `SaveBatch` 走 `gormChunkWriter.write`。两条路径共用同一连接池，因此共用同一套会话变量。

传入空 map 或 nil 会清掉此前已经放进 options 的会话变量。正式建池只在变量个数大于 0 时才附加该选项。

![DSN 会话变量生效与写入路径对比](../assets/diagrams/flow-receiver-binlog-write-path.svg)

> 色例：`#2563eb` 蓝实线是 receiver 建连与写入主路径。`#ea580c` 橙虚线是 analysis 的独立清理 DELETE。`off` 时从库可能报错误 1032。

### 2.3 启动与预检流程

`Service.Run` 调用 `createSinkers`。每个启用的 sink 进入 `NewSinker`，MySQL sink 再进入 `newMySql`。

`newMySql` 先规范化模式并打日志 `mysql sink binlog mode, binlog_mode: %s`。地址按分号拆开，空白段丢掉，取第一个能解析的地址。前面解析失败的段和后面多出来的段只记一条 Warn，不连接。一段都解析不了时，拨号前返回 `InvalidUrl`。`createSinkers` 把它当普通错误跳过，进程继续启动。

选中地址之后不再更换。`server` 不做预检，直接为这个地址建池。`statement` 和 `off` 只预检这个地址，通过后再建池。预检失败或拨号失败都直接返回，不改连后面的地址。

预检连接使用 `NewGormDBWithTimeout`，并加上 `OptionTimeout(saveTimeout)`、`OptionMaxOpenConns(1)`、`OptionMaxIdleConns(1)`。`saveTimeout` 因此覆盖拨号、握手和版本查询。未配置或非正数时，超时回落到 `constant.DefaultSaveTimeout`。正式连接池仍用 `NewGormDB`，池大小仍按 sink 自己的配置。

选中地址上的检查顺序固定：

1. 按键名排序后执行一次 `SET`。MySQL 错误 1227、1193、1238 包成 `ErrSinkConfig`。其他错误原样返回。
2. 查询 `performance_schema.replication_group_members` 里 `MEMBER_STATE` 为 `ONLINE` 或 `RECOVERING` 的行数。错误 1146、1142、1044、1049 打 Warn `group replication check skipped` 后放行。行数大于 0 返回 `ErrSinkConfig`。其余查询错误原样返回。
3. `off` 到这里结束。`statement` 继续。
4. 读取 `@@log_bin`。不等于 1 时跳过隔离级别，但仍检查唯一索引。等于 1 时读取 `@@SESSION.transaction_isolation`。只有错误 1193 才改查 `@@SESSION.tx_isolation`。比较前做 `TrimSpace`，再与 `REPEATABLE-READ` 做不区分大小写比较。不是该级别则返回 `ErrSinkConfig`。其他查询错误原样返回。
5. 用 `information_schema.STATISTICS` 统计 `t_dbha_status` 上主键以外的唯一索引。数量大于 0 返回 `ErrSinkConfig`。查询失败原样返回。

建池对选中的地址调用一次 `NewGormDB`。拨号失败把错误返回给 `createSinkers`。

`createSinkers` 用 `IsSinkConfigError` 分流。配置错误打 Error 日志 `create new outputer failed with configuration error`，关闭本次已经创建的全部 sink，清空 `sinkers`，然后把错误交给 `Service.Run`，进程启动失败。普通错误打 Warn `create new outputer failed`，跳过这一个 sink，启动继续。

![Receiver MySQL sink 启动与预检流程](../assets/diagrams/flow-receiver-binlog-startup.svg)

> 色例：`#2563eb` 蓝实线是主路径。`#dc2626` 红实线是配置或预检不通过，启动失败。`#64748b` 灰虚线是普通建连或查询错误，告警后跳过。错误 1146、1142、1044、1049 也用灰虚线，记 Warn 后放行。

### 2.4 不写入 data 列

`service.sink[].omitDataDbTypes` 决定哪些库类型的 `t_dbha_status.data` 写成 SQL `NULL`。没有这个键时按 `mysql` 处理。写成 `[]` 时，所有类型都照常写入 `data`。

analysis 扫描时，`ExtractDbStatusData` 只把 `data` 非 NULL 的行交给解析器。MySQL 解析器不根据 `data` 产生事件，所以默认不写 MySQL 的 `data` 不改变检测和切换。连接失败和 heartbeat 写入失败仍在 `event` 列。`global_status`、proxy、tdbctl 的查询失败只记在 `data` 里，不入库之后库里看不到这些失败原因。

Redis 的一部分故障只记在 `data` 里，不记在 `event` 里。配置只接受白名单里的 `mysql`。填入 `redis` 或其他值时，receiver 启动失败。这样以后新类型注册了解析器，也不会被误配进这个列表。

升级后，仍在上报的 MySQL 行会在下一次写入时把已有的 `data` 覆盖成 `NULL`。不再上报的行保留旧快照，直到过期清理删除。回退时把 `omitDataDbTypes` 写成 `[]` 并重启，下一次写入就会恢复 `data`。

`mysql_write_bytes_total` 仍按原始消息长度累计，不是实际写入 MySQL 的字节数。

## 3. 正确性、安全性与兼容性保障

### 3.1 STATEMENT 格式正确性

`STATEMENT` 格式按语句文本复制。`t_dbha_status` 若在主键之外还有唯一索引，同一条语句在主从上可能碰到不同的重复键，复制会中断。因此有两层限制。

- 模型与已发布的 migrate 步骤不允许给这张表增加主键以外的唯一索引。对应测试是 `TestDbhaDataStatusHasNoUniqueIndexTags` 和 `TestPublishedStatusStepsHaveNoUniqueIndexes`。
- `statement` 模式启动时再查一次 `information_schema.STATISTICS`。库上已经存在这种索引时，预检失败。

`statement` 且 `@@log_bin = 1` 时，隔离级别必须是 `REPEATABLE-READ`。InnoDB 在 `READ COMMITTED` 或 `READ UNCOMMITTED` 下不能把写入记成 `STATEMENT`。启动后如果有人改了会话隔离级别，写入仍可能遇到错误 1665。预检只保证启动当时的会话。

### 3.2 安全性与失败隔离

会话变量名和值都有白名单。值里不能出现空格、分号或不成对的引号，因此不能借 DSN 追加第二条 SQL。

`strict` 不进入 DSN。驱动对这个键的处理是 panic，而不是返回错误。

配置错误和普通错误分开。权限、未知变量、只读变量、组复制、隔离级别和多余唯一索引会阻止启动。存储库暂时连不上、查询超时，仍按原有行为告警并跳过该 sink。跳过之前会关掉本次已经打开的池。配置错误返回前，也会关掉更早创建成功的 sink。

运行中如果收回建连时用过的权限，已经在池里的连接仍保留原来的会话变量，直到 `ConnMaxLifetime`。rc 静默默认和代码缺省都是 5 分钟。新连接上的 `SET` 失败后，这次写入失败，并计入 `mysql_write_errors_total`。需要重试时计入 `mysql_retry_total`。这两项的标签和面板见 [receiver 指标](../observability/receiver-metrics.md)。

### 3.3 兼容性与版本差异

| 行为 | MySQL 5.7 | MySQL 8.0 | MariaDB |
| --- | --- | --- | --- |
| 隔离级别变量 | 没有 `transaction_isolation` 时返回 1193，再查 `tx_isolation` | 使用 `transaction_isolation` | 没有前一个名字时同样靠 1193 回退 |
| 设置会话变量的权限 | `SUPER` | 8.0.14 起为 `SESSION_VARIABLES_ADMIN` 或 `SYSTEM_VARIABLES_ADMIN` | 随版本使用 `SUPER` 或对应的 binlog 权限 |
| 组复制视图 | 有 `replication_group_members` | 同左 | 通常没有该表，1146 会放行 |
| `binlog_format` 弃用 | 无 | 8.0.34 起会话赋值可能带告警 1287 | 无此项告警 |

预检不解析版本号字符串。它只看上述查询和错误码。告警 1287 不是错误，`SET` 仍成功，启动继续。

### 3.4 保障的边界（已知限制）

- `off` 只关掉 receiver 会话的 binlog。analysis 的 `DeleteStatusByPK` 仍按服务端格式记录 DELETE。从库上没有对应行时，复制会报 1032。若要从库继续复制，需要无从库，或从库使用 `slave_exec_mode=IDEMPOTENT`。8.0.26 起该变量名为 `replica_exec_mode`。这是全局设置，会作用到存储库上的所有表，也可能盖住其他表的真实不一致。
- 预检只认识 `performance_schema.replication_group_members`。表不存在就放行，因此查不到 Galera。
- 下面四项代码不会检测。有按行格式解析 binlog 的下游时，应使用 `server`。从库复制通道开启了 `REQUIRE_ROW_FORMAT` 时，`STATEMENT` 事件会被拒绝。`COMMON_STORAGE_TCP_ENDPOINT` 必须直连 MySQL，或代理保证客户端连接与后端连接一一对应。连接复用型代理上，会话变量可能不跟随后端连接，`statement` 和 `off` 会静默失效。云托管实例经常没有 `SUPER`，也没有会话变量权限，预检会因 1227 失败，这时只能用 `server`。
- 启动之后才开启组复制，或隔离级别随后被改掉，已通过的预检不会重跑。写入可能遇到 3098 或 1665。
- 8.0.34 及更新版本把 `binlog_format` 标为弃用。会话赋值可能出现告警 1287，不导致启动失败。

## 4. 参数与排障

| 参数 | 位置 | 取值 |
| --- | --- | --- |
| `RECEIVER_SINK_MYSQL_BINLOG_MODE` | server rc | `statement`、`off`、`server`。缺省为 `statement` |
| `binlogMode` | `service.sink` | 同上。手工编写时 `off` 写成 `"off"` |
| `RECEIVER_SINK_MYSQL_OMIT_DATA_DB_TYPES` | server rc | 缺省为 `["mysql"]`。设为 `[]` 时各库类型都写入 `data`。只接受 `mysql` |
| `omitDataDbTypes` | `service.sink` | 缺省为 `mysql`，该类型的 `data` 写成 `NULL`。`[]` 表示全部写入。只接受 `mysql` |
| `saveTimeout` | 同一个 sink | 预检连接的拨号与读写超时。非正数时用默认保存超时 |

回退步骤：

1. 把 rc 中的 `RECEIVER_SINK_MYSQL_BINLOG_MODE` 改为 `server`。
2. 重新渲染 receiver 配置。
3. 重启 receiver。`server` 不跑预检，会话保持服务端原设置。

| 现象 | 含义 | 处理 |
| --- | --- | --- |
| stderr 出现 `RECEIVER_SINK_MYSQL_BINLOG_MODE not set, using statement` | 旧 rc 没有这个键，渲染结果会改成 `statement` | 不能接受时先把键写成 `server`，再渲染 |
| 日志 `create new outputer failed with configuration error` | `ErrSinkConfig`，进程不会继续启动 | 看同一条日志里的 `errmsg` |
| `SET` 返回 1227 | 账号不能改该会话变量 | 授权，或改为 `server` |
| `SET` 返回 1193 | 服务端没有这个系统变量 | 改为 `server`，或换到支持该变量的版本 |
| `SET` 返回 1238 | 变量只读，会话不能改 | 改为 `server` |
| 文案含 `ONLINE or RECOVERING` | 组复制有在线或恢复中的成员 | 退出组复制，或改为 `server` |
| 日志 `group replication check skipped` | 错误 1146、1142、1044 或 1049 | 预检放行。若本库其实跑着组复制，改用 `server` |
| 文案含 `REPEATABLE-READ` | `statement` 且 binlog 打开，但隔离级别不是该值 | 把会话隔离级别改为 `REPEATABLE-READ`，或改为 `server` |
| 文案含 `unique indexes besides PRIMARY` | `t_dbha_status` 有主键以外的唯一索引 | 删除该索引，或改为 `server` |
| 写入返回 1665 | `STATEMENT` 遇上不允许的隔离级别 | 恢复 `REPEATABLE-READ`，或重启为 `server` |
| 写入返回 3098 | 组复制拒绝当前写入 | 改为 `server`。组复制要求行格式 |
| 从库报 1032 | 清理 DELETE 在从库找不到行 | 见 3.4。`off` 不会复制 receiver 插入的行 |
| 告警 1287 | 8.0.34 起 `binlog_format` 弃用提示 | `SET` 仍成功，不必为此改配置 |
| 写入返回 1592 | 语句被判定为不能安全地按 `STATEMENT` 记录 | 看失败 SQL。状态 upsert 本身不应触发。计数进入 `mysql_write_errors_total` |
| `mysql_write_errors_total` 或 `mysql_retry_total` 在运行中升高 | 新连接的 `SET` 或随后的写入失败 | 权限若被收回，等到连接超过 `ConnMaxLifetime` 后全部新连接都会失败 |
| 文案含 `omitDataDbTypes` | 列表里有空值，或不在白名单里 | 只保留 `mysql`，或写成 `[]` 关闭 |

## 5. 否决的备选方案

- 默认 `sql_log_bin=OFF`。从库会缺少 receiver 写入的行，analysis 的 DELETE 更容易把复制打成 1032。需要停 binlog 的部署可以显式选 `off`。
- 在配置里开放任意 `sessionVariables`。调用方就能改读一致性、字符集或超时，也能撞上驱动保留键。模式枚举把可以设置的名字限制成两个。
- 改 `hamysql` 去填 `mysql.Config` 结构体。当前 DSN 字符串已经是连接参数的唯一拼接点，再开一条结构体路径会让超时、字符集和会话变量各写一遍。
- 在 GORM 事务里临时 `SET`，或用 Callback、`gorm.io/hints`、每次写入占用一条固定连接。连接归还连接池后，下一次取出不一定还是同一条。事务内 `SET` 也盖不住驱动在建连阶段就执行的初始化语句。放进 DSN 后，每条新连接只设置一次。
- `SET` 失败只打告警。权限不足时进程会以服务端格式继续写，和配置声明的模式不一致。1227、1193、1238 因此直接启动失败。
- 配置错误也跳过 sink。跳过之后 receiver 看起来已经启动，但这一个库不再落探测状态。`ErrSinkConfig` 必须让 `Service.Run` 失败。

## 6. 代码路径与验证

| 文件 | 职责 |
| --- | --- |
| [internal/receiver/sink/binlog_mode.go](../../internal/receiver/sink/binlog_mode.go) | 规范化模式，映射会话变量 |
| [internal/receiver/sink/omit_data.go](../../internal/receiver/sink/omit_data.go) | 校验 `omitDataDbTypes`，按类型清空 `data` |
| [internal/receiver/sink/mysql_preflight.go](../../internal/receiver/sink/mysql_preflight.go) | 端点预检与错误分流 |
| [internal/receiver/sink/mysql.go](../../internal/receiver/sink/mysql.go) | 选中第一个合法地址，预检该地址后建一个池；单条写入走 `writeSaveEndpoint` |
| [internal/receiver/sink/errors.go](../../internal/receiver/sink/errors.go) | `ErrSinkConfig` 与 `IsSinkConfigError` |
| [internal/receiver/service.go](../../internal/receiver/service.go) | 配置错误终止启动并关闭已创建的 sink |
| [internal/receiver/config/config.go](../../internal/receiver/config/config.go) | `SinkConfig.BinlogMode` |
| [pkg/storage/hamysql/options.go](../../pkg/storage/hamysql/options.go) | DSN 会话变量 |
| [etc/templates/snippets/receiver_sink_mysql.yaml](../../etc/templates/snippets/receiver_sink_mysql.yaml) | 带引号的 `binlogMode` 占位符 |
| [scripts/render_configs.py](../../scripts/render_configs.py) | 缺键时写入 `statement` |

覆盖这些行为的测试：

- `TestNormalizeBinlogMode`、`TestBinlogSessionVariables`
- `TestOptionSessionVariables`、`TestSessionVariablesSetOnConnect`、`TestSessionVariablesSetFailure`
- `TestPreflightSetErrors`、`TestPreflightIsolation`、`TestPreflightIsolationFallback`
- `TestPreflightGroupReplication`、`TestPreflightUniqueIndexes`、`TestBuildMySQLOptionsBinlogModes`
- `TestNewMySqlUsesFirstValidEndpoint`、`TestNewMySqlRejectsEndpointWithNoUsableAddress`、`TestNewMySqlDialFailureDoesNotTryNextAddress`
- `TestSinkConfigParsesBinlogMode`、`TestSinkConfigParsesEndpoint`、`TestSinkConfigParsesOmitDataDbTypes`
- `TestParseOmitDataDbTypes`、`TestNewMySqlRejectsOmitDataBeforeOpen`、`TestNewStatusRowOmitsConfiguredData`、`TestSaveBatchOmitsMySQLData`
- `TestSaveOmitsMySQLDataStillWrites`、`TestOmitDataWhitelistParsersEmitNoEvent`
- `TestCreateSinkersConfigErrorFails`、`TestCreateSinkersConfigErrorClosesExisting`、`TestCreateSinkersPlainErrorSkips`
- `TestDbhaDataStatusHasNoUniqueIndexTags`、`TestPublishedStatusStepsHaveNoUniqueIndexes`
- `scripts/test_render_configs_receiver_binlog_mode.py`

---

返回：[文档入口](../README.md)
