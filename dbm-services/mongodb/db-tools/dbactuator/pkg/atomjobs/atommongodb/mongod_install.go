package atommongodb

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"dbm-services/common/go-pubpkg/mycmd"
	"dbm-services/mongodb/db-tools/dbactuator/pkg/common"
	"dbm-services/mongodb/db-tools/dbactuator/pkg/consts"
	"dbm-services/mongodb/db-tools/dbactuator/pkg/jobruntime"
	"dbm-services/mongodb/db-tools/dbactuator/pkg/util"

	"github.com/go-playground/validator/v10"
)

/*

1.预检查
检查输入的参数   检查端口是否合规  检查安装包 检查端口是否被使用（如果使用，则检查是否是mongodb服务）

2.解压安装包 判断是否已经解压过，版本是否正确
解压文件 做软链接 修改文件属主

3.安装 判断目录是否已被创建
创建相关各级目录-判断目录是否已经创建过 修改目录属主  创建配置文件(noauth, auth) 创建dbtype文件 复制集创建key文件

4.启动服务
以noauth启动服务

*/

// MongoDBPortMin MongoDB最小端口
const MongoDBPortMin = 27000

// MongoDBPortMax MongoDB最大端口
const MongoDBPortMax = 29999

// DefaultPerm 创建目录、文件的默认权限
const DefaultPerm = 0755

const (
	installFileLockWaitTimeout     = 5 * time.Minute
	installFileLockPermWaitTimeout = 5 * time.Second
	installFileLockLogInterval     = 10 * time.Second
	installFileLockRetryBackoff    = 1 * time.Second
	dbToolsChownTimeout            = 60 * time.Second
	dbToolsLockFileName            = ".mg.lock"
	mongoToolsMarkerDir            = "mongotools"
)

// MongoDBConfParams 配置文件参数
type MongoDBConfParams struct {
	common.MediaPkg `json:"mediapkg"`
	// DbToolsPkg 为可选参数；nil 表示旧调用方或 E2E 未传，跳过 mongotools 部署
	DbToolsPkg   *common.MediaPkg `json:"dbtools_pkg,omitempty"`
	IP           string           `json:"ip" validate:"required"`
	Port         int              `json:"port" validate:"required"`
	DbVersion    string           `json:"dbVersion" validate:"required"`
	InstanceType string           `json:"instanceType" validate:"required"` // mongos mongod
	SetId        string           `json:"setId" validate:"required"`        // 复制集为集群id，cluster为集群id+序号
	KeyFile      string           `json:"keyFile" validate:"required"`      // keyFile的内容 app-setId
	Auth         bool             `json:"auth"`                             // true：以验证方式启动mongod false：以非验证方式启动mongod
	ClusterRole  string           `json:"clusterRole"`                      // 部署cluster时填写，shardsvr  configsvr；部署复制集时为空
	DbConfig     struct {
		SlowOpThresholdMs int    `json:"slowOpThresholdMs"`
		CacheSizeGB       int    `json:"cacheSizeGB"`
		OplogSizeMB       int    `json:"oplogSizeMB" validate:"required"`
		Destination       string `json:"destination"`
	} `json:"dbConfig" validate:"required"`
}

// MongoDBInstall MongoDB安装
type MongoDBInstall struct {
	BaseJob
	runtime               *jobruntime.JobGenericRuntime
	BinDir                string
	BackupDir             string
	DataDir               string
	OsUser                string // MongoDB安装在哪个用户下
	OsGroup               string
	ConfParams            *MongoDBConfParams
	DbpathDir             string
	BackupPath            string
	AuthConfFilePath      string
	AuthConfFileContent   []byte
	NoAuthConfFilePath    string
	NoAuthConfFileContent []byte
	DbTypeFilePath        string
	LogPath               string
	PidFilePath           string
	KeyFilePath           string
	InstallPackagePath    string
	LockFilePath          string // 锁文件路径
	DbToolsDir            string
	DbToolsMgDir          string
	DbToolsCacheDir       string
	DbToolsPackagePath    string
	DbToolsLockFilePath   string
	chownRunner           func(args ...string) error // 单测可注入，nil 时走 mycmd chown
}

// NewMongoDBInstall 实例化结构体
func NewMongoDBInstall() jobruntime.JobRunner {
	return &MongoDBInstall{}
}

// Name 获取原子任务的名字
func (m *MongoDBInstall) Name() string {
	return "mongod_install"
}

