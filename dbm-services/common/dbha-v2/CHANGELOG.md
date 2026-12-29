# DBHA-v2 Change Log

## v2.1.0-beta.7
- 【新增】切换快照文件中的 origin_metadata_set 字段记录 DBM 接口返回的未过滤元数据。
- 【新增】切换快照日志新增 switch_detail 字段，记录切换详情；migrate 新增步骤 226、227，为 t_db_switching_snapshot_log 表添加 switch_detail 列并统一字段定义。
- 【新增】切换日志写入支持配置 openCheckTimeout、batchSize、flushInterval、queueSize、closeTimeout，队列默认容量由 4096 调整为 64000。
- 【新增】staleMetadataSyncTimeout 用于设置过时元数据缓存清理与最新元数据同步的总超时时间，默认 3s。
- 【优化】readDbMetricOffsetDuration 支持按 DB 类型配置状态回溯窗口，common 默认为 -30s，redis 默认为 -15s，配置为非负值时回退至默认值；状态数据保留期不得短于最长回溯窗口。
- 【优化】Redis 探针采集间隔由 20s 缩短至 5s，采集超时时间由 5s 缩短至 3s，以便更快发现 Redis 实例状态未上报的情况。
- 【优化】业务状态查询按回溯窗口分组，并采用分片并发查询，每片最多 1000 个实例，最大并发数为 4，避免单条 SQL 的 IN 条件过长；新增 read_db_status_per_batch 指标，统计分片查询耗时及错误。
- 【优化】DBM 元数据全量同步改为按 hash 分片并发请求，默认并发数为 4，可通过 dbmApiMetadataConcurrency 配置，本地元数据缓存仍串行写入数据库。
- 【修复】元数据漂移时，analysis 不再排除整组故障实例，而是区分可匹配实例和过时实例，前者照常参与策略匹配与切换。
- 【修复】analysis 在后台分批清理本地缓存中的过时元数据并同步最新元数据，每批最多 200 个实例。期间发送一次 dbha_workflow_alarm 告警，完成后提前释放过时实例的 inflight key，以便下一轮按最新元数据重新探测。
- 【修复】切换日志 Close 超时后仍可能被正在执行的 SQL 阻塞的问题。达到 closeTimeout 后，取消正在执行的数据库写入操作并立即返回。
- 【修复】切换相关的 DBM API 支持独立配置超时时间，默认 30s。

## v2.1.0-beta.6
- 【新增】切换流程在 DBM 中设置实例状态后，同步更新本地元数据缓存中的实例状态，可通过 enableCacheStatusSync 关闭。
- 【新增】dbha-cluster reset 将 DBM 中的实例状态变更同步到本地元数据缓存，需配置 analysisStorage。
- 【优化】analysis 切换时获取切换锁失败，会通过 dbha_workflow_alarm 发送通用告警。
- 【优化】analysis 扫描时 ReadMetadataCacheWithBizID 只返回状态为 Running 或 Available 的元数据，已切换并置为不可用的实例不再重复进入探测。

