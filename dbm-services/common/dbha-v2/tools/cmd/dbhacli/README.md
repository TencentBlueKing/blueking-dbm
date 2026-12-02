# dbha-cli 使用说明

`dbha-cli` 是 DBHA v2 附带的只读巡检工具，用于查看 dbha 整体状态、HA 服务清单、切换队列与切换日志、
实例最新探针上报，以及探针版本清单。

数据来源原则：

- Admin Web 已有接口能满足的，走 Admin HTTP API；
- 没有接口（或接口参数无法满足「只给实例」的查询）时，直接只读查询 HA storage MySQL（库 `dbha_data`），
  每条查询都在 `START TRANSACTION READ ONLY` 中执行。

| 命令 | 说明 | 数据源 |
|------|------|--------|
| `summary` | 整体状态：各角色存活数、探针上报总数/活跃数、近期切换数 | Admin + MySQL |
| `servers` | HA 服务清单（admin / analysis / receiver） | `GET /api/admin/meta/ha-servers` |
| `switch-queue` | 某业务的切换队列 | `POST /api/admin/switchqueue/` |
| `switch-log` | 实例切换日志 | 有 `--sw-id`：`POST /api/admin/switchlogs/`；否则 `t_db_switching_log` |
| `status` | 实例最新探针上报（每个 harvest_type 一行） | `t_dbha_status` |
| `probe-version` | 探针版本清单（按版本聚合，或 `--list` 逐台列出） | `t_dbha_status.probe` |
| `shell` | 进入交互模式 | - |
| `version` | 版本信息 | - |

---

## 构建与部署

```bash
make cli                       # 产物 build/dbha-cli
CGO_ENABLED=0 go build -o dbha-cli ./tools/cmd/dbhacli
```

`make package-server` 会把 `dbha-cli` 与 `dbha-cli.THIRD_PARTY_LICENSES` 放入 `toolkits/`，
配置模板放入 `etc/dbhacli.yaml`。`deploy.sh -m install` 安装后配置文件权限设为 `0600`；
`deploy.sh -m update` 只更新二进制，不覆盖 `etc/dbhacli.yaml`。

```bash
cd /usr/local/dbha-v2
./toolkits/dbha-cli -c ./etc/dbhacli.yaml summary
```

## 配置

优先级：命令行参数 > 环境变量 > 配置文件（默认 `./etc/dbhacli.yaml`，`-c` 指定）。

| 配置项 | 环境变量 | 参数 | 说明 |
|--------|----------|------|------|
| `admin.endpoint` | `DBHACLI_ADMIN_ENDPOINT` | `--admin-endpoint` | 任一 Admin 节点的 `web.listenAddress`，可省略 scheme |
| `admin.timeout` | `DBHACLI_ADMIN_TIMEOUT` | `--admin-timeout` | 默认 `30s` |
| `storage.endpoint` | `DBHACLI_STORAGE_ENDPOINT` | `--storage-endpoint` | 同 `COMMON_STORAGE_TCP_ENDPOINT` |
| `storage.user` | `DBHACLI_STORAGE_USER` | `--storage-user` | 建议只读账号 |
| `storage.password` | `DBHACLI_STORAGE_PASSWORD` | `--storage-password` | 建议用环境变量注入 |
| `storage.timeout` | `DBHACLI_STORAGE_TIMEOUT` | `--storage-timeout` | 连接与单条查询超时，默认 `10s` |

- 只用到 Admin 的命令不会连接 MySQL，只用到 MySQL 的命令不要求配置 Admin。
- 配置文件权限宽于 `0600` 时，会在 stderr 打印警告。
- **Admin Web 没有鉴权**，请只在受控网络或跳板机上使用。

全局参数：`-o, --output table|json`（默认 `table`）。错误输出到 stderr，格式为 `errmsg: ...`，退出码 1。

---

## 命令

### summary

```bash
dbha-cli summary [--active-within 5m] [--switch-within 24h]
```

- HA servers：按角色统计存活实例数与 IP。
- Probe reports：按 `db_type_name` 统计上报实例总数，以及 `--active-within` 内仍在上报的活跃数。
- Switches：`--switch-within` 内切换记录按状态计数，口径与切换队列一致（不含 notify 记录）。
- 某一部分不可用（如 Admin 不通）时，该部分显示错误，其余照常输出，命令最终返回非 0。

### servers

```bash
dbha-cli servers
```

### switch-queue

```bash
dbha-cli switch-queue --app 100 [--ip 127.0.0.1 --port 3306] [--start 2026-01-02T00:00:00+08:00] [--end ...]
```

