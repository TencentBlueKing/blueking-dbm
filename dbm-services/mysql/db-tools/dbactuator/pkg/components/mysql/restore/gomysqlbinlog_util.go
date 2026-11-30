package restore

import (
	"fmt"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/pkg/errors"
	"github.com/samber/lo"
	"github.com/spf13/cast"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/common/go-pubpkg/mysqlcomm"
	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/osutil"
)

// BinlogUtil 解析一个 binlog
type BinlogUtil interface {
	BuildArgs(filterMode bool) ([]string, error)
	Parse(binlogDir, fileName string, filterMode bool) (string, error)
}

// GoMySQLBinlogUtil TODO
type GoMySQLBinlogUtil struct {
	// File one binlog file name
	File      string `json:"-"`
	BinlogDir string `json:"-"`
	StartFile string `json:"-"`
	StopFile  string `json:"-"`
	// --start-datetime  时间格式，支持 "2006-01-02 15:04:05" or "2006-01-02T15:04:05Z07:00" 两种格式
	// 传递给 gomysqlbinlog 时，会按照机器本地时间，统一解析成 "2006-01-02 15:04:05"
	StartTime string `json:"start_time"`
	// --stop-datetime   时间格式同 StartTime，可带时区，会转换成机器本地时间
	StopTime string `json:"stop_time"`
	// --start-position
	StartPos uint `json:"start_pos,omitempty"`
	// --stop-position
	StopPos uint `json:"stop_pos,omitempty"`
	// 是否开启幂等模式, mysqlbinlog --idempotent(>=5.7)
	Idempotent bool `json:"idempotent"`
	Autocommit bool `json:"autocommit"`
	// 导入时是否记录 binlog, mysql sql_log_bin=0 or mysqlbinlog --disable-log-bin. true表示不写
	DisableLogBin         bool `json:"disable_log_bin"`
	SkipGtids             bool `json:"skip_gtids"`
	ConvRowsUpdateToWrite bool `json:"conv_rows_update_to_write"`
	// --rewrite-db="db1->xx_db1,db2->xx_db2"
	RewriteDB []string `json:"rewrite_db"`

	RowsEventType string `json:"rows_event_type"`
	RowsFilter    string `json:"rows_filter"`
	// row event 解析指定 databases。必须是精确，不能是通配
	Databases []string `json:"databases,omitempty"`
	// row event 解析指定 tables。必须是精确，不能是通配
	Tables []string `json:"tables,omitempty"`
	// row event 解析指定 忽略 databases
	ExcludeDatabases []string `json:"exclude_databases,omitempty"`
	// row event 解析指定 忽略 tables
	ExcludeTables []string `json:"exclude_tables,omitempty"`
	// QueryMatchIgnore ignore some statement query, golang regex format
	QueryMatchIgnore        string `json:"query_match_ignore"`
	QueryMatchError         string `json:"query_match_error"`
	SkipRowsEventTimeUpdate bool   `json:"skip_rows_event_time_update"`

	Verbose int `json:"-"`
	//MySQLClientOpt *MySQLClientOpt `json:"mysql_client_opt"`
	// 是否启用 flashback
	Flashback bool `json:"flashback,omitempty"`

	workDir string
	cmdArgs []string
	cmdPath string
}

// HasObjectFilter 是否指定了库表级别的过滤条件
func (b *GoMySQLBinlogUtil) HasObjectFilter() bool {
	if len(b.ExcludeDatabases) > 0 || len(b.ExcludeTables) > 0 || b.RowsFilter != "" {
		return true
	}
	if (len(b.Databases) == 1 && b.Databases[0] == "*") && (len(b.Tables) == 1 && b.Tables[0] == "*") {
		// recover all objects for binlog
		return false
	}
	return true
}

