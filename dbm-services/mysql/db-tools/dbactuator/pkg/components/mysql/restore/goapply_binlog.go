package restore

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"text/template"
	"time"

	"github.com/samber/lo"
	"golang.org/x/sync/errgroup"

	"dbm-services/common/go-pubpkg/filecontext"
	"dbm-services/common/go-pubpkg/mysqlcomm"
	"dbm-services/mysql/db-tools/dbactuator/pkg/core/cst"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/common/go-pubpkg/reportlog"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql/common"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql/dbbackup"
	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
	"dbm-services/mysql/db-tools/dbactuator/pkg/tools"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/mysqlutil"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/osutil"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/dbareport"
	binlogParser "dbm-services/mysql/db-tools/mysql-rotatebinlog/pkg/binlog-parser"

	"github.com/pkg/errors"
)

// GoApplyBinlogComp 有 resp 返回
type GoApplyBinlogComp struct {
	GeneralParam *components.GeneralParam `json:"general"`
	Params       GoApplyBinlog            `json:"extend"`
}

// Example TODO
func (c *GoApplyBinlogComp) Example() interface{} {
	return GoApplyBinlogComp{
		Params: GoApplyBinlog{
			TgtInstance: common.InstanceObjExample,
			BinlogOpt: &GoMySQLBinlogUtil{
				StartTime:               "2022-11-05 00:00:01",
				StopTime:                "2022-11-05 22:00:01",
				Idempotent:              true,
				DisableLogBin:           true,
				SkipGtids:               true,
				Databases:               []string{"db1", "db2"},
				Tables:                  []string{"tb1", "tb2"},
				SkipRowsEventTimeUpdate: true,
			},
			MySQLClientOpt: &MySQLClientOpt{
				MaxAllowedPacket: 1073741824,
				BinaryMode:       true,
			},
			BinlogDir:         "/data/dbbak/xxxx/20000/binlog_20000",
			BinlogFiles:       []string{"binlog20000.00001", "binlog20000.00002", "binlog20000.00003"},
			BinlogStartFile:   "binlog20000.00001",
			SimpleBinlogFiles: false,
			WorkDir:           "/data/dbbak/",
			ParseOnly:         false,
			ToolSet:           *tools.NewToolSetWithPickNoValidate(tools.ToolGoMysqlbinlog),
		},
		GeneralParam: &components.GeneralParam{
			RuntimeAccountParam: components.RuntimeAccountParam{
				MySQLAccountParam: common.AccountAdminExample,
			},
		},
	}
}

// GoApplyBinlog TODO
type GoApplyBinlog struct {
	TgtInstance native.InsObject   `json:"tgt_instance" validate:"required"`
	BinlogOpt   *GoMySQLBinlogUtil `json:"binlog_opt" validate:"required"`
	// 恢复时 binlog 存放目录，一般是下载目录
	BinlogDir string `json:"binlog_dir" validate:"required" example:"/data/dbbak/xxxxx/20000/binlog_20000"`
	// binlog列表
	BinlogFiles []string `json:"binlog_files" validate:"required"`
	// SimpleBinlogFiles 是否是精简 binlog files 文件列表
	// 精简模式，在 binlog_files 里面只需要指定 binlog 文件的开始和结束 2 个文件。如果传递了全部 files 也 ok
	SimpleBinlogFiles bool `json:"simple_binlog_files"`
	// 指定要开始应用的第 1 个 binlog。如果指定，一般要设置 start_pos，如果不指定则使用 start_time
	// BinlogStartFile 只能由外部传入，不要内部修改
	BinlogStartPos  uint   `json:"binlog_start_pos"`
	BinlogStartFile string `json:"binlog_start_file"`
	// BackupIndexFile 本次恢复所使用的全备 .index 文件路径。
	// 如果提供，会读取 index 里的 backup_filter，自动给 gomysqlbinlog 添加
	// --databases/--exclude-databases/--tables/--exclude-tables 过滤
	BackupIndexFile string `json:"backup_index_file"`
	// 格式 "2006-01-02 15:04:05" 原样传递给 mysqlbinlog
	// 格式"2006-01-02T15:04:05Z07:00"(示例"2023-12-11T05:03:05+08:00")按照机器本地时间，解析成 "2006-01-02 15:04:05" 再传递给 mysqlbinlog
	// 在 Init 时会统一把时间字符串转换成 time.RFC3399
	StartTime string `json:"start_time"`
	// --stop-datetime   时间格式同 StartTime，可带时区，会转换成机器本地时间
	StopTime string `json:"stop_time"`
	// binlog 解析所在目录，存放运行日志，应该要包含端口
	WorkDir string `json:"work_dir" validate:"required" example:"/data/dbbak/"`
	WorkID  string `json:"work_id" example:"123456"`
	// 仅解析 binlog，不做导入
	ParseOnly bool `json:"parse_only"`
	// 解析的并发度，默认 1，是机器全局的
	ParseConcurrency int `json:"parse_concurrency"`

	SourceBinlogFormat string `json:"source_binlog_format" enums:",ROW,STATEMENT,MIXED"`

	MySQLClientOpt *MySQLClientOpt `json:"mysql_client_opt"`

	// 恢复用到的客户端工具，不提供时会有默认值
	tools.ToolSet

	// /WorkDir/WorkID/
	taskDir  string
	dbWorker *native.DbWorker // TgtInstance
	// mysqlClientBin 根据 mysql server 版本选出的 mysql 客户端路径，见 pickMysqlToolsByServerVersion
	mysqlClientBin  string
	mysqlCli        string
	importScript    string
	parseScript     string
	binlogParsedDir string
	logDir          string
	// enableObjectFilter 是否按库表过滤 binlog。不由外部传入，在 Init 阶段推导：
	// 全备 index 里有库表过滤条件、binlog_opt 显式指定了过滤条件、或者 flashback 模式时自动开启。
	// 开启后解析 binlog 会根据 databases/tables 等选项过滤 row event，query event 会全部保留
	enableObjectFilter bool
}