// Run 运行原子任务
func (m *MongoDBInstall) Run() error {
	// 进行校验
	status, err := m.checkParams()
	if err != nil {
		return err
	}
	if status {
		// mongod 已安装且版本配置一致，仍幂等确保 dbtools 已部署
		if err = m.installDbTools(); err != nil {
			return fmt.Errorf("mongod already installed, but install dbtools failed: %w", err)
		}
		return nil
	}

	// 解压安装包并修改属主
	if err = m.unTarAndCreateSoftLink(); err != nil {
		return err
	}

	// 创建目录并修改属主
	if err = m.mkdir(); err != nil {
		return err
	}

	// 部署 dbtools (mongotools.tar.gz) 到 /home/mysql/dbtools/mg/ 并修改属主
	if err = m.installDbTools(); err != nil {
		return err
	}

	// 创建配置文件，key文件并修改属主
	if err = m.createFile(); err != nil {
		return err
	}

	// 启动服务
	if err = m.startup(); err != nil {
		return err
	}

	return nil
}

// Retry 重试
func (m *MongoDBInstall) Retry() uint {
	return 2
}

// Rollback 回滚
func (m *MongoDBInstall) Rollback() error {
	return nil
}

// Init 初始化
func (m *MongoDBInstall) Init(runtime *jobruntime.JobGenericRuntime) error {
	// 获取安装参数
	m.runtime = runtime
	m.runtime.Logger.Info("start to init")
	m.BinDir = consts.GetMongoBinDir()
	m.BackupDir = consts.GetMongoBackupDir()
	m.DataDir = consts.GetMongoDataDir()
	m.OsUser = consts.GetProcessUser()
	m.OsGroup = consts.GetProcessUserGroup()

	// 获取MongoDB配置文件参数
	if err := json.Unmarshal([]byte(m.runtime.PayloadDecoded), &m.ConfParams); err != nil {
		m.runtime.Logger.Error("get parameters of mongodb config file fail by json.Unmarshal, error:%s", err)
		return fmt.Errorf("get parameters of mongodb config file fail by json.Unmarshal, error:%s", err)
	}

	// 获取信息
	m.InstallPackagePath = m.ConfParams.MediaPkg.GetAbsolutePath()
	m.DbToolsDir = consts.DbToolsPath
	m.DbToolsMgDir = filepath.Join(consts.DbToolsPath, "mg")
	m.DbToolsCacheDir = consts.PackageCachePath
	// 锁文件放在 /home/mysql/dbtools/.mg.lock，便于与以 mysql 运行的 install_dbmon 共用
	m.DbToolsLockFilePath = filepath.Join(consts.DbToolsPath, dbToolsLockFileName)
	if m.ConfParams.DbToolsPkg != nil {
		m.DbToolsPackagePath = filepath.Join(consts.PackageSavePath, filepath.Base(m.ConfParams.DbToolsPkg.Pkg))
	}

	// 设置各种路径
	strPort := strconv.Itoa(m.ConfParams.Port)
	m.DbpathDir = filepath.Join(m.DataDir, "mongodata", strPort, "db")
	m.BackupPath = filepath.Join(m.BackupDir, "dbbak")
	m.AuthConfFilePath = filepath.Join(m.DataDir, "mongodata", strPort, "mongo.conf")
	m.NoAuthConfFilePath = filepath.Join(m.DataDir, "mongodata", strPort, "noauth.conf")
	m.LogPath = filepath.Join(m.BackupDir, "mongolog", strPort, "mongo.log")
	PidFileName := fmt.Sprintf("pid.%s", strPort)
	m.PidFilePath = filepath.Join(m.DataDir, "mongodata", strPort, PidFileName)
	m.KeyFilePath = filepath.Join(m.DataDir, "mongodata", strPort, "key_of_mongo")
	m.DbTypeFilePath = filepath.Join(m.DataDir, "mongodata", strPort, "dbtype")
	m.LockFilePath = filepath.Join("/tmp", "mongoinstall.lock")

	m.runtime.Logger.Info("init successfully")

	// 生成配置文件内容
	if err := m.makeConfContent(); err != nil {
		return err
	}

	return nil
}

