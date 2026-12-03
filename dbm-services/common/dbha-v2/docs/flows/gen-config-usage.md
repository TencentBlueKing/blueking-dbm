# gen-config 用法

`dbha-probe gen-config` 用于生成探针配置文件 `probe.yaml`。本文说明该命令的两种工作方式、常见用法、取值规则和报错处理。

相关文档：[gen-config 设计](gen-config-design.md) · [配置下发](config-sync.md) · [文档索引](../README.md)

## 1. 概述与术语

`gen-config` 分 Admin 模式和本地模式，区别在于实例清单和采集账号的来源不同。

- **Admin 模式**：默认方式，实例清单和采集账号都从 Admin 拉取。
- **本地模式**：把命令行指定的本地配置保存到旁路文件。旁路文件中有实例组时，实例清单和采集账号只取本地值，开启周期同步后也按旁路文件采集；旁路文件中没有实例组时（例如只传了 `--gse-*`），在线拉取仍使用 Admin 返回的实例清单，离线生成则报错。

本文用到的术语：

| 术语 | 含义 |
| --- | --- |
| 实例组 | 一组同类实例的描述，包含集群类型、机器类型、IP、端口和账号密码。每个 `--instance` 定义一个实例组；单组参数合起来也定义一个实例组 |
| 单组参数 | 只描述单个实例组的参数，共 8 个：`--cluster-type`、`--machine-type`、`--port`、`--admin-port`、`--instance-role`、`--spider-role`、`--access-layer`、`--cluster-id` |
| 实例组字段参数 | `--biz-id`、`--ip`、`--user`、`--passwd`、`--status`、`--admin-user`、`--admin-passwd`。必须配合 `--instance` 或单组参数使用，配合单组参数时设置该组对应项，配合 `--instance` 时作为各组默认值 |
| 旁路文件 | 本地模式保存本地配置与实例组的文件，默认名为 `probe_meta_local.yaml`，默认与 `probe.yaml` 同目录 |
| endpoint | `probe.yaml` 中 `harvester` 各采集块下的一条采集目标 |
| 块级账号 | `harvester.mysql`、`harvester.mysqlProxyAdmin`、`harvester.redis` 等采集块顶层的 `user` 和 `password` |

本文样例遵循以下约定：

- Admin 地址为 `127.0.0.1:19001`，实例 IP 为 `127.0.0.1`。
- Admin 返回的端口、账号和块名仅作示意，以现场 Admin 下发为准。
- 密码 `example-pass`、`example-admin` 是示例值，使用时替换为实际密码。
- 为了简洁，4.3 节起的示例用 `--passwd` 明文传密码。生产环境请按 4.4 节通过环境变量传入。
- 输出路径统一写成 `/tmp/probe.yaml`。
- 二进制上级目录中存在 `bin/` 子目录时（标准部署位于 `<安装根>/bin/dbha-probe`），命令启动后会先切换到该上级目录。相对路径的 `-o`、`--local-metadata-file`，以及不传 `-o` 时读取的 `./probe.yaml`，都以切换后的工作目录为准。

## 2. 快速开始

从 Admin 生成配置：

```bash
dbha-probe gen-config \
  --admin-endpoints 127.0.0.1:19001 \
  --local-ip 127.0.0.1 \
  --cloud-id 0 \
  -o /tmp/probe.yaml
```

在本地指定一个 MySQL 实例，不依赖 Admin 的实例清单。先读入密码，再执行命令：

```bash
read -rs DBHA_PROBE_PASSWD && export DBHA_PROBE_PASSWD
dbha-probe gen-config \
  --cluster-type tendbha \
  --machine-type backend \
  --ip 127.0.0.1 \
  --port 3306 \
  --user dba \
  --local-ip 127.0.0.1 \
  --gse-endpoint 127.0.0.1:58625 \
  --gse-data-id 9 \
  -o /tmp/probe.yaml
```

清除本地指定的实例，恢复跟随 Admin：

```bash
dbha-probe gen-config \
  --clear-local-metadata \
  --admin-endpoints 127.0.0.1:19001 \
  --local-ip 127.0.0.1 \
  --cloud-id 0 \
  -o /tmp/probe.yaml
```

写入文件成功时，stdout 输出 `Config written to <文件路径>`。

## 3. 进入本地模式的条件

命令行满足下表任意一种情况，就按本地模式执行；都不满足时按 Admin 模式执行。

| 情况 | 例子 |
| --- | --- |
| 传入了 `--instance`，或传入了 `--cluster-type`、`--machine-type`、`--port` 中的任意一个（传空串也算） | `--cluster-type tendbha --machine-type backend --port 3306 ...` |
| 传入了 `--gse-endpoint`、`--gse-data-id`、`--gse-conn-timeout`、`--gse-local-socket-port`、`--harvest-interval`、`--harvest-timeout`、`--health-disk-write-dirs` 中的任意一个 | `--gse-endpoint 127.0.0.1:58625 --gse-data-id 9` |
| 目标 `probe.yaml` 中已有非空的 `localMetadataFile`，且本次未传 `--clear-local-metadata` | 再次执行 `gen-config -o /tmp/probe.yaml`，不传定义实例组的参数 |

满足第三种情况时，如果 `localMetadataFile` 指向的旁路文件不存在，而本次命令又没有定义实例组，命令报错 `local metadata file missing, file: %s`。

满足第二种情况但旁路文件中没有实例组时，非空的 `--gse-*` 和 `--health-disk-write-dirs` 会覆盖 Admin 下发的对应配置；非空的 `--harvest-interval` 和 `--harvest-timeout` 会写入旁路文件，但只在存在本地实例组时才写入 `probe.yaml`。Admin 返回本机无数据而保留已有实例时例外，两者同样写入 `probe.yaml`（见 7.2 节）。

Admin 模式每次都必须传 `--admin-endpoints`，不会沿用已有文件中的地址。本地模式下 `--admin-endpoints` 按以下三种情况处理：

- **传入有效地址**：先请求 Admin，再把本地配置覆盖到返回结果上；请求失败时自动回退到离线生成（见 7.1 节），返回本机无数据时按 7.2 节处理。Admin 不可达时，要等 `--timeout`（默认 30s）超时后才回退。传入的地址始终写入 `admin.endpoints`。「先请求 Admin」只是数据源顺序，不会让 Admin 下发的值覆盖本地实例组和密码（见 5.2 节）。
- **传入非空但无有效地址**（如 `'; ;;'`）：在参数校验阶段直接报错 `admin-endpoints has no valid address`，不发起网络请求，也不读写文件。
- **未传**：沿用已有文件中的 `admin.endpoints`，按上面"传入有效地址"的方式处理。已有文件中没有地址时，直接离线生成。
- **传空串**（`--admin-endpoints ''`）：直接离线生成，并清空文件中的 `admin.endpoints`（见 4.9 节）。

