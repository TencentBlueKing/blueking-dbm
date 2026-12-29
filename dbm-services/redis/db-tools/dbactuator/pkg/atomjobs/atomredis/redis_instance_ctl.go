package atomredis

import (
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/redis/db-tools/dbactuator/models/myredis"
	"dbm-services/redis/db-tools/dbactuator/pkg/consts"
	"dbm-services/redis/db-tools/dbactuator/pkg/util"
)

// portInUse 本机端口是否被占用. connection refused 仍是 inUse=false;
// 探测出错(超时/无路由/fd 耗尽)必须原样返回, 不得当成"没在跑".
func portInUse(ip string, port int) (bool, error) {
	return util.CheckPortIsInUse(ip, strconv.Itoa(port))
}

// knownRedisStorageClusterType 升级/刷新配置支持的存储端 cluster_type 显式白名单.
// 与 redis_switch.go::supportedClusterType 对齐, 显式拒绝不存在或不支持的架构(如 TwemproxyTendisplusInstance).
func knownRedisStorageClusterType(dbType string) bool {
	switch dbType {
	case consts.TendisTypeTwemproxyRedisInstance,
		consts.TendisTypeRedisInstance,
		consts.TendisTypeTwemproxyTendisSSDInstance,
		consts.TendisTypePredixyRedisCluster,
		consts.TendisTypeRedisCluster,
		consts.TendisTypePredixyTendisplusCluster,
		consts.TendisTypePredixyTendisplusInstance:
		return true
	default:
		return false
	}
}

// readLocalRedisPkgBaseName 读 /usr/local/redis 软链当前指向的包名, 形如 redis-6.2.7.
// 配置渲染用它决定写 replicaof 还是 slaveof, 填错实例直接起不来.
func readLocalRedisPkgBaseName() (string, error) {
	redisSoftLink := filepath.Join(consts.UsrLocal, "redis")
	if _, err := os.Stat(redisSoftLink); err != nil && os.IsNotExist(err) {
		return "", fmt.Errorf("redis soft link(%s) not exist", redisSoftLink)
	}
	realLink, err := os.Readlink(redisSoftLink)
	if err != nil {
		return "", fmt.Errorf("readlink redis soft link(%s) failed,err:%+v", redisSoftLink, err)
	}
	return filepath.Base(realLink), nil
}

// countLocalRedisInstDirs 数本机 /data/redis 下的数字端口目录.
// tendisplus 的 blockcache 按实例数分摊: 任务只刷新部分端口时, 不能用 len(ports) 当 InstCount.
func countLocalRedisInstDirs() uint64 {
	dir := filepath.Join(consts.GetRedisDataDir(), "redis")
	entries, err := os.ReadDir(dir)
	if err != nil {
		return 0
	}
	var n uint64
	for _, entry := range entries {
		if !entry.IsDir() {
			continue
		}
		if _, err := strconv.Atoi(entry.Name()); err == nil {
			n++
		}
	}
	return n
}

// connectLocalRedis 连本机一个 redis 实例, 密码从磁盘配置文件取.
func connectLocalRedis(addr string, port int, timeout time.Duration) (*myredis.RedisClient, error) {
	password, err := myredis.GetRedisPasswdFromConfFile(port)
	if err != nil {
		return nil, err
	}
	return myredis.NewRedisClientWithRetry(addr, password, 0, consts.TendisTypeRedisInstance, timeout)
}

const (
	defaultStopWaitTimeout  = 3 * time.Minute
	upgradeStopWaitTimeout  = 10 * time.Minute
	rollbackStopWaitTimeout = 3 * time.Minute
)

var (
	stopWaitPollInterval  = 2 * time.Second
	stopWaitLogInterval   = 15 * time.Second
	checkPortInUseFn      = portInUse
	checkRedisProcAliveFn = isLocalRedisProcessAlive
	connectLocalRedisFn   = connectLocalRedis
)

// stopRedisViaScript 调 stop-redis.sh 停实例, 再等到端口释放且进程完全退出. 密码从磁盘配置文件取.
func stopRedisViaScript(ip string, port int, waitTimeout time.Duration, log *logger.Logger) error {
	password, err := myredis.GetRedisPasswdFromConfFile(port)
	if err != nil {
		return err
	}
	return stopRedisViaScriptWithPassword(ip, port, password, waitTimeout, log)
}

// stopRedisViaScriptWithPassword 用调用方给定的密码停实例.
//
// 改密码场景必须用它: 新密码此时已经写进配置文件, 而运行中的进程还只认旧密码,
// 再从文件读密码去 SHUTDOWN 会认证失败, 实例停不下来.
func stopRedisViaScriptWithPassword(ip string, port int, password string, waitTimeout time.Duration,
	log *logger.Logger) error {
	var err error
	stopScript := filepath.Join(consts.UsrLocal, "redis", "bin", "stop-redis.sh")
	if _, err = os.Stat(stopScript); err != nil && os.IsNotExist(err) {
		err = fmt.Errorf("%s not exist", stopScript)
		log.Error("%s", err)
		return err
	}
	log.Info("su %s -c \"%s\"",
		consts.MysqlAaccount, stopScript+" "+strconv.Itoa(port)+" xxxx")
	_, err = util.RunLocalCmdReplacePkey("su",
		[]string{consts.MysqlAaccount, "-c", fmt.Sprintf("%s %d %q", stopScript, port, password)}, password,
		"", nil, 10*time.Minute)
	if err != nil && !strings.Contains(err.Error(), "Warning: Using a password") {
		return err
	}
	return waitRedisStopped(ip, port, waitTimeout, log)
}