// makeConfContent 生成配置文件内容
func (m *MongoDBInstall) makeConfContent() error {
	mainVersion, err := strconv.Atoi(strings.Split(m.ConfParams.DbVersion, ".")[0])
	if err != nil {
		return err
	}

	// mongodb 3.0及以上得到配置文件内容
	if mainVersion >= 3 {
		m.runtime.Logger.Info("start to make mongodb config file content")
		conf := common.NewYamlMongoDBConf()
		conf.Storage.DbPath = m.DbpathDir
		conf.Storage.Engine = "wiredTiger"
		conf.Storage.WiredTiger.EngineConfig.CacheSizeGB = m.ConfParams.DbConfig.CacheSizeGB
		conf.Replication = &common.Replication{
			OplogSizeMB: m.ConfParams.DbConfig.OplogSizeMB,
			ReplSetName: m.ConfParams.SetId,
		}
		conf.SystemLog.LogAppend = true
		conf.SystemLog.Path = m.LogPath
		conf.SystemLog.Destination = "file"
		conf.ProcessManagement.Fork = true
		conf.ProcessManagement.PidFilePath = m.PidFilePath
		conf.Net.Port = m.ConfParams.Port
		conf.Net.BindIp = strings.Join([]string{"127.0.0.1", m.ConfParams.IP}, ",")
		conf.Net.WireObjectCheck = false
		conf.OperationProfiling.SlowOpThresholdMs = m.ConfParams.DbConfig.SlowOpThresholdMs
		if m.ConfParams.ClusterRole != "" {
			conf.Sharding = &common.Sharding{
				ClusterRole: m.ConfParams.ClusterRole,
			}
		}

		// 获取非验证配置文件内容
		m.NoAuthConfFileContent, err = conf.GetConfContent()
		if err != nil {
			m.runtime.Logger.Error("version:%s make mongodb no auth config file content fail, error:%s", m.ConfParams.DbVersion, err)
			return fmt.Errorf("version:%s make mongodb no auth config file content fail, error:%s",
				m.ConfParams.DbVersion, err)
		}
		conf.Security = &common.Security{
			KeyFile: m.KeyFilePath,
		}
		// 获取验证配置文件内容
		m.AuthConfFileContent, err = conf.GetConfContent()
		if err != nil {
			m.runtime.Logger.Error("version:%s make mongodb auth config file content fail, error:%s", m.ConfParams.DbVersion, err)
			return fmt.Errorf("version:%s make mongodb auth config file content fail, error:%s",
				m.ConfParams.DbVersion, err)
		}
		m.runtime.Logger.Info("make mongodb config file content successfully")
		return nil
	}

	// mongodb 3.0以下获取配置文件内容
	// 获取非验证配置文件内容
	m.runtime.Logger.Info("start to make mongodb config file content")
	NoAuthConf := common.IniNoAuthMongoDBConf
	AuthConf := common.IniAuthMongoDBConf
	replSet := m.ConfParams.SetId
	NoAuthConf = strings.Replace(NoAuthConf, "{{replSet}}", replSet, -1)
	AuthConf = strings.Replace(AuthConf, "{{replSet}}", replSet, -1)
	NoAuthConf = strings.Replace(NoAuthConf, "{{dbpath}}", m.DbpathDir, -1)
	AuthConf = strings.Replace(AuthConf, "{{dbpath}}", m.DbpathDir, -1)
	NoAuthConf = strings.Replace(NoAuthConf, "{{logpath}}", m.LogPath, -1)
	AuthConf = strings.Replace(AuthConf, "{{logpath}}", m.LogPath, -1)
	NoAuthConf = strings.Replace(NoAuthConf, "{{pidfilepath}}", m.PidFilePath, -1)
	AuthConf = strings.Replace(AuthConf, "{{pidfilepath}}", m.PidFilePath, -1)
	strPort := strconv.Itoa(m.ConfParams.Port)
	NoAuthConf = strings.Replace(NoAuthConf, "{{port}}", strPort, -1)
	AuthConf = strings.Replace(AuthConf, "{{port}}", strPort, -1)
	bindIP := strings.Join([]string{"127.0.0.1", m.ConfParams.IP}, ",")
	NoAuthConf = strings.Replace(NoAuthConf, "{{bind_ip}}", bindIP, -1)
	AuthConf = strings.Replace(AuthConf, "{{bind_ip}}", bindIP, -1)
	strOplogSize := strconv.Itoa(m.ConfParams.DbConfig.OplogSizeMB)
	NoAuthConf = strings.Replace(NoAuthConf, "{{oplogSize}}", strOplogSize, -1)
	AuthConf = strings.Replace(AuthConf, "{{oplogSize}}", strOplogSize, -1)
	NoAuthConf = strings.Replace(NoAuthConf, "{{instanceRole}}", m.ConfParams.ClusterRole, -1)
	AuthConf = strings.Replace(AuthConf, "{{instanceRole}}", m.ConfParams.ClusterRole, -1)
	AuthConf = strings.Replace(AuthConf, "{{keyFile}}", m.KeyFilePath, -1)
	m.NoAuthConfFileContent = []byte(NoAuthConf)
	m.AuthConfFileContent = []byte(AuthConf)
	m.runtime.Logger.Info("make mongodb config file content successfully")

	return nil
}