不满足上表任一情况时，传入 `--local-metadata-file` 不会触发本地模式，该参数会被忽略。命令仍按 Admin 模式执行，生成的 `probe.yaml` 中不写 `localMetadataFile`。

`gen-config` 的完整执行流程如下：

![gen-config 执行流程](../assets/diagrams/flow-gen-config.svg)

> 图例：本图只使用中性色，颜色没有成功、失败或告警的含义。中间一列是写文件的主路径，两侧是提前退出、只打印和清除分支。右侧虚线框是取得配置数据的子流程，离线生成见 7.1 节。

## 4. 常见场景

### 4.1 Admin 模式

**生成配置。** 命令见第 2 节。假设 Admin 返回本机的 MySQL、mysql-proxy 和 Redis 实例，生成的 `probe.yaml` 包含以下内容：

- `harvester.mysql`：`tendbha` 的 `backend` 端口 `13306`，以及 `proxy` 端口 `10000`。
- `harvester.mysqlProxyAdmin`：管理端口 `15306`。
- `harvester.redis`：`TwemproxyRedisInstance` 端口 `16379`。
- `health.diskWriteDirs` 含 `/tmp`，文件中没有 `localMetadataFile`。

不传 `-o` 时，命令读取工作目录下的 `probe.yaml`（工作目录规则见第 1 节），将渲染结果打印到 stdout，不写入磁盘。工作目录下的 `probe.yaml` 若含有 `localMetadataFile`，命令按本地模式渲染（见第 3 节）。

**排除端口。** 加 `--clear-port` 可以把指定端口从采集范围中去掉：

```bash
dbha-probe gen-config \
  --admin-endpoints 127.0.0.1:19001 \
  --local-ip 127.0.0.1 \
  --cloud-id 0 \
  --clear-port 13306 \
  -o /tmp/probe.yaml
```

生成的文件中不再有端口 `13306` 的 endpoint，其余端口 `10000`、`15306`、`16379` 不受影响。文件中写入 `clearPorts: [13306]`，后续周期同步也按该列表排除端口。

恢复全部端口时，显式传空串：

```bash
dbha-probe gen-config \
  --admin-endpoints 127.0.0.1:19001 \
  --local-ip 127.0.0.1 \
  --cloud-id 0 \
  --clear-port '' \
  -o /tmp/probe.yaml
```

执行后端口 `13306` 重新出现在 `harvester` 中，文件里不再有 `clearPorts`。

**修改 Admin 地址。** `--admin-endpoints` 不会沿用已有文件中的地址，传入的值会整体替换文件中的地址列表，每次执行都要传全所有地址。多个地址用分号或空白分隔，在 shell 中整个参数值需加引号：

```bash
dbha-probe gen-config \
  --admin-endpoints '127.0.0.1:19001;127.0.0.1:19002' \
  --local-ip 127.0.0.1 \
  --cloud-id 0 \
  -o /tmp/probe.yaml
```

已有文件中原本包含 Admin 地址且本次列表发生变化时，stdout 先打印地址变更提示，再打印 `Config written to`：

`admin endpoints updated, previous: 127.0.0.1:19001, current: 127.0.0.1:19001;127.0.0.1:19002`

执行后 `admin.endpoints` 变为两项。拉取时按书写顺序逐个尝试，第一个返回有效配置的地址生效。前面的地址连不上，或返回无数据以外的错误时，继续尝试后面的地址；某个地址明确返回本机无数据时，停止尝试后面的地址，按 7.2 节处理。

**写完后热加载。** 在上述任一写文件命令后加 `--reload`，写完文件后会通知运行中的 probe 重新加载。`--reload` 必须与 `-o` 同用。probe 未运行且没有有效 pid 文件时输出如下，退出码为 1，但配置文件已经写入：

```text
Config written to /tmp/probe.yaml
dbha-probe is not running (no valid pid file)
failed to execute probe. errmsg: process is not running
```

probe 收到信号后的处理见 [gen-config 设计](gen-config-design.md) 第 6 节。

### 4.2 本地单个 MySQL 实例组

执行 `read` 后输入密码，以下输出以输入 `example-pass` 为例：

```bash
read -rs DBHA_PROBE_PASSWD && export DBHA_PROBE_PASSWD
dbha-probe gen-config \
  --cluster-type tendbha \
  --machine-type backend \
  --ip 127.0.0.1 \
  --port 3306 \
  --user dba \
  --biz-id 1 \
  --status running \
  --local-ip 127.0.0.1 \
  --gse-endpoint 127.0.0.1:58625 \
  --gse-data-id 9 \
  -o /tmp/probe.yaml
```

生成的 `probe.yaml` 片段：

```yaml
reporter:
    name: gse
    endpoint: 127.0.0.1:58625
    dataID: 9
    connTimeout: 5s
admin:
    localIP: 127.0.0.1
harvester:
    mysql:
        user: ""
        password: ""
        interval: 10s
        timeout: 5s
        endpoints:
            - proto: tcp
              clusterType: tendbha
              machineType: backend
              instanceRole: ""
              accessLayer: storage
              ip: 127.0.0.1
              ports:
                - "3306"
              adminPorts: []
              user: dba
              password: example-pass
localMetadataFile: probe_meta_local.yaml
```

同目录生成的旁路文件 `probe_meta_local.yaml`：

```yaml
gseEndpoint: 127.0.0.1:58625
gseDataID: 9
groups:
    - bkBizID: 1
      clusterType: tendbha
      machineType: backend
      accessLayer: storage
      ip: 127.0.0.1
      ports:
        - 3306
      user: dba
      password: example-pass
      status: running
```

stderr 输出一行 `local metadata applied, source: gen-config, ...`，其中密码显示为 `password: ***`。

两个文件保存的是同一批命令行参数的不同形态，不是把 `harvester` 写了两遍：旁路文件只存 `groups` 原始实例清单与覆盖项（保留 `bkBizID`、`status` 等元数据字段，不含 `harvester` 块），供后续 `gen-config` 和周期同步读取；`probe.yaml` 存由实例组渲染出的 `harvester.mysql.endpoints`（补充 `proto`、`instanceRole`、`accessLayer` 等采集字段，不含 `bkBizID`、`status`）以及指向旁路文件的 `localMetadataFile`。

生成的 `harvester.mysql` 中块级账号为空串。MySQL 采集时，只要 endpoint 的 `user` 或 `password` 非空，就优先使用 endpoint 的账号，因此这里以 `dba` 和 `example-pass` 连接实例。

本文样例都显式传了 `--local-ip 127.0.0.1`；不传时的取值顺序见 5.2 节。

