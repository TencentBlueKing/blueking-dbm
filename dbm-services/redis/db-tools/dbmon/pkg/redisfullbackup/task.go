package redisfullbackup

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"dbm-services/redis/db-tools/dbmon/models/myredis"
	"dbm-services/redis/db-tools/dbmon/models/mysqlite"
	"dbm-services/redis/db-tools/dbmon/mylog"
	"dbm-services/redis/db-tools/dbmon/pkg/backupsys"
	"dbm-services/redis/db-tools/dbmon/pkg/consts"
	"dbm-services/redis/db-tools/dbmon/pkg/models"
	"dbm-services/redis/db-tools/dbmon/pkg/report"
	"dbm-services/redis/db-tools/dbmon/util"

	"github.com/gofrs/flock"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

// TendisSSDSetLogCount tendisSSD设置log参数
type TendisSSDSetLogCount struct {
	LogCount          int64 `json:"log-count"`
	SlaveLogKeepCount int64 `json:"slave-log-keep-count"`
}

// BackupTask redis备份task
type BackupTask struct {
	models.RedisFullbackupHistorySchema
	Password         string               `json:"-"`
	ToBackupSystem   string               `json:"-"`
	BackupType       string               `json:"-"` // 常规备份、下线备份
	CacheBackupMode  string               `json:"-"` // aof or rdb
	DataSize         uint64               `json:"-"` // redis实例数据大小
	DataDir          string               `json:"-"`
	TarSplit         bool                 `json:"-"` // 是否对tar文件做split
	TarSplitPartSize string               `json:"-"`
	Cli              *myredis.RedisClient `json:"-"`
	SSDLogCount      TendisSSDSetLogCount `json:"-"`
	reporter         report.Reporter
	backupClient     backupsys.BackupClient
	sqdb             *gorm.DB
	Err              error `json:"-"`
}

// NewFullBackupTask new backup task
func NewFullBackupTask(bkBizID string, bkCloudID int64, domain, ip string, port int, password,
	toBackupSys, backupType, cacheBackupMode, backupDir string, tarSplit bool,
	tarSplitSize, shardValue string,
	reporter report.Reporter, storageType string, backupFileTag string,
	sqdb *gorm.DB) (ret *BackupTask, err error) {
	ret = &BackupTask{
		Password:         password,
		ToBackupSystem:   toBackupSys,
		BackupType:       backupType,
		CacheBackupMode:  cacheBackupMode,
		TarSplit:         tarSplit,
		TarSplitPartSize: tarSplitSize,
		reporter:         reporter,
		sqdb:             sqdb,
	}
	timeZone, _ := time.Now().Local().Zone()
	ret.RedisFullbackupHistorySchema = models.RedisFullbackupHistorySchema{
		ReportType:   consts.RedisFullBackupReportType,
		BkBizID:      bkBizID,
		BkCloudID:    bkCloudID,
		Domain:       domain,
		ServerIP:     ip,
		ServerPort:   port,
		BackupDir:    backupDir,
		BackupTaskID: "",
		BackupMD5:    "",
		// Go time 布局: 15 表示 24 小时制小时 (03 是 12 小时制, 凌晨 3 点与下午 3 点会冲突).
		// 该 identify 表示"这一小时内的这批例行备份", 同集群同一小时内多次触发会归并为一条 result.
		BackupIdentify: fmt.Sprintf("SCHEDULED-%s", time.Now().Format("2006010215")),
		BackupTag:      backupFileTag,
		TimeZone:       timeZone,
		ShardValue:     shardValue,
	}
	// ret.backupClient = backupsys.NewIBSBackupClient(consts.IBSBackupClient, consts.RedisFullBackupTAG)
	ret.backupClient, err = backupsys.NewCosBackupClient(consts.COSBackupClient,
		consts.COSInfoFile, backupFileTag, storageType)
	if err != nil && strings.HasPrefix(err.Error(), "backup_client path not found") {
		ret.backupClient = nil
		err = nil
	}
	return
}

// ToString ..
func (task *BackupTask) ToString() string {
	tmpBytes, _ := json.Marshal(task)
	return string(tmpBytes)
}

func (task *BackupTask) reportBackupProgress() {
	if err := report.RedisBackupProgressReport(&task.RedisFullbackupHistorySchema, task.reporter); err != nil {
		mylog.Logger.Error(err.Error())
	}
}