// checkPortUsed 检查端口是否被使用
func (m *MongoDBInstall) checkPortUsed() (bool, error) {
	m.runtime.Logger.Info("start to validate port if it has been used")
	flag, _ := util.CheckPortIsInUse(m.ConfParams.IP, strconv.Itoa(m.ConfParams.Port))
	if flag {
		// 校验端口是否是mongod进程，复用统一的 pid+端口判活
		_, procName, err := common.GetMongoPidAndNameByPort(m.ConfParams.Port)
		if err != nil {
			m.runtime.Logger.Warn("get process by port:%d fail, error:%s", m.ConfParams.Port, err)
		}
		if strings.Contains(procName, "mongod") {
			// 检查配置文件是否一致，读取已有配置文件与新生成的配置文件内容对比
			content, _ := os.ReadFile(m.AuthConfFilePath)
			if strings.Compare(string(content), string(m.AuthConfFileContent)) == 0 {
				// 检查mongod版本
				version, err := common.CheckMongoVersion(m.BinDir, "mongod")
				if err != nil {
					m.runtime.Logger.Error("mongod has been installed, port:%d, check mongod version fail. error:%s", m.ConfParams.Port, version)
					return false, fmt.Errorf("mongod has been installed, port:%d, check mongod version fail. error:%s",
						m.ConfParams.Port, version)
				}
				// 兼容 major.minor 版本号(如 dbVersion 4.2 与二进制 4.2.25)，按主次版本对齐忽略 patch
				if versionMajorMinor(version) == versionMajorMinor(m.ConfParams.DbVersion) {
					m.runtime.Logger.Info("mongod has been installed, port:%d, version:%s", m.ConfParams.Port, version)
					return true, nil
				}
				m.runtime.Logger.Error("other mongod has been installed, port:%d, version:%s", m.ConfParams.Port, version)
				return false, fmt.Errorf("other mongod has been installed, port:%d, version:%s",
					m.ConfParams.Port, version)
			}

		}
		m.runtime.Logger.Error("validate port if it has been used, port:%d is used by other process", m.ConfParams.Port)
		return false, fmt.Errorf("validate port if it has been used, port:%d is used by other process",
			m.ConfParams.Port)
	}
	return false, nil
}

