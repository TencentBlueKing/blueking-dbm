package backupexe

import (
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/config"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/dbareport"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/logger"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/util"

	"github.com/pkg/errors"
)

// PhysicalLoader this is used to load physical backup
// decompress, apply, recover
type PhysicalLoader struct {
	cnf           *config.PhysicalLoad
	dbbackupHome  string
	mysqlVersion  string
	storageEngine string
	innodbCmd     InnodbCommand
	isOfficial    bool
}

func (p *PhysicalLoader) initConfig(indexContent *dbareport.IndexContent) error {
	if p.cnf == nil {
		return errors.New("physical loader params is nil")
	}
	if cmdPath, err := os.Executable(); err != nil {
		return err
	} else {
		p.dbbackupHome = filepath.Dir(cmdPath)
	}

	p.mysqlVersion = indexContent.MysqlVersion
	p.isOfficial = util.IsOfficialMysql(indexContent.MysqlVersion)
	p.storageEngine = strings.ToLower(indexContent.StorageEngine)
	if err := p.innodbCmd.ChooseXtrabackupTool(p.mysqlVersion, p.isOfficial); err != nil {
		return err
	}
	return nil
}

// Execute excute loading backup with physical backup tool
func (p *PhysicalLoader) Execute() error {
	if p.storageEngine != "innodb" {
		err := fmt.Errorf("%s engine not supported", p.storageEngine)
		logger.Log.Error(err)
		return err
	}

	err := p.decompress()
	if err != nil {
		return err
	}

	err = p.apply()
	if err != nil {
		return err
	}

	err = p.load()
	if err != nil {
		return err
	}

	return nil
}

// decompress todo use qpress command instead
func (p *PhysicalLoader) decompress() error {
	binPath := filepath.Join(p.dbbackupHome, p.innodbCmd.innobackupexBin)
	decompressThreads := p.cnf.Threads
	if runtime.NumCPU() >= 16 {
		decompressThreads = 8
	}
	args := []string{
		"--decompress",
		fmt.Sprintf("--parallel=%d --compress-threads=%d", decompressThreads, decompressThreads),
	}
	if util.MysqlVersionCompare(p.mysqlVersion, "5.7.0") < 0 {
		// xtrabackup <=5.6 没有 removal original 选项
		args = append(args, p.cnf.MysqlLoadDir)
	} else {
		args = append(args, "--remove-original")
		args = append(args, []string{
			fmt.Sprintf("--target-dir=%s", p.cnf.MysqlLoadDir),
		}...)
	}
	if util.MysqlVersionCompare(p.mysqlVersion, "8.0.0") >= 0 && p.isOfficial {
		args = append(args, "--skip-strict")
	}

	// decompress 日志输出到当前目录的 logs/xtrabackup_xx.log
	pwd, _ := os.Getwd()
	logfile := filepath.Join(pwd, "logs", fmt.Sprintf("xtrabackup_%d.log", int(time.Now().Weekday())))
	_ = os.MkdirAll(filepath.Dir(logfile), 0755)
	// decompress 会把正常日志打印到错误输出
	args = append(args, ">>", logfile, "2>&1")
	logger.Log.Info("decompress command:", binPath+" ", strings.Join(args, " "))
	outStr, errStr, err := cmutil.ExecCommand(true, "", binPath, args...)
	if err != nil {
		logger.Log.Error("decompress failed: ", err, errStr)
		// 尝试读取 xtrabackup.log 里 ERROR 关键字
		errStrPrefix := fmt.Sprintf("tail 10 error from %s", logfile)
		errStrDetail, _ := cmutil.NewGrepLines(logfile, true, false).MatchWords(nil, 10)
		if len(errStrDetail) > 0 {
			logger.Log.Info(errStrPrefix)
			logger.Log.Error(errStrDetail)
		} else {
			logger.Log.Warn("tail can not find more detail error message from ", logfile)
		}
		return errors.WithMessagef(err, fmt.Sprintf("%s: %s\n%s", errStr, errStrPrefix, errStrDetail))
	}
	logger.Log.Info("decompress success: ", outStr)
	return nil
}

