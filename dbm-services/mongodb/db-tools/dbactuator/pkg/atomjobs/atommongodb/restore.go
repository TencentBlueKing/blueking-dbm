package atommongodb

import (
	"dbm-services/mongodb/db-tools/dbactuator/pkg/jobruntime"
	"dbm-services/mongodb/db-tools/dbactuator/pkg/util"
	"dbm-services/mongodb/db-tools/mongo-toolkit-go/pkg/mymongo"
	"dbm-services/mongodb/db-tools/mongo-toolkit-go/toolkit/logical"
	"dbm-services/mongodb/db-tools/mongo-toolkit-go/toolkit/pitr"
	"encoding/json"
	"fmt"
	"os"
	"path"
	"path/filepath"
	"strings"

	"github.com/go-playground/validator/v10"
	"github.com/pkg/errors"
	"go.mongodb.org/mongo-driver/mongo"
)

// BsTaskArg 备份任务，作为参数传入
type BsTaskArg struct {
	TaskId   string `json:"task_id"`
	FileName string `json:"file_name"`
}

// 回档
// 1. 将备份文件解压到临时目录.
// 2. 检查目标MongoDB中，没有要恢复的库和表.
// 3. 执行恢复，并将恢复日志写入到文件中.
// 4. 检查恢复日志，如果有错误，返回错误.
// 5. 删除临时目录

// restoreParam 备份任务参数，由前端传入
type restoreParam struct {
	IP            string `json:"ip"`
	Port          int    `json:"port"`
	AdminUsername string `json:"adminUsername"`
	AdminPassword string `json:"adminPassword"`
	InstanceType  string `json:"instanceType"`

	Args struct {
		RecoverDir string      `json:"recoverDir"` // /data/dbbak/recover_mg/
		SrcFile    []BsTaskArg `json:"srcFile"`    // 目前只需要1个文件，但是为了兼容，还是使用数组.
		IsPartial  bool        `json:"isPartial"`  // 为true时，备份指定库和表
		Oplog      bool        `json:"oplog"`      // 是否备份oplog，只有在IsPartial为false可为true
		NsFilter   NsFilterArg `json:"nsFilter"`
		// LocalFile 是本机已有的 dump 包。绝对路径，或 recoverDir 下的文件名。设置后不再读 srcFile。
		LocalFile string `json:"localFile"`
		// SkipExistCheck 跳过「目标库表必须不存在」检查。
		// 分片集群的多个 shard 包会先后导入同一批用户表，后面的包要追加数据。
		SkipExistCheck bool `json:"skipExistCheck"`
	} `json:"Args"`
}

type restoreJob struct {
	BaseJob
	param           *restoreParam
	BinDir          string
	MongoRestoreBin string
	MongoInst       *mymongo.MongoHost
	MongoClient     *mongo.Client
}

func (s *restoreJob) Param() string {
	o, _ := json.MarshalIndent(restoreParam{}, "", "\t")
	return string(o)
}

// NewRestoreJob 实例化结构体
func NewRestoreJob() jobruntime.JobRunner {
	return &restoreJob{}
}

// Name 获取原子任务的名字
func (s *restoreJob) Name() string {
	return "mongodb_restore"
}

// Run 运行原子任务
func (s *restoreJob) Run() error {

	type execFunc struct {
		name string
		f    func() error
	}
	for _, f := range []execFunc{
		{"checkDstMongo", s.checkDstMongo},
		{"doLogicalRestore", s.doLogicalRestore},
	} {
		s.runtime.Logger.Info("Run %s start", f.name)
		if err := f.f(); err != nil {
			s.runtime.Logger.Error("Run %s failed. err %s", f.name, err.Error())
			return errors.Wrap(err, f.name)
		}
		s.runtime.Logger.Info("Run %s done", f.name)
	}
	return nil
}

