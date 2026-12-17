package util

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"dbm-services/redis/db-tools/dbactuator/mylog"
	"dbm-services/redis/db-tools/dbactuator/pkg/consts"

	"github.com/gofrs/flock"
)

const (
	// bkDbmonOpLockFile 主机级 bk-dbmon 操作锁文件, 同机多个 dbactuator 进程共享
	bkDbmonOpLockFile = "bk-dbmon-op.lock"
	// bkDbmonOpLockTimeout 等待主机级锁的超时时间
	bkDbmonOpLockTimeout = 2 * time.Minute
	// bkDbmonStartMaxRetry 拉起 bk-dbmon 最大重试次数, 防止并发停止导致刚拉起的进程被 kill
	bkDbmonStartMaxRetry = 3
)

// lockBkDbmonOp 获取主机级 bk-dbmon 操作锁, 避免同机并行子流程/多个 dbactuator 进程
// 同时执行 stop.sh/start.sh 时, stop.sh 误杀另一个任务刚拉起的 bk-dbmon
func lockBkDbmonOp(timeout time.Duration) (unlock func(), err error) {
	unlock = func() {}
	if err = os.MkdirAll(consts.PackageSavePath, 0755); err != nil {
		mylog.Logger.Error("mkdir %s failed,err:%v", consts.PackageSavePath, err)
		return
	}
	lockFile := filepath.Join(consts.PackageSavePath, bkDbmonOpLockFile)
	flockP := flock.New(lockFile, flock.SetPermissions(0666))
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	mylog.Logger.Info("try to lock bk-dbmon op lock file:%s", lockFile)
	locked, lockErr := flockP.TryLockContext(ctx, 200*time.Millisecond)
	if lockErr != nil {
		err = lockErr
		mylog.Logger.Error("try to lock bk-dbmon op lock file:%s failed,err:%v", lockFile, lockErr)
		return
	}
	if !locked {
		err = fmt.Errorf("try to lock %s timeout(%s)", lockFile, timeout)
		mylog.Logger.Error(err.Error())
		return
	}
	mylog.Logger.Info("lock bk-dbmon op lock file:%s success", lockFile)
	return func() {
		if unlockErr := flockP.Unlock(); unlockErr != nil {
			mylog.Logger.Error("unlock bk-dbmon op lock file:%s failed,err:%v", lockFile, unlockErr)
		}
	}, nil
}

// bkDbmonIsRunning 检查本机 bk-dbmon 进程是否存在
func bkDbmonIsRunning() bool {
	cmd := `ps -ef|grep 'bk-dbmon --config'|grep -v grep|grep -v dbactuator|wc -l`
	ret, err := RunBashCmd(cmd, "", nil, 10*time.Second)
	if err != nil {
		mylog.Logger.Error("check bk-dbmon process failed,err:%v", err)
		return false
	}
	num, atoiErr := strconv.Atoi(strings.TrimSpace(ret))
	if atoiErr != nil {
		mylog.Logger.Error("check bk-dbmon process failed,ret:%s,err:%v", ret, atoiErr)
		return false
	}
	return num > 0
}

// StopBkDbmon 停止bk-dbmon
func StopBkDbmon() (err error) {
	unlock, lockErr := lockBkDbmonOp(bkDbmonOpLockTimeout)
	if lockErr != nil {
		// 获取锁失败不阻断停止操作, 仅记录日志
		mylog.Logger.Error("lock bk-dbmon op failed,continue stop bk-dbmon without lock,err:%v", lockErr)
	} else {
		defer unlock()
	}
	if FileExists(consts.BkDbmonBin) {
		stopScript := filepath.Join(consts.BkDbmonPath, "stop.sh")
		stopCmd := fmt.Sprintf("su %s -c '%s'", consts.MysqlAaccount, "sh "+stopScript)
		mylog.Logger.Info(stopCmd)
		_, err = RunLocalCmd("su", []string{consts.MysqlAaccount, "-c", "sh " + stopScript},
			"", nil, 1*time.Minute)
		return
	}
	mylog.Logger.Info(fmt.Sprintf("bk-dbmon not exists"))
	killCmd := `
pid=$(ps aux|grep 'bk-dbmon --config'|grep -v dbactuator|grep -v grep|awk '{print $2}')
if [[ -n $pid ]]
then
kill $pid
fi
`
	mylog.Logger.Info(killCmd)
	_, err = RunBashCmd(killCmd, "", nil, 1*time.Minute)
	return
}