// BakcupToLocal 执行备份task,备份到本地
func (task *BackupTask) BakcupToLocal() {
	var connSlaves int
	var locked bool
	task.newConnect()
	if task.Err != nil {
		return
	}
	defer task.Cli.Close()

	connSlaves, task.Err = task.Cli.ConnectedSlaves()
	// 如果是redis_master且对应的slave大于0,则跳过备份
	if task.RealRole == consts.RedisMasterRole && connSlaves > 0 {
		mylog.Logger.Info(fmt.Sprintf("redis(%s) is master and has slaves,skip backup", task.Addr()))
		return
	}
	// 如果是 tendisSSD 或 tenidsplus,早上12点后不做全备
	if task.DbType == consts.TendisTypeTendisplusInsance ||
		task.DbType == consts.TendisTypeTendisSSDInsance {
		if time.Now().Local().Hour() >= 12 {
			mylog.Logger.Info(fmt.Sprintf("tendis(%s) is %s and now is after 11 o'clock,skip backup",
				task.Addr(), task.DbType))
			return
		}
	}
	task.reGetShardValWhenClusterEnabled()
	if task.Err != nil {
		return
	}

	// 获取文件锁
	lockFile := fmt.Sprintf("lock.%s.%d", task.ServerIP, task.ServerPort)
	lockFile = filepath.Join(task.BackupDir, "backup", lockFile)
	mylog.Logger.Info(fmt.Sprintf("redis(%s) try to get filelock:%s", task.Addr(), lockFile))

	// 每10秒检测一次是否上锁成功,最多等待3小时
	flock := flock.New(lockFile)
	lockctx, lockcancel := context.WithTimeout(context.Background(), 3*time.Hour)
	defer lockcancel()
	locked, task.Err = flock.TryLockContext(lockctx, 10*time.Second)
	if task.Err != nil {
		task.Err = fmt.Errorf("try to get filelock(%s) fail,err:%v,redis(%s)", lockFile, task.Err, task.Addr())
		mylog.Logger.Error(task.Err.Error())
		return
	}
	if !locked {
		return
	}
	defer flock.Unlock()

	defer func() {
		if task.Err != nil && task.Status != consts.BackupStatusFailed &&
			task.Status != consts.BackupStatusToBakSystemFailed {
			mylog.Logger.Error(fmt.Sprintf("redis(%s) fullbackup task fail,status:%s,err:%v",
				task.Addr(), task.Status, task.Err))
			task.Message = task.Err.Error()
			task.Status = consts.BackupStatusFailed
		}
		if err := report.RedisFullBackupReport(&task.RedisFullbackupHistorySchema, task.reporter); err != nil {
			mylog.Logger.Error(err.Error())
		}
		task.reportBackupProgress()
		// task.BackupRecordReport(task.reporter)
	}()
	// 本地 sqlite 保存注册在 report defer 之后,按 LIFO 先落库再上报
	defer task.BackupRecordSaveToLocalDB()

	task.Status = consts.BackupStatusRunning
	task.Message = "start backup..."
	task.StartTime = time.Now().Local()
	task.EndTime = time.Now().Local()
	// task.BackupRecordReport(task.reporter)
	if err := report.RedisFullBackupReport(&task.RedisFullbackupHistorySchema, task.reporter); err != nil {
		mylog.Logger.Error(err.Error())
	}
	task.reportBackupProgress()

	mylog.Logger.Info(fmt.Sprintf("redis(%s) dbType:%s start backup...", task.Addr(), task.DbType))

	// 数据盘利用率超阈值时,先清理上一次备份文件和记录,再发起本次全备
	task.CheckDiskUsageAndCleanPreviousBackup()
	if task.Err != nil {
		return
	}

	task.PrecheckDisk()
	if task.Err != nil {
		return
	}

	// 如果有备份正在执行,则先等待其完成
	task.Err = task.Cli.WaitForBackupFinish()
	if task.Err != nil {
		return
	}
	if task.DbType == consts.TendisTypeRedisInstance {
		task.RedisInstanceBackup()
	} else if task.DbType == consts.TendisTypeTendisplusInsance {
		task.TendisplusInstanceBackup()

	} else if task.DbType == consts.TendisTypeTendisSSDInsance {
		task.TendisSSDInstanceBackup()
		if task.Err != nil {
			return
		}
		task.TendisSSDSetLougCount()
	}
	mylog.Logger.Info(fmt.Sprintf("redis(%s) dbType:%s local backup finished", task.Addr(), task.DbType))

	if task.Err != nil {
		return
	}
	// 备份上传备份系统
	if strings.ToLower(task.ToBackupSystem) != "yes" {
		task.Status = consts.BackupStatusLocalSuccess
		task.Message = "本地备份成功,无需上传备份系统"
		return
	}
	// backup-client 不存在,无法上传备份系统
	if task.backupClient == nil {
		task.Status = consts.BackupStatusLocalSuccess
		task.Message = "本地备份成功,backup-client不存在,无法上传备份系统"
		return
	}
	task.TransferToBackupSystem()
	if task.Err != nil {
		task.Status = consts.BackupStatusToBakSystemFailed
		task.Message = task.Err.Error()
		return
	}
	task.Status = consts.BackupStatusToBakSystemStart
	task.Message = "上传备份系统中"
}

