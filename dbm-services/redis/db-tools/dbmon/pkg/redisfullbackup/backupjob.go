// Package redisfullbackup redis备份任务
package redisfullbackup

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"dbm-services/redis/db-tools/dbmon/config"
	"dbm-services/redis/db-tools/dbmon/models/myredis"
	"dbm-services/redis/db-tools/dbmon/models/mysqlite"
	"dbm-services/redis/db-tools/dbmon/mylog"
	"dbm-services/redis/db-tools/dbmon/pkg/backupsys"
	"dbm-services/redis/db-tools/dbmon/pkg/consts"
	"dbm-services/redis/db-tools/dbmon/pkg/models"
	"dbm-services/redis/db-tools/dbmon/pkg/report"
	"dbm-services/redis/db-tools/dbmon/util"

	"gorm.io/gorm"
)

// globRedisFullBackupJob global var
var globRedisFullBackupJob *Job
var fullOnce sync.Once

// Job 例行备份任务
type Job struct { // NOCC:golint/naming(其他:设计如此)
	Conf          *config.Configuration `json:"conf"`
	Tasks         []*BackupTask         `json:"tasks"`
	RealBackupDir string                `json:"real_backup_dir"`
	Reporter      report.Reporter       `json:"-"`
	backupClient  backupsys.BackupClient
	sqdb          *gorm.DB
	IsRunning     bool  `json:"-"`
	Err           error `json:"-"`
}

// GetGlobRedisFullBackupJob 新建例行备份任务
func GetGlobRedisFullBackupJob(conf *config.Configuration) *Job {
	fullOnce.Do(func() {
		globRedisFullBackupJob = &Job{
			Conf: conf,
		}
	})
	return globRedisFullBackupJob
}

// Run 执行例行备份
func (job *Job) Run() {
	mylog.Logger.Info("redisfullbackup wakeup,start running...")
	defer func() {
		if job.Err != nil {
			mylog.Logger.Error(fmt.Sprintf("redisfullbackup end fail,err:%v", job.Err))
		} else {
			mylog.Logger.Info("redisfullbackup end succ")
		}
		job.IsRunning = false
	}()
	job.Err = nil
	job.IsRunning = true
	job.GetRealBackupDir()
	if job.Err != nil {
		return
	}
	job.GetReporter()
	if job.Err != nil {
		return
	}
	defer job.Reporter.Close()

	job.getSqlDB()
	if job.Err != nil {
		return
	}
	defer job.closeDB()

	// 设置默认值，兼容老配置文件
	if job.Conf.RedisFullBackup.FullBackupTag == "" {
		job.Conf.RedisFullBackup.FullBackupTag = consts.RedisFullBackupTAG
	}

	// job.backupClient = backupsys.NewIBSBackupClient(consts.IBSBackupClient, consts.RedisFullBackupTAG)
	job.backupClient, job.Err = backupsys.NewCosBackupClient(consts.COSBackupClient,
		consts.COSInfoFile, job.Conf.RedisFullBackup.FullBackupTag, job.Conf.BackupClientStrorageType)
	if job.Err != nil && !strings.HasPrefix(job.Err.Error(), "backup_client path not found") {
		return
	}
	if job.Err != nil {
		mylog.Logger.Warn(fmt.Sprintf("backup_client path:%s not found,skip upload to backupSystem",
			consts.COSBackupClient))
	}
	job.Err = nil
	job.createTasks()
	if job.Err != nil {
		return
	}
	// 本地串行备份
	var backupErr error
	for _, task := range job.Tasks {
		bakTask := task
		bakTask.BakcupToLocal()
		if bakTask.Err != nil {
			mylog.Logger.Error(fmt.Sprintf("redisfullbackup local backup fail,err:%v", bakTask.Err))
			backupErr = bakTask.Err
			continue
		}
	}

	// 检查历史备份任务状态 并 删除过旧的本地文件
	for _, svrItem := range job.Conf.Servers {
		if !consts.IsRedisMetaRole(svrItem.MetaRole) {
			continue
		}
		for _, port := range svrItem.ServerPorts {
			job.DeleteTooOldFullBackup(svrItem.ServerIP, port)
			job.CheckOldFullbackupStatus(svrItem.ServerIP, port)
		}
	}
	if backupErr != nil {
		// 保留本地备份失败错误,避免被后续状态检查/清理时的 job.Err 覆盖导致结束日志误报 succ
		job.Err = backupErr
	}
}

