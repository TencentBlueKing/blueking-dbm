package redismonitor

import (
	"fmt"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"dbm-services/redis/db-tools/dbmon/config"
	"dbm-services/redis/db-tools/dbmon/models/myredis"
	"dbm-services/redis/db-tools/dbmon/mylog"
	"dbm-services/redis/db-tools/dbmon/pkg/consts"
	"dbm-services/redis/db-tools/dbmon/util"
)

const (
	// predixyCheckRetryTimes predixy 存活检查/连接重试次数
	predixyCheckRetryTimes = 3
	// predixyCheckRetryInterval 连接重试间隔
	predixyCheckRetryInterval = 2 * time.Second
)

// PredixyMonitorTask Predixy monitor task
type PredixyMonitorTask struct {
	baseTask
	proxyCli *myredis.RedisClient `json:"-"`
	Err      error                `json:"-"`
}

// NewPredixyMonitorTask new
func NewPredixyMonitorTask(conf *config.Configuration, serverConf config.ConfServerItem,
	password string) (task *PredixyMonitorTask, err error) {
	task = &PredixyMonitorTask{}
	task.baseTask, err = newBaseTask(conf, serverConf)
	if err != nil {
		return
	}
	return
}

// RunMonitor run
func (task *PredixyMonitorTask) RunMonitor() {
	defer func() {
		if task.proxyCli != nil {
			task.proxyCli.Close()
		}
	}()

	task.RestartWhenConnFail()
	if task.Err != nil {
		return
	}
	return
}

// closeProxyCli 关闭并清理当前连接,避免端口循环间复用旧状态
func (task *PredixyMonitorTask) closeProxyCli() {
	if task.proxyCli != nil {
		task.proxyCli.Close()
		task.proxyCli = nil
	}
	task.Password = ""
	task.Err = nil
}

// checkPortInUseWithRetry 检查端口是否被占用,遇到非 connection refused 的错误时重试,
// 避免瞬时超时被误判为端口未监听
func checkPortInUseWithRetry(ip string, port int) (inUse bool, err error) {
	for i := 0; i < predixyCheckRetryTimes; i++ {
		inUse, err = util.CheckPortIsInUse(ip, strconv.Itoa(port))
		if err == nil {
			return
		}
		if i < predixyCheckRetryTimes-1 {
			time.Sleep(time.Second)
		}
	}
	return
}

// getPredixyProcessInfo 获取 predixy 进程的 pid 及启动时间,用于判断是否真的发生了重启
func getPredixyProcessInfo(port int) string {
	cmdStr := fmt.Sprintf(`ps -eo pid,lstart,args|grep predixy|grep %d|grep predixy.conf|grep -v grep|head -1`, port)
	rst, err := util.RunBashCmd(cmdStr, "", nil, 5*time.Second)
	if err != nil {
		return ""
	}
	return strings.TrimSpace(rst)
}

// tryConnect 提取密码并尝试连接 predixy
func (task *PredixyMonitorTask) tryConnect(proxyPort int, proxyAddr string) bool {
	task.getPassword(proxyPort)
	if task.Err != nil {
		task.Err = fmt.Errorf("predixy(%s) get password failed,err:%s", proxyAddr, task.Err)
		return false
	}
	if task.Password == "" {
		task.Err = fmt.Errorf("predixy(%s) get empty password", proxyAddr)
		return false
	}
	task.proxyCli, task.Err = myredis.NewRedisClientWithTimeout(proxyAddr, task.Password, 0,
		consts.TendisTypeRedisInstance, 5*time.Second)
	if task.Err != nil {
		task.Err = fmt.Errorf("predixy(%s) connect fail,err:%s", proxyAddr, task.Err)
		return false
	}
	task.Err = nil
	return true
}

// connectWithRetry 重试多次连接 predixy,全部失败才判定异常
func (task *PredixyMonitorTask) connectWithRetry(proxyPort int, proxyAddr string) bool {
	for i := 0; i < predixyCheckRetryTimes; i++ {
		if task.tryConnect(proxyPort, proxyAddr) {
			task.Err = nil
			return true
		}
		if i < predixyCheckRetryTimes-1 {
			mylog.Logger.Warn(fmt.Sprintf("predixy(%s) connect attempt %d/%d fail,will retry,err:%v",
				proxyAddr, i+1, predixyCheckRetryTimes, task.Err))
			time.Sleep(predixyCheckRetryInterval)
			continue
		}
		mylog.Logger.Error(fmt.Sprintf("predixy(%s) connect attempt %d/%d fail,err:%v",
			proxyAddr, i+1, predixyCheckRetryTimes, task.Err))
	}
	return false
}