func (task *BackupTask) newConnect() {
	task.Cli, task.Err = myredis.NewRedisClientWithTimeout(task.Addr(), task.Password, 0,
		consts.TendisTypeRedisInstance, 2*time.Hour)
	if task.Err != nil {
		return
	}
	task.RealRole, task.Err = task.Cli.GetRole()
	if task.Err != nil {
		return
	}
	task.DataDir, task.Err = task.Cli.GetDir()
	if task.Err != nil {
		return
	}
	task.DbType, task.Err = task.Cli.GetTendisType()
	if task.Err != nil {
		return
	}
	// 获取数据量大小
	if task.DbType == consts.TendisTypeRedisInstance {
		task.DataSize, task.Err = task.Cli.RedisInstanceDataSize()
	} else if task.DbType == consts.TendisTypeTendisplusInsance {
		task.DataSize, task.Err = task.Cli.TendisplusDataSize()
	} else if task.DbType == consts.TendisTypeTendisSSDInsance {
		task.DataSize, task.Err = task.Cli.TendisSSDDataSize()
	}
	if task.Err != nil {
		return
	}
	return
}

// CheckDiskUsageAndCleanPreviousBackup 数据盘空间利用率超过阈值时,
// 在发起下一次全备前,先清理该实例的上一次备份文件和记录;
// 清理完成后检查该备份文件是否已成功上传备份系统,只做检查记录error日志,不截断清理流程
// 该清理策略针对tendisplus(阈值consts.DiskUsageCleanThreshold)、
// tendisSSD(阈值consts.DiskUsageCleanThresholdSSD)集群类型生效
func (task *BackupTask) CheckDiskUsageAndCleanPreviousBackup() {
	threshold := consts.DiskUsageCleanThreshold
	if task.DbType == consts.TendisTypeTendisSSDInsance {
		threshold = consts.DiskUsageCleanThresholdSSD
	} else if task.DbType != consts.TendisTypeTendisplusInsance {
		return
	}
	diskUsg, err := util.GetLocalDirDiskUsg(task.BackupDir)
	if err != nil {
		task.Err = err
		return
	}
	if diskUsg.UsageRatio <= threshold {
		return
	}
	mylog.Logger.Info(fmt.Sprintf(
		"redis(%s) disk(%s) usage:%d%% > %d%%,clean previous backup before next fullbackup",
		task.Addr(), task.BackupDir, diskUsg.UsageRatio, threshold))

	// 查询该实例上一次未被清理的备份记录
	prevRow := models.RedisFullbackupHistorySchema{}
	err = task.sqdb.Where("server_ip=? and server_port=? and local_file_removed=?",
		task.ServerIP, task.ServerPort, 0).
		Order("start_time desc").First(&prevRow).Error
	if err != nil {
		if err == gorm.ErrRecordNotFound {
			// 无历史备份记录,无需清理
			return
		}
		task.Err = fmt.Errorf("query previous fullbackup record fail,err:%v", err)
		mylog.Logger.Error(task.Err.Error())
		return
	}
	// 如果该备份文件正在上传备份系统中,删除文件后上传进程仍持有文件句柄,磁盘空间不会立即释放;
	// 轮询备份系统上传任务状态,最多等待1小时,待上传结束后再执行删除
	if prevRow.Status == consts.BackupStatusToBakSystemStart &&
		prevRow.BackupTaskID != "" && task.backupClient != nil {
		deadline := time.Now().Local().Add(1 * time.Hour)
		for time.Now().Local().Before(deadline) {
			var taskStatus int
			var statusMsg string
			taskStatus, statusMsg, err = task.backupClient.TaskStatus(prevRow.BackupTaskID)
			if err != nil {
				mylog.Logger.Warn(fmt.Sprintf("redis(%s) query upload task(%s) status fail,err:%v,continue waiting",
					task.Addr(), prevRow.BackupTaskID, err))
			} else if taskStatus >= 4 {
				// taskStatus==4 上传成功;taskStatus>4 上传失败
				if taskStatus == 4 {
					prevRow.Status = consts.BackupStatusToBakSysSuccess
					prevRow.Message = "上传备份系统成功"
					mylog.Logger.Info(fmt.Sprintf(
						"redis(%s) previous backupFile:%s taskid(%s) upload backupSystem success",
						task.Addr(), prevRow.BackupFile, prevRow.BackupTaskID))
				} else {
					prevRow.Status = consts.BackupStatusToBakSystemFailed
					prevRow.Message = fmt.Sprintf("上传失败,statusCode:%d,err:%s", taskStatus, statusMsg)
					mylog.Logger.Error(fmt.Sprintf(
						"redis(%s) previous backupFile:%s taskid(%s) upload backupSystem fail:%s",
						task.Addr(), prevRow.BackupFile, prevRow.BackupTaskID, prevRow.Message))
				}
				if saveErr := task.sqdb.Save(&prevRow).Error; saveErr != nil {
					mylog.Logger.Error(fmt.Sprintf("redis(%s) save fullbackup record fail,err:%v",
						task.Addr(), saveErr))
				}
				break
			}
			// 上传中,1分钟后再次查询
			time.Sleep(1 * time.Minute)
		}
		if prevRow.Status == consts.BackupStatusToBakSystemStart {
			mylog.Logger.Error(fmt.Sprintf(
				"redis(%s) upload task(%s) still running after 1 hour,file(%s) will be deleted anyway,"+
					"disk space may not released until upload finished",
				task.Addr(), prevRow.BackupTaskID, prevRow.BackupFile))
		}
	}
	if util.FileExists(prevRow.BackupFile) {
		if err = os.Remove(prevRow.BackupFile); err != nil {
			task.Err = fmt.Errorf("os.Remove fail,err:%v,file:%s", err, prevRow.BackupFile)
			mylog.Logger.Error(task.Err.Error())
			return
		}
	}
	// 删除该次备份的记录
	task.Err = task.sqdb.Delete(&prevRow).Error
	if task.Err != nil {
		task.Err = fmt.Errorf("delete previous fullbackup record fail,err:%v", task.Err)
		mylog.Logger.Error(task.Err.Error())
		return
	}
	// 检查该备份文件是否已成功上传备份系统,只做检查并记录error日志,不截断清理流程
	if prevRow.Status != consts.BackupStatusToBakSysSuccess {
		mylog.Logger.Error(fmt.Sprintf(
			"redis(%s) previous backup file(%s) status(%s) not uploaded to backup system,"+
				"it has been deleted due to disk(%s) usage %d%%,backup data may lost",
			task.Addr(), prevRow.BackupFile, prevRow.Status, task.DataDir, diskUsg.UsageRatio))
	}
	mylog.Logger.Info(fmt.Sprintf(
		"redis(%s) previous backup file(%s) and record cleaned", task.Addr(), prevRow.BackupFile))
}