// checkParams 校验参数 检查输入的参数   检查端口是否合规  检查安装包 检查端口是否被使用（如果使用，则检查是否是mongodb服务）
func (m *MongoDBInstall) checkParams() (bool, error) {
	// 校验MongoDB配置文件
	m.runtime.Logger.Info("start to validate parameters")
	validate := validator.New()
	m.runtime.Logger.Info("start to validate parameters of mongodb config file")
	if err := validate.Struct(m.ConfParams); err != nil {
		m.runtime.Logger.Error("validate parameters of mongodb config file fail, error:%s", err)
		return false, fmt.Errorf("validate parameters of mongodb config file fail, error:%s", err)
	}
	// 校验port是否合规
	m.runtime.Logger.Info("start to validate port if it is correct")
	if m.ConfParams.Port < MongoDBPortMin || m.ConfParams.Port > MongoDBPortMax {
		m.runtime.Logger.Error("validate port if it is correct, port is not within defalut range [%d,%d]", MongoDBPortMin, MongoDBPortMax)
		return false, fmt.Errorf("validate port if it is correct, port is not within defalut range [%d,%d]",
			MongoDBPortMin, MongoDBPortMax)
	}

	// 校验安装包是否存在，md5值是否一致
	m.runtime.Logger.Info("start to validate install package")
	if flag := util.FileExists(m.InstallPackagePath); !flag {
		m.runtime.Logger.Error("validate install package, %s is not existed", m.InstallPackagePath)
		return false, fmt.Errorf("validate install file, %s is not existed",
			m.InstallPackagePath)
	}
	md5, _ := util.GetFileMd5(m.InstallPackagePath)
	if m.ConfParams.MediaPkg.PkgMd5 != md5 {
		m.runtime.Logger.Error("validate install package md5 fail, md5 is incorrect")
		return false, fmt.Errorf("validate install package md5 fail, md5 is incorrect")
	}

	// 如传入 dbtools_pkg，校验其文件存在且 md5 一致
	if m.ConfParams.DbToolsPkg != nil {
		m.runtime.Logger.Info("start to validate dbtools package")
		if flag := util.FileExists(m.DbToolsPackagePath); !flag {
			m.runtime.Logger.Error("validate dbtools package, %s is not existed", m.DbToolsPackagePath)
			return false, fmt.Errorf("validate dbtools package, %s is not existed", m.DbToolsPackagePath)
		}
		dbToolsMd5, err := util.GetFileMd5(m.DbToolsPackagePath)
		if err != nil {
			m.runtime.Logger.Error("validate dbtools package md5 fail, error:%s", err)
			return false, fmt.Errorf("validate dbtools package md5 fail, error:%s", err)
		}
		if m.ConfParams.DbToolsPkg.PkgMd5 != dbToolsMd5 {
			m.runtime.Logger.Error("validate dbtools package md5 fail, md5 is incorrect")
			return false, fmt.Errorf("validate dbtools package md5 fail, md5 is incorrect")
		}
	}

	// 校验端口是否使用
	flag, err := m.checkPortUsed()
	if err != nil {
		return false, err
	}
	if flag {
		return true, nil
	}

	// 检查数据文件目录是否存在
	if util.FileExists(m.DbpathDir) {
		m.runtime.Logger.Info("start to validate data file directory if it is empty")
		dirs, err := os.ReadDir(m.DbpathDir)
		if err != nil {
			m.runtime.Logger.Error("validate data file directory fail, error:%s", err)
			return false, fmt.Errorf("validate data file directory fail, error:%s", err)
		}
		if len(dirs) > 0 {
			m.runtime.Logger.Error("validate data file directory, %s is not empty", m.DbpathDir)
			return false, fmt.Errorf("validate data file directory, %s is not empty", m.DbpathDir)
		}
	}
	m.runtime.Logger.Info("validate parameters successfully")
	return false, nil
}

func acquireFileLockWithRuntime(rt *jobruntime.JobGenericRuntime, lockFilePath string) (func(), error) {
	return acquireFileLockWithTimeouts(
		rt, lockFilePath, installFileLockWaitTimeout, installFileLockPermWaitTimeout,
	)
}

func acquireFileLockWithTimeouts(
	rt *jobruntime.JobGenericRuntime,
	lockFilePath string,
	waitTimeout time.Duration,
	permWaitTimeout time.Duration,
) (func(), error) {
	rt.Logger.Info("start to get file lock, lock_file:%s", lockFilePath)
	// 获取锁（带超时，避免无限等待）；打开锁文件遇到瞬时 EACCES/ENOENT 时只在较短 permWaitTimeout 内重试，
	// 避免老机器目录属主为 root 时白等 5 分钟。
	startAt := time.Now()
	nextLogAt := startAt.Add(installFileLockLogInterval)
	var fileLock *common.FileLock
	var err error
	for {
		if fileLock == nil {
			fileLock, err = common.NewFileLock(lockFilePath)
			if err != nil {
				if !os.IsPermission(err) && !os.IsNotExist(err) {
					return nil, fmt.Errorf("create file lock fail, lock_file:%s, err:%w", lockFilePath, err)
				}
				if time.Now().After(startAt.Add(permWaitTimeout)) {
					return nil, fmt.Errorf(
						"open file lock timeout after %s, lock_file:%s, last_err:%w",
						permWaitTimeout, lockFilePath, err,
					)
				}
			}
		}
		if fileLock != nil {
			err = fileLock.Lock()
			if err == nil {
				rt.Logger.Info("get file lock successfully, lock_file:%s", lockFilePath)
				break
			}
		}
		if time.Now().After(startAt.Add(waitTimeout)) {
			if fileLock != nil && fileLock.FD != nil {
				_ = fileLock.FD.Close()
			}
			return nil, fmt.Errorf("get file lock timeout after %s, lock_file:%s, last_err:%w",
				waitTimeout, lockFilePath, err)
		}
		if time.Now().After(nextLogAt) {
			rt.Logger.Warn("waiting file lock, lock_file:%s, elapsed:%s, err:%v",
				lockFilePath, time.Since(startAt), err)
			nextLogAt = time.Now().Add(installFileLockLogInterval)
		}
		time.Sleep(installFileLockRetryBackoff)
	}
	release := func() {
		if unlockErr := fileLock.UnLock(); unlockErr != nil {
			rt.Logger.Warn("release file lock fail, lock_file:%s, err:%v", lockFilePath, unlockErr)
		} else {
			rt.Logger.Info("release file lock successfully, lock_file:%s", lockFilePath)
		}
	}
	return release, nil
}