### 4.3 本地多组

一次定义多个实例组时，重复使用 `--instance`。每个参数值是逗号分隔的 `键=值`，可用的键见第 8 节：

```bash
dbha-probe gen-config \
  --instance 'cluster_type=tendbha,machine_type=backend,ip=127.0.0.1,port=3306;3307,user=dba,passwd=example-pass,biz_id=1' \
  --instance 'cluster_type=tendbha,machine_type=proxy,ip=127.0.0.1,port=25000,admin_port=26000,user=proxy,passwd=example-pass,admin_user=admin,admin_passwd=example-admin,biz_id=1' \
  --local-ip 127.0.0.1 \
  --gse-endpoint 127.0.0.1:58625 \
  --gse-data-id 9 \
  -o /tmp/probe.yaml
```

生成的 `harvester.mysql` 有两条 endpoint，其中端口 `3306`、`3307` 使用 `dba`，端口 `25000` 使用 `proxy`。`harvester.mysqlProxyAdmin` 只有管理端口 `26000`，使用 `admin`。

值中含分号或特殊字符时，`--instance` 的参数值需加引号（密码含 `$` 等字符时使用单引号），否则 `port=3306;3307` 会被 shell 按分号拆开。

命令行只要定义了实例组，就会整体替换旁路文件中的原有实例组。增删或修改其中一组时，需要把要保留的所有实例组重新传一遍。

### 4.4 用环境变量传密码

`--passwd` 明文会出现在进程列表和 shell 历史中，不推荐在生产环境使用。改用环境变量 `DBHA_PROBE_PASSWD`，并用 `read -rs` 读入，密码不会回显，也不会写进 shell 历史：

```bash
read -rs DBHA_PROBE_PASSWD && export DBHA_PROBE_PASSWD
dbha-probe gen-config \
  --cluster-type tendbha \
  --machine-type backend \
  --ip 127.0.0.1 \
  --port 3306 \
  --user dba \
  --local-ip 127.0.0.1 \
  --gse-endpoint 127.0.0.1:58625 \
  --gse-data-id 9 \
  -o /tmp/probe.yaml
```

若输入 `from-env`，生成的 `probe.yaml` 和旁路文件中 `password` 均为 `from-env`；若同时传了 `--passwd 'flag-pass'`，则以 `--passwd` 为准，写入 `flag-pass`。

`--instance` 中可以用 `passwd_env` 或 `admin_passwd_env` 指定任意变量名：

```bash
read -rs DBHA_PROXY_ADMIN_PW && export DBHA_PROXY_ADMIN_PW
dbha-probe gen-config \
  --instance 'cluster_type=tendbha,machine_type=proxy,ip=127.0.0.1,port=25000,admin_port=26000,user=proxy,passwd=example-pass,admin_user=admin,admin_passwd_env=DBHA_PROXY_ADMIN_PW' \
  --local-ip 127.0.0.1 \
  --gse-endpoint 127.0.0.1:58625 \
  --gse-data-id 9 \
  -o /tmp/probe.yaml
```

若输入 `env-admin`，旁路文件写入 `adminUser: admin` 和 `adminPassword: env-admin`，保存的是变量的值，不是变量名。日志中显示为 `admin_password: ***`。

### 4.5 mysql-proxy

mysql-proxy 区分数据端口和管理端口，两类端口可使用不同账号。数据端口用 `--user`、`--passwd`，管理端口用 `--admin-user`、`--admin-passwd`：

```bash
dbha-probe gen-config \
  --cluster-type tendbha \
  --machine-type proxy \
  --ip 127.0.0.1 \
  --port 25000 \
  --admin-port 26000 \
  --user proxyuser \
  --passwd example-pass \
  --admin-user adminuser \
  --admin-passwd example-admin \
  --local-ip 127.0.0.1 \
  --gse-endpoint 127.0.0.1:58625 \
  --gse-data-id 9 \
  -o /tmp/probe.yaml
```

数据端口 `25000` 写在 `harvester.mysql` 中，用户是 `proxyuser`。管理端口 `26000` 写在 `harvester.mysqlProxyAdmin` 中，用户是 `adminuser`。

不传 `--admin-user` 时，管理端口的 endpoint 上不写账号，采集时回退使用 `harvester.mysqlProxyAdmin` 的块级账号。能连上 Admin 时，该块级账号取自 Admin 下发的 proxy-admin 配置（Admin 未下发该配置时块级账号为空，stderr 同样输出下面的告警）：

```bash
dbha-probe gen-config \
  --cluster-type tendbha \
  --machine-type proxy \
  --ip 127.0.0.1 \
  --port 25000 \
  --admin-port 26000 \
  --user proxyuser \
  --passwd example-pass \
  --admin-endpoints 127.0.0.1:19001 \
  --local-ip 127.0.0.1 \
  -o /tmp/probe.yaml
```

生成的实例清单只包含命令行指定的这一组，Admin 返回的其他实例不会写入。数据端口 `25000` 仍使用 `proxyuser`。

离线生成时，`mysqlProxyAdmin` 块的块级账号沿用已有 `probe.yaml` 中的值。已有文件中也没有该账号时，命令仍然成功，stderr 输出告警：

`mysql-proxy admin port has no credentials, ip: 127.0.0.1, admin_ports: [26000]`

### 4.6 Spider

```bash
dbha-probe gen-config \
  --cluster-type tendbcluster \
  --machine-type spider \
  --ip 127.0.0.1 \
  --port 25000 \
  --admin-port 26000 \
  --user spider \
  --passwd example-pass \
  --spider-role spider_master \
  --local-ip 127.0.0.1 \
  --gse-endpoint 127.0.0.1:58625 \
  --gse-data-id 9 \
  -o /tmp/probe.yaml
```

生成的文件只有 `harvester.mysql`，没有 `harvester.mysqlProxyAdmin`。数据端口 `25000` 和管理端口 `26000` 在同一条 endpoint 上，共用账号 `spider`。endpoint 的 `instanceRole` 为 `spider_master`，`accessLayer` 为 `proxy`。

### 4.7 Redis

```bash
dbha-probe gen-config \
  --cluster-type TwemproxyRedisInstance \
  --machine-type redis \
  --ip 127.0.0.1 \
  --port 6379 \
  --passwd example-pass \
  --local-ip 127.0.0.1 \
  --gse-endpoint 127.0.0.1:58625 \
  --gse-data-id 9 \
  -o /tmp/probe.yaml
```

该样例未传 `--user`，生成的 `harvester.redis` 块级账号为空串，endpoint 上只有 `password: example-pass`。Redis 采集只读取 endpoint 上的账号密码，不使用块级账号。