// ParseBinlogFiles TODO
func (r *GoApplyBinlog) ParseBinlogFiles() error {
	logger.Info("start to parse binlog files with concurrency %d", r.ParseConcurrency)

	binlogParseLockFile := "/tmp/mysql_binlog_parse.lock.yaml"
	fileLock, err := filecontext.NewIncrFile(binlogParseLockFile, 4, 2*time.Second)
	if err != nil {
		return err
	}
	logger.Info("using lock file %s", fileLock.GetContextFilePath())
	logger.Info("need parse %d binlog files: %s", len(r.BinlogFiles), r.BinlogFiles)

	g, ctx := errgroup.WithContext(context.Background())
	g.SetLimit(r.ParseConcurrency) // 单个进程也设置一下最大并发
	for _, f := range r.BinlogFiles {
		f := f
		var ctxDone bool
		// 如果遇到解析错误，不启动后续解析的 goroutine，所以要在 routine 外层
		select {
		case <-ctx.Done():
			ctxDone = true
			break
		default:
			// 默认不阻塞
		}
		if ctxDone {
			break // 需要跳出 for 循环。主要是避免是用 break label 才定义的 ctxDone
		}

		lockErr := fileLock.Add(1)
		if lockErr != nil {
			// 这里全局并发控制失效，但不让任务失败
			logger.Error("failed to get file lock:%s. ignore error and concurrency not work", lockErr.Error())
		}
		g.Go(func() error {
			defer func() {
				if lockErr == nil {
					_ = fileLock.Done()
				}
			}()
			logger.Info("parse %s", f)
			// 深拷贝 BinlogOpt，避免多个 goroutine 并发读写同一个对象导致数据竞争
			localOpt := *r.BinlogOpt
			if f == r.BinlogStartFile {
				localOpt.StartPos = r.BinlogStartPos
			} else {
				localOpt.StartPos = 0
			}
			select {
			case <-ctx.Done():
				//fmt.Printf("Cancellation signal received, stopping processing of file: %s\n", filePath)
				return ctx.Err()
			default:
			}
			_, internalErr := localOpt.Parse(r.BinlogDir, f, r.enableObjectFilter)
			if internalErr != nil {
				logger.Error("parse failed %s: %s", f, internalErr.Error())
			}
			return internalErr
		})
	}
	if err := g.Wait(); err != nil {
		return err
	} else {
		logger.Info("all binlog finish")
	}
	return nil
}

// buildScript 创建 parse_binlog.sh, import_binlog.sh 脚本，需要调用执行
func (r *GoApplyBinlog) buildScript() error {
	// 创建解析 binlog 的脚本，只是为了查看或者后面手动跑
	// 因为要并行解析，所以真正跑的是 ParseBinlogFiles
	parseCmds := []string{fmt.Sprintf("cd %s", r.taskDir)}
	for _, fileName := range r.BinlogFiles {
		if fileName == "" {
			continue
		} else if fileName == r.BinlogStartFile {
			r.BinlogOpt.StartPos = r.BinlogStartPos
		} else {
			r.BinlogOpt.StartPos = 0
		}
		_, _ = r.BinlogOpt.BuildArgs(r.enableObjectFilter)
		parsedFile := fmt.Sprintf(`%s/%s.sql`, dirBinlogParsed, fileName)
		logFile := fmt.Sprintf("logs/parse_%s.err", fileName)
		binlogFile := filepath.Join(r.BinlogDir, fileName)
		cmd := fmt.Sprintf("%s %s --file %s  -r %s 2>%s",
			r.BinlogOpt.cmdPath, strings.Join(r.BinlogOpt.cmdArgs, " "), binlogFile, parsedFile, logFile)
		parseCmds = append(parseCmds, cmd)
	}
	r.parseScript = fmt.Sprintf(filepath.Join(r.taskDir, parseScript))
	fh, err := os.OpenFile(r.parseScript, os.O_CREATE|os.O_WRONLY, 0755)
	if err != nil {
		return err
	}
	defer fh.Close()
	_, err = io.WriteString(fh, strings.Join(parseCmds, "\n"))
	if err != nil {
		return errors.Wrap(err, "write parse script")
	}

	// 创建导入 binlog 的脚本
	importBinlogTmpl := `
#!/bin/bash
dbhost={{.dbHost}}
dbport={{.dbPort}}
dbuser={{.dbUser}}
dbpass={{.dbPass}}
mysql_cmd={{.mysqlCmd}}
retcode=0

if [ "$dbpass" = "" ];then 
	echo 'please set password'
	exit 1
fi
cd {{.taskDir}}

mysql_opt="-u$dbuser -p$dbpass -h$dbhost -P$dbport {{.mysqlOpt}} -A "
sqlFiles="{{.sqlFiles}}"
for f in $sqlFiles
do
	filename={{.dirBinlogParsed}}/${f}.sql
	echo "importing $filename"
	$mysql_cmd $mysql_opt < $filename >>logs/import_binlog.log 2>>logs/import_binlog.err
	if [ $? -gt 0 ];then
		retcode=1
		break
	fi
done
cd -
exit $retcode
`
	r.importScript = fmt.Sprintf(filepath.Join(r.taskDir, importScript))
	fi, err := os.OpenFile(r.importScript, os.O_CREATE|os.O_WRONLY, 0755)
	if err != nil {
		return err
	}
	defer fi.Close()
	if r.BinlogOpt.Flashback {
		//sort.Sort(sort.Reverse(sort.StringSlice(r.BinlogFiles))) // 降序
		r.BinlogFiles = util.SortStringWithSuffixDesc(r.BinlogFiles, ".")
	}
	if tpl, err := template.New("").Parse(importBinlogTmpl); err != nil {
		return errors.Wrap(err, "write import script")
	} else {
		Vars := map[string]interface{}{
			"dbHost":          r.TgtInstance.Host,
			"dbPort":          r.TgtInstance.Port,
			"dbUser":          r.TgtInstance.User,
			"dbPass":          r.TgtInstance.Pwd,
			"mysqlOpt":        "--max-allowed-packet=1073741824",
			"mysqlCmd":        r.mysqlClientBin,
			"dirBinlogParsed": dirBinlogParsed,
			"sqlFiles":        strings.Join(r.BinlogFiles, " "),
			"taskDir":         r.taskDir,
		}
		if err := tpl.Execute(fi, Vars); err != nil {
			return err
		}
	}
	return nil
}