// StartBkDbmon start local bk-dbmon
func StartBkDbmon() (err error) {
	startScript := filepath.Join(consts.BkDbmonPath, "start.sh")
	if !FileExists(startScript) {
		err = fmt.Errorf("%s not exists", startScript)
		mylog.Logger.Error(err.Error())
		return
	}
	unlock, lockErr := lockBkDbmonOp(bkDbmonOpLockTimeout)
	if lockErr != nil {
		// 获取锁失败不阻断启动, 仅记录日志
		mylog.Logger.Error("lock bk-dbmon op failed,continue start bk-dbmon without lock,err:%v", lockErr)
	} else {
		defer unlock()
	}
	startCmd := fmt.Sprintf("su %s -c '%s'", consts.MysqlAaccount, "sh "+startScript)
	for i := 0; i < bkDbmonStartMaxRetry; i++ {
		mylog.Logger.Info("%s (attempt %d/%d)", startCmd, i+1, bkDbmonStartMaxRetry)
		// 同步执行 start.sh: start.sh 内部已用 nohup 拉起 bk-dbmon 并做健康检查;
		// 不使用外层 nohup ... & 是为了拿到真实退出码, 且避免 su 提前退出
		_, err = RunLocalCmd("su", []string{consts.MysqlAaccount, "-c", "sh " + startScript},
			"", nil, 2*time.Minute)
		if err != nil && !strings.Contains(err.Error(), "cmd wait fail") &&
			strings.Contains(err.Error(), "no crontab for") {
			err = nil
		}
		if err == nil && !bkDbmonIsRunning() {
			err = fmt.Errorf("execute %s success, but bk-dbmon process not found", startScript)
		}
		if err == nil {
			return nil
		}
		mylog.Logger.Error("start bk-dbmon attempt %d/%d failed,err:%v", i+1, bkDbmonStartMaxRetry, err)
		if i < bkDbmonStartMaxRetry-1 {
			time.Sleep(2 * time.Second)
		}
	}
	return err
}

// GetRedisDbTypeByPkgName 根据包名推断 dbtype
func GetRedisDbTypeByPkgName(pkgName string) (dbType string) {
	if strings.Contains(pkgName, "tendisplus") {
		dbType = consts.TendisTypeTendisplusInsance
	} else if strings.Contains(pkgName, "2.8.17") && strings.Contains(pkgName, "-rocksdb-") {
		dbType = consts.TendisTypeTendisSSDInsance
	} else {
		dbType = consts.TendisTypeRedisInstance
	}
	return
}

// GetRedisDbTypeByClusterType 根据集群类型推断 dbtype
func GetRedisDbTypeByClusterType(clusterType string) string {
	if consts.IsRedisInstanceDbType(clusterType) {
		return consts.TendisTypeRedisInstance
	} else if consts.IsTendisplusInstanceDbType(clusterType) {
		return consts.TendisTypeTendisplusInsance
	} else if consts.IsTendisSSDInstanceDbType(clusterType) {
		return consts.TendisTypeTendisSSDInsance
	}
	return ""
}

// ClearBackupClientDir TODO
func ClearBackupClientDir() (err error) {
	stmDir := "/data/backup_stm"
	if FileExists(stmDir) {
		cmd := fmt.Sprintf("rm -rf %s", stmDir)
		mylog.Logger.Info(cmd)
		_, err = RunBashCmd(cmd, "", nil, 1*time.Minute)
		if err != nil {
			mylog.Logger.Error(err.Error())
			return
		}
	}
	if FileExists(consts.COSInfoFile) {
		cmd := fmt.Sprintf("rm -rf %s", consts.COSInfoFile)
		mylog.Logger.Info(cmd)
		_, err = RunBashCmd(cmd, "", nil, 1*time.Minute)
		if err != nil {
			mylog.Logger.Error(err.Error())
			return
		}
	}
	return nil
}

// ClearUsrLocalRedis TODO
func ClearUsrLocalRedis(clearTarget bool) (err error) {
	redisSoftLink := filepath.Join(consts.UsrLocal, "redis")
	if !FileExists(redisSoftLink) {
		// 如果 /usr/local/redis 不存在,则不需要清理
		return nil
	}
	realLink, err := os.Readlink(redisSoftLink)
	// 无论/usr/local/redis是好连接 还是 坏连接
	// 都清理 /usr/local/redis
	rmCmd := fmt.Sprintf("rm -rf %s", redisSoftLink)
	mylog.Logger.Info(rmCmd)
	_, err = RunBashCmd(rmCmd, "", nil, 1*time.Minute)
	if err != nil {
		mylog.Logger.Error(err.Error())
		return
	}
	if err == nil && realLink != "" && FileExists(realLink) && clearTarget {
		// 如果 /usr/local/redis 是一个好的软连接,则清理 连接指向的目标目录
		rmCmd := fmt.Sprintf("rm -rf %s", realLink)
		mylog.Logger.Info(rmCmd)
		_, err = RunBashCmd(rmCmd, "", nil, 1*time.Minute)
		if err != nil {
			mylog.Logger.Error(err.Error())
			return
		}
	}
	return nil
}

