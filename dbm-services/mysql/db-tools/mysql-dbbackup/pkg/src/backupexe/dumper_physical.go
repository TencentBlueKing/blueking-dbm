package backupexe

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"github.com/mattn/go-shellwords"
	"github.com/pkg/errors"
	"github.com/spf13/cast"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/mysqlcomm"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/config"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/cst"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/dbareport"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/logger"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/mysqlconn"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/util"
)

// PhysicalDumper TODO
type PhysicalDumper struct {
	cnf           *config.BackupConfig
	metaInfo      *dbareport.IndexContent
	dbbackupHome  string
	mysqlVersion  string // select version() 原始值
	isOfficial    bool
	innodbCmd     InnodbCommand
	storageEngine string

	// slaveStatus 备份结束后重新获取的 show slave status，用于修正 backup_consistent_time
	slaveStatus             *mysqlcomm.SlaveStatus
	tmpSlaveSingleSqlThread bool
	// safeSlaveBackup 多线程复制且未开启 gtid 的 slave，使用 --safe-slave-backup 备份
	safeSlaveBackup bool
	// stopSqlThreadFromBeginning 备份开始前 stop sql_thread 并保持到备份结束，xtrabackup 使用 --no-lock 不加任何锁
	stopSqlThreadFromBeginning bool
}

func (p *PhysicalDumper) initConfig(mysqlVerStr string, logBinDisabled bool) error {
	if p.cnf == nil {
		return errors.New("logical dumper params is nil")
	}
	if cmdPath, err := os.Executable(); err != nil {
		return err
	} else {
		p.dbbackupHome = filepath.Dir(cmdPath)
	}
	db, err := mysqlconn.InitConn(&p.cnf.Public)
	if err != nil {
		return err
	}
	defer func() {
		_ = db.Close()
	}()
	p.mysqlVersion = mysqlVerStr
	p.isOfficial = util.IsOfficialMysql(mysqlVerStr)
	p.storageEngine, err = mysqlconn.GetStorageEngine(db)
	if err != nil {
		return err
	}
	if !strings.EqualFold(p.storageEngine, "innodb") {
		logger.Log.Error(fmt.Sprintf("This is a unknown StorageEngine: %s", p.storageEngine))
		err := fmt.Errorf("unknown StorageEngine: %s", p.storageEngine)
		return err
	}
	p.storageEngine = strings.ToLower(p.storageEngine)

	consistencyMethod := strings.ToLower(strings.TrimSpace(p.cnf.Public.SlaveConsistencyMethod))
	switch consistencyMethod {
	case "", cst.SlaveConsistencySingleSqlThread, cst.SlaveConsistencyStopSqlThread,
		cst.SlaveConsistencyStopSqlThreadFromBeginning:
	default:
		return fmt.Errorf("unknown Public.SlaveConsistencyMethod %s",
			p.cnf.Public.SlaveConsistencyMethod)
	}

	if strings.ToLower(p.cnf.Public.MysqlRole) == cst.RoleSlave &&
		consistencyMethod == cst.SlaveConsistencyStopSqlThreadFromBeginning {
		// sql_thread 停止后，不加锁的备份在任何复制模式下都是一致的，所以不需要判断是否多线程复制、是否开启 gtid
		if util.MysqlVersionCompare(p.mysqlVersion, "5.6.0") >= 0 {
			logger.Log.Infof("will stop slave sql_thread until backup finished, and backup with --no-lock")
			p.stopSqlThreadFromBeginning = true
		} else {
			logger.Log.Warnf("xtrabackup for mysql %s does not support --no-lock, "+
				"ignore Public.SlaveConsistencyMethod=%s and backup with normal options",
				p.mysqlVersion, consistencyMethod)
		}
	}
	if !p.stopSqlThreadFromBeginning {
		varSlaveParallelWorkers, err := mysqlconn.GetSingleGlobalVar("slave_parallel_workers", db, p.mysqlVersion)
		if err != nil && cmutil.NewMySQLError(err).Code == 1193 { // Unknown system variable
			logger.Log.Infof("fail to query slave_parallel_workers, err:%s", err.Error())
		} else if cast.ToInt(varSlaveParallelWorkers) > 0 &&
			strings.EqualFold(p.cnf.Public.MysqlRole, cst.RoleSlave) {
			varGtidMode, _ := mysqlconn.GetSingleGlobalVar("gtid_mode", db, p.mysqlVersion)
			if varGtidMode != "" && !cmutil.ToBoolExt(varGtidMode) {
				switch consistencyMethod {
				case "", cst.SlaveConsistencySingleSqlThread:
					logger.Log.Infof("will set slave_parallel_workers=0 temporary for slave backup")
					p.tmpSlaveSingleSqlThread = true
				case cst.SlaveConsistencyStopSqlThread:
					logger.Log.Infof("will backup slave with --safe-slave-backup")
					p.safeSlaveBackup = true
				}
			}
			// 如果 gtid_mode=on, 获取一致性位点用 gtid 而不是 position, 能保证数据和 binlog 一致
			// 但要保证 binlog change master 使用 gtid auto_position
		}
	}

	if err := p.innodbCmd.ChooseXtrabackupTool(p.mysqlVersion, p.isOfficial); err != nil {
		return err
	}
	BackupTool = cst.ToolXtrabackup
	return nil
}