// PrecheckDisk 磁盘检查
func (task *BackupTask) PrecheckDisk() {
	// 检查磁盘空间是否足够
	bakDiskUsg, err := util.GetLocalDirDiskUsg(task.BackupDir)
	task.Err = err
	if task.Err != nil {
		return
	}
	dataDiskUsg, err := util.GetLocalDirDiskUsg(task.DataDir)
	task.Err = err
	if task.Err != nil {
		return
	}
	// 磁盘空间使用已有85%,则报错
	if bakDiskUsg.UsageRatio > 85 || dataDiskUsg.UsageRatio > 85 {
		task.Err = fmt.Errorf("%s disk Used%d%% > 85%% or %s disk Used(%d%%) >85%%",
			task.BackupDir, bakDiskUsg.UsageRatio,
			task.DataDir, dataDiskUsg.UsageRatio)
		mylog.Logger.Error(task.Err.Error())
		return
	}
	if task.DbType == consts.TendisTypeRedisInstance {
		// redisInstance  rdb or aof 都会使用data磁盘空间,如备份会导致磁盘空间超95%则报错
		if int((task.DataSize+dataDiskUsg.UsedSize)*100/dataDiskUsg.TotalSize) > 95 {
			task.Err = fmt.Errorf("redis(%s) data_size(%dMB) bgsave/bgrewriteaof,disk(%s) space will occupy more than 95%%",
				task.Addr(), task.DataSize/1024/1024, task.DataDir)
			mylog.Logger.Error(task.Err.Error())
			return
		}
	}
	if int((task.DataSize+bakDiskUsg.UsedSize)*100/bakDiskUsg.TotalSize) > 95 {
		// 如果备份会导致磁盘空间超95%
		task.Err = fmt.Errorf("redis(%s) data_size(%dMB) backup disk(%s) space will occupy more than 95%%",
			task.Addr(), task.DataSize/1024/1024, task.BackupDir)
		mylog.Logger.Error(task.Err.Error())
		return
	}
	mylog.Logger.Info(fmt.Sprintf(
		"check disk space ok,redis(%s) data_size(%dMB),backupDir disk(%s) available space %dMB",
		task.Addr(), task.DataSize/1024/1024, task.BackupDir, bakDiskUsg.AvailSize/1024/1024))
}

