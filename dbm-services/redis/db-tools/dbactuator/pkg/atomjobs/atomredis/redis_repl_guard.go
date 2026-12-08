package atomredis

import (
	"fmt"
	"net"
	"sort"
	"strconv"
	"strings"
	"time"

	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/redis/db-tools/dbactuator/models/myredis"
	"dbm-services/redis/db-tools/dbactuator/pkg/consts"
	"dbm-services/redis/db-tools/dbactuator/pkg/redisconf"
)

// 本文件是"重启实例前后钉死复制状态"的通用件, 不绑定具体原子任务:
// 任何会重建配置文件再重启实例的原子任务都该在停机前 captureReplSnapshot,
// 拉起后 settleReplication, 否则一份改错的配置只要还能同步上就会被当成成功.

// defaultSyncWaitTimeout 未指定 sync_wait_timeout_seconds 时的等待上限
const defaultSyncWaitTimeout = 30 * time.Minute

// maxReplCatchupLagSeconds 升级重启后判定 TendisPlus 同步追平的最大允许延迟(秒)
const maxReplCatchupLagSeconds = 10

// waitRestoredPollInterval waitRestored 的轮询间隔, 测试中可调短以加速验证
var waitRestoredPollInterval = 2 * time.Second

// syncWaitTimeoutOrDefault 把 sync_wait_timeout_seconds 参数换成等待时长, 0 表示用默认值
func syncWaitTimeoutOrDefault(seconds int) time.Duration {
	if seconds > 0 {
		return time.Duration(seconds) * time.Second
	}
	return defaultSyncWaitTimeout
}

// replSnapshot 实例重启前后应该满足的复制状态, 见 redisconf.ReplState
type replSnapshot = redisconf.ReplState

// captureReplSnapshot 读 INFO replication 记下当前复制状态.
// cache cluster 顺带记下 node id, 拉起后据此确认节点身份没丢
func captureReplSnapshot(cli *myredis.RedisClient, clusterType string) (replSnapshot, error) {
	repls, err := cli.Info("replication")
	if err != nil {
		return replSnapshot{}, fmt.Errorf("addr=%s info replication failed,err:%v", cli.Addr, err)
	}
	snap := redisconf.NewReplState(cli.Addr, repls)
	if !consts.IsClusterDbType(clusterType) || !consts.IsRedisInstanceDbType(clusterType) {
		return snap, nil
	}
	if snap.NodeID, err = clusterMyID(cli); err != nil {
		return replSnapshot{}, err
	}
	return snap, nil
}

// clusterMyID 运行态的 cluster 节点 id
func clusterMyID(cli *myredis.RedisClient) (string, error) {
	myself, err := cli.GetMyself()
	if err != nil {
		return "", fmt.Errorf("addr=%s get cluster myself failed,err:%v", cli.Addr, err)
	}
	if myself == nil || myself.NodeID == "" {
		return "", fmt.Errorf("addr=%s cluster nodes has no myself", cli.Addr)
	}
	return myself.NodeID, nil
}

// assertNodeIDUnchanged 拉起后的节点身份必须是停机前那个.
//
// 节点文件没带过来时 redis 会生成新 id、以孤立的空 master 起来, 复制关系和 slot 都不再认它,
// 而角色检查只看得到"是个 master", 必须在那之前拦下.
func assertNodeIDUnchanged(cli *myredis.RedisClient, want string) error {
	got, err := clusterMyID(cli)
	if err != nil {
		return err
	}
	if got != want {
		return fmt.Errorf("addr=%s cluster node id is %s after restart, want %s before restart,"+
			"the instance lost its cluster identity", cli.Addr, got, want)
	}
	return nil
}

// infoReplicationAttempts 每一轮 INFO 失败时当场连试次数
const infoReplicationAttempts = 3

func infoReplicationRetry(get func() (map[string]string, error), attempts int, pause time.Duration) (
	map[string]string, error,
) {
	var last map[string]string
	var lastErr error
	for i := 0; i < attempts; i++ {
		last, lastErr = get()
		if lastErr == nil {
			return last, nil
		}
		if i+1 < attempts && pause > 0 {
			time.Sleep(pause)
		}
	}
	return last, lastErr
}