// checkDstMongo 检查目标MongoDB中，没有要恢复的库和表.
func (s *restoreJob) checkDstMongo() error {
	// todo Check Filter Args
	if s.param.Args.SkipExistCheck {
		return nil
	}
	if s.param.Args.IsPartial {
		// 1. 按照db和col过滤，检查目标库表是否已经存在. 如果存在，报错.
		filter := logical.NewNsFilter(s.param.Args.NsFilter.DbList,
			s.param.Args.NsFilter.IgnoreDbList,
			s.param.Args.NsFilter.ColList,
			s.param.Args.NsFilter.IgnoreColList)

		dbColList, err := logical.GetDbCollectionWithFilter(s.MongoInst.Host, s.MongoInst.Port,
			s.MongoInst.User, s.MongoInst.Pass, s.MongoInst.AuthDb, filter, true)
		if err != nil {
			return errors.Wrap(err, "GetDbCollectionWithFilter")
		}
		if len(dbColList) > 0 {
			return errors.New("some db or col already exists")
		}
	}

	return nil
}

// doLogicalRestore do Restore From a File
func (s *restoreJob) doLogicalRestore() error {
	log := s.runtime.Logger
	helper := logical.NewMongoRestoreHelper(s.MongoInst, s.MongoRestoreBin, s.param.AdminUsername,
		s.param.AdminPassword, "admin", s.OsUser)
	// SkipExistCheck 的调用方（数据迁移）已在流程层校验目标为空，且要把多个 shard 包
	// 追加导入同一集合；重复 _id（含分片孤儿文档、节点重试重放）跳过而不是中止。
	helper.ContinueOnDupKey = s.param.Args.SkipExistCheck

	srcFilePath, err := s.resolveSrcFile()
	if err != nil {
		return err
	}
	fileSize, err := util.GetFileSize(srcFilePath)
	if err != nil {
		return errors.Wrap(err, "GetFileSize")
	}

	log.Info("start untar file %s, fileSize %d", srcFilePath, fileSize)
	dstDir, err := logical.UntarFile(srcFilePath)
	if err != nil {
		return errors.Wrap(err, "UntarFile")
	}
	log.Info("end untar file %s, dstDir %s", srcFilePath, dstDir)
	dstDirWithDump, err := locateDumpRoot(dstDir)
	if err != nil {
		return err
	}
	log.Info("dump root %s", dstDirWithDump)

	// dbm系统产生的表. 不需要重复导入.
	deletedCol, err := s.removeDbmSysNs(dstDirWithDump)
	if err != nil {
		return errors.Wrap(err, "removeDbmSysNs")
	} else {
		log.Info("removeDbmSysNs File: %+v", deletedCol)
	}
	// get DbCollection from Dir
	dbColList, err := logical.GetDbCollectionFromDir(dstDirWithDump)
	if err != nil {
		return errors.Wrap(err, "GetDbCollectionFromDir")
	}

	// 导入部分表时，要删除掉不需要的库和表文件.
	s.removeNsByFilter(dbColList, dstDirWithDump)

	// 检查文件是否已存在.

	// 2. 执行恢复，并将恢复日志写入到文件中.
	restoreLog, err := helper.Restore(dstDirWithDump, dstDir, s.param.Args.Oplog)
	if err != nil && !s.param.Args.SkipExistCheck {
		lines, err2 := util.GetLastLine(restoreLog, 5)
		if err2 != nil || len(lines) == 0 {
			log.Error("restore failed. get restore log failed, err: %v", err2)
		} else {
			log.Error("restore failed. try to print last %d line of restore.log...", len(lines))
			for _, line := range lines {
				log.Error("restore.log %s", line)
			}
		}
		return errors.Wrap(err, "RestoreFailed")
	}
	if err != nil {
		// 追加模式下 mongorestore 可能因文档失败返回非零，交给下面的日志判定区分真假失败。
		log.Error("restore returned %v in append mode, checking restore log", err)
	}

	restoreSucc, restoreFailed, restoreErr := logical.CheckRestoreLog(restoreLog)
	log.Info("CheckRestoreLog: succ: %d, failed: %d, err: %v", restoreSucc, restoreFailed, restoreErr)
	if restoreErr != nil {
		log.Error("checkRestoreLog error: %s", restoreErr)
		return restoreErr
	} else if restoreFailed > 0 {
		if s.param.Args.SkipExistCheck {
			dupCount, dupErr := logical.CountDuplicateKeyErrors(restoreLog)
			if dupErr == nil && dupCount >= restoreFailed {
				log.Info(
					"%d document restore succ, %d duplicate-key documents skipped in append mode",
					restoreSucc, restoreFailed,
				)
				restoreFailed = 0
			}
		}
	}
	if restoreFailed > 0 {
		log.Error("%d document restore succ, %d document restore failed", restoreSucc, restoreFailed)
		return errors.Errorf("%d document restore succ, %d document restore failed", restoreSucc, restoreFailed)
	}

	if err := os.RemoveAll(dstDirWithDump); err != nil {
		log.Error("remove %s failed %v", dstDir, err)
		return errors.Wrap(err, fmt.Sprintf("remove %s failed", dstDir))
	}
	log.Info("remove %s success", dstDir)
	return nil
}