// buildArgs 生成 xtrabackup 的命令行参数
func (p *PhysicalDumper) buildArgs() ([]string, error) {
	args := []string{
		fmt.Sprintf("--defaults-file=%s", p.cnf.PhysicalBackup.DefaultsFile),
		fmt.Sprintf("--host=%s", p.cnf.Public.MysqlHost),
		fmt.Sprintf("--port=%d", p.cnf.Public.MysqlPort),
		fmt.Sprintf("--user=%s", p.cnf.Public.MysqlUser),
		fmt.Sprintf("--password=%s", cmutil.ShellQuote(p.cnf.Public.MysqlPasswd)),
		"--compress",
	}
	if p.cnf.PhysicalBackup.Threads > 0 {
		args = append(args, []string{
			fmt.Sprintf("--compress-threads=%d", p.cnf.PhysicalBackup.Threads),
			fmt.Sprintf("--parallel=%d", p.cnf.PhysicalBackup.Threads),
		}...)
	}

	targetPath := filepath.Join(p.cnf.Public.BackupDir, p.cnf.Public.TargetName())
	if util.MysqlVersionCompare(p.mysqlVersion, "5.7.0") < 0 {
		args = append(args, targetPath)
	} else {
		args = append(args, fmt.Sprintf("--target-dir=%s", targetPath), "--backup")
	}
	if util.MysqlVersionCompare(p.mysqlVersion, "5.7.0") > 0 {
		if util.MysqlVersionCompare(p.mysqlVersion, "8.0.0") < 0 { // ver >=5.7 and ver < 8.0
			args = append(args, "--binlog-info=ON")
		}
	}

	// noLock 模式下不加任何锁，lock-ddl 和获取锁的超时参数都不传
	noLock := p.stopSqlThreadFromBeginning
	if noLock {
		args = append(args, "--no-lock")
	}

	if !noLock && p.cnf.Public.KillLongQueryTime > 0 { // all version support
		args = append(args, fmt.Sprintf("--kill-long-queries-timeout=%d", p.cnf.Public.KillLongQueryTime))
	}
	if !noLock && p.cnf.Public.FtwrlWaitTimeout > 0 {
		if util.MysqlVersionCompare(p.mysqlVersion, "5.7.0") >= 0 {
			args = append(args, fmt.Sprintf("--ftwrl-wait-timeout=%d", p.cnf.Public.FtwrlWaitTimeout))
		} else { // 5.5, 5.6
			args = append(args, fmt.Sprintf("--lock-wait-timeout=%d", p.cnf.Public.FtwrlWaitTimeout))
		}
	}
	if !noLock && p.cnf.Public.AcquireLockWaitTimeout > 0 {
		if util.MysqlVersionCompare(p.mysqlVersion, "5.7.0") > 0 {
			args = append(args, fmt.Sprintf("--lock-ddl-timeout=%d", p.cnf.Public.AcquireLockWaitTimeout))
		}
		if util.MysqlVersionCompare(p.mysqlVersion, "8.0.0") >= 0 {
			args = append(args, fmt.Sprintf("--backup-lock-timeout=%d", p.cnf.Public.AcquireLockWaitTimeout))
		}
	}

	if p.cnf.PhysicalBackup.Throttle > 0 && util.MysqlVersionCompare(p.mysqlVersion, "5.7.0") > 0 {
		// 只在 5.7+ 加限速。5.5 限速可能有 bug，导致备份很慢
		args = append(args, fmt.Sprintf("--throttle=%d", p.cnf.PhysicalBackup.Throttle))
		args = append(args, "--log-copy-interval=300")
	}
	if !noLock && p.cnf.PhysicalBackup.LockDDL {
		// will block all ddl and non-innodb dml from the backup beginning
		if util.MysqlVersionCompare(p.mysqlVersion, "5.7.0") >= 0 {
			args = append(args, "--lock-ddl")
		}
	} else if !noLock {
		if util.MysqlVersionCompare(p.mysqlVersion, "8.0.0") >= 0 {
			args = append(args, "--skip-lock-ddl")
		}
	}

	if strings.ToLower(p.cnf.Public.MysqlRole) == cst.RoleSlave {
		// --safe-slave-backup will stop sql_thread
		// 只要有 show slave 就要 --slave-info
		args = append(args, "--slave-info")
		if p.safeSlaveBackup && util.MysqlVersionCompare(p.mysqlVersion, "5.6.0") >= 0 {
			// copy 完物理文件后，获取一致性位点时短时间 stop sql_thread，备份结束后 xtrabackup 会重新启动
			args = append(args, "--safe-slave-backup")
		}
		if p.stopSqlThreadFromBeginning {
			// xtrabackup 要求 --slave-info 与 --no-lock 同时使用时必须带 --safe-slave-backup，否则报错退出
			// sql_thread 已在备份开始前 stop，这里只是满足参数检查
			args = append(args, "--safe-slave-backup")
		}
	}
	if util.MysqlVersionCompare(p.mysqlVersion, "8.0.0") >= 0 {
		if p.isOfficial {
			args = append(args, "--skip-strict")
		}
	} else { // xtrabackup_80 has no this args, and will report errors
		args = append(args, "--no-timestamp", "--lazy-backup-non-innodb", "--wait-last-flush=2")
		args = append(args, fmt.Sprintf("--ibbackup=%s", filepath.Join(p.dbbackupHome, p.innodbCmd.xtrabackupBin)))
	}
	if p.cnf.PhysicalBackup.ExtraOpt != "" {
		extraArgs, err := shellwords.Parse(p.cnf.PhysicalBackup.ExtraOpt)
		if err != nil {
			return nil, errors.Wrapf(err, "parse PhysicalBackup.ExtraOpt: %s", p.cnf.PhysicalBackup.ExtraOpt)
		}
		args = append(args, extraArgs...)
	}
	return args, nil
}