// waitRedisStopped 轮询等待目标实例端口释放且本机进程完全退出.
//
// TendisPlus 关闭顺序是先停网络再关 RocksDB kvstore, 只看 TCP 端口可能提前看到
// connection refused, 导致新进程拉起时撞上 RocksDB LOCK 文件占用.
func waitRedisStopped(ip string, port int, waitTimeout time.Duration, log *logger.Logger) error {
	if waitTimeout <= 0 {
		waitTimeout = defaultStopWaitTimeout
	}
	pollInterval := stopWaitPollInterval
	if pollInterval <= 0 {
		pollInterval = 2 * time.Second
	}
	start := time.Now()
	deadline := start.Add(waitTimeout)
	lastLog := start
	var inUse, procAlive bool
	var err error
	for {
		inUse, err = checkPortInUseFn(ip, port)
		if err != nil {
			log.Error("check %s:%d inUse failed,err:%v", ip, port, err)
			return err
		}
		procAlive, err = checkRedisProcAliveFn(ip, port)
		if err != nil {
			log.Error("check %s:%d process alive failed,err:%v", ip, port, err)
			return err
		}
		if !inUse && !procAlive {
			log.Info("stop redis instance(%s:%d) success (elapsed=%s)",
				ip, port, time.Since(start).Round(time.Millisecond))
			return nil
		}
		now := time.Now()
		if !now.Before(deadline) {
			break
		}
		if stopWaitLogInterval > 0 && now.Sub(lastLog) >= stopWaitLogInterval {
			log.Info("waiting for redis instance(%s:%d) to stop: elapsed=%s timeout=%s port_in_use=%v process_alive=%v",
				ip, port, now.Sub(start).Round(time.Second), waitTimeout, inUse, procAlive)
			lastLog = now
		}
		sleepDur := pollInterval
		if remaining := deadline.Sub(now); remaining < sleepDur {
			sleepDur = remaining
		}
		time.Sleep(sleepDur)
	}
	switch {
	case inUse && procAlive:
		err = fmt.Errorf("stop redis instance(%s:%d) failed after %s: port:%d still in use and process still running",
			ip, port, waitTimeout, port)
	case inUse:
		err = fmt.Errorf(
			"stop redis instance(%s:%d) failed after %s: port:%d still in use (no matching local redis process)",
			ip, port, waitTimeout, port)
	default:
		err = fmt.Errorf("stop redis instance(%s:%d) failed after %s: port:%d closed but instance process still running",
			ip, port, waitTimeout, port)
	}
	log.Error("%s", err)
	return err
}

// startRedisAndConnect 调 start-redis.sh 拉起实例并建立本地连接.
func startRedisAndConnect(ip string, port int, log *logger.Logger) (*myredis.RedisClient, error) {
	startScript := filepath.Join(consts.UsrLocal, "redis", "bin", "start-redis.sh")
	log.Info("su %s -c \"%s\" 2>/dev/null",
		consts.MysqlAaccount, startScript+" "+strconv.Itoa(port))
	_, err := util.RunLocalCmd("su",
		[]string{consts.MysqlAaccount, "-c", startScript + " " + strconv.Itoa(port) + " 2>/dev/null"},
		"", nil, 10*time.Minute)
	if err != nil {
		return nil, err
	}
	addr := fmt.Sprintf("%s:%d", ip, port)
	cli, err := connectLocalRedis(addr, port, 10*time.Second)
	if err != nil && strings.Contains(err.Error(), "LOADING Redis is loading") {
		log.Warn("redis:%s conn warn,err:%v", addr, err)
		err = nil
	}
	if err != nil {
		return cli, err
	}
	if cli == nil {
		err = fmt.Errorf("redis(%s) started but got no client,cannot verify repl state after restart", addr)
		log.Error("%s", err)
		return nil, err
	}
	log.Info("start redis instance(%s:%d) success", ip, port)
	return cli, nil
}

// startRedisAndWaitRepl 调 start-redis.sh 拉起实例, 连上后钉死复制状态.
//
// 返回已连上的 client (失败时也可能非 nil: 进程起来了但同步还没好).
func startRedisAndWaitRepl(ip string, port int, clusterType string, expect replSnapshot, metaRole string,
	timeout time.Duration, log *logger.Logger) (*myredis.RedisClient, error) {
	cli, err := startRedisAndConnect(ip, port, log)
	if err != nil {
		return cli, err
	}
	if err = settleReplication(cli, clusterType, expect, metaRole, timeout, log); err != nil {
		return cli, err
	}
	return cli, nil
}

// backupCacheMasterBeforeStop cache 类型的 master 停机前先 bgsave.
// 这份 rdb 是 master 重启后唯一的数据来源, 存不下来就不该继续停实例.
// 直接按显式 clusterType 判断, 不再发 INFO 探测反推引擎类型.
func backupCacheMasterBeforeStop(role, clusterType, addr string, cli *myredis.RedisClient, log *logger.Logger) error {
	if role != consts.MetaRoleRedisMaster {
		log.Info("redis instance(%s) is not master,skip backup", addr)
		return nil
	}
	if !consts.IsRedisInstanceDbType(clusterType) {
		log.Info("redis instance(%s) cluster_type(%s) is not cache,skip backup", addr, clusterType)
		return nil
	}
	if cli == nil {
		return fmt.Errorf("redis instance(%s) not connected,cannot bgsave before stop", addr)
	}
	log.Info("redis instance(%s) is cache,start bgsave", addr)
	if err := cli.BgSaveAndWaitForFinish(); err != nil {
		log.Error("redis instance(%s) bgsave failed,err:%v", addr, err)
		return err
	}
	return nil
}
