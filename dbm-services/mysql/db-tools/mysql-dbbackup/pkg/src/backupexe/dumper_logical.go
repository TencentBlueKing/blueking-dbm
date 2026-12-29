/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package backupexe

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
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

// LogicalDumper TODO
type LogicalDumper struct {
	cnf             *config.BackupConfig
	dbbackupHome    string
	backupStartTime time.Time
	backupEndTime   time.Time
	// skipTriggers 实例上没有触发器，跳过 --triggers（由 BackupRunner 统一检测）
	skipTriggers bool
	// mysqlVersion select version() 原始值
	mysqlVersion string
	// noLocks slave 上备份前 stop sql_thread，mydumper 不检查慢查询、不获取锁
	noLocks bool
	// tmpSlaveSingleSqlThread 多线程复制的 slave，备份期间临时改成单线程复制，保证 metadata 里的 slave 位点准确
	tmpSlaveSingleSqlThread bool
	// slaveStatus 备份开始前的 show slave status，用于修正 backup_consistent_time
	slaveStatus *mysqlcomm.SlaveStatus
}

func (l *LogicalDumper) initConfig(mysqlVerStr string, logBinDisabled bool) error {
	if l.cnf == nil {
		return errors.New("logical dumper params is nil")
	}
	if cmdPath, err := os.Executable(); err != nil {
		return err
	} else {
		l.dbbackupHome = filepath.Dir(cmdPath)
	}
	l.mysqlVersion = mysqlVerStr

	isSlave := strings.ToLower(l.cnf.Public.MysqlRole) == cst.RoleSlave
	method, err := l.cnf.Public.GetSlaveConsistencyMethod()
	if err != nil {
		return err
	}
	switch method {
	case cst.SlaveConsistencyStopSqlThreadFromBeginning:
		if isSlave {
			logger.Log.Infof("will stop slave sql_thread until backup finished, and mydumper will not check long query or lock tables")
			l.noLocks = true
		} else {
			logger.Log.Warnf("Public.SlaveConsistencyMethod=%s is ignored for role=%s",
				method, l.cnf.Public.MysqlRole)
		}
	case cst.SlaveConsistencySingleSqlThread, cst.SlaveConsistencySingleSqlThreadOnDemand:
		// 不备份数据时 mydumper 不加锁(NO_LOCK)，位点本身就不保证和数据一致，不需要改复制模式
		if isSlave && l.cnf.Public.IfBackupData() {
			if err := l.initSlaveSingleSqlThread(method); err != nil {
				return err
			}
		}
	case cst.SlaveConsistencyStopSqlThread:
		// 依赖 xtrabackup --safe-slave-backup，mydumper 没有对应机制
		logger.Log.Infof("Public.SlaveConsistencyMethod=%s is only used by xtrabackup, ignore it for mydumper", method)
	}

	BackupTool = cst.ToolMydumper
	return nil
}

// initSlaveSingleSqlThread 多线程复制的 slave，按 SlaveConsistencyMethod 决定备份期间是否临时改成单线程复制
// mydumper 在 FTWRL 下读取 show slave status，多线程复制时 Exec_Master_Log_Pos 可能落后于快照里的数据
func (l *LogicalDumper) initSlaveSingleSqlThread(method string) error {
	db, err := mysqlconn.InitConn(&l.cnf.Public)
	if err != nil {
		return err
	}
	defer func() {
		_ = db.Close()
	}()
	if needTmpSlaveSingleSqlThread(method, db, l.mysqlVersion) {
		logger.Log.Infof("will set slave_parallel_workers=0 temporary for slave backup")
		l.tmpSlaveSingleSqlThread = true
	}
	return nil
}

