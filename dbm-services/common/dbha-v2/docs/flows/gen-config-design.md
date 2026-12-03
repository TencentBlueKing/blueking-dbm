# 设计：gen-config 配置落盘、端口裁剪与 reload

`dbha-probe gen-config` 是 probe 侧配置落盘的唯一入口：从 Admin 拉取元数据，或按本地实例参数渲染，再写入 `probe.yaml`。本文说明该命令在**并发写入安全**、**采集端口裁剪**、**写后通知运行中进程**三个方面的设计取舍，以及失败退出码的语义。命令样例与本地模式见 [gen-config 用法](gen-config-usage.md)。

拉取与渲染的整体链路见 [配置下发](config-sync.md)，本文只覆盖 probe 本地这一段。

相关文档：[配置下发](config-sync.md) · [采集与上报](probe-harvest-and-report.md) · [架构总览](../architecture/overview.md) · [文档索引](../README.md)

## 1. 命令行接口

| Flag | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `--admin-endpoints` | string | 空 | Admin 服务地址，按 `;` 或空白分隔。非本地模式必填；本地模式未传时沿用文件中的地址，传空串则清空 |
| `--cloud-id` | uint64 | `0` | 云区域 ID（`bk_cloud_id`） |
| `--local-ip` | string | 空 | 本机 IP。非空值优先；否则沿用已有文件的 `admin.localIP`；都没有时按网卡与路由自动探测。空串等同未传 |
| `--local-ip-interface` | string | 空 | 自动探测时优先使用的网卡名 |
| `-o` / `--output` | string | 空 | 输出文件路径；为空则打印到 stdout |
| `--timeout` | duration | `30s` | 拉取 Admin 配置的总超时，非正值回落默认值 |
| `--lock-timeout` | duration | `10s` | 等待目标文件锁的超时，非正值回落默认值 |
| `--clear-port` | string | 空 | 持久化到 `clearPorts` 的采集排除端口，逗号或分号分隔；显式传空串表示清空 |
| `--reload` | bool | `false` | 写完配置后向运行中的 probe 发送 reload 信号 |

未传 `--clear-port` 时沿用文件里已有的 `clearPorts`；目标文件不存在时与引入该 flag 之前一样不裁剪。非本地模式下 `--admin-endpoints` 必填，必须一次写全所有冗余地址，未列出的地址会从文件中消失。本地实例参数、旁路文件和离线回退见 [gen-config 用法](gen-config-usage.md)。

典型用法：

```bash
dbha-probe gen-config --admin-endpoints 127.0.0.1:19001 -o etc/probe.yaml
dbha-probe gen-config --admin-endpoints 127.0.0.1:19001 --clear-port 10000 -o etc/probe.yaml
dbha-probe gen-config --admin-endpoints 127.0.0.1:19001 --clear-port '100,200;300;400' -o etc/probe.yaml
dbha-probe gen-config --admin-endpoints 127.0.0.1:19001 -o etc/probe.yaml --reload
```

## 2. 执行顺序

参数校验排在网络调用之前。`parseGenConfigFlags` 先校验本地实例参数，再校验 `--clear-port` 和 `--reload`，最后检查 `--admin-endpoints` 能否解析出有效地址。未传 `--admin-endpoints` 时解析阶段不报错；非本地模式下，`loadGenConfigPayload` 在读文件并确定参数后返回 `admin-endpoints is required`，此时尚未发起网络连接。

校验通过后按是否传 `-o` 分流。未传 `-o` 时读取工作目录下的 `probe.yaml`（二进制位于 `<root>/bin/` 时已切到安装根目录），据此确定 `cloud-id`、`local-ip` 和 `localMetadataFile` 后将渲染结果打印到 stdout，不加锁也不写文件。传了 `-o` 时进入写文件流程；本地模式在 Admin 不可达、或旧版 Admin 返回无数据时回退到已有文件与旁路文件，且不会用 Admin 下发的值回填本地实例凭据。离线回退时旁路文件中没有实例组会直接报错，避免写出空的 `harvester`。

