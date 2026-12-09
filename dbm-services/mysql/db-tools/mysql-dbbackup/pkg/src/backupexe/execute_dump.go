// TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
// Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at https://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

package backupexe

import (
	"context"
	"database/sql"
	"strings"
	"time"

	"github.com/pkg/errors"
	"github.com/samber/lo"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/mysqlcomm"
	"dbm-services/common/go-pubpkg/strutil"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/db_table_filter"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/config"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/cst"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/dbareport"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/logger"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/mysqlconn"
)

type BackupRunner struct {
	cnf           *config.BackupConfig
	db            *sql.DB
	metaInfo      *dbareport.IndexContent
	mysqlVersion  string
	storageEngine string
	glibcVersion  string
	// dataDirSize bytes
	dataDirSize uint64
	// show slave status 信息，如果有
	slaveStatusInfo *mysqlcomm.SlaveStatus
	// skipTriggers 实例上没有触发器，逻辑备份时跳过 --triggers 参数；检测失败时保持 false，避免漏备份
	skipTriggers bool
}

// ExecuteBackup execute dump backup command
func (r *BackupRunner) ExecuteBackup(ctx context.Context, cnf *config.BackupConfig) (*dbareport.IndexContent, error) {
	db, err := mysqlconn.InitConn(&cnf.Public)
	if err != nil {
		return nil, err
	}
	defer func() {
		_ = db.Close()
	}()
	logBinDisabled := false
	if logBinStr, err := mysqlconn.GetSingleGlobalVar("log_bin", db); err == nil {
		if logBin, err := cmutil.ToBoolExtE(logBinStr); err == nil {
			logBinDisabled = !logBin
		}
	}
	XbcryptBin = GetXbcryptBin(r.mysqlVersion)

	// 逻辑备份前检查备份范围内是否有触发器：mydumper/mysqldump 只要带 --triggers 就会对每个表执行 SHOW TRIGGERS
	// 检查失败时保守保留 --triggers
	if strings.EqualFold(cnf.Public.BackupType, cst.BackupLogical) && !cnf.Public.IfBackupGrantOnly() {
		if err := r.checkTriggers(db, &cnf.LogicalBackup.TableFilter); err != nil {
			logger.Log.Warn("check triggers failed, keep --triggers: ", err)
		}
		logger.Log.Infof("check triggers: skipTriggers=%v", r.skipTriggers)
	}

	metaInfo := &dbareport.IndexContent{}
	dumper, err := r.BuildDumper(cnf, metaInfo, db) // 会在里面确定备份方式
	if err != nil {
		return nil, err
	}
	if err := dumper.initConfig(r.mysqlVersion, logBinDisabled); err != nil {
		return nil, err
	}
	metaInfo.IsStandby = dbareport.VarIsStandby

	// BuildDumper 里面会修正备份方式，所以 SetEnv 要放在后面执行
	if envErr := SetEnv(cnf.Public.BackupType, r.mysqlVersion); envErr != nil {
		return nil, envErr
	}

	// 考虑到 role 更新可能没那么及时，不论 master slave 都会去尝试获取 show slave status : master ip/port
	slaveStatusInfo, err := mysqlconn.ShowMysqlSlaveStatus(db, r.mysqlVersion)
	if err != nil && !strings.EqualFold(cnf.Public.MysqlRole, cst.RoleMaster) {
		logger.Log.Warnf("show slave status failed for %d: %v", cnf.Public.MysqlPort, err)
	}
	// needn't set timeout for slave
	if err = dumper.Execute(ctx); err != nil {
		// when backup failed, we try to get processlist for later analyze
		processlist, _ := mysqlconn.GetProcesslist(ctx, db)
		logger.Log.Infof("get processlist for backup failed: %+v", processlist)
		return nil, err
	}
	if err = dumper.PrepareBackupMetaInfo(cnf, metaInfo); err != nil {
		return nil, err
	}

	// 物理备份完成之后，重新获取一下 slave status 的 master ip/port,delay
	if cnf.Public.BackupType == cst.BackupPhysical {
		slaveStatusInfo, err = mysqlconn.ShowMysqlSlaveStatus(db, r.mysqlVersion)
		if err != nil && !strings.EqualFold(cnf.Public.MysqlRole, cst.RoleMaster) {
			logger.Log.Warnf("show slave status failed for physical %d: %v", cnf.Public.MysqlPort, err)
		}
	}
	if slaveStatusInfo != nil && slaveStatusInfo.MasterHost != "" {
		if metaInfo.BinlogInfo.ShowSlaveStatus == nil {
			metaInfo.BinlogInfo.ShowSlaveStatus = &dbareport.StatusInfo{}
		}
		metaInfo.BinlogInfo.ShowSlaveStatus.MasterHost = slaveStatusInfo.MasterHost
		metaInfo.BinlogInfo.ShowSlaveStatus.MasterPort = slaveStatusInfo.MasterPort
		// 修正 backup_consistent_time, 在有从库延迟的情况下，从库的备份一致性时间点 要减去延迟时间
		// 在 stop slave 情况下，Seconds_Behind_Master=NULL，无法获取一致性时间，默认不处理
		if slaveStatusInfo.SecondsBehindMaster.Int64 > 5 {
			fixedBackupConsistentTime := metaInfo.BackupConsistentTime.Add(
				-time.Duration(slaveStatusInfo.SecondsBehindMaster.Int64) * time.Second)
			metaInfo.BackupConsistentTime = fixedBackupConsistentTime
			logger.Log.Infof("backup_consistent_time is fixed for %d=[%s] original=[%s]",
				cnf.Public.MysqlPort, fixedBackupConsistentTime.String(), metaInfo.BackupConsistentTime.String())
		}
	}
	// get datadir size
	if metaInfo.IsFullBackup {
		datadirSizeMB, err := mysqlconn.GetMysqlDataSize(db)
		if err != nil {
			return nil, err
		}
		metaInfo.DataDirSizeMB = uint64(datadirSizeMB)
	}
	if strings.EqualFold(cnf.Public.BackupType, cst.BackupPhysical) && len(metaInfo.ExtraFields.DatabaseList) == 0 {
		// 物理备份也记录全部 database names (逻辑备份目前是从 mydumper 的文件列表里面解析获取)
		if allDatabases, err := mysqlconn.GetDatabases("", db); err == nil {
			metaInfo.ExtraFields.DatabaseList = lo.Without(allDatabases, cst.SysDbsExcludeForFull...)
		}
	}

	if err = buildMetaInfo(cnf, metaInfo); err != nil {
		return nil, err
	}
	metaInfo.BackupTool = BackupTool
	return metaInfo, nil
}