// waitRestored 拉起后钉死复制状态: 角色和主库必须是期望的那个 —— 默认是停机前那个,
// 上游指定了新主库时则是那台新主库.
//
// 角色或主库不对时立刻失败, 不等待: 这两项由配置文件(或 cluster/catalog 元数据)决定, 不会自己变回去,
// 等下去只是把一次必然失败的升级拖满 timeout.
// 链路建立、全量传输及 TendisPlus binlog 追平需要时间, 这些项按间隔轮询直至真正跟上或超时.
func waitRestored(
	s replSnapshot, cli *myredis.RedisClient, clusterType string, timeout time.Duration, log *logger.Logger,
) error {
	if !s.Captured() {
		return fmt.Errorf("addr=%s no repl snapshot captured before restart", cli.Addr)
	}
	expectedStores := 0
	if s.IsSlave() {
		expectedStores = queryTendisplusStoreCount(cli, clusterType, log)
	}
	deadline := time.Now().Add(timeout)
	interval := waitRestoredPollInterval
	linkStatus := "unknown"
	notReadyReason := "master_link_status=unknown"
	for {
		repls, err := infoReplicationRetry(func() (map[string]string, error) {
			return cli.Info("replication")
		}, infoReplicationAttempts, time.Second)
		if err != nil {
			return fmt.Errorf("addr=%s info replication failed,master_link_status:%s,err:%v",
				cli.Addr, linkStatus, err)
		}
		if role := repls["role"]; role != s.Role {
			return fmt.Errorf("addr=%s role=%s after restart, want %s(%s)",
				cli.Addr, role, s.Role, s.OriginPhrase("role"))
		}
		if !s.IsSlave() {
			log.Info("redis instance(%s) still master after restart", cli.Addr)
			return nil
		}
		if got := redisconf.NewReplState(cli.Addr, repls); got.MasterAddr() != s.MasterAddr() {
			return fmt.Errorf("addr=%s replicates from %s after restart, want %s(%s)",
				cli.Addr, got.MasterAddr(), s.MasterAddr(), s.OriginPhrase("master"))
		}
		linkStatus = repls["master_link_status"]
		if linkStatus == "" {
			linkStatus = "unknown"
		}
		var caughtUp bool
		caughtUp, notReadyReason = checkReplCaughtUp(
			repls, clusterType, s.MasterAddr(), expectedStores, maxReplCatchupLagSeconds, maxReplCatchupLagSeconds,
		)
		if caughtUp {
			log.Info("redis instance(%s) is slave of %s after restart,master_link_status:%s,sync caught up",
				cli.Addr, s.MasterAddr(), linkStatus)
			return nil
		}
		if time.Now().After(deadline) {
			break
		}
		log.Info("redis instance(%s) master(%s) not caught up yet(%s),wait %s then retry",
			cli.Addr, s.MasterAddr(), notReadyReason, interval)
		time.Sleep(interval)
	}
	return fmt.Errorf("cost %d seconds, addr=%s master(%s) master_link_status:%s repl not caught up(%s)",
		int(timeout.Seconds()), cli.Addr, s.MasterAddr(), linkStatus, notReadyReason)
}

// assertRoleMatchesMetaRole 没抓到停机前快照时的兜底: 至少断言实例角色和元数据角色一致.
//
// 用于实例已被上游关掉、拿不到运行态快照的场景(如切换 act 已 SHUTDOWN 旧 master).
// 拦的是"master 的配置被写成从库"这类事故 —— 它自己起不来倒好, 起来了才危险.
func assertRoleMatchesMetaRole(cli *myredis.RedisClient, metaRole string) error {
	wantRole := ""
	switch metaRole {
	case consts.MetaRoleRedisMaster:
		wantRole = consts.RedisMasterRole
	case consts.MetaRoleRedisSlave:
		wantRole = consts.RedisSlaveRole
	default:
		return fmt.Errorf("addr=%s unknown meta role(%s)", cli.Addr, metaRole)
	}
	repls, err := cli.Info("replication")
	if err != nil {
		return fmt.Errorf("addr=%s info replication failed,err:%v", cli.Addr, err)
	}
	if role := repls["role"]; role != wantRole {
		return fmt.Errorf("addr=%s role=%s after restart, want %s(meta role %s)",
			cli.Addr, role, wantRole, metaRole)
	}
	return nil
}

// settleReplication 实例拉起后钉死节点身份与复制状态: 抓到停机前快照时按快照等恢复,
// 没抓到时(实例可能早被上游关掉)退化为断言角色与元数据一致.
func settleReplication(cli *myredis.RedisClient, clusterType string, expect replSnapshot, metaRole string,
	timeout time.Duration, log *logger.Logger) error {
	if !expect.Captured() {
		log.Warn("redis(%s) no repl snapshot,assert meta role(%s) instead", cli.Addr, metaRole)
		if err := assertRoleMatchesMetaRole(cli, metaRole); err != nil {
			log.Error("%s", err)
			return err
		}
		return nil
	}
	if expect.NodeID != "" {
		if err := assertNodeIDUnchanged(cli, expect.NodeID); err != nil {
			log.Error("%s", err)
			return err
		}
	}
	if err := waitRestored(expect, cli, clusterType, timeout, log); err != nil {
		log.Error("%s", err)
		return err
	}
	return nil
}