新版 Admin 在本机无元数据时仍返回 `PROBE_CONFIG_NO_DATA`，但载荷里带上 GSE、块级账号、间隔和 health 默认值，`metadata` 为空数组（`GenProbeConfig` 用 `buildProbeDefaultsPayload` 组装，与有数据时同一份配置快照）。`configsync.Fetch` 此时同时返回载荷和 `ErrNoData`，`configsync.HasDefaults` 用来区分旧版 Admin 的空载荷。`loadGenConfigPayload` 收到带默认值的无数据响应时返回载荷和 `noData` 标记，不改走离线；有本地实例组时在锁外补齐 GSE（旁路文件、Admin、已有 `probe.yaml` 依次取非空值）。保留哪些实例在渲染阶段按持锁重读的文件决定：有 `groups` 用 `RenderLocal`；没有 `groups` 且文件里已有实例、本次又不是清除时，用 `RenderKeepEndpoints` 保留文件里的 endpoints；其余情况渲染空实例清单并输出 Warn。预览走同一套选择。

本地模式未传 `--admin-endpoints` 时，`inheritLocalEndpoints` 沿用文件中的地址，请求与写回仍然同源；显式传空串才会清空，清空时输出 Warn。`--clear-local-metadata` 不能与 GSE、采集间隔、磁盘目录等覆盖参数同用，否则两者同时生效会让 `probe.yaml` 保留 `localMetadataFile` 而旁路文件已被删除。

写已有文件时分三阶段：锁外 best-effort 读文件并决议参数 → 用决议参数 fetch → 持锁再读、校验基线、带 `LocalFields` 渲染并 `WriteFileLocked`。stdout 与新建文件只注入 `clearPorts` 与 admin 块两项，本地模式另加 `localMetadataFile`，其余本机字段不注入。

决议规则是**显式命令行 > 文件已有值 > 探测或默认值**。`--cloud-id` / `--clear-port` 未 `Changed` 时沿用文件；`--local-ip` 传空串等同未传（部署脚本常从可能未设置的变量里取值，拿空 IP 去问 Admin 只会得到 `ErrNoData`）；`syncInterval` 没有对应 flag，始终继承文件。拉取用的 `endpoints` / `bkCloudID` / `localIP` 与写回文件的 admin 块必须同源，否则周期同步会按另一组参数再拉一次并来回改写 harvester。

fetch 期间若文件的 admin 三字段、`clearPorts` 或 `localMetadataFile` 被另一个写入者改过，gen-config 放弃本次写入并以非 0 退出，提示重试。本地模式还会在持锁后重读旁路文件，内容与锁外读到的不同也放弃写入。不在锁内重新决议，以免打破与已完成 fetch 的同源关系。

![gen-config 执行流程](../assets/diagrams/flow-gen-config.svg)

> 本图不使用语义配色。

## 3. 写入模型：旁路锁 + 临时文件 + 原子替换

### 3.1 要解决的问题

多个 `gen-config` 可能同时写同一份 `probe.yaml`（定时任务叠加、人工执行与自动化并发）。原实现直接 `os.WriteFile`，没有任何互斥，存在两类风险：并发写者互相覆盖出混合内容；读者（`start` / `health` 等）读到写了一半的文件。

`WriteFileWithLock` 用「旁路锁文件 + 临时文件 + fsync + 原子 rename」同时解决这两类问题。

### 3.2 锁为什么放在旁路文件

锁文件是 `<target>.lock`，而不是目标文件本身。

原因是替换动作用的是 `rename`：rename 会把目标路径指向新的 inode。如果锁加在目标文件的 inode 上，替换完成后先来的写者持有的是**旧 inode 的锁**，后来的写者对新 inode 加锁会立刻成功，互斥就失效了。锁必须落在一个不会被替换的对象上，旁路文件满足这一点。

代价是目录里多出一个 `.lock` 文件，这是可接受的。

### 3.3 符号链接与属主

写入前用 `filepath.EvalSymlinks` 解析真实路径，之后的加锁与替换都针对真实路径。这带来两个效果：

- 直接 rename 到软链路径会把软链本身替换成普通文件，解析后就不会破坏软链；
- 两个软链指向同一个真实文件时，锁落在同一个真实路径上，互斥仍然成立。

替换时保留原文件的权限位（`os.Chmod`）与属主（`os.Chown`）。**属主还原失败只记 warning，不让整次写入失败**：非特权用户本来就无法 chown。被替换掉的原始实现（直接覆盖写）在这种场景下能成功，失败退出会造成回归。

### 3.4 内容无变化则跳过