## v2.1.0-beta.5
- 【新增】receiver 写 t_dbha_status 时可按会话设置 binlog：binlogMode 为 statement 时执行 SET binlog_format='STATEMENT'，为 off 时执行 SET sql_log_bin=OFF，为 server、未配置或为空时沿用服务端配置；取值非法或启动预检失败时 receiver 拒绝启动。
- 【新增】receiver 写 MySQL 状态行时 data 列默认为 NULL，如需保留可将 omitDataDbTypes 设为 []（目前仅支持 mysql）。
- 【新增】server rc 增加 receiver 的 Kafka 批量参数与 MySQL sink 调优参数，probe 模板补齐 mysqlProxyAdmin、clusterID、endpoint 账号与复制延迟等字段；旧 rc 缺少的项按默认值自动补齐。
- 【新增】start-server.sh、stop-server.sh 支持用 --service 指定 admin、receiver、analysis，多个服务并行执行，不指定时按三个服务串行处理。
- 【新增】新增 tune-linux-net-throughput.sh，用于调整本机 TCP 吞吐相关的 sysctl 参数；--apply-only 仅对当前内核生效，重启后失效。
- 【新增】扫描阶段过滤未接入 DB 类型的元数据。
- 【优化】切换日志改为异步批量写库，减少切换关键路径上的数据库写入开销。
- 【优化】Redis 存储切换时，代理刷新后端的超时和重试参数可单独配置，默认值调小，通过多次快速重试避免不可达的代理拖慢整个切换。
- 【优化】Kafka batchSize 默认值由 500 调整为 50。
- 【优化】receiver、probe 配置分别改为单份 receiver.yaml、probe.yaml，部署时拒绝残留的 receiver 分片文件和分片键；PROBE_REDIS_SHARD_ENABLED 关闭时不渲染 Redis 采集段，Redis 采集密码只从 endpoint 读取，旧 rc 中块级的 PROBE_REDIS_PASSWORD 不再生效。
- 【修复】Redis 存储切换中，已判定为 unavailable 的代理刷新后端失败时，不再导致整个切换失败。
- 【修复】重复切换改为按主机维度限制；实例维度的 key 仍保留，可通过 inflightKeyOf 指定使用的 key。
- 【修复】AM 释放业务锁（Unlock）支持配置超时。
- 【修复】非白名单日志告警会重复报告同一实例在不同日志批次中记录的不同事件，现已去重。
- 【修复】旧版 probe rc 去掉分片键后无法渲染，现可正常渲染，缺少的采集协程数、主机指标间隔、MySQL 心跳与超时、Redis endpoint 账号沿用原分片配置中的默认值。
- 【修复】停止脚本未覆盖以 start 子命令或 -c 连写配置启动的常驻进程，现已纳入停止与拉起范围；停止时只向本安装目录下的常驻进程发信号、跳过管理子命令，如仍有参数形态无法识别的同源进程，则不发信号并返回非 0。

## v2.1.0-beta.4
- 【新增】不在白名单内而跳过切换的实例写入快照日志，日志接口中可显示该实例由原有版本接入。
- 【新增】非白名单实例和仅通知策略的日志与告警增加实例缓存，reportedInstanceTTL（默认 10 分钟）内只推送一次滑动窗口；快照日志写入前也会查库，过滤该周期内已写入的实例，避免重复报告。
- 【新增】新增 dbmApiSetMachinesUnavailable 配置，MySQL 整机切换时按主机 IP 调用该 API 批量标记实例不可用。
- 【新增】探针 gen-config 子命令支持通过命令行参数设置元数据信息。
- 【新增】MySQL 连接新增选项 OptionAutoSelectVersion（默认关闭），开启且 OptionSkipInitializeWithVersion 为 true 时，建连后自动执行 SELECT VERSION()。
- 【新增】MySQL 连接新增选项 OptionLogSlowConnect（默认 3s），建连失败或耗时达到阈值时打印慢连接日志并输出分段耗时，设为 0 或负数时关闭。
- 【新增】新增 NewGormDBWithTimeout，保证 OptionTimeout 覆盖整个建连过程。
- 【新增】Analysis 选主成功后自动清理 t_dbm_metadata、t_dbha_status 中 updated_at 超过保留期的数据，默认开启，保留 336 小时（14 天），平时每 6 小时一轮，积压时每 5 分钟一轮。
- 【新增】analysis.yaml 与 server rc 增加 workflow.retention 配置，未配置时使用默认值；渲染旧 rc 时自动补齐缺省的 17 个 ANALYSIS_WORKFLOW_RETENTION_* 项，已有值不变。
- 【新增】migrate 为 t_dbm_metadata、t_dbha_status 的 updated_at 增加索引 idx_updated_at（步骤 224、225），供积压时的健康检查使用；迁移执行前该查询会扫描全表。
- 【新增】数据清理过程补充调度、跳过和停滞日志，并按表、阶段、原因上报指标。
- 【优化】enableWhiteListForScan 默认改为开启，未配置时 Scan 阶段只探测原有版本白名单内的集群；如需探测全部实例，需显式设为 false。
- 【优化】analysis 启动时校验 Scan 白名单配置：enableWhiteListForScan 为 true 但 dbhav1ApiBlackWhitelistGet.api 为空时拒绝启动，render_configs.py 渲染时给出 warning。
- 【优化】集群锁改为按请求到达顺序排队，避免后到请求插队导致先到请求长期等待；锁注册表按引用计数回收空闲条目，避免锁对象随切换次数无限增长。
- 【优化】数据清理的窗口扫描和删除固定走主键；batchSize 超过 13106 时，批大小、单轮行数和扫描窗口一并回退默认值，避免单条 DELETE 的占位符超过 65535。
- 【修复】元数据全量同步的分片 0 请求缺少 hash_value，DBM 返回全量数据，导致请求超时、部分主机当轮未同步。
- 【修复】元数据同步和状态上报的 upsert 写入零值 deleted_at，严格模式下变成 0000-00-00 导致整条语句失败、updated_at 未刷新；改为不写该列，新行为 NULL，已有值不变。
- 【修复】analysis 启动时未执行 config.Load()，导致 dbmApiMetadataHashCnt 下限 200、checkProbeProcessCmd 校验、ssh.timeout 兜底等配置不生效。
- 【修复】checkProbeProcessCmd 兼容安装根目录布局，支持 `cd <workdir> && ./dbha-probe health -j` 写法。
- 【修复】探测和切换的 GORM 连接改用 NewGormDBWithTimeout，NewSqlxDB 设置 OptionTimeout 后也覆盖整个建连过程，确保连接超时参数生效。
- 【修复】移除 MySQL 整机切换前的主机实例完整性检查，减少因 DBM 查询失败导致的切换异常。
- 【修复】本地实例模式生成 endpoint 的规则：按集群解析凭证的 DB 类型在 cluster_id > 0 且同一集群各组账号密码完全一致时才合并为一条 endpoint，不一致时返回异常；cluster_id 为 0 时每个实例端口单独写一条。