// Execute excute dumping backup with physical backup tool
// 备份结束后重新获取 slave status，用于修正 backup_consistent_time
func (p *PhysicalDumper) Execute(ctx context.Context) error {
	if err := p.execute(ctx); err != nil {
		return err
	}
	// 物理备份的一致性时间接近备份结束时间，要用备份结束时的延迟修正
	// 必须在 execute 返回之后再获取：恢复复制状态(启动 sql_thread)的 defer 在那之前才执行完，
	// stop sql_thread 期间 Seconds_Behind_Master=NULL，拿不到延迟
	// 获取失败时保留 BuildDumper 里备份开始前的那份
	if slaveStatus := showSlaveStatusAfterBackup(&p.cnf.Public, p.mysqlVersion); slaveStatus != nil {
		p.slaveStatus = slaveStatus
	}
	return nil
}

// execute 执行 xtrabackup，返回之前通过 defer 恢复备份期间改动过的复制状态
// execute 里面只保持最小的备份命令开始和结束，前后不要涉及耗时操作
func (p *PhysicalDumper) execute(ctx context.Context) error {
	if p.storageEngine != "innodb" {
		err := fmt.Errorf("%s engine not support", p.storageEngine)
		logger.Log.Error(err.Error())
		return err
	}

	binPath := filepath.Join(p.dbbackupHome, p.innodbCmd.innobackupexBin)
	args, err := p.buildArgs()
	if err != nil {
		return err
	}
	if p.cnf.BackupToRemote.EnableRemote {
		if ncSender, err := checkNcSenderVersion(); err != nil {
			return err
		} else {
			args = append(args, "--stream=xbstream", "|", fmt.Sprintf("%s %s %d",
				ncSender, p.cnf.BackupToRemote.SshHost, p.cnf.BackupToRemote.NcPort))
		}
	}

	// 备份期间收到退出信号时杀掉 xtrabackup，保证下面改过的复制状态能恢复。
	// 放在停复制、改 slave_parallel_workers 前面，因为 stop slave 要等当前事务回放完才返回
	backupSig := newBackupSignal()
	defer backupSig.stop()

	// 这两个选项要在备份前设置，备份结束(成功/失败)后通过 defer 恢复
	if p.tmpSlaveSingleSqlThread {
		restoreSlaveParallelWorkers, err := slaveSingleSqlThreadForBackup(&p.cnf.Public, p.mysqlVersion)
		if err != nil {
			logger.Log.Errorf("set slave single sql thread for backup failed, err: %s", err.Error())
			return err
		}
		defer restoreSlaveParallelWorkers()
	}

	if p.stopSqlThreadFromBeginning {
		startSqlThread, err := stopSlaveSqlThreadForBackup(&p.cnf.Public, p.mysqlVersion)
		if err != nil {
			logger.Log.Errorf("stop slave sql_thread for backup failed, err: %s", err.Error())
			return err
		}
		defer startSqlThread()
	}

	if p.safeSlaveBackup {
		// --safe-slave-backup 模式下 sql_thread 由 xtrabackup 自己 stop/start。
		// xtrabackup 被强杀(退出信号、超时)时来不及启动 sql_thread，备份结束后兜底检查并恢复
		restoreSqlThread := restoreSlaveSqlThreadAfterBackup(&p.cnf.Public, p.mysqlVersion)
		defer restoreSqlThread()
	}

	var cmd *exec.Cmd
	cmd = exec.CommandContext(ctx, "sh", "-c", fmt.Sprintf(`%s %s`, binPath, strings.Join(args, " ")))

	xtrabackupLogFile := filepath.Join(logger.GetLogDir(),
		fmt.Sprintf("xtrabackup_%d_%d.log", p.cnf.Public.MysqlPort, int(time.Now().Weekday())))
	outFile, err := os.OpenFile(xtrabackupLogFile, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0644)
	if err != nil {
		logger.Log.Error("create log file failed: ", err)
		return err
	}
	defer func() {
		_ = outFile.Close()
	}()

	cmd.Stdout = outFile
	cmd.Stderr = outFile // xtrabackup 的运行日志都是打印在 stderr ... unbelievable
	logger.Log.Info("xtrabackup command: ", cmd.String())

	p.metaInfo.BackupBeginTime = cmutil.TimeToSecondPrecision(time.Now())
	defer func() {
		p.metaInfo.BackupEndTime = cmutil.TimeToSecondPrecision(time.Now())
	}()

	// xtrabackup 是通过 sh -c 启动的，放在独立的进程组里，收到退出信号时把整个进程组杀掉
	cmd.SysProcAttr = &syscall.SysProcAttr{
		Setpgid: true,
	}
	if err = cmd.Start(); err != nil {
		return err
	}
	backupSig.attach(cmd)

	err = cmd.Wait()
	if err != nil {
		errStrPrefix := fmt.Sprintf("tail 5 error from %s", xtrabackupLogFile)
		errStrDetail, _ := cmutil.NewGrepLines(xtrabackupLogFile, true, false).
			MatchWords([]string{"ERROR", "fatal", "unknown", "No such file", "Note", "DDLoperation"}, 5)
		if len(errStrDetail) > 0 {
			logger.Log.Info(errStrPrefix)
			logger.Log.Error(errStrDetail)
		} else {
			logger.Log.Warn("tail can not find more detail error message from ", xtrabackupLogFile)
		}
		logger.Log.Error("run physical backup failed: ", err, p.cnf.Public.MysqlPort)
		return errors.WithMessagef(err, fmt.Sprintf("%s\n%s", errStrPrefix, errStrDetail))
	}

	return nil
}