// GetRealBackupDir 获取本地全备保存路径
func (job *Job) GetRealBackupDir() {
	job.RealBackupDir = consts.GetRedisBackupDir()
	job.RealBackupDir = filepath.Join(job.RealBackupDir, "dbbak")
	// /data/dbbak/backup 目录需要
	util.MkDirsIfNotExists([]string{
		filepath.Join(job.RealBackupDir, "backup"),
	})
	// util.LocalDirChownMysql(job.RealBackupDir)
}

// GetReporter 上报者
func (job *Job) GetReporter() {
	reportDir := filepath.Join(job.Conf.ReportSaveDir, "redis")
	util.MkDirsIfNotExists([]string{reportDir})
	util.LocalDirChownMysql(reportDir)
	reportFile := fmt.Sprintf(consts.RedisFullbackupRepoter, time.Now().Local().Format(consts.FilenameDayLayout))
	job.Reporter, job.Err = report.NewFileReport(filepath.Join(reportDir, reportFile))
}

func (job *Job) getSqlDB() {
	job.sqdb, job.Err = mysqlite.GetLocalSqDB()
	if job.Err != nil {
		return
	}
	job.Err = job.sqdb.AutoMigrate(&models.RedisFullbackupHistorySchema{})
	if job.Err != nil {
		job.Err = fmt.Errorf("RedisFullbackupHistorySchema AutoMigrate fail,err:%v", job.Err)
		mylog.Logger.Error(job.Err.Error())
		return
	}
}

func (job *Job) closeDB() {
	mysqlite.CloseDB(job.sqdb)
}

func (job *Job) createTasks() {
	var task *BackupTask
	var password string
	var instStr string

	mylog.Logger.Info(fmt.Sprintf("start create fullback tasks,Servers:%s", util.ToString(job.Conf.Servers)))
	job.Tasks = []*BackupTask{}

	for _, svrItem := range job.Conf.Servers {
		if !consts.IsRedisMetaRole(svrItem.MetaRole) {
			continue
		}
		for _, port := range svrItem.ServerPorts {
			password, job.Err = myredis.GetRedisPasswdFromConfFile(port)
			if job.Err != nil {
				return
			}
			instStr = fmt.Sprintf("%s:%d", svrItem.ServerIP, port)
			task, job.Err = NewFullBackupTask(svrItem.BkBizID, svrItem.BkCloudID,
				svrItem.ClusterDomain, svrItem.ServerIP, port, password,
				job.Conf.RedisFullBackup.ToBackupSystem,
				consts.NormalBackupType, svrItem.CacheBackupMode, job.RealBackupDir,
				job.Conf.RedisFullBackup.TarSplit, job.Conf.RedisFullBackup.TarSplitPartSize,
				svrItem.ServerShards[instStr], job.Reporter,
				job.Conf.BackupClientStrorageType, job.Conf.RedisFullBackup.FullBackupTag,
				job.sqdb)
			if job.Err != nil {
				return
			}
			job.Tasks = append(job.Tasks, task)
		}
	}
}

// fullBackupUploadStatusTimeout 上传备份系统后,备份系统状态长期停留在上传中(0~3)的最大等待时长,
// 超过则判定失败并上报,避免记录永久卡在 to_backup_system_start 且无任何日志
const fullBackupUploadStatusTimeout = 48 * time.Hour

// fullBackupUploadWarnThreshold 上传中超过该时长则以 Warn 级别持续告警,便于尽早发现上传卡住
const fullBackupUploadWarnThreshold = 2 * time.Hour