func (m *MongoDBInstall) acquireFileLock(lockFilePath string) (func(), error) {
	return acquireFileLockWithRuntime(m.runtime, lockFilePath)
}

func (m *MongoDBInstall) runChown(args ...string) error {
	if m.chownRunner != nil {
		return m.chownRunner(args...)
	}
	cmdArgs := make([]any, 0, len(args)+1)
	cmdArgs = append(cmdArgs, "chown")
	for _, a := range args {
		cmdArgs = append(cmdArgs, a)
	}
	_, err := mycmd.New(cmdArgs...).Run(dbToolsChownTimeout)
	return err
}

// ensureDbToolsLockFile 预先创建锁文件并修正属主，确保以 mysql 运行的 install_dbmon 可读写共用
func (m *MongoDBInstall) ensureDbToolsLockFile() error {
	f, err := os.OpenFile(m.DbToolsLockFilePath, os.O_CREATE|os.O_RDWR, 0644)
	if err != nil {
		return fmt.Errorf("create dbtools lock file %s fail, err:%v", m.DbToolsLockFilePath, err)
	}
	_ = f.Close()
	if m.OsUser != "" && m.OsGroup != "" {
		owner := m.OsUser + ":" + m.OsGroup
		if err := m.runChown(owner, m.DbToolsLockFilePath); err != nil {
			return fmt.Errorf("chown dbtools lock file %s fail, err:%v", m.DbToolsLockFilePath, err)
		}
	}
	return nil
}

// chownDbToolsDirs 仅对 DbToolsDir 做非递归 chown -h，只对 DbToolsMgDir 做递归 chown -R。
// DbToolsDir (/home/mysql/dbtools) 可能是指向其他目录的软链接（例如 Redis DbToolsMediaPkg.Install 创建），
// 且可能包含非 mg 的子目录，因此不能对 DbToolsDir 做 -R。
func (m *MongoDBInstall) chownDbToolsDirs() error {
	if m.OsUser == "" || m.OsGroup == "" {
		return nil
	}
	owner := m.OsUser + ":" + m.OsGroup
	if err := m.runChown("-h", owner, m.DbToolsDir); err != nil {
		return fmt.Errorf("chown dbtools dir %s fail, err:%v", m.DbToolsDir, err)
	}
	if err := m.runChown("-R", owner, m.DbToolsMgDir); err != nil {
		return fmt.Errorf("chown dbtools mg dir %s fail, err:%v", m.DbToolsMgDir, err)
	}
	return nil
}

// unTarAndCreateSoftLink 解压安装包，创建软链接并给目录授权
func (m *MongoDBInstall) unTarAndCreateSoftLink() error {
	// 解压目录
	unTarPath := filepath.Join(m.BinDir, m.ConfParams.MediaPkg.GePkgBaseName())

	// soft link目录
	installPath := filepath.Join(m.BinDir, "mongodb")

	// 解压安装包并授权
	// 安装多实例并发执行添加文件锁
	release, err := m.acquireFileLock(m.LockFilePath)
	if err != nil {
		return err
	}
	defer release()

	if err = common.UnTarAndCreateSoftLinkAndChown(m.runtime, m.BinDir,
		m.InstallPackagePath, unTarPath, installPath, m.OsUser, m.OsGroup); err != nil {
		return err
	}

	// 检查mongod版本
	m.runtime.Logger.Info("start to check mongod version")
	version, err := common.CheckMongoVersion(m.BinDir, "mongod")
	if err != nil {
		m.runtime.Logger.Error("%s has been existed, check mongodb version, error:%s", installPath, err)
		return fmt.Errorf("%s has been existed, check mongodb version, error:%s",
			installPath, err)
	}
	// 兼容 major.minor 版本号(如 dbVersion 4.2 与二进制 4.2.25)，按主次版本对齐忽略 patch
	if versionMajorMinor(version) != versionMajorMinor(m.ConfParams.DbVersion) {
		m.runtime.Logger.Error("%s has been existed, check mongodb version, version:%s is incorrect", installPath, version)
		return fmt.Errorf("%s has been existed, check mongodb version, version:%s is incorrect",
			installPath, version)
	}
	m.runtime.Logger.Info("check mongod version successfully")
	return nil
}