- `--app`（bk_biz_id）必填；时间为 RFC3339。
- Admin 接口不支持按 ip/port 过滤，CLI 在客户端翻页过滤：一次最多扫描 20 页（每页 100 条切换记录），
  未凑满也会返回已匹配结果和游标，继续翻页不会漏数。
- `UID` 列即后续 `switch-log --sw-id` 使用的切换记录 ID。

### switch-log

```bash
# 已知切换记录 ID：走 Admin API（接口要求 sw-id、ip、port 同时提供）
dbha-cli switch-log --sw-id 42 --ip 127.0.0.1 --port 3306

# 只知道实例：直查 t_db_switching_log，按 id 倒序分页
dbha-cli switch-log --ip 127.0.0.1 --port 3306 [--bk-biz-id 100] [--bk-cloud-id 0] [--limit 50]
```

ID 语义：`sw-id` / 队列 `UID` 是 `t_db_switching_snapshot_log.id`（整数）；直查结果中的 `SWITCH_ID` 是
`t_db_switching_log.switch_id`（字符串），二者不是同一个字段。表格中过长的日志内容会被截断，完整内容用 `-o json`。

### status

```bash
dbha-cli status --ip 127.0.0.1 --port 3306 [--bk-cloud-id 0] [--harvest-type default] [--raw -o json]
```

每个 harvest_type（default / heartbeat / repldelay）取最近更新的一行。`--raw` 额外查询 `host` 与 `data` 大字段。

### probe-version

```bash
dbha-cli probe-version [--active-within 1h] [--bk-cloud-id 0] [--version 1.2.3]
dbha-cli probe-version --list [--version 1.2.3] [--limit 50]
```

- 默认按版本聚合：探针数（distinct `machine_id`）、实例数、最后上报时间。
- 默认只统计 1 小时内有上报的行，避免已下线实例的旧版本干扰；`--active-within 0` 统计全部。
- `--list` 逐台列出探针，按 `machine_id` 分页。

---

## 分页

适用于 `switch-log`（直查）、`probe-version --list`、`switch-queue`。

| 参数 | 说明 |
|------|------|
| `--limit` | 每页条数，默认 50，范围 1–1000 |
| `--cursor` | 上一页返回的游标；游标绑定命令和过滤参数，参数不同会报错 |
| `--all` | 自动翻完所有页并流式输出（json 变为每行一个对象），最多 100000 行，超出时给出游标 |

- 表格输出末尾提示 `more results, next: --cursor <token>`；json 输出为
  `{"items": [...], "next_cursor": "...", "has_more": true}`。
- 直查数据库使用键集分页（`id < ?` / `machine_id > ?`），不使用 OFFSET，也不做 `COUNT(*)`，
  翻页过程中有新数据写入不会重复或漏读。
- `switch-queue` 由 Admin 接口按 offset 分页，翻页期间有新切换写入时可能出现重复行。

---

## 交互模式

```bash
dbha-cli              # 在终端中不带子命令直接进入
dbha-cli shell        # 显式进入
```

- 提示符 `dbha-cli> `，命令与非交互模式相同；支持历史（`~/.dbha_cli_history`，权限 0600）与 Tab 补全
  （补全引擎首次运行会生成 `~/.config/carapace/styles.json`）。
- `next`（`n`）：用上一条分页命令的参数取下一页。
- `exit` / `quit` / Ctrl+D 退出；输入时 Ctrl+C 清空当前行，命令执行中 Ctrl+C 中止当前查询。
- 连接参数（`-c`、`--admin-*`、`--storage-*`）只能在启动时指定，shell 内输入会报 unknown flag；
  `-o` 可逐条覆盖。
- stdin 不是终端时，`dbha-cli shell` 逐行执行输入（空行和 `#` 开头的行忽略），某行失败继续执行，最终退出码为 1：

```bash
printf 'servers\nstatus --ip 127.0.0.1 --port 3306\n' | dbha-cli shell
```

---

## 第三方依赖

交互模式基于 [reeflective/console](https://github.com/reeflective/console)（Apache-2.0），间接依赖
`reeflective/readline`、`carapace`、`carapace-shlex`（Apache-2.0）、`go-shellquote`、`uniseg`（MIT）、
`mvdan.cc/sh`、`golang.org/x/exp`（BSD-3-Clause）。二进制链接的全部第三方模块及其许可证全文见
`THIRD_PARTY_LICENSES`（打包为 `toolkits/dbha-cli.THIRD_PARTY_LICENSES`）。其中 `juju/ratelimit`
（LGPLv3，附静态链接例外）经 `go-pubpkg` 引入，现有服务已在使用。

依赖变更后，在 `dbha-v2` 目录按 `go list -deps ./tools/cmd/dbhacli` 列出的非主模块重新生成该文件。