## v2.1.0-beta.3
- 【新增】bwmgr 支持将 DBM 导出的集群 xlsx 转为白名单导入文件，并自动校验。
- 【新增】tdbctl flush routing [force] 支持独立设置超时，默认 30s。
- 【优化】enableWhiteList 拆分为 enableWhiteListForSwitch（默认开启）和 enableWhiteListForScan（默认关闭），探测默认不按白名单过滤，旧配置项不再生效。
- 【修复】MySQL 切换默认超时调大：建连 3s → 10s，执行 SQL 6s → 30s。
- 【修复】业务级通用告警 event_name 为空导致 BKMonitor 上报失败，改用事件 dbha_workflow_alarm。

## v2.1.0-beta.2

- 【新增】Admin 新增 HA Server 列表接口（gRPC ListHaServers、HTTP GET /api/admin/meta/ha-servers），从 etcd 查询 admin、analysis、receiver 各实例的运行信息。
- 【优化】Discovery 改为按需创建 etcd 客户端。
- 【修复】白名单匹配改为仅按集群域名判断。
- 【修复】移除重复的切换指标，按 db_type + action_scope 标签合并，并自动适配 DB 类型。
- 【修复】对可能导致扩散的指标标签 method、path、db_type 做收敛处理。
- 【修复】etcd 异常时 Discovery 的 Watch 会卡住 Get、Close 等调用，导致 analysis 无法正常退出。

## v2.1.0-beta.1

