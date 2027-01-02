package backupexe

import (
	"database/sql"
	"sync"

	"github.com/pkg/errors"
	"github.com/spf13/cast"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/config"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/cst"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/logger"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/mysqlconn"
)

// slaveIsMultiThread 查询是否为多线程复制(slave_parallel_workers > 0)，查询失败(如 1193 Unknown system variable)时为 false
// 多线程复制时，show slave status 的 Exec_Master_Log_Pos 是 checkpoint 低水位，提交之间还可能有空洞，
// 备份记录的 slave binlog file/pos 可能落后于数据：xtrabackup --slave-info 在未开启 gtid 时直接报错，mydumper 不报错但写入的位点可能不准
// 开启 gtid 也一样：gtid set 是准确的，但 file/pos 仍然可能不准，恢复时只要用了 file/pos 就可能不一致，所以不区分是否开启 gtid
// 只判断复制参数，是否为 slave 角色由调用方判断
func slaveIsMultiThread(db *sql.DB, mysqlVersion string) bool {
	varSlaveParallelWorkers, err := mysqlconn.GetSingleGlobalVar("slave_parallel_workers", db, mysqlVersion)
	if err != nil {
		logger.Log.Infof("fail to query slave_parallel_workers, err:%s", err.Error())
		return false
	}
	return cast.ToInt(varSlaveParallelWorkers) > 0
}

// gtidModeOff 是否明确未开启 gtid。查询不到 gtid_mode(如低版本)时返回 false
func gtidModeOff(db *sql.DB, mysqlVersion string) bool {
	varGtidMode, err := mysqlconn.GetSingleGlobalVar("gtid_mode", db, mysqlVersion)
	if err != nil {
		logger.Log.Infof("fail to query gtid_mode, err:%s", err.Error())
		return false
	}
	return varGtidMode != "" && !cmutil.ToBoolExt(varGtidMode)
}

// needTmpSlaveSingleSqlThread 根据 SlaveConsistencyMethod 判断 slave 备份期间是否需要临时改成单线程复制
// 是否为 slave 角色由调用方判断，method 是 Public.GetSlaveConsistencyMethod 归一化后的值
//
//	single_sql_thread_on_mts: 多线程复制时
//	single_sql_thread_on_demand: 多线程复制且未开启 gtid 时
func needTmpSlaveSingleSqlThread(method string, db *sql.DB, mysqlVersion string) bool {
	switch method {
	case cst.SlaveConsistencySingleSqlThread:
		return slaveIsMultiThread(db, mysqlVersion)
	case cst.SlaveConsistencySingleSqlThreadOnDemand:
		if !slaveIsMultiThread(db, mysqlVersion) {
			return false
		}
		if !gtidModeOff(db, mysqlVersion) {
			logger.Log.Infof("Public.SlaveConsistencyMethod=%s: multi-threaded slave with gtid on, "+
				"will not change slave_parallel_workers", method)
			return false
		}
		return true
	default:
		return false
	}
}

// slaveSingleSqlThreadForBackup 备份期间临时把 slave_parallel_workers 改成 0，返回备份结束(成功/失败)后需要调用的恢复函数
// 每次备份只负责恢复自己做的修改。返回的恢复函数重复调用是安全的，只会恢复一次
func slaveSingleSqlThreadForBackup(cnf *config.Public, mysqlVersion string) (restoreAfterBackup func(), err error) {
	db, err := mysqlconn.InitConn(cnf)
	if err != nil {
		return nil, err
	}
	originVal, err := mysqlconn.GetSingleGlobalVar("slave_parallel_workers", db, mysqlVersion)
	if err != nil {
		_ = db.Close()
		return nil, errors.WithMessage(err, "get global slave_parallel_workers")
	}
	// slave_parallel_workers 在 sql_thread 运行时修改不会生效，需要 stop/start sql_thread
	if err := mysqlconn.SetGlobalAndRestartSqlThread("slave_parallel_workers", "0", db, mysqlVersion); err != nil {
		_ = db.Close()
		return nil, errors.WithMessage(err, "set global slave_parallel_workers=0")
	}
	logger.Log.Infof("will set global slave_parallel_workers=%s after backup finished", originVal)
	var restoreOnce sync.Once
	return func() {
		// 调用方可能在备份命令退出后立即调用一次，退出函数时 defer 再调用一次，这里保证只恢复一次
		restoreOnce.Do(func() {
			defer func() {
				_ = db.Close()
			}()
			if err := mysqlconn.SetGlobalAndRestartSqlThread("slave_parallel_workers", originVal, db, mysqlVersion); err != nil {
				logger.Log.Errorf("set global slave_parallel_workers=%s failed, err: %s", originVal, err.Error())
			} else {
				logger.Log.Infof("set global slave_parallel_workers=%s after backup for %d", originVal, cnf.MysqlPort)
			}
		})
	}, nil
}