// Init TODO
func (r *GoApplyBinlog) Init() error {
	var err error
	// 工具路径初始化，检查工具路径, 工具可执行权限
	toolset, err := tools.NewToolSetWithPick(tools.ToolGoMysqlbinlog, tools.ToolMysqlclient)
	if err != nil {
		return err
	}
	if err = r.ToolSet.Merge(toolset); err != nil {
		return err
	}
	// 根据 mysql server 版本，选择 mysql 客户端(binlog 解析用 gomysqlbinlog，不受版本影响)
	r.mysqlClientBin, _ = pickMysqlToolsByServerVersion(
		getMysqlServerVersion(r.dbWorker, &r.TgtInstance))

	if r.BinlogOpt.Flashback {
		if r.SourceBinlogFormat != "ROW" {
			return errors.New("flashback=true need source_binlog_format=ROW")
		}
		if !r.ParseOnly {
			return errors.New("flashback=true must have parse_only=true")
		}
	}

	// 根据全备的库表过滤条件，决定 binlog 应用时的 --databases/--tables 等过滤参数
	if err = r.buildFilterFromBackupIndex(); err != nil {
		return err
	}

	if r.BinlogStartPos > 0 && r.BinlogStartFile == "" {
		return errors.Errorf("binlog_start_pos must has binlog_start_file")
	}
	if r.BinlogStartPos == 0 && r.StartTime == "" {
		return errors.Errorf("start_time and start_pos cannot be empty both")
	}
	// r.StartTime, r.StopTime 统一成 RFC3339 格式，便于后面做比较
	// r.BinlogOpt.StartTime r.BinlogOpt.StopTime 是 DateTime 格式，传给 gomysqlbinlog
	if r.StartTime != "" {
		if t, err := time.ParseInLocation(time.DateTime, r.StartTime, time.Local); err == nil {
			r.BinlogOpt.StartTime = t.Local().Format(time.DateTime)
			r.StartTime = t.Local().Format(time.RFC3339)
		} else if t, err := time.ParseInLocation(time.RFC3339, r.StartTime, time.Local); err == nil {
			r.BinlogOpt.StartTime = t.Local().Format(time.DateTime)
			r.StartTime = t.Local().Format(time.RFC3339)
		} else {
			return errors.Errorf("unknown time format for start_time: %s", r.StartTime)
		}
	}
	if r.StopTime != "" {
		var stopTime time.Time
		if t, err := time.ParseInLocation(time.DateTime, r.StopTime, time.Local); err == nil {
			r.BinlogOpt.StopTime = t.Local().Format(time.DateTime)
			r.StopTime = t.Local().Format(time.RFC3339)
		} else if t, err := time.ParseInLocation(time.RFC3339, r.StopTime, time.Local); err == nil {
			r.BinlogOpt.StopTime = t.Local().Format(time.DateTime)
			r.StopTime = t.Local().Format(time.RFC3339)
		} else {
			return errors.Errorf("unknown time format for stop_time: %s", r.StopTime)
		}
		stopTime, _ = time.ParseInLocation(time.DateTime, r.BinlogOpt.StopTime, time.Local)
		if nowTime := time.Now(); nowTime.Compare(stopTime) < 0 {
			return errors.Errorf("StopTime [%s] cannot be greater than db current time [%s]",
				r.BinlogOpt.StopTime, nowTime)
		}
	}

	if r.ParseConcurrency == 0 {
		r.ParseConcurrency = 4
	}
	// 检查目标实例连接性
	if r.BinlogOpt.Flashback || !r.ParseOnly {
		// logger.Info("tgtInstance: %+v", r.TgtInstance)
		r.dbWorker, err = r.TgtInstance.Conn()
		if err != nil {
			return errors.Wrap(err, "目标实例连接失败")
		}
		if ret, err := r.TgtInstance.MySQLClientExec(r.mysqlClientBin, "select 1"); err != nil {
			return err
		} else if strings.Contains(ret, "ERROR ") {
			logger.Error("MySQLClientExec failed: %w %s", ret, err)
		}
	}
	//if r.SimpleBinlogFiles {
	// 20250928 这里解决出现传递的 binlog 文件太多，超过命令行参数大小。
	// 现在允许传输的 binlog文件只传输 2 个：起始和结束，这里自动补齐中间的 binlog，减少参数长度
	r.BinlogFiles = util.SortStringWithSuffixAsc(r.BinlogFiles, ".")
	fileSeqList := util.GetSuffixWithLenAndSep(r.BinlogFiles, ".", 0)
	if leakInts, err := util.IsConsecutiveStrings(fileSeqList, true); err != nil &&
		(len(leakInts) > 100 || len(r.BinlogFiles) == 2) {
		logger.Warn("simple_binlog_files=true found %d missing binlog files", len(leakInts))
		var leakFiles []string
		for _, intVal := range leakInts {
			binlogFileName := constructBinlogFilename(r.BinlogFiles[0], intVal)
			leakFiles = append(leakFiles, binlogFileName)
		}
		logger.Warn("add binlog file to list: %v", leakFiles)
		r.BinlogFiles = lo.Uniq(append(r.BinlogFiles, leakFiles...))
	}
	//}
	if err = r.initDirs(); err != nil {
		return err
	}
	return nil
}