- 【新增】数据探测采集补充 6 种集群类型：RedisInstance、TwemproxyRedisInstance、TwemproxyTendisSSDInstance、PredixyTendisplusCluster、PredixyRedisCluster、PredixyTendisplusInstance。
- 【新增】Analysis 支持 Redis 集群的实例级切换，覆盖原有的 5 种集群，并新增 PredixyTendisplusInstance。
- 【新增】Redis 切换所需密码改为通过 DBM 查询实例密码，并实现进程内缓存包避免重复查询。
- 【新增】AM 解析 Redis 探测数据时验证 SELECT、SET 命令的执行结果，据此判断是否触发二次探测。
- 【新增】Redis 探针从配置获取密码，endpoints 按集群 ID 合并使用同一密码的不同 port。
- 【新增】探针 health 命令返回 uptime 字段，AM 将其与配置值比较，小于阈值即触发 uptime 异常事件。
- 【新增】监控指标 dbha_data_status_updated_ip_count 统计已更新的 IP 数量（harvest_type + ip），dbha_data_status_active_ip_count 统计存活探针数量（仅 ip）。
- 【新增】admin 提供自愈接口的切换日志 API。
- 【新增】快照日志表 DbSwitchingSnapshotLog 的 Instances 字段记录 status，依据切换结果 response.failureInsts 中的失败实例列表判定每个实例的切换结果。
- 【优化】RedisStatus 结构按采集项重新组织。
- 【优化】switchflow 配置按 DB 类型拆分为 common、mysql、redis，公共配置归入 common，各 DB 特有配置归入对应类别。
- 【优化】AM 启动时先执行一次 t_dbm_metadata、t_dbha_status 的表数据统计（reportDbTableUpdatedStats）。
- 【优化】dbha_data_status_updated_count 增加 harvest_type 维度，按 harvest_type + ip + port 统计实例数量。
- 【优化】Admin 日志列表接口按需 Select 字段，不再返回用不到的大型 JSON 字段。
- 【优化】Admin migrate 增加数据修复和 schema 修复的 flag 参数，实现方式深度解耦 schema 和 data 的维护逻辑。

## v2.0.1-beta.6

- 【修复】SSH 探测超时失效问题，TCP 连接建立、SSH 身份认证与命令执行各阶段共用同一超时上限。
- 【优化】SSH 探测任务增加外层超时兜底，上限为 SSH 超时加 5s 宽限，避免任务挂起阻塞探测结果汇总。

## v2.0.1-beta.5

- 【修复】MySQL 切换失败告警补齐与成功告警相同的 v1 维度。

## v2.0.1-beta.4

- 【新增】探针 health 命令增加 touch 写入校验，并为 touch 写入失败和 uptime 获取失败分别增加对应的错误码。
- 【新增】增加四种全局默认策略：`dbha_ssh_auth_failure`、`dbha_ssh_timeout`、`dbha_disk_write_failure`、`dbha_uptime_failure`。
- 【新增】Admin 增加 probeHealth.diskWriteDirs，用于配置探针写入校验的目录。
- 【新增】策略接口将业务策略的优先级限制为不超过 9000（9000 以上暂定为全局策略）。
- 【新增】增加从探针上报到写入 MySQL 的延迟统计。
- 【优化】SSH 探测失败时返回具体错误事件，并按该事件匹配对应策略。
- 【优化】完善通知行为的快照日志，补充未匹配到策略的通知、不在白名单内的通知，以及策略行为为通知的记录。
- 【优化】完善快照日志表，为文件写入和数据库写入补充信息。新增 Action、Strategies、OriginInstances 字段；实例信息中补充 StrategyID、EventName、EventNameReason 字段。
- 【优化】切换日志接口兼容 action 字段，返回 action 不为 notify，或 action 为空（兼容旧数据）的记录。
- 【优化】完善策略排序，保证优先级与切换行为都相同时，排序结果是确定的。
- 【优化】提高 receiver 从 Kafka 读取数据并写入 MySQL 的性能。
- 【修复】多个不同事件的故障实例在策略匹配时，触发行为会被覆盖。策略匹配顺序为：业务优先于全局，其次按优先级，切换行为优先。
- 【修复】策略触发次数与滑动窗口内同一实例、同一事件累计次数的比对有误。滑动窗口的累计次数改由 FailureInstanceInfo 持有，并用于策略匹配。
- 【修复】receiver 消费 Kafka 后未提交 offset，导致 Kafka 中记录的 offset 不正确。
- 【修复】receiver 的 consumer 在 harvest 异常退出后无法自行恢复，不能继续从 Kafka 读取数据。

## v2.0.1-beta.3

