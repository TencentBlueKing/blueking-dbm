# DBHA v2 开发指引

DBHA v2 是数据库高可用系统，负责监控实例状态、判定故障和执行切换。
本指引适用于 `dbm-services/common/dbha-v2/` 及其子目录。项目使用 Go 1.26.0，采用 MIT 许可证。

## 工作边界

从仓库根目录接到本模块任务时，先读 `dbm-services/common/dbha-v2/AGENTS.md`。从模块目录开始时直接读本文件。
所有任务都须遵守本节和[任务边界](dbm-services/common/dbha-v2/docs/agents/development.md#任务边界)。
专项文档按任务补充要求，不能放宽通用限制。要求冲突且无法兼顾时，先说明冲突并等待确认。

「必须」和「禁止」是强制要求。「应当」表示默认做法，偏离时说明原因。「建议」表示可选做法。

默认在模块目录启动构建、测试和脚本，使用仓库的 Go 工作区。Git 和 PreCI 命令从仓库根目录执行。
切换目录不扩大写入权限。

- 用中文沟通。问答、诊断和评审默认只读。任何写入前先说明方案并取得明确确认。
- 只改模块内获批的文件，保留用户已有改动。模块外的调用方、测试、配置和依赖只读。
  不改上层 `go.work` 和 `go.work.sum`。发现越界写入时立即停止并报告，不擅自回退。
- 以实际调用方为准，保持接口、配置、数据、日志、指标和告警语义兼容。范围或契约变化时先重新确认。
- 不泄露敏感信息。测试、模拟数据和文档样例只用环回地址。验证不连接生产服务。
  临时产物放在仓库外的独立目录，沙盒使用约定的隔离目录。只清理本次创建的资源。
- 安装依赖、启停进程、写库、迁移、部署或修改外部资源前，先确认操作已获授权。命令示例不代表授权。
- 修改 `CHANGELOG.md` 等变更记录、提交和推送分别需要明确授权。
  提交前按[交付规范](dbm-services/common/dbha-v2/docs/agents/git.md#提交与推送)检测 `preci`。
  找到命令时必须扫描通过。找不到时输出一行英文警告，跳过扫描并继续其他提交检查。

## 架构与定位

系统包含四个常驻服务和一个按需运行的命令行工具。`cmd/` 存放入口，`internal/` 存放对应实现。

| 组件 | 入口目录 | 职责定位 |
| --- | --- | --- |
| Admin | `cmd/admin/` | 提供 HTTP 和 gRPC 接口，管理探针配置、服务发现和数据库操作 |
| Probe | `cmd/probe/` | 获取配置，采集 MySQL、Redis 等数据库实例的状态和指标 |
| Receiver | `cmd/receiver/` | 接收 gRPC 上报或消费 Kafka 消息，将采集数据写入存储库 |
| Analysis | `cmd/analysis/` | 分析实例状态，判定故障并按策略执行切换 |
| CLI | `cmd/cli/` | 只读查询和巡检，查看切换日志、探针状态和版本等信息。触发 HA 内部流程属于后续规划 |

定位跨组件问题时，先区分以下链路：

- 配置与上报：Probe 可从 Admin 拉取配置并在本地渲染。采集后按配置通过 GSE 上报或用 gRPC 直连 Receiver。
- 故障切换：Analysis 读取存储库中的状态，结合探测结果和策略判定是否切换。
- 服务发现：仅 Admin、Analysis 和 Receiver 通过 `pkg/discovery` 向 etcd 注册。
  Analysis 利用 etcd 的互斥锁和选举机制协调多个实例。
- 巡检：CLI 按命令和过滤条件调用 Admin 接口或只读查询 HA 存储库，不参与服务注册。

扩展数据库能力时从 `internal/provider/` 查找实现和注册清单。公共能力位于 `pkg/`，
其中 `pkg/haapi` 提供共享协议类型和快照转换逻辑，`pkg/storage` 管理连接、数据模型和存储访问。

## 基本工作流

1. 开始前读[任务边界](dbm-services/common/dbha-v2/docs/agents/development.md#任务边界)，判断任务是只读分析还是实施。
2. 定位组件、调用方和已有实现，按下节查阅相关规则。只读任务到此报告证据、结论和不确定项。
3. 实施前记录已有差异，说明涉及文件、操作、影响和验证方法。用户确认后再做最小改动。
4. 优先复用已有能力。只格式化本次修改的 Go 文件。生成文件先改源定义，再核对生成差异。
5. 按影响范围验证。修复缺陷时说明触发条件和根因，补回归测试，检查相邻路径并对比修复前后的结果。
6. 对照基线核对改动，按[交付检查](dbm-services/common/dbha-v2/docs/agents/development.md#交付检查)报告结果和未验证项。

以下命令不列出被 Git 忽略的未跟踪文件。若任务涉及这些文件，须单独核对其变更前后的状态。
在仓库根目录核对文件范围，实施前后各执行一次：

```bash
git --no-pager diff --cached --name-status
git --no-pager diff --name-status
git ls-files --others --exclude-standard
```

从模块目录测试受影响的包。以服务发现为例：

```bash
go test -race ./pkg/discovery/...
```

`make test` 会先重新生成数据库注册相关文件。`make format` 会格式化整个模块并整理依赖，须单独获准。

## 按任务查阅

本文和 `docs/agents/` 下的链接以仓库根目录为基准。从模块目录读取时去掉 `dbm-services/common/dbha-v2/` 前缀。
若无法跳转，直接读取 `#` 前的文件路径，再定位对应章节。仍无法读取时报告缺失路径，不跳过必要规则。

先根据任务和文件类型选择以下章节。涉及多类任务时合并阅读，完成后按基本工作流核对交付结果。

- 问答、诊断与方案设计：按[开发与协作规范](dbm-services/common/dbha-v2/docs/agents/development.md)核对现状和调用方，默认只读。
- 开发、修复、重构和代码评审：[复用与兼容性](dbm-services/common/dbha-v2/docs/agents/development.md#复用与兼容性)、[编码规范](dbm-services/common/dbha-v2/docs/agents/coding.md)、[测试与回归](dbm-services/common/dbha-v2/docs/agents/testing.md)。
  评审另读[代码评审](dbm-services/common/dbha-v2/docs/agents/development.md#代码评审)，报告问题不代表获准修复。
- 新建、修改或评审源码：按[源码与日志](dbm-services/common/dbha-v2/docs/agents/coding.md#源码与日志)检查许可头和日志。
  Go 文件另读 [Go 代码规范](dbm-services/common/dbha-v2/docs/agents/coding.md#go-代码规范)，命令变更另读[服务命令与 CLI](dbm-services/common/dbha-v2/docs/agents/coding.md#服务命令与-cli)。
- 测试、模拟数据和配置示例：先读[测试环境与用例](dbm-services/common/dbha-v2/docs/agents/testing.md#测试环境与用例)，再按[回归验证](dbm-services/common/dbha-v2/docs/agents/testing.md#回归验证)选择检查范围。
- 修改依赖、数据库扩展或协议：[依赖变更](dbm-services/common/dbha-v2/docs/agents/coding.md#依赖变更)、[生成文件](dbm-services/common/dbha-v2/docs/agents/coding.md#生成文件)、[Protobuf 兼容性](dbm-services/common/dbha-v2/docs/agents/coding.md#protobuf-兼容性)。
- 验证切换逻辑：[故障判定与切换](dbm-services/common/dbha-v2/docs/agents/testing.md#故障判定与切换)。
- 验证 Admin 或 Probe 链路：先读[测试前提](dbm-services/common/dbha-v2/docs/agents/testing.md#测试环境与用例)和[沙盒执行前检查](dbm-services/common/dbha-v2/docs/agents/sandbox.md#执行前检查)，再选对应脚本。
- 上游对齐：[同步核验](dbm-services/common/dbha-v2/docs/agents/git.md#同步核验)。扫描、提交或推送前读 [Git 交付规范](dbm-services/common/dbha-v2/docs/agents/git.md)。
- 编写或评审文档：[文档检查](dbm-services/common/dbha-v2/docs/agents/development.md#文档检查)、[写作规范](dbm-services/common/dbha-v2/docs/agents/writing_standards.md)。

按问题查找业务和运维资料：

- 组件关系与部署拓扑：[架构总览](dbm-services/common/dbha-v2/docs/architecture/overview.md)。
- 配置下发、采集、故障切换和探测设计：[文档索引](dbm-services/common/dbha-v2/docs/README.md)。
- 接口与查询参数：[API 索引](dbm-services/common/dbha-v2/docs/api/README.md)、[CLI 使用说明](dbm-services/common/dbha-v2/docs/cli/usage.md)。
- 构建、打包与部署：[Makefile](dbm-services/common/dbha-v2/Makefile)、[部署指引](dbm-services/common/dbha-v2/scripts/README.md)。
- 核对第三方依赖许可：[开源许可](dbm-services/common/dbha-v2/docs/licenses/README.md)。