周期性执行的 `gen-config` 绝大多数时候渲染出的内容与现有文件完全一致。此时直接跳过写入，rename、属主还原、临时文件等所有风险动作都只在配置真的变化时才触发。

但**输出文案保持不变**：无论是否真的落盘，都打印 `Config written to <path>`。这一行是外部脚本已有的判断依据，改成「skip write」会破坏它们。跳过与否只在函数返回值里体现，不外泄到 stdout。

副作用：内容不变时文件 `mtime` 不再刷新。

### 3.5 崩溃与残留

| 场景 | 处理 |
| --- | --- |
| 写临时文件中途失败 | 删除临时文件，原文件保持完好 |
| 写完未 rename 就被杀 | 下一次写入在**持锁期间**清理同前缀的残留临时文件 |
| rename 失败 | 共尝试 3 次（两次之间间隔 100ms），覆盖 Windows 上读者占用目标文件引发的 sharing violation；仍失败则删除临时文件并报错 |
| rename 后目录项未落盘时崩溃 | rename 后对父目录 `fsync`；该步失败只记 warning，不推翻一次已经成功的写入 |
| 持锁进程被杀 | flock 由内核在进程退出时自动释放 |

残留清理用**前缀匹配**而非 `filepath.Glob`：目标文件名里出现 glob 元字符时，Glob 会漏匹配或错匹配。清理必须在持锁期间进行，此时其他写者被排除，凡是匹配到的都确定是残留。

### 3.6 锁等待

`AcquireFileLock` 在超时窗口内按 50ms 间隔重试。循环写成「先尝试一次再判断超时」，这样即使传入极小的超时值也能得到一次真实尝试，而不是没试就失败。超时返回 `gerrors.Timeout`。

### 3.7 加锁壳与无锁核

`WriteFileWithLock` 拆成两层：外层负责取锁，内层 `WriteFileLocked` 假定调用方已持锁。

拆分是为了周期同步（见 [config-sync.md](config-sync.md) §5）以及 `gen-config` 写已有文件：两者都需要把「读文件 → 渲染 → 比较 → 写文件」整段放在同一次持锁里。锁路径由 `LockPathFor` 统一解析（含符号链接），保证两个入口用的是同一把锁。同一 goroutine 里嵌套调用外层会自锁超时，这是有意的失败而非死锁，所以持锁路径必须走 `WriteFileLocked`。

### 3.8 旁路文件的锁与写顺序

本地模式还会锁旁路文件。锁顺序固定为先 `probe.yaml`，再旁路文件。
普通写入先写旁路文件，再写 `probe.yaml`。
`--clear-local-metadata` 先写去掉 `localMetadataFile` 的 `probe.yaml`，再删除旁路文件。
删除失败只记 Warn，命令仍返回成功。细节与样例见 [gen-config 用法](gen-config-usage.md)。

## 4. --clear-port：从采集范围剔除端口

### 4.1 语法

只以**英文逗号 `,` 和分号 `;`** 作为分隔符，token 两侧的空白会被 trim，但空白本身不是分隔符。

| 输入 | 结果 |
| --- | --- |
| `10000` | `[10000]` |
| `100,200;300;400` | `[100, 200, 300, 400]` |
| `100; 200, 300` | `[100, 200, 300]` |
| `100,,200;;300` | `[100, 200, 300]`（空段忽略） |
| `100,100;200` | `[100, 200]`（去重、保序） |
| 空串 / 纯空白 | 空列表；未传 flag 时沿用文件，显式传空串（`--clear-port ""` / `--clear-port=`）则清空 `clearPorts` |
| `,,;` / `,` | 报错（非空输入却一个端口都没有） |
| `0` / `70000` | 报错（范围必须是 1-65535） |
| `abc` / `100,abc` | 报错 |
| `100 200` | 报错 |
| `100，200`（全角逗号） | 报错 |

两个刻意的选择：

- **不复用 `parseAdminEndpoints`**：它按 `;` **和空白**切分，会把 `"100 200"` 收成两个端口。端口列表里出现空格更可能是笔误，静默多剔除一个端口的风险高于报错。
- **不用 cobra 的 `IntSlice`**：它只认逗号，不认分号，无法支持 `100,200;300` 这种混合写法。

非空输入解析后一个合法端口都没有时报错而不是当作 no-op，避免 `--clear-port ,,;` 这类调用看起来生效、实际什么都没做。