- 【新增】Linux Probe 启停脚本按操作发起时间判先后，并发下发 start 和 stop 时以更晚的那次为准。发起时间由调用方通过 `--intent-ts` 或 `DBHA_INTENT_TS` 传入，不传则取脚本启动时间，只能近似下发顺序。
- 【新增】start 发现自己已被更晚的 stop 取代时不再拉起进程，改为确认 probe 确实已停，确认通过退 0，等超时退 1。stop 被更晚的 start 取代时直接退 1，让调用方停在这一步，不要继续做删目录这类动作。
- 【新增】start 和 stop 会清掉安装目录被删后仍在跑的 probe 进程（`/proc/<pid>/exe` 带 `(deleted)` 且指向本安装路径），这类进程此前既扫不到也停不掉。设 `DBHA_REAP_DELETED_EXE=0` 则只告警不清理。
- 【优化】start 和 stop 全程持 action 锁，并发执行不会留下两组 guard。stop 退 0 表示本安装已经没有 probe 进程在跑，crontab 里也没有守护行。
- 【优化】新增 `make test-scripts` 跑启停相关的 shell 测试。桩二进制编不出来时测试直接失败，不再跳过后报成功。

## v2.0.1-beta.2
- 【新增】Probe 支持进程内热加载：gen-config --reload 与 dbha-probe reload 会重读配置并替换 harvester 世代；配置未变则跳过，解析失败不影响运行中配置。
- 【新增】gen-config 增加 --clear-port，按逗号或分号剔除 ports / adminPorts，避免采集指定端口。
- 【新增】gen-config 增加 --reload，写完配置后向运行中的 probe 发 reload 信号（当前热加载仍为 log-only stub）。
- 【新增】Probe 支持按 admin.syncInterval 周期性从 admin 同步 reporter/harvester 配置并热重载；默认 0s（关闭），本地 admin 块与 serviceID/pidFile/log 不被覆盖。
- 【新增】Admin 侧 probe 配置生成增加 metadata 缓存新鲜度控制（probeMetadata.cacheMaxAge / tombstoneAge），过期或缺失时回落 DBM API 并上报 fallback 指标。
- 【新增】新增 compare_probe_config.py，用于比对本机 probe.yaml 与 admin gen-config 结果。
- 【优化】gen-config 写配置改为旁路锁 + 临时文件 fsync + 原子 rename，并发写互斥，读者始终看到完整旧版或完整新版。
- 【修复】probe / admin / analysis / receiver 启动或子命令失败时退出码改为 1，不再一律退 0。
- 【修复】ReadPid 解析 pid 文件时去掉首尾空白，手工 echo 写入的 pid 不再让 stop / reload 报错。
- 【修复】Probe 停止 repldelay 采集，不再向 `infodba_schema.dbha_repl_heartbeat` 写入，避免主从同步异常。
- 【修复】切换时从库延迟改为看 SHOW SLAVE STATUS 的 Seconds_Behind_Master，新增配置 slaveAllowedMaxSecondsBehindMaster（默认 600 秒）。

## v2.0.1-beta.1
- 【新增】Probe 对 MySQL 按 default / heartbeat / repldelay 三类异步采集：default 按原间隔上报全量状态。
- 【新增】heartbeat 按较短间隔写 `infodba_schema.dbha_heartbeat`（`sql_log_bin`=OFF，只验本机可写）。
- 【新增】repldelay 按独立间隔写 `infodba_schema.dbha_repl_heartbeat`（`sql_log_bin`=ON，复制到从库并据此报延迟）。
- 【新增】三类采集最终都落入同一张 `t_dbha_status`，主键增加必填字段 `harvest_type` 区分类别；Redis 上报补 default。
- 【优化】Analysis 切换流程中从库延迟时长计算改为查探针表 `dbha_repl_heartbeat`，只校验 `heartbeat_delay`，去掉 `io_delay` 及配置 slaveAllowedMaxIODelay。
- 【优化】写 `dbha_heartbeat` 失败会报事件 `dbha_heartbeat_write_failure`，Analysis 据此做 SSH 二次探测；同实例多条事件按实例去重，避免重复探测。
- 【优化】Receiver 对未上报 harvest_type 的旧版 Probe 数据兜底为 default 并告警，保证滚动升级期间数据不丢。
- 【修复】快照日志表将集群名称与集群ID字段与实例绑定，修复多个集群时名称展示错误问题。
- 【修复】dbha-cluster show nodes 展示节点信息时排除同机不同集群的实例。