func (task *BackupTask) reGetShardValWhenClusterEnabled() {
	var enabled bool
	var masterNode *myredis.ClusterNodeData
	enabled, task.Err = task.Cli.IsClusterEnabled()
	if task.Err != nil {
		return
	}
	if !enabled {
		return
	}
	masterNode, task.Err = task.Cli.RedisClusterGetMasterNode(task.Addr())
	if task.Err != nil {
		return
	}
	task.ShardValue = masterNode.SlotSrcStr
}

// RedisInstanceBackup redis(cache)实例备份
func (task *BackupTask) RedisInstanceBackup() {
	var srcFile, version string
	var targetFile string
	var confMap map[string]string
	var fileSize int64
	nowtime := time.Now().Local().Format(consts.FilenameTimeLayout)
	task.StartTime = time.Now().Local()

	// 兼容 Redis-7 版本
	if version, task.Err = task.Cli.GetTendisVersion(); task.Err != nil {
		return
	}

	if task.RealRole == consts.RedisMasterRole ||
		task.CacheBackupMode == consts.CacheBackupModeRdb ||
		strings.HasPrefix(version, "7.") {
		// redis master backup rdb
		confMap, task.Err = task.Cli.ConfigGet("dbfilename")
		if task.Err != nil {
			return
		}
		rdbFile := confMap["dbfilename"]
		srcFile = filepath.Join(task.DataDir, rdbFile)
		targetFile = filepath.Join(task.BackupDir,
			fmt.Sprintf("%s-redis-%s-%s-%d-%s.rdb",
				task.BkBizID, task.RealRole, task.ServerIP, task.ServerPort, nowtime))
		task.Err = task.Cli.BgSaveAndWaitForFinish()
	} else {
		srcFile = filepath.Join(task.DataDir, "appendonly.aof")
		targetFile = filepath.Join(task.BackupDir,
			fmt.Sprintf("%s-redis-%s-%s-%d-%s.aof",
				task.BkBizID, task.RealRole, task.ServerIP, task.ServerPort, nowtime))
		task.Err = task.Cli.BgRewriteAOFAndWaitForDone()
	}
	if task.Err != nil {
		return
	}
	task.EndTime = time.Now().Local()
	cpCmd := fmt.Sprintf("cp %s %s", srcFile, targetFile)
	mylog.Logger.Info(cpCmd)
	_, task.Err = util.RunBashCmd(cpCmd, "", nil, 10*time.Minute)
	if task.Err != nil {
		return
	}
	// aof文件,压缩; redis-server默认会对rdb做压缩,所以rdb文件不做压缩
	if strings.HasSuffix(srcFile, ".aof") {
		targetFile, task.Err = util.CompressFile(targetFile, filepath.Dir(targetFile), true)
		if task.Err != nil {
			return
		}
	}
	util.LocalFileChmodAllRead(targetFile)
	task.BackupFile = targetFile
	fileSize, task.Err = util.GetFileSize(targetFile)
	if task.Err != nil {
		mylog.Logger.Error(task.Err.Error())
		return
	}
	task.BackupFileSize = fileSize
	util.LocalDirChownMysql(task.BackupDir)
	mylog.Logger.Info(fmt.Sprintf("redis(%s) local backup success", task.Addr()))
	return
}