### 4.2 过滤语义

命中的端口在**渲染后的 harvester** 上剔除，并通过 `clearPorts` 写回文件。`WithClearPorts` 是 `GenOption`，周期同步经 `LocalFields` 自动应用同一份列表，两个入口对同一 payload 产生相同输出。

同一条 endpoint 可能同时带 `Ports` 和 `AdminPorts`。只剔除其中一个时，另一个必须保留；两者都被清掉则整条 endpoint 删除。某类 harvester 的 endpoint 全部删光后，对应块指针置 nil，YAML 不再输出该块。

payload 里本来就没有的端口静默忽略，不报错——批量下发同一条命令到多台机器时，端口只存在于其中一部分机器上是正常的。

### 4.3 连带行为

mysql-proxy 有一条既有规则：**没有管理端口的 endpoint 整条跳过**，包括它剩下的数据端口。因此用 `--clear-port` 清掉某个 proxy 的唯一管理端口时，该 proxy 的数据端口也会一并消失。

改成渲染后剔除之后，这条规则不再由分组逻辑自动兜住——分组跑在未裁剪的 payload 上，那时管理端口还在。`dropOrphanMysqlProxyData` 显式重放它：先记下裁剪前带管理端口的 endpoint 身份，裁剪后再看谁的管理端口全没了，把这些身份对应的数据端口一并删掉。管理端口一般在 `mysqlProxyAdmin` 块里。payload 缺 proxy-admin 凭据时，`GenProbeYAML` 会把它们并进 `mysql` 块。两个块都要扫，否则旧版 Admin 下会漏删。新旧实现的等价性由 `TestWithClearPorts_MatchesLegacyZeroing` 的表格守着，缺凭据的回退路径也在表内。

清空某类 harvester 的全部端口后，对应的 `harvester.mysql` / `harvester.redis` 块不会输出，这同样是既有逻辑。

### 4.4 渲染确定性

同一份语义相同的 payload 必须渲染出**逐字节相同**的 YAML。分组时端口按数值排序（`800` 排在 `3306` 前，不是字典序），endpoint 键有序输出。

这在 `gen-config` 下只是「内容不变则跳过写入」（§3.4）能真正生效的前提；到了周期同步就更关键：渲染只要抖动一次，每一轮都会判定为有变化，于是反复写盘并触发 harvester 重建。

## 5. GenProbeYAML 的 options 与本机字段

`GenProbeYAML(payload, opts ...GenOption)` 用 options 承载所有非 payload 的字段，新增字段不必再改签名。

需要区分两类字段：

- **Admin 拥有**：`reporter`（GSE 默认块）、`harvester`。由 payload 决定。
- **本机拥有**：`version`、`serviceID`、`pidFile`、`log`、`client`、`admin`、`collect`、`reporter.bkCloudID`、`clearPorts`、`pausePorts`、`localMetadataFile`。payload 里没有，必须由调用方通过 option 注入，否则渲染时会静默消失。本地模式还会用旁路文件替换实例清单，并在 mysql-proxy 上改写管理端口凭据。

`config.LocalFields(cfg)` 把一份 `Configuration` 里所有本机字段打包成 option 列表。周期同步和写已有文件的 `gen-config` 都走这一入口。

新建文件与 stdout 走不了这一入口——没有文件可读，`LocalFields` 只能拿到 `defaultConfiguration()` 的默认值，把它们写进新文件等于把当前默认值钉死在配置里。这两条路径因此只注入两项有真实来源的字段：`clearPorts` 来自 `--clear-port`；admin 块来自本次决议出的 `endpoints` / `bkCloudID` / `localIP`，也就是刚刚用来请求 Admin 的那组参数。因此同源不变量成立。`syncInterval` 没有 flag 也无处继承，保持零值被 `omitempty` 省略，周期同步不会被首次部署意外打开。

首次部署（目标文件不存在）必须写出 admin 块。漏掉它的话，`--admin-endpoints` 传了也不落盘，下一次 `gen-config` 无值可继承，周期同步永远开不起来，运维得把同一条命令跑两遍才能拿到完整配置。写出之后首跑与次跑的输出逐字节相同。