func (r *GoApplyBinlog) buildMysqlCliOptions() error {
	b := r.BinlogOpt
	mysqlOpt := r.MySQLClientOpt

	// init mysql client options
	var initCommands []string
	if b.DisableLogBin {
		initCommands = append(initCommands, "set session sql_log_bin=0")
	}
	if len(initCommands) > 0 {
		r.TgtInstance.Options += fmt.Sprintf(" --init-command='%s'", strings.Join(initCommands, ";"))
	}

	if mysqlOpt.MaxAllowedPacket > 0 {
		r.TgtInstance.Options += fmt.Sprintf(" --max-allowed-packet=%d", mysqlOpt.MaxAllowedPacket)
	}

	// mysql client 已在 Init 里根据 mysql server 版本选择好
	mysqlClient := r.mysqlClientBin
	// mysql 8.0 客户端 在 --binary-mode 下执行 DELIMITER 会报错，所以 8.0 客户端不加 --binary-mode
	// 注意这里看的是 mysql client 版本
	cliVersion, err := mysqlcomm.MysqlCliVersion(mysqlClient)
	if err != nil {
		logger.Warn("get mysql client version failed: %s", err.Error())
	}
	if cliVersion != "" && cmutil.MySQLVersionParse(cliVersion) >= cmutil.MySQLVersionParse("8.0.0") {
		logger.Info("mysql client %s version %s, skip --binary-mode", mysqlClient, cliVersion)
	} else if mysqlcomm.MysqlCliHasOption(mysqlClient, "--binary-mode") == nil {
		r.TgtInstance.Options += " --binary-mode"
	}
	r.mysqlCli = r.TgtInstance.MySQLClientCmd(mysqlClient)
	return nil
}

func (r *GoApplyBinlog) buildBinlogOptions() error {
	binlogTool := r.ToolSet.MustGet(tools.ToolGoMysqlbinlog)
	r.BinlogOpt.SetCmdPath(binlogTool)
	r.BinlogOpt.SetWorkDir(r.taskDir)
	return nil
}

// backupObjectFilter 全备的库表级过滤条件，来自 index 文件的 backup_filter。
// gomysqlbinlog 支持完整的 --databases/--exclude-databases/--tables/--exclude-tables，
// 所以这里不需要像 mysqlbinlog 那样用 database_list 去展开 exclude
type backupObjectFilter struct {
	// Databases 备份指定的库，为空 或者 ["*"] 表示全部库
	Databases []string `json:"databases"`
	// ExcludeDatabases 备份排除的库
	ExcludeDatabases []string `json:"exclude_databases"`
	// Tables 备份指定的表，为空 或者 ["*"] 表示全部表
	Tables []string `json:"tables"`
	// ExcludeTables 备份排除的表
	ExcludeTables []string `json:"exclude_tables"`
}

// isEmpty 没有任何有效的过滤条件，即全库全表备份
func (f *backupObjectFilter) isEmpty() bool {
	return isMatchAllObjects(f.Databases) && isMatchAllObjects(f.Tables) &&
		len(f.ExcludeDatabases) == 0 && len(f.ExcludeTables) == 0
}

// isMatchAllObjects 没有指定，或者指定为 * 都表示匹配全部
func isMatchAllObjects(objects []string) bool {
	return len(objects) == 0 || (len(objects) == 1 && objects[0] == "*")
}

// mergeObjectFilter 把调用方 binlog_opt 指定的库表过滤条件与全备 index 里的过滤条件合并：
//   - databases/tables 表示"要应用哪些对象"，取交集。binlog 只会应用全备已经包含的对象，
//     应用超出全备范围的对象没有基础数据，因此两边的范围取交集才安全；
//   - exclude_databases/exclude_tables 表示"要排除哪些对象"，取并集。任意一方排除的对象都不应被应用。
//
// 合并后如果交集为空，说明调用方指定的对象与全备范围完全不重合，直接报错而不是悄悄应用 0 条数据
func (r *GoApplyBinlog) mergeObjectFilter(objectFilter *backupObjectFilter) error {
	databases, err := mergeIncludeFilter("databases", r.BinlogOpt.Databases, objectFilter.Databases)
	if err != nil {
		return err
	}
	tables, err := mergeIncludeFilter("tables", r.BinlogOpt.Tables, objectFilter.Tables)
	if err != nil {
		return err
	}
	r.BinlogOpt.Databases = databases
	r.BinlogOpt.Tables = tables
	r.BinlogOpt.ExcludeDatabases = lo.Uniq(append(r.BinlogOpt.ExcludeDatabases, objectFilter.ExcludeDatabases...))
	r.BinlogOpt.ExcludeTables = lo.Uniq(append(r.BinlogOpt.ExcludeTables, objectFilter.ExcludeTables...))
	return nil
}

// mergeIncludeFilter 合并两边的正向过滤条件(databases 或者 tables)，取交集。
// 任意一边为空或者 ["*"] 表示全部，此时取另一边的条件。
// gomysqlbinlog 的模式匹配只支持 % 和单独的 *，没法表达两个模式的 AND，
// 所以交集按覆盖关系计算：保留被对方模式覆盖的那个更具体的条件
func mergeIncludeFilter(name string, callerObjects, backupObjects []string) ([]string, error) {
	if isMatchAllObjects(backupObjects) {
		return callerObjects, nil
	}
	if isMatchAllObjects(callerObjects) {
		return backupObjects, nil
	}
	var merged []string
	// 调用方的条件被备份条件覆盖(调用方更具体，或者完全相同)
	for _, item := range callerObjects {
		if objectCoveredBy(backupObjects, item) {
			merged = append(merged, item)
		}
	}
	// 备份的条件被调用方条件覆盖(备份更具体)
	for _, item := range backupObjects {
		if objectCoveredBy(callerObjects, item) && !objectCoveredBy(merged, item) {
			merged = append(merged, item)
		}
	}
	merged = lo.Uniq(merged)
	if len(merged) == 0 {
		return nil, errors.Errorf(
			"%s filter conflict: binlog_opt=%v has no overlap with backup index %s=%v, "+
				"please specify exact %s names contained in the backup",
			name, callerObjects, name, backupObjects, name)
	}
	return merged, nil
}

// objectCoveredBy item 是否被 patterns 里的某个模式覆盖。覆盖是指两者指向同一批对象，
// 或者 patterns 里的模式范围更大(比如 db% 覆盖 db1)。* 单独使用表示覆盖全部。
// patterns 为空时不覆盖任何对象
func objectCoveredBy(patterns []string, item string) bool {
	if len(patterns) == 1 && patterns[0] == "*" {
		return true
	}
	for _, pattern := range patterns {
		if pattern == item || patternMatchObject(pattern, item) {
			return true
		}
	}
	return false
}