// ClearUsrLocalTwemproxy TODO
func ClearUsrLocalTwemproxy(clearTarget bool) (err error) {
	twemproxySoftLink := filepath.Join(consts.UsrLocal, "twemproxy")
	if !FileExists(twemproxySoftLink) {
		// 如果 /usr/local/twemproxy 不存在,则不需要清理
		return nil
	}
	realLink, err := os.Readlink(twemproxySoftLink)
	// 无论/usr/local/twemproxy是好连接 还是 坏连接
	// 都清理 /usr/local/twemproxy
	rmCmd := fmt.Sprintf("rm -rf %s", twemproxySoftLink)
	mylog.Logger.Info(rmCmd)
	_, err = RunBashCmd(rmCmd, "", nil, 1*time.Minute)
	if err != nil {
		mylog.Logger.Error(err.Error())
		return
	}
	if err == nil && realLink != "" && FileExists(realLink) && clearTarget {
		// 如果 /usr/local/twemproxy 是一个好的软连接,则清理 连接指向的目标目录
		rmCmd := fmt.Sprintf("rm -rf %s", realLink)
		mylog.Logger.Info(rmCmd)
		_, err = RunBashCmd(rmCmd, "", nil, 1*time.Minute)
		if err != nil {
			mylog.Logger.Error(err.Error())
			return
		}
	}
	return nil
}

// ClearUsrLocalPredixy TODO
func ClearUsrLocalPredixy(clearTarget bool) (err error) {
	predixySoftLink := filepath.Join(consts.UsrLocal, "predixy")
	if !FileExists(predixySoftLink) {
		// 如果 /usr/local/predixy 不存在,则不需要清理
		return nil
	}
	realLink, err := os.Readlink(predixySoftLink)
	// 无论/usr/local/predixy是好连接 还是 坏连接
	// 都清理 /usr/local/predixy
	rmCmd := fmt.Sprintf("rm -rf %s", predixySoftLink)
	mylog.Logger.Info(rmCmd)
	_, err = RunBashCmd(rmCmd, "", nil, 1*time.Minute)
	if err != nil {
		mylog.Logger.Error(err.Error())
		return
	}
	if err == nil && realLink != "" && FileExists(realLink) && clearTarget {
		// 如果 /usr/local/predixy 是一个好的软连接,则清理 连接指向的目标目录
		rmCmd := fmt.Sprintf("rm -rf %s", realLink)
		mylog.Logger.Info(rmCmd)
		_, err = RunBashCmd(rmCmd, "", nil, 1*time.Minute)
		if err != nil {
			mylog.Logger.Error(err.Error())
			return
		}
	}
	return nil
}

// SaveKvToConfigFile 保存key/value到配置文件
func SaveKvToConfigFile(confFile, item, value string) (err error) {
	var ret string
	grepCmd := fmt.Sprintf("grep -iP '^%s' %s|tail -1|awk '{print $2}'", item, confFile)
	mylog.Logger.Info(grepCmd)
	ret, _ = RunBashCmd(grepCmd, "", nil, 10*time.Second)
	ret = strings.TrimPrefix(ret, "\"")
	ret = strings.TrimSuffix(ret, "\"")
	if ret == value {
		// 如果存在,且值正确
		return nil
	}
	if ret == "" || consts.ConfItemWithMultiLines(item) {
		// 如果配置文件中不存在该配置项 或者 该配置项是多行配置项,则直接添加
		echoCmd := fmt.Sprintf("echo '%s %s' >> %s", item, value, confFile)
		mylog.Logger.Info(echoCmd)
		_, err = RunBashCmd(echoCmd, "", nil, 10*time.Second)
		return err
	}
	// 如果存在,但值不对
	// 先删除
	sedCmd := fmt.Sprintf("sed -i -e '/^%s/d' %s", item, confFile)
	mylog.Logger.Info(sedCmd)
	_, err = RunBashCmd(sedCmd, "", nil, 10*time.Second)
	// 再添加
	echoCmd := fmt.Sprintf("echo '%s %s' >> %s", item, value, confFile)
	mylog.Logger.Info(echoCmd)
	_, err = RunBashCmd(echoCmd, "", nil, 10*time.Second)
	return err
}