本地实例模式（旁路文件 `groups` 非空）是另一条渲染分支：`config.GenProbeYAMLWithLocal` 不调用 `buildEndpointsFromMetadata`，改由 `buildEndpointsFromLocalGroups` 直接按实例组构造 `byBlock`。合并判定复用 Admin 门控 `groupEndpointKey` / `newEndpointKey`（`dbtype.SplitByClusterOf`）；凭据一致性由 `config.ValidateLocalGroupCredentials` 供 CLI 校验，渲染层对冲突组降级为独立 endpoint 并输出 Warn。其余情况每个 `(组, 数据端口)` 一条 endpoint。周期同步复用 `configsync.RenderLocal`，因此走同一分支；Admin 模式与 `RenderKeepEndpoints` 不受影响。规则见 [gen-config 用法](gen-config-usage.md) 第 5.5 节。

`client` / `admin` 这两块通过镜像结构 `probeClientYAML` / `probeAdminYAML` 渲染，把 `time.Duration` 转成 `"30s"` 这类字符串——直接渲染 `time.Duration` 会得到纳秒整数，probe 解析不回来。镜像结构全字段 `omitempty`：零值 duration 渲染成空串而 viper 拒绝空串，所以整块为零值时必须一个键都不输出。镜像结构与源结构的字段一致性由反射测试守住，漏加字段会在测试而不是在生产中暴露。

## 6. --reload：写后通知运行中的进程

### 6.1 行为

配置文件写入成功、并打印 `Config written to` 之后，向运行中的 probe 发送 reload 信号。信号机制完全复用现有的 `dbha-probe reload` 子命令，不新写一套：

| 平台 | 动作 | 成功输出 |
| --- | --- | --- |
| Unix | 向 pid 发送 `SIGHUP` | `sent SIGHUP to dbha-probe (pid=N) for reload` |
| Windows | 置位该进程的具名 reload 事件 | `set reload event for dbha-probe (pid=N) for reload` |

进程未运行、pid 文件不存在或是 stale pid 时，打印提示并**返回失败（退出码 1）**。YAML 已经落盘，不会回滚。首次部署应先 `start` / `daemon-start`，不要在进程起来之前带 `--reload`。独立子命令 `dbha-probe reload` 在进程未运行时仍退出 0。

### 6.2 必须配合 `-o`

`--reload` 缺少 `-o/--output` 时直接报错 `--reload requires --output`。输出到 stdout 时没有落盘文件，通知进程重新加载没有意义。该校验在连 Admin 之前完成。

### 6.3 刻意不调用 config.Load

发信号时用的是刚写出文件经 `config.ParseBytes` 得到的 `PidFile`，**不对刚写出的文件执行 `config.Load`**。本地配置若自定义了 `pidFile`，信号必须打到那个路径，而不是进程默认的 `./pids/probe.pid`。

`config.Load` 仍会覆盖包级 `config.Cfg`，因此 CLI 发信号路径故意不调用它，以免改写当前进程（或单元测试）里已加载的配置；现有的 `ReloadCmdRunE` 本身也不做 Load，保持一致。`config.Load` 已改为委托 `config.Parse`（使用独立的 `viper.New()`），不再污染全局 viper。若只需只读校验刚写出的文件，应调用 `config.Parse`，它返回新配置且不修改 `config.Cfg`。

### 6.4 pid 文件的相对路径语义

`gen-config` 与 probe 的 `reload` 子命令在二进制位于 `<root>/bin/` 时会切换到安装根目录（与 `ensure` 同一锚点；非打包布局保持当前工作目录）。因此相对路径 `./pids/probe.pid` 与相对 `-o` 都相对安装根解析，crontab / schtasks 的默认 CWD 不再把 pid 指到 `$HOME` 或 `system32`。

在 `daemon-start` 模式下，pid 文件里记的是 guard 进程：Unix 上信号先到 guard，再由 `forwardReloadToChild` 转发给 worker；Windows 上 worker 自己监听具名事件，转发是 no-op。这条链路保持不变。

### 6.5 probe 热加载行为

probe 收到 reload 信号后（`gen-config --reload` 或独立子命令 `dbha-probe reload`），会重新读取启动时 `-c/--config` 指向的配置文件，并在进程内应用：

