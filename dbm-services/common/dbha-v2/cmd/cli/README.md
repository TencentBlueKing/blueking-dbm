# dbha-cli 使用说明

`dbha-cli` 是随 DBHA v2 服务端发布的只读巡检命令，按需执行，不常驻运行。
它可以查询整体状态、HA 服务清单、切换队列、切换日志、实例最新探针上报和探针版本清单。
每次调用执行一个子命令。支持[分页](#分页)的查询可以在终端中按回车浏览结果，按 `q` 退出。

数据来源原则：

- Admin Web 已有接口能满足的查询，走 Admin HTTP API。
- Admin Web 没有对应接口，或接口参数无法满足仅按实例过滤的查询，直接只读查询 HA storage MySQL（库 `dbha_data`）。每条 MySQL 查询都在 `START TRANSACTION READ ONLY` 事务中执行。

| 命令 | 说明 | 数据源 |
|------|------|--------|
| `summary` | 整体状态：各角色存活数、探针上报总数与活跃数、近期切换数 | Admin + MySQL |
| `servers` | HA 服务清单（`admin` / `analysis` / `receiver`） | `GET /api/admin/meta/ha-servers` |
| `switch-queue` | 最近切换；带 `--app` 时查指定业务 | 无 `--app` 查 `t_db_switching_snapshot_log`；有 `--app` 走 `POST /api/admin/switchqueue/` |
| `switch-log` | 最近切换日志，或按实例、`--uid`、`--sw-id` 收窄 | `--uid`、`--ip`、`--port` 都有且无其它过滤时走 Admin；其余查 `t_db_switching_log` |
| `status` | 最近探针上报；同时带 `--ip` 和 `--port` 时查单实例 | `t_dbha_status` |
| `probe-version` | 探针版本清单（按版本聚合，或加 `--list` 逐台列出） | `t_dbha_status.probe` |
| `version` | 版本信息 | - |

---

## 构建与部署

在 `dbha-v2` 目录中任选一条命令单独构建：

```bash
make cli                       # 产物位于 build/dbha-cli
CGO_ENABLED=0 go build -o dbha-cli ./cmd/cli
```

`make package-server` 将 `dbha-cli` 与 `dbha-cli.THIRD_PARTY_LICENSES` 放入服务端包的 `bin/` 目录。
[部署脚本](../../scripts/README.md#deploysh) 在安装时复制包内的 `etc/cli.yaml`，并将权限设为 `0600`。
缺少配置模板时，安装会跳过该文件。更新时只替换巡检命令和许可文件，不新增或覆盖巡检配置。

安装后查询整体状态：

```bash
cd /usr/local/dbha-v2
./bin/dbha-cli summary
```

## 配置

配置优先级从高到低依次为：命令行参数 > 环境变量 > 配置文件。
[安装模板](../../etc/cli.yaml) 中的连接字段留空，以便从 `admin.yaml` 补齐。
时区使用单独优先级：命令行 `--timezone` > 配置文件 `timezone` > 环境变量 `DBHACLI_TIMEZONE` >
主机本地时区。

显式传入 `-c` 时，读写路径固定为 `-c` 指定的路径。未传 `-c` 时，`dbha-cli` 按以下安装根顺序查找首个已存在的 `<安装根>/etc/cli.yaml`：

1. 可执行文件位于 `bin/` 时，取 `bin/` 的上一级目录。
2. 解析软链接后，若实际文件位于 `bin/`，取该 `bin/` 的上一级目录。
3. 当前工作目录（不含系统根目录 `/`）。
4. `/usr/local/dbha-v2`（仅 Linux）。

| 配置项 | 环境变量 | 参数 | 说明 |
|--------|----------|------|------|
| `admin.endpoint` | `DBHACLI_ADMIN_ENDPOINT` | `--admin-endpoint` | 任一 Admin 节点的 `web.listenAddress`，可省略 scheme |
| `admin.timeout` | `DBHACLI_ADMIN_TIMEOUT` | `--admin-timeout` | 默认 `30s` |
| `storage.endpoint` | `DBHACLI_STORAGE_ENDPOINT` | `--storage-endpoint` | 同 `COMMON_STORAGE_TCP_ENDPOINT` |
| `storage.user` | `DBHACLI_STORAGE_USER` | `--storage-user` | 建议使用只读账号 |
| `storage.password` | `DBHACLI_STORAGE_PASSWORD` | `--storage-password` | 建议通过环境变量注入 |
| `storage.timeout` | `DBHACLI_STORAGE_TIMEOUT` | `--storage-timeout` | 连接与单条查询超时，默认 `10s` |
| `timezone` | `DBHACLI_TIMEZONE` | `--timezone` | IANA 时区名，如 `Asia/Shanghai`；为空时用主机本地时区 |

- 只访问 Admin 的命令不会连接 MySQL；只访问 MySQL 的命令不要求配置 Admin。
- 配置文件权限宽于 `0600` 时，`dbha-cli` 会在 `stderr` 打印权限警告。
- **Admin Web 没有鉴权**，请只在受控网络或跳板机上使用。

全局参数：`-o, --output table|json`（默认 `table`）和 `--timezone <IANA时区名>`。错误信息输出到 `stderr`，
格式为 `errmsg: ...`，退出码为 `1`。

### 自动发现本机配置

在 Linux 上，标准输入连接终端且子命令缺少必填配置时，`dbha-cli` 会尝试自动发现配置。
Admin 必填 `admin.endpoint`，MySQL 必填 `storage.endpoint` 与 `storage.user`。
`dbha-cli` 按上述安装根顺序查找首个存在的 `<安装根>/etc/admin.yaml`，只读取，不修改。

发现可用配置后，`dbha-cli` 会在 `stderr` 打印待写入字段预览（非空密码仅显示 `storage.password: configured`）并询问是否写入：

```text
dbha-cli config is incomplete. Discovered from /usr/local/dbha-v2/etc/admin.yaml:
  admin.endpoint: http://127.0.0.1:50060
  storage.endpoint: 127.0.0.1:3306
  storage.user: root
  storage.password: configured
Write these values to /usr/local/dbha-v2/etc/cli.yaml? [yes/no]:
```

- 仅当输入 `yes` 时，`dbha-cli` 才会以 `0600` 权限将空缺字段写入自身的 `cli.yaml`（目标父目录必须已存在），随后继续执行本次子命令。
- 只补写配置文件和当前运行环境中均为空的字段；已通过环境变量或命令行参数传入的值（如 `DBHACLI_STORAGE_PASSWORD`、`--admin-timeout`）不会写入配置文件。仅当写盘后的 `storage.user` 与 `admin.yaml` 中的账号一致时，才会写入对应的数据库密码。
- `summary` 已配齐一侧时，若无法补齐另一侧或用户在提示处拒绝写入，命令不修改配置文件并继续输出已配置一侧，缺失侧标记为 `unavailable`。
- 自动发现写入的 `storage.endpoint` 直接来自 `admin.yaml`。若在宿主机运行 CLI，请确认该地址在宿主机可达；
  测试环境常见做法是显式传 `--storage-endpoint 127.0.0.1:23306`，或预先写入可达的 `cli.yaml`。
- 在非 Linux 系统上或标准输入未连接终端时，命令不会自动发现配置。请预先填写 `etc/cli.yaml`（权限设为 `0600`），或通过环境变量与命令行参数传入连接配置：

```bash
export DBHACLI_ADMIN_ENDPOINT="http://127.0.0.1:50060"
export DBHACLI_STORAGE_ENDPOINT="127.0.0.1:3306"
export DBHACLI_STORAGE_USER="dbha_ro"
export DBHACLI_STORAGE_PASSWORD="your-password"
dbha-cli summary
```

---

## 命令

### summary

```bash
dbha-cli summary --active-within 5m --switch-within 24h
dbha-cli summary --start 2026-01-02T00:00:00+08:00 --end 2026-01-03T00:00:00+08:00
```

- `HA Servers`：按角色统计全部存活实例数与 IP，不截成 10 行，也不随 `--start` 或 `--end` 变化。
- `Probe Reports`：按 `db_type_name` 统计上报实例总数（`TOTAL` 固定为当前未删除实例），以及窗口内仍在上报的活跃实例数（`ACTIVE`）。
- `Switches`：按状态统计窗口内的切换记录数。和切换队列一样排除 `notify`。
  summary 按 `start_time` 的半开区间计数。`switch-queue` 使用 `start_time >` 且 `finished_time <`。
- `--start` 和 `--end` 的写法见「时间与包含匹配」。它们按半开区间 `[start, end)`（`>= start` 且 `< end`）替代默认窗口，分别统计 `t_dbha_status.report_timestamp` 与 `t_db_switching_snapshot_log.start_time`。
- `--active-within 0` 表示不限制活跃窗口，统计全部未删除实例。
- 显式传入 `--active-within` 或 `--switch-within` 时不能同时传 `--start` 或 `--end`。两个时间都传且起点不早于终点时报错。
- 某一侧后端不可用时，对应分段显示 `unavailable`，其余分段照常输出。命令最终返回非 `0` 退出码。

### servers

```bash
dbha-cli servers --start 2026-01-02T00:00:00+08:00 --end 2026-01-03T00:00:00+08:00 --like admin
```

- 默认列出全部存活进程，不按默认 10 条截断。
- `--start` 和 `--end` 的写法见「时间与包含匹配」。它们按半开区间 `[start, end)` 过滤进程的 `start_time`。起点不早于终点时报错。
- `--like` 的字段见「时间与包含匹配」。`-o json` 会按过滤后的进程重算去重且升序的 `ips`。

### switch-queue

```bash
dbha-cli switch-queue --like demo
dbha-cli switch-queue --app 100 --ip 127.0.0.1 --port 3306 --like completed \
  --start 2026-01-02T00:00:00+08:00 --end 2026-01-03T00:00:00+08:00
```

- 不带 `--app` 时直查 `t_db_switching_snapshot_log`，排除 `notify`，按 `id` 从新到旧列出，默认 10 条快照。
- 显式 `--app` 必须是正整数。`--app 0` 会在发现后端之前报错。
- 一条快照里的实例展开成多行。列与带 `--app` 时的队列表相同。
- 带正数 `--app` 时走 Admin。`--ip` 和 `--port` 只收窄结果。
- `--start` 和 `--end` 的写法见「时间与包含匹配」。队列仍用 `start_time >` 且 `finished_time <`。两个都传且起点不早于终点时报错。
- `--like` 的字段见「时间与包含匹配」。最多 256 个字符，不含控制字符。不匹配 `switch_version`。
- `dbha-cli` 在客户端按 IP、端口或 `--like` 过滤 Admin 返回的实例。每个结果页最多扫描 20 个 Admin 页，每页 100 条快照。达到扫描上限时，即使没有匹配结果，也会返回续查游标。
- `--all` 按实例行数计算上限。若在快照中途截断，游标指向下一条未输出的匹配实例。
- 保持过滤条件不变，用 `--cursor` 输出原页的剩余实例，或用 `--all --cursor` 继续导出。CLI 按原页大小重取截断页，新的 `--limit` 从下一页生效。
- 升级前生成的普通游标不含实例位置。若续查报错，请去掉 `--cursor` 重新查询。
- Admin 不返回空快照的位置，翻页可能因此提前结束。
- 快照缺少起止时间时，Admin 和直查都会显示当前时间。
- 并发写入造成的 Admin offset 漂移不在本命令的保证范围内。
- 输出中的 `UID` 列即 `switch-log --uid` 使用的快照主键。`--sw-id` 匹配字符串 `switch_id`，不是快照主键。

### switch-log

```bash
dbha-cli switch-log
dbha-cli switch-log --ip 127.0.0.1 --port 3306 --bk-biz-id 100 --bk-cloud-id 0
dbha-cli switch-log --sw-id 00-0123456789abcdef0123456789abcdef
dbha-cli switch-log --uid 42
dbha-cli switch-log --uid 42 --ip 127.0.0.1 --port 3306
dbha-cli switch-log --cluster demo --cluster-id 9 --level error --action-scope host \
  --start 2026-01-02T00:00:00+08:00 --end 2026-01-03T00:00:00+08:00 --like timeout
```

- 不带过滤条件时，按 `id` 倒序列出 `t_db_switching_log` 最近 10 条。下面的条件可以一起用。
- `--sw-id` 是字符串，匹配 `switch_id`，对应直查表的 `SWITCH_ID`。以前的 `--sw-id 42` 表示快照主键，现在要写成 `--uid 42`。数字形式的 `--sw-id` 不再表示快照主键。
- `--uid` 是整数，对应切换队列的 `UID`，也就是 `t_db_switching_snapshot_log.id`。`0` 表示不按快照过滤，负数报错。
- `--uid` 和 `--sw-id` 不能同时使用。
- 只带 `--uid` 时，先用快照查出 `switch_id`，再列这次切换的日志。找不到快照时结果为空。
- `--uid`、`--ip`、`--port` 都有，且没有其它过滤时走 Admin。这条路径拒绝 `--cursor` 和 `--all`，也不检查 `--limit`。Admin 结果里的 `SW_ID` 就是本次 `--uid`，`UID` 是日志行 `id`。
- 再带上业务、云区域、集群、级别、作用域、时间或 `--like` 时，改为只读查 MySQL。直查接受 `--cursor` 和 `--all`。
- `--cluster` 匹配集群名。`--cluster-id` 匹配集群 ID。`0` 表示不限，负数报错。`--bk-biz-id` 同样是 `0` 不限、负数报错。
- `--level` 只能是 `info`、`warn`、`error`、`fail`、`success`。`--action-scope` 只能是 `cluster`、`host`、`db_instance`。
- `--start` 和 `--end` 的写法见「时间与包含匹配」。它们按半开区间 `[start, end)` 过滤 `created_time`。两个都传且起点不早于终点时报错。`switch-log` 与 `switch-queue` 的时间条件不是同一套。
- `--like` 的字段见「时间与包含匹配」。`%`、`_`、`!`、`\` 均按字面量处理。
- 未传 `--bk-cloud-id` 时不加 `bk_cloud_id = 0`。传入 `0` 才按 `0` 过滤。负数报错。显式传入云区域后不再走 Admin。
- 直查表包含 `ACTION_SCOPE`。集群级步骤日志的 IP 为空、端口为 `0`。不带 `--ip` 和 `--port` 的直查会包含这些行。`0` 不能用来筛出这些行。

直查结果中的 `SWITCH_ID` 对应 `t_db_switching_log.switch_id`。它和队列 `UID`、`--uid`、Admin 列 `SW_ID` 不是同一个字段。表格模式下过长的日志内容会被截断。查看完整内容请加 `-o json`。

### status

```bash
dbha-cli status --start 2026-01-02T00:00:00+08:00 --end 2026-01-03T00:00:00+08:00 --like master
dbha-cli status --ip 127.0.0.1
dbha-cli status --ip 127.0.0.1 --port 3306 --bk-cloud-id 0 --harvest-type default --raw -o json
```

- 不同时带 `--ip` 和 `--port` 时，按 `updated_at` 从新到旧列出最近记录，默认 10 条。只填其中一个时，把它当作列表过滤。
- 列表带上 `BK_CLOUD_ID`、`IP`、`PORT`。列表查询不读取 `probe`、`event`、`host`、`data`。
- 同时带 `--ip` 和 `--port` 时，精确查询按云区域和采集类型 `harvest_type` 分组，每组保留最近更新的一行。
  更新时间相同则保留 `machine_id` 较大的一行。表格和 JSON 都不显示 `machine_id`。
- 未传 `--bk-cloud-id` 时，精确查询表格首列为 `BK_CLOUD_ID`。指定云区域（包括 `0`）后，表格首列为 `HARVEST_TYPE`。JSON 始终包含 `bk_cloud_id`。
- `--start` 和 `--end` 的写法见「时间与包含匹配」。它们按半开区间 `[start, end)` 过滤 `report_timestamp`。起点不早于终点时报错。
- `--harvest-type` 只能是 `default`、`heartbeat` 或 `repldelay`，非法值会直接报错。
- `--like` 的字段见「时间与包含匹配」。列表不扫 JSON，也不按十进制秒匹配。
- `--raw` 只允许在同时有 IP 和端口时使用，此时才读取 `host` 与 `data`。精确查询不接受 `--cursor` 和 `--all`。
- 未传 `--bk-cloud-id` 时不过滤云区域。传入 `0` 才按 `0` 过滤。负数报错。

### probe-version

```bash
dbha-cli probe-version --ip 127.0.0.1 --active-within 1h --bk-cloud-id 0 --version 1.2.3 --like 1.2
dbha-cli probe-version --start 2026-01-02T00:00:00+08:00 --end 2026-01-03T00:00:00+08:00 --list --limit 10
```

- 默认按版本聚合输出探针数（去重 `machine_id`）、实例数与最后上报时间。聚合结果不截成 10 行。
- `--ip` 可选。传入后聚合和 `--list` 只保留该 IP 的上报。同一探针有多个 IP 时，实例数和 `IPS` 只统计这个 IP。
- 默认只统计 1 小时内有上报的记录，避免已下线实例残留旧版本干扰。传入 `--active-within 0` 可统计全部记录。
- `--start` 和 `--end` 的写法见「时间与包含匹配」。它们按半开区间 `[start, end)` 过滤 `report_timestamp` 并替代默认的 `1h` 窗口。显式传入 `--active-within`（含 `0`）时不能同时传 `--start` 或 `--end`。
- `--version` 保持区分大小写的精确版本过滤。`--like` 在分组之后匹配该命令的输出字段，字段见「时间与包含匹配」。默认聚合不按 `db_ip` 做子串匹配，收窄 IP 仍用 `--ip`。
- 传入 `--list` 时逐台列出探针，默认每页 10 条。结果不显示 `machine_id`。
- 未传 `--bk-cloud-id` 时不过滤云区域。传入 `0` 才按 `0` 过滤。负数报错。

### version

```bash
dbha-cli version
```

打印本工具版本，没有数据表。

---

## 时间与包含匹配

`--start` 和 `--end` 只接受下面这种写法：

`YYYY-MM-DDTHH:MM:SS[.1至9位小数](Z|±HH:MM)`

`T` 和 `Z` 必须大写。小数可以不写。时区只能是 `Z`，或带冒号的两位小时和两位分钟。下面五类都能通过校验，其它合法时刻同样可以：

- `2026-01-02T15:04:05+08:00`
- `2026-01-02T15:04:05-07:00`
- `2026-01-02T15:04:05Z`
- `2026-01-02T15:04:05.123+08:00`
- `2026-01-02T15:04:05.123456789Z`

单位数小时、小写 `t` 或 `z`、逗号小数秒和纯日期会拒绝。`+24:00` 这类文法通过但时刻无效的值，报错仍是 `invalid time, must be RFC3339`。

`--like` 不区分大小写，按字面量做包含匹配，与 `-o` 无关。空值不启用。最多 256 个字符，不能含控制字符。`--like 0` 会命中任何含数字 `0` 的字段。

- `status` 列表匹配云区域、IP、端口、采集类型、数据库类型、角色、上报时间的当前时区展示串，以及更新时间的库内文本。列表不扫 JSON，也不按十进制秒匹配。
- `status` 同时带 `--ip` 和 `--port` 时，再匹配十进制上报秒、`agent_id`、接入层、集群类型、机器类型、`probe`、`event` 和事件数。`host` 和 `data` 只在 `--raw` 时参与。
- `probe-version` 聚合匹配版本（含 `(unknown)`）、机器数、实例数，以及最后上报时间的十进制秒和当前时区展示串。计数按分组后的结果匹配，不会先按隐藏列把计数收小。
- `probe-version --list` 匹配版本、实例数、拼接后的 IP，以及最后上报时间的两种文本。不匹配 `machine_id`。
- `switch-log` 匹配存储行 JSON 的业务列，包括 `content`。表格未列出的 `bk_cloud_id`、`cluster_id`、`db_type_name` 也会命中。
- `switch-queue` 匹配表格列，以及确认时间、从库地址、确认结果、备注、机器类型、机房和云区域。不匹配 `switch_version`。时间为行上已经格式化的字符串。
- `servers` 匹配角色、ID、逗号拼接的 IP、启动时间、运行时长，以及 JSON 中的 `updated_at`。这些值沿用 Admin 返回的原文。

`updated_at` 和 `created_time` 只匹配 `YYYY-MM-DD HH:MM:SS` 和 `YYYY-MM-DDTHH:MM:SS`。带时区后缀
（例如 `+08:00`）的完整展示串不能命中这两列。命中结果取决于当前时区设置（`--timezone`、配置文件
`timezone`、`DBHACLI_TIMEZONE` 或主机本地时区）。上报时间仍按展示串匹配。`switch-queue` 和 `servers`
匹配的是行上已经格式化的字符串，完整展示串可以命中。

`status` 列表、`switch-log`（含 `content`）和单实例的 JSON 列使用 `--like` 时，多列 `OR` 不能单靠索引完成。大表下配合 `--start`、`--end` 或其它精确条件收窄范围。

---

## 分页

`status` 列表、`switch-queue`（含 `--app`）、`switch-log` 直查和 `probe-version --list` 支持分页。
`status` 单实例查询、`switch-log` 的 Admin 查询和 `probe-version` 聚合不分页，忽略 `--no-pager`。
`summary`、`servers` 和 `version` 不接受分页参数。

### 在终端中浏览

```bash
dbha-cli status --limit 20
```

一次查询返回一页数据，终端一次显示一屏。表格过宽时会折行，一条记录可能跨屏。
标准输入和标准输出都连接支持交互的终端时，只要还有下一页或一屏放不下本页内容，表格就会进入交互模式。
如果没有下一页且结果为空或能在一屏内显示完，命令直接输出并结束。

状态栏显示页码、本页总行数、当前记录范围和是否还有下一页。即使本页为空，只要还有下一页就能继续翻页。

| 按键 | 操作 |
|------|------|
| `Enter` | 向下滚动一屏。按键前已到页底才翻到下一页。到达末页底部后停留在原处 |
| `PageUp`、`PageDown` | 在当前页向上或向下滚动一屏，不发起查询 |
| `↓`、`→` | 直接进入下一页，跳过本页未显示的内容 |
| `↑`、`←` | 返回上一页 |
| `Home` | 回到本次查询的第一页顶部。带 `--cursor` 启动时，指定的游标位置就是第一页的起点 |
| `r` | 重试最近失败的翻页请求。没有失败请求时不执行操作 |
| `q`、`Ctrl+C`、`Ctrl+D` | 退出浏览。输入结束时也会退出 |

翻页失败时，原画面保持不变。按 `r` 重试，按回车仍会先滚屏。查询过程中可以退出。
最多保留连续 1000 页的起始位置。无法再向前回退时，按 `Home` 返回本次首页。

### 退出后续查

退出后，终端只保留最后成功显示的一屏表格、页码和记录范围。
`dbha-cli` 根据退出时的位置在标准输出中给出续查提示，不保存本地会话。

- 本页最后一行尚未完整显示时，从本页开头重新查询，即使当前页是末页。续查不保留滚动位置，可能重复显示部分记录。
- 已到页底且有下一页时，从下一页开始。整页可见或本页为空都算已到页底。
- 已到末页底部时，不再提示续查。向上滚动离开页底后退出，仍从当前页开头续查。

续查不会补看用方向键跳过的内容。浏览时不显示游标。游标可以解码，分享命令或输出前请先脱敏。
续查命令不包含密码。若提示无法完整生成命令，请沿用原配置和连接环境，按提示补齐参数。

回看时可能显示缓存的结果。缓存失效后重新查询或退出后续查时，数据可能已经变化。
`probe-version --list` 每次查询都会重新计算相对时间窗口。需要固定范围时，请指定 `--start` 和 `--end`。

### 单页输出与批量导出

```bash
dbha-cli status --no-pager
dbha-cli status -o json
dbha-cli status --all -o json > status.jsonl
```

脚本的标准输入和标准输出若都连接终端，请加 `--no-pager` 获取单页表格，避免等待翻页按键。
`--no-pager` 不会跳过[自动发现本机配置](#自动发现本机配置)时的写入确认，脚本应预先配齐连接参数。
使用管道或重定向标准输入或标准输出时，表格默认按单页输出。
Windows、`TERM=dumb`、窗口过小或终端不支持交互时也使用普通表格。
`-o json` 和 `--all` 均不进入交互模式。

| 参数 | 说明 |
|------|------|
| `--limit` | 每页条数，取值范围 `1`–`1000`。交互表格模式下未显式传入时按终端高度自适应（通常 `20`–`120`）；非交互场景默认 `10`。该值在命令启动时确定，窗口大小变化不会在同一次执行中重算。切换队列按快照展开后，实例行数可能超过此值 |
| `--cursor` | 上一页返回的游标；游标绑定命令名与过滤参数，更换过滤条件后会报错 |
| `--no-pager` | 关闭交互浏览，不改变 `--all` 的导出范围 |
| `--all` | 自动翻页并流式输出，单次最多输出 `100000` 行数据 |

- 普通表格还有下一页时，在 `stdout` 提示 `more results, next: --cursor <token>`。
- `--all` 达到行数上限且仍有结果时，在 `stderr` 提示续查游标。保持过滤条件不变，使用 `--all --cursor` 加上游标继续导出。
- 支持分页的命令在单页 JSON 输出中使用 `{"items": [...], "next_cursor": "...", "has_more": true}`。空页的
  `items` 是 `[]`。`--all -o json` 按 JSON Lines 格式输出，每行一条记录。
- 不分页命令的 JSON 输出保持各自结构：`status --ip --port` 和 `status --raw` 输出数组，`probe-version` 聚合输出
  数组，`summary` 输出对象。

### 游标与排序

- `status` 列表、`switch-log` 直查和 `probe-version --list` 的游标只表示下一页起点，不含 `switch-queue` 的实例位置。
- `status` 列表按 `(updated_at, machine_id, bk_cloud_id, db_ip, db_port, harvest_type)` 从新到旧做键集分页。结果不显示 `machine_id`。
- `status` 列表的排序键包含会持续刷新的 `updated_at`。在高频写入期间翻页，行可能因更新时间变化而跳到
  已翻过的位置，从而漏看。需要强一致核对时，建议先收窄固定时间窗口（`--start`/`--end`），再一次性导出。
- `switch-log` 直查，以及不带 `--app` 的 `switch-queue`，按主键 `id` 倒序键集分页。`probe-version --list` 按探针升序分页，结果不显示 `machine_id`。这些查询不使用 `OFFSET`，也不执行 `COUNT(*)`。
- 带 `--app` 的 `switch-queue` 由 Admin 接口按 `offset` 分页。翻页期间若有新切换记录写入，相邻两页可能出现重复行。

---

## 第三方依赖

`dbha-cli` 使用 `github.com/spf13/cobra` 解析子命令，通过仓库公共包连接 MySQL 与解析 YAML 配置。
配置发现使用 `github.com/mattn/go-isatty` 检测终端输入，交互分页使用 `golang.org/x/term` 管理终端。
二进制链接的全部第三方模块及其许可证全文见 `THIRD_PARTY_LICENSES`（打包产物中位于 `bin/dbha-cli.THIRD_PARTY_LICENSES`）。其中 `github.com/juju/ratelimit`（LGPLv3，附静态链接例外）经 `go-pubpkg` 引入，现有服务端组件已在使用。

依赖变更后，请在 `dbha-v2` 目录下根据 `go list -deps ./cmd/cli` 列出的非主模块清单重新生成 `THIRD_PARTY_LICENSES`。