Redis 实例需要密码时必须显式传入。不传 `--passwd` 时，endpoint 上没有 `password`，采集时按无密码连接。也可以在 `--instance` 中写 `passwd_env=REDIS_PW`，并设置环境变量 `REDIS_PW`。

### 4.8 调整采集间隔、超时与磁盘目录

```bash
dbha-probe gen-config \
  --cluster-type tendbha \
  --machine-type backend \
  --ip 127.0.0.1 \
  --port 3306 \
  --user dba \
  --passwd example-pass \
  --harvest-interval 15s \
  --harvest-timeout 3s \
  --health-disk-write-dirs /tmp \
  --local-ip 127.0.0.1 \
  --gse-endpoint 127.0.0.1:58625 \
  --gse-data-id 9 \
  -o /tmp/probe.yaml
```

生成的 `harvester.mysql` 为 `interval: 15s`、`timeout: 3s`，`health.diskWriteDirs` 为 `/tmp`。旁路文件中同时写入 `harvestInterval`、`harvestTimeout` 和 `healthDiskWriteDirs`。

旁路文件中已有实例组时，可以只修改采集间隔，保留原有实例组：

```bash
dbha-probe gen-config \
  --harvest-interval 20s \
  --local-ip 127.0.0.1 \
  -o /tmp/probe.yaml
```

执行后 `interval` 和旁路文件的 `harvestInterval` 都变为 `20s`。未传 `--gse-*` 时，GSE 配置沿用已有文件中的值。该命令未传 `--admin-endpoints`，`admin.endpoints` 沿用已有文件中的地址，见 4.9 节。

### 4.9 只更新 GSE

旁路文件中已有实例组时，可以只传 GSE 参数更新上报地址，保留原有实例组：

```bash
dbha-probe gen-config \
  --gse-endpoint 127.0.0.1:58626 \
  --gse-data-id 11 \
  --local-ip 127.0.0.1 \
  -o /tmp/probe.yaml
```

执行后 `reporter.endpoint` 变为 `127.0.0.1:58626`，`reporter.dataID` 变为 `11`，旁路文件的 `gseEndpoint`、`gseDataID` 同步更新。

本地模式下不传 `--admin-endpoints` 时，沿用已有文件中的 `admin.endpoints`，周期同步不受影响。已有文件中有地址时，命令会先请求 Admin，Admin 不可达时要等 `--timeout` 超时后才离线生成。

需要清空地址时，显式传 `--admin-endpoints ''`。原文件中有地址时，stdout 打印 `admin endpoints updated, previous: <原地址>, current: `，stderr 输出告警 `admin endpoints cleared, periodic sync will not run, previous: <原地址>`。周期同步要求 `admin.endpoints` 非空且 `syncInterval` 大于 `0`，所以清空地址后的配置不会执行周期同步。运行中的 probe 要重新加载后才按新配置执行。

### 4.10 自定义旁路文件路径

```bash
dbha-probe gen-config \
  --cluster-type tendbha \
  --machine-type backend \
  --ip 127.0.0.1 \
  --port 3306 \
  --user dba \
  --passwd example-pass \
  --local-metadata-file /tmp/custom-meta.yaml \
  --local-ip 127.0.0.1 \
  --gse-endpoint 127.0.0.1:58625 \
  --gse-data-id 9 \
  -o /tmp/probe.yaml
```

旁路文件与 `probe.yaml` 同目录时，`localMetadataFile` 只记录文件名（如 `custom-meta.yaml`）；不同目录时，记录相对 `probe.yaml` 所在目录的相对路径。该参数仅在本地模式下生效（触发条件见第 3 节）。

### 4.11 清除本地实例

命令见第 2 节。清除操作按 Admin 模式执行，必须传 `--admin-endpoints` 且能从 Admin 拉到配置；拉取失败时命令退出，原配置文件和旁路文件保持不变。

执行成功后，`probe.yaml` 移除 `localMetadataFile` 并写入 Admin 下发的实例清单，旁路文件被删除，stderr 输出 `local metadata cleared, file: <路径>`。

`--clear-local-metadata` 不能与 `--instance`、单组参数、实例组字段参数同用，也不能与 `--gse-*`、`--harvest-*`、`--health-disk-write-dirs` 同用，否则在参数校验阶段报错，例如 `--clear-local-metadata cannot be combined with --gse-endpoint`。`--local-metadata-file` 可以与清除同用，用来指定要删除的旁路文件路径。

Admin 不可达时无法用命令退出本地模式。这时可以手工删除 `probe.yaml` 中的 `localMetadataFile` 一行，等 Admin 恢复后再执行一次清除，以删除残留的旁路文件。如果当初用 `--local-metadata-file` 指定了旁路文件路径，事后执行清除时也要带上同一个参数，否则清除只会删除默认的 `probe_meta_local.yaml`。

### 4.12 预览本地模式的结果

工作目录下已有带 `localMetadataFile` 的 `probe.yaml` 时（工作目录规则见第 1 节），不传 `-o` 执行可预览本地模式的完整配置。命令把渲染后的 YAML 打印到 stdout，包含本地实例、密码和 `localMetadataFile`，不加锁、不写文件，stderr 也不输出 `local metadata applied`。

## 5. 取值与校验规则

### 5.1 实例组的必填项

每个实例组必须指定 `cluster_type`、`machine_type` 和至少一个数据端口；mysql-proxy 实例组还必须指定管理端口（`--admin-port` 或 `admin_port`）。`cluster_type` 必须是 probe 支持的集群类型，常用值有 `tendbha`、`tendbcluster`、`TwemproxyRedisInstance`。

MySQL 类集群（如 `tendbha`、`tendbcluster`）的实例组必须指定用户名，密码可以为空。密码为空时，旁路文件和 endpoint 中都不写 `password`。

端口规则如下：

- `--instance` 中多个端口只能用分号分隔，例如 `port=3306;3307`。
- `--port`、`--admin-port` 可以用逗号或分号分隔。
- 不支持端口范围写法，合法端口为 1 到 65535。
- 同一 IP 的数据端口不能在不同实例组间重复，管理端口也不能在不同实例组间重复。

### 5.2 本地模式不从 Admin 补值与冲突优先级

本地模式下两类配置的空值语义不同：

- 实例组与账号密码：只取命令行或旁路文件中的值，未指定或显式传空串都按空处理，不从 Admin 补齐。唯一的默认填充项是实例组未指定 `ip` 时自动填入本机 IP，取值顺序依次为非空的 `--local-ip`、已有文件中的 `admin.localIP`、自动探测结果。
- GSE、采集间隔、采集超时和磁盘检查目录：未传或传空值表示「不覆盖」，沿用 Admin 下发的值或已有 `probe.yaml` 中的值。存在本地实例组，且两处都没有采集间隔和超时时，分别取默认值 `10s` 和 `5s`。