// TendisplusInstanceBackup tendisplus实例备份
func (task *BackupTask) TendisplusInstanceBackup() {
	var tarFile string
	nowtime := time.Now().Local().Format(consts.FilenameTimeLayout)
	backName := fmt.Sprintf("%s-TENDISPLUS-FULL-%s-%s-%d-%s", task.BkBizID, task.RealRole, task.ServerIP, task.ServerPort,
		nowtime)
	backupFullDir := filepath.Join(task.BackupDir, backName)
	task.Err = util.MkDirsIfNotExists([]string{backupFullDir})
	if task.Err != nil {
		return
	}
	util.LocalDirChownMysql(task.BackupDir)
	task.StartTime = time.Now().Local()
	task.Err = task.Cli.TendisplusBackupAndWaitForDone(backupFullDir)
	if task.Err != nil {
		return
	}
	task.EndTime = time.Now().Local()
	tarFile, task.Err = util.TarADir(backupFullDir, task.BackupDir, true, true)
	task.BackupFile = tarFile
	if task.Err != nil {
		mylog.Logger.Error(task.Err.Error())
		return
	}
	task.GetBakFilesSize()
	if task.Err != nil {
		return
	}
	util.LocalFileChmodAllRead(task.BackupFile)
	util.LocalDirChownMysql(task.BackupDir)
	mylog.Logger.Info(fmt.Sprintf("tendisplus(%s) local backup success", task.Addr()))
	return
}

// tendisSSDBackupVerify 确定tendissd备份是否是有效的
func (task *BackupTask) tendisSSDBackupVerify(backupFullDir string) {
	var err error
	verifyBin := consts.TredisverifyBin
	if !util.FileExists(verifyBin) {
		task.Err = fmt.Errorf("%s not exists", verifyBin)
		mylog.Logger.Error(task.Err.Error())
		return
	}
	cmd := fmt.Sprintf(`
export LD_PRELOAD=/usr/local/redis/bin/deps/libjemalloc.so;
export LD_LIBRARY_PATH=LD_LIBRARY_PATH:/usr/local/redis/bin/deps;
%s %s  1 2>/dev/null
	`, verifyBin, backupFullDir)
	mylog.Logger.Info(cmd)
	_, err = util.RunBashCmd(cmd, "", nil, 1*time.Hour)
	if err != nil {
		task.Err = fmt.Errorf("backupData(%s) verify failed", backupFullDir)
		mylog.Logger.Error(task.Err.Error())
		return
	}
}