// BuildArgs 每次 Parse 之前都要调用BuildArgs，因为 StartPos,StopPos 是跟 binlog 文件关联的
func (b *GoMySQLBinlogUtil) BuildArgs(filterObject bool) ([]string, error) {
	b.cmdArgs = nil
	if b.Flashback {
		b.cmdArgs = append(b.cmdArgs, "--flashback")
	}
	if b.Idempotent {
		b.cmdArgs = append(b.cmdArgs, "--idempotent")
	}
	if b.Autocommit {
		b.cmdArgs = append(b.cmdArgs, "--autocommit")
	}
	if b.ConvRowsUpdateToWrite {
		b.cmdArgs = append(b.cmdArgs, "--conv-rows-update-to-write")
	}
	if b.SkipRowsEventTimeUpdate {
		b.cmdArgs = append(b.cmdArgs, "--skip-rows-event-time-update true")
	} else {
		b.cmdArgs = append(b.cmdArgs, "--skip-rows-event-time-update false")
	}
	if b.DisableLogBin {
		b.cmdArgs = append(b.cmdArgs, "--disable-log-bin")
	}
	if b.SkipGtids {
		if ok, err := mysqlcomm.GomysqlbinlogHasOption(b.cmdPath, "--skip-gtids"); ok {
			b.cmdArgs = append(b.cmdArgs, "--skip-gtids")
		} else {
			return nil, errors.Errorf("--skip-gtids is not supported for gomysqlbinlog:%v", err)
		}
	}
	if b.RowsEventType != "" {
		b.cmdArgs = append(b.cmdArgs, "--rows-event-type", b.RowsEventType)
	}
	if b.QueryMatchIgnore != "" {
		b.cmdArgs = append(b.cmdArgs, fmt.Sprintf("--query-match-ignore='%s'", b.QueryMatchIgnore))
	} else {
		// create/drop procedure/function 是安全的，gomysqlbinlog parser 解析器可能解析失败，直接默认规则里忽略
		b.cmdArgs = append(b.cmdArgs, `--query-match-ignore='(?i)^(create|drop)\s.*(procedure|function)\s'`)
	}
	if b.QueryMatchError != "" {
		b.cmdArgs = append(b.cmdArgs, fmt.Sprintf("--query-match-error='%s'", b.QueryMatchError))
	}
	if filterObject {
		if b.RowsFilter != "" {
			//b.cmdArgs = append(b.cmdArgs, "--rows-filter", b.RowsFilter)
			b.cmdArgs = append(b.cmdArgs, fmt.Sprintf("--rows-filter='%s'", b.RowsFilter))
		}
		if len(b.Databases) > 0 {
			b.cmdArgs = append(b.cmdArgs, "--databases", strconv.Quote(strings.Join(b.Databases, ",")))
		} else {
			b.cmdArgs = append(b.cmdArgs, "--databases='*'")
		}
		if len(b.Tables) > 0 {
			b.cmdArgs = append(b.cmdArgs, "--tables", strconv.Quote(strings.Join(b.Tables, ",")))
		} else {
			b.cmdArgs = append(b.cmdArgs, "--tables='*'")
		}
		if len(b.ExcludeDatabases) > 0 {
			b.ExcludeDatabases = lo.Uniq(append(b.ExcludeDatabases, native.INFODBA_SCHEMA))
			b.cmdArgs = append(b.cmdArgs, "--exclude-databases", strconv.Quote(strings.Join(b.ExcludeDatabases, ",")))
		}
		if len(b.ExcludeTables) > 0 {
			b.cmdArgs = append(b.cmdArgs, "--exclude-tables", strconv.Quote(strings.Join(b.ExcludeTables, ",")))
		}
	}

	if len(b.RewriteDB) > 0 {
		for _, rule := range b.RewriteDB {
			b.cmdArgs = append(b.cmdArgs, "--rewrite-db", rule)
		}
	}
	if b.StartTime != "" {
		t, err := cmutil.ParseLocalTimeString(b.StartTime)
		if err != nil {
			return nil, errors.WithMessage(err, "start_time error")
		}
		b.StartTime = t.Format(time.DateTime)
		b.cmdArgs = append(b.cmdArgs, fmt.Sprintf("--start-datetime='%s'", b.StartTime))
	}
	if b.StopTime != "" {
		t, err := cmutil.ParseLocalTimeString(b.StopTime)
		if err != nil {
			return nil, errors.WithMessage(err, "stop_time error")
		}
		b.StopTime = t.Format(time.DateTime)
		b.cmdArgs = append(b.cmdArgs, fmt.Sprintf("--stop-datetime='%s'", b.StopTime))
	} else {
		return nil, errors.Errorf("stop-datetime cannot be empty")
	}
	if b.StartPos > 0 {
		b.cmdArgs = append(b.cmdArgs, "--start-position", cast.ToString(b.StartPos))
	}
	if b.StopPos > 0 {
		b.cmdArgs = append(b.cmdArgs, "--stop-position", cast.ToString(b.StopPos))
	}

	//b.cmdArgs = append(b.cmdArgs, "--file", b.File)
	return b.cmdArgs, nil
}

// Parse 解析 binlog 文件
// 外部调用这个地方生成解析命令，如果有并发，要保证 b.cmdArgs 不会被并发修改
func (b *GoMySQLBinlogUtil) Parse(binlogDir, fileName string, filterObject bool) (string, error) {
	_, err := b.BuildArgs(filterObject)
	if err != nil {
		return "", err
	}
	resultFile := fmt.Sprintf(`%s/%s.sql`, dirBinlogParsed, fileName)
	binlogFile := filepath.Join(binlogDir, fileName)
	cmdStr := ""
	if b.workDir != "" {
		cmdStr += fmt.Sprintf("cd %s && ", b.workDir)
	}
	cmdStr += fmt.Sprintf("%s %s --file %s  -r %s",
		b.cmdPath, strings.Join(b.cmdArgs, " "), binlogFile, resultFile)
	logger.Info("parse command: %s", cmdStr)
	if outStr, err := osutil.ExecShellCommand(false, cmdStr); err != nil {
		return resultFile, errors.Wrapf(err, "fail to parse %s: %s, cmd: %s", fileName, outStr, cmdStr)
	}
	return resultFile, nil
}

// ReturnParseCommandForFile 返回解析单个 binlog 文件的命令，解析结果输出到 stdout
// 每个文件都需要重新 BuildArgs，因为 StartPos 是跟具体 binlog 文件关联的
func (b *GoMySQLBinlogUtil) ReturnParseCommandForFile(binlogDir, fileName string, filterObject bool) (string, error) {
	if _, err := b.BuildArgs(filterObject); err != nil {
		return "", err
	}
	cmd := fmt.Sprintf("cd %s && %s %s --file %s",
		binlogDir, b.cmdPath, strings.Join(b.cmdArgs, " "), fileName)
	return cmd, nil
}

func (b *GoMySQLBinlogUtil) SetCmdPath(cmdPath string) {
	b.cmdPath = cmdPath
}
func (b *GoMySQLBinlogUtil) SetWorkDir(workDir string) {
	b.workDir = workDir
}

func (b *GoMySQLBinlogUtil) Check() error {
	return nil
}