## v2.0.0

- 【新增】增加 proxy 节点非管理端口写心跳功能。
- 【新增】新增兼容 v1 的 SwitchLog 查询 API（/api/admin/switchqueue/、/api/admin/switchlogs/）。
- 【新增】Probe 支持跨平台运行 Linux/Windows。
- 【优化】整机切换针对 remote 多分片场景优化，同集群 remote 实例共享集群锁解决锁等待超时。
- 【优化】优化切换快照日志的写入流程与数据结构，完善 BkIdcID，Status，NewMasterIP，NewMasterPort 字段内容。
- 【优化】完善快照日志信息的检查开始和检查结束时间，同时填充切换日志列表接口数据。
- 【修复】排除策略匹配中不可用状态的实例。

## v2.0.0-beta.12

- 【新增】增加 proxy 节点非管理端口写心跳功能。
- 【新增】新增兼容 v1 的 SwitchLog 查询 API（/api/admin/switchqueue/、/api/admin/switchlogs/）。
- 【新增】Probe 支持跨平台运行 Linux/Windows。
- 【优化】整机切换针对 remote 多分片场景优化，同集群 remote 实例共享集群锁解决锁等待超时。
- 【优化】优化切换快照日志的写入流程与数据结构，完善 BkIdcID，Status，NewMasterIP，NewMasterPort 字段内容。
- 【优化】完善快照日志信息的检查开始和检查结束时间，同时填充切换日志列表接口数据。
- 【修复】排除策略匹配中不可用状态的实例。

## v2.0.0-beta.11

- 【新增】切换请求的响应结果新增 mysql 存储主节点切换后的新主信息。
- 【新增】MySQL 切换成功告警事件补齐与 DBHA v1 兼容的维度字段。
- 【新增】探针增加对 MySQL Proxy 节点非 admin 端口的数据采集与探测。
- 【新增】基于 gRPC 实现 Probe 与 Receiver 之间的数据链路。
- 【新增】增加 `t_db_switching_snapshot_log` 切换快照日志表，并在 Switch 函数切换前与切换后，完善了日志表和本地日志文件的快照数据写入流程。
- 【优化】AM 服务二次探测的指令改为可配置且增加探测指令的安全校验。
- 【修复】mysql sinker 无超时控制导致的探针数据持久化阻塞问题。
- 【修复】修复主从复制异常场景下 slave 延迟上报不准确的问题。

## v2.0.0-beta.10

- 【新增】cluster 工具 `reset` 流程支持 CLB 实例恢复：自动注册缺失实例、注销多余实例。
- 【新增】cluster 工具新增 `show clb` 子命令，支持以 JSON 格式输出 tendbha、tendbcluster 集群的 CLB 绑定信息。
- 【新增】黑白名单管理工具 `bwmgr` 命令行工具。
- 【修复】切换流程中 CLB 实例注销、TBinlogDumper 切换补充 DBM API 响应解析与结果校验。
- 【优化】业务扫描前按白名单集群过滤，仅对白名单内实例发起探测；白名单查询失败时跳过该业务扫描。
- 【优化】白名单查询重试逻辑以及过滤切换实例逻辑迁移至 `dbhav1_whitelist.go`，白名单匹配字段由 clusterName 调整为 clusterId。

## v2.0.0-beta.9

- 【优化】升级 grpc and x/crypto 版本。
- 【优化】切换流程里修复 Tdbctl 主从同步关系时采用位点同步方式。
- 【修复】白名单查询增加重试逻辑，若最终仍查询失败，丢弃采集的故障实例，不进行切换。

## v2.0.0-beta.8

- 【新增】通过 DBHA v1 提供的查询 API，与 DBHA v1 共享同一个白名单。

## v2.0.0-beta.7