// PrepareBackupMetaInfo prepare the backup result of Physical Backup(innodb)
// xtrabackup备份完成后，解析 xtrabackup_info 等文件
func (p *PhysicalDumper) PrepareBackupMetaInfo(cnf *config.BackupConfig, metaInfo *dbareport.IndexContent) error {
	metaInfo.JudgeBackupMethod(cnf)
	// 物理备份，在 tarball 阶段再获取binlog info

	backupTargetDir := filepath.Join(cnf.Public.BackupDir, cnf.Public.TargetName())
	xtrabackupInfoFileName := filepath.Join(backupTargetDir, "xtrabackup_info")
	xtrabackupTimestampFileName := filepath.Join(backupTargetDir, "xtrabackup_timestamp_info")
	xtrabackupBinlogInfoFileName := filepath.Join(backupTargetDir, "xtrabackup_binlog_info")
	xtrabackupSlaveInfoFileName := filepath.Join(backupTargetDir, "xtrabackup_slave_info")

	tmpFileName := filepath.Join(backupTargetDir, "tmp_dbbackup_go.txt")

	exepath, err := os.Executable()
	if err != nil {
		return err
	}
	exepath = filepath.Dir(exepath)
	qpressPath := filepath.Join(exepath, "bin", "qpress")

	// parse xtrabackup_info
	if err = parseXtraInfo(qpressPath, xtrabackupInfoFileName, tmpFileName, metaInfo); err != nil {
		logger.Log.Warnf("xtrabackup_info file not found, use current time as BackupEndTime, err: %s", err.Error())
	}
	// parse xtrabackup_timestamp_info
	if metaInfo.BackupConsistentTime.IsZero() {
		if err := parseXtraTimestamp(qpressPath, xtrabackupTimestampFileName, tmpFileName, metaInfo); err != nil {
			// 此时刚备份完成，还没有开始打包，这里把当前时间认为是 consistent_time，不完善！
			logger.Log.Warnf("xtrabackup_timestamp_info file not found, "+
				"use current time as Consistent Time, err: %s", err.Error())
			metaInfo.BackupConsistentTime = cmutil.TimeToSecondPrecision(metaInfo.BackupEndTime)
			// 所以这个一致性时间，只是个大概，可能有 1s 左右的误差
		}
	}
	fixConsistentTimeBySlaveDelay(cnf, metaInfo, p.slaveStatus)

	masterStatus := &dbareport.StatusInfo{}
	// parse xtrabackup_binlog_info 本机的 binlog file,pos
	if masterStatus, err = parseXtraBinlogInfo(qpressPath, xtrabackupBinlogInfoFileName, tmpFileName); err != nil {
		logger.Log.Warnf("xtrabackup_binlog_info file not found, "+
			"cannot read binlog position, err: %s", err.Error())
		//return err
	} else {
		if metaInfo.BinlogInfo.ShowMasterStatus == nil {
			metaInfo.BinlogInfo.ShowMasterStatus = &dbareport.StatusInfo{}
		}
		metaInfo.BinlogInfo.ShowMasterStatus = masterStatus
		metaInfo.BinlogInfo.ShowMasterStatus.MasterHost = cnf.Public.MysqlHost
		metaInfo.BinlogInfo.ShowMasterStatus.MasterPort = cnf.Public.MysqlPort
	}

	// parse xtrabackup_slave_info 如果是 slave，获取它的 master file,pos
	if !strings.EqualFold(cnf.Public.MysqlRole, cst.RoleMaster) {
		if slaveStatus, err := parseXtraSlaveInfo(qpressPath, xtrabackupSlaveInfoFileName, tmpFileName); err != nil {
			logger.Log.Warnf("parse xtrabackup_slave_info with error for role=%s %s:%d , err: %s",
				cnf.Public.MysqlRole, cnf.Public.MysqlHost, cnf.Public.MysqlPort, err.Error())
		} else {
			if metaInfo.BinlogInfo.ShowSlaveStatus == nil {
				metaInfo.BinlogInfo.ShowSlaveStatus = &dbareport.StatusInfo{}
			}
			metaInfo.BinlogInfo.ShowSlaveStatus.BinlogFile = slaveStatus.BinlogFile
			metaInfo.BinlogInfo.ShowSlaveStatus.BinlogPos = slaveStatus.BinlogPos
			// 打包阶段(tarball)新建的 PhysicalDumper 没有 slave status，保留 index 文件里已有的 master ip:port
			if p.slaveStatus != nil {
				metaInfo.BinlogInfo.ShowSlaveStatus.MasterHost = p.slaveStatus.MasterHost
				metaInfo.BinlogInfo.ShowSlaveStatus.MasterPort = p.slaveStatus.MasterPort
			}
			if masterStatus != nil {
				metaInfo.BinlogInfo.ShowSlaveStatus.Gtid = masterStatus.Gtid // gtid 是共享的
			}
		}
	}
	if err = os.Remove(tmpFileName); err != nil {
	}
	return nil
}

// checkNcSenderVersion nc 有不同版本的实现，参数不通。这里要区分一下
/*
### nc -> ncat
## receiver
# ncat -l 6666 > aaa
## sender
# cat xxx | ncat --send-only x.x.x.x 6666

### nc -> netcat
## receiver
# netcat -l 6666 > aaa
## sender
# cat xxx | netcat -N x.x.x.x 6666
*/
func checkNcSenderVersion() (netCat string, err error) {
	// nc -N -l x.x.x.x 6666    or    nc --send-only x.x.x.x 6666
	if netCat, err = exec.LookPath("nc"); netCat == "" {
		return "", errors.WithMessage(err, "nc not found in local")
	}

	ncCmd := exec.Command(netCat, "-N", "-h")
	if err = ncCmd.Run(); err == nil {
		netCat = netCat + " -N"
	} else {
		ncCmd = exec.Command("nc", "--send-only", "-h")
		if err = ncCmd.Run(); err == nil {
			netCat = netCat + " --send-only"
		} else {
			return "", errors.WithMessage(err, "nc version not supported")
		}
	}
	return netCat, nil
}
