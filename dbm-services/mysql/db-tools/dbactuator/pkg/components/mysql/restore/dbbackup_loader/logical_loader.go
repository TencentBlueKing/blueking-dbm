package dbbackup_loader

import (
	"fmt"
	"path/filepath"
	"slices"
	"strings"

	"github.com/pkg/errors"
	"gopkg.in/ini.v1"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/filecontext"
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/db_table_filter"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/config"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/cst"
)

// LogicalLoader TODO
type LogicalLoader struct {
	// LoaderUtil logical and physical 通用参数
	*LoaderUtil
	MyloaderOpt   *LoaderOpt
	myloaderRegex string
	// ShareContext 保存 myloader 线程数等运行时参数，重试时可人工修改上下文文件
	ShareContext *filecontext.FileContext
}

// DefaultLoaderThreads myloader 默认线程数：机器逻辑 cpu 核数，获取失败用 8
func DefaultLoaderThreads() int {
	cpuCores := 8
	if cpus, err := cmutil.GetCPUInfo(); err == nil {
		cpuCores = cpus.CoresLogical
	} else {
		logger.Warn("fail loader get cpu cores(use 8): ", err.Error())
	}
	return cpuCores
}

// getLoaderThreads 从上下文文件读取 myloader 线程数，key 不存在或值非法(<=0)时回退默认值
func (l *LogicalLoader) getLoaderThreads(key string) int {
	if l.ShareContext == nil {
		return DefaultLoaderThreads()
	}
	threads, err := l.ShareContext.GetIntPersistent(key)
	if err != nil || threads <= 0 {
		logger.Warn("invalid %s=%d from %s, err: %v, use default threads",
			key, threads, l.ShareContext.GetContextFilePath(), err)
		return DefaultLoaderThreads()
	}
	return threads
}

// CreateConfigFile 要确保 buildFilter 在这之前运行
func (l *LogicalLoader) CreateConfigFile() error {
	dataWriteThreads := l.getLoaderThreads("logical_loader_data_write_threads")
	schemaCreateThreads := l.getLoaderThreads("logical_loader_schema_create_threads")
	logger.Info("myloader threads: data write=%d, schema create=%d", dataWriteThreads, schemaCreateThreads)
	p := l.LoaderUtil
	if l.myloaderRegex == "" {
		return errors.New("myloader config need filter regex")
	}
	loaderConfig := config.LogicalLoad{
		MysqlHost:           p.TgtInstance.Host,
		MysqlPort:           p.TgtInstance.Port,
		MysqlUser:           p.TgtInstance.User,
		MysqlPasswd:         p.TgtInstance.Pwd,
		MysqlCharset:        l.IndexObj.BackupCharset, // 尽量用备份原始备份里面的字符集
		MysqlLoadDir:        p.LoaderDir,
		IndexFilePath:       p.IndexFilePath,
		Threads:             dataWriteThreads,
		ThreadsSchemaCreate: schemaCreateThreads,
		EnableBinlog:        p.EnableBinlog,
		InitCommand:         p.InitCommand,
		TableFilter: config.TableFilter{
			Regex: l.myloaderRegex,
		},
	}

	if loaderConfig.MysqlCharset == "" {
		loaderConfig.MysqlCharset = "binary"
	}
	if l.doDr {
		loaderConfig.DBListDropIfExists = native.INFODBA_SCHEMA
	}
	//logger.Info("dbloader config file, %+v", loaderConfig) // 有密码打印

	f := ini.Empty()
	section, err := f.NewSection("LogicalLoad")
	if err != nil {
		return err
	}
	if err = section.ReflectFrom(&loaderConfig); err != nil {
		return err
	}
	cfgFilePath := filepath.Join(p.TaskDir, fmt.Sprintf("dbloader_%d.ini", p.TgtInstance.Port))
	if err = f.SaveTo(cfgFilePath); err != nil {
		return errors.Wrap(err, "create config")
	}
	p.cfgFilePath = cfgFilePath
	//logger.Info("tmp dbloader config file %s", p.cfgFilePath) // 有密码打印
	return nil
}

// PreLoad 在解压之前做的事情
// 检查实例连通性
func (l *LogicalLoader) PreLoad() error {
	err := l.buildFilter()
	if err != nil {
		return err
	}
	return nil
}

func (l *LogicalLoader) PostLoad() error {
	// 这里主要是提示用户如果跳过，跳过了后面那些步骤
	logger.Warn("LogicalLoader post load steps: "+
		"[RecoverGrants(%v), "+
		"commonPostLoad(global_backup,remove_backup_file)]",
		l.RecoverGrants)

	logger.Warn("[step-1/2] LogicalLoader post load: RecoverGrants")
	if l.RecoverGrants {
		logger.Info("LogicalLoader recover grants")
		privFiles := l.IndexObj.GetTarFileList("priv")
		if err := recoverGrant(l.LoaderUtil.TgtInstance, privFiles, l.LoaderUtil.BackupDir); err != nil {
			return errors.WithMessagef(err, "restore-dr recover grants")
		}
	}

	logger.Warn("[step-2/2] LogicalLoader post load: commonPostLoad")
	if err := l.commonPostLoad(l.LoaderUtil.BackupDir); err != nil {
		return err
	}
	return nil
}