// installDbTools 解压 dbtools(mongotools.tar.gz) 到 /home/mysql/dbtools/mg/，并缓存与修正属主。
// 注意：与 install_dbmon 共用 /home/mysql/dbtools/.mg.lock；且绝不主动创建 /data/dbbak，
// 避免在备份盘为 /data1 的机器上改变 consts.GetMongoBackupDir() 的判定结果。
func (m *MongoDBInstall) installDbTools() error {
	if m.ConfParams.DbToolsPkg == nil {
		m.runtime.Logger.Info("dbtools_pkg is not specified, skip installing mongotools")
		return nil
	}

	// 仅在路径本身存在时检查并清理坏软链，避免首次部署打印误导性的 delete badlink 日志
	if _, lstatErr := os.Lstat(m.DbToolsDir); lstatErr == nil {
		if deleted, err := util.TryDeleteBadLink(m.DbToolsDir); err != nil {
			return fmt.Errorf("delete badlink %s fail, err:%v", m.DbToolsDir, err)
		} else if deleted {
			m.runtime.Logger.Info("delete badlink %s", m.DbToolsDir)
		}
	}

	// 仅创建 mg 目录（连同父目录 dbtools），不创建缓存目录 DbToolsCacheDir (/data/dbbak)
	if err := util.MkDirsIfNotExistsWithPerm([]string{m.DbToolsMgDir}, DefaultPerm); err != nil {
		return fmt.Errorf("create dbtools directory %s fail, err:%v", m.DbToolsMgDir, err)
	}

	// 拿锁前先确保锁文件已创建并修正属主为 mysql:mysql，消除 root 属主锁文件残留导致 install_dbmon EACCES 的隐患
	if err := m.ensureDbToolsLockFile(); err != nil {
		return err
	}

	release, err := m.acquireFileLock(m.DbToolsLockFilePath)
	if err != nil {
		return err
	}
	defer release()

	fileName := filepath.Base(m.DbToolsPackagePath)
	prevFile := filepath.Join(m.DbToolsCacheDir, fileName)
	newFile := m.DbToolsPackagePath
	markerDir := filepath.Join(m.DbToolsMgDir, mongoToolsMarkerDir)

	if util.DirExists(markerDir) && fileMd5Eq(prevFile, newFile) {
		// 跳过分支也做一次属主对齐，保证幂等且可自愈
		if err := m.chownDbToolsDirs(); err != nil {
			return err
		}
		if m.OsUser != "" && m.OsGroup != "" && util.FileExists(prevFile) {
			owner := m.OsUser + ":" + m.OsGroup
			if err := m.runChown(owner, prevFile); err != nil {
				return fmt.Errorf("chown cached dbtools file %s fail, err:%v", prevFile, err)
			}
		}
		m.runtime.Logger.Info(
			"installDbTools %s to %s skipped. Because the MD5 value of the file has not changed.",
			newFile, m.DbToolsMgDir)
		return nil
	}

	// 严格按「解压 -> 修正属主 -> 写缓存」顺序执行，避免 chown 失败后缓存已写入导致重试被跳过
	if _, err := untarMedia("", newFile, m.DbToolsMgDir); err != nil {
		return fmt.Errorf("untar dbtools %s to %s fail, err:%v", newFile, m.DbToolsMgDir, err)
	}
	if err := m.chownDbToolsDirs(); err != nil {
		return err
	}

	if util.DirExists(m.DbToolsCacheDir) {
		if err := cpfile(newFile, prevFile); err != nil {
			return fmt.Errorf("cache dbtools %s to %s fail, err:%v", newFile, prevFile, err)
		}
		if m.OsUser != "" && m.OsGroup != "" {
			owner := m.OsUser + ":" + m.OsGroup
			if err := m.runChown(owner, prevFile); err != nil {
				return fmt.Errorf("chown cached dbtools file %s fail, err:%v", prevFile, err)
			}
		}
	} else {
		m.runtime.Logger.Warn(
			"dbtools cache dir %s does not exist, skip caching %s",
			m.DbToolsCacheDir, fileName)
	}

	m.runtime.Logger.Info("installDbTools %s to %s done", newFile, m.DbToolsMgDir)
	return nil
}