// removeDbmSysNs TODO
// 删除掉 admin/gcs.backup文件
// 删除掉 test/dbmon_heartbeat文件
// 删除掉 test/dbmon_heartbeat文件
func (s *restoreJob) removeDbmSysNs(dstDir string) ([]string, error) {
	var colList = [][2]string{
		{"admin", "gcs.backup"},
		{"test", "dbmon.heartbeat"},
		{"test", "dbmon_heartbeat"},
	}
	var deletedCol []string

	for _, row := range colList {
		db, col := row[0], row[1]
		var toDelFileList []string
		toDelFileList = append(toDelFileList,
			fmt.Sprintf("%s/%s/%s.bson", dstDir, db, col),
			fmt.Sprintf("%s/%s/%s.bson.gz", dstDir, db, col),
			fmt.Sprintf("%s/%s/%s.metadata.json", dstDir, db, col),
		)
		ndel := 0
		for _, file := range toDelFileList {
			if !util.FileExists(file) {
				continue
			}
			err := os.Remove(file)
			if err != nil {
				return nil, errors.Wrap(err, fmt.Sprintf("Remove %s", file))
			}
			ndel++
		}
		if ndel > 0 {
			deletedCol = append(deletedCol, fmt.Sprintf("%s.%s", db, col))
		}
	}
	return deletedCol, nil
}

func dbIgnored(ignore []string, db string) bool {
	for _, name := range ignore {
		if name == db {
			return true
		}
	}
	return false
}

func (s *restoreJob) removeNsByFilter(dbColList []logical.DbCollection, dstDir string) error {
	// 导入部分表时，要删除掉不需要的库和表文件.
	if !s.param.Args.IsPartial {
		return nil
	}
	filter := logical.NewNsFilter(s.param.Args.NsFilter.DbList, s.param.Args.NsFilter.IgnoreDbList,
		s.param.Args.NsFilter.ColList, s.param.Args.NsFilter.IgnoreColList)

	// todo 支持部分恢复 这里要删除掉不需要的库和表文件.
	for _, row := range dbColList {
		// 部分回档默认保留 admin（账号）。调用方把 admin 放进 ignore_dbs 时要删掉，避免数据迁移把源集群账号灌进目标。
		if row.Db == "admin" && !dbIgnored(s.param.Args.NsFilter.IgnoreDbList, "admin") {
			continue
		}
		matchList, notMatchList := filter.FilterTbV2(row.Db, row.Col)
		if len(matchList) == 0 {
			os.RemoveAll(fmt.Sprintf("%s/%s", dstDir, row.Db))
			continue
		}
		for _, col := range notMatchList {
			var toDelFileList []string
			toDelFileList = append(toDelFileList,
				fmt.Sprintf("%s/%s/%s.bson", dstDir, row.Db, col),
				fmt.Sprintf("%s/%s/%s.bson.gz", dstDir, row.Db, col),
				fmt.Sprintf("%s/%s/%s.metadata.json", dstDir, row.Db, col),
			)
			for _, file := range toDelFileList {
				if !util.FileExists(file) {
					continue
				}
				err := os.Remove(file)
				if err != nil {
					return errors.Wrap(err, fmt.Sprintf("Remove %s", file))
				}
			}
		}
	}
	return nil

}