// CheckOldFullbackupStatus 重试备份系统上传失败的,检查备份系统上传中的是否成功
func (job *Job) CheckOldFullbackupStatus(serverIP string, port int) {
	mylog.Logger.Debug(fmt.Sprintf("redis(%s:%d) start CheckOldFullbackupStatus,重试备份系统上传失败的",
		serverIP, port))
	toCheckRows := []models.RedisFullbackupHistorySchema{}
	var taskStatus int
	var statusMsg string
	job.Err = job.sqdb.Where("server_ip=? and server_port=? and status not in (?,?,?)",
		serverIP, port,
		consts.BackupStatusToBakSysSuccess,
		consts.BackupStatusFailed,
		consts.BackupStatusLocalSuccess,
	).Find(&toCheckRows).Error
	if job.Err != nil && job.Err != gorm.ErrRecordNotFound {
		job.Err = fmt.Errorf("CheckOldFullbackupStatus gorm find fail,err:%v", job.Err)
		mylog.Logger.Error(job.Err.Error())
		return
	}
	job.Err = nil
	mylog.Logger.Debug(fmt.Sprintf("redis(%s:%d) CheckOldFullbackupStatus toCheckRowsCnt:%d",
		serverIP, port, len(toCheckRows)))
	for _, row := range toCheckRows {
		if row.Status == consts.BackupStatusToBakSystemFailed && job.backupClient != nil {
			// 重试备份系统上传失败的
			if !util.FileExists(row.BackupFile) {
				// 本地文件已不存在,无法重试上传,标记为终态并上报,避免永久停留在待重试队列
				row.Status = consts.BackupStatusFailed
				row.Message = fmt.Sprintf("备份文件不存在,无法重试上传:%s", row.BackupFile)
				mylog.Logger.Error(fmt.Sprintf(
					"redis(%s) backupFile:%s local file not exists,can not retry upload backupSystem,mark failed",
					row.Addr(), row.BackupFile))
				if err := report.RedisFullBackupReport(&row, job.Reporter); err != nil {
					mylog.Logger.Error(err.Error())
				}
				if err := report.RedisBackupProgressReport(&row, job.Reporter); err != nil {
					mylog.Logger.Error(err.Error())
				}
				job.Err = job.sqdb.Save(&row).Error
				if job.Err != nil {
					job.Err = fmt.Errorf("gorm save fail,err:%v", job.Err)
					mylog.Logger.Error(job.Err.Error())
				}
				continue
			}
			mylog.Logger.Info(fmt.Sprintf("redis(%s) backupFiles:%+v retry upload backupSystem", row.Addr(), row.BackupFile))
			row.BackupTaskID, job.Err = job.backupClient.Upload(row.BackupFile)
			if job.Err != nil {
				row.Message = job.Err.Error()
				// Upload 报错时也要上报一次 progress, 让 tb_redis_backup_progress 能看到失败流水
				row.Status = consts.BackupStatusToBakSystemFailed
				mylog.Logger.Error(fmt.Sprintf("redis(%s) backupFile:%s retry upload backupSystem fail,err:%v",
					row.Addr(), row.BackupFile, job.Err))
				if err := report.RedisBackupProgressReport(&row, job.Reporter); err != nil {
					mylog.Logger.Error(err.Error())
				}
			} else {
				row.Status = consts.BackupStatusToBakSystemStart
				row.Message = "上传备份系统中"
				mylog.Logger.Info(fmt.Sprintf("redis(%s) backupFile:%s taskid(%+v) retry uploading to backupSystem",
					row.Addr(), row.BackupFile, row.BackupTaskID))
				if err := report.RedisBackupProgressReport(&row, job.Reporter); err != nil {
					mylog.Logger.Error(err.Error())
				}
			}
			// 更新记录 status 和 message
			job.Err = job.sqdb.Save(&row).Error
			if job.Err != nil {
				job.Err = fmt.Errorf("gorm save fail,err:%v", job.Err)
				mylog.Logger.Error(job.Err.Error())
			}
			continue
		}
		// 判断是否上传成功
		if row.BackupTaskID != "" && job.backupClient != nil {
			taskStatus, statusMsg, job.Err = job.backupClient.TaskStatus(row.BackupTaskID)
			if job.Err != nil {
				// 依然是失败的,下次继续重试
				continue
			}
			// taskStatus>4,上传失败;
			// taskStatus==4,上传成功;
			// taskStatus<4,上传中;
			if taskStatus > 4 {
				if row.Status != consts.BackupStatusToBakSystemFailed &&
					time.Now().Local().Sub(row.StartTime) > 1*time.Hour {
					// 如果上传失败,且距离文件生成时间超过1小时,则上报
					row.Status = consts.BackupStatusToBakSystemFailed
					row.Message = fmt.Sprintf("上传失败,statusCode:%d,err:%s", taskStatus, statusMsg)
					if err := report.RedisFullBackupReport(&row, job.Reporter); err != nil {
						mylog.Logger.Error(err.Error())
					}
					if err := report.RedisBackupProgressReport(&row, job.Reporter); err != nil {
						mylog.Logger.Error(err.Error())
					}
					// row.BackupRecordReport(job.Reporter)
					mylog.Logger.Error(fmt.Sprintf("redis(%s) backupFile:%s taskid(%s) 文件上传失败::%s",
						row.Addr(), row.BackupFile, row.BackupTaskID, row.Message))
				} else if row.Status != consts.BackupStatusToBakSystemFailed {
					// 上传失败但尚未到上报等待期,记录 Warn 便于及时感知
					mylog.Logger.Warn(fmt.Sprintf(
						"redis(%s) backupFile:%s taskid(%s) upload backupSystem failed,statusCode:%d,err:%s,will report later",
						row.Addr(), row.BackupFile, row.BackupTaskID, taskStatus, statusMsg))
				}
			} else if taskStatus < 4 {
				// 上传中,记录日志;超过最大等待时长则判定失败并上报,避免永久静默卡住
				refTime := row.EndTime
				if refTime.IsZero() {
					refTime = row.StartTime
				}
				waited := time.Now().Local().Sub(refTime)
				if waited > fullBackupUploadStatusTimeout {
					row.Status = consts.BackupStatusToBakSystemFailed
					row.Message = fmt.Sprintf("上传备份系统中状态超时,statusCode:%d,err:%s",
						taskStatus, statusMsg)
					if err := report.RedisFullBackupReport(&row, job.Reporter); err != nil {
						mylog.Logger.Error(err.Error())
					}
					if err := report.RedisBackupProgressReport(&row, job.Reporter); err != nil {
						mylog.Logger.Error(err.Error())
					}
					mylog.Logger.Error(fmt.Sprintf(
						"redis(%s) backupFile:%s taskid(%s) still uploading after %s,mark failed:%s",
						row.Addr(), row.BackupFile, row.BackupTaskID,
						waited.Truncate(time.Second), row.Message))
				} else {
					logMsg := fmt.Sprintf(
						"redis(%s) backupFile:%s taskid(%s) still uploading to backupSystem,"+
							"statusCode:%d,msg:%s,waited:%s",
						row.Addr(), row.BackupFile, row.BackupTaskID, taskStatus, statusMsg,
						waited.Truncate(time.Second))
					if waited > fullBackupUploadWarnThreshold {
						mylog.Logger.Warn(logMsg)
					} else {
						mylog.Logger.Info(logMsg)
					}
					continue
				}
			} else if taskStatus == 4 {
				// 上传成功
				if row.Status != consts.BackupStatusToBakSysSuccess { // 成功状态不重复上报
					row.Status = consts.BackupStatusToBakSysSuccess
					row.Message = "上传备份系统成功"
					if err := report.RedisFullBackupReport(&row, job.Reporter); err != nil {
						mylog.Logger.Error(err.Error())
					}
					if err := report.RedisBackupProgressReport(&row, job.Reporter); err != nil {
						mylog.Logger.Error(err.Error())
					}
					// row.BackupRecordReport(job.Reporter)
					mylog.Logger.Info(fmt.Sprintf("redis(%s) backupFile:%s taskid(%s) upload backupSystem success",
						row.Addr(), row.BackupFile, row.BackupTaskID))
				}
			}
			// 更新记录 status 和 message
			job.Err = job.sqdb.Save(&row).Error
			if job.Err != nil {
				job.Err = fmt.Errorf("gorm save fail,err:%v", job.Err)
				mylog.Logger.Error(job.Err.Error())
			}
		} else if row.Status != consts.BackupStatusFailed && row.Status != consts.BackupStatusLocalSuccess {
			// 无 taskid/无 backupClient 的滞留记录(如备份进程异常中断只上报了 running),无法查询备份系统状态;
			// 超过等待时长后标记失败并上报,避免上报链中断后远端记录永远停留非终态
			refTime := row.EndTime
			if refTime.IsZero() {
				refTime = row.StartTime
			}
			waited := time.Now().Local().Sub(refTime)
			if waited > fullBackupUploadStatusTimeout {
				oldStatus := row.Status
				row.Status = consts.BackupStatusFailed
				row.Message = fmt.Sprintf("任务异常中断,超过%s未完成,标记失败", waited.Truncate(time.Second))
				mylog.Logger.Error(fmt.Sprintf(
					"redis(%s) backupFile:%s stuck in status:%s without taskid after %s,mark failed",
					row.Addr(), row.BackupFile, oldStatus, waited.Truncate(time.Second)))
				if err := report.RedisFullBackupReport(&row, job.Reporter); err != nil {
					mylog.Logger.Error(err.Error())
				}
				if err := report.RedisBackupProgressReport(&row, job.Reporter); err != nil {
					mylog.Logger.Error(err.Error())
				}
				job.Err = job.sqdb.Save(&row).Error
				if job.Err != nil {
					job.Err = fmt.Errorf("gorm save fail,err:%v", job.Err)
					mylog.Logger.Error(job.Err.Error())
				}
			}
		}
	}
}

