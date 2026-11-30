package tools

import (
	"fmt"
	"path/filepath"

	"dbm-services/mysql/db-tools/dbactuator/pkg/core/cst"
)

// ExternalTool 外部工具类型
type ExternalTool string

const (
	// ToolMysqlclient mysql 系统自带的 mysql 客户端，与 mysqld 同版本
	ToolMysqlclient ExternalTool = "mysql"
	// ToolMysqlbinlog mysql 系统自带的 mysqlbinlog (/usr/local/mysql/...)
	ToolMysqlbinlog ExternalTool = "mysqlbinlog"
	// ToolMysqlclient57 mysql57 dba-toolkit 下基于 5.7 增强修复的 mysql 客户端
	ToolMysqlclient57 ExternalTool = "mysql57"
	// ToolMysqlbinlog57 mysqlbinlog57 dba-toolkit 下基于 5.7 增强修复的 mysqlbinlog
	ToolMysqlbinlog57 ExternalTool = "mysqlbinlog57"

	// ToolMysqlbinlogRollback mysqlbinlog_rollback
	ToolMysqlbinlogRollback ExternalTool = "mysqlbinlog_rollback"
	// ToolMysqlbinlogRollback80 mysqlbinlog_rollback80
	ToolMysqlbinlogRollback80 ExternalTool = "mysqlbinlog_rollback80"
	ToolGoMysqlbinlog         ExternalTool = "gomysqlbinlog"
	// ToolBinlogSplitter binlogsplitter 把 mysqlbinlog 输出里的大事务拆分成小事务
	ToolBinlogSplitter ExternalTool = "binlogsplitter"
	// ToolMysqlTableChecksum mysql-table-checksum
	ToolMysqlTableChecksum ExternalTool = "mysql-table-checksum"
	// ToolPtTableChecksum pt-table-checksum
	ToolPtTableChecksum ExternalTool = "pt-table-checksum"
	// ToolPtTableSync pt-table-sync
	ToolPtTableSync ExternalTool = "pt-table-sync"
	// ToolDbbackupGo dbbackup
	ToolDbbackupGo ExternalTool = "dbbackup"
	// ToolMysqlRotatebinlog binlog 清理
	ToolMysqlRotatebinlog ExternalTool = "rotatebinlog"
	// ToolMySQLCrond crond
	ToolMySQLCrond ExternalTool = "mysql-crond"
	// ToolMySQLMonitor mysql monitor
	ToolMySQLMonitor ExternalTool = "mysql-monitor"
	// ToolMload mload
	ToolMload ExternalTool = "mload"
	// ToolXLoad xload
	ToolXLoad ExternalTool = "xload"
	// ToolQPress qpress
	ToolQPress ExternalTool = "qpress"
	ToolZstd   ExternalTool = "gozstd"
	// ToolPv pv
	ToolPv ExternalTool = "pv"
)

// defaultPath defaults path
var defaultPath = map[ExternalTool]string{
	ToolMload:                 "/home/mysql/dbbackup/MLOAD/MLOAD.pl",
	ToolXLoad:                 "/home/mysql/dbbackup/xtrabackup/xload.pl",
	ToolQPress:                "/home/mysql/dbbackup-go/bin/qpress",
	ToolZstd:                  "/home/mysql/dbbackup-go/bin/gozstd",
	ToolPv:                    "/home/mysql/dbbackup-go/bin/pv",
	ToolMysqlclient:           filepath.Join("/usr/local/mysql/bin", "mysql"),
	ToolMysqlbinlog:           filepath.Join("/usr/local/mysql/bin", "mysqlbinlog"),
	ToolMysqlclient57:         filepath.Join(cst.DBAToolkitPath, "mysql"),
	ToolMysqlbinlog57:         filepath.Join(cst.DBAToolkitPath, "mysqlbinlog"),
	ToolGoMysqlbinlog:         filepath.Join(cst.DBAToolkitPath, string(ToolGoMysqlbinlog)),
	ToolBinlogSplitter:        filepath.Join(cst.DBAToolkitPath, string(ToolBinlogSplitter)),
	ToolMysqlbinlogRollback:   filepath.Join(cst.DBAToolkitPath, string(ToolMysqlbinlogRollback)),
	ToolMysqlbinlogRollback80: filepath.Join(cst.DBAToolkitPath, "mysqlbinlog_rollback80"),
	ToolMysqlTableChecksum:    filepath.Join(cst.ChecksumInstallPath, string(ToolMysqlTableChecksum)),
	ToolPtTableChecksum:       filepath.Join(cst.ChecksumInstallPath, string(ToolPtTableChecksum)),
	ToolPtTableSync:           filepath.Join(cst.ChecksumInstallPath, string(ToolPtTableSync)),
	ToolDbbackupGo:            filepath.Join(cst.DbbackupGoInstallPath, string(ToolDbbackupGo)),
	ToolMySQLCrond:            filepath.Join(cst.MySQLCrondInstallPath, string(ToolMySQLCrond)),
	ToolMySQLMonitor:          filepath.Join(cst.MySQLMonitorInstallPath, string(ToolMySQLMonitor)),
	ToolMysqlRotatebinlog:     filepath.Join(cst.MysqlRotateBinlogInstallPath, string(ToolMysqlRotatebinlog)),
}

// ToolPath 基本结构
type ToolPath struct {
	Tools map[ExternalTool]string `json:"tools"`
}

// ToolSet 外部工具
type ToolSet struct {
	// 外部指定工具路径
	Tools map[ExternalTool]string `json:"tools"`
	maps  map[ExternalTool]string
}

// NewToolSetWithDefault 加载全部默认工具
func NewToolSetWithDefault() (*ToolSet, error) {
	res := &ToolSet{maps: defaultPath}
	err := res.validate()
	if err != nil {
		return nil, err
	}
	return res, nil
}

// NewToolsSetWithDefaultNoValidate 无验证
func NewToolsSetWithDefaultNoValidate() *ToolSet {
	return &ToolSet{maps: defaultPath}
}

// NewToolSetWithPick 按需加载
func NewToolSetWithPick(tools ...ExternalTool) (*ToolSet, error) {
	maps := make(map[ExternalTool]string)
	for _, tool := range tools {
		if p, ok := defaultPath[tool]; ok {
			maps[tool] = p
		} else {
			err := fmt.Errorf("%s not registered", tool)
			return nil, err
		}
	}
	res := &ToolSet{maps: maps}
	if err := res.validate(); err != nil {
		return nil, err
	}
	return res, nil
}

// NewToolSetWithPickNoValidate 无验证
func NewToolSetWithPickNoValidate(tools ...ExternalTool) *ToolSet {
	maps := make(map[ExternalTool]string)
	for _, tool := range tools {
		if p, ok := defaultPath[tool]; ok {
			maps[tool] = p
		} else {
			maps[tool] = ""
		}
	}
	return &ToolSet{maps: maps}
}

// Merge merge tools to left ToolSet
func (s *ToolSet) Merge(tools *ToolSet) error {
	s.maps = s.Tools
	if s.maps == nil {
		s.maps = make(map[ExternalTool]string)
	}
	if err := s.validate(); err != nil {
		return err
	}
	for toolName, toolPath := range tools.maps {
		if _, ok := s.maps[toolName]; !ok {
			s.maps[toolName] = toolPath
		}
	}
	return nil
}

// Set modify a tool path
// 没有校验 toolName 和 toolPath
func (s *ToolSet) Set(toolName ExternalTool, toolPath string) error {
	if s.maps == nil {
		s.maps = make(map[ExternalTool]string)
	}
	s.maps[toolName] = toolPath
	return nil
}