// Load 恢复数据
// 1. create config 2. loadbackup
func (l *LogicalLoader) Load() error {
	if err := l.CreateConfigFile(); err != nil {
		return err
	}

	// set variables
	dbWorker, err := l.TgtInstance.Conn()
	if err != nil {
		return errors.Wrap(err, "目标实例连接失败")
	}
	defer dbWorker.Stop()
	if _, err = dbWorker.Exec("set global init_connect=''"); err != nil { // 禁用 init_connect，这里为了兼容跑一次置空
		logger.Warn("failed to set global init_connect='' for %d. ignore %s", l.TgtInstance.Port, err.Error())
	}
	// 关闭慢查询
	originalValue, err := dbWorker.SetSingleGlobalVarAndReturnOrigin("slow_query_log", "off")
	if err != nil {
		logger.Warn("failed to set global slow_query_log=off for %d. ignore %s", l.TgtInstance.Port, err.Error())
	} else {
		logger.Info("set global slow_query_log=off for %d. originalValue: %s", l.TgtInstance.Port, originalValue)
		defer dbWorker.SetSingleGlobalVar("slow_query_log", originalValue)
	}
	if err := l.loadBackup(); err != nil {
		logger.Error("failed to load backup for %d. ignore %s", l.TgtInstance.Port, err.Error())
		return err
	}
	logger.Info("load backup success for %d", l.TgtInstance.Port)
	return nil
}

func (l *LogicalLoader) loadBackup() error {
	cmdArgs := []string{"loadbackup", "--config", l.cfgFilePath}
	if l.LogDir != "" {
		cmdArgs = append(cmdArgs, "--log-dir", l.LogDir)
	}
	cmd := []string{l.Client}
	cmd = append(cmd, cmdArgs...)
	logger.Info("dbLoader cmd: %s", strings.Join(cmd, " "))
	_, errStr, err := cmutil.ExecCommand(false, l.TaskDir, cmd[0], cmd[1:]...)
	if err != nil {
		logger.Error("logical dbbackup loadbackup stderr: %s", errStr)
		return errors.Wrap(err, errStr)
	}

	return nil
}

// buildFilter 只有逻辑备份才有 filter options, myloader filter regex 存入 myloaderRegex
func (l *LogicalLoader) buildFilter() error {
	opt := l.MyloaderOpt
	// TODO 待重写，Databases 分不清是哪个？
	if opt != nil {
		if len(opt.Databases)+len(opt.Tables)+len(opt.IgnoreDatabases)+len(opt.IgnoreTables) == 0 {
			// schema/data 一起全部导入, recover-binlog quick_mode只能false
			logger.Info("no filter: import schema and data together, recover-binlog need quick_mode=false")
			l.doDr = true // todo 待优化，如果导出的文件里面只有少数 databases，即使全导入也不是 doDr 模式
		}
		if len(opt.Databases) > 0 && len(opt.Tables) > 0 && opt.Databases[0] == "*" && opt.Tables[0] == "*" &&
			len(opt.IgnoreDatabases)+len(opt.IgnoreTables) == 0 {
			l.doDr = true
		}
		if len(opt.Databases) == 0 {
			l.Databases = []string{"*"}
		}
		if len(opt.Tables) == 0 {
			l.Tables = []string{"*"}
		}
		if opt.WillRecoverBinlog && opt.SourceBinlogFormat != "ROW" {
			// 指定 filter databases/tables（或者指定无效）,导入数据时
			// 必须全部导入 schema 和 data.恢复时也恢复全量 binlog,即 quick_mode=false
			logger.Info("binlog_format!=row: import schema and data together, recover-binlog need quick_mode=false")
			l.doDr = true
		} else {
			// 后续不恢复binlog
			// 或者，后续要恢复binlog，且源binlog格式是row，可以只导入需要的表
			l.Databases = opt.Databases
			l.Tables = opt.Tables
			l.ExcludeDatabases = opt.IgnoreDatabases
			l.ExcludeTables = opt.IgnoreTables
		}
		// 如果是库表备份(部分备份)，或者 spider 节点，不能清理 infodba_schema
		// 还有一种情况是，把另外一个实例的全部数据(全备)，导入到已有实例(有其它库)。这种情况也会恢复 infodba_schema，所以不会有问题
		if strings.Contains(l.IndexObj.BackupMethod, "partial") ||
			!slices.Contains(l.IndexObj.DatabaseList, cst.INFODBA_SCHEMA) {
			l.doDr = false
		}
	} else {
		l.doDr = true
	}
	if l.doDr {
		l.Databases = []string{"*"}
		l.Tables = []string{"*"}
	}
	// build regex
	ignoreDbs := l.ExcludeDatabases
	if l.doDr {
		ignoreDbs = cmutil.StringsRemove(native.DBSys, cst.INFODBA_SCHEMA)
	} else {
		ignoreDbs = append(ignoreDbs, native.INFODBA_SCHEMA)
	}

	if filter, err := db_table_filter.NewFilter(
		l.Databases,
		l.Tables,
		// l.ExcludeDatabases, ToDo xiaog 确认
		ignoreDbs,
		l.ExcludeTables,
	); err != nil {
		return err
	} else {
		//l.myloaderRegex = filter.MyloaderRegex(l.doDr) ToDo xiaog 确认
		l.myloaderRegex = filter.TableFilterRegex()
	}
	return nil
}