// TendisSSDInstanceBackup tendisSSD实例备份
func (task *BackupTask) TendisSSDInstanceBackup() {
	var tarFile string
	var binlogsizeRet myredis.TendisSSDBinlogSize
	nowtime := time.Now().Local().Format(consts.FilenameTimeLayout)
	backName := fmt.Sprintf("%s-TENDISSSD-FULL-%s-%s-%d-%s",
		task.BkBizID, task.RealRole, task.ServerIP, task.ServerPort, nowtime)
	backupFullDir := filepath.Join(task.BackupDir, backName)
	task.Err = util.MkDirsIfNotExists([]string{backupFullDir})
	if task.Err != nil {
		return
	}
	util.LocalDirChownMysql(task.BackupDir)
	task.StartTime = time.Now().Local()
	binlogsizeRet, _, task.Err = task.Cli.TendisSSDBackupAndWaitForDone(backupFullDir)
	if task.Err != nil {
		return
	}
	task.EndTime = time.Now().Local()

	task.tendisSSDBackupVerify(backupFullDir)
	if task.Err != nil {
		return
	}

	// 备份文件名带上 binlogPos
	fileWithBinlogPos := fmt.Sprintf("%s-%d", backupFullDir, binlogsizeRet.EndSeq)
	task.Err = os.Rename(backupFullDir, fileWithBinlogPos)
	if task.Err != nil {
		task.Err = fmt.Errorf("rename %s to %s fail,err:%v", backupFullDir, fileWithBinlogPos, task.Err)
		mylog.Logger.Error(task.Err.Error())
		return
	}
	backupFullDir = fileWithBinlogPos

	// 只做打包,不做压缩,rocksdb中已经做了压缩
	tarFile, task.Err = util.TarADir(backupFullDir, task.BackupDir, true, false)
	if task.Err != nil {
		mylog.Logger.Error(task.Err.Error())
		return
	}
	task.BackupFile = tarFile
	task.GetBakFilesSize()
	if task.Err != nil {
		return
	}
	util.LocalFileChmodAllRead(task.BackupFile)
	util.LocalDirChownMysql(task.BackupDir)
	mylog.Logger.Info(fmt.Sprintf("tendisSSD(%s) local backup success", task.Addr()))
	return
}

// GetBakFilesSize 获取备份文件大小
func (task *BackupTask) GetBakFilesSize() {
	var fileSize int64
	fileSize, task.Err = util.GetFileSize(task.BackupFile)
	if task.Err != nil {
		mylog.Logger.Error(task.Err.Error())
		return
	}
	task.BackupFileSize = fileSize
}

// TendisSSDSetLougCount tendisSSD设置log-count参数
func (task *BackupTask) TendisSSDSetLougCount() {
	if task.SSDLogCount.LogCount > 0 {
		_, task.Err = task.Cli.ConfigSet("log-count", strconv.FormatInt(task.SSDLogCount.LogCount, 10))
		if task.Err != nil {
			return
		}
	}
	if task.SSDLogCount.SlaveLogKeepCount > 0 {
		_, task.Err = task.Cli.ConfigSet("slave-log-keep-count", strconv.FormatInt(task.SSDLogCount.LogCount, 10))
		if task.Err != nil {
			return
		}
	}
}

// TransferToBackupSystem 备份文件上传到备份系统
func (task *BackupTask) TransferToBackupSystem() {
	var msg string
	cliFileInfo, err := os.Stat(consts.COSBackupClient)
	if err != nil {
		task.Err = fmt.Errorf("os.stat(%s) failed,err:%v", consts.COSBackupClient, err)
		mylog.Logger.Error(task.Err.Error())
		return
	}
	if !util.IsExecOther(cliFileInfo.Mode().Perm()) {
		task.Err = fmt.Errorf("%s is unable to execute by other", consts.COSBackupClient)
		mylog.Logger.Error(task.Err.Error())
		return
	}
	mylog.Logger.Info(fmt.Sprintf("redis(%s) backupFiles:%+v start upload backupSystem", task.Addr(), task.BackupFile))
	task.BackupTaskID, task.Err = task.backupClient.Upload(task.BackupFile)
	if task.Err != nil {
		return
	}
	msg = fmt.Sprintf("redis(%s) backupFiles%+v taskid(%+v) uploading to backupSystem",
		task.Addr(), task.BackupFile, task.BackupTaskID)
	mylog.Logger.Info(msg)
	return
}

// BackupRecordSaveToLocalDB 备份信息记录到本地sqlite中
func (task *BackupTask) BackupRecordSaveToLocalDB() {
	if task.sqdb == nil {
		return
	}
	task.RedisFullbackupHistorySchema.ID = 0 // 重置为0,以便gorm自增
	saveErr := mysqlite.RetryOnWriteErr(func() error {
		return task.sqdb.Clauses(clause.OnConflict{
			UpdateAll: true,
		}).Create(&task.RedisFullbackupHistorySchema).Error
	})
	if saveErr != nil {
		task.Err = fmt.Errorf("BackupRecordSaveToLocalDB sqdb.Create fail,err:%v", saveErr)
		mylog.Logger.Error(task.Err.Error())
		return
	}
}