当本地值与 Admin 返回的数据同时存在时，`probe.yaml` 各部分的数据来源与冲突优先级如下：

| 配置部分 | 生效来源与优先级 |
| --- | --- |
| `harvester.*.endpoints` 实例清单（IP、端口、集群/机器类型、角色、接入层） | 旁路文件中存在 `groups` 时，由本地实例组**整体替换**，Admin 返回的实例清单全部丢弃，并按 5.5 节的规则构造 endpoint；旁路文件中没有 `groups` 时，在线拉取使用 Admin 返回的实例清单（按 Admin 元数据的合并规则），Admin 返回本机无数据时保留已有实例（见 7.2 节），离线生成报错 |
| endpoint 账号密码（数据端口、Spider 管理端口） | 旁路文件中存在 `groups` 时取本地实例组的值，未指定或传空串均按空处理，不从 Admin 补齐；旁路文件中没有 `groups` 时随 Admin 实例清单下发 |
| mysql-proxy 管理端口 endpoint 账号密码 | 实例组指定了 `admin_user` 时取本地的 `admin_user`、`admin_passwd`；未指定 `admin_user` 时清空 endpoint 账号，回退使用 `harvester.mysqlProxyAdmin` 的块级账号；该块级账号取自 Admin 下发的 proxy-admin 配置，Admin 未下发时块级账号也为空，此时只输出告警，采集很可能认证失败 |
| `harvester.*` 块级账号 | 取自 Admin 下发配置（离线生成时沿用已有 `probe.yaml`）；Admin 未下发对应采集块时由本地补空块，保证本地 endpoint 能正常渲染输出；Admin 返回本机无数据而保留已有实例时，缺少的采集块沿用已有 `probe.yaml` 中的账号和间隔（见 7.2 节） |
| `harvester.*` 的 `interval`、`timeout` | 仅在存在本地实例组，或 Admin 返回本机无数据而保留已有实例时写入 `probe.yaml`：本地非空值覆盖 Admin；本地为空时沿用 Admin（离线沿用已有 `probe.yaml`）；两处都为空时取默认值 `10s`、`5s` |
| `reporter` 的 GSE 配置、`health.diskWriteDirs` | 本地非空值逐项覆盖 Admin；本地未传或传空时沿用 Admin（离线沿用已有 `probe.yaml`） |
| `cloud_id`（`admin.bkCloudID`、`reporter.bkCloudID`、组内 `bkCloudID`） | 冲突时直接报错，不会静默二选一（规则见 5.7 节） |
| 本机字段（`admin`、`clearPorts`、`pausePorts`、`pidFile`、`log`、`client`、`collect`、`version`、`serviceID`、`localMetadataFile`） | Admin 不下发这些字段，始终以已有 `probe.yaml` 和本次命令行参数为准；本地模式未传 `--admin-endpoints` 时，`admin.endpoints` 沿用已有文件；`clearPorts` 在 `harvester` 渲染完成后执行端口剔除 |

### 5.3 密码的取值顺序

数据端口密码和管理端口密码都按以下顺序取值，命中即停：

1. `--instance` 中的 `passwd`、`admin_passwd`，或 `passwd_env`、`admin_passwd_env` 指向的环境变量（传空串也算命中）。
2. 命令行参数 `--passwd`、`--admin-passwd`（只要传入该参数就算命中，传空串也算）。
3. 环境变量 `DBHA_PROBE_PASSWD`、`DBHA_PROBE_ADMIN_PASSWD`。
4. 以上都未设置时，密码为空。

第 2、3 步对管理端口密码生效的前提，是该实例组设置了管理端口用户。没有管理端口用户时，`--admin-passwd` 和 `DBHA_PROBE_ADMIN_PASSWD` 都会被忽略。

例如环境变量 `DBHA_PROBE_PASSWD` 有值，同时传了 `--passwd ''`，最终密码为空，旁路文件和 endpoint 中都不写 `password`。

同一个 `--instance` 中，`passwd` 和 `passwd_env` 不能同时指定，`admin_passwd` 和 `admin_passwd_env` 也不能同时指定。`passwd_env` 或 `admin_passwd_env` 指向的环境变量未设置时，命令报错（如 `group 1: passwd_env variable not set: <变量名>`）；变量已设置但值为空串时，按空密码处理。

### 5.4 管理端口账号

`admin_user`、`admin_passwd` 及对应的命令行参数只适用于 mysql-proxy 实例组。传了 `--admin-passwd`（含空串），或在 `--instance` 中设置了非空的管理端口密码时，都必须同时指定管理端口用户；有管理端口用户时，管理端口密码可以为空。

Spider 的数据端口和管理端口共用同一套账号，不使用 `admin_user`、`admin_passwd`。

### 5.5 实例组合并

本地实例模式（`--instance` 或其他实例组参数）按 `cluster_id` 与实例组凭据构造 endpoint：

- 仅当集群类型属于「按集群解析凭据」的数据库类型（当前为 Redis）且 `cluster_id > 0`、同键各组的 `user` / `passwd` / `admin_user` / `admin_passwd` 完全一致时，才合并为一条 endpoint（端口合并、写入 `clusterID`）。
- `gen-config` 传参在参数校验阶段就拒绝同集群多份凭据（`endpoint key credentials differ`），不写文件；因此下述降级只对周期同步读取异常旁路文件时可达。
- 周期同步遇到凭据冲突时不合并、不丢弃实例：与首组凭据相同的组并入首组单元，其余组按 `(实例组, 数据端口)` 独立成 endpoint（仍带 `clusterID`）并输出 Warn；冲突组之间不互相合并。
- 其它所有情况（`cluster_id` 未传、为 `0`，或类型不按集群分组）一律每个 `(实例组, 数据端口)` 一条 endpoint，不写 `clusterID`。
- `instance_role` 为空取 `spider_role`；`access_layer` 为空按 `machine_type` 推导。
- 管理端口按既有路由拆到 `harvester.mysql` 与 `harvester.mysqlProxyAdmin`，同一组只产出一条管理端点。

Admin 模式仍按原有规则合并。

### 5.6 参数组合限制

- `--instance` 不能与单组参数（列表见第 1 节术语表）同用。
- 实例组字段参数（列表见第 1 节术语表）可与 `--instance` 同用，作为各组未指定对应键时的默认值。`--help` 将其中 `--biz-id` 和 `--ip` 标为 `single-group shortcut`，实际也可与 `--instance` 同用。
- 命令行只有在传了 `--instance`，或传了 `--cluster-type`、`--machine-type`、`--port` 之一时，才算定义了实例组。未定义实例组时，单独传其余单组参数或实例组字段参数都会报错，例如只传 `--user dba`：

  `--user requires instance parameters (--instance, or --cluster-type/--machine-type/--port); groups are replaced as a whole, pass all groups again`