1. 用 `config.Parse` 解析文件（从默认值出发，因此删除的 harvester / reporter 块会真正消失）。
2. `pidFile` 与 `log` 不热更（保留进程启动时的身份设置）；改日志路径或级别仍需 `restart`。
3. 与当前已应用配置比较：未变则跳过（避免无变化时 stop/quiesce/重建）；解析失败则打 Warn、运行时不动。
4. 有变化时：停止当前 harvester 世代 → 静默 reporter 创建协程 → 写入新 `config.Cfg` → 仅在 reporter（或 client）配置变化时重建 reporter → 启动新世代。

已知限制：

- **两代有界重叠**：`stop` 只等 `runPlugin` 退出，不等 harvester 内部在途 collector；上一代可能还有一次在途查询（上限约等于该 harvester 的 `Timeout`）。
- **新世代立即采集一轮**，之后按 interval 周期执行。不要以短于采集间隔的频率反复触发「确有变化」的 reload。
- **`-o` 必须与进程 `-c` 指向同一文件**，否则信号发到了进程，但进程读的仍是旧路径下的内容。
- **analysis / receiver** 的 reload 仍是 stub；probe 与 admin 实现了进程内热加载（admin 见 [`internal/admin/reload.go`](../../internal/admin/reload.go)）。

flag 帮助文案仍写作 "signal the running probe to reload it"：CLI 侧只负责发信号，应用由运行中的 probe 完成。

## 7. 失败退出码

`gen-config` 及其他子命令失败时必须返回**非 0** 退出码。此前 `main()` 无论成败都退 0，导致部署脚本无法判定失败。

四个服务（probe / admin / analysis / receiver）的入口统一重构为 `run(args []string) int`，由 `main()` 调用 `os.Exit(run(os.Args[1:]))`。这样退出码逻辑可以直接被单元测试覆盖——`package main` 里的 `main()` 本身没法写单测。

两个细节：

- `run` 内部把 `nil` 参数规范化为 `[]string{}`。cobra 在收到 `nil` 时会回退去读 `os.Args[1:]`，在 `go test` 下那是测试二进制自己的命令行，会导致不可预期的行为。
- 「正常但未执行成功」的场景仍然退 0，例如 `ensure` 遇到锁竞争、独立子命令 `reload` 时进程未运行。`gen-config --reload` 在进程未运行时视为错误，退 1。

影响面：`start-probe.sh`、`start-probe-keepalive.sh`、`start-server.sh` 直接消费退出码，首次启动真的失败时不会再注册 cron guard——这是期望中的改变。已有的 crontab 条目不受影响。

## 8. 关键代码路径

| 关注点 | 路径 |
| --- | --- |
| Flag 定义 | [internal/probe/command.go](../../internal/probe/command.go) |
| 命令主流程 | [internal/probe/cmds/genconfig.go](../../internal/probe/cmds/genconfig.go)（`GenConfigCmdRunE`） |
| 本地模式参数 | [internal/probe/cmds/genconfig_local.go](../../internal/probe/cmds/genconfig_local.go) |
| 旁路文件与凭据 | [internal/probe/config/localmetadata.go](../../internal/probe/config/localmetadata.go) |
| 离线回退 payload | [internal/probe/config/payload_from_config.go](../../internal/probe/config/payload_from_config.go)（`PayloadFromConfiguration`） |
| 端口解析与过滤 | [internal/probe/cmds/cmds.go](../../internal/probe/cmds/cmds.go)（`parseClearPorts` / `validateGenConfigFlags`）、[internal/probe/config/genconfig.go](../../internal/probe/config/genconfig.go)（`WithClearPorts`） |
| 加锁原子写 | [pkg/process/filelock.go](../../pkg/process/filelock.go)（`AcquireFileLock` / `LockPathFor` / `WriteFileWithLock` / `WriteFileLocked`） |
| 平台相关：属主 | [pkg/process/fileowner_unix.go](../../pkg/process/fileowner_unix.go)、[fileowner_windows.go](../../pkg/process/fileowner_windows.go) |
| 平台相关：目录 fsync | [pkg/process/dirsync_unix.go](../../pkg/process/dirsync_unix.go)、[dirsync_windows.go](../../pkg/process/dirsync_windows.go) |
| reload 信号 | [pkg/process/cmds.go](../../pkg/process/cmds.go)（`ReloadCmdRunE`；`gen-config --reload` 用 `ReloadIfRunning`，进程未运行时返回错误、退出 1）、[stopper_unix.go](../../pkg/process/stopper_unix.go)、[stopper_windows.go](../../pkg/process/stopper_windows.go) |
| probe 热加载应用 | [internal/probe/reload.go](../../internal/probe/reload.go) |
| YAML 渲染 | [internal/probe/config/genconfig.go](../../internal/probe/config/genconfig.go)（`GenProbeYAML` / `GenOption` / `LocalFields`） |
| 拉取与渲染共用逻辑 | [internal/probe/configsync](../../internal/probe/configsync)（`Fetch` / `Render` / `ErrNoData`） |
| 周期同步 | [internal/probe/adminsync.go](../../internal/probe/adminsync.go) |
| 进程入口与退出码 | [cmd/probe/main.go](../../cmd/probe/main.go)、[cmd/admin/main.go](../../cmd/admin/main.go)、[cmd/analysis/main.go](../../cmd/analysis/main.go)、[cmd/receiver/main.go](../../cmd/receiver/main.go) |

