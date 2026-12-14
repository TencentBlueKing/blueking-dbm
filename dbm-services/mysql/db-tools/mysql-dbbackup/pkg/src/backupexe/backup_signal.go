package backupexe

import (
	"os"
	"os/exec"
	"os/signal"
	"sync"
	"syscall"

	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/logger"
)

// backupSignal 当前备份端口自己的退出信号处理，不涉及其他端口的备份任务。
// 收到信号后杀掉备份命令所在的进程组(让 cmd.Wait 返回)，保证恢复 slave 复制的代码能执行。
// 信号可能在备份命令启动前就到达(比如正在执行 stop slave)，这时等命令启动后再杀。
// stop() 之前再来的信号只会被丢弃，不会打断恢复复制；SIGKILL 无法捕获，
// 极端情况下(sql kill -9、机器掉电)sql_thread 仍可能停着没有启动。
type backupSignal struct {
	sig    chan os.Signal
	cmdCh  chan *exec.Cmd
	stopCh chan struct{}
	once   sync.Once
}

// newBackupSignal 注册信号监听。在开始修改复制状态之前调用，defer stop()
func newBackupSignal() *backupSignal {
	bs := &backupSignal{
		sig:    make(chan os.Signal, 1),
		cmdCh:  make(chan *exec.Cmd, 1),
		stopCh: make(chan struct{}),
	}
	signal.Notify(bs.sig, syscall.SIGHUP, syscall.SIGINT, syscall.SIGTERM, syscall.SIGQUIT)
	go func() {
		var sig os.Signal
		select {
		case sig = <-bs.sig:
		case <-bs.stopCh:
			return
		}
		var cmd *exec.Cmd
		select {
		case cmd = <-bs.cmdCh: // 等到命令启动后再杀
		case <-bs.stopCh:
			logger.Log.Warnf("dbbackup got signal %v before backup command started", sig)
			return
		}
		logger.Log.Warnf("dbbackup got signal %v, kill process group %d", sig, cmd.Process.Pid)
		// cmd 配置了 Setpgid，进程组 id 等于主进程 pid。
		// 杀整个进程组，sh -c 起来的多层子进程(mydumper/xtrabackup、流式备份的 nc)才能一起退出
		if err := syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL); err != nil {
			logger.Log.Warnf("kill process group %d failed, err: %s", cmd.Process.Pid, err.Error())
			_ = cmd.Process.Kill()
		}
	}()
	return bs
}

// attach 挂上已经启动的备份命令
func (bs *backupSignal) attach(cmd *exec.Cmd) {
	bs.cmdCh <- cmd
}

// stop 恢复信号的默认处理。要在恢复复制的 defer 之前注册，保证恢复动作执行完之后才恢复
func (bs *backupSignal) stop() {
	bs.once.Do(func() {
		signal.Stop(bs.sig)
		close(bs.stopCh)
	})
}