- 只传 `--port 3306` 已算定义了一个实例组，进入必填项校验后报错 `group 1: cluster_type is required`。

### 5.7 云区域 ID

本地模式按以下规则确定云区域 ID：

1. 命令行传了 `--cloud-id` 时以 `--cloud-id` 为准（可覆盖已有旁路文件中的旧值）；本次 `--instance` 若也写了 `cloud_id`，必须与 `--cloud-id` 一致。
2. 未传 `--cloud-id` 时，依次从已有旁路文件的实例组 `bkCloudID`、本次 `--instance` 的 `cloud_id` 中取值。已有旁路文件与本次 `--instance` 都有值，或同一批 `--instance` 写了多个 `cloud_id` 时，各值必须一致；要修改已有旁路文件的云区域 ID，需显式传 `--cloud-id`。

确定出云区域 ID 后，未指定 `cloud_id` 的实例组会补上该值，并同步写入 `admin.bkCloudID`、`reporter.bkCloudID` 和旁路文件（值为 `0` 时 `probe.yaml` 中省略 `bkCloudID` 键）。

以上来源都未指定时，`admin.bkCloudID` 沿用已有 `probe.yaml`（无文件时为 `0`），实例组不补 `bkCloudID`，`reporter.bkCloudID` 也不因本次命令改写。

例如只在 `--instance` 中写 `cloud_id=3`，生成的 `probe.yaml` 中两处 `bkCloudID` 都是 `3`。同时再传 `--cloud-id 2` 时，命令报错 `group 1 cloud_id 3 differs from --cloud-id 2`。

## 6. 旁路文件

旁路文件默认名为 `probe_meta_local.yaml`，默认与 `-o` 指定的 `probe.yaml` 在同一目录。`probe.yaml` 中的 `localMetadataFile` 记录旁路文件路径。

### 6.1 作用与合并时机

`probe.yaml` 中的 `harvester` 不保留 `bkBizID`、`status`、`cluster_id` 等原始字段，无法反向还原实例清单。旁路文件专门保存原始实例组（`groups`）以及 GSE、采集间隔、采集超时和磁盘检查目录等覆盖项。

配置合并发生在**渲染生成 `probe.yaml` 的阶段**（执行 `gen-config` 或周期同步的一轮中），把 Admin 返回的配置、旁路文件的本地覆盖和 `probe.yaml` 已有的本机字段合成为单份 `probe.yaml` 落盘。**运行中的 probe 进程启动和热加载只读取 `probe.yaml`**，不会在内存中同时加载两个文件做合并。

### 6.2 读取时机

旁路文件仅在以下三个时机被读取：

1. **执行本地模式 `gen-config` 的确定参数阶段**（锁外，含不传 `-o` 的 stdout 预览）：读取已有旁路文件以继承实例组、覆盖项和 `cloud_id`。
2. **执行本地模式 `gen-config` 的持锁写盘阶段**：持锁后重读旁路文件，校验拉取 Admin 期间文件未被其他进程修改。
3. **周期同步的每一轮**：当磁盘上的 `probe.yaml` 含有非空 `localMetadataFile` 时，读取旁路文件并覆盖渲染。旁路文件缺失或无法解析时，本轮跳过写盘并输出告警，不会用 Admin 数据覆盖本地配置。

Admin 模式、probe 进程启动/热加载，以及 `--clear-local-metadata` 清除操作，都不会读取旁路文件内容。

### 6.3 写入、锁与重复执行

两个文件中的密码均以明文存储，所以写入时会收紧权限：

- 新建的 `probe.yaml` 和旁路文件权限为 `0600`。
- 已有文件去掉组和其他用户的权限位，例如 `0644` 变为 `0600`，`0640` 也变为 `0600`，同组进程将无法读取。`0400` 等更严格的权限保持不变。
- 执行 `gen-config` 或 `collect-pause` 时，即使内容没有变化也会收紧。周期同步只在内容变化时写入，不会单独收紧。
- `scripts/render_configs.py` 生成的 `probe.yaml` 仍是 `0644`，下一次执行 `gen-config` 时才会收紧。

收紧后，只有文件属主和 root 能读这两个文件。analysis 通过 SSH 执行 `dbha-probe health -j` 时需要读 `probe.yaml`，SSH 账号默认是 root。改用其他账号时，该账号必须是文件属主，否则健康检查读不到配置，只会输出基础信息。

写入时会在目标文件同目录生成 `<文件名>.lock`（默认是 `probe.yaml.lock` 和 `probe_meta_local.yaml.lock`）。锁文件内容为空，用于并发写入互斥，不要删除。

写入顺序为先写旁路文件、再写 `probe.yaml`。清除顺序相反，先写去掉 `localMetadataFile` 的 `probe.yaml`，再删除旁路文件。删除旁路文件失败时命令仍然成功，只输出告警 `remove local metadata file failed, file: %s, errmsg: %s`，残留文件不再被引用。

重复执行本地模式 `gen-config` 每次都是全量重渲染并整体替换 `probe.yaml` 和旁路文件，不会增量追加历史实例，也不会导致配置文件膨胀；渲染结果与现有文件内容完全一致时直接跳过写盘（文件 `mtime` 不变，但 stdout 仍输出 `Config written to`）。唯一会跨次保留的陈旧项是：

- `clearPorts`：未传 `--clear-port` 时原样继承，不会按当前实例端口自动裁剪；恢复需显式传 `--clear-port ''`。
- 已过期的 `pausePorts`：`gen-config` 原样继承旧文件中的暂停条目（过期条目在运行时不生效，但仍留在文件里）；清理需执行 `dbha-probe collect-resume`。

## 7. 离线生成与本机无数据

### 7.1 离线生成

本地模式下，`gen-config` 在以下任一情况改用本机已有文件生成配置：

- 没有可用的 Admin 地址：未传 `--admin-endpoints` 且已有文件中也没有地址，或显式传了空串。
- 请求 Admin 失败。
- 旧版 Admin 返回本机无数据。旧版 Admin 指无数据响应不带任何配置的 Admin，与新版的区别见 7.2 节。

离线生成时，GSE、块级账号、采集间隔和磁盘检查目录先从已有 `probe.yaml` 读取，再用本次命令行参数和旁路文件覆盖。已有 `probe.yaml` 中的 endpoint 不会回填为实例清单，实例清单只来自旁路文件。旁路文件中没有实例组时，命令报错且不写文件，避免写出空的采集配置：

`offline gen-config has no local instance groups, define them with --instance or --cluster-type/--machine-type/--port, or make admin reachable`

缺 GSE 时先报 GSE 的错误，再检查实例组。

