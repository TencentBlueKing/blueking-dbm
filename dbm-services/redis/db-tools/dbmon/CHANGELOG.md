# Changelog

本文件记录 bk-dbmon 的版本变更历史，采用倒序排列。

## [v0.26] - 2026-12-17

### 修复

- 加固 predixy 配置与密码获取：
  - 获取 predixy 配置文件路径时 Trim 并校验非空，路径为空时明确报错
  - 密码获取增加未知 role 校验、空密码校验，并统一 Trim 引号与空白；grep 管道增加 `set -o pipefail`，避免管道失败被吞
- predixy 监控健壮性修复：
  - 端口探测与连接失败增加重试（3 次、间隔 2s），避免瞬时超时被误判为端口未监听或连接异常
  - 端口探测失败时不再当作端口未监听而直接拉起进程
  - 重启后对比进程 pid/启动时间，进程未实际重启时不再误报重启成功告警
  - 修复重启失败分支中 `task.proxyCli.Addr` 空指针 panic，并在多端口循环间清理连接/密码/错误状态
- 本机无 redis server 实例（如仅部署 proxy/tendisplus/tendisssd 等）时跳过 maxmemory 管控，不再作为异常报错
- 修复 bk-dbmon/dbtools 安装、解压、备份恢复 sqlite db 后目录及软链属主残留 root 的问题（dbactuator 安装流程）

### 变更

- 版本号 `v0.25` → `v0.26`

## [v0.25] - 2026-12-16

### 修复

- 修复 binlog/全备备份记录状态确认与筛选问题：
  - `CheckOldBinlogBackupStatus` / `CheckOldFullbackupStatus` / `DeleteTooOld*` 查询按 `server_ip/server_port` 过滤，避免多端口宿主机重复轮询、重复重试上传与重复上报
  - 修复 `TransferToBackupSystem` 吞掉 `os.Stat`/执行权限检查错误的问题，避免误写 `to_backup_system_start` 且无 taskid 导致记录永久卡死
  - 修复 `backupclient.QueryStatus` 返回空结果时 `resp[0]` 越界 panic
  - 修复 cron 任务 goroutine panic 导致整个 dbmon 进程退出的问题（增加 `cron.Recover`），并修复 cron 日志适配器 `Error` 无限递归
  - 修复本地备份记录写入与上报顺序问题及 `BackupRecordSaveToLocalDB` 覆盖已有错误的问题
  - 修复本地备份失败错误被后续清理/状态检查覆盖导致任务结束日志误报 succ 的问题
- 备份上报失败补偿：reverse-api 上报失败或初始化失败时写入 `/home/mysql/dbareport/event_retry/event_retry.log`，由 bklog `dbm_retry_event` 通道补偿入库
- 修复 `backup_client queryStatus` 返回 `get task_id error`（刚注册任务状态未就绪）时大量 Error 刷屏，按上传中继续轮询
- 上传中状态 `0~3` 增加超时兜底与告警：binlog 超过 24h、全备超过 48h 未完成则判定失败并上报，避免记录永久停留在非终态

### 新增

- 补齐 binlog/全备可观测性日志：本地备份成功/失败、上传开始/成功/失败/重试、状态轮询、记录保存/上报失败、缺失本地文件置终态等关键日志按 Info/Warn/Error 输出
- `SkipIfStillRunning` 的 skip 日志提升为 Warn 输出

## [v0.24] - 2026-10-28

### 新增

- keylifecycle 离线分析任务增加分析开关（配合平台 dbconfig `keymod` 配置项，支持业务级/集群级覆盖）：
  - `hotkey.enable`：热key分析开关（默认 `true` 启用）
  - `bigkey.enable`：大key/key模式分析开关（默认 `true` 启用）
  - 开关关闭时跳过对应分析且不写 magic 标记，重新启用后下次触发（每日例行/重启）即生效
  - 配置项缺省（旧配置文件/dbconfig 未同步）时默认启用，保持向后兼容
- 热key分析增加实例 QPS 保护（`hotkey.qps_threshold`，默认 `10000`）：
  - 发起热key分析前读取实例 `instantaneous_ops_per_sec`，超过阈值则跳过本次分析（保护高负载实例）
  - 跳过时不写 magic 标记，下次触发（QPS 降下来后）即可正常分析
  - QPS 获取失败视为超限跳过，仅影响当天分析
  - 未配置/阈值为 0 时默认按 10000 生效；如需不检查，可配置足够大的阈值（或直接关闭 `hotkey.enable`）

## [v0.23] - 2026-10-20

### 变更

- 全备前磁盘高利用率清理策略生效范围扩展：由仅 tendisplus 实例生效，扩展为 tendisplus / tendisSSD 均生效，
  且阈值按类型区分：tendisplus 43%（`consts.DiskUsageCleanThreshold`）、tendisSSD 65%（`consts.DiskUsageCleanThresholdSSD`）