// stopSlaveSqlThreadForBackup 在备份开始前 stop slave sql_thread，返回备份结束(成功/失败)后需要调用的恢复函数
// sql_thread 原本没有运行时，不会去 stop，返回的恢复函数也不会启动它
func stopSlaveSqlThreadForBackup(cnf *config.Public, mysqlVersion string) (startAfterBackup func(), err error) {
	db, err := mysqlconn.InitConn(cnf)
	if err != nil {
		return nil, err
	}
	sqlThreadRunning, err := mysqlconn.IsSlaveSqlThreadRunning(db, mysqlVersion)
	if err != nil {
		// 查不到 sql_thread 状态(比如角色配的是 slave 但实际没有复制关系)时不能继续：
		// 本函数的前提是备份期间 sql_thread 停止，状态不明时继续备份会得到不一致的备份
		_ = db.Close()
		return nil, errors.WithMessagef(err,
			"Public.SlaveConsistencyMethod=%s requires slave sql_thread status, but get it failed for %d, "+
				"check whether this instance is a slave", cst.SlaveConsistencyStopSqlThreadFromBeginning, cnf.MysqlPort)
	}
	if !sqlThreadRunning {
		_ = db.Close()
		logger.Log.Infof("slave sql_thread is not running, will not start it after backup")
		return func() {}, nil
	}
	if err := mysqlconn.StopSlaveThreads(false, true, db, mysqlVersion); err != nil {
		_ = db.Close()
		return nil, errors.WithMessage(err, "stop slave sql_thread before backup")
	}
	logger.Log.Infof("slave sql_thread is stopped before backup for %d", cnf.MysqlPort)
	var startOnce sync.Once
	return func() {
		// 调用方可能在备份命令退出后立即调用一次，退出函数时 defer 再调用一次，这里保证只启动一次
		startOnce.Do(func() {
			defer func() {
				_ = db.Close()
			}()
			if err := mysqlconn.StartSlaveThreads(false, true, db, mysqlVersion); err != nil {
				logger.Log.Errorf("start slave sql_thread after backup failed, err: %s", err.Error())
			} else {
				logger.Log.Infof("slave sql_thread is started after backup for %d", cnf.MysqlPort)
			}
		})
	}, nil
}

// restoreSlaveSqlThreadAfterBackup 用于 xtrabackup --safe-slave-backup 模式：sql_thread 由 xtrabackup 自己 stop/start，
// 一旦 xtrabackup 被强杀(退出信号、超时)，sql_thread 可能停着没有启动。
// 备份前记录状态，返回的函数在备份结束后调用：备份前在运行、结束后变成停止时，把它启动起来。
// 备份前就是停止状态的不处理，避免把 DBA 主动停掉的复制启动起来。
func restoreSlaveSqlThreadAfterBackup(cnf *config.Public, mysqlVersion string) func() {
	wasRunning, err := slaveSqlThreadRunning(cnf, mysqlVersion)
	if err != nil {
		// 状态不明时不去动 sql_thread，只打日志
		logger.Log.Warnf("get slave sql_thread status before backup for %d failed, will not check it after backup, err: %s",
			cnf.MysqlPort, err.Error())
		return func() {}
	}
	if !wasRunning {
		return func() {}
	}
	return func() {
		running, err := slaveSqlThreadRunning(cnf, mysqlVersion)
		if err != nil {
			logger.Log.Errorf("get slave sql_thread status after backup for %d failed, err: %s",
				cnf.MysqlPort, err.Error())
			return
		}
		if running {
			return
		}
		// 备份期间重新建连接，避免长备份期间连接被 wait_timeout 断开
		db, err := mysqlconn.InitConn(cnf)
		if err != nil {
			logger.Log.Errorf("init conn to start slave sql_thread for %d failed, err: %s", cnf.MysqlPort, err.Error())
			return
		}
		defer func() {
			_ = db.Close()
		}()
		logger.Log.Warnf("slave sql_thread for %d is stopped after backup, start it, "+
			"it was stopped by xtrabackup --safe-slave-backup and not restarted", cnf.MysqlPort)
		if err := mysqlconn.StartSlaveThreads(false, true, db, mysqlVersion); err != nil {
			logger.Log.Errorf("start slave sql_thread after backup for %d failed, err: %s",
				cnf.MysqlPort, err.Error())
		}
	}
}

// slaveSqlThreadRunning 查询 sql_thread 是否在运行，内部维护连接生命周期
func slaveSqlThreadRunning(cnf *config.Public, mysqlVersion string) (bool, error) {
	db, err := mysqlconn.InitConn(cnf)
	if err != nil {
		return false, err
	}
	defer func() {
		_ = db.Close()
	}()
	return mysqlconn.IsSlaveSqlThreadRunning(db, mysqlVersion)
}