请求 Admin 失败时，stderr 输出以下告警；Admin 返回本机无数据时不输出该告警：

`admin fetch failed, falling back to local config, errmsg: %s`

离线生成必须提供 GSE 地址和 data id。已有文件和命令行都未提供时，命令报错：

`gse endpoint and data id are required for offline gen-config, use --gse-endpoint and --gse-data-id`

GSE 连接超时在已有文件和本地参数中都未提供时，使用默认值 `5s`。

Admin 模式不支持离线生成，未传地址或请求失败都会直接报错。离线生成在整体流程中的位置见第 3 节流程图。

### 7.2 Admin 返回本机无数据

Admin 查不到本机元数据时返回 `PROBE_CONFIG_NO_DATA`。本文按这个响应的内容区分两类 Admin：

- **新版 Admin**：响应里仍带上 GSE、块级账号、采集间隔和磁盘检查目录，只是实例清单为空。下文把这部分配置称为 Admin 默认值。
- **旧版 Admin**：响应里不带任何配置。

收到 Admin 默认值后，本地模式和 Admin 模式按同一套规则生成配置：

| 情况 | 实例清单 | 其余配置 |
| --- | --- | --- |
| 旁路文件中有实例组 | 取本地实例组 | 取 Admin 默认值，本地参数照常覆盖 |
| 没有实例组，已有 `probe.yaml` 中有实例 | 保留已有实例 | 取 Admin 默认值，旁路文件中的覆盖项照常生效 |
| 没有实例组，也没有已有实例 | 为空 | 取 Admin 默认值 |
| `--clear-local-metadata` | 为空，已有实例来自被清除的本地实例组，不保留 | 取 Admin 默认值 |

有实例组时，GSE 地址和 data id 按以下顺序取第一个非空值：本次命令行或旁路文件、Admin 默认值、已有 `probe.yaml`。三处都没有时命令报错，报错原文与 7.1 节缺少 GSE 时相同，其中的 `offline gen-config` 字样不代表本次走了离线生成。只要 Admin 默认值或已有 `probe.yaml` 中有 GSE，命令行不传 `--gse-endpoint` 和 `--gse-data-id` 也能生成配置。

保留已有实例时，如果 Admin 默认值中缺少某个采集块的账号，该块沿用已有 `probe.yaml` 中的账号和采集间隔，实例照常保留。

实例清单为空时，命令仍然写出 `probe.yaml`，stderr 输出告警：

`admin has no metadata for this machine, writing config without instances, ip: %s`

这样的配置可以正常启动 probe，只是不采集任何实例。实例何时补上取决于 `admin.syncInterval`：

- 大于 0 时，周期同步拿到本机元数据后自动补上实例。
- 等于 0 时，周期同步关闭，需要重新执行 `gen-config`。模板默认值是 0，`gen-config` 新建文件时也不写 `syncInterval`。

DBM 部署和重启探针时都执行不带实例参数的 `gen-config --admin-endpoints <地址> -o etc/probe.yaml`。已有 `probe.yaml` 中有 `localMetadataFile` 时，这条命令按本地模式执行（见第 3 节），否则按 Admin 模式执行。新机器在 Admin 中没有元数据时，部署不再失败，而是写出不含实例的配置；重启时没有元数据，则保留原有实例。

保留已有实例时，这些实例已经按旧的 `clearPorts` 过滤过。本次缩小 `--clear-port` 不能恢复已排除的端口，需要等 Admin 中有本机元数据后再执行 `gen-config`。

旧版 Admin 的无数据响应不带 Admin 默认值。此时本地模式按 7.1 节离线生成，Admin 模式直接报错。

## 8. 参数参考