// mkdir 创建相关目录并给目录授权
func (m *MongoDBInstall) mkdir() error {
	// 创建日志文件目录
	logPathDir, _ := filepath.Split(m.LogPath)
	m.runtime.Logger.Info("start to create log directory")
	if err := util.MkDirsIfNotExistsWithPerm([]string{logPathDir}, DefaultPerm); err != nil {
		m.runtime.Logger.Error("create log directory fail, error:%s", err)
		return fmt.Errorf("create log directory fail, error:%s", err)
	}
	m.runtime.Logger.Info("create log directory successfully")

	// 创建数据文件目录
	m.runtime.Logger.Info("start to create data directory")
	if err := util.MkDirsIfNotExistsWithPerm([]string{m.DbpathDir}, DefaultPerm); err != nil {
		m.runtime.Logger.Error("create data directory fail, error:%s", err)
		return fmt.Errorf("create data directory fail, error:%s", err)
	}
	m.runtime.Logger.Info("create data directory successfully")

	// 创建备份文件目录
	m.runtime.Logger.Info("start to create backup directory")
	if err := util.MkDirsIfNotExistsWithPerm([]string{m.BackupDir}, DefaultPerm); err != nil {
		m.runtime.Logger.Error("create backup directory fail, error:%s", err)
		return fmt.Errorf("create backup directory fail, error:%s", err)
	}
	m.runtime.Logger.Info("create backup directory successfully")

	// 修改目录属主
	m.runtime.Logger.Info("start to execute chown command for dbPath, logPath and backupPath")
	if _, err := mycmd.New("chown", "-R", m.OsUser+":"+m.OsGroup, filepath.Join(logPathDir, "../")).Run(60 * time.Second); err != nil {
		m.runtime.Logger.Error("chown log directory fail, error:%s", err)
		return fmt.Errorf("chown log directory fail, error:%s", err)
	}
	if _, err := mycmd.New("chown", "-R", m.OsUser+":"+m.OsGroup, filepath.Join(m.DbpathDir, "../../")).Run(60 * time.Second); err != nil {
		m.runtime.Logger.Error("chown data directory fail, error:%s", err)
		return fmt.Errorf("chown data directory fail, error:%s", err)
	}
	if _, err := mycmd.New("chown", "-R", m.OsUser+":"+m.OsGroup, m.BackupDir).Run(60 * time.Second); err != nil {
		m.runtime.Logger.Error("chown backup directory fail, error:%s", err)
		return fmt.Errorf("chown backup directory fail, error:%s", err)
	}
	m.runtime.Logger.Info("execute chown command for dbPath, logPath and backupPath successfully")
	return nil
}

// createFile 创建配置文件以及key文件
func (m *MongoDBInstall) createFile() error {
	if err := common.CreateConfKeyDbTypeAndChown(
		m.runtime, m.AuthConfFilePath, m.AuthConfFileContent, m.OsUser, m.OsGroup, m.NoAuthConfFilePath,
		m.NoAuthConfFileContent, m.KeyFilePath, m.ConfParams.KeyFile, m.DbTypeFilePath,
		m.ConfParams.InstanceType, DefaultPerm); err != nil {
		return err
	}
	return nil
}

// startup 启动服务
func (m *MongoDBInstall) startup() error {
	// 声明mongod可执行文件路径，把路径写入/etc/profile
	if err := common.AddPathToProfile(m.runtime, m.BinDir); err != nil {
		return err
	}

	// 启动服务
	m.runtime.Logger.Info("start to startup mongod")
	if err := common.StartMongoProcess(m.BinDir, m.ConfParams.Port,
		m.OsUser, m.ConfParams.Auth); err != nil {
		m.runtime.Logger.Error("startup mongod fail, error:%s", err)
		return fmt.Errorf("startup mongod fail, error:%s", err)
	}
	var flag bool
	var service string
	var err error
	for i := 0; i < 12; i++ {
		flag, service, err = common.CheckMongoService(m.ConfParams.Port)
		if err != nil {
			m.runtime.Logger.Error("check %s fail, error:%s", service, err)
			return fmt.Errorf("check %s fail, error:%s", service, err)
		}
		if flag {
			break
		}
		time.Sleep(5 * time.Second)
	}
	if !flag {
		m.runtime.Logger.Error("startup %s fail", service)
		return fmt.Errorf("startup %s fail", service)
	}
	m.runtime.Logger.Info("startup %s successfully", service)

	return nil
}
