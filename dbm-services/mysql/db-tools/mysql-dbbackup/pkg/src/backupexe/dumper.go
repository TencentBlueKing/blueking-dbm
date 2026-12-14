// Package backupexe TODO
package backupexe

import (
	"context"
	"database/sql"
	"fmt"
	"strings"
	"time"

	"github.com/pkg/errors"

	"dbm-services/common/go-pubpkg/mysqlcomm"
	"dbm-services/common/go-pubpkg/validate"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/config"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/cst"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/dbareport"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/logger"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/mysqlconn"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/util"
)

// Dumper TODO
type Dumper interface {
	initConfig(mysqlVersion string, logBinDisabled bool) error
	Execute(ctx context.Context) error
	PrepareBackupMetaInfo(cnf *config.BackupConfig, metaInfo *dbareport.IndexContent) error
}

// slaveDelayThreshold Seconds_Behind_Master 超过这个值才修正一致性时间
const slaveDelayThreshold int64 = 5

// fixConsistentTimeBySlaveDelay 修正 backup_consistent_time
// 在有从库延迟的情况下，从库的备份一致性时间点要减去延迟时间
// 逻辑备份的一致性时间认为是备份开始时间，slaveStatusInfo 传备份开始时的 slave status
// 物理备份的一致性时间接近备份结束时间，slaveStatusInfo 传备份结束时的 slave status
// 在 stop slave 情况下，Seconds_Behind_Master=NULL，无法获取一致性时间，默认不处理
func fixConsistentTimeBySlaveDelay(cnf *config.BackupConfig, metaInfo *dbareport.IndexContent,
	slaveStatusInfo *mysqlcomm.SlaveStatus) {
	if slaveStatusInfo == nil || slaveStatusInfo.MasterHost == "" {
		return
	}
	delaySeconds := slaveStatusInfo.SecondsBehindMaster.Int64 // NULL 时为 0
	if delaySeconds <= slaveDelayThreshold {
		return
	}
	originalConsistentTime := metaInfo.BackupConsistentTime
	metaInfo.BackupConsistentTime = originalConsistentTime.Add(-time.Duration(delaySeconds) * time.Second)
	logger.Log.Infof("backup_consistent_time is fixed for %d by slave delay %ds: [%s] original=[%s]",
		cnf.Public.MysqlPort, delaySeconds, metaInfo.BackupConsistentTime.String(), originalConsistentTime.String())
}

// showSlaveStatusAfterBackup 物理备份结束后重新获取 slave status，用于修正 backup_consistent_time
// 备份已经成功，这里获取失败只告警并返回 nil，不让备份失败
func showSlaveStatusAfterBackup(cnfPublic *config.Public, mysqlVersion string) *mysqlcomm.SlaveStatus {
	db, err := mysqlconn.InitConn(cnfPublic)
	if err != nil {
		logger.Log.Warnf("connect failed, can not get slave status after backup %d: %v",
			cnfPublic.MysqlPort, err)
		return nil
	}
	defer func() {
		_ = db.Close()
	}()
	slaveStatus, err := mysqlconn.ShowMysqlSlaveStatus(db, mysqlVersion)
	if err != nil {
		if !strings.EqualFold(cnfPublic.MysqlRole, cst.RoleMaster) {
			logger.Log.Warnf("show slave status failed after backup %d: %v", cnfPublic.MysqlPort, err)
		}
		return nil
	}
	return slaveStatus
}