// checkTriggers 逐个备份库执行 SHOW TRIGGERS，判断备份范围内是否存在触发器
// mydumper/mysqldump 带 --triggers 时会对每个表执行 SHOW TRIGGERS，没有触发器时跳过该参数
// 按库检查而不是查 information_schema.TRIGGERS，避免一次打开实例上所有表
// 检查失败时返回 err，由调用方保留 --triggers
func (r *BackupRunner) checkTriggers(db *sql.DB, tf *config.TableFilter) error {
	databases, err := triggerCheckDatabases(db, tf)
	if err != nil {
		return err
	}
	logger.Log.Infof("check triggers for databases: %v", databases)
	hasTriggers := false
	for _, database := range databases {
		hasTriggers, err = mysqlconn.HasTriggersInDb(db, database)
		if err != nil {
			return err
		}
		if hasTriggers {
			logger.Log.Infof("triggers found in database %s", database)
			break
		}
	}
	r.skipTriggers = !hasTriggers
	return nil
}

// triggerCheckDatabases 返回需要检查触发器的库
// form 过滤按 Databases/ExcludeDatabases 解析出实际匹配的库
// regex 无法还原出库范围、未配置过滤时，遍历实例上所有库
// 前提: infodba_schema 里面不允许有触发器
func triggerCheckDatabases(db *sql.DB, tf *config.TableFilter) ([]string, error) {
	switch tf.GetFilterType() {
	case config.FilterTypeForm:
		databases := []string{"*"}
		if tf.Databases != "" {
			databases = strutil.SplitAndTrim(tf.Databases, ",")
		}
		var excludeDatabases []string = cst.SysDbsExcludeForFull
		excludeDatabases = lo.Uniq(append(excludeDatabases, strutil.SplitAndTrim(tf.ExcludeDatabases, ",")...))
		filter, err := db_table_filter.NewFilter(databases, []string{"*"}, excludeDatabases, nil)
		if err != nil {
			return nil, errors.WithMessage(err, "build db filter for triggers check")
		}
		return filter.GetDbsByConnRaw(db)
	case config.FilterTypeTablesList:
		var databases []string
		for _, item := range strutil.SplitAndTrim(tf.TablesList, ",") {
			if dbName, _, found := strings.Cut(item, "."); found {
				databases = append(databases, dbName)
			}
		}
		return lo.Uniq(databases), nil
	default:
		return mysqlconn.GetDatabases("", db)
	}
}

func buildMetaInfo(cnf *config.BackupConfig, metaInfo *dbareport.IndexContent) error {
	cnfPub := &cnf.Public
	db, err := mysqlconn.InitConn(cnfPub)
	if err != nil {
		return err
	}
	defer func() {
		_ = db.Close()
	}()

	versionStr, err := mysqlconn.GetMysqlVersion(db)
	if err != nil {
		return err
	}
	metaInfo.MysqlVersion = versionStr
	storageEngineStr, err := mysqlconn.GetStorageEngine(db)
	if err != nil {
		return err
	}
	binlogFormat, rowImage := mysqlconn.GetBinlogFormat(db)
	sqlMode, _ := mysqlconn.GetSingleGlobalVar("sql_mode", db)

	metaInfo.BackupType = strings.ToLower(cnfPub.BackupType)
	metaInfo.BackupHost = cnfPub.MysqlHost
	metaInfo.BackupPort = cnfPub.MysqlPort
	metaInfo.MysqlRole = cnfPub.MysqlRole
	metaInfo.DataSchemaGrant = cnfPub.DataSchemaGrant
	metaInfo.BillId = cnfPub.BillId
	metaInfo.ClusterId = cnfPub.ClusterId
	metaInfo.ClusterAddress = cnfPub.ClusterAddress
	metaInfo.ShardValue = cnfPub.ShardValue
	metaInfo.BkBizId = cnfPub.BkBizId
	metaInfo.BkCloudId = cnfPub.BkCloudId
	metaInfo.BackupCharset = cnfPub.MysqlCharset
	metaInfo.StorageEngine = storageEngineStr
	metaInfo.BinlogFormat = binlogFormat
	metaInfo.BinlogRowImage = rowImage
	metaInfo.SqlMode = sqlMode
	metaInfo.TimeZone, _ = time.Now().Zone()
	metaInfo.ConsistentBackupTime = metaInfo.BackupConsistentTime
	// BeginTime, EndTime, ConsistentTime, BinlogInfo,storageEngineStr build in PrepareBackupMetaInfo

	metaInfo.BackupId = cnfPub.BackupId
	metaInfo.EncryptEnable = cnfPub.EncryptOpt.EncryptEnable
	metaInfo.FileRetentionTag = cnf.BackupClient.FileTag
	metaInfo.OriginalBackupDir = cnf.Public.BackupDir
	return nil
}
