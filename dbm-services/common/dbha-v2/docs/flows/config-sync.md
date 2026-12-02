# 流程：Probe 配置下发

Probe 不在本地硬编码业务元数据，而是通过 Admin 的 `GetProbeConfig` 拉取配置元数据，再在本机渲染为最终的配置文件 `probe.yaml`。

相关文档：[架构总览](../architecture/overview.md) · [采集与上报](probe-harvest-and-report.md) · [文档索引](../README.md)

## 1. 参与方

| 角色 | 说明 |
| --- | --- |
| **dbha-probe** | 命令行子命令 `gen-config` 触发，或运行中的 probe 按 `admin.syncInterval` 周期触发 |
| **dbha-admin** | 提供 gRPC API 供 probe 调用获取元数据 |
| **MySQL / DBM** | 元数据优先读 DBHA 本地库（须在新鲜度窗口内）；不可用则整机回退 DBM API |

## 2. 工作原理

Probe 经 Admin 拉取 `ProbeConfigPayload` 后在本机渲染为 `probe.yaml`。

有两条触发路径，共用同一套拉取与渲染逻辑（[internal/probe/configsync](../../internal/probe/configsync)）：

- **人工**：`gen-config` 子命令，一次性拉取并写盘。
- **周期**：配置了 `admin.syncInterval` 的运行中 probe，每轮自动拉取、比较、必要时写盘并热加载。见下文 §5。

运行期 `Heartbeat`（见 [admin.proto](../../pkg/proto/idl/admin.proto)）侧重轻量 ack，当前无配置增量，不替代全量下发。写入 `probe.yaml` 后可用 `gen-config -o ... --reload` 或 `dbha-probe reload` 通知运行中的 probe 热加载（见 [gen-config-design.md](gen-config-design.md) §6.5）。

![配置下发时序](../assets/diagrams/flow-config-sync-sequence.svg)

> 本图为时序图，不使用语义配色。

代码入口：[GenProbeConfig](../../internal/admin/config/probe_config.go) · [pkg/probeconfig](../../pkg/probeconfig) · [genconfig](../../internal/probe/config/genconfig.go)

## 3. 关键代码路径

| 步骤 | 路径 |
| --- | --- |
| Proto | [pkg/proto/idl/admin.proto](../../pkg/proto/idl/admin.proto) |
| gRPC 处理 | [internal/admin/grpc.go](../../internal/admin/grpc.go)（`GetProbeConfig` / `Heartbeat`） |
| 配置生成 | [internal/admin/config/probe_config.go](../../internal/admin/config/probe_config.go) |
| Payload 类型 | [pkg/probeconfig/metadata.go](../../pkg/probeconfig/metadata.go) |
| Probe CLI / 渲染 | [internal/probe/cmds](../../internal/probe/cmds)、[internal/probe/config/genconfig.go](../../internal/probe/config/genconfig.go) |
| Probe 拉取 / 渲染共用逻辑 | [internal/probe/configsync](../../internal/probe/configsync) |
| Probe 周期同步 | [internal/probe/adminsync.go](../../internal/probe/adminsync.go) |

## 4. Admin 侧元数据新鲜度

Admin 回答 `GetProbeConfig` 时优先用本地 `t_dbm_metadata`，但只在整机新鲜时采用：

- **`probeMetadata.cacheMaxAge`**（默认 `10m`，下限 `1m`）：该 IP 的缓存行只要有一行的 `updated_at` 超出窗口，整机都回源 DBM。不做逐行取舍，是因为混用新旧行会让 probe 拿到半更新的机器视图——继续探测已迁走的实例，或漏掉新到的实例——比多一次 DBM 查询更糟。
- **`probeMetadata.tombstoneAge`**（默认 `24h`，不得小于 `cacheMaxAge`）：早于该窗口的行直接忽略。元数据同步只 upsert 不删除，已下架实例的残留行要等 analysis [过期数据清理](data-retention.md)（默认保留 14 天）才会被删除，在此之前这些行一直过期，不忽略就会把这台机器的缓存彻底关掉。
- 回源按 `(bk_cloud_id, ip)` 合并并发请求，一台机器同一时刻只打一次 DBM。probe 改为周期拉取后，同步滞后会让整片机器同时回源，这层合并是必要的。

可观测：`probe_metadata_fallback_total{reason="miss"|"stale"}`。该指标持续上升说明 admin 正在把 probe 的周期流量放大到 DBM 上，应先查元数据同步是否滞后，而不是直接调大 `cacheMaxAge`。

## 5. Probe 侧周期同步

在 `probe.yaml` 配置 `admin` 块即可开启：

```yaml
admin:
  endpoints: ["<admin-host>:19001"]
  bkCloudID: 0
  localIP: "<本机 IP>"
  syncInterval: 60s   # 0（默认）表示关闭
```

行为要点：