// BuildDumper return logical or physical dumper
// Run Execute later
func (r *BackupRunner) BuildDumper(cnf *config.BackupConfig, metaInfo *dbareport.IndexContent, db *sql.DB) (dumper Dumper, err error) {
	if cnf.Public.IfBackupGrantOnly() {
		logger.Log.Infof("only backup grants for %d. set backup-type to logical", cnf.Public.MysqlPort)
		cnf.Public.BackupType = cst.BackupLogical
		dumper = &DumperGrant{
			cnf: cnf,
		}
		return dumper, nil
	}
	storageEngine, err := mysqlconn.GetStorageEngine(db)
	if err != nil {
		return nil, err
	}
	/*
		if err = r.CheckBackupType(cnf, storageEngine); err != nil {
			return nil, err
		}
	*/
	if strings.EqualFold(cnf.Public.BackupType, cst.BackupLogical) {
		if cnf.LogicalBackup.UseMysqldump == cst.LogicalMysqldumpAuto || cnf.LogicalBackup.UseMysqldump == "" {
			if r.glibcVersion != "" && r.glibcVersion < "2.14" {
				/*
					// mydumper need glibc version >= 2.14
					logger.Log.Infof("UseMysqldump auto with glibc version %s < 2.14, use mysqldump", glibcVer)
					cnf.LogicalBackup.UseMysqldump = cst.LogicalMysqldumpYes
				*/
				// 最新版本 mydumper 已经支持 glibc 2.14 以上版本
				cnf.LogicalBackup.UseMysqldump = cst.LogicalMysqldumpNo
			} else {
				logger.Log.Infof("UseMysqldump auto with glibc version %s >= 2.14, use mydumper", r.glibcVersion)
				cnf.LogicalBackup.UseMysqldump = cst.LogicalMysqldumpNo
			}
		}
		if cnf.LogicalBackup.UseMysqldump == cst.LogicalMysqldumpNo {
			if err := validate.GoValidateStructTag(cnf.LogicalBackup, "ini"); err != nil {
				return nil, err
			}
			dumper = &LogicalDumper{
				cnf:          cnf,
				skipTriggers: r.skipTriggers,
			}
		} else if cnf.LogicalBackup.UseMysqldump == cst.LogicalMysqldumpYes {
			if err := validate.GoValidateStructTag(cnf.LogicalBackupMysqldump, "ini"); err != nil {
				return nil, err
			}
			dumper = &LogicalDumperMysqldump{
				cnf:          cnf,
				skipTriggers: r.skipTriggers,
			}
		} else {
			return nil, errors.Errorf("unknown LogicalBackup.UseMysqldump %s", cnf.LogicalBackup.UseMysqldump)
		}

		if err := cnf.LogicalBackup.ValidateFilter(); err != nil {
			return nil, err
		}
	} else if strings.EqualFold(cnf.Public.BackupType, cst.BackupPhysical) {
		if err := validate.GoValidateStructTag(cnf.PhysicalBackup, "ini"); err != nil {
			return nil, err
		}
		if util.MysqlVersionCompare(r.mysqlVersion, "8.0.0") >= 0 && r.glibcVersion < "2.14" {
			return nil, errors.Errorf("glibc version %s < 2.14, "+
				"not support physical backup for %s (>8.0.0+)", r.glibcVersion, r.mysqlVersion)
		}
		if cst.StorageEngineRocksdb == storageEngine {
			dumper = &PhysicalRocksdbDumper{
				cnf: cnf,
			}
		} else if storageEngine == cst.StorageEngineTokudb {
			dumper = &PhysicalTokudbDumper{
				cnf: cnf,
			}
		} else {
			dumper = &PhysicalDumper{
				cnf:      cnf,
				metaInfo: metaInfo,
			}
		}
	} else {
		logger.Log.Error(fmt.Sprintf("Unknown BackupType: %s", cnf.Public.BackupType))
		err := fmt.Errorf("unknown BackupType: %s", cnf.Public.BackupType)
		return nil, err
	}

	// 考虑到 role 更新可能没那么及时，不论 master slave 都会去尝试获取 show slave status : master ip/port
	// needn't set timeout for slave
	var slaveStatusInfo *mysqlcomm.SlaveStatus
	slaveStatusInfo, err = mysqlconn.ShowMysqlSlaveStatus(db, r.mysqlVersion)
	if err != nil && !strings.EqualFold(cnf.Public.MysqlRole, cst.RoleMaster) {
		logger.Log.Warnf("show slave status failed for %d: %v", cnf.Public.MysqlPort, err)
	}
	// empty 不报 null
	if slaveStatusInfo == nil {
		slaveStatusInfo = &mysqlcomm.SlaveStatus{}
	}
	// 备份开始前的 slave status，用于修正 backup_consistent_time
	// 逻辑备份的一致性时间认为是备份开始时间，直接用这个
	// 物理备份的一致性时间接近备份结束时间，备份结束后各自的 Execute 会重新获取并覆盖
	// type switch 里一个 case 只能列一个类型，列多个时 d 仍是 Dumper 接口，访问不了 slaveStatus
	switch d := dumper.(type) {
	case *LogicalDumper:
		d.slaveStatus = slaveStatusInfo
	case *PhysicalDumper:
		d.slaveStatus = slaveStatusInfo
	case *PhysicalRocksdbDumper:
		d.slaveStatus = slaveStatusInfo
	case *PhysicalTokudbDumper:
		d.slaveStatus = slaveStatusInfo
	}

	r.slaveStatusInfo = slaveStatusInfo
	return dumper, nil
}
