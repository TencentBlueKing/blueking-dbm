# DBHA v2 Scripts Usage

本文档说明 `scripts` 目录下各脚本的用途与使用方式。

## 目录说明

- `deploy.sh`: 部署与更新脚本（支持按模块安装）
- `render_configs.py`: 按模块用 `etc/dbha-v2.{server,probe}.rc` 与 `etc/templates/*.yaml` 渲染 `etc/*.yaml`
- `compare_probe_config.py`: 校验 probe YAML，并检查 health / guard / cron（仅 Linux probe 包）
- `setup.sh`: 交互式配置生成脚本（仅 server 侧使用）
- `start-server.sh`: 启动 server 侧服务（admin/receiver/analysis）
- `stop-server.sh`: 停止 server 侧服务（admin/receiver/analysis）
- `start-probe.sh`: 启动 probe 服务
- `start-probe-keepalive.sh`: 后台启动 probe keepalive 模式（ping-only）
- `stop-probe-keepalive.sh`: 停止 keepalive 模式并注销 crontab 守护
- `stop-probe.sh`: 停止 probe 服务
- `start-probe.ps1` / `stop-probe.ps1`: Windows 下启动/停止 probe 服务（PowerShell 版）
- `start-probe-keepalive.ps1` / `stop-probe-keepalive.ps1`: Windows 下启动/停止 probe keepalive 模式
- `install-libs.sh`: 安装构建依赖（abseil/protobuf/protoc 插件）
- `devenv.rc`: 本地开发环境变量示例
- `probe-sandbox-full.sh`: 本地 mock 全链路（gen-config → 采集 → 上报），见 [probe-sandbox-mock README](../tools/cmd/probe-sandbox-mock/README.md)
- `migrate-mysql-smoke.sh`: 对两个环回 MySQL（默认 `127.0.0.1:13306` / `13307`）跑 `admin migrate` 全参数冒烟；需设置 `DBHA_TEST_MYSQL_PASSWORD`，目标实例上已有 `dbha_data` 时拒绝执行，只清理自己创建的库
- `tune-linux-net-throughput.sh`: 调整本机 TCP 吞吐相关的内核参数，见下文同名章节

## compare_probe_config.py

校验本地 `probe.yaml` 是否与 Admin 下发一致，并检查 probe 的 health / guard / cron。
仅 Linux probe 包。在 **probe 安装根**（与 `start-probe.sh` 同级）执行；需要 PATH 中有
`python`、`python3` 或 `python2` 之一。

`-l` 必填。`-r` 与 `--admin-endpoints` **必须二选一**，不能同时传。脚本只读本地文件，
不覆盖 `probe.yaml`、不 `--reload`、不改 crontab。报告里密码一律显示为 `***`。

### 对照 Admin 校验（现场）

从 Admin 拉一份最新配置（内部调用 `dbha-probe gen-config` 写临时文件），再与本地比对。
gen-config 树上的 key/value 必须与本地一致；本地多出的 `admin` / `client` 等字段忽略。
Admin 模式把 gen-config 写到空的临时文件，走的是新建路径。新建路径会按本次传入的参数写出
`admin` 块，但那是脚本自己的默认值而非本机实际配置，因此脚本在比对前把 `admin` 子树剔除。
若本地启用了 `clearPorts`，临时输出未裁剪，报告里 harvester 端口可能显示为差异，属已知限制。
脚本不读取 `localMetadataFile`，也不打开旁路文件 `probe_meta_local.yaml`。
本地实例模式下，harvester 与 Admin 现网清单不同是预期差异。

```bash
cd ~/dbha-v2   # 或实际安装根
./compare_probe_config.py \
  -l etc/probe.yaml \
  --admin-endpoints 127.0.0.1:19001
```

多个 Admin 用 `;` 分隔：`--admin-endpoints 127.0.0.1:19001;127.0.0.1:19002`。

二进制不在默认 `bin/dbha-probe` 时加 `--bin`：

```bash
./compare_probe_config.py \
  -l etc/probe.yaml \
  --admin-endpoints 127.0.0.1:19001 \
  --bin /usr/local/dbha-v2/bin/dbha-probe
```

### 指定云区域和本机 IP

`GetProbeConfig` 按云区域 + IP 取元数据。默认 `--cloud-id 0`；未传 `--local-ip` 时由
`gen-config` 自动探测。多网卡或探测不准时显式传入：

```bash
./compare_probe_config.py \
  -l etc/probe.yaml \
  --admin-endpoints 127.0.0.1:19001 \
  --cloud-id 0 \
  --local-ip 127.0.0.1
```

只指定探测网卡、不写死 IP：

```bash
./compare_probe_config.py \
  -l etc/probe.yaml \
  --admin-endpoints 127.0.0.1:19001 \
  --local-ip-interface eth0
```

Admin 较慢时加大超时（默认 `30s`）：`--timeout 60s`。

### 离线比对两份 YAML

不连 Admin，对两份文件做整树比对（`-l` 为 left，`-r` 为 right）。不能再带
`--cloud-id` / `--local-ip` / `--timeout`。

```bash
./compare_probe_config.py -l etc/probe.yaml -r /tmp/probe-from-admin.yaml
```

### 把结果写入日志、关掉颜色

交互终端默认着色。重定向或管道时自动变成纯文本。也可显式关闭：

```bash
./compare_probe_config.py \
  -l etc/probe.yaml \
  --admin-endpoints 127.0.0.1:19001 \
  --no-color \
  > /tmp/probe-config-check.log
```

或：`NO_COLOR=1 ./compare_probe_config.py -l etc/probe.yaml --admin-endpoints 127.0.0.1:19001`

### 如何读报告

三段：`PROBE CONFIG CHECK` → `RUNTIME CHECKS` → `RESULT`。

Admin 模式用 `Expected`（gen-config）和 `Local`（`-l` 文件）：

- `MISSING LOCALLY`：Admin 有、本地没有（例如缺 `harvester.mysql`）
- `VALUE MISMATCH`：同一路径两边值不同
- 本地多出的 `admin` / `client` 等键不报差异

离线模式用 `Left`（`-l`）和 `Right`（`-r`），差异为 `ONLY IN LEFT` / `ONLY IN RIGHT` / `VALUE MISMATCH`。

运行态：`HEALTH` 须为 running；`GUARD` 须为 daemon-start 双进程；`CRON` 只读 `crontab -l`，
合格形态为 `./start-probe.sh --from-cron` 或 `./bin/dbha-probe ensure ... --from-cron`。

退出码：

| 码 | 含义 |
| --- | --- |
| `0` | YAML 一致，且 health / guard / cron 都过 |
| `1` | YAML 有差异，或运行态有一项未过 |
| `2` | 参数错误、文件解析失败、gen-config 拉不到 Admin、检查命令执行失败 |

`RESULT: PASSED` 对应 `0`；`FAILED` 对应 `1`；`ERROR` 对应 `2`。

参数错误、文件缺失、YAML 解析失败都写 stderr，除 `Error` 外附 `Hint`（怎么改）；参数类错误再附
两种模式的 `Usage` 与一条可直接复制的 `Example`：