func (p *PhysicalLoader) apply() error {
	binPath := filepath.Join(p.dbbackupHome, p.innodbCmd.innobackupexBin)

	args := []string{
		fmt.Sprintf("--parallel=%d", p.cnf.Threads), "--use-memory=1GB",
	}
	/*
		xtraVersion := p.innodbCmd.GetXtrabackupVersion()
		if cmutil.MustNewVersion(xtraVersion).LessThan(cmutil.MustNewVersion("8.0.0"))  {
			args = append(args, fmt.Sprintf("--ibbackup=%s", filepath.Join(p.dbbackupHome, p.innodbCmd.xtrabackupBin)))
		}
	*/
	if util.MysqlVersionCompare(p.mysqlVersion, "8.0.0") >= 0 {
		if p.isOfficial {
			args = append(args, "--skip-strict")
		}
	} else {
		args = append(args, fmt.Sprintf("--ibbackup=%s", filepath.Join(p.dbbackupHome, p.innodbCmd.xtrabackupBin)))
	}
	if util.MysqlVersionCompare(p.mysqlVersion, "5.7.0") < 0 {
		args = append(args, "--apply-log")
	} else {
		args = append(args, "--prepare")
	}

	if util.MysqlVersionCompare(p.mysqlVersion, "5.7.0") < 0 {
		args = append(args, p.cnf.MysqlLoadDir)
	} else {
		args = append(args, []string{
			fmt.Sprintf("--target-dir=%s", p.cnf.MysqlLoadDir),
		}...)
	}

	// apply 日志输出到当前目录的 logs/xtrabackup_xx.log
	pwd, _ := os.Getwd()
	logfile := filepath.Join(pwd, "logs", fmt.Sprintf("xtrabackup_%d.log", int(time.Now().Weekday())))
	_ = os.MkdirAll(filepath.Dir(logfile), 0755)

	args = append(args, ">>", logfile, "2>&1")
	logger.Log.Info("physical apply command:", binPath+" ", strings.Join(args, " "))
	outStr, errStr, err := cmutil.ExecCommand(true, "", binPath, args...)
	if err != nil {
		logger.Log.Error("physical apply failed: ", err, errStr)
		// 尝试读取 xtrabackup.log 里 ERROR 关键字
		errStrPrefix := fmt.Sprintf("tail 5 error from %s", logfile)
		errStrDetail, _ := cmutil.NewGrepLines(logfile, true, false).
			MatchWords([]string{"ERROR", "fatal", "No such file", "Note"}, 5)
		if len(errStrDetail) > 0 {
			logger.Log.Info(errStrPrefix)
			logger.Log.Error(errStrDetail)
		} else {
			logger.Log.Warn("tail can not find more detail error message from ", logfile)
		}
		return errors.WithMessagef(err, fmt.Sprintf("%s: %s\n%s", errStr, errStrPrefix, errStrDetail))
	}
	logger.Log.Info("physical apply success: ", outStr)
	return nil
}

// load copy-back or move-back
func (p *PhysicalLoader) load() error {
	binPath := filepath.Join(p.dbbackupHome, p.innodbCmd.innobackupexBin)

	_, _, err := cmutil.ExecCommand(false, "", "sed", "-i", "/^innodb_undo_directory/d",
		p.cnf.DefaultsFile)
	if err != nil {
		logger.Log.Warn("xtrabackup fix innodb_undo_directory for ", p.cnf.DefaultsFile, err)
	}

	args := []string{
		fmt.Sprintf("--defaults-file=%s", p.cnf.DefaultsFile),
	}
	if p.cnf.ExtraOpt != "" {
		args = append(args, p.cnf.ExtraOpt)
	}

	if p.cnf.CopyBack {
		args = append(args, "--copy-back")
	} else {
		args = append(args, "--move-back")
	}

	if util.MysqlVersionCompare(p.mysqlVersion, "8.0.0") >= 0 {
		if p.isOfficial {
			args = append(args, "--skip-strict")
		}
	} else {
		args = append(args, fmt.Sprintf("--ibbackup=%s", filepath.Join(p.dbbackupHome, p.innodbCmd.xtrabackupBin)))
	}
	if util.MysqlVersionCompare(p.mysqlVersion, "5.7.0") < 0 {
		args = append(args, p.cnf.MysqlLoadDir)
	} else {
		args = append(args, []string{
			fmt.Sprintf("--target-dir=%s", p.cnf.MysqlLoadDir),
		}...)
	}

	// ToDo extraopt
	// xtrabackup 日志输出到当前目录的 logs/xtrabackup_xx.log
	pwd, _ := os.Getwd()
	logfile := filepath.Join(pwd, "logs", fmt.Sprintf("xtrabackup_%d.log", int(time.Now().Weekday())))
	_ = os.MkdirAll(filepath.Dir(logfile), 0755)

	args = append(args, ">>", logfile, "2>&1")
	logger.Log.Info("xtrabackup copy/move data command:", binPath, strings.Join(args, " "))
	outStr, errStr, err := cmutil.ExecCommand(true, "", binPath, args...)
	if err != nil {
		logger.Log.Error("xtrabackup copy data failed: ", err, errStr)
		// 尝试读取 xtrabackup.log 里 ERROR 关键字
		errStrPrefix := fmt.Sprintf("tail 5 error from %s", logfile)
		errStrDetail, _ := cmutil.NewGrepLines(logfile, true, false).MatchWords([]string{"ERROR", "fatal"}, 5)
		if len(errStrDetail) > 0 {
			logger.Log.Info(errStrPrefix)
			logger.Log.Error(errStrDetail)
		} else {
			logger.Log.Warn("tail can not find more detail error message from ", logfile)
		}
		return errors.WithMessagef(err, fmt.Sprintf("%s\n%s", errStrPrefix, errStrDetail))
	}
	logger.Log.Info("xtrabackup recover success: ", outStr)
	return nil
}