// buildArgs 生成 mydumper 的命令行参数
func (l *LogicalDumper) buildArgs() ([]string, error) {
	binPath := filepath.Join(l.dbbackupHome, "/bin/mydumper")
	args := []string{
		"-h", l.cnf.Public.MysqlHost,
		"-P", strconv.Itoa(l.cnf.Public.MysqlPort),
		"-u", l.cnf.Public.MysqlUser,
		fmt.Sprintf("--password=%s", cmutil.ShellQuote(l.cnf.Public.MysqlPasswd)),
		"-o", filepath.Join(l.cnf.Public.BackupDir, l.cnf.Public.TargetName()),
		fmt.Sprintf("--chunk-filesize=%d", l.cnf.LogicalBackup.ChunkFilesize),
		fmt.Sprintf("--threads=%d", l.cnf.LogicalBackup.Threads),
		// "--disk-limits=1GB:5GB",
	}
	if ok, _ := MydumperHasOption(binPath, "--default-character-set", "latin1"); ok {
		args = append(args,
			fmt.Sprintf("--set-names=utf8,%s", l.cnf.Public.MysqlCharset),
			fmt.Sprintf("--default-character-set=utf8,%s", l.cnf.Public.MysqlCharset))
	} else {
		// --schema-set-names=utf8 内部定制参数
		args = append(args,
			"--set-names", l.cnf.Public.MysqlCharset)
	}
	if ok, _ := MydumperHasOption(binPath, "--source-data"); ok {
		args = append(args, "--source-data", "--replica-data")
	}
	if !l.noLocks {
		args = append(args,
			"--long-query-retry-interval=10",
			fmt.Sprintf("--long-query-retries=%d", l.cnf.LogicalBackup.FlushRetryCount))
	}

	if l.noLocks { // 不获取锁
		if ok, _ := MydumperHasOption(binPath, "--sync-thread-lock-mode", "NO_LOCK"); ok {
			// no-locks 会默认强制 --trx-tables=1，当遇到非事务表时，会打个 warning，不会报错
			args = append(args, "--sync-thread-lock-mode=NO_LOCK")
		} else {
			args = append(args, "--no-locks")
		}
	} else if !l.cnf.Public.IfBackupData() { // 如果不备份数据，不加 lock 了
		if ok, _ := MydumperHasOption(binPath, "--sync-thread-lock-mode", "NO_LOCK"); ok {
			args = append(args, "--trx-tables=0 --sync-thread-lock-mode=NO_LOCK") //NO_LOCK
		} else {
			// mydumper 废弃的参数没有移除，只是报个 deprecated ERROR (不理解!!)
			// CRITICAL **: --no-locks is deprecated use --sync-thread-lock-mode instead
			args = append(args, "--no-locks") //--trx-tables=0
		}
	} else if *l.cnf.LogicalBackup.TrxConsistencyOnly { // nil is true
		if ok, _ := MydumperHasOption(binPath, "--trx-tables"); ok {
			// --trx-tables 与 --trx-consistency-only 不是等价替换的
			args = append(args, "--trx-tables=0 --sync-thread-lock-mode=FTWRL")
		} else {
			args = append(args, "--trx-consistency-only")
		}
	} else {
		if ok, _ := MydumperHasOption(binPath, "--sync-thread-lock-mode", "NO_LOCK"); ok {
			args = append(args, "--trx-tables=0 --sync-thread-lock-mode=NO_LOCK") //--trx-tables=0
		}
	}

	if !l.noLocks {
		if l.cnf.Public.KillLongQueryTime > 0 {
			args = append(args, "--kill-long-queries",
				fmt.Sprintf("--long-query-guard=%d", l.cnf.Public.KillLongQueryTime))
		} else {
			if l.cnf.Public.FtwrlWaitTimeout > 0 {
				args = append(args, fmt.Sprintf("--long-query-guard=%d", l.cnf.Public.FtwrlWaitTimeout))
			} else {
				args = append(args, "--long-query-guard=999999") // 不退出
			}
		}
	}
	if !l.noLocks && l.cnf.Public.AcquireLockWaitTimeout > 0 {
		if ok, _ := MydumperHasOption(binPath, "--lock-wait-timeout", "1"); ok {
			args = append(args, fmt.Sprintf("--lock-wait-timeout=%d", l.cnf.Public.AcquireLockWaitTimeout))
		} else {
			logger.Log.Warn("mydumper has no option. ignore", "--lock-wait-timeout")
		}
	}
	if !l.cnf.LogicalBackup.DisableCompress {
		args = append(args, "--compress")
	}
	if l.cnf.LogicalBackup.DefaultsFile != "" {
		args = append(args, []string{
			fmt.Sprintf("--defaults-file=%s", l.cnf.LogicalBackup.DefaultsFile),
		}...)
	}
	if tableFilter, err := l.cnf.LogicalBackup.BuildArgsTableFilterForMydumper(); err != nil {
		return nil, err
	} else {
		args = append(args, tableFilter...)
	}

	if l.cnf.Public.DataSchemaGrant == "" {
		// 目前不支持这个路径，DataSchemaGrant 必填
		if l.cnf.LogicalBackup.NoData {
			args = append(args, "--no-data")
		}
		if l.cnf.LogicalBackup.NoSchemas {
			args = append(args, "--no-schemas")
		}
		if l.cnf.LogicalBackup.Events == nil || *l.cnf.LogicalBackup.Events {
			args = append(args, "--events")
		}
		if l.cnf.LogicalBackup.Routines == nil || *l.cnf.LogicalBackup.Routines {
			args = append(args, "--routines")
		}
		if l.cnf.LogicalBackup.Triggers == nil || *l.cnf.LogicalBackup.Triggers { // 明确要备份 triggers了，加选项
			args = append(args, "--triggers")
		}
		if l.cnf.LogicalBackup.InsertMode == "replace" {
			args = append(args, "--replace")
		} else if l.cnf.LogicalBackup.InsertMode == "insert_ignore" {
			args = append(args, "--insert-ignore")
		}
	} else {
		if l.cnf.Public.IfBackupSchema() && !l.cnf.Public.IfBackupData() {
			args = append(args, "--no-data", "--events", "--routines")
		} else if !l.cnf.Public.IfBackupSchema() && l.cnf.Public.IfBackupData() {
			args = append(args, "--no-schemas", "--no-views")
		} else if l.cnf.Public.IfBackupSchema() && l.cnf.Public.IfBackupData() {
			args = append(args, "--events", "--routines")
		}
		if l.cnf.LogicalBackup.Triggers == nil {
			// 自适应是否加 --triggers
			if l.cnf.Public.IfBackupSchema() && !l.skipTriggers {
				// mydumper do not dump triggers by default
				args = append(args, "--triggers")
			}
		} else if *l.cnf.LogicalBackup.Triggers {
			// 明确要备份 triggers了，加选项
			args = append(args, "--triggers")
		}
	}
	if l.cnf.LogicalBackup.ExtraOpt != "" {
		extraArgs, err := shellwords.Parse(l.cnf.LogicalBackup.ExtraOpt)
		if err != nil {
			return nil, errors.Wrapf(err, "parse LogicalBackup.ExtraOpt: %s", l.cnf.LogicalBackup.ExtraOpt)
		}
		args = append(args, extraArgs...)
	}
	return args, nil
}