// DeleteTooOldFullBackup 删除 OldFileLeftDay天前的本地文件,15天前的记录
func (job *Job) DeleteTooOldFullBackup(serverIP string, port int) {
	var toDoRows []models.RedisFullbackupHistorySchema
	var err error
	var removeOK bool
	NDaysAgo := time.Now().Local().AddDate(0, 0, -job.Conf.RedisFullBackup.OldFileLeftDay)
	Days15Ago := time.Now().Local().AddDate(0, 0, -15)
	mylog.Logger.Debug(fmt.Sprintf("redis(%s:%d) start DeleteTooOldFullBackup (15 days ago.)", serverIP, port))

	// 15 天以前的,本地文件已删除的,记录直接删除
	job.Err = job.sqdb.Where("server_ip=? and server_port=? and start_time<=? and local_file_removed=?",
		serverIP, port, Days15Ago, 1).
		Delete(&models.RedisFullbackupHistorySchema{}).Error
	if job.Err != nil {
		job.Err = fmt.Errorf(
			"DeleteTooOldFullBackup gorm delete fail,err:%v,start_time:(%s) local_file_removed:%d",
			job.Err, Days15Ago, 1)
		mylog.Logger.Error(job.Err.Error())
		return
	}
	// OldFileLeftDay天以以前的,本地文件未删除的,remove本地文件,并记录下该行为
	job.Err = job.sqdb.Where("server_ip=? and server_port=? and start_time<=? and local_file_removed=?",
		serverIP, port, NDaysAgo, 0).Find(&toDoRows).Error
	if job.Err != nil && job.Err != gorm.ErrRecordNotFound {
		job.Err = fmt.Errorf("DeleteTooOldFullBackup gorm find fail,err:%v", job.Err)
		mylog.Logger.Error(job.Err.Error())
		return
	}
	job.Err = nil
	for _, row := range toDoRows {
		removeOK = true
		if util.FileExists(row.BackupFile) {
			mylog.Logger.Info(fmt.Sprintf("redis(%s) backupFiles:%+v remove", row.Addr(), row.BackupFile))
			err = os.Remove(row.BackupFile)
			if err != nil {
				err = fmt.Errorf("os.Remove fail,err:%v,file:%s", err, row.BackupFile)
				mylog.Logger.Warn(err.Error())
				removeOK = false
			}
		}
		if !removeOK {
			continue // 删除失败的,下次继续重试
		}
		row.LocalFileRemoved = 1
		job.Err = job.sqdb.Save(&row).Error
		if job.Err != nil {
			job.Err = fmt.Errorf("gorm save fail,err:%v", job.Err)
			mylog.Logger.Error(job.Err.Error())
		}
	}
}
