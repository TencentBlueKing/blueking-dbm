# go-mcporter

MCP, made portable — [mcporter](https://mcporter.sh/) 的 Go 实现。

`go-mcporter` 是 mcporter 的 Go 重新实现，能自动发现编辑器中配置的 MCP (Model Context Protocol) 服务器，并提供统一的 `list` 和 `call` 命令接口。

## 特性

- **零配置发现** — 自动读取 Cursor、Claude Code/Desktop、Codex、Windsurf、OpenCode、VS Code 的 MCP 服务器配置
- **统一 CLI** — 用 `list` 列出服务器/工具，用 `call` 调用工具
- **多种传输方式** — stdio（子进程）、HTTP（Streamable HTTP）、SSE
- **多种参数格式** — `key:value`、`key=value`、`--key value`、`--args '{...}'`
- **临时连接** — 无需编辑配置文件即可连接任意 MCP 端点
- **类型转换** — 自动数字/布尔值转换（`--raw-strings` 禁用）
- **JSON 输出** — 使用 `--json` 输出稳定的 JSON，方便脚本使用

## 安装

```bash
go install dbm-services/common/dbm-mcp-cli@latest
```

或从源码构建：

```bash
git clone https://dbm-services/common/dbm-mcp-cli.git
cd go-mcporter
go build -o go-mcporter .
```

## 快速开始

### 列出所有已配置的服务器

```bash
go-mcporter list
```

### 列出某个服务器的工具

```bash
go-mcporter list linear
go-mcporter list linear --schema          # 包含 JSON Schema
go-mcporter list linear --all-parameters  # 显示可选参数
go-mcporter list linear --brief           # 紧凑输出
```

### 列出指定工具

```bash
go-mcporter list linear.create_issue
```

### 调用工具

```bash
# 冒号写法
go-mcporter call linear.create_issue title:"Bug report" team:ENG

# 等号写法
go-mcporter call linear.create_issue title="Bug report" team=ENG

# 标志写法
go-mcporter call linear.create_issue --title "Bug report" --team ENG

# JSON 写法
go-mcporter call linear.create_issue --args '{"title":"Bug report","team":"ENG"}'

# 文件引用（@开头的值会读取文件内容展开后发送给 MCP server）
go-mcporter call myserver.analyze_sql sql:@/tmp/slow.sql
go-mcporter call myserver.review --args '{"title":"slow report","content":"@/tmp/slow.md"}'
```

### 临时连接

```bash
# 直接连接远程 MCP 服务器
go-mcporter list --http-url https://mcp.example.com/mcp

# 连接本地 stdio 服务器
go-mcporter list --stdio "node server.js" --name my-server

# 在临时服务器上调用工具
go-mcporter call --http-url https://mcp.example.com/mcp --name example example.search query=test
```

## DBM MCP 集成

`go-mcporter` 支持通过环境变量自动注入 DBM MCP 服务器配置，无需手动编写配置文件。

### 环境变量

| 变量 | 说明 |
|------|------|
| `DBM_MCPS` | MCP 服务器 URL 列表，支持空格、逗号、换行分隔 |
| `DBM_MCPS_FILE` | MCP 服务器列表文件路径（默认 `~/.bkdbm_mcp_servers`） |
| `ACCESS_TOKEN` | 用户访问令牌，用于 API 鉴权 |
| `ACCESS_TOKEN_FILE` | 令牌文件路径（默认 `~/.bkdbm_access_token`） |
| `BK_API_URL_TMPL` | API URL 模板, 用于在 DBM_MCPS 不包含 http 前缀时自动拼接到成合法的 mcp url(默认 `http://{api_name}.bkapigw.example.com`) |

### DBM_MCPS 解析逻辑

按以下顺序查找 MCP 服务器列表，找到即停：

1. **`DBM_MCPS` 环境变量** — 最高优先级，直接使用
2. **`DBM_MCPS_FILE` 指定的文件**（默认 `~/.bkdbm_mcp_servers`）— 当环境变量为空时从文件读取

文件内容格式与环境变量相同，支持空格、逗号、换行分隔的 URL 列表。

当 `DBM_MCPS` 为空时，才继续尝试 `DBM_MCPS_FILE`。不论 `DBM_MCPS` 与 `DBM_MCPS_FILE` 为何，都会继续读取 `~/.mcporter/mcporter.json`，后者存在相同 mcp server name 时会被环境变量覆盖。


### ACCESS_TOKEN 解析逻辑

按以下顺序查找访问令牌，找到即停：

1. **`ACCESS_TOKEN` 环境变量** — 最高优先级
2. **`ACCESS_TOKEN_FILE` 指定的文件**（默认 `~/.bkdbm_access_token`）— 从文件读取，自动 trim 空白

### DBM_MCPS 格式

支持以下几种写法：

```bash
# 空格分隔
export DBM_MCPS="https://example.com/mcp-servers/server1/mcp/ https://example.com/mcp-servers/server2/mcp/"

# 逗号分隔
export DBM_MCPS="https://example.com/mcp-servers/server1/mcp/,https://example.com/mcp-servers/server2/mcp/"

# 括号包裹（bash 数组风格）
export DBM_MCPS="(https://example.com/mcp-servers/server1/mcp/ https://example.com/mcp-servers/server2/mcp/)"

# 或写入文件（每行一个 URL）
cat > ~/.bkdbm_mcp_servers << 'EOF'
https://example.com/mcp-servers/server1/mcp/
https://example.com/mcp-servers/server2/mcp/
EOF
```

### 配置合并逻辑

`go-mcporter` 会将 `mcporter.json` 配置文件和环境变量（`DBM_MCPS`）中的 MCP server 进行合并：

- **同名 server**：以环境变量（`DBM_MCPS`）的配置为准，覆盖 `mcporter.json` 中的同名配置
- **不同名 server**：两边都保留，合并为最终的 server 列表

即环境变量注入的 server 优先级高于配置文件。

### 工作原理

当设置了 `DBM_MCPS` 环境变量后，`list` 和 `call` 命令会自动注入对应的 MCP 服务器配置，鉴权头格式为：

```json
{"access_token": "<ACCESS_TOKEN 的值>"}
```

### genconfig 命令

`genconfig` 命令可以根据环境变量生成 `mcporter.json` 配置文件，方便查看或导出配置。

```bash
# 设置环境变量
export DBM_MCPS="https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-dbmeta-query/mcp/ https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-mysql-query/mcp/"
export ACCESS_TOKEN="your-token"

# 输出到 stdout
go-mcporter genconfig

# 写入文件
go-mcporter genconfig -o mcporter.json

# 生成后搭配 --config 使用
go-mcporter genconfig -o /tmp/dbm.json && go-mcporter --config /tmp/dbm.json list
```

输出示例：

```json
{
  "mcpServers": {
    "bkdbm-mcp-prod-dbmeta-query": {
      "baseUrl": "https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-dbmeta-query/mcp/",
      "headers": {
        "X-Bkapi-Authorization": "{\"access_token\": \"your-token\"}"
      }
    },
    "bkdbm-mcp-prod-mysql-query": {
      "baseUrl": "https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-mysql-query/mcp/",
      "headers": {
        "X-Bkapi-Authorization": "{\"access_token\": \"your-token\"}"
      }
    }
  },
  "imports": []
}
```

## 配置

### 配置文件格式

`~/.mcporter/mcporter.json`（或 `$XDG_CONFIG_HOME/mcporter/mcporter.json`）：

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
    }
  },
  "imports": ["cursor", "claude-code", "claude-desktop", "vscode"]
}
```

### 配置发现顺序

1. `--config <file>` 标志或 `MCPORTER_CONFIG` 环境变量
2. `$XDG_CONFIG_HOME/mcporter/mcporter.json[c]` 或 `~/.mcporter/mcporter.json[c]`
3. `<project>/config/mcporter.json`
4. 自动从编辑器导入（cursor、claude-code、claude-desktop、codex、windsurf、opencode、vscode）
5. `DBM_MCPS` 环境变量注入

### 环境变量插值

所有字符串字段支持 `${VAR}` 和 `${VAR:-default}` 语法。

## CLI 参考

### 全局标志

| 标志 | 说明 |
|------|------|
| `--config <file>` | 指定配置文件路径 |
| `--root <dir>` | 指定根目录 |
| `--json` | 输出 JSON 到 stdout |

### `list [server[.tool]]`

| 标志 | 说明 |
|------|------|
| `--schema` | 打印每个工具的 JSON Schema |
| `--brief` / `--signatures` | 紧凑输出 |
| `--all-parameters` | 在签名中包含可选参数 |
| `--timeout <ms>` | 每个服务器的超时时间（默认：30000） |
| `--http-url <url>` | 临时 HTTP 端点 |
| `--stdio <cmd>` | 临时 stdio 命令 |
| `--name <name>` | 临时服务器名称 |

### `call <server.tool> [args...]`

| 标志 | 说明 |
|------|------|
| `--server <name>` | 指定服务器名称 |
| `--tool <name>` | 指定工具名称 |
| `--output <mode>` | 输出格式：text\|markdown\|json\|raw（默认：text） |
| `--timeout <ms>` | 调用超时时间（默认：60000） |
| `--raw-strings` | 禁用数字转换 |
| `--no-coerce` | 禁用所有类型转换 |
| `--http-url <url>` | 临时 HTTP 端点 |
| `--stdio <cmd>` | 临时 stdio 命令 |
| `--name <name>` | 临时服务器名称 |

### `genconfig`

| 标志 | 说明 |
|------|------|
| `-o, --output <file>` | 写入文件（默认输出到 stdout） |

## 依赖

- [cobra](https://github.com/spf13/cobra) — CLI 框架
- [mcp-go](https://github.com/mark3labs/mcp-go) — MCP Go SDK
- [jsonc](https://github.com/tidwall/jsonc) — JSONC（带注释的 JSON）解析器
- [color](https://github.com/fatih/color) — 终端彩色输出

## 许可证

MIT