func (l *LogicalDumper) Execute(ctx context.Context) error {
	if err := l.execute(ctx); err != nil {
		return err
	}
	return nil
}

// Execute execute dumping backup with logical backup tool
// execute 里面只保持最小的备份命令开始和结束，前后不要涉及耗时操作
func (l *LogicalDumper) execute(ctx context.Context) error {
	l.backupStartTime = time.Now()
	defer func() {
		l.backupEndTime = time.Now()
	}()

	binPath := filepath.Join(l.dbbackupHome, "/bin/mydumper")
	args, err := l.buildArgs()
	if err != nil {
		return err
	}

	// 备份期间收到退出信号时杀掉 mydumper，保证下面改过的复制状态能恢复。
	// 放在 stop slave、改 slave_parallel_workers 前面，因为 stop slave 要等当前事务回放完才返回
	backupSig := newBackupSignal()
	defer backupSig.stop()

	// 备份命令退出后要立即调用，所以定义在 if 外面；未启用时为 nil，不会调用
	var restoreSlaveParallelWorkers func()
	if l.tmpSlaveSingleSqlThread {
		restoreSlaveParallelWorkers, err = slaveSingleSqlThreadForBackup(&l.cnf.Public, l.mysqlVersion)
		if err != nil {
			logger.Log.Error("set slave single sql thread for backup failed: ", err)
			return err
		}
		defer restoreSlaveParallelWorkers()
	}

	var startSqlThread func()
	if l.noLocks {
		startSqlThread, err = stopSlaveSqlThreadForBackup(&l.cnf.Public, l.mysqlVersion)
		if err != nil {
			logger.Log.Error("stop slave sql_thread for backup failed: ", err)
			return err
		}
		defer startSqlThread()
	}

	var cmd *exec.Cmd
	cmd = exec.CommandContext(ctx, "sh", "-c", fmt.Sprintf(`%s %s`, binPath, strings.Join(args, " ")))
	logger.Log.Info("logical dump command: ", cmd.String())

	mydumperLogFile := filepath.Join(logger.GetLogDir(),
		fmt.Sprintf("mydumper_%d_%d.log", l.cnf.Public.MysqlPort, int(time.Now().Weekday())))
	outFile, err := os.OpenFile(mydumperLogFile, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0644)
	if err != nil {
		logger.Log.Error("create log file failed: ", err)
		return err
	}
	defer func() {
		_ = outFile.Close()
	}()

	cmd.Stdout = outFile
	cmd.Stderr = outFile

	// mydumper 是通过 sh -c 启动的，放在独立的进程组里，收到退出信号时把整个进程组杀掉
	cmd.SysProcAttr = &syscall.SysProcAttr{
		Setpgid: true,
	}
	if err = cmd.Start(); err != nil {
		return err
	}
	backupSig.attach(cmd)

	err = cmd.Wait()
	// mydumper 已经退出，位点已经写进 metadata，立即恢复复制。不必等后面的完整性检查、文件改写做完
	// 恢复函数重复调用是安全的
	if l.tmpSlaveSingleSqlThread {
		restoreSlaveParallelWorkers()
	}
	if l.noLocks {
		startSqlThread()
	}
	if err != nil {
		// mydumper 的错误信息要从头往后看，看最近的日志因为多线程的原因，不准确
		errStrPrefix := fmt.Sprintf("head 5 error from %s", mydumperLogFile)
		errStrDetail, _ := cmutil.NewGrepLines(mydumperLogFile, true, true).
			MatchWords([]string{"ERROR", "CRITICAL", "fatal", "No such file"}, 5)
		if len(errStrDetail) > 0 {
			logger.Log.Info(errStrPrefix)
			logger.Log.Error(errStrDetail)
		} else {
			logger.Log.Warn("can not find more detail error message from ", mydumperLogFile)
		}
		logger.Log.Error("run logical backup failed ", err, l.cnf.Public.MysqlPort)
		return errors.WithMessagef(err, fmt.Sprintf("%s\n%s", errStrPrefix, errStrDetail))
	}
	// check the integrity of backup
	integrityErr := util.CheckIntegrity(&l.cnf.Public)
	if integrityErr != nil {
		logger.Log.Error("Failed to check the integrity of backup, error: ", integrityErr)
		return integrityErr
	}
	if err = l.RewriteInfodbaSchema(); err != nil {
		logger.Log.Warn("rewrite infodba_schema backup files failed, ignore: ", err)
	}
	return nil
}

