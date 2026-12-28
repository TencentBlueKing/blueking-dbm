# dbha-cli 使用说明

`dbha-cli` 是随 DBHA v2 服务端发布的只读巡检命令。每次调用执行一个子命令，不常驻运行。
支持[交互分页与批量导出](#6-交互分页与批量导出)的查询可以在终端中按回车浏览结果，按 `q` 退出。

相关文档：[文档索引](../README.md) · [部署与脚本](../../scripts/README.md) · [接口文档索引](../api/README.md)

## 1. 概述与命令一览

Admin 是 DBHA v2 的管理服务，探针负责采集并上报数据库实例状态。
`dbha-cli` 优先调用 Admin 的 HTTP 接口。没有对应接口或接口不支持所需过滤条件时，`dbha-cli` 直接查询 HA 存储库（MySQL，通常为 `dbha_data`）。
每条直查语句都在 `START TRANSACTION READ ONLY` 只读事务中执行。

| 命令 | 查询内容 | 数据源 |
| --- | --- | --- |
| `summary` | 各角色存活数、探针上报总数与活跃数、近期切换数 | Admin 和 MySQL |
| `servers` | 存活的 `admin`、`analysis` 和 `receiver` 进程 | `GET /api/admin/meta/ha-servers` |
| `switch-queue` | 切换快照及快照中的实例 | 不带 `--app` 时查 `t_db_switching_snapshot_log`，带 `--app` 时调用 `POST /api/admin/switchqueue/` |
| `switch-log` | 切换步骤日志 | 按快照和实例查询时可用 Admin，其他情况查 `t_db_switching_log` |
| `status` | 最近的探针上报或单实例详情 | `t_dbha_status` |
| `probe-version` | 按版本汇总或逐台列出探针 | `t_dbha_status.probe` |
| `version` | `dbha-cli` 版本 | 本地二进制文件 |

## 2. 构建与部署

在 `dbha-v2` 目录中任选一条命令构建：

```bash
make cli                       # 产物为 build/dbha-cli
CGO_ENABLED=0 go build -o dbha-cli ./cmd/cli
```

`make package-server` 将 `dbha-cli` 和 `dbha-cli.THIRD_PARTY_LICENSES` 放入服务端包的 `bin/` 目录。
[部署脚本](../../scripts/README.md#deploysh) 安装时复制包内的 `etc/cli.yaml`，并将权限设为 `0600`。缺少模板时，安装会跳过该文件。
更新时，部署脚本只替换 `dbha-cli` 和许可文件，不新增或覆盖 `etc/cli.yaml`。

以安装目录 `/usr/local/dbha-v2` 为例，安装后查询整体状态：

```bash
cd /usr/local/dbha-v2
export PATH="$PWD/bin:$PATH"
dbha-cli summary
```

后续示例假定 `dbha-cli` 已在 `PATH` 中。如果查询提示缺少连接配置，按第 3 节补齐后重试。

## 3. 配置与自动发现

连接参数按命令行参数、环境变量、配置文件的顺序取值，前者优先。
[安装模板](../../etc/cli.yaml) 中的连接字段留空，以便从 `admin.yaml` 补齐。
时区的优先级不同，从高到低依次为 `--timezone`、配置文件中的 `timezone`、`DBHACLI_TIMEZONE` 和主机本地时区。
未传 `--timezone` 时，`dbha-cli` 会在读取配置文件前检查环境变量中的时区。若出现 `invalid timezone`，请检查时区名。

显式传入 `-c` 时，`dbha-cli` 只在指定路径读写巡检配置。
未传 `-c` 时，`dbha-cli` 按以下顺序查找第一个存在的 `<安装根>/etc/cli.yaml`：

1. 若可执行文件位于 `bin/`，取 `bin/` 的上一级目录。
2. 解析软链接后，若实际文件位于 `bin/`，取实际 `bin/` 的上一级目录。
3. 取当前工作目录，但排除系统根目录 `/`。
4. 在 Linux 上，最后检查 `/usr/local/dbha-v2`。

| 配置项 | 环境变量 | 参数 | 说明 |
| --- | --- | --- | --- |
| `admin.endpoint` | `DBHACLI_ADMIN_ENDPOINT` | `--admin-endpoint` | 任一 Admin 节点的 `web.listenAddress`，可省略协议前缀 |
| `admin.timeout` | `DBHACLI_ADMIN_TIMEOUT` | `--admin-timeout` | 默认 `30s` |
| `storage.endpoint` | `DBHACLI_STORAGE_ENDPOINT` | `--storage-endpoint` | 同 `COMMON_STORAGE_TCP_ENDPOINT` |
| `storage.user` | `DBHACLI_STORAGE_USER` | `--storage-user` | 建议使用只读账号 |
| `storage.password` | `DBHACLI_STORAGE_PASSWORD` | `--storage-password` | 建议通过环境变量传入 |
| `storage.timeout` | `DBHACLI_STORAGE_TIMEOUT` | `--storage-timeout` | 连接与单条查询超时，默认 `10s` |
| `timezone` | `DBHACLI_TIMEZONE` | `--timezone` | IANA 时区名，例如 `Asia/Shanghai` |

只访问 Admin 的命令不会连接 MySQL。只访问 MySQL 的命令不要求配置 Admin。
Admin Web 没有鉴权，请只在受控网络或跳板机上使用。
配置文件权限宽于 `0600` 时，`dbha-cli` 会向标准错误（`stderr`）输出权限警告。

全局参数 `-o`（`--output`）选择输出格式，可选 `table`（默认）或 `json`。`--timezone` 指定时区。
命令失败时，`dbha-cli` 向标准错误输出 `errmsg: ...`，退出码为 `1`。

### 3.1 自动发现本机配置

在 Linux 上，标准输入连接终端且子命令缺少必填配置时，`dbha-cli` 会尝试自动发现配置。
Admin 需要 `admin.endpoint`，MySQL 需要 `storage.endpoint` 和 `storage.user`。
`dbha-cli` 按安装根查找顺序读取第一个存在的 `<安装根>/etc/admin.yaml`，不会修改该文件。

发现可用配置后，`dbha-cli` 在标准错误中预览待写入字段并询问是否写入。非空密码只显示为 `configured`。

```text
dbha-cli config is incomplete. Discovered from /usr/local/dbha-v2/etc/admin.yaml:
  admin.endpoint: http://127.0.0.1:50060
  storage.endpoint: 127.0.0.1:3306
  storage.user: root
  storage.password: configured
Write these values to /usr/local/dbha-v2/etc/cli.yaml? [yes/no]:
```

- 仅当输入 `yes` 时，`dbha-cli` 才会以 `0600` 权限补写 `cli.yaml`，随后继续执行子命令。目标父目录必须已存在。
- `dbha-cli` 只补写配置文件和当前运行环境中均为空的字段。通过环境变量或命令行传入的值不会写入文件。
- 只有写入后的 `storage.user` 与 `admin.yaml` 中的账号一致时，`dbha-cli` 才会写入对应的数据库密码。
- `summary` 已配齐一侧时，若无法补齐另一侧或用户拒绝写入，`dbha-cli` 不修改配置文件。命令仍输出已配置一侧的结果，缺失侧显示 `unavailable`。
- 自动发现的 `storage.endpoint` 来自 `admin.yaml`。如果宿主机无法访问该地址，请预先填写可达地址，或传入 `--storage-endpoint 127.0.0.1:23306`。

非 Linux 系统或标准输入未连接终端时，`dbha-cli` 不会自动发现配置。
请预先填写 `etc/cli.yaml` 并将权限设为 `0600`，或使用环境变量。以下 Bash 示例从终端读取密码：

```bash
export DBHACLI_ADMIN_ENDPOINT="http://127.0.0.1:50060"
export DBHACLI_STORAGE_ENDPOINT="127.0.0.1:3306"
export DBHACLI_STORAGE_USER="dbha_ro"
read -rs -p 'MySQL password: ' DBHACLI_STORAGE_PASSWORD && export DBHACLI_STORAGE_PASSWORD
dbha-cli summary
```

## 4. 命令说明

### 4.1 summary

```bash
dbha-cli summary --active-within 5m --switch-within 24h
dbha-cli summary --start 2026-01-02T00:00:00+08:00 --end 2026-01-03T00:00:00+08:00
```

- `HA Servers` 按角色统计全部存活实例数与 IP，不受时间窗口限制。
- `Probe Reports` 按 `db_type_name` 汇总。`TOTAL` 是当前未删除的实例总数，`ACTIVE` 是窗口内仍在上报的实例数。`--active-within 0` 将全部未删除实例计为活跃。
- `Switches` 按状态统计窗口内的切换记录数，排除 `notify`。统计依据是快照的 `start_time`，与 `switch-queue` 的起止条件不同。

`--start` 和 `--end` 替代默认窗口，分别对上报的 `report_timestamp` 和快照的 `start_time` 使用左闭右开区间。
时间格式见[5. 时间范围与包含匹配](#5-时间范围与包含匹配)。
显式传入 `--active-within` 或 `--switch-within` 时，不能同时传 `--start` 或 `--end`。

任一后端不可用时，对应分段显示 `unavailable`，其余分段照常输出。命令最终返回非零退出码。

### 4.2 servers

```bash
dbha-cli servers --start 2026-01-02T00:00:00+08:00 --end 2026-01-03T00:00:00+08:00 --like admin
```

默认列出全部存活进程。`--start` 和 `--end` 按左闭右开区间过滤进程的 `start_time`。
时间格式与 `--like` 的匹配字段见[5. 时间范围与包含匹配](#5-时间范围与包含匹配)。
使用 `-o json` 时，`dbha-cli` 根据过滤后的进程重新生成 `ips`，去重后升序排列。

### 4.3 switch-queue

```bash
dbha-cli switch-queue --like demo
dbha-cli switch-queue --app 100 --ip 127.0.0.1 --port 3306 --like completed \
  --start 2026-01-02T00:00:00+08:00 --end 2026-01-03T00:00:00+08:00
```

不带 `--app` 时，`dbha-cli` 直查 `t_db_switching_snapshot_log`，排除 `notify`，按 `id` 倒序列出快照。
带 `--app` 时，`dbha-cli` 调用 Admin 查询指定业务。业务 ID 必须为正整数，`--app 0` 会在查找后端配置前报错。
两种查询的输出列相同。一条快照可包含多个实例，每个实例占一行。

- `--start` 要求 `start_time > start`，`--end` 要求 `finished_time < end`。时间格式与 `--like` 的匹配字段见[5. 时间范围与包含匹配](#5-时间范围与包含匹配)。
- `dbha-cli` 按 IP、端口或 `--like` 过滤 Admin 返回的实例。每个结果页最多扫描 20 个 Admin 页，每页 100 条快照。达到扫描上限时，即使没有匹配结果，也会返回续查游标（标记下次查询起点的字符串）。
- `--all` 按实例行数计算上限。若在快照中途截断，游标指向下一条未输出的匹配实例。
- 保持过滤条件不变，用 `--cursor` 输出原页的剩余实例，或用 `--all --cursor` 继续导出。`dbha-cli` 按原页大小重取截断页，新的 `--limit` 从下一页生效。
- 旧版普通游标不含实例位置。若升级后续查报错，请去掉 `--cursor` 重新查询。
- Admin 不返回空快照的位置，翻页可能提前结束。若快照缺少起止时间，Admin 和直查都会显示当前时间。
- `UID` 是快照主键，可传给 `switch-log --uid`。`--sw-id` 匹配字符串 `switch_id`，不是快照主键。

### 4.4 switch-log

```bash
dbha-cli switch-log
dbha-cli switch-log --ip 127.0.0.1 --port 3306 --bk-biz-id 100 --bk-cloud-id 0
dbha-cli switch-log --sw-id 00-0123456789abcdef0123456789abcdef
dbha-cli switch-log --uid 42
dbha-cli switch-log --uid 42 --ip 127.0.0.1 --port 3306
dbha-cli switch-log --cluster demo --cluster-id 9 --level error --action-scope host \
  --start 2026-01-02T00:00:00+08:00 --end 2026-01-03T00:00:00+08:00 --like timeout
```

不带过滤条件时，`dbha-cli` 按 `id` 倒序列出 `t_db_switching_log` 中的最近日志。

- `--sw-id` 匹配字符串 `switch_id`，对应直查结果的 `SWITCH_ID`。数字也按字符串处理。旧版用 `--sw-id 42` 指定快照主键，现在请用 `--uid 42`。
- `--uid` 指定快照主键 `t_db_switching_snapshot_log.id`，即队列中的 `UID`。`0` 表示不限，负数报错。`--uid` 和 `--sw-id` 不能同时使用。
- 只带 `--uid` 时，`dbha-cli` 先查询快照对应的 `switch_id`，再列出切换日志。找不到快照时结果为空。

同时指定 `--uid`、`--ip` 和 `--port` 且没有其他过滤条件时，`dbha-cli` 调用 Admin。
此时不能使用 `--cursor` 和 `--all`，也不检查 `--limit`。
Admin 结果中的 `SW_ID` 对应 `--uid`，`UID` 是日志行的 `id`。

再加以下任一过滤条件时，`dbha-cli` 改为直查 MySQL，支持 `--cursor` 和 `--all`：

- `--cluster` 匹配集群名。`--cluster-id` 和 `--bk-biz-id` 分别指定集群和业务 ID，`0` 表示不限，负数报错。
- `--bk-cloud-id` 指定云区域。未传时不过滤，传 `0` 时只查云区域 `0`，负数报错。
- `--level` 可选 `info`、`warn`、`error`、`fail`、`success`。`--action-scope` 可选 `cluster`、`host`、`db_instance`。
- `--start` 和 `--end` 按左闭右开区间过滤 `created_time`。时间格式与 `--like` 的匹配字段见[5. 时间范围与包含匹配](#5-时间范围与包含匹配)。

直查结果包含 `ACTION_SCOPE`。集群级步骤日志的 IP 为空，端口为 `0`。
不带 `--ip` 和 `--port` 时，结果包含这些日志，不能用端口 `0` 单独筛选。
表格会截断过长的日志内容，查看完整内容请加 `-o json`。

### 4.5 status

```bash
dbha-cli status --start 2026-01-02T00:00:00+08:00 --end 2026-01-03T00:00:00+08:00 --like master
dbha-cli status --ip 127.0.0.1
dbha-cli status --ip 127.0.0.1 --port 3306 --bk-cloud-id 0 --harvest-type default --raw -o json
```

未同时指定 `--ip` 和 `--port` 时，`dbha-cli` 按 `updated_at` 倒序列出最近记录。只填其中一个时，列表按该条件过滤。
列表包含 `BK_CLOUD_ID`、`IP` 和 `PORT`，不读取 `probe`、`event`、`host` 和 `data`。

同时指定 `--ip` 和 `--port` 时，`dbha-cli` 按云区域和采集类型 `harvest_type` 分组，每组保留最近更新的一行。
更新时间相同时，保留 `machine_id` 较大的一行。表格和 JSON 都不显示 `machine_id`。

- 未传 `--bk-cloud-id` 时不过滤云区域，单实例表格首列为 `BK_CLOUD_ID`。指定云区域（包括 `0`）后，首列为 `HARVEST_TYPE`。负数报错。JSON 始终包含 `bk_cloud_id`。
- `--start` 和 `--end` 按左闭右开区间过滤上报时间 `report_timestamp`，不是排序字段 `updated_at`。时间格式与 `--like` 的匹配字段见[5. 时间范围与包含匹配](#5-时间范围与包含匹配)。
- `--harvest-type` 只接受 `default`、`heartbeat` 或 `repldelay`。
- 只有单实例查询接受 `--raw`，加上该参数才读取 `host` 和 `data`。单实例查询不接受 `--cursor` 和 `--all`。

### 4.6 probe-version

```bash
dbha-cli probe-version --ip 127.0.0.1 --active-within 1h --bk-cloud-id 0 --version 1.2.3 --like 1.2
dbha-cli probe-version --start 2026-01-02T00:00:00+08:00 --end 2026-01-03T00:00:00+08:00 --list --limit 10
```

默认按版本汇总探针数（按 `machine_id` 去重）、实例数和最后上报时间，输出全部分组。
`--list` 逐台列出探针，不显示 `machine_id`。

- `--ip` 限定两种查询的上报来源。同一探针有多个 IP 时，实例数和 `IPS` 只统计指定 IP。
- `--bk-cloud-id` 未传时不过滤云区域。传 `0` 时只查云区域 `0`，负数报错。
- 默认只统计最近 1 小时内有上报的记录。`--active-within 0` 统计全部记录。
- `--start` 和 `--end` 按左闭右开区间过滤 `report_timestamp`，替代默认窗口。显式传入 `--active-within`（含 `0`）时不能同时传 `--start` 或 `--end`。
- `--version` 精确匹配版本，区分大小写。`--like` 在分组后匹配，时间格式与匹配字段见[5. 时间范围与包含匹配](#5-时间范围与包含匹配)。

### 4.7 version

打印 `dbha-cli` 版本，不查询数据表。

```bash
dbha-cli version
```

## 5. 时间范围与包含匹配

`--start` 和 `--end` 使用带时区的 RFC3339 时间。两者同时指定时，起点必须早于终点。
左闭右开区间 `[start, end)` 包含起点，不包含终点。`switch-queue` 的边界见[切换队列](#43-switch-queue)。
按 `report_timestamp` 过滤时，查询将时间边界转换为 Unix 秒，舍去小数部分。

日期和时间之间必须用大写 `T`。秒后可加小数点和 1 至 9 位数字。
时区必须是大写 `Z` 或 `±HH:MM`，小时和分钟均为两位。以下写法均有效：

- `2026-01-02T15:04:05+08:00`
- `2026-01-02T15:04:05-07:00`
- `2026-01-02T15:04:05Z`
- `2026-01-02T15:04:05.123+08:00`
- `2026-01-02T15:04:05.123456789Z`

`dbha-cli` 不接受单位数小时、小写 `t` 或 `z`、逗号小数秒和纯日期。
若出现 `invalid time, must be RFC3339`，还要检查时区偏移是否有效，例如 `+24:00` 无效。

`--like` 按字面量查找包含指定文本的字段，不区分大小写，不受 `-o` 影响。
空值不启用匹配。文本最多 256 个字符，不能含控制字符。`%`、`_`、`!` 和 `\` 均按普通字符处理。
例如 `--like 0` 会命中任一匹配字段中含数字 `0` 的记录。

| 查询 | `--like` 匹配范围 |
| --- | --- |
| `status` 列表 | 云区域、IP、端口、采集类型、数据库类型、角色、当前时区的上报时间和库内更新时间。不匹配 JSON 或十进制上报秒数 |
| `status` 单实例 | 除列表字段外，还匹配十进制上报秒数、`agent_id`、接入层、集群类型、机器类型、`probe`、`event` 和事件数。仅在 `--raw` 下匹配 `host` 和 `data` |
| `probe-version` 汇总 | 版本（含 `(unknown)`）、机器数、实例数、最后上报时间的十进制秒数和当前时区展示文本。不匹配 `db_ip`，请用 `--ip` |
| `probe-version --list` | 云区域、探针 IP、版本、数据库类型、实例数、运行时长、被采集 DB IP 和最后上报时间的两种文本。不匹配 `machine_id` |
| `switch-log` | 日志行 JSON 中的业务列，包括 `content` 和表格未显示的 `bk_cloud_id`、`cluster_id`、`db_type_name` |
| `switch-queue` | 表格列、确认时间、从库地址、确认结果、备注、机器类型、机房和云区域。不匹配 `switch_version` |
| `servers` | 角色、ID、逗号拼接的 IP、启动时间、运行时长和 JSON 中的 `updated_at` |

`status` 的 `updated_at` 和 `switch-log` 的 `created_time` 只匹配 `YYYY-MM-DD HH:MM:SS` 或 `YYYY-MM-DDTHH:MM:SS`。
匹配结果受时区设置影响，带 `+08:00` 等时区后缀的完整文本不能命中这两列。
上报时间可按展示文本匹配。`switch-queue` 和 `servers` 按已格式化的时间文本匹配。

`status` 列表、单实例 JSON 列和 `switch-log` 日志内容的多列 `OR` 匹配不能只靠索引完成。
查询大表时，请配合 `--start`、`--end` 或其他精确条件缩小范围。

## 6. 交互分页与批量导出

`status` 列表、`switch-queue`（含 `--app`）、`switch-log` 直查和 `probe-version --list` 支持分页。
`status` 单实例查询、`switch-log` 的 Admin 查询和 `probe-version` 汇总不分页，忽略 `--no-pager`。
`summary`、`servers` 和 `version` 不接受分页参数。

### 6.1 交互浏览

```bash
dbha-cli status --limit 20
```

一次查询返回一页数据，终端一次显示一屏。表格过宽时会折行，一条记录可能跨屏。
标准输入和标准输出都连接支持交互的终端时，只要还有下一页或一屏放不下本页内容，表格就会进入交互模式。
没有下一页且结果为空或能在一屏内显示完时，命令直接输出并结束。

状态栏显示页码、本页总行数、当前记录范围和是否还有下一页。即使本页为空，只要还有下一页就能继续翻页。

| 按键 | 操作 |
| --- | --- |
| `Enter` | 向下滚动一屏。按键前已到页底才翻到下一页。到达末页底部后停留在原处 |
| `PageUp`、`PageDown` | 在当前页向上或向下滚动一屏，不发起查询 |
| `↓`、`→` | 直接进入下一页，跳过本页未显示的内容 |
| `↑`、`←` | 返回上一页 |
| `Home` | 回到本次查询的第一页顶部。带 `--cursor` 启动时，指定的游标位置就是第一页的起点 |
| `r` | 重试最近失败的翻页请求。没有失败请求时不执行操作 |
| `q`、`Ctrl+C`、`Ctrl+D` | 退出浏览。输入结束时也会退出 |

翻页失败时，原画面保持不变。按 `r` 重试，按回车仍会先滚屏。查询过程中可以退出。
`dbha-cli` 最多保留连续 1000 页的起始位置。无法再向前回退时，按 `Home` 返回本次首页。

### 6.2 退出后续查

退出后，终端只保留最后成功显示的一屏表格、页码和记录范围。
`dbha-cli` 根据退出时的位置在标准输出中给出续查提示，不保存本地会话。

- 本页最后一行尚未完整显示时，从本页开头重新查询，即使当前页是末页。续查不保留滚动位置，可能重复显示部分记录。
- 已到页底且有下一页时，从下一页开始。整页可见或本页为空都算已到页底。
- 已到末页底部时，不再提示续查。向上滚动离开页底后退出，仍从当前页开头续查。

续查不会补看用方向键跳过的内容。浏览时不显示游标。游标可以解码，分享命令或输出前请先脱敏。
续查命令不包含密码。若提示无法完整生成命令，请沿用原配置和连接环境，按提示补齐参数。

回看时可能显示缓存的结果。缓存失效后重新查询或退出后续查时，数据可能已经变化。
`probe-version --list` 每次查询都会重新计算相对时间窗口。需要固定范围时，请指定 `--start` 和 `--end`。

### 6.3 单页输出与批量导出

```bash
dbha-cli status --no-pager
dbha-cli status -o json
dbha-cli status --all -o json > status.jsonl
```

脚本的标准输入和标准输出若都连接终端，请加 `--no-pager` 获取单页表格，避免等待翻页按键。
`--no-pager` 不会跳过[自动发现本机配置](#31-自动发现本机配置)时的写入确认，脚本应预先配齐连接参数。
使用管道或重定向标准输入或标准输出时，表格默认按单页输出。
Windows、`TERM=dumb`、窗口过小或终端不支持交互时也使用普通表格。
`-o json` 和 `--all` 均不进入交互模式。

| 参数 | 说明 |
| --- | --- |
| `--limit` | 每页条数，取值范围为 `1` 至 `1000`。切换队列按快照计数，展开后的实例行数可能更多 |
| `--cursor` | 上一页返回的游标。游标绑定命令名与过滤参数，更换过滤条件后会报错 |
| `--no-pager` | 关闭交互浏览，不改变 `--all` 的导出范围 |
| `--all` | 自动翻页并流式输出，单次最多输出 `100000` 行数据 |

未指定 `--limit` 时，交互表格按终端高度减去 10 行计算每页条数，最少 20 条，最多 120 条。
非交互模式或读取终端尺寸失败时，默认每页 10 条。每页条数在命令启动时确定，调整窗口大小不会重新计算。

- 普通表格还有下一页时，标准输出会提示 `more results, next: --cursor <token>`。
- `--all` 达到行数上限且仍有结果时，标准错误会提示续查游标。保持过滤条件不变，使用 `--all --cursor` 加上游标继续导出。
- 分页查询的单页 JSON 结构为 `{"items": [...], "next_cursor": "...", "has_more": true}`。空页的 `items` 是 `[]`。
- `--all -o json` 按 JSON Lines 格式输出，每行一条记录。
- 不分页时，`status` 单实例查询（含 `--raw`）和 `probe-version` 汇总输出 JSON 数组，`summary` 输出 JSON 对象。

### 6.4 游标与排序

除 `switch-queue` 外，游标只表示下一页起点，不包含快照内的实例位置。
以下查询按排序键定位下一页，不使用 `OFFSET`，也不执行 `COUNT(*)`：

- `status` 列表按 `(updated_at, machine_id, bk_cloud_id, db_ip, db_port, harvest_type)` 倒序分页。结果不显示 `machine_id`。
- `switch-log` 直查和不带 `--app` 的 `switch-queue` 按主键 `id` 倒序分页。
- `probe-version --list` 按探针升序分页。

`status` 的排序键 `updated_at` 会随写入变化。翻页期间，记录可能移到已翻过的位置，导致漏看。
可用 `--start` 和 `--end` 缩小范围后一次性导出，但固定上报时间范围不能保证多页数据一致。

带 `--app` 的 `switch-queue` 由 Admin 按偏移量 `offset` 分页。翻页期间若有新切换记录写入，相邻两页可能出现重复行。

## 7. 第三方依赖与许可

`dbha-cli` 使用 `github.com/spf13/cobra` 解析子命令，通过仓库公共包连接 MySQL 和解析 YAML 配置。
自动发现使用 `github.com/mattn/go-isatty` 检测终端输入，交互分页使用 `golang.org/x/term` 管理终端。

二进制文件链接的第三方模块及许可证全文见 [docs/licenses/dbha-cli.THIRD_PARTY_LICENSES](../licenses/dbha-cli.THIRD_PARTY_LICENSES)。
服务端包内的对应文件为 `bin/dbha-cli.THIRD_PARTY_LICENSES`（完整服务端与 Probe 的第三方许可证见 [docs/licenses/dbha-server.THIRD_PARTY_LICENSES](../licenses/dbha-server.THIRD_PARTY_LICENSES) 和 [docs/licenses/dbha-probe.THIRD_PARTY_LICENSES](../licenses/dbha-probe.THIRD_PARTY_LICENSES)）。
`go-pubpkg` 引入的 `github.com/juju/ratelimit` 使用 LGPLv3 许可，附静态链接例外。

依赖变更后，在 `dbha-v2` 目录中运行生成脚本，同步更新 `docs/licenses/` 下的全部第三方许可证清单：

```bash
python3 scripts/gen_third_party_licenses.py
```

如需校验现有许可证文件是否与当前依赖一致，可执行 `python3 scripts/gen_third_party_licenses.py --check`。
