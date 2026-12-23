# go-mcporter 项目文档

> MCP, made portable — Go 实现的 [mcporter](https://mcporter.sh/)

`go-mcporter` 是一个 MCP（Model Context Protocol）便携式 CLI 工具的 Go 语言重实现。它能自动发现编辑器中配置的 MCP 服务器，并提供统一的 `list`、`call`、`desc`、`config` 接口。

---

## 目录

- [架构总览](#架构总览)
- [目录结构](#目录结构)
- [核心功能](#核心功能)
  - [配置发现与管理](#1-配置发现与管理)
  - [MCP 运行时](#2-mcp-运行时)
  - [参数解析](#3-参数解析)
  - [输出格式化](#4-输出格式化)
  - [结构化日志](#5-结构化日志)
- [CLI 命令参考](#cli-命令参考)
- [基础使用方法](#基础使用方法)
- [构建与安装](#构建与安装)
- [依赖说明](#依赖说明)

---

## 架构总览

```
┌─────────────────────────────────────────────────────────────┐
│                         main.go                              │
│                    (logger.Init → cmd.Execute)               │
└─────────────────────────────┬───────────────────────────────┘
                              │
┌─────────────────────────────▼───────────────────────────────┐
│                        cmd/ (CLI 层)                         │
│    root.go → list.go / call.go / desc.go / config.go        │
└───────┬──────────┬──────────┬───────────┬───────────────────┘
        │          │          │           │
┌───────▼──┐ ┌────▼────┐ ┌──▼────┐ ┌────▼────┐
│ config/  │ │ parser/ │ │output/│ │ runtime/│
│ 配置发现  │ │ 参数解析 │ │格式化  │ │MCP 连接 │
│ 读写管理  │ │ 类型转换 │ │       │ │工具调用  │
└──────────┘ └─────────┘ └───────┘ └─────────┘
                                        │
                              ┌──────────▼──────────┐
                              │   mcp-go SDK        │
                              │ (stdio / HTTP 传输)  │
                              └─────────────────────┘
```

**核心流程：**

1. 用户输入 CLI 命令
2. `config.Discover()` 自动发现并合并所有配置来源
3. `runtime.NewRuntime()` 创建运行时
4. `runtime.CreateClient()` 根据传输方式建立 MCP 连接（stdio 子进程 / HTTP）
5. 执行操作（list / call / desc）并通过 `output.Format*` 格式化输出

---

## 目录结构

```
go-mcporter/
├── main.go                          # 程序入口
├── go.mod / go.sum                  # Go 模块依赖
├── Makefile                         # 构建脚本（多平台交叉编译）
├── Dockerfile / Dockerfile.base     # Docker 容器化
├── dbm-mcp-cli                      # 辅助脚本（配合 DBM MCP 使用）
├── requirements.txt                 # Python 依赖（Docker 用）
│
├── cmd/                             # CLI 命令层（基于 cobra）
│   ├── root.go                      # 根命令 + 全局 flags
│   ├── list.go                      # list 子命令：列出服务器/工具
│   ├── call.go                      # call 子命令：调用 MCP 工具
│   ├── desc.go                      # desc 子命令：查看工具详情
│   └── config.go                    # config 子命令组（list/get/add/remove/import/doctor）
│
├── internal/                        # 内部实现包
│   ├── config/                      # 配置发现、解析、读写
│   │   ├── config.go               # 核心数据结构（McporterConfig, ServerConfig）
│   │   ├── discover.go             # 多源配置发现引擎
│   │   ├── envexpand.go            # ${VAR} / ${VAR:-default} 环境变量展开
│   │   ├── jsonc.go                # JSONC（带注释的 JSON）解析
│   │   └── writer.go              # 配置文件增删改查
│   │
│   ├── logger/                     # 结构化日志
│   │   └── logger.go              # 基于 slog 的 JSON 日志（MCPORTER_LOG 环境变量启用）
│   │
│   ├── output/                     # 输出格式化
│   │   └── formatter.go           # text/json/raw/markdown 输出 + JSDoc 风格签名
│   │
│   ├── parser/                     # 参数解析器
│   │   ├── selector.go            # server.tool 选择器解析
│   │   ├── args.go                # key:value / key=value / --key value 参数解析
│   │   ├── coerce.go              # 类型强制转换（string → bool/number/null/json）
│   │   └── funcall.go             # 函数调用语法解析 server.tool(arg: val)
│   │
│   └── runtime/                    # MCP 运行时
│       ├── runtime.go             # Runtime 核心（并发连接、列表工具、调用工具）
│       ├── client.go              # MCP 客户端工厂（stdio / HTTP）
│       └── adhoc.go               # ad-hoc 临时连接支持
│
└── build/                          # 构建输出目录
```

---

## 核心功能

### 1. 配置发现与管理

**模块：** `internal/config/`

#### 多源配置合并

配置按优先级从高到低合并：

| 优先级 | 来源 | 路径 |
|--------|------|------|
| 1 | 显式指定 | `--config <file>` 或 `MCPORTER_CONFIG` |
| 2 | 用户级 | `~/.mcporter/mcporter.json[c]` 或 `$XDG_CONFIG_HOME/mcporter/` |
| 3 | 项目级 | `<project>/config/mcporter.json` |
| 4 | 编辑器导入 | Cursor / Claude Code / Claude Desktop / Codex / Windsurf / OpenCode / VS Code |

编辑器配置为最低优先级，不覆盖已有定义。

#### 核心数据结构

```go
type McporterConfig struct {
    McpServers map[string]*ServerConfig `json:"mcpServers"`
    Imports    []string                 `json:"imports,omitempty"`
}

type ServerConfig struct {
    Description string            // 描述
    BaseURL     string            // HTTP 端点（baseUrl / url / serverUrl 三选一）
    Command     string            // stdio 命令
    Args        []string          // 命令参数
    Cwd         string            // 工作目录
    Env         map[string]string // 环境变量
    Headers     map[string]string // HTTP 请求头
    AllowedTools []string         // 工具白名单
    BlockedTools []string         // 工具黑名单
}
```

#### 环境变量插值

支持 `${VAR}` 和 `${VAR:-default}` 语法，对 ServerConfig 中所有字符串字段自动展开。

#### 编辑器配置路径（macOS）

| 编辑器 | 路径 |
|--------|------|
| Cursor | `~/.cursor/mcp.json`、项目 `.cursor/mcp.json` |
| Claude Code | `~/.claude/settings.local.json`、`~/.claude/mcp.json` |
| Claude Desktop | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| VS Code | `~/Library/Application Support/Code/User/mcp.json` |
| Windsurf | `~/.codeium/windsurf/mcp_config.json` |
| Codex | `~/.codex/config.json` |

---

### 2. MCP 运行时

**模块：** `internal/runtime/`

#### 双传输支持

| 传输方式 | 实现 | 适用场景 |
|----------|------|----------|
| **stdio** | 启动子进程，通过 stdin/stdout 通信 | 本地 MCP 服务器 |
| **HTTP** | Streamable HTTP 传输 | 远程 MCP 服务器 |

#### 核心操作

- **`ListAllServers`** — 并发连接所有已配置服务器，返回状态和工具数量
- **`ListTools`** — 连接单个服务器，获取其所有工具定义
- **`CallTool`** — 连接服务器并调用指定工具

#### Ad-hoc 连接

无需编辑配置文件，通过 `--http-url` 或 `--stdio` 直连任意 MCP 服务器。

---

### 3. 参数解析

**模块：** `internal/parser/`

#### 支持 5 种参数格式

| 格式 | 示例 | 说明 |
|------|------|------|
| 冒号表示法 | `key:value` | 简洁格式 |
| 等号表示法 | `key=value` | 标准 key-value |
| Flag 表示法 | `--key value` | 类命令行 flag |
| JSON 表示法 | `--args '{"k":"v"}'` | 完整 JSON 对象 |
| 函数调用语法 | `server.tool(k: "v", n: 42)` | TypeScript 风格 |

#### 函数调用语法详解

```bash
# 命名参数
mcporter call 'linear.create_comment(issueId: "LNR-123", body: "Hello")'

# 位置参数（自动映射为 _0, _1, ...）
mcporter call 'context7.resolve-library-id("React hooks", "react")'

# 混合类型：字符串、数字、布尔、null、数组、嵌套对象
mcporter call 'server.tool(name: "test", count: 42, tags: [1, 2, 3])'

# 嵌套对象（key 不需要引号）
mcporter call 'server.tool(config: {host: "localhost", port: 3306})'

# URL 选择器
mcporter call 'https://example.com/mcp.search(query: "test")'

# 空参数
mcporter call 'server.tool()'
```

#### 类型强制转换

自动识别：`"true"` → `bool`、`"42"` → `number`、`"null"` → `nil`、JSON 对象/数组

可通过 `--raw-strings` 或 `--no-coerce` 禁用。

---

### 4. 输出格式化

**模块：** `internal/output/`

| 模式 | 说明 |
|------|------|
| `text` | 默认，人类可读文本 |
| `json` | 结构化 JSON（适合脚本） |
| `raw` | 原始 MCP 响应 |
| `markdown` | Markdown 格式 |

工具签名输出支持 JSDoc 风格：

```typescript
  /**
   * Create a new comment on an issue
   *
   * @param issueId The issue ID
   * @param body Comment body text
   */
  function create_comment(issueId: string, body: string);
```

---

### 5. 结构化日志

**模块：** `internal/logger/`

通过 `MCPORTER_LOG` 环境变量启用，输出 JSON 格式日志：

```bash
MCPORTER_LOG=/tmp/mcporter.log mcporter call server.tool arg:val
```

记录字段：`command`、`server`、`tool`、`args`、`duration`、`exit_status`、`error`

---

## CLI 命令参考

### 全局 Flags

| Flag | 说明 |
|------|------|
| `--config <file>` | 指定配置文件路径 |
| `--root <dir>` | 指定项目根目录 |
| `--json` | 输出 JSON 格式 |

### `list [server[.tool]]`

列出服务器和工具。

| Flag | 说明 |
|------|------|
| `--schema` | 显示 JSON Schema |
| `--brief` / `--signatures` | 简洁模式 |
| `--all-parameters` | 包含可选参数 |
| `--timeout <ms>` | 超时时间（默认 30000） |
| `--http-url <url>` | Ad-hoc HTTP 连接 |
| `--stdio <cmd>` | Ad-hoc stdio 连接 |
| `--name <name>` | Ad-hoc 服务器名 |

### `call <server.tool> [args...]`

调用 MCP 工具。

| Flag | 说明 |
|------|------|
| `--server <name>` | 覆盖服务器名 |
| `--tool <name>` | 覆盖工具名 |
| `--output <mode>` | 输出格式：text\|markdown\|json\|raw |
| `--timeout <ms>` | 超时时间（默认 60000） |
| `--raw-strings` | 禁用数字转换 |
| `--no-coerce` | 禁用所有类型转换 |
| `--args <json>` | JSON 格式参数 |
| `--http-url <url>` | Ad-hoc HTTP 连接 |
| `--stdio <cmd>` | Ad-hoc stdio 连接 |
| `--name <name>` | Ad-hoc 服务器名 |

### `desc <server.tool>`

显示工具详细描述和 JSON Schema。

| Flag | 说明 |
|------|------|
| `--timeout <ms>` | 超时时间（默认 30000） |
| `--all-parameters` | 显示所有参数（默认 true） |

### `config` 子命令组

| 子命令 | 说明 |
|--------|------|
| `config list [filter]` | 列出所有合并后的服务器 |
| `config get <name>` | 显示单个服务器完整定义 |
| `config add <name>` | 添加新服务器到配置 |
| `config remove <name>` | 从配置移除服务器 |
| `config import [kind]` | 查看/复制编辑器配置 |
| `config doctor` | 验证配置文件健康状况 |

---

## 基础使用方法

### 1. 列出所有已配置的 MCP 服务器

```bash
go-mcporter list
```

输出示例：
```
● linear — Linear issues (5 tools)
● github — GitHub integration (12 tools)
● context7 — Documentation context (3 tools)
```

### 2. 查看某个服务器的所有工具

```bash
go-mcporter list linear
go-mcporter list linear --brief          # 简洁签名模式
go-mcporter list linear --schema         # 包含 JSON Schema
```

### 3. 查看单个工具详情

```bash
go-mcporter desc linear.create_issue
```

### 4. 调用工具

```bash
# 冒号表示法
go-mcporter call linear.create_issue title:"Bug report" team:ENG

# 等号表示法
go-mcporter call linear.create_issue title="Bug report" team=ENG

# Flag 表示法
go-mcporter call linear.create_issue --title "Bug report" --team ENG

# JSON 表示法
go-mcporter call linear.create_issue --args '{"title":"Bug report","team":"ENG"}'

# 函数调用语法（推荐）
go-mcporter call 'linear.create_issue(title: "Bug report", team: "ENG")'
```

### 5. Ad-hoc 直连远程服务器

```bash
# 连接远程 HTTP MCP 服务器
go-mcporter list --http-url https://mcp.example.com/mcp

# 调用远程工具
go-mcporter call --http-url https://mcp.example.com/mcp --name ex ex.search query:test

# 函数调用语法 + URL
go-mcporter call 'https://mcp.example.com/mcp.search(query: "test")'

# 连接本地 stdio 服务器
go-mcporter list --stdio "node server.js" --name my-server
```

### 6. 配置管理

```bash
# 添加服务器
go-mcporter config add my-server --url https://mcp.example.com/mcp
go-mcporter config add my-tool --command npx --args "-y,my-mcp-tool"

# 从编辑器导入
go-mcporter config import cursor
go-mcporter config import claude-code --copy

# 移除服务器
go-mcporter config remove my-server

# 诊断配置
go-mcporter config doctor
```

### 7. JSON 输出（适合脚本集成）

```bash
go-mcporter list --json
go-mcporter call linear.search --output json query:test
go-mcporter config list --json
```

### 8. 日志记录

```bash
# 启用日志
export MCPORTER_LOG=/tmp/mcporter.log
go-mcporter call linear.create_issue title:"test"

# 查看日志
cat /tmp/mcporter.log
```

---

## 构建与安装

### 快速安装

```bash
go install dbm-services/common/dbm-mcp-cli@latest
```

### 从源码构建

```bash
git clone https://dbm-services/common/dbm-mcp-cli.git
cd go-mcporter

# 构建当前平台
make build

# 交叉编译全平台
make build-all

# 安装到系统
make install
```

### Makefile 目标

| 目标 | 说明 |
|------|------|
| `make build` | 构建当前平台（`-trimpath -s -w`） |
| `make build-linux` | 交叉编译 Linux amd64 |
| `make build-darwin` | 交叉编译 macOS arm64 |
| `make build-windows` | 交叉编译 Windows amd64 |
| `make build-all` | 全平台构建 |
| `make test` | 运行测试 |
| `make clean` | 清理构建产物 |
| `make install` | 安装到 `$GOPATH/bin` 或 `/usr/local/bin` |

### Docker

```bash
make build-linux
docker build -t go-mcporter .
```

---

## 依赖说明

| 依赖 | 版本 | 用途 |
|------|------|------|
| [cobra](https://github.com/spf13/cobra) | v1.8.1 | CLI 框架 |
| [mcp-go](https://github.com/mark3labs/mcp-go) | v0.54.0 | MCP 协议 SDK（核心） |
| [jsonc](https://github.com/tidwall/jsonc) | v0.3.3 | JSONC 解析（去注释和尾部逗号） |
| [color](https://github.com/fatih/color) | v1.19.0 | 终端彩色输出 |

Go 版本要求：**1.25.5+**

---

## 配置文件示例

`~/.mcporter/mcporter.json`:

```jsonc
{
  "mcpServers": {
    "linear": {
      "description": "Linear issues",
      "baseUrl": "https://mcp.linear.app/mcp",
      "headers": { "Authorization": "Bearer ${LINEAR_API_KEY}" }
    },
    "my-tool": {
      "command": "node",
      "args": ["./server.js"],
      "env": { "API_KEY": "${MY_API_KEY}" }
    },
    "python-server": {
      "command": "python",
      "args": ["-m", "my_mcp_server"],
      "cwd": "~/projects/mcp-server"
    }
  },
  "imports": ["cursor", "claude-code", "claude-desktop", "vscode"]
}
```