// PrepareBackupMetaInfo prepare the backup result of Logical Backup
// mydumper 备份完成后，解析 metadata 文件
func (l *LogicalDumper) PrepareBackupMetaInfo(cnf *config.BackupConfig, metaInfo *dbareport.IndexContent) error {
	metaFileName := filepath.Join(cnf.Public.BackupDir, cnf.Public.TargetName(), "metadata")
	metadata, err := parseMydumperMetadataV2(metaFileName)
	if err != nil {
		return errors.WithMessage(err, "parse mydumper metadata")
	}
	logger.Log.Infof("metadata file:%+v", metadata)
	metaInfo.BackupBeginTime, err = time.ParseInLocation(cst.MydumperTimeLayout, metadata.DumpStarted, time.Local)
	if err != nil {
		return errors.Wrapf(err, "parse BackupBeginTime %s", metadata.DumpStarted)
	}
	metaInfo.BackupEndTime, err = time.ParseInLocation(cst.MydumperTimeLayout, metadata.DumpFinished, time.Local)
	if err != nil {
		return errors.Wrapf(err, "parse BackupEndTime %s", metadata.DumpFinished)
	}
	metaInfo.BackupConsistentTime = metaInfo.BackupBeginTime // 逻辑备份开始时间认为是一致性位点时间
	fixConsistentTimeBySlaveDelay(cnf, metaInfo, l.slaveStatus)
	metaInfo.BinlogInfo.ShowMasterStatus = &dbareport.StatusInfo{
		BinlogFile: metadata.MasterStatus["source_log_file"],
		BinlogPos:  metadata.MasterStatus["source_log_pos"],
		Gtid:       metadata.MasterStatus["executed_gtid_set"],
		MasterHost: cnf.Public.MysqlHost, // use backup_host as local binlog file_pos host
		MasterPort: cast.ToInt(cnf.Public.MysqlPort),
	}
	if strings.ToLower(cnf.Public.MysqlRole) == cst.RoleSlave && metadata.SlaveStatus["relay_master_log_file"] != "" {
		metaInfo.BinlogInfo.ShowSlaveStatus = &dbareport.StatusInfo{
			BinlogFile: metadata.SlaveStatus["relay_master_log_file"],
			BinlogPos:  metadata.SlaveStatus["exec_master_log_pos"],
			Gtid:       metadata.SlaveStatus["executed_gtid_set"],
			MasterHost: metadata.SlaveStatus["master_host"],
			MasterPort: cast.ToInt(metadata.SlaveStatus["master_port"]),
		}
	}
	metaInfo.JudgeBackupMethod(cnf)
	metaInfo.JudgeLogicalFilter(cnf)
	return nil
}

// MydumperHasOption check mydumper has --xxx or not
// example: ./mydumper --help --lock-wait-timeout 1
func MydumperHasOption(bin string, option ...string) (bool, error) {
	// --help 在前/后 无所谓
	cmdArgs := []string{bin, "--help"}
	cmdArgs = append(cmdArgs, option...)
	_, cmdStderr, err := cmutil.ExecCommand(false, "", cmdArgs[0], cmdArgs[1:]...)
	if err == nil {
		return true, nil
	}
	if strings.Contains(cmdStderr, "Unknown option") {
		return false, nil
	}
	return false, err
}