// RestartWhenConnFail 当连接失败时重启Predixy
func (task *PredixyMonitorTask) RestartWhenConnFail() {
	var isPortInUse bool
	var portErr error
	var msg string
	var proxyAddr string
	for _, proxyPort := range task.ServerConf.ServerPorts {
		// 进入下一端口前清理上一端口遗留的连接/密码/错误状态
		task.closeProxyCli()
		task.eventSender.SetInstance(task.ServerConf.ServerIP + ":" + strconv.Itoa(proxyPort))
		proxyAddr = fmt.Sprintf("%s:%d", task.ServerConf.ServerIP, proxyPort)

		isPortInUse, portErr = checkPortInUseWithRetry(task.ServerConf.ServerIP, proxyPort)
		if portErr != nil {
			// 端口状态未知,不能当作端口未监听直接拉起进程
			msg = fmt.Sprintf("predixy(%s) check port in use fail,err:%s", proxyAddr, portErr)
			mylog.Logger.Error(msg)
			task.eventSender.SendWarning(consts.EventPredixyLogin, msg, consts.WarnLevelError, task.ServerConf.ServerIP)
			task.Err = nil
			continue
		}
		if isPortInUse {
			if task.connectWithRetry(proxyPort, proxyAddr) {
				// predixy 正常运行中
				mylog.Logger.Info(fmt.Sprintf("predixy(%s) check alive ok", proxyAddr))
				continue
			}
		}
		// 端口未监听,或端口在监听但重试后仍连接失败
		procInfoBefore := getPredixyProcessInfo(proxyPort)
		startScript := filepath.Join(consts.UsrLocal, "predixy", "bin", "start_predixy.sh")
		if !util.FileExists(startScript) {
			msg = fmt.Sprintf("predixy(%s) connect fail,err:%v,%s not exists??", proxyAddr, task.Err, startScript)
			task.Err = fmt.Errorf("%s", msg)
			mylog.Logger.Error(msg)
			task.eventSender.SendWarning(consts.EventPredixyLogin, msg,
				consts.WarnLevelError, task.ServerConf.ServerIP)
			return
		}
		startCmd := []string{startScript, strconv.Itoa(proxyPort)}
		mylog.Logger.Info(strings.Join(startCmd, " "))
		_, runErr := util.RunLocalCmd(startCmd[0], startCmd[1:], "", nil, 10*time.Second)
		if runErr != nil {
			msg = fmt.Sprintf("predixy(%s) connect fail,restart fail,err:%v", proxyAddr, runErr)
			task.Err = fmt.Errorf("%s", msg)
			mylog.Logger.Error(msg)
			task.eventSender.SendWarning(consts.EventPredixyLogin, msg, consts.WarnLevelError, task.ServerConf.ServerIP)
			return
		}
		if !task.connectWithRetry(proxyPort, proxyAddr) {
			// Predixy 重启失败
			msg = fmt.Sprintf("predixy(%s) restart but still connect fail,err:%v", proxyAddr, task.Err)
			task.Err = fmt.Errorf("%s", msg)
			mylog.Logger.Error(msg)
			task.eventSender.SendWarning(consts.EventPredixyLogin, msg, consts.WarnLevelError, task.ServerConf.ServerIP)
			return
		}
		procInfoAfter := getPredixyProcessInfo(proxyPort)
		if procInfoBefore == procInfoAfter {
			// 进程 pid/启动时间没有变化,说明 start_predixy.sh 未真正重启 predixy(可能只是幂等空跑)
			mylog.Logger.Warn(fmt.Sprintf(
				"predixy(%s) connect recovered, but process not restarted(proc unchanged:%q),skip restart warning",
				proxyAddr, procInfoAfter))
			continue
		}
		msg = fmt.Sprintf("predixy(%s) restart and connect success", proxyAddr)
		mylog.Logger.Warn(msg)
		task.eventSender.SendWarning(consts.EventPredixyRestart, msg, consts.WarnLevelWarning, task.ServerConf.ServerIP)
	}
}