// patternMatchObject gomysqlbinlog 的库表模式匹配：% 和 * 匹配任意字符，其它字符按字面量匹配
func patternMatchObject(pattern, object string) bool {
	var sb strings.Builder
	sb.WriteString("^")
	for _, c := range pattern {
		switch c {
		case '%', '*':
			sb.WriteString(".*")
		default:
			sb.WriteString(regexp.QuoteMeta(string(c)))
		}
	}
	sb.WriteString("$")
	matched, err := regexp.MatchString(sb.String(), object)
	if err != nil {
		logger.Warn("invalid object pattern %s: %s", pattern, err.Error())
		return false
	}
	return matched
}

// loadBackupObjectFilter 从全备 .index 文件解析出库表级过滤条件
// 返回 nil 表示全库全表备份(或者 backup_filter 是旧的 regex 格式)，binlog 应用不需要过滤。
// 传了 backup_index_file 却读取/解析失败时必须报错：此时无法判断全备是否只备份了部分库表，
// 继续执行可能把不属于本次恢复范围的数据写入目标实例
func (r *GoApplyBinlog) loadBackupObjectFilter() (*backupObjectFilter, error) {
	if r.BackupIndexFile == "" {
		// 调用方不依赖 index(比如 flashback)，过滤条件完全由 binlog_opt 指定
		logger.Warn("backup_index_file is empty, binlog object filter depends on binlog_opt only")
		return nil, nil
	}
	indexObj := &dbbackup.BackupIndexFile{}
	if err := dbbackup.ParseBackupIndexFile(r.BackupIndexFile, indexObj, false); err != nil {
		return nil, errors.WithMessagef(err, "parse backup index file %s", r.BackupIndexFile)
	}
	// 没有显式传 source_binlog_format 时，用全备记录的源实例 binlog_format
	if r.SourceBinlogFormat == "" && indexObj.BinlogFormat != "" {
		r.SourceBinlogFormat = strings.ToUpper(indexObj.BinlogFormat)
		logger.Info("source_binlog_format=%s from backup index %s", r.SourceBinlogFormat, r.BackupIndexFile)
	}
	if indexObj.BackupFilter == "" {
		return nil, nil
	}
	var objFilter dbareport.BackupObjectFilter
	if err := json.Unmarshal([]byte(indexObj.BackupFilter), &objFilter); err != nil {
		// 旧版本备份的 backup_filter 存的是 regex 而不是 json，按无过滤处理
		logger.Warn("backup_filter is not a json string, ignore it: %s", indexObj.BackupFilter)
		return nil, nil
	}
	objectFilter := &backupObjectFilter{
		Databases:        trimSplitNonEmpty(objFilter.Databases),
		ExcludeDatabases: trimSplitNonEmpty(objFilter.ExcludeDatabases),
		Tables:           trimSplitNonEmpty(objFilter.Tables),
		ExcludeTables:    trimSplitNonEmpty(objFilter.ExcludeTables),
	}
	if objectFilter.isEmpty() {
		// 全库全表备份，binlog 不需要过滤
		return nil, nil
	}
	return objectFilter, nil
}

// buildFilterFromBackupIndex 从全备 index 文件里读取备份的库表过滤条件
// 如果全备只备份了部分库表，则 binlog 应用也需要按相同条件过滤。
// 如果调用方(binlog_opt)也指定了过滤条件，两者取交集/并集合并，见 mergeObjectFilter。
// 最后根据最终的过滤条件推导 enableObjectFilter，调用方无需传入
func (r *GoApplyBinlog) buildFilterFromBackupIndex() error {
	objectFilter, err := r.loadBackupObjectFilter()
	if err != nil {
		return err
	}
	if objectFilter == nil {
		// 全库全表备份，或者调用方没有提供 index
	} else if err = r.mergeObjectFilter(objectFilter); err != nil {
		return err
	} else {
		logger.Info("binlog apply with --databases=%v --exclude-databases=%v --tables=%v --exclude-tables=%v"+
			" from backup index %s", r.BinlogOpt.Databases, r.BinlogOpt.ExcludeDatabases,
			r.BinlogOpt.Tables, r.BinlogOpt.ExcludeTables, r.BackupIndexFile)
	}
	// 走到这里说明过滤条件已经确定(index 解析成功，或者调用方自己指定)，可以据此决定是否开启过滤。
	// 有过滤条件就必须让它生效，否则会把不属于本次恢复范围的数据写入目标实例。
	// flashback 本身就是按库表闪回，也需要开启
	r.enableObjectFilter = r.BinlogOpt.Flashback || r.BinlogOpt.HasObjectFilter()
	logger.Info("enable_object_filter=%v", r.enableObjectFilter)
	return nil
}

func (r *GoApplyBinlog) initDirs() error {
	if r.WorkID == "" {
		r.WorkID = cmutil.NewTimestampString()
	}
	r.taskDir = fmt.Sprintf("%s/apply_binlog_%d_%s", r.WorkDir, r.TgtInstance.Port, r.WorkID)
	if err := osutil.CheckAndMkdir("", r.taskDir); err != nil {
		return err
	}
	r.binlogParsedDir = fmt.Sprintf("%s/%s", r.taskDir, dirBinlogParsed)
	if err := osutil.CheckAndMkdir("", r.binlogParsedDir); err != nil {
		return err
	}
	r.logDir = fmt.Sprintf("%s/%s", r.taskDir, "logs")
	if err := osutil.CheckAndMkdir("", r.logDir); err != nil {
		return err
	}
	return nil
}