- **比较范围**：没有旁路文件时，每轮只与文件里的 `reporter`、`harvester` 做**语义**比较，一致就不写盘。`probe.yaml` 的 `localMetadataFile` 指向一份非空旁路文件时，还会比较 `health` 和 `localMetadataFile`。实例清单用旁路文件替换 Admin 的元数据。`serviceID`、`pidFile`、`client`、`log`、`admin`、`clearPorts` 等本机字段一律以**磁盘上的文件**为准原样保留。
- **旁路文件打不开则跳过本轮**：缺失打 `local metadata file missing, skip this round`，解析失败打 `local metadata file parse failed, skip this round`。只记 Warn，不写盘，没有单独指标。同步不调用 gen-config 的组校验。
- **拉取参数必须与文件同源**：本轮 fetch 使用的 `endpoints` / `bkCloudID` / `localIP` 若与磁盘上的 admin 块不一致，本轮跳过写入并请求 reload，等内存追上后再写。否则会把旧参数拉到的 harvester 和磁盘上的新 admin 拼在一起，与下一次 `gen-config` 来回横跳。
- **`clearPorts` 与 gen-config 共用**：文件里的排除端口在渲染 harvester 时生效，因此 `gen-config --clear-port` 写入的裁剪不会被下一轮同步还原。
- **格式会被重排**：真正写盘时整个文件由生成器重新渲染，缩进与引号风格会变成生成器的样式，文件内注释会丢失。不变更时不写盘，所以注释只在配置真的发生变化时才会被覆盖。
- **不会拿坏配置覆盖好配置**：渲染结果先自解析校验，解析不过就保留原文件并告警；反过来，磁盘文件已经损坏时会用 admin 的内容重写以自愈。
- **`syncInterval` 下限 10s**，低于此值会被抬高并告警。每轮加最多 1/10 间隔的抖动，首轮再额外错峰（最多 30s），避免整片机器同时打 admin。
- **改 `syncInterval` 不中断采集**：只有 `admin` 块变化的 reload 只更新配置，不重建 harvester。
- **admin 无该机元数据时只应用默认值**：返回 `PROBE_CONFIG_NO_DATA` 时，新版 admin 仍带上 GSE、块级账号、间隔和 health 默认值。周期同步输出告警 `admin has no metadata for this machine, applying defaults only, ip: %s`，然后按默认值渲染，不会把正在工作的实例清单清空：
  - 旁路文件有 `groups` 时，实例清单仍取本地实例组。
  - 没有 `groups` 时（包括只有覆盖项的旁路文件），保留文件里已有的 endpoints，旁路文件的覆盖项照常生效。
  - 磁盘文件无法解析时跳过本轮，不写盘。
  - 渲染结果与文件等价时不写盘、不 reload。没有旁路文件时只比较 `reporter` 和 `harvester`，`health` 单独变化不触发写盘。
  - 旧版 admin 的无数据响应不带默认值，此时只告警 `admin has no metadata for this machine, keeping current config, ip: %s`，不写盘。
  - 拉取失败的其他错误也是告警后返回，周期同步不做 gen-config 那样的离线回退。

容量估算：每台 probe 每个周期给 admin 一次元数据查询。10k 台按 60s 约 167 req/s，缓存命中时不落到 DBM。据此选 `syncInterval`，不要为了「更快感知」把它压到很低。

## 6. 运维注意

- 元数据为空时返回 `PROBE_CONFIG_NO_DATA`，载荷中只有默认值、没有实例。要让 probe 采集 Admin 管理的实例，需先保证 analysis 同步或 DBM 侧有该 IP 的实例信息。gen-config 遇到这种响应时的处理见 [gen-config 用法](gen-config-usage.md) 第 7.2 节。
- 部署侧常用 `dbha-probe gen-config` 后再 `start` / `daemon-start`；自动化见 scripts 与 `ensure` 子命令。首次部署不要在 start 之前带 `--reload`。
- 运行中更新配置：`dbha-probe gen-config --admin-endpoints <地址列表> -o <probe.yaml 路径> --reload`。非本地模式下不传 `--admin-endpoints` 会报 `admin-endpoints is required`，不会沿用文件里的地址；本地模式不传时沿用文件里的地址。写已有文件时会保留本机 `admin` / `client` / `log` / `clearPorts` 等字段；`--admin-endpoints` 覆盖文件里的地址列表，必须一次传全。未传 `--cloud-id` / `--local-ip` 时沿用文件值。打包布局下命令会切到安装根目录；`-o` 应与进程 `-c` 为同一文件。
- Admin 下发默认 reporter 为 GSE；运行时 gRPC / GSE 二选一与改法见 [采集与上报](probe-harvest-and-report.md)。**若把 reporter 手工改成 gRPC，又同时开了周期同步**，那么每轮都会检出差异并把它改回 GSE。这两项要么只用其一，要么让 admin 侧的 `probeGse` 与本机期望一致。
- **本地实例模式**：用 `gen-config` 的本地实例参数写出旁路文件后，周期同步的实例清单与端口凭据来自旁路文件，不来自 Admin。用法与限制见 [gen-config 用法](gen-config-usage.md)。
- **凭据暴露面**：payload 里带明文 DB 密码，gRPC 连接当前未启用 TLS。开启周期同步会让明文密码按周期反复经过网络，请在受控网络内使用。`probe.yaml` 和旁路文件写入时会收紧为 `0600`，规则见 [gen-config 用法](gen-config-usage.md) 第 6.3 节。