```text
=== PROBE CONFIG CHECK: ERROR ==================================
    Error:    missing -l/--left, and no compare mode selected
    Hint:     -l is the local file to check, then pick exactly one compare mode
    Usage:    compare_probe_config.py -l etc/probe.yaml --admin-endpoints <host:port[;...]> [options]
              compare_probe_config.py -l etc/probe.yaml -r <other.yaml> [options]
    Example:  ./compare_probe_config.py -l etc/probe.yaml --admin-endpoints 127.0.0.1:19001
```

## render_configs.py

根据占位符模板生成运行用的配置文件（默认覆盖 `etc/*.yaml`），**按模块**渲染：

- `--module server`：仅渲染 `admin.yaml`、`analysis.yaml`、`receiver.yaml`
- `--module probe`：仅渲染 `probe.yaml`

```bash
# 在 dbha-v2 根目录执行；按模块复制并编辑 rc
# server 节点
cp etc/dbha-v2.server.rc.example etc/dbha-v2.server.rc
python3 scripts/render_configs.py --module server \
  --rc etc/dbha-v2.server.rc \
  --ip-detect-udp-connect-host 127.0.0.1

# probe 节点
cp etc/dbha-v2.probe.rc.example etc/dbha-v2.probe.rc
python3 scripts/render_configs.py --module probe \
  --rc etc/dbha-v2.probe.rc \
  --ip-detect-udp-connect-host 127.0.0.1

# 也可显式指定模板/输出目录
python3 scripts/render_configs.py --module server \
  --ip-detect-udp-connect-host 127.0.0.1 \
  --rc /path/to/dbha-v2.server.rc \
  --template-dir /path/to/etc/templates --out-dir /path/to/etc
```