下表的参数名和默认值与 `dbha-probe gen-config --help` 一致，说明列以实际行为为准。帮助中另有两个全局参数 `-c/--config` 和 `--ping-http-addr`。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--admin-endpoints` | 空 | Admin 地址，多个地址用分号或空白分隔。Admin 模式必填；本地模式未传时沿用已有文件中的地址，传空串则清空 |
| `--cloud-id` | 0 | 云区域 ID。未传且文件可用时沿用文件中的 `admin.bkCloudID`，无文件时为 0。本地模式规则见 5.7 节 |
| `--local-ip` | 空 | 本机 IP。非空值优先；否则沿用已有文件的 `admin.localIP`；都没有时自动探测。空串按未传处理 |
| `--local-ip-interface` | 空 | 自动探测本机 IP 时优先使用的网卡 |
| `-o` / `--output` | 空 | 输出文件路径。未传时打印到 stdout |
| `--timeout` | 30s | 请求 Admin 的超时时间，非正值按默认值处理 |
| `--lock-timeout` | 10s | 等待文件锁的超时时间，非正值按默认值处理 |
| `--clear-port` | 空 | 排除的采集端口，逗号或分号分隔，写入 `clearPorts`；传空串清空列表 |
| `--reload` | false | 写完后通知运行中的 probe 重新加载，必须与 `-o` 同用 |
| `--instance` | 无 | 定义一个实例组，可重复传入 |
| `--cluster-type` | 空 | 单组参数：集群类型 |
| `--machine-type` | 空 | 单组参数：机器类型 |
| `--port` | 空 | 单组参数：数据端口，逗号或分号分隔 |
| `--admin-port` | 空 | 单组参数：管理端口，逗号或分号分隔 |
| `--access-layer` | 空 | 单组参数：接入层，`proxy` 或 `storage` |
| `--instance-role` | 空 | 单组参数：实例角色 |
| `--spider-role` | 空 | 单组参数：Spider 角色 |
| `--cluster-id` | 0 | 单组参数：集群 ID |
| `--biz-id` | 0 | 实例组字段参数：业务 ID，与 `--instance` 同用时作为各组默认值 |
| `--ip` | 空 | 实例组字段参数：实例 IP，与 `--instance` 同用时作为各组默认值 |
| `--user` | 空 | 实例组字段参数：数据端口用户，与 `--instance` 同用时作为各组默认值 |
| `--passwd` | 空 | 实例组字段参数：数据端口密码，未传时读取 `DBHA_PROBE_PASSWD`，可作各组默认值 |
| `--status` | 空 | 实例组字段参数：实例状态，只记录在旁路文件中，不影响采集，可作各组默认值 |
| `--admin-user` | 空 | 实例组字段参数：mysql-proxy 管理端口用户，与 `--instance` 同用时作为各组默认值 |
| `--admin-passwd` | 空 | 实例组字段参数：mysql-proxy 管理端口密码，未传时读取 `DBHA_PROBE_ADMIN_PASSWD`，可作各组默认值 |
| `--gse-endpoint` | 空 | GSE 上报地址覆盖值 |
| `--gse-data-id` | 0 | GSE data id 覆盖值 |
| `--gse-conn-timeout` | 空 | GSE 连接超时覆盖值，例如 `5s` |
| `--gse-local-socket-port` | 0 | GSE 本地 socket 端口覆盖值，仅 Windows 使用 |
| `--harvest-interval` | 空 | 采集间隔覆盖值，例如 `10s`（存在本地实例组时对 `probe.yaml` 生效） |
| `--harvest-timeout` | 空 | 采集超时覆盖值，例如 `5s`（存在本地实例组时对 `probe.yaml` 生效） |
| `--health-disk-write-dirs` | 空 | 磁盘写入检查目录覆盖值，逗号分隔 |
| `--local-metadata-file` | 空 | 旁路文件路径（仅本地模式下生效） |
| `--clear-local-metadata` | false | 删除旁路文件，并移除 `probe.yaml` 中的 `localMetadataFile` |

`--instance` 可用的键：`cloud_id`、`biz_id`、`cluster_type`、`machine_type`、`access_layer`、`instance_role`、`spider_role`、`cluster_id`、`ip`、`port`、`admin_port`、`user`、`passwd`、`passwd_env`、`admin_user`、`admin_passwd`、`admin_passwd_env`、`status`。

## 9. 日志与报错

命令失败时，stdout 输出 `failed to execute probe. errmsg:` 加报错原文，退出码为 1。本地模式写入成功时，stderr 为每个实例组输出一行 `local metadata applied`，其中密码只显示为 `***`（非空）或 `<empty>`（为空）。Admin 返回本机无数据、生成的配置不含实例时，stderr 输出告警 `admin has no metadata for this machine, writing config without instances, ip: %s`，命令仍然成功（见 7.2 节）。

| 场景 | 报错原文 |
| --- | --- |
| Admin 模式未传地址 | `admin-endpoints is required` |
| 地址中没有有效项 | `admin-endpoints has no valid address` |
| 缺少 GSE（离线生成，或本机无数据且有实例组） | `gse endpoint and data id are required for offline gen-config, use --gse-endpoint and --gse-data-id` |
| 离线生成没有实例组 | `offline gen-config has no local instance groups, define them with --instance or --cluster-type/--machine-type/--port, or make admin reachable` |
| 清除与覆盖参数同用 | `--clear-local-metadata cannot be combined with --gse-endpoint`（参数名随实际传入的覆盖参数变化） |
| MySQL 实例组缺少用户名 | `group 1: user is required for mysql cluster_type` |
| mysql-proxy 缺少管理端口 | `group 1: admin_port is required for mysql-proxy` |
| 非 mysql-proxy 传了 `--admin-user` 或 `--admin-passwd` | `--admin-user/--admin-passwd only apply to mysql-proxy groups`（实例组内对应报错为 `group 1: admin_user/admin_passwd only apply to mysql-proxy`） |
| 传了 `--admin-passwd` 但没有管理端口用户 | `--admin-passwd requires --admin-user or admin_user in the group`（实例组内对应报错为 `group 1: admin_passwd requires admin_user`） |
| 同一组同时写了 `passwd` 和 `passwd_env` | `group 1: passwd and passwd_env are mutually exclusive` |
| 同一组同时写了 `admin_passwd` 和 `admin_passwd_env` | `group 1: admin_passwd and admin_passwd_env are mutually exclusive` |
| `--instance` 的 `cloud_id` 与 `--cloud-id` 或其他实例组不一致 | `group 1 cloud_id 3 differs from --cloud-id 2`，或 `group 1 cloud_id 3 differs from group cloud_id 2` |
| `passwd_env` 或 `admin_passwd_env` 指向的环境变量未设置 | `group 1: passwd_env variable not set: <变量名>`，或 `group 1: admin_passwd_env variable not set: <变量名>` |
| 端口不是数字、超出范围 1-65535，或分隔符使用错误 | `port has an invalid port: "abc"`、`port is out of range 1-65535: <端口>`、`port has no valid port: "<原始值>"`（字段名随参数变化：`--admin-port` 为 `admin-port`，`--clear-port` 为 `clear-port`；在 `--instance` 中带 `group 1:` 前缀且字段名为 `port`/`admin_port`，如 `group 1: port has an invalid port: "abc"`） |
| `--instance` 与单组参数同用 | `--instance cannot be combined with single-group shortcuts (--cluster-type, --machine-type, --port, --admin-port, --instance-role, --spider-role, --access-layer, --cluster-id); set them per group with keys such as access_layer= and cluster_id=` |
| 未定义实例组时单独传 `--biz-id` 等参数 | `--biz-id requires instance parameters (--instance, or --cluster-type/--machine-type/--port); groups are replaced as a whole, pass all groups again` |
| `--reload` 未与 `-o` 同用 | `--reload requires --output` |
| 拉取期间配置文件或旁路文件被并发修改 | `config file changed while fetching from admin, retry gen-config` |
| `probe.yaml` 引用的旁路文件不存在 | `local metadata file missing, file: %s` |
| 旁路文件无法解析 | `local metadata file parse failed, file: %s, errmsg: %s` |

## 10. 注意事项与已知限制

- `--status` 和 `--biz-id` 只保存在旁路文件中，不会写入 `probe.yaml` 的 endpoint，不参与采集和切换。切换时使用的业务 ID 由 analysis 从 DBM 元数据中查询。
- Admin 查不到本机元数据时返回 `PROBE_CONFIG_NO_DATA`（见 [配置下发](config-sync.md) 第 6 节）。新版 Admin 仍下发 GSE 等默认配置，处理规则见 7.2 节。旧版 Admin 不下发，本地模式需由已有 `probe.yaml` 或 `--gse-*` 提供 GSE，并且必须定义实例组。
- Admin 不可达时无法用命令退出本地模式，处理方法见 4.11 节。
- `etc/templates/probe.yaml` 不含 `localMetadataFile`。使用 `scripts/render_configs.py` 重新渲染后该键会丢失，周期同步会改回跟随 Admin，需重新执行本地模式的 `gen-config`。
- `scripts/compare_probe_config.py` 不读取旁路文件。本地模式下实例清单与 Admin 不同时，比对结果会报告差异。
- 周期同步不执行 `gen-config` 的实例组规则校验。手工编辑旁路文件导致无法解析时，本轮同步会跳过并输出告警；YAML 语法合法但违反实例组校验规则时，要到下一次执行 `gen-config` 才会报错。
- 渲染结果与现有文件内容完全一致时不实际写盘、不刷新 `mtime`；各字段的冲突优先级与残留项清理见 5.2 节和 6.3 节。
- 未满足第 3 节任一条件时，单独传入 `--local-metadata-file` 会被忽略。