func (r *GoApplyBinlog) checkBinlogFiles() error {
	// 检查 binlog 是否存在
	var binlogFilesErrs []error
	for _, f := range r.BinlogFiles {
		filename := filepath.Join(r.BinlogDir, f)
		if err := cmutil.FileExistsErr(filename); err != nil {
			binlogFilesErrs = append(binlogFilesErrs, err)
		}
	}
	if len(r.BinlogFiles) == 0 {
		return errors.New("no binlog files given")
	} else if len(binlogFilesErrs) > 0 {
		return util.SliceErrorsToError(binlogFilesErrs)
	}

	// 检查 binlog 文件连续性
	r.BinlogFiles = util.SortStringWithSuffixAsc(r.BinlogFiles, ".")
	fileSeqList := util.GetSuffixWithLenAndSep(r.BinlogFiles, ".", 0)
	if leakInts, err := util.IsConsecutiveStrings(fileSeqList, true); err != nil {
		logger.Warn("binlog leak number: %v", leakInts)
		// 如果文件不连续，会尝试从本机器恢复目录下查找。用于手动补全了 binlog 的情况
		var leakFiles []string
		for _, intVal := range leakInts {
			binlogFileName := constructBinlogFilename(r.BinlogFiles[0], intVal)
			leakFiles = append(leakFiles, binlogFileName)
			logger.Warn("check leak binlog file exists: %s", filepath.Join(r.BinlogDir, binlogFileName))
			if err := cmutil.FileExistsErr(filepath.Join(r.BinlogDir, binlogFileName)); err != nil {
				binlogFilesErrs = append(binlogFilesErrs, err)
			}
		}
		if len(binlogFilesErrs) > 0 {
			return errors.WithMessage(err, util.SliceErrorsToError(binlogFilesErrs).Error())
		} else {
			r.BinlogFiles = append(r.BinlogFiles, leakFiles...)
			r.BinlogFiles = util.SortStringWithSuffixAsc(r.BinlogFiles, ".")
		}
		//return err
	}

	// 指定了开始 binlog file 时，忽略 start_time
	// 检查第一个 binlog 是否存在
	if r.BinlogStartFile != "" {
		if !util.StringsHas(r.BinlogFiles, r.BinlogStartFile) {
			return errors.WithMessagef(ErrorBinlogMissing, "binlog_start_file %s not found", r.BinlogStartFile)
		}
		// 如果 start_datetime 为空，依赖 start_file, start_pos 选择起始 binlog pos
		for i, f := range r.BinlogFiles {
			if f != r.BinlogStartFile {
				logger.Info("remove binlog file %s from list", f)
				r.BinlogFiles[i] = "" // 移除第一个 binlog 之前的 file
			} else {
				break
			}
		}
		r.BinlogFiles = cmutil.StringsRemoveEmpty(r.BinlogFiles)
	}

	if err := r.checkTimeRange(); err != nil {
		return err
	}
	return nil
}

// GetBinlogFilesFromDir 获取指定目录下的 binlog 文件列表
// 合法的 binlog 格式 binlog\d*\.\d+$
func (r *GoApplyBinlog) GetBinlogFilesFromDir(binlogDir, namePrefix string) ([]string, error) {
	// 临时关闭 binlog 删除
	files, err := os.ReadDir(binlogDir) // 已经按文件名排序
	if err != nil {
		return nil, errors.Wrap(err, "read binlog dir")
	}

	var binlogFiles []string
	reFilename := regexp.MustCompile(cst.ReBinlogFilename)
	for _, fi := range files {
		if reFilename.MatchString(fi.Name()) {
			if namePrefix == "" {
				binlogFiles = append(binlogFiles, fi.Name())
			} else if strings.HasPrefix(fi.Name(), namePrefix) {
				binlogFiles = append(binlogFiles, fi.Name())
			}
		}
	}
	return binlogFiles, nil
}

// PreCheck TODO
// r.BinlogFiles 是已经过滤后的 binlog 文件列表
func (r *GoApplyBinlog) PreCheck() error {
	var err error
	if err = r.buildMysqlCliOptions(); err != nil {
		return err
	}
	// init mysqlbinlog options
	if err = r.buildBinlogOptions(); err != nil {
		return err
	}
	if err = r.checkBinlogFiles(); err != nil {
		logger.Warn("check binlog files error: %s. try to get binlog file from recover dir", err.Error())
	}
	if errors.Is(err, ErrorBinlogMissing) {
		nameParts := strings.Split(r.BinlogFiles[0], ".")
		if binlogFiles, err := r.GetBinlogFilesFromDir(r.BinlogDir, nameParts[0]+"."); err != nil {
			return errors.WithMessagef(err, "get binlog files from %s", r.BinlogDir)
		} else {
			r.BinlogFiles = binlogFiles
		}
		return r.checkBinlogFiles()
	}
	return err
}

