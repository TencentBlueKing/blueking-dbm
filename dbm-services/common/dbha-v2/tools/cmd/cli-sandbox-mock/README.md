# cli-sandbox-mock

`cli-sandbox-mock`（构建产物为 `dbha-cli-sandbox-mock`）是本地 **dbha-cli** 全功能测试依赖 mock，提供：

- Admin Web V1 HTTP：
  - `GET /api/admin/meta/ha-servers`
  - `POST /api/admin/switchqueue/`（按切换记录 UID 分页，展开多实例行）
  - `POST /api/admin/switchlogs/`
- 嵌入式 MySQL（go-mysql-server）：库 `dbha_data`，seed `t_dbha_status` /
  `t_db_switching_log` / `t_db_switching_snapshot_log`，支持 CLI 的
  `JSON_EXTRACT` / `GROUP_CONCAT` / keyset 分页查询
- 控制面：
  - `GET /health`
  - `POST /control/reset`
  - `POST /control/admin/mode` body：`ok` | `http_500` | `biz_code_fail`
  - `POST /control/mysql/stop` / `POST /control/mysql/start`

**不随 server 安装，不进入 `make toolkits`。** 不起真实 mysqld / docker。

监听地址一律使用环回 `127.0.0.1`。

## 默认端口

| 用途 | 地址 |
|------|------|
| Admin HTTP + control | `127.0.0.1:15060` |
| MySQL | `127.0.0.1:23406` |

默认存储账号：`sandbox` / `sandbox-secret`（日志不得打印明文口令）。

## 构建

在 `dbha-v2` 根目录：

```bash
make cli-sandbox-mock
# 或
CGO_ENABLED=0 go build -o dbha-cli-sandbox-mock ./tools/cmd/cli-sandbox-mock
```

## 一键全功能

工作目录为 `/tmp/cli-sandbox`（不写入仓库）：

```bash
# 在 dbha-v2 根目录
./scripts/cli-sandbox-full.sh
```

## 手动使用

```bash
./dbha-cli-sandbox-mock \
  --admin-http-addr 127.0.0.1:15060 \
  --mysql-addr 127.0.0.1:23406

# 故障注入
curl -fsS -X POST --data 'http_500' http://127.0.0.1:15060/control/admin/mode
curl -fsS -X POST http://127.0.0.1:15060/control/mysql/stop
curl -fsS -X POST --data 'ok' http://127.0.0.1:15060/control/admin/mode
curl -fsS -X POST http://127.0.0.1:15060/control/mysql/start
curl -fsS -X POST http://127.0.0.1:15060/control/reset
```

## Fixture 要点

- HA servers：admin / analysis / receiver，IP `127.0.0.1`
- switch queue：UID `101`（主从两行，`127.0.0.1:3306/3307`）、`102`（`::1`）、`103`
- `t_dbha_status`：多 harvest_type、多 version、`(unknown)`、含 `deleted_at` 行
- switching log：同实例 ≥3 行；snapshot 含 `post-switch` 与 `notify`