- 【新增】Probe 维护/查询 `master_slave_heartbeat`，上报 mysql 实例心跳状态以及 mysql slave 的心跳延迟。
- 【新增】将切换请求的快照写入单独的日志文件中。
- 【优化】将 `DbmMetadataInstanceRole`、`DbmMetadataSpiderRole` 从 `internal/analysis/dbm` 迁至 `pkg/storage/haprobe`，便于统一引用。
- 【优化】对于切换流程中对 mysql slave 的延迟、checksum 等检查项，支持在配置文件中设置相关参数。
- 【优化】移除切换日志中的密码明文。
- 【修复】过滤白名单集群字段改为 clusterName, 与 v1 保持一致。

## v2.0.0-beta.6

- 【新增】DBM API 调用统计。
- 【新增】探针（Probe）新增 Keepalive 工作模式，用于辅助二次探测检测主机的存活状态。
- 【新增】运维脚本增加 crontab 守护配置，启动进程时自动注册 crontab 守护，stop 时自动删除 crontab 守护配置。
- 【优化】切换流程支持可配置的整体截止时间（`workflow.switchTimeout`），默认值为 10m，未配置有效值时，回退上限亦为 10m。
- 【优化】切换链路支持分段超时配置，新增下列项及默认值：
  - 写切换日志到 DB（`switchflow.switchLogWriteTimeout`）：1s。
  - 与 DB 实例建立连接（`switchflow.dbConnectTimeout`）：3s。
  - 切换时的集群锁等待（`switchflow.clusterLockTimeout`）：60s。
  - 切换步骤内的 SQL 执行时长（`switchflow.execSqlTimeout`）：6s。
- 【优化】切换调度默认值调整：滑动窗口时长（`workflow.windowDuration`）由 10s 调整为 0。
- 【优化】切换时访问 DBM 的并发请求上限（`switchflow.dbmApiMaxConcurrentRequests`）由 16 调整为 8。
- 【修复】cluster 工具在并行调用 DBM 时，因共用 HTTP 客户端致使各请求超时参数相互覆盖的问题。
- 【修复】滑动窗口 metric 统计的数据残留问题。

## v2.0.0-beta.5

- 【优化】Pop And Switch 与白名单功能启用进行参数化改造，支持配置文件配置。
- 【优化】优化业务扫描算法，支持多业务并行扫描，减少当前业务扫描未执行完而阻塞下一次扫描启动的影响。
- 【优化】优化 DB 元数据统计策略，统计所有 DB 类型的有效元数据数量。
- 【优化】优化探针侧探针插件接口的定义，去掉无效的函数（Version()）。
- 【优化】优化从 DBM 同步 DB 元数据的解析逻辑，兼容 `spider_role` 和 `instance_role` 未被同时赋值导致 `instance_role` 为空值的问题。
- 【修复】修复探针渲染 spider slave 配置时的算法，如果节点为 spider slave，则不生成中控相关的配置，如：admin ports。
- 【修复】修复白名单应用策略，AM 仅对白名单的业务或集群触发切换。

## v2.0.0-beta.4

- 【新增】过去 5 分钟内上报状态数据的探针数量统计以及 DB 实例元数据数量统计。
- 【优化】Probe 配置渲染流程优化，支持独立配置 MySQL、Proxy、Redis 的采集账号。
- 【优化】Analysis 服务优化集群切换时的并行工作流程，提升整体故障切换效率。

## v2.0.0-beta.3

- 【优化】禁用 etcd client 自动同步 etcd 的 member 信息，避免通过 VIP + TLS 访问 ETCD 时出现未授权的报错。

## v2.0.0-beta.2

- 【优化】优化 AM 服务启动流程，避免不必要的启动阻塞。
- 【优化】优化服务监听默认参数配置。
- 【修复】修复部分 metric 统计数据错误的问题。

## v2.0.0-beta.1

- 【新增】实现 MySQL 故障诊断以及基于业务维度的故障切换。
- 【新增】实现 MySQL 实例维度、主机维度以及集群维度的故障切换。
- 【新增】故障切换策略管理。
- 【新增】基于探针的 DB 状态数据采集。