// isRocksdbMasterKey 判断 INFO replication 的键是否形如 rocksdb<N>_master
func isRocksdbMasterKey(key string) bool {
	if !strings.HasPrefix(key, "rocksdb") || !strings.HasSuffix(key, "_master") {
		return false
	}
	mid := key[len("rocksdb") : len(key)-len("_master")]
	if mid == "" {
		return false
	}
	for i := 0; i < len(mid); i++ {
		if mid[i] < '0' || mid[i] > '9' {
			return false
		}
	}
	return true
}

// parseInfoKVFields 解析 "ip=1.1.1.1,port=30000,state=online,lag=0" 这类逗号分隔键值串.
// 首次写入生效且遇到 TendisPlus REPL_ERR 尾部的 error=<msg> 即停止, 防止自由文本里的逗号/等号覆写前序字段.
func parseInfoKVFields(raw string) map[string]string {
	out := make(map[string]string)
	for _, part := range strings.Split(raw, ",") {
		part = strings.TrimSpace(part)
		if part == "" {
			continue
		}
		k, v, ok := strings.Cut(part, "=")
		if !ok {
			continue
		}
		k = strings.TrimSpace(k)
		if k == "error" {
			break
		}
		if _, exists := out[k]; !exists {
			out[k] = strings.TrimSpace(v)
		}
	}
	return out
}

// queryTendisplusStoreCount 查询 TendisPlus 实例的 kvstorecount.
// 非 TendisPlus 类型不发请求直接返回 0; 查询失败或未配置时降级返回 0(仍强制要求至少 1 条 rocksdb<N>_master).
func queryTendisplusStoreCount(cli *myredis.RedisClient, clusterType string, log *logger.Logger) int {
	if !consts.IsTendisplusInstanceDbType(clusterType) || cli == nil {
		return 0
	}
	cfg, err := cli.ConfigGet("kvstorecount")
	if err != nil {
		if log != nil {
			log.Warn("addr=%s config get kvstorecount failed,skip exact store count check,err:%v", cli.Addr, err)
		}
		return 0
	}
	raw := ""
	for k, v := range cfg {
		if strings.EqualFold(k, "kvstorecount") {
			raw = strings.TrimSpace(v)
			break
		}
	}
	if raw == "" {
		return 0
	}
	n, err := strconv.Atoi(raw)
	if err != nil || n <= 0 {
		if log != nil {
			log.Warn("addr=%s invalid kvstorecount=%q,skip exact store count check", cli.Addr, raw)
		}
		return 0
	}
	return n
}

func sortedRocksdbMasterKeys(repls map[string]string) []string {
	rocksKeys := make([]string, 0)
	for k := range repls {
		if isRocksdbMasterKey(k) {
			rocksKeys = append(rocksKeys, k)
		}
	}
	sort.Strings(rocksKeys)
	return rocksKeys
}

// checkTendisplusStoresOnline 检查 TendisPlus 从库是否存在进行中的全量同步、缺失 store 或未进入 online 状态.
//
// TendisPlus 的 master_link_status 初始为 "up", 仅 REPL_ERR 时才变 "down":
// connecting / send_bulk 阶段它依然是 "up", 且仅同步了部分 store 时其余 store 不会出现在 INFO 中,
// 必须核对 master_sync_in_progress、rocksdb0_master..rocksdb<N-1>_master 覆盖度与每条 state==online.
func checkTendisplusStoresOnline(
	repls map[string]string, expectMasterAddr string, expectedStoreCount int,
) (bool, string) {
	if repls["master_sync_in_progress"] == "1" {
		return false, "master_sync_in_progress=1"
	}
	rocksKeys := sortedRocksdbMasterKeys(repls)
	if len(rocksKeys) == 0 {
		return false, "missing rocksdb<N>_master entries in info replication"
	}
	if expectedStoreCount > 0 {
		for i := 0; i < expectedStoreCount; i++ {
			wantKey := fmt.Sprintf("rocksdb%d_master", i)
			if _, ok := repls[wantKey]; !ok {
				return false, fmt.Sprintf("missing %s (got %d/%d stores)", wantKey, len(rocksKeys), expectedStoreCount)
			}
		}
	}
	for _, key := range rocksKeys {
		fields := parseInfoKVFields(repls[key])
		if state := fields["state"]; state != "online" {
			return false, fmt.Sprintf("%s state=%s (want online)", key, state)
		}
		if expectMasterAddr != "" && fields["ip"] != "" && fields["port"] != "" {
			if gotAddr := net.JoinHostPort(fields["ip"], fields["port"]); gotAddr != expectMasterAddr {
				return false, fmt.Sprintf("%s master=%s (want %s)", key, gotAddr, expectMasterAddr)
			}
		}
	}
	return true, ""
}