## 9. 运维注意

- **配置文件旁边会多出一个 `.lock` 文件**，属于正常产物，不要清理脚本误删（删掉不会损坏数据，但会短暂失去互斥）。本地模式还会多出旁路文件和它的 `.lock`。
- **本地模式的实例清单写在旁路文件**，默认名 `probe_meta_local.yaml`。`probe.yaml` 用 `localMetadataFile` 指向它。密码明文。`probe.yaml` 与旁路文件都经 `WriteSecretFileLocked` 写入：新建文件权限 `0600`，已有文件去掉组和其他用户的权限位，内容不变时也会收紧。用法见 [gen-config 用法](gen-config-usage.md)。
- **`scripts/render_configs.py` 的探针模板没有 `localMetadataFile`**。按模板重渲染会丢掉这个键，旁路文件不再被引用，周期同步改回跟随 Admin。需要再执行一次本地模式的 `gen-config`。
- **`scripts/compare_probe_config.py` 不读旁路文件**。本地模式与 Admin 清单不一致时，报告会显示差异。
- **内容无变化时不刷新 `mtime`**。用 mtime 判断「配置是否更新过」的监控需要改用内容哈希。
- **并发执行是安全的**，但会互相等待，最长等 `--lock-timeout`（默认 10s）。超时会报错退出 1，可按现场情况调大。
- **`--clear-port` 会写入文件的 `clearPorts` 并长期生效**。周期同步应用同一份列表。恢复端口需显式 `--clear-port ""`（或 `--clear-port=`）。
- **`--admin-endpoints` 必须一次传全所有地址**。命令行值覆盖文件里的列表。本地模式未传时沿用文件中的列表。
- **`--reload` / `dbha-probe reload` 会让运行中的 probe 热加载新配置**（见 §6.5）。配置确有变化时新世代会立刻采集一轮。不要高频触发「有变化」的 reload。
- **打包安装下 `gen-config` 与 `reload` 会切到安装根目录**定位 pid 与相对 `-o`；`-o` 应与进程 `-c` 为同一文件。首次部署不要在进程启动前带 `--reload`。
- **`Python` 侧的 `scripts/render_configs.py` 也会写 `probe.yaml`，但不参与这把锁**。两者并发不是常见运维场景，属于已知缺口。
- **在已部署机器上重跑 `render_configs.py` 会清掉 `clearPorts` 与 `pausePorts`**。模板 `etc/templates/probe.yaml` 里没有这两个键，其余本机字段都由 rc 或模板提供、属有意覆盖，只有排除 / 暂停端口是无源可依而被抹掉，下一轮同步会把端口加回采集范围。重新部署后需再执行一次 `gen-config --clear-port`（暂停端口需重新 `dbha-probe collect-pause`）。
- **开了周期同步后，`probe.yaml` 会被后台改写**（见 [config-sync.md](config-sync.md) §5）。手工编辑 `reporter` / `harvester` 会在下一轮被改回 admin 的版本；改其余部分（含 `admin` 块、`clearPorts`）会被保留。同步与 `gen-config` 共用同一把锁，现在对同一 payload 收敛到同一份文件。
- 文件里已有 `admin.localIP` 且未传 `--local-ip`（或传了空串）时不再自动探测。机器换 IP 后需显式 `--local-ip`，否则 admin 可能返回无数据。