// Retry 重试
func (s *restoreJob) Retry() uint {
	// do nothing
	return 2
}

// Rollback 回滚
func (s *restoreJob) Rollback() error {
	return nil
}

// Init 初始化
func (s *restoreJob) Init(runtime *jobruntime.JobGenericRuntime) error {
	// 获取安装参数
	s.runtime = runtime
	s.OsUser = ""

	if err := s.checkParams(); err != nil {
		s.runtime.Logger.Error("%s", err.Error())
		return err
	}

	if !util.FileExists(s.param.Args.RecoverDir) {
		return errors.New("recover dir is empty")
	}

	// prepare mongo client and mongodump path
	s.MongoInst = mymongo.NewMongoHost(
		s.param.IP, fmt.Sprintf("%d", s.param.Port),
		"admin", s.param.AdminUsername, s.param.AdminPassword, "", s.param.IP)

	// prepare mongo client and mongodump path
	client, err := s.MongoInst.Connect()
	if err != nil {
		return errors.Wrap(err, "Connect")
	}
	version, err := mymongo.GetMongoServerVersion(client)
	if err != nil {
		return errors.Wrap(err, "GetMongoServerVersion")
	}

	// Set Tools Path
	s.MongoRestoreBin, err = pitr.GetMongoRestoreBin(version)
	if err != nil {
		return errors.Wrap(err, "get mongorestore")
	}

	return nil
}

// locateDumpRoot 返回含库目录的 dump 根。
// 备份系统产物是 <extracted>/dump/<db>/*.bson；mongodump -o 直接写成 <extracted>/<db>/*.bson。
func locateDumpRoot(extracted string) (string, error) {
	withDump := path.Join(extracted, "dump")
	if util.FileExists(withDump) {
		return withDump, nil
	}
	entries, err := os.ReadDir(extracted)
	if err != nil {
		return "", errors.Wrap(err, "read extracted dir")
	}
	for _, ent := range entries {
		if !ent.IsDir() {
			continue
		}
		sub, err := os.ReadDir(path.Join(extracted, ent.Name()))
		if err != nil {
			return "", errors.Wrap(err, "read db dir")
		}
		for _, f := range sub {
			name := f.Name()
			if strings.HasSuffix(name, ".bson") || strings.HasSuffix(name, ".bson.gz") {
				return extracted, nil
			}
		}
	}
	return "", errors.Errorf("dump dir not found under %s", extracted)
}

// resolveSrcFile 优先使用本机 localFile，否则使用 recoverDir 下的 srcFile[0]。
func (s *restoreJob) resolveSrcFile() (string, error) {
	if s.param.Args.LocalFile != "" {
		if filepath.IsAbs(s.param.Args.LocalFile) {
			return s.param.Args.LocalFile, nil
		}
		return filepath.Join(s.param.Args.RecoverDir, s.param.Args.LocalFile), nil
	}
	if len(s.param.Args.SrcFile) == 0 || s.param.Args.SrcFile[0].FileName == "" {
		return "", errors.New("srcFile or localFile is required")
	}
	return filepath.Join(s.param.Args.RecoverDir, s.param.Args.SrcFile[0].FileName), nil
}

// checkParams 校验参数
func (s *restoreJob) checkParams() error {
	if err := json.Unmarshal([]byte(s.runtime.PayloadDecoded), &s.param); err != nil {
		err = errors.Wrap(err, "payload json.Unmarshal failed")
		s.runtime.Logger.Error("%s", err.Error())
		return err
	}

	validate := validator.New()
	if err := validate.Struct(s.param); err != nil {
		return errors.Wrap(err, "validate params")
	}

	return nil
}
