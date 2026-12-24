# DBHA v2 文档

本文为 `docs/` 总入口。建议阅读顺序：**架构总览 → 工作流程 → 按 DB 探测设计**。

## 1. 架构

| 文档 | 说明 |
| --- | --- |
| [架构总览](architecture/overview.md) | 组件职责、部署拓扑、外部依赖、端到端数据流 |
| [migrator 设计](architecture/migrator-design.md) | schema 与 data 的维护规则、收敛判定和账本语义 |

## 2. 工作流程

| 文档 | 说明 |
| --- | --- |
| [配置下发](flows/config-sync.md) | Probe 从 Admin 拉取配置元信息并在本地渲染 `probe.yaml` |
| [gen-config 用法](flows/gen-config-usage.md) | `gen-config` 的 Admin 模式与本地模式、常见场景命令、取值规则与报错处理 |
| [gen-config 设计](flows/gen-config-design.md) | `gen-config` 加锁原子落盘、`--clear-port` 端口裁剪、`--reload` 通知、失败退出码、本地旁路文件 |
| [采集与上报](flows/probe-harvest-and-report.md) | Harvester 采集 → Reporter（gRPC / GSE）→ Receiver → MySQL |
| [Receiver 状态写入 binlog 模式设计](flows/receiver-status-binlog-design.md) | receiver 写 `t_dbha_status` 时的 `binlogMode`、启动预检与失败分流 |
| [故障判定与切换](flows/failure-detection-and-failover.md) | Analysis：同步元数据、Scan、二次探测条件入窗、滑动窗口、策略匹配、执行切换 |
| [过期数据清理](flows/data-retention.md) | Analysis 定期删除 `t_dbm_metadata`、`t_dbha_status` 中超过保留期的行：规则、让路机制、配置、上线预检 |
| [过期数据清理设计](flows/data-retention-design.md) | 清理的目标、工作原理，以及性能、安全性、业务正确性的保障机制与备选方案否决原因 |

## 3. 探测设计

| 文档 | 说明 |
| --- | --- |
| [探测设计索引](detection/detection-doc-index.md) | 探测/切换设计文档索引（含 MySQL 家族） |
| [MySQL 探测设计](detection/mysql-detection-design.md) | MySQL 家族探测/切换设计（§5 为入窗语义权威） |

## 4. Admin 配置热重载

Admin 收到 `SIGHUP`（或执行 `admin reload`）后，会先解析并校验配置，再按资源槽依次更新
Discovery、APM 指标服务、Storage、gRPC 和 Web 服务。单个资源更新失败不会阻止配置快照生效，
失败资源会在后续 reload 时重试。`admin reload` 在发送信号前执行一次解析和校验；配置文件缺失时
仍按内置默认的 `pidFile` 寻址发信号（若运行中的进程启动时改过 `pidFile`，信号可能发不到它），损坏的 yaml 或校验失败则不发信号。

各槽切换窗口：

- **Web**：同址 Replace（先停后起，有短暂空窗）；异址 Coexist（新旧短暂并存）。
- **APM**：同址 Replace（端口不能共存，复用 collector）；异址 Coexist。
- **gRPC**：改地址时先起新监听再关旧；同址改参数时必须等旧 server 停干净后再在同一 listener 上起新
  server，关闭超时则本次不切代。
- **Discovery**：Coexist，新旧注册短暂并存，不是空窗。
- **Storage**：Coexist；退休等待短于 drain 超时时，刚换代立刻再 SIGHUP，本次 reload 的 Storage 槽更新可能因旧资源退休未完成而失败，留待后续 reload 重试。

`log.level` 可即时生效；日志文件路径、滚动大小和保留数量仍需重启。`name`、`version` 和
`pidFile` 在进程生命周期内保持不变。hanet 监听地址冲突视为该槽启动失败，不会改用外部 listener。

改 probe 下发相关配置会触发全网 harvester 重建，不宜频繁 SIGHUP。

进程级回归（无真实 etcd / mysqld）见 `scripts/ha-sandbox-admin-reload.sh`（依赖 `tools/cmd/ha-sandbox-mock`）。
脚本会抓取 Admin APM `/metrics` 并核对 reload 相关 gauge 的数值（成功/失败、槽计数、last_success），
以及 Admin gRPC 拦截器指标（`grpc_requests_total`、错误计数、耗时/体积 histogram、`grpc_probe_config_result_total`）。

## 5. 观测

| 文档 | 说明 |
| --- | --- |
| [analysis 指标](observability/analysis-metrics.md) | 扫描、滑窗、切换、外部依赖、采集覆盖与数据清理指标，含 Grafana 配置与清理告警 |
| [admin 指标](observability/admin-metrics.md) | HTTP、gRPC、元数据回退与配置热重载指标，含 Grafana 配置 |
| [receiver 指标](observability/receiver-metrics.md) | Probe / Kafka 接收、MySQL 写入与 Sink 延迟丢弃指标，含 Grafana 配置 |

## 6. 接口

| 文档 | 说明 |
| --- | --- |
| [接口文档索引](api/README.md) | Admin HTTP 与 gRPC 接口清单、服务地址、公共约定和文档模板 |
| [HA Server 列表（HTTP）](api/http/meta-ha-servers.md) | `GET /api/admin/meta/ha-servers`，列出存活的 HA Server 实例及其 IP |
| [HA Server 列表（gRPC）](api/grpc/list-ha-servers.md) | `AdminService/ListHaServers`，与 HTTP 接口返回相同数据 |

## 7. 运维与巡检

| 文档 | 说明 |
| --- | --- |
| [dbha-cli 使用说明](cli/usage.md) | 配置巡检命令，查询服务状态、切换记录和探针上报，逐页浏览或批量导出结果 |
| [第三方许可证清单](licenses/README.md) | 服务端、Probe 与 CLI 的第三方模块许可证全文 |

## 8. 配图维护

全部配图为 SVG 图片，统一存放于 [assets/diagrams/](assets/diagrams/)；图片是唯一图源，正文中不再保留图源码。修改配图请直接编辑 SVG，并遵循该目录 README 中的结构契约、图清单与**逐图**配色对照；文档中涉及颜色的「色例」说明必须与图片实际配色保持一致。

---

返回：[项目 README](../README.md)