- 模板语法：`{{VAR_NAME}}`；可为空字符串的字段在模板中使用 `"{{VAR_NAME}}"`，避免渲染成 YAML null。
- **`--module` 必填**：渲染脚本只读取/校验当前模块所需占位符；缺失另一模块的键不会报错。
- **公共键 `COMMON_*`**：server rc 中包含全部 `COMMON_*`；probe rc 仅包含 probe 模板使用的 `COMMON_VERSION` / `COMMON_LOG_*`。
- **无脚本内建默认值**：所有 `{{PLACEHOLDER}}` 必须在对应 rc 中赋值；可参考 `dbha-v2.server.rc.example` 与 `dbha-v2.probe.rc.example`。
  - **例外**（仅 server 模块；下列键未设置或留空时由脚本推断，均在 stderr 提示）：
    1. `ADMIN_APM_LISTEN_ADDRESS` → `http://<本机检测 IPv4>:50080`（失败则为 `http://127.0.0.1:50080`）。
    2. `RECEIVER_APM_LISTEN_ADDRESS` → `http://<本机检测 IPv4>:50081`（失败则为 `http://127.0.0.1:50081`）。
    3. `ANALYSIS_APM_LISTEN_ADDRESS` → `http://<本机检测 IPv4>:50082`（失败则为 `http://127.0.0.1:50082`）。
    4. `RECEIVER_SOURCE_PROBE_ENDPOINT` → `<本机检测 IPv4>:50052`（失败则为 `127.0.0.1:50052`）。
    5. `ADMIN_GRPC_LISTEN_ADDRESS` → `<本机检测 IPv4>:50051`；若仅为 `:<端口>` 则补全主机段。
    6. `ADMIN_WEB_LISTEN_ADDRESS` → `http://<本机检测 IPv4>:50060`（失败则为 `http://127.0.0.1:50060`）。
    7. `PROBE_INSTALL_DIR` / `ANALYSIS_DETECTOR_CHECK_PROBE_PROCESS_CMD` → 默认 `/usr/local/dbha-v2` 与 `cd /usr/local/dbha-v2 && ./bin/dbha-probe health -j`（与 `deploy.sh -t` 及 `start-probe.sh` 一致）。
  - 「本机检测 IPv4」依赖必填参数 `--ip-detect-udp-connect-host`（UDP connect 对端；与上列 (1)–(6) 同一策略）。
  - **例外**（仅 server 模块；下列键未设置或留空时静默填入与 `DefaultRetentionConfig` 相同的值，不写 stderr，rc 里已有的值保持不动）：`ANALYSIS_WORKFLOW_RETENTION_ENABLED=true`、`METADATA_RETENTION=336h`、`STATUS_RETENTION=336h`、`INTERVAL=6h`、`DRAIN_INTERVAL=5m`、`SCAN_WINDOW_ROWS=20000`、`MAX_ROWS_PER_ROUND=10000`、`BATCH_SIZE=500`、`BATCH_SLEEP=200ms`、`SCAN_TIMEOUT=10s`、`HEALTH_CHECK_TIMEOUT=10s`、`DELETE_TIMEOUT=10s`、`SLOW_DELETE_THRESHOLD=1s`、`ROUND_TIME_BUDGET=60s`、`METADATA_HEALTH_WINDOW=10m`、`STATUS_HEALTH_WINDOW=5m`、`STALL_ALERT_AFTER=24h`。键名均带前缀 `ANALYSIS_WORKFLOW_RETENTION_`。
  - **例外**（仅 server 模块；下列键未设置或留空时静默填入默认值，rc 里已有的值保持不动）：`COMMON_DBM_API_SWAP_MYSQL_ROLE_TIMEOUT=30s`、`COMMON_DBM_API_SWAP_TENDIS_CLUSTER_TIMEOUT=30s`、`COMMON_DBM_API_DOMAIN_GET_TIMEOUT=30s`、`COMMON_DBM_API_DOMAIN_DELETE_TIMEOUT=30s`、`COMMON_DBM_API_CLB_DEREGISTER_TIMEOUT=30s`、`COMMON_DBM_API_POLARIS_UNBIND_TIMEOUT=30s`。
  - **例外**（仅 server 模块；下列键未设置或留空时填入默认值，并在 stderr 提示）：`RECEIVER_SINK_MYSQL_BINLOG_MODE=server`。该默认值不改会话 binlog，沿用服务端配置，详见 [binlog 模式设计](../docs/flows/receiver-status-binlog-design.md#21-配置项模式映射与渲染默认值)。
  - **例外**（仅 server 模块；下列键未设置或留空时静默填入，不写 stderr，rc 里已有的值保持不动）。除 `MAX_MESSAGE_AGE` 和 `BATCH_SIZE` 外，这些值与改成占位符之前的模板字面量相同。`MAX_MESSAGE_AGE` 填 `1m`，与运行时把 `0s` 当成 `1m` 相同。`BATCH_SIZE` 填 `50`：
    - `RECEIVER_SOURCE_KAFKA_MAX_MESSAGE_AGE=1m`（小于 0 才关闭过期跳过）
    - `RECEIVER_SOURCE_KAFKA_BATCH_SIZE=50`
    - `RECEIVER_SOURCE_KAFKA_BATCH_MAX_BYTES=4194304`
    - `RECEIVER_SOURCE_KAFKA_BATCH_LINGER=0s`
    - `RECEIVER_SOURCE_KAFKA_CHANNEL_BUFFER_SIZE=256`
    - `RECEIVER_SOURCE_KAFKA_MAX_PROCESSING_TIME=1s`
    - `RECEIVER_SINK_MYSQL_OMIT_DATA_DB_TYPES=["mysql"]`（`[]` 表示各库类型都写入 `data`）
    - `RECEIVER_SINK_MYSQL_BATCH_CHUNK_SIZE=200`
    - `RECEIVER_SINK_MYSQL_CHUNK_MAX_BYTES=1048576`
    - `RECEIVER_SINK_MYSQL_WRITE_RETRY_TIMEOUT=30s`
    - `RECEIVER_SINK_MYSQL_INTERPOLATE_PARAMS=true`
    - `RECEIVER_SINK_MYSQL_MAX_OPEN_CONNS=0`
    - `RECEIVER_SINK_MYSQL_MAX_IDLE_CONNS=16`
    - `RECEIVER_SINK_MYSQL_CONN_MAX_LIFETIME=5m`
  - **例外**（仅 server 模块；下列键未设置或留空时静默填入，不写 stderr，rc 里已有的值保持不动）：`ADMIN_PROBE_GSE_LOCAL_SOCKET_PORT=0`、`ADMIN_PROBE_METADATA_CACHE_MAX_AGE=10m`、`ADMIN_PROBE_METADATA_TOMBSTONE_AGE=24h`、`ADMIN_PROBE_HEALTH_DISK_WRITE_DIRS=[]`。
  - **例外**（仅 probe 模块；下列键未设置或留空时静默填入，不写 stderr，rc 里已有的值保持不动）：`PROBE_REPORTER_LOCAL_SOCKET_PORT=0`、`PROBE_ADMIN_BK_CLOUD_ID=0`、`PROBE_ADMIN_SYNC_INTERVAL=0s`、`PROBE_ADMIN_ENDPOINTS` 为空列表、`PROBE_ADMIN_LOCAL_IP` 为本机检测 IPv4、`PROBE_HEALTH_DISK_WRITE_DIRS=[]`。`PROBE_ADMIN_SYNC_INTERVAL=0s` 表示不开启周期同步。
  - **例外**（仅 probe 模块）：下列调度与采集键在 rc 里不存在时静默填入，不写 stderr。rc 里已有的值保持不动。显式留空的未加引号占位符仍报错。
    - `PROBE_COLLECT_TASK_GOROUTINES=8`
    - `PROBE_COLLECT_HOST_METRIC_INTERVAL=10s`
    - `PROBE_MYSQL_HEARTBEAT_INTERVAL=3s`
    - `PROBE_MYSQL_REPL_DELAY_INTERVAL=20s`
    - `PROBE_MYSQL_TIMEOUT=10s`
    - `PROBE_MYSQL_EP_CLUSTER_ID=0`
    - `PROBE_MYSQL_EP_USER` 与 `PROBE_MYSQL_EP_PASSWORD` 为空串
    - `PROBE_REDIS_EP_CLUSTER_ID=0`
    - `PROBE_REDIS_EP_INSTANCE_ROLE`、`PROBE_REDIS_EP_USER` 与 `PROBE_REDIS_EP_PASSWORD` 为空串
    - `PROBE_MYSQL_PROXY_ADMIN_INTERVAL=20s`
    - `PROBE_MYSQL_PROXY_ADMIN_HEARTBEAT_INTERVAL=3s`
    - `PROBE_MYSQL_PROXY_ADMIN_REPL_DELAY_INTERVAL=20s`
    - `PROBE_MYSQL_PROXY_ADMIN_TIMEOUT=5s`
    - `PROBE_MYSQL_PROXY_ADMIN_EP_PROTO=tcp`
    - `PROBE_MYSQL_PROXY_ADMIN_EP_IP=127.0.0.1`
    - `PROBE_MYSQL_PROXY_ADMIN_EP_CLUSTER_ID=0`
    - `PROBE_MYSQL_PROXY_ADMIN_EP_PORTS=[]`
    - `PROBE_MYSQL_PROXY_ADMIN_EP_ADMIN_PORTS=[]`
    - proxy-admin 的块级账号与 endpoint 账号为空串
    - proxy-admin endpoint 的 cluster、machine、role、access 为空串
- **Scan 白名单接口检查（server）**：`ANALYSIS_WORKFLOW_ENABLE_WHITE_LIST_FOR_SCAN` 为 `true`（或留空，沿用 analysis 默认值 `true`）而 `COMMON_DBHAV1_API_BLACK_WHITELIST_GET_API` 为空时，脚本在 stderr 打 warning 并继续渲染；analysis 启动时 `config.Load()` 会拒绝该组合。填写接口或把开关设为 `false` 即可消除。
- **receiver 完整模板（server）**：`etc/templates/receiver.yaml` 直接包含 probe 与 Kafka 两个 source 和 MySQL sink，不再使用 receiver 分片。占位符与 rc 中 `RECEIVER_*`、`COMMON_*` 一致。`--module server` 遇到非空的 `RECEIVER_SOURCE_PROBE_SHARD_FILE`、`RECEIVER_SOURCE_KAFKA_SHARD_FILE`、`RECEIVER_SINK_MYSQL_SHARD_FILE`、非空 `*_YAML_FILE`，或模板里仍有 `{{RECEIVER_*_BLOCK}}`，直接报错退出。分片键留空或不写则通过。`--module probe` 不检查 receiver 分片键。
- **probe client（probe）**：`probe.yaml` 的 `client.*` 配置 probe 侧 gRPC keepalive 参数与单消息大小上限；未设置时回退到内置默认值。
- **probe harvester 凭据由 admin 下发（server）**：`admin` 在每次 `GetProbeConfig` 响应中都会返回 `probeMysql`、`probeRedis`、`probeProxyAdmin`（以及可选的 `probeHarvesters`）。`probe` 侧 `gen-config` 不再硬编码凭据与采集间隔，而是按实例的 `(access_layer, machine_type)` 路由到对应采集块。
  - `ADMIN_PROBE_MYSQL_*`：用于除 TendbHA `mysql-proxy` 管理端口外的 MySQL 系列实例。
  - `ADMIN_PROBE_PROXY_ADMIN_*`：用于 `access_layer=proxy` 且 `machine_type=proxy` 的 `mysql-proxy` 管理端口。
  - `ADMIN_PROBE_REDIS_*`：用于 Redis 系列实例（含 `twemproxy` 与 `predixy`）。
  - 各采集块的间隔与超时须为合法 Go duration（如 `20s`、`3s`）。留空会使 `admin` 加载配置失败；零值或低于下限的值会在加载时抬升到下限。
- **receiver MySQL sink（server）**：在 `etc/templates/receiver.yaml` 的 `service.sink` 中配置，占位符为 `RECEIVER_SINK_MYSQL_*`。其中 `RECEIVER_SINK_MYSQL_BINLOG_MODE` 可选 `statement` / `off` / `server`，缺省为 `server`。含义与上线前提见 [binlog 模式设计](../docs/flows/receiver-status-binlog-design.md)。
- **probe 完整模板（probe）**：`etc/templates/probe.yaml` 直接包含 `harvester.mysql`、`harvester.mysqlProxyAdmin` 与 `harvester.redis`，不再使用 probe 分片。
  `mysqlProxyAdmin` 的 `ports` 与 `adminPorts` 默认为空列表，默认渲染不会为该块建立采集连接。
  `PROBE_REDIS_SHARD_ENABLED` 为 `1`、`true`、`yes`、`on` 时输出 `harvester.redis`。设为 `0`、`false`、`no`、`off` 时裁掉该段，且不要求提供 `PROBE_REDIS_*` 占位符。其他值会使渲染报错退出。
  `--module probe` 遇到非空 `PROBE_MYSQL_SHARD_FILE`、`PROBE_REDIS_SHARD_FILE`、非空 `*_YAML_FILE`，或模板里仍有 `{{PROBE_*_SHARD_BLOCK}}`，直接报错退出。未加引号的标量或列表占位符赋空白值同样报错退出。分片键留空或不写则通过。
- 若已安装 PyYAML，渲染后会做语法校验；可用 `--no-validate-yaml` 跳过。

发布包：
- server 包（`$(VERSION)-server.tar.gz`）携带 `render_configs.py`、`etc/templates/`、`etc/dbha-v2.server.rc.example`。
  [巡检命令](../docs/cli/usage.md) 位于 `bin/dbha-cli`，不参与服务启停。
  工具目录包含 `toolkits/dbha-cluster` 和 `toolkits/dbha-bwmgr`。
  配置模板为 `etc/cluster.yaml`、`etc/bwmgr.yaml`、`etc/cli.yaml`。
- probe 包（`$(VERSION)-probe.tar.gz`）携带 `render_configs.py`、`compare_probe_config.py`、`etc/templates/`、`etc/dbha-v2.probe.rc.example`

## deploy.sh

### 用法

```bash
./deploy.sh -m <mode> -r <module> -s <source> -t <target> [options]
```

- `-m <mode>`: 部署模式，`install | update`
- `-r <module>`: 模块类型，`server | probe`
- `-s <source>`：源目录，须包含 `bin/` 和 `lib/guard-utils.sh`。服务端还需要 `toolkits/`。
- `-t <target>`: 目标安装目录
- `--no-restart`: `update` 模式下跳过停启服务
- `-y`: 自动确认
- `-h, --help`: 查看帮助

### 模块行为

- `server`:
  - 安装/更新 `dbha-admin`、`dbha-receiver`、`dbha-analysis`
  - 安装/更新 `admin.yaml`、`receiver.yaml`、`analysis.yaml`（仅 `install` 下发；`update` 不覆盖运行态 yaml）
  - 源包带 `etc/` 时，`install` 与 `update` 都会先检查模板和示例 rc，再同步 `etc/templates/` 与 `etc/dbha-v2.server.rc.example`。无 `etc/` 的最小源包仍然允许
  - 源包检查失败的情况：缺模板或示例 rc，`receiver.yaml` 仍含 `{{RECEIVER_*_BLOCK}}`，示例 rc 含非空 `RECEIVER_*_SHARD_FILE` 或非空 `*_YAML_FILE`，或仍带 `receiver_*.yaml` 分片
  - 目标机已有 `etc/` 时，残留的 receiver 分片文件，或 `dbha-v2.server.rc` 中含非空 `RECEIVER_*_SHARD_FILE` / `*_YAML_FILE`，都会使部署在停服前失败。报错给出完整路径。先删除分片文件或清空这些键，再重新执行
  - 源包不带 `etc/` 时，目标机上仍含 `{{RECEIVER_*_BLOCK}}` 的 `etc/templates/receiver.yaml` 同样失败
  - `install` 和 `update` 都要求源包包含 `bin/dbha-cli` 和 `bin/dbha-cli.THIRD_PARTY_LICENSES`。
    源包同时包含 `bin/dbha-server.THIRD_PARTY_LICENSES` 时一并部署，许可文件权限均为 `0644`。
  - `install` 复制源包中已有的 `etc/cluster.yaml`、`etc/bwmgr.yaml` 和 `etc/cli.yaml`。
    缺少 `etc/cli.yaml` 不影响安装。复制后该文件权限为 `0600`。
  - 安装或更新 `toolkits/dbha-cluster` 和 `toolkits/dbha-bwmgr`。
  - 安装 `setup.sh`、`start-server.sh`、`stop-server.sh`、`deploy.sh`
  - 处理 `toolkits/`（部署与 backup）
  - 依赖 `lib/guard-utils.sh`，发布包需包含 `lib/` 目录
  - `update` 不会新增或覆盖 `etc/cluster.yaml`、`etc/bwmgr.yaml` 和 `etc/cli.yaml`。
- `probe`:
  - 安装/更新 `dbha-probe`；源包包含 `bin/dbha-probe.THIRD_PARTY_LICENSES` 时一并部署，权限为 `0644`
  - 安装/更新 `probe.yaml`（仅 `install` 下发；`update` 不覆盖运行态 yaml）
  - 源包带 `etc/` 时，`install` 与 `update` 都会先检查模板和示例 rc，再同步 `etc/templates/probe.yaml` 与 `etc/dbha-v2.probe.rc.example`。无 `etc/` 的最小源包仍然允许
  - 源包检查失败的情况：缺 `probe.yaml` 或示例 rc，`probe.yaml` 仍含 `{{PROBE_*_SHARD_BLOCK}}`，示例 rc 含非空 `PROBE_*_SHARD_FILE` 或非空 `*_YAML_FILE`，或仍带 `probe_*_shard.yaml` 分片
  - 目标机已有 `etc/` 时，残留的 probe 分片文件，或 `dbha-v2.probe.rc` 中含非空 `PROBE_*_SHARD_FILE` / `*_YAML_FILE`，都会使部署在停服前失败。报错给出完整路径。先删除分片文件或清空这些键，再重新执行
  - 源包不带 `etc/` 时，目标机上仍含 `{{PROBE_*_SHARD_BLOCK}}` 的 `etc/templates/probe.yaml` 同样失败
  - 安装 `start-probe.sh`、`stop-probe.sh`、`start-probe-keepalive.sh`、`stop-probe-keepalive.sh`、`deploy.sh`、`render_configs.py`、`compare_probe_config.py`
  - 不安装 `setup.sh`，不处理 `toolkits/`
  - 依赖 `lib/guard-utils.sh` 与 `lib/probe-lifecycle-utils.sh`，发布包需包含 `lib/` 目录

### 示例

```bash
# server 侧全新安装
./deploy.sh -m install -r server -s /tmp/dbha-v2 -t /usr/local/dbha-v2

# probe 侧全新安装
./deploy.sh -m install -r probe -s /tmp/dbha-v2 -t /usr/local/dbha-v2

# server 侧更新（自动停启）
./deploy.sh -m update -r server -s /tmp/dbha-v2 -t /usr/local/dbha-v2

# probe 侧更新（不重启）
./deploy.sh -m update -r probe -s /tmp/dbha-v2 -t /usr/local/dbha-v2 --no-restart
```

## analysis detector / checkProbeProcessCmd

analysis 对漏采实例做 SSH 二次探测时，远程执行 `detector.checkProbeProcessCmd`。标准形态（与 probe 安装布局一致）：

```bash
cd /usr/local/dbha-v2 && ./bin/dbha-probe health -j
```

- `/usr/local/dbha-v2`：须与 `deploy.sh -t` 安装目录一致（`PROBE_INSTALL_DIR`）。
- `./bin/dbha-probe`：与 `start-probe.sh` 使用的二进制路径一致；若二进制直接放在安装根目录，也允许 `./dbha-probe`。
- `health -j`：输出 JSON，供 analysis 解析 probe 进程状态。

配置途径：

1. **推荐**：`dbha-v2.server.rc` 中设置 `PROBE_INSTALL_DIR` 与 `ANALYSIS_DETECTOR_CHECK_PROBE_PROCESS_CMD`，再执行 `render_configs.py --module server`。
2. **交互式**：`setup.sh` → Setup analysis，会提示 probe 安装目录并写入 `etc/analysis.yaml`。

若 probe 安装在其他路径（例如 `/home/mysql/dbha-v2`），在 server rc 中覆盖 `PROBE_INSTALL_DIR` 与 `ANALYSIS_DETECTOR_CHECK_PROBE_PROCESS_CMD` 中的路径即可。

显式覆盖 `ANALYSIS_DETECTOR_CHECK_PROBE_PROCESS_CMD` 时，`render_configs.py` 不做全量命令白名单校验；analysis 启动时 `config.Load()` 仍为最终门禁。

验证（开发/CI）：

```bash
cd dbm-services/common/dbha-v2
python3 -m unittest scripts.test_render_configs_detector
```

## setup.sh（仅 server）

`setup.sh` 是交互式配置向导，用于生成 `etc/*.yaml` 配置文件。

```bash
cd /usr/local/dbha-v2
./setup.sh
```

菜单支持：

- 一次性配置全部服务
- 分别配置 `admin` / `receiver` / `analysis` / `probe`
- 重新配置公共参数

> 建议在 server 侧执行；probe 侧通常不需要该脚本。

## start-server.sh / stop-server.sh

用于批量管理 server 侧三个服务：`admin`、`receiver`、`analysis`。
脚本会注册/注销 crontab 守护，并在执行时同时打屏和写系统日志：
`${DBHA_LOG_ROOT:-${XDG_STATE_HOME:-$HOME/.local/state}/dbha-v2/logs}/dbha-v2-admin.log`、
`${DBHA_LOG_ROOT:-${XDG_STATE_HOME:-$HOME/.local/state}/dbha-v2/logs}/dbha-v2-receiver.log`、
`${DBHA_LOG_ROOT:-${XDG_STATE_HOME:-$HOME/.local/state}/dbha-v2/logs}/dbha-v2-analysis.log`。
`start-server.sh` 与 `stop-server.sh` 都支持 `--service` 指定目标服务，并对空值或未知服务直接报错退出。
`--service` 可用逗号分隔多个服务（首尾空格会自动去掉），也可重复传入；重复的服务只执行一次。
显式指定多个服务时并行执行，任一服务失败时整体退出码非 0，其他服务仍会执行完。
显式指定多个服务并行执行时，终端输出行可能交错，单服务顺序日志可查看对应的 `dbha-v2-<service>.log`。
不传 `--service` 时按 `admin`、`receiver`、`analysis` 顺序串行处理全部三个服务，行为与之前一致。
只指定部分服务时，只增删这些服务对应的 crontab 守护，不影响其他服务。
停止服务时先移除对应 crontab 守护再终止进程，且按 `/proc/<pid>/cmdline` 白名单只向常驻服务进程发送信号。
常驻服务进程涵盖 `daemon-start`、无子命令以及 `start` 形态。
同二进制下的 `migrate`、`health`、`reload`、`version`、`stop`、`help` 等管理子命令会被跳过并记录原因，停止阶段仅剩管理子命令时仍正常返回 `0`。
若停止阶段仍有其他未知参数形态的同二进制进程存活，`stop-server.sh` 不会向这些进程发信号，但会记录错误并返回非 `0`。
`crontab` 读写默认用 `flock` 互斥；缺失 `flock` 时回退到带超时与陈旧锁回收的目录锁。

```bash
cd /usr/local/dbha-v2
./start-server.sh
./stop-server.sh

# 仅启动或停止单个服务
./start-server.sh --service admin
./stop-server.sh --service admin
./start-server.sh --from-cron --service receiver

# 启动或停止多个服务（并行）
./start-server.sh --service receiver,admin
./stop-server.sh --service "receiver, admin"
./start-server.sh --service receiver --service analysis
```

`--service` 错误示例：

```bash
# invalid
./start-server.sh --service
./start-server.sh --service --from-cron
./start-server.sh --service "admin receiver"
./stop-server.sh --service receiver,,admin
./stop-server.sh --service badsvc
```

## start-probe.sh / stop-probe.sh / start-probe-keepalive.sh / stop-probe-keepalive.sh

用于管理 probe 服务。`start-probe.sh` / `start-probe-keepalive.sh` 通过 Go 子命令 `ensure` / `ensure-keepalive` 纠偏进程形态（InstallRoot chdir + 互斥锁）；crontab 每分钟直接调用  
`cd "$SCRIPT_DIR" && ./bin/dbha-probe ensure -c etc/probe.yaml --from-cron`（keepalive 同理 `ensure-keepalive`）。Linux keepalive 状态文件仍在 XDG runtime（`${XDG_STATE_HOME:-$HOME/.local/state}/dbha-v2/runtime`），与 Windows 的 `InstallRoot/runtime` 分叉。
`--ping-http-addr` 必须是 `host:port` 或 `[host]:port` 格式，端口范围 `1-65535`；IPv6 地址须使用方括号格式。
`start-probe.sh` / `stop-probe.sh` 会注册/注销 probe crontab 守护，关键步骤写入  
`${DBHA_LOG_ROOT:-${XDG_STATE_HOME:-$HOME/.local/state}/dbha-v2/logs}/dbha-v2-probe.log`。
crontab 注销按 marker 精确过滤后回写；可用 `ps -ef | grep dbha-` 与 `crontab -l | grep DBHA_V2_` 核对。

```bash
cd /usr/local/dbha-v2
./start-probe.sh
./start-probe-keepalive.sh --ping-http-addr 127.0.0.1:18080
./stop-probe-keepalive.sh
./stop-probe.sh
```

地址参数示例：

```bash
# valid
./start-probe-keepalive.sh --ping-http-addr 127.0.0.1:18080
./start-probe-keepalive.sh --ping-http-addr localhost:5001
./start-probe-keepalive.sh --ping-http-addr [::1]:18080

# invalid
./start-probe-keepalive.sh --ping-http-addr 127.0.0.1
./start-probe-keepalive.sh --ping-http-addr 1.1.1.1:70000
./start-probe-keepalive.sh --ping-http-addr ::1:18080
```

keepalive 校验：

```bash
curl http://127.0.0.1:18080/ping
ps -ef | grep dbha-v2-keepalive
crontab -l | grep DBHA_PROBE_KEEPALIVE_GUARD
```

### 并发启停的互斥与意图栅栏（仅 probe）

四个 probe 脚本共用 `lib/probe-lifecycle-utils.sh`，用于解决并发下发 start/stop 时的两类问题：出现多组 probe 进程，或因执行顺序与下发顺序不一致而错误关停了本该运行的 probe。该库**仅随 probe 包发布**，`lib/guard-utils.sh` 与 server 侧脚本不受任何影响。

#### 锁模型

| 锁 | 路径 | 作用 |
| --- | --- | --- |
| action 锁 | `<InstallRoot>/pids/probe.action.lock` | 串行化 start/stop 脚本本身 |
| ensure 锁 | `<InstallRoot>/pids/probe.ensure.lock` | 与 Go `ensure` 共用，stop 期间阻止 crontab 把进程拉起 |
| keepalive | `${XDG_STATE_HOME:-$HOME/.local/state}/dbha-v2/runtime/probe-keepalive.{action,ensure}.lock` | 同上，keepalive 全地址共用一把 action 锁 |

要点：

- 取锁顺序恒为 action → ensure，两个方向一致，脚本之间不会互相死锁。
- start **不持有** ensure 锁，否则它自己调用的 `ensure` 会抢不到锁而跳过。
- stop 取 ensure 锁是**尽力而为**：`EnvGuardProcess=1` 时 ensure 进程本身会长期持锁，硬依赖会让 stop 永久失败。取不到只告警降级继续。
- `flock(1)` 缺失时自动回退到 `mkdir` 原子锁（带死进程回收与时间兜底）。回退实现**只能**互斥脚本之间，无法与 Go 侧的 `flock(2)` 互斥，日志会给出 WARN。
- 调用二进制时显式关闭锁 fd（`8>&- 9>&-`），避免守护进程继承 fd 而永久占锁。

#### 意图栅栏与 `--intent-ts`

`pids/probe.intent`（keepalive 为 runtime 目录下的 `probe-keepalive.intent`）记录**最近一次成功操作的发起时间**。脚本发现存在更晚的意图时按结果判断：

- 本次目标已经达成 → 静默成功，退出 0；
- 目标未达成、但更晚的意图是同方向 → 继续把活干完；
- **start** 被反向操作取代 → 不执行，校验最新意图状态，成立退出 0、超时退出 1；
- **stop** 被反向操作取代 → 不执行，退出 1 拦截（挡住后续销毁性步骤）。

被反向操作取代时**不会改动 crontab**，否则会与最晚意图矛盾。取锁之后、栅栏之前会清理本安装的 deleted-exe 孤儿进程（见下方进程选择口径），该清理不受栅栏约束。

时间基准默认取脚本启动时间，只能近似"谁更晚被下发"。要精确表达下发顺序，请由调用方注入发起时刻（纳秒）：

```bash
ts="$(date +%s%N)"
# ...中间可能排队、重试...
./stop-probe.sh --intent-ts "$ts"          # 或 DBHA_INTENT_TS=$ts ./stop-probe.sh
./start-probe-keepalive.sh --ping-http-addr 127.0.0.1:18080 --intent-ts "$ts"
```

keepalive 的栅栏带地址维度：不同 `--ping-http-addr` 之间互不干扰，只有同地址才判定冲突。

Linux 上 keepalive 会把 `/proc/self/comm` 写成 `dbha-keepalive` 并带换行，`pgrep -x dbha-keepalive` 匹配不到。脚本用扫 `/proc/<pid>/comm` 的方式找进程，不要改回 `pgrep -x`。

#### 退出码

| 码 | 含义 | 处理建议 |
| --- | --- | --- |
| 0 | 调用方可安全继续。本次目标已达成；或 start 被更晚反向意图取代且系统状态已校验与最新意图一致 | 无需处理 |
| 1 | 操作失败或未生效，调用方必须停下。含等锁超时、`ensure` 失败、存活校验失败、进程残留、**stop 被更晚 start 取代**、start 被取代但最新意图状态在等待窗口内未成立 | 需要排查，退出前会打印进程与意图快照 |

不变量：

- **`stop-probe.sh` 退 0 ⇒ 没有存活的 probe 进程（含 deleted-exe 孤儿）且没有 cron guard 行。** 升级/清理这类先 stop 再 `rm -rf` 的流程可以直接依赖。关掉 `DBHA_REAP_DELETED_EXE` 后此不变量不再覆盖孤儿。
- **`start-probe.sh` 退 0 不再蕴含 guard 在跑**：被更晚的 stop 取代且校验通过时也退 0；`--from-cron` 本来就如此。

DBM 作业以 `set -e` 执行脚本。识别被取代仍看日志中的 `operation superseded by later action`。

#### 时间预算与逃生开关

| 变量 | 默认值(秒) | 含义 |
| --- | --- | --- |
| `DBHA_LOCK_WAIT` | 120 | action 锁等待上限 |
| `DBHA_ENSURE_LOCK_WAIT` | 30 | ensure 锁等待上限（stop） |
| `DBHA_START_VERIFY_WAIT` | 10 | start 后校验 guard 存活的上限，设 0 跳过校验 |
| `DBHA_SUPERSEDE_VERIFY_WAIT` | 5 | start 被反向取代后校验最新意图状态的上限，设 0 只做即时校验。调大需同步调大 `DBHA_LOCK_WAIT`，否则 `probe_apply_defaults` 会告警 |
| `DBHA_CMD_TIMEOUT_ENSURE` | 60 | `ensure` 调用超时 |
| `DBHA_CMD_TIMEOUT_STOP` | 45 | `stop` 子命令超时 |
| `DBHA_INTENT_FENCE` | 1 | 设 0 关闭栅栏，退化为纯互斥锁 |
| `DBHA_LOCK_FORCE_MKDIR` | 0 | 设 1 强制走 mkdir 回退，仅用于排查 |
| `DBHA_REAP_DELETED_EXE` | 1 | 设 0 只识别并告警 deleted-exe 孤儿、不发信号也不计入 stop 目标状态 |

单次 stop 最坏耗时约 235 秒（等锁 120 + 持锁后 115），远低于作业平台 3600 秒超时。所有等待都同时受"次数上限 + deadline"双重约束，时钟回跳也不会造成死循环或忙等。

DBM 下发的是裸命令、没有环境变量，此时可用可选参数文件 `<InstallRoot>/etc/probe-lifecycle.conf`：

```ini
# 仅识别下列白名单键，值必须是数字或 0/1；文件被逐行解析而非 source，
# 因此写入 $(...) 之类内容不会被执行。环境变量优先级高于本文件。
DBHA_LOCK_WAIT=200
DBHA_ENSURE_LOCK_WAIT=30
DBHA_INTENT_FENCE=1
```

#### 进程选择口径（stop 不会误杀管理态进程）

shell 侧对 worker 采用**白名单**判据：除 `argv[0]` 外只允许 `-c/--config` 及其值，出现任何其它 token 一律归类为 `unknown` 并跳过。因此 `health` / `gen-config` / `reload` / `version` 等管理子命令**不会**被 stop 选中——DBM 恰好会在 start 之前执行 `gen-config`，它持有 `probe.yaml.lock`，被杀会损坏配置。

这与另外两处实现**故意不一致**，请勿"统一"：

| 实现 | 判据 | 结果 |
| --- | --- | --- |
| Go `ClassifyProbeCmdline` | 非 ensure 即 worker（兜底） | `health` 被视为 worker |
| `compare_probe_config.py` | 排除式，与 Go 一致 | 仅用于巡检，不发信号 |
| shell（本库） | 白名单，最严格 | 唯一真正发送 TERM/KILL 的一侧 |

发信号时会带上收集阶段记录的 `starttime`，pid 在此期间被回收则拒绝发信号。全程只对单个正 pid 发信号，不用进程组、`pkill` 或 `killall`。

**deleted-exe 孤儿**（安装目录被 `rm -rf` 后仍在跑、`/proc/<pid>/exe` 指向已删 inode 的进程）由脚本单独识别，判据按顺序全部满足才可清理：

1. `kill -0` 成功（跨用户进程因 EPERM 视为不可见，不碰）；
2. `expected_exe` 非空，否则枚举直接返回空；
3. `/proc/<pid>/comm` 以 `dbha-` 开头，且满足 name 约束（probe 要求 `dbha-probe`）；
4. 裸 `readlink /proc/<pid>/exe`（不加 `-f`）以 ` (deleted)` 结尾；
5. `[ ! -e "$raw" ]`——带 ` (deleted)` 后缀的记录路径在文件系统上不存在。内核只是把标记追加在字符串上；字面名为 `dbha-probe (deleted)` 的活二进制会在该路径上真实存在，因而被拒绝。不要用 `[ ! -e /proc/<pid>/exe ]`：该魔法链接仍指向进程持有的 inode，对真孤儿也会成功。
6. 去掉 ` (deleted)` 后缀后**恰好等于**本安装的 `expected_exe`，别的安装根一律不碰；
7. cmdline 归类为 `guard` / `worker` / `keepalive`，管理态子命令豁免；
8. keepalive 还要匹配 `--ping-http-addr`。

孤儿的 TERM/KILL 走专属路径（不能复用 `safe_kill_after_term`，后者要求 exe 仍存在）。清理发生在取锁之后、栅栏之前。

#### 统一入口与已知限制

- **统一入口**：生命周期启停只能走 `start-probe.sh` / `stop-probe.sh`（及对应 keepalive 脚本）。直接执行 `dbha-probe restart` / `daemon-start` / `start` 不经过脚本锁与意图栅栏，可能破坏「最多一组 guard」与「后发起者胜」。
- **keepalive 状态目录是每用户粒度**：`${XDG_STATE_HOME:-$HOME/.local/state}/dbha-v2/runtime` 不含安装路径，同一用户下多套安装会共享 keepalive 的 pid / 锁 / intent。这是既有设计，本方案沿用。
- **Go 侧 `ensure` 分类过宽（已知问题，本次不修）**：`ClassifyProbeCmdline` 把除 `ensure` / `ensure-keepalive` 以外的形态一律当作 worker。因此无 guard 时若恰有 `gen-config` / `health` 在跑，Go `ensure` 可能把它当「无 guard 的 worker」强杀。shell 侧白名单已规避自己的误杀，但拦不住 Go `ensure`；后续需单独修 Go。
- **部署/安装不调 stop 就 `rm -rf`**：`deploy_probe_sub_flow` / `probe_install_sub_flow` 会直接删安装目录。孤儿要等下一次 start/stop 才会被脚本清理。Go `ListProbeProcs` 用 `p.Exe()` 拿到带 `(deleted)` 的字符串，路径比较必然不等，所以 Go 既不会误杀孤儿也清不掉孤儿；crontab 直接调 `ensure` 的路径不会自愈。
- **跨用户孤儿与改名孤儿不覆盖**：`kill -0` / 读 exe 对他人进程失败则跳过（宁可不清也不误伤）；可执行文件被改名/移走而非删除时 `/proc/<pid>/exe` 没有 `(deleted)` 后缀，不处理。
- **keepalive cron marker 不带地址**：`DBHA_PROBE_KEEPALIVE_GUARD` 全局一份，`remove_cron_guard` 按 marker 全删，多地址 keepalive 的地址级判定本就不准，本次不修。
- **脚本侧「只碰自己进程」成立，Go 委托侧未成立**：`ensure` / `ensure-keepalive` 内部（`ensure.go` 的 `stopProbeWorkers` / `stopKeepaliveProcs`）的强杀只检查 pid 是否存在，与采集名单之间隔着 `time.Sleep(time.Second)`，pid 回收时可能误杀同用户（`mysql`）的无关进程。其中 `ensure-keepalive` 的触发条件是「非 cron 且已有 keepalive 在跑」，即重复执行 `start-probe-keepalive.sh` 的常规路径。脚本侧的八条判据只约束脚本自己发出的信号。`stop-probe.sh` 委托的 Go `stop` 每轮重跑名字级校验，风险可忽略。后续修复方向：KILL 前重新 `ListProbeProcs` 并比对 `CreateTime`。

#### 排障

```bash
# 谁占着锁
fuser -v pids/probe.action.lock 2>/dev/null || lsof pids/probe.action.lock
# ensure 锁被谁打开（stop 降级时也会在日志里打印类似线索）
ls -l /proc/*/fd 2>/dev/null | grep probe.ensure.lock

# 最近一次意图（纳秒时间戳 / 动作 / 地址）
cat pids/probe.intent

# 非阻塞探测 action 锁是否空闲（立即返回）
flock -n pids/probe.action.lock true && echo free || echo held

# 进程形态与 crontab 是否自洽
ps -ef | grep dbha-probe
crontab -l | grep -E 'DBHA_V2_PROBE_GUARD|DBHA_PROBE_KEEPALIVE_GUARD'

# 卡在等锁时可临时缩短等待，确认是竞争还是死锁
DBHA_LOCK_WAIT=5 ./stop-probe.sh
```

回归测试：

```bash
make test-scripts                             # 在 dbha-v2 目录：锁单测 + 并发启停（需 Go）
scripts/tests/test-guard-lock.sh              # 锁/分类/栅栏/cron 收敛单测
scripts/tests/test-probe-start-stop-race.sh   # 并发启停端到端（需 go 构建桩二进制）
scripts/tests/test-server-start-stop-target-services.sh  # server 指定服务启停与进程隔离（需 go 构建桩二进制）
```

## Windows: start-probe.ps1 / stop-probe.ps1 / start-probe-keepalive.ps1 / stop-probe-keepalive.ps1

Windows 平台使用 PowerShell 脚本管理 probe，与 Linux 的 `*.sh` 一一对应，CLI 语义一致（`daemon-start` / `stop` / keepalive）。二进制为 `bin\dbha-probe.exe`（由 `make probe-windows` 构建、`make package-probe-windows` 打包为 `*-probe-windows.zip`）。

停止模型与 Linux 不同：Linux 用 POSIX 信号（SIGTERM/SIGKILL/SIGHUP），Windows 用**命名事件**（**`Global\`** 命名空间）。Session 0 的 SYSTEM 常驻进程创建事件后，交互会话里的 `stop` / `stop-probe.ps1` 才能 `OpenEvent`（`Local\` 是按会话隔离的，跨会话会失效）。`CreateEvent` 写入 DACL：SYSTEM/Administrators 全权限，Authenticated Users 至少 `EVENT_MODIFY_STATE|SYNCHRONIZE`。创建 `Global\` 对象通常需要 **SeCreateGlobalPrivilege**（Administrators/SYSTEM 具备），因此 Windows 常驻必须以**管理员**注册并由 SYSTEM 拉起；**禁止**非特权交互 `daemon-start` 静默回退 `Local\`。

`stop-probe.ps1` 两段式停止——先 `dbha-probe.exe stop`（置位 Global 停止事件优雅退出），若仍存活再 `Stop-Process` 强杀；强杀前校验可执行路径与 StartTime（对齐 Linux）。升级场景：旧进程仍听 `Local\`，新二进制的优雅停对其无效，**必须依赖 Stage2 强杀**；脚本与二进制需同包升级。

keepalive 不持有由 Go 管理的 pid 文件（脚本/`ensure-keepalive` 写 `runtime\probe-keepalive.pid` / `.addr`），停止事件名按 `--ping-http-addr` 派生：`Global\dbha-probe-<sha1(addr) 前16位十六进制>-stop`（与 `pkg/process/eventname.go` 一致）。

周期保活下沉到 Go：`ensure` / `ensure-keepalive`（`chdir` 到 InstallRoot=`exe/..`，取 `pids/*.ensure.lock` 互斥，抢锁失败退出 0）。管理员执行 `start-probe.ps1`：**先 stop 遗留用户态进程** → 写入 `runtime\run-ensure-probe.cmd`（`cd` 到 InstallRoot 后调用 `ensure … --from-cron`；因 `schtasks /TR` 不能直接含 `&&`）→ `schtasks /Create /RU SYSTEM /F` → **`schtasks /Run`** 冷启动（不再在当前用户会话 `daemon-start`，避免双实例）。非管理员注册失败即报错，**不**降级为当前用户任务。对应 `stop-*.ps1` 以 `schtasks /Delete /F` 注销任务。

**升级顺序**：部署新包（含 `lib\probe-event-utils.ps1`）→ 管理员 `.\stop-probe.ps1`（及 keepalive）→ 确认无本路径残留 → `.\start-probe.ps1` → 验证 health，以及交互会话对新进程为优雅停（Global）。

```powershell
# 以管理员在安装目录执行
Set-Location C:\dbha-v2
powershell -ExecutionPolicy Bypass -File .\start-probe.ps1
powershell -ExecutionPolicy Bypass -File .\start-probe-keepalive.ps1 -PingHttpAddr 127.0.0.1:18080
powershell -ExecutionPolicy Bypass -File .\stop-probe-keepalive.ps1
powershell -ExecutionPolicy Bypass -File .\stop-probe.ps1
```

配置生成：`render_configs.py` 为跨平台（`fcntl` 条件导入，Windows 下跳过网卡 ioctl 回退，仅用 UDP 主路径探测 IP），Windows 上同样用 `--module probe` 渲染 `etc\probe.yaml`。若探针需经 GSE 上报，在 `dbha-v2.probe.rc` 设置 `PROBE_REPORTER_LOCAL_SOCKET_PORT`（Windows 本地 TCP 端口）；缺省 `0` 表示未设置，Linux 回退到 domain socket，行为不变。

```powershell
Copy-Item etc\dbha-v2.probe.rc.example etc\dbha-v2.probe.rc
python scripts\render_configs.py --module probe --rc etc\dbha-v2.probe.rc --ip-detect-udp-connect-host 127.0.0.1
```

> 提示：`gen-config` 在 Windows 上找不到默认网卡（`eth1`）时，会回退到物理网卡 IPv4 扫描；若仍失败则对 `--admin-endpoints` 首地址做 UDP 路由探测（无硬编码公网 IP）。

## install-libs.sh

用于安装构建依赖，包含：

- abseil（静态/动态）
- protobuf（静态/动态）
- `protoc-gen-go`、`protoc-gen-go-grpc`

```bash
cd scripts
bash ./install-libs.sh
```

说明：

- 脚本会下载并编译第三方库，耗时较长
- 需要具备写入 `/usr/local` 的权限（通常需要 root）

## devenv.rc

用于本地开发时快速注入环境变量。

```bash
source ./devenv.rc
```

可根据你的本地环境修改其中的 etcd 地址、用户名和密码。

## tune-linux-net-throughput.sh

本脚本调整 Linux 内核里和 TCP 吞吐相关的 sysctl。它只改本机内核，不改 dbha 进程配置。

`--dry-run` 只打印当前值和目标值，不需要 root。默认执行需要 root。脚本先改当前内核，再写入配置文件，并只加载该文件。`--apply-only` 需要 root，只改当前运行态内核，不写配置文件，机器重启后恢复原值。

```bash
./tune-linux-net-throughput.sh --dry-run
sudo ./tune-linux-net-throughput.sh
sudo ./tune-linux-net-throughput.sh --apply-only
```

默认写入 `/etc/sysctl.d/99-net-throughput.conf`。可用 `PERSIST_FILE` 换成同目录下的其他 `.conf`。路径必须是绝对路径，文件名只能包含字母、数字、点、下划线和连字符，并且不能包含 `..`。

数值类环境变量只能是非负整数。单值参数写一段。`TCP_RMEM`、`TCP_WMEM`、`TCP_MEM` 写三段。`IP_LOCAL_PORT_RANGE` 写两段，起始端口不能小于 1024，默认是 `10000 65535`。

| 变量 | 默认值 |
| --- | --- |
| `RMEM_MAX` | `16777216` |
| `WMEM_MAX` | `16777216` |
| `RMEM_DEFAULT` | `262144` |
| `WMEM_DEFAULT` | `262144` |
| `OPTMEM_MAX` | `20480` |
| `TCP_RMEM` | `4096 262144 16777216` |
| `TCP_WMEM` | `4096 262144 16777216` |
| `TCP_MEM` | `945000 1415000 2120000` |
| `NETDEV_MAX_BACKLOG` | `250000` |
| `SOMAXCONN` | `65535` |
| `TCP_MAX_SYN_BACKLOG` | `65535` |
| `NETDEV_BUDGET` | `600` |
| `NETDEV_BUDGET_USECS` | `8000` |
| `IP_LOCAL_PORT_RANGE` | `10000 65535` |
| `TCP_TW_REUSE` | `1` |
| `TCP_FIN_TIMEOUT` | `15` |
| `TCP_MAX_TW_BUCKETS` | `2000000` |
| `TCP_SLOW_START_AFTER_IDLE` | `0` |
| `TCP_MTU_PROBING` | `1` |
| `GC_THRESH1` | `4096` |
| `GC_THRESH2` | `8192` |
| `GC_THRESH3` | `16384` |

内核已经提供 `bbr` 时，脚本把 `net.core.default_qdisc` 设为 `fq`，并把 `net.ipv4.tcp_congestion_control` 设为 `bbr`。正式执行时如果还没有 `bbr`，脚本会尝试加载 `tcp_bbr`。加载失败则保持原来的拥塞控制。

回滚使用第一次改写前留下的备份。目标文件已经存在且内容将要变化时，脚本把原文件复制为同名 `.bak`。这份 `.bak` 之后不会被覆盖。内容与将要写入的结果一致时，脚本不改文件，也不改 `.bak`。

```bash
sudo cp /etc/sysctl.d/99-net-throughput.conf.bak \
  /etc/sysctl.d/99-net-throughput.conf
sudo sysctl -p /etc/sysctl.d/99-net-throughput.conf
```

要重新记录基线，先手工删除对应的 `.bak`，再执行脚本。

## 推荐流程

### server 节点

```bash
./deploy.sh -m install -r server -s <source> -t <target>
cd <target> && ./setup.sh
cd <target> && ./start-server.sh
```

### probe 节点

```bash
./deploy.sh -m install -r probe -s <source> -t <target>
# 按需编辑 <target>/etc/probe.yaml
cd <target> && ./start-probe.sh
```