// FilterBinlogFiles 对 binlog 列表根据时间，掐头去尾，并返回文件总大小
// binlog开始点：如果 start_file 不为空，以 start_file 为优先
// binlog结束点：最后一个binlog end_time > 过滤条件 stop_time
func (r *GoApplyBinlog) FilterBinlogFiles() (totalSize int64, err error) {
	logger.Info("BinlogFiles before filter: %v", r.BinlogFiles)
	r.BinlogFiles = util.SortStringWithSuffixAsc(r.BinlogFiles, ".")

	// 如果传入了 start_file，第一个binlog很好找
	if r.BinlogStartFile != "" {
		if !util.StringsHas(r.BinlogFiles, r.BinlogStartFile) {
			return 0, errors.WithMessagef(ErrorBinlogMissing, "first binlog %s not found", r.BinlogStartFile)
		}
		// 如果 start_datetime 为空，依赖 start_file, start_pos 选择起始 binlog pos
		for i, f := range r.BinlogFiles {
			if f != r.BinlogStartFile {
				logger.Info("remove binlog file %s from list", f)
				r.BinlogFiles[i] = "" // 移除第一个 binlog 之前的 file
			} else {
				break
			}
		}
		r.BinlogFiles = cmutil.StringsRemoveEmpty(r.BinlogFiles)
	}

	// 如果传入的是 start_time，需要根据时间过滤。但如果也传入了 start_file，以 start_file 优先
	bp, _ := binlogParser.NewBinlogParse("", 0, time.RFC3339) // 接收的时间过滤参数也需要用 RFC3339
	var binlogFiles = []string{}                              // 第一个元素预留
	var firstBinlogFound bool
	var lastBinlogFile string
	var lastBinlogSize int64
	var firstBinlogFile string
	var firstBinlogSize int64 = 0
	// 过滤 binlog time < stop_time
	// 如果有需要 也会过滤 binlog time > start_time
	var startTimeFilter, stopTimeFilter time.Time // 前后时间偏移 20分钟
	if r.BinlogOpt.StartTime != "" {
		if startTimeFilter, err = cmutil.ParseLocalTimeString(r.BinlogOpt.StartTime); err != nil {
			return 0, errors.WithMessage(err, "start_time parse failed")
		}
		// binlog时间 start_time 比 预期start_time 提早 20 分钟
		startTimeFilter = startTimeFilter.Add(-20 * time.Minute)
	}
	if stopTimeFilter, err = cmutil.ParseLocalTimeString(r.BinlogOpt.StopTime); err != nil {
		return 0, errors.WithMessage(err, "stop_time parse failed")
	} else {
		// binlog时间 stop_time 比 预期stop_time 延后 20 分钟
		stopTimeFilter = stopTimeFilter.Add(20 * time.Minute)
	}

	for _, f := range r.BinlogFiles {
		fileName := filepath.Join(r.BinlogDir, f)
		// **** get binlog time
		// todo 如果是闪回模式，只从本地binlog获取，也可以读取 file mtime，确保不会出错
		events, err := bp.GetTimeIgnoreStopErr(fileName, true, true)
		if err != nil {
			if strings.Contains(strings.ToLower(err.Error()), "no such file or directory") {
				// 文件可能在处理的时候被删除了，但有可能是正在过滤旧的文件，旧文件被删除无所谓
				continue
			} else {
				return 0, err
			}
		}
		startTime, _ := time.ParseInLocation(time.RFC3339, events[0].EventTime, time.Local)
		stopTime, _ := time.ParseInLocation(time.RFC3339, events[1].EventTime, time.Local)
		fileSize := cmutil.GetFileSize(fileName)
		// **** get binlog time

		// stopTime, startTime 都要 > 结束时间，才算终止
		if r.BinlogOpt.StopTime != "" && stopTime.Compare(stopTimeFilter) > 0 {
			if (r.BinlogOpt.StartTime != "" && startTime.Compare(stopTimeFilter) > 0) || r.BinlogOpt.StartTime == "" {
				break
			}
		}
		// TODO 需要优化
		// startTime,stopTime 都 < 开始时间，不算起始 binlog
		if r.BinlogOpt.StartTime != "" && stopTime.Compare(startTimeFilter) < 0 && startTime.Compare(startTimeFilter) < 0 {
			continue
		}

		if r.BinlogStartFile != "" {
			binlogFiles = append(binlogFiles, f)
			totalSize += fileSize
		} else if r.BinlogOpt.StartTime != "" {
			// start_time,stop_time 任意一个 > 开始时间，都算有用 binlog
			if startTime.Compare(startTimeFilter) >= 0 ||
				(r.BinlogOpt.StopTime != "" && stopTime.Compare(startTimeFilter) >= 0) { // time.RFC3339
				if !firstBinlogFound { // 拿到binlog时间符合条件的 前一个binlog
					firstBinlogFound = true
					firstBinlogFile = lastBinlogFile
					firstBinlogSize = lastBinlogSize
				}
				binlogFiles = append(binlogFiles, f)
				totalSize += fileSize
			}
		}
		lastBinlogFile = f // 记录上一个binlog的信息
		lastBinlogSize = fileSize
	}
	if r.BinlogStartFile == "" {
		if firstBinlogFile != "" {
			binlogFiles = cmutil.StringsInsertIndex(binlogFiles, 0, firstBinlogFile)
			totalSize += firstBinlogSize
		} else {
			logger.Warn("first binlog expect earlier than %s not found", startTimeFilter)
		}
	}
	r.BinlogFiles = binlogFiles
	logger.Info("BinlogFiles after filter: %v", r.BinlogFiles)
	return totalSize, nil
}

// checkTimeRange 再次检查 binlog 时间
func (r *GoApplyBinlog) checkTimeRange() error {
	startTime := r.StartTime
	stopTime := r.StopTime
	if startTime != "" && stopTime != "" && startTime >= stopTime {
		return errors.Errorf("binlog start_time [%s] should be little then stop_time [%s]", startTime, stopTime)
	}
	bp, _ := binlogParser.NewBinlogParse("", 0, reportlog.ReportTimeLayout1) // 用默认值
	if r.BinlogStartFile == "" && startTime != "" {
		events, err := bp.GetTime(filepath.Join(r.BinlogDir, r.BinlogFiles[0]), true, false)
		if err != nil {
			return err
		}
		evStartTime := events[0].EventTime
		if evStartTime > startTime {
			return errors.WithMessagef(ErrorBinlogMissing,
				"the first binlog %s start-datetime [%s] is greater then start_time [%s]",
				r.BinlogFiles[0], evStartTime, startTime,
			)
		} else {
			logger.Info(
				"the first binlog %s start-datetime [%s] is lte start time[%s]. ok",
				r.BinlogFiles[0], evStartTime, startTime,
			)
		}
	}

	// 检查最后一个 binlog 时间，需要在目标时间之后
	if stopTime != "" {
		lastBinlog := util.LastElement(r.BinlogFiles)
		events, err := bp.GetTimeIgnoreStopErr(filepath.Join(r.BinlogDir, lastBinlog), false, true)
		if err != nil {
			return err
		}
		evStopTime := events[0].EventTime
		if evStopTime < stopTime {
			return errors.WithMessagef(ErrorBinlogMissing,
				"the last binlog %s stop-datetime [%s] is little then target_time [%s]",
				lastBinlog, evStopTime, stopTime,
			)
		} else {
			logger.Info(
				"the last binlog %s stop-datetime [%s] gte target_time [%s]. ok",
				lastBinlog, evStopTime, stopTime,
			)
		}
	}
	return nil
}