### 新增

- binlog 备份前磁盘高利用率清理策略（与 tendisplus 全备清理策略对齐，tendisSSD / tendisplus 均生效）：
  - 发起下一次 binlog 备份前，若数据盘利用率超过 `consts.DiskUsageCleanThresholdBinlog`（75%），
  先清理该实例本地文件未被清理的历史 binlog 备份文件和 sqlite 记录（每次最多清理最旧的 10 个，多轮渐进清理）
  - 清理前轮询保护：正在上传备份系统的文件（上传进程持有文件句柄，删除后空间不立即释放），
  每 1 分钟轮询上传任务状态，待上传结束（成功/失败）后再删除；
  与全备单文件最多等待 1 小时不同，binlog 文件数量多，所有文件的等待总时长上限为 1 小时，
  超时仍在上传则记录 error 日志后继续删除，不无限阻塞
  - 清理后检查被清理的备份是否已成功上传备份系统，未上传成功仅记录 error 日志，不截断清理流程
  - 单个文件/记录删除失败仅记录 error 日志并继续清理其余文件，下次任务对未清理成功的继续重试
  - data1（数据盘）空间保护：数据盘利用率达到 90%（`consts.DiskUsageForceCleanThreshold`）时，
  无论备份盘是否超阈值都会触发清理，且不再等待上传备份系统任务结束，直接强制删除本地文件，力保数据盘；
  等待上传过程中每轮轮询实时监测数据盘，达到 90% 立即中断等待强制清理

## [v0.22] - 2026-10-16

### 变更

- 修复 `redisbinlogbackup` 清理天数错误引用全备配置的 bug（`job.go` `DeleteTooOldBinlogbackup`）：
  - 原实现误用 `redis_fullbackup.old_file_left_day`，导致 `redis_binlogbackup.old_file_left_day` 配置不生效；
  现已改读 binlog 自身配置（未配置时默认 3 天不变）

### 新增

- 全备前磁盘高利用率清理策略（仅 tendisplus 实例生效）：
  - 发起下一次全备前，若数据盘利用率 > 50%（`consts.DiskUsageCleanThreshold`），
  先清理该实例上一次备份的本地文件和 sqlite 记录
  - 清理前轮询保护：若上一次备份正在上传备份系统（上传进程持有文件句柄，删除后空间不立即释放），
  每 1 分钟轮询上传任务状态、最多等待 1 小时，待上传结束（成功/失败）后再删除；
  超时仍在上传则记录 error 日志后继续删除，不无限阻塞
  - 清理后检查该备份是否已成功上传备份系统，未上传成功仅记录 error 日志，不截断清理流程

- keylifecycle 离线分析任务（大key/key模式统计）：tendisplus 支持按 **kvstore 维度**分析
  - 每个 kvstore（独立 rocksdb）单独 `tscan` 导出 keys（`v.<port>.<db>.keys`）、单独执行 keystat，
    不再将整个实例的 key 合并成一份统一分析（`bigAndMode4TendisPlus`）
  - 每个维度产出独立的报告文件：`tendis.keystat.bigkeys.<port>.<db>.info`、`tendis.keystat.keymode.<port>.<db>.info`
  - cache（rdb/aof）、TendisSSD、热key 路径保持原有整实例粒度不变
- 上报前按**实例维度聚合** tendisplus 各 kvstore 的统计结果，再统一写入上报文件
  （`dbareport/keylifecycle/redis_bigkey_*.log` / `redis_keymode_*.log`）：
  - 大key：各 kvstore 榜单按 `sortby` 分组合并，按 `valsize` 降序重排、重编 `top_idx`，
    截取每个维度 topN（实例 topN 的大key必然在其所属 kvstore 的 topN 内，聚合结果即实例真实 topN）；
    记录保留 `db` 字段标识大key所在 kvstore
  - key模式：按 `(key_type, partten)` 合并，`count`/`keys_expired`/`keys_nottl` 累加，
    `avg_fileds`/`avg_valsize` 按 count 加权平均，`max_*` 取最大，`samples` 去重合并，
    按 `count` 降序重排、重编 `top_idx`（注：模式需进入至少一个 kvstore 的 topN 才会被聚合到，结果为近似 topN）
- 临时文件（`v.*.keys`）清理策略：
  - 产生即登记，`RunStat` 退出时 defer 统一清理（任意退出路径：正常结束/出错返回/跳过实例）
  - 每轮任务启动时兜底清扫历史遗留文件（覆盖进程被杀、panic 等未走正常清理的场景）
- `stop.sh` / `restart.sh` / `start.sh` 增加遗留临时 keys 文件清理
  （均在确认进程已停止/未运行后执行，避免误删分析中的文件），覆盖重启、重装、进程被 kill -9 后 crontab 拉起等场景


- 版本号 `v0.21` → `v0.22`