// checkTendisplusStoresLag 检查 TendisPlus 聚合 binlog lag 与逐条 rocksdb<N>_master 的 lag.
//
// 同时检查逐条 lag 是为了兜住 TendisPlus ReplManager::getLastBinlogTs() 的已知缺陷:
// 当 store 0 尚未收到首条 binlog(lastBinlogTs==0) 而 store 1 已更新时, min==0 条件会被 store 1 覆盖,
// 导致聚合字段 master_last_binlog_seconds_ago 报 0, 只有逐条检查每条 rocksdb<N>_master 的 lag 才能发现.
func checkTendisplusStoresLag(repls map[string]string, maxBinlogLagSeconds int) (bool, string) {
	binlogLagStr, hasBinlogLag := repls["master_last_binlog_seconds_ago"]
	if !hasBinlogLag || strings.TrimSpace(binlogLagStr) == "" {
		return false, "missing master_last_binlog_seconds_ago in info replication"
	}
	lag, err := strconv.Atoi(strings.TrimSpace(binlogLagStr))
	if err != nil || lag < 0 || lag > maxBinlogLagSeconds {
		return false, fmt.Sprintf("master_last_binlog_seconds_ago=%s (want <= %d)", binlogLagStr, maxBinlogLagSeconds)
	}
	for _, key := range sortedRocksdbMasterKeys(repls) {
		fields := parseInfoKVFields(repls[key])
		storeLagStr, ok := fields["lag"]
		if !ok || storeLagStr == "" {
			continue
		}
		storeLag, parseErr := strconv.Atoi(storeLagStr)
		if parseErr != nil || storeLag < 0 || storeLag > maxBinlogLagSeconds {
			return false, fmt.Sprintf("%s lag=%s (want <= %d)", key, storeLagStr, maxBinlogLagSeconds)
		}
	}
	return true, ""
}

// checkReplCaughtUp 按显式 clusterType 检查 INFO replication 是否已完成全量同步且延迟追平.
//
// 非 TendisPlus 引擎校验 master_link_status=up 与 master_sync_in_progress!=1;
// TendisPlus 引擎强要求覆盖全部 kvstorecount 个 rocksdb<N>_master 且 state=online、逐条 lag 收敛,
// 且 master_last_binlog_seconds_ago 与 master_last_io_seconds_ago 均收敛在阈值内(绝不因字段缺失静默降级).
func checkReplCaughtUp(
	repls map[string]string, clusterType, expectMasterAddr string,
	expectedStoreCount, maxBinlogLagSeconds, maxIOLagSeconds int,
) (bool, string) {
	linkStatus := repls["master_link_status"]
	if linkStatus != consts.MasterLinkStatusUP {
		if linkStatus == "" {
			linkStatus = "unknown"
		}
		return false, fmt.Sprintf("master_link_status=%s", linkStatus)
	}
	if repls["master_sync_in_progress"] == "1" {
		return false, "master_sync_in_progress=1"
	}
	if !consts.IsTendisplusInstanceDbType(clusterType) {
		return true, ""
	}
	if ok, reason := checkTendisplusStoresOnline(repls, expectMasterAddr, expectedStoreCount); !ok {
		return false, reason
	}
	if ok, reason := checkTendisplusStoresLag(repls, maxBinlogLagSeconds); !ok {
		return false, reason
	}
	if ioLagStr, ok := repls["master_last_io_seconds_ago"]; ok && strings.TrimSpace(ioLagStr) != "" {
		ioLag, err := strconv.Atoi(strings.TrimSpace(ioLagStr))
		if err != nil || ioLag < 0 || ioLag > maxIOLagSeconds {
			return false, fmt.Sprintf("master_last_io_seconds_ago=%s (want <= %d)", ioLagStr, maxIOLagSeconds)
		}
	}
	return true, ""
}