// Start godoc
// 一定会解析 binlog
func (r *GoApplyBinlog) Start() error {
	// 本机可能多个实例，会共享解析binlog的并发数
	binlogParseLockFile := "/tmp/mysql_binlog_parse.lock.yaml"
	fileLock, err := filecontext.NewIncrFile(binlogParseLockFile, r.ParseConcurrency, 10*time.Second)
	if err != nil {
		return err
	}
	logger.Info("using lock file %s", fileLock.GetContextFilePath())
	if r.ParseOnly {
		if err = r.buildScript(); err != nil {
			// 这个 script 目前没用，主要用于定位生成的解析命令是否正确，以及方便手动处理
			return err
		}
		return r.ParseBinlogFiles()
	} else if !r.BinlogOpt.Flashback { // 正向解析
		// server 端的 max_allowed_packet 也要够大，调用 defer 来设置回去
		recoverPacket, err := setGlobalMaxAllowedPacket(r.dbWorker, r.MySQLClientOpt.maxAllowedPacket())
		if err != nil {
			return err
		}
		if recoverPacket != nil {
			defer recoverPacket()
		}
		if r.BinlogOpt.Idempotent {
			// 这个要在主函数运行，调用 defer 来设置回去
			newValue := "IDEMPOTENT"
			originValue, err := r.dbWorker.SetSingleGlobalVarAndReturnOrigin("slave_exec_mode", newValue)
			if err != nil {
				return err
			}
			if originValue != newValue {
				defer func() {
					if err := r.dbWorker.SetSingleGlobalVar("slave_exec_mode", originValue); err != nil {
						logger.Error("fail to set back slave_exec_mode=%s", originValue)
					}
				}()
			}
		}

		// 这里要考虑命令行的长度，挨个遍历 binlog file，而不是全部传入命令行
		// 但要注意导入用的密码，不能在期间发生改变. (ADMIN密码可能会被随机化，临时密码会在单据存续期间保持不变)
		fileCount := len(r.BinlogFiles)
		outFile := filepath.Join(r.taskDir, fmt.Sprintf("import_binlog_%s.log", r.WorkID))
		errFile := filepath.Join(r.taskDir, fmt.Sprintf("import_binlog_%s.err", r.WorkID))
		for i, oneFile := range r.BinlogFiles {
			// 深拷贝 BinlogOpt，避免 StartPos 等与文件关联的参数污染后续文件
			localOpt := *r.BinlogOpt
			if oneFile == r.BinlogStartFile {
				localOpt.StartPos = r.BinlogStartPos
			} else {
				localOpt.StartPos = 0
			}
			parseCmd, err := localOpt.ReturnParseCommandForFile(r.BinlogDir, oneFile, r.enableObjectFilter)
			if err != nil {
				return err
			}
			// gomysqlbinlog ... | mysql ...
			cmd := fmt.Sprintf(`%s | %s >>%s 2>%s`, parseCmd, r.mysqlCli, outFile, errFile)
			logger.Info("[%d/%d] command: %s", i+1, fileCount,
				mysqlcomm.ClearSensitiveInformation(mysqlcomm.RemovePassword(cmd)))

			// 标准输出，错误输出到打印到 errFile 了
			retContent, err := mysqlutil.ExecCommandMySQLShell(cmd)
			if err != nil {
				errStr, _ := cmutil.NewGrepLines(errFile, true, false).
					MatchWordsExclude([]string{"Using a password"}, 2)
				return errors.WithMessagef(err, "errFile: %s\nstdoutStr:%s\nerrContent:%s\n",
					errFile, retContent, errStr)
			}
			// 因为错误日志都重定向到文件了，所以真实错误判断要从 errFile 中读取
			errContent, _ := cmutil.NewGrepLines(errFile, true, false).
				MatchWordsExclude([]string{"Using a password"}, 2)
			if errContent != "" {
				logger.Error(errContent)
				return errors.New(errContent)
			}
		}
	} else {
		return errors.New("flashback=true must have parse_only=true")
	}
	return nil
}

// Import import_binlog.sh
func (r *GoApplyBinlog) Import() error {

	return BinlogImport(r.taskDir, r.importScript, r.dbWorker)

}

// BinlogImport run import_binlog.sh
func BinlogImport(taskDir, scriptName string, dbWorker *native.DbWorker) error {
	// server 端的 max_allowed_packet 也要够大，调用 defer 来设置回去
	recoverPacket, err := setGlobalMaxAllowedPacket(dbWorker, maxAllowedPacketBinlogApply)
	if err != nil {
		return err
	}
	if recoverPacket != nil {
		defer recoverPacket()
	}
	newValue := "IDEMPOTENT"
	originValue, err := dbWorker.SetSingleGlobalVarAndReturnOrigin("slave_exec_mode", newValue)
	if err != nil {
		return err
	}
	if originValue != newValue {
		defer func() {
			if err := dbWorker.SetSingleGlobalVar("slave_exec_mode", originValue); err != nil {
				logger.Error("fail to set back slave_exec_mode=%s", originValue)
			}
		}()
	}
	script := fmt.Sprintf(`cd %s && %s > import.log 2>import.err`, taskDir, scriptName)
	logger.Warn("run script: %s", script)
	_, err = mysqlutil.ExecCommandMySQLShell(script)
	if err != nil {
		return errors.Wrapf(err, "run import_binlog.sh has error")
	}
	return nil
}

// WaitDone TODO
func (r *GoApplyBinlog) WaitDone() error {
	// 通过 lsof 查看 mysqlbinlog 当前打开的是那个 binlog，来判断进度
	return nil
}

// PostCheck TODO
func (r *GoApplyBinlog) PostCheck() error {
	// 检查 infodba_schema.master_slave_heartbeat 里面的时间与 target_time 差异不超过 65s
	return nil
}

// GetDBWorker TODO
func (r *GoApplyBinlog) GetDBWorker() *native.DbWorker {
	return r.dbWorker
}

// GetTaskDir TODO
func (r *GoApplyBinlog) GetTaskDir() string {
	return r.taskDir
}

func (r *GoApplyBinlog) GetScriptName() string {
	return r.importScript
}
