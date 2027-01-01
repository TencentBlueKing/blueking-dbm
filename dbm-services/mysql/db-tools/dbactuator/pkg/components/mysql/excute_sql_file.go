/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

// Package mysql TODO
//
//	ignore_dbnames: 变更时候需要忽略的dbname,支持正则匹配 [db1,db2,db3%]
//	dbnames: 变更时候 需要指定的变更的库
package mysql

import (
	"bufio"
	"context"
	"crypto/md5"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"

	"github.com/jmoiron/sqlx"
	"github.com/samber/lo"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/computil"
	"dbm-services/mysql/db-tools/dbactuator/pkg/core/cst"
	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/ghost"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/mysqlutil"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/osutil"
)

// ExecuteSQLFileComp execute sql file component
type ExecuteSQLFileComp struct {
	GeneralParam             *components.GeneralParam `json:"general"`
	Params                   *ExecuteSQLFileParam     `json:"extend"`
	ExecuteSQLFileRunTimeCtx `json:"-"`
}

// ExecuteSQLFileParam execute sql file param
type ExecuteSQLFileParam struct {
	Host              string                      `json:"host"  validate:"required,ip"`             // 当前实例的主机地址
	Ports             []int                       `json:"ports"`                                    // 被监控机器的上所有需要监控的端口
	CharSet           string                      `json:"charset" validate:"required,checkCharset"` // 字符集参数
	FilePath          string                      `json:"file_path"`                                // 文件路径
	FilePathSubfix    string                      `json:"file_path_suffix"`
	FileBaseDir       string                      `json:"file_base_dir"`
	ExecuteObjects    []ExecuteSQLFileObj         `json:"execute_objects"`
	Force             bool                        `json:"force"`                   // 是否强制执行 执行出错后，是否继续往下执行
	SqlFilesMd5       map[string]string           `json:"sql_files_md5,omitempty"` // 文件名到 MD5。空则跳过校验
	IsSpider          bool                        `json:"is_spider"`               // 是否是spider集群
	JustCheckDDLBlock bool                        `json:"just_check_ddl_block"`    // 只检查ddl阻塞
	MntSpiderInstance map[int][]SpiderMntInstance `json:"mnt_spider_instance"`
	Engine            string                      `json:"engine"`  // 引擎类型 gh-ost 需要用
	BillId            uint                        `json:"bill_id"` // billId
}

// MaxSQLFileNameLen SQL 文件名最大长度。
// err log 拼装为 {sqlfile}.{db}.err，Linux NAME_MAX=255，MySQL 库名最长 64，
// 因此 255 - 1 - 64 - 4 = 186。
const MaxSQLFileNameLen = 186

// ExecuteSQLFileObj 单个文件的执行对象
// 一次可以多个文件操作不同的数据库
type ExecuteSQLFileObj struct {
	//	SQLFile string `json:"sql_file"` // 变更文件名称
	LineId        int      `json:"line_id"`
	SQLFiles      []string `json:"sql_files"`      // 变更文件名称
	IgnoreDbNames []string `json:"ignore_dbnames"` // 忽略的,需要排除变更的dbName,支持模糊匹配
	DbNames       []string `json:"dbnames"`        // 需要变更的DBNames,支持模糊匹配
}

// SpiderMntInstance spider mnt instance
type SpiderMntInstance struct {
	Host string `json:"host"`
	Port int    `json:"port"`
}

// SQLFileExecResult 单个文件在单个库上的执行耗时记录
type SQLFileExecResult struct {
	Port     int    `json:"-"`
	SQLFile  string `json:"sql_file"`
	DBName   string `json:"db_name"`  // 执行对象库
	Duration int    `json:"duration"` // 单位：秒（整数）
	Success  bool   `json:"success"`
}

// ExecuteSQLFileRunTimeCtx 运行时上下文
type ExecuteSQLFileRunTimeCtx struct {
	ports              []int
	dbConns            map[Port]*native.DbWorker
	vermap             map[Port]string // 当前实例的数据版本
	charsetmap         map[Port]string // 当前实例的字符集
	socketmap          map[Port]string // 当前实例的socket value
	taskdir            string
	execResults        []SQLFileExecResult // 执行耗时记录
	needSessionTcAdmin bool                // PreCheck 确认本机 Tc_is_primary=1 后，导入会话打开 tc_admin
}

// Example TODO
func (e *ExecuteSQLFileComp) Example() interface{} {
	return ExecuteSQLFileComp{
		GeneralParam: &components.GeneralParam{},
		Params: &ExecuteSQLFileParam{
			Host:           "127.0.0.1",
			Ports:          []int{3306, 3307},
			CharSet:        "utf8",
			FilePath:       "/data/workspace",
			FileBaseDir:    "/data",
			FilePathSubfix: "sqlfile_",
			ExecuteObjects: []ExecuteSQLFileObj{
				{
					SQLFiles:      []string{"111.sql"},
					IgnoreDbNames: []string{"a%"},
					DbNames:       []string{"db1", "db2"},
				},
			},
			Force:       false,
			SqlFilesMd5: map[string]string{"111.sql": "d41d8cd98f00b204e9800998ecf8427e"},
			IsSpider:    false,
		},
	}
}

var readSQLFileMD5 = func(filePath string) (string, error) {
	f, err := os.Open(filePath)
	if err != nil {
		return "", err
	}
	defer f.Close()
	sum := md5.New()
	if _, err = io.Copy(sum, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(sum.Sum(nil)), nil
}

func normalizeSQLFileMD5(raw string) (string, bool) {
	digest := strings.ToLower(strings.TrimSpace(raw))
	if len(digest) != 32 {
		return "", false
	}
	for _, ch := range digest {
		if (ch < '0' || ch > '9') && (ch < 'a' || ch > 'f') {
			return "", false
		}
	}
	return digest, true
}

func (e *ExecuteSQLFileComp) checkSQLFilesMd5() error {
	if e.Params == nil || len(e.Params.SqlFilesMd5) == 0 {
		logger.Warn("sql_files_md5 为空，跳过 SQL 文件 MD5 校验，继续执行")
		return nil
	}
	hashed := map[string]struct{}{}
	var errs []error
	for _, obj := range e.Params.ExecuteObjects {
		for _, sqlFile := range obj.SQLFiles {
			if _, done := hashed[sqlFile]; done {
				continue
			}
			hashed[sqlFile] = struct{}{}
			if sqlFile == "" || sqlFile != path.Base(sqlFile) || strings.Contains(sqlFile, "..") {
				logger.Error("SQL文件MD5校验失败: filename=%s, 原因=illegal_filename", sqlFile)
				errs = append(errs, fmt.Errorf("SQL文件名非法:%s", sqlFile))
				continue
			}
			expectedRaw, ok := e.Params.SqlFilesMd5[sqlFile]
			if !ok {
				logger.Error("SQL文件MD5校验失败: filename=%s, 原因=missing_digest", sqlFile)
				errs = append(errs, fmt.Errorf("SQL文件MD5缺失:%s", sqlFile))
				continue
			}
			expected, ok := normalizeSQLFileMD5(expectedRaw)
			if !ok {
				logger.Error("SQL文件MD5校验失败: filename=%s, expected=%s, 原因=illegal_md5", sqlFile, expectedRaw)
				errs = append(errs, fmt.Errorf("SQL文件MD5非法:%s", sqlFile))
				continue
			}
			filePath := path.Join(e.taskdir, sqlFile)
			actual, err := readSQLFileMD5(filePath)
			if err != nil {
				logger.Error("SQL文件MD5校验失败: filename=%s, 原因=read_failed, 错误=%s", sqlFile, err.Error())
				errs = append(errs, fmt.Errorf("读取SQL文件失败:%s", sqlFile))
				continue
			}
			if actual != expected {
				logger.Error("SQL文件MD5校验失败: filename=%s, 期望MD5=%s, 实际MD5=%s", sqlFile, expected, actual)
				errs = append(errs, fmt.Errorf("SQL文件MD5不一致:%s", sqlFile))
				continue
			}
			logger.Info("SQL文件MD5校验通过: filename=%s, md5=%s", sqlFile, actual)
		}
	}
	return errors.Join(errs...)
}

// PreCheck do some check step
func (e *ExecuteSQLFileComp) PreCheck() (err error) {
	if err = e.CheckSQLFileNameLength(); err != nil {
		logger.Error("SQL文件名长度检查失败:%s", err.Error())
		return err
	}
	if err = e.CheckSQLFileExist(); err != nil {
		logger.Error("SQL文件存在性检查失败:%s", err.Error())
		return err
	}
	if err = e.checkSQLFilesMd5(); err != nil {
		logger.Error("SQL文件MD5校验失败:%s", err.Error())
		return err
	}
	logger.Info("检查单行里面的SQL文件内容重复性检查")
	if err = e.checkDuplicateFileInObjects(); err != nil {
		logger.Error("SQL文件内容重复性检查失败:%s", err.Error())
		return err
	}
	for _, port := range e.ports {
		if err = e.checkDuplicateObjects(port); err != nil {
			logger.Error("SQL文件内容重复性检查失败:%s", err.Error())
			return err
		}
	}
	if err = e.checkTcIsPrimaryStatus(); err != nil {
		logger.Error("检查 tc_is_primary 失败:%s", err.Error())
		return err
	}
	return
}

const sessionTcAdminSQL = "SET SESSION tc_admin=1"

func sessionTcAdminInitCommand(needSessionTcAdmin bool) string {
	if needSessionTcAdmin {
		return sessionTcAdminSQL
	}
	return ""
}

func queryTcIsPrimary(dbConn *native.DbWorker) (found bool, val string, err error) {
	var item native.MySQLGlobalVariableItem
	err = dbConn.Queryxs(&item, "show status like 'tc_is_primary'")
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return false, "", nil
		}
		return false, "", err
	}
	return true, strings.TrimSpace(item.Value), nil
}

func (e *ExecuteSQLFileComp) checkTcIsPrimaryStatus() (err error) {
	e.needSessionTcAdmin = false
	for _, port := range e.ports {
		dbConn, ok := e.dbConns[port]
		if !ok || dbConn == nil {
			continue
		}
		found, val, qerr := queryTcIsPrimary(dbConn)
		if qerr != nil {
			return fmt.Errorf("查询 %s:%d tc_is_primary 失败: %w", e.Params.Host, port, qerr)
		}
		if !found {
			continue
		}
		if val != "1" {
			return fmt.Errorf("%s:%d 不是当前 tdbctl primary, Tc_is_primary=%s", e.Params.Host, port, val)
		}
		e.needSessionTcAdmin = true
	}
	return nil
}

func (e *ExecuteSQLFileComp) cleanHistorySQLDir() {
	if e.Params.FilePathSubfix == "" {
		return
	}
	cleanCmd := fmt.Sprintf(`find %s -maxdepth 1 -name %s* -type d -mtime +60 |xargs -i rm -r {};`,
		cst.BK_PKG_INSTALL_PATH,
		e.Params.FilePathSubfix)
	logger.Info("delete before 60 days dump sql file")
	logger.Info("will execute: %s", cleanCmd)
	out, err := osutil.StandardShellCommand(false, cleanCmd)
	if err != nil {
		logger.Warn("clean sql file failed:%s,out:%s", err.Error(), out)
		return
	}
	logger.Info("clean sql file success")
}

// CheckSQLFileNameLength 检查 SQL 文件名长度，避免拼装 err log 时超过文件系统 NAME_MAX
func (e *ExecuteSQLFileComp) CheckSQLFileNameLength() (err error) {
	var sqlFiles []string
	for _, f := range e.Params.ExecuteObjects {
		sqlFiles = append(sqlFiles, f.SQLFiles...)
	}
	return checkSQLFileNameLength(sqlFiles)
}

// checkSQLFileNameLength 校验 SQL 文件名长度（纯函数，便于单测）
func checkSQLFileNameLength(sqlFiles []string) error {
	var errs []error
	for _, sqlFile := range sqlFiles {
		baseName := path.Base(sqlFile)
		if len(baseName) > MaxSQLFileNameLen {
			errs = append(errs, fmt.Errorf(
				"SQL文件名过长:%s, 长度%d, 上限%d(err log 为 {sqlfile}.{db}.err, 需满足 NAME_MAX=255), 请缩短文件名",
				baseName, len(baseName), MaxSQLFileNameLen,
			))
		}
	}
	return errors.Join(errs...)
}

// CheckSQLFileExist 检查文件是否存在
func (e *ExecuteSQLFileComp) CheckSQLFileExist() (err error) {
	var errs []error
	for _, f := range e.Params.ExecuteObjects {
		for _, sqlFile := range f.SQLFiles {
			if !cmutil.FileExists(path.Join(e.taskdir, sqlFile)) {
				err = fmt.Errorf("文件不存在:%s", sqlFile)
				errs = append(errs, err)
			}
		}
	}
	return errors.Join(errs...)
}

// checkDuplicateFileInObjects 使用流式 SHA-256 校验单行 ExecuteSQLFileObj 内是否存在内容重复的 SQL 文件。
func (e ExecuteSQLFileComp) checkDuplicateFileInObjects() (err error) {
	for _, f := range e.Params.ExecuteObjects {
		// 如果文件只有一个，则跳过
		if len(f.SQLFiles) <= 1 {
			continue
		}
		// 校验每个文件的sha256, 如果存在相同的则报错，并抛出冲突的文件
		hashMap := make(map[string]string) // hash => 文件名
		for _, sqlFile := range f.SQLFiles {
			filePath := path.Join(e.taskdir, sqlFile)
			hashsum, err := hashFilteredSQLFile(filePath)
			if err != nil {
				logger.Error("读取SQL文件%s失败:%s", filePath, err.Error())
				return err
			}
			if existFile, ok := hashMap[hashsum]; ok {
				return fmt.Errorf("文件内容重复, 文件: %s 和 %s 的hash相同, 请检查", sqlFile, existFile)
			}
			hashMap[hashsum] = sqlFile
		}
	}
	return nil
}

// sqlFileTableOp 表示 SQL 文件中解析出的一条 USE 或 ALTER TABLE 操作。
type sqlFileTableOp struct {
	isUse bool
	db    string
	table string
}

// parseSQLFileTableOps 读取并解析单个 SQL 文件中的 USE/ALTER TABLE 操作序列。
func parseSQLFileTableOps(filePath string) ([]sqlFileTableOp, error) {
	fileContent, err := readFile(filePath)
	if err != nil {
		logger.Error("读取文件%s失败:%s", filePath, err.Error())
		return nil, err
	}
	sqlLines, err := ghost.ParseSQLFile(string(fileContent))
	if err != nil {
		logger.Error("解析sql文件%s失败:%s", filePath, err.Error())
		return nil, err
	}
	var ops []sqlFileTableOp
	for _, sqlLine := range sqlLines {
		if isUseDb, thedb := ghost.IsUseDb(sqlLine); isUseDb {
			ops = append(ops, sqlFileTableOp{isUse: true, db: thedb})
			continue
		}
		if isAlter, _ := ghost.IsAlterSQL(sqlLine); isAlter {
			db, tb, parseErr := ghost.ParseSqlSchemaInfo(sqlLine)
			if parseErr != nil {
				return nil, parseErr
			}
			ops = append(ops, sqlFileTableOp{db: db, table: tb})
		}
	}
	return ops, nil
}

// parseBlockingTables 解析本次待执行 SQL 中涉及 ALTER TABLE 的目标库表映射。
// 每个 SQL 文件仅读取和做一次 AST 解析，再按目标库在内存中回放操作序列。
func (e *ExecuteSQLFileComp) parseBlockingTables(port int) (blockingTableMap map[string][]string, err error) {
	blockingTableMap = make(map[string][]string)
	alldbs, err := e.dbConns[port].ShowDatabases()
	if err != nil {
		logger.Error("获取实例db list失败:%s", err.Error())
		return nil, err
	}
	dbsExcluesysdbs := util.FilterOutStringSlice(alldbs, computil.GetGcsSystemDatabasesIgnoreTest(e.vermap[port]))
	opsCache := make(map[string][]sqlFileTableOp)
	for _, f := range e.Params.ExecuteObjects {
		var realexcutedbs, intentionDbs, ignoreDbs []string
		// 获得目标库 因为是通配符 所以需要获取完整名称
		intentionDbs, err = e.Match(dbsExcluesysdbs, f.ParseDbParamRe())
		if err != nil {
			return nil, err
		}
		// 获得忽略库
		ignoreDbs, err = e.Match(dbsExcluesysdbs, f.ParseIgnoreDbParamRe())
		if err != nil {
			return nil, err
		}
		// 获取最终需要执行的库
		realexcutedbs = util.FilterOutStringSlice(intentionDbs, ignoreDbs)
		if len(realexcutedbs) == 0 {
			return nil, fmt.Errorf("没有适配到任何需要变更的db,可能db不存在请检查")
		}
		for _, sqlFile := range f.SQLFiles {
			ops, cached := opsCache[sqlFile]
			if !cached {
				ops, err = parseSQLFileTableOps(path.Join(e.taskdir, sqlFile))
				if err != nil {
					return nil, err
				}
				opsCache[sqlFile] = ops
			}
			for _, dbName := range realexcutedbs {
				realdb := dbName
				for _, op := range ops {
					if op.isUse {
						realdb = op.db
						continue
					}
					if lo.IsNotEmpty(op.db) {
						realdb = op.db
					}
					blockingTableMap[realdb] = append(blockingTableMap[realdb], op.table)
				}
			}
		}
	}
	return blockingTableMap, nil
}

// forEachFilteredSQLLine 按行流式读取 SQL 文件，跳过空行、/*! 和 -- 开头行。
func forEachFilteredSQLLine(file string, fn func(line string)) error {
	f, err := os.Open(file)
	if err != nil {
		return err
	}
	defer f.Close()

	var buf []byte
	reader := bufio.NewReader(f)
	for {
		line, isPrefix, err := reader.ReadLine()
		if err != nil {
			if err == io.EOF {
				break
			}
			logger.Error("read Line Error %s", err.Error())
			return err
		}
		buf = append(buf, line...)
		if isPrefix {
			continue
		}
		lineStr := string(buf)
		buf = buf[:0]
		trimmed := strings.TrimSpace(lineStr)
		if trimmed == "" || strings.HasPrefix(trimmed, "/*!") || strings.HasPrefix(trimmed, "--") {
			continue
		}
		fn(lineStr)
	}
	return nil
}

// readFile 按行读取并过滤空行、/*! 和 -- 开头的行。
func readFile(file string) (content []byte, err error) {
	var filtered []string
	if err = forEachFilteredSQLLine(file, func(line string) {
		filtered = append(filtered, line)
	}); err != nil {
		return nil, err
	}
	return []byte(strings.Join(filtered, "\n")), nil
}

// hashFilteredSQLFile 流式计算过滤后 SQL 文件内容的 SHA-256（结果与 readFile + sha256.Sum256 一致）。
func hashFilteredSQLFile(file string) (string, error) {
	h := sha256.New()
	first := true
	err := forEachFilteredSQLLine(file, func(line string) {
		if !first {
			_, _ = h.Write([]byte("\n"))
		}
		first = false
		_, _ = h.Write([]byte(line))
	})
	if err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

// CheckBlockingDDLPcls 检查各个端口对应的 Spider 及后端分片是否存在可能阻塞 DDL 的活跃查询或锁。
func (e *ExecuteSQLFileComp) CheckBlockingDDLPcls() (err error) {
	defer e.closeDb()
	for _, port := range e.ports {
		if err = e.checkBlockingDDLPclsOne(port); err != nil {
			return err
		}
	}
	return nil
}

// checkBlockingDDLPclsOne 对单个端口执行带 30 分钟超时控制的 DDL 阻塞检查，避免循环内 defer cancel 堆积。
func (e *ExecuteSQLFileComp) checkBlockingDDLPclsOne(port int) error {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Minute)
	defer cancel()
	if err := e.checkBlockingAtSpiderOne(ctx, port); err != nil {
		if errors.Is(err, context.DeadlineExceeded) {
			logger.Error("check ddl blocking at %s:%d timeout: %s", e.Params.Host, port, err.Error())
			return fmt.Errorf("check ddl blocking at %s:%d timeout: %w", e.Params.Host, port, err)
		}
		logger.Error("check ddl blocking at %s:%d failed: %s", e.Params.Host, port, err.Error())
		return err
	}
	return nil
}

// resolveBlockingMapForServer 按节点角色把逻辑库名映射为该节点实际使用的库名：
// SPT/SPT_SLAVE 分片节点使用 {db}_{shardNum}，Spider 节点保持逻辑库名。
func resolveBlockingMapForServer(svr native.Server, logicalMap map[string][]string) map[string][]string {
	var shardNum string
	switch {
	case native.SvrNameIsMasterShard(svr.ServerName):
		shardNum = native.GetShardNumberFromMasterServerName(svr.ServerName)
	case native.SvrNameIsSlaveShard(svr.ServerName):
		shardNum = native.GetShardNumberFromSlaveServerName(svr.ServerName)
	default:
		return logicalMap
	}
	shardMap := make(map[string][]string, len(logicalMap))
	for db, tables := range logicalMap {
		shardMap[ghost.BuildShardDbName(db, shardNum)] = tables
	}
	return shardMap
}

// checkBlockingAtSpiderOne 并发检查所有节点 processlist（全量聚合错误），再串行对 slave/运维节点试锁。
func (e *ExecuteSQLFileComp) checkBlockingAtSpiderOne(ctx context.Context, port int) error {
	blockingTableMap, err := e.parseBlockingTables(port)
	if err != nil {
		return err
	}
	tdbctlConn := &native.TdbctlDbWork{DbWorker: *e.dbConns[port]}
	svrs, err := tdbctlConn.GetBlockingCheckNode()
	if err != nil {
		logger.Error("GetBlockingCheckNode failed:%s", err.Error())
		return err
	}
	if len(svrs) == 0 {
		return fmt.Errorf("没有找到检查节点,请检查集群中控路由是否正确")
	}

	sem := make(chan struct{}, 10)
	var (
		wg   sync.WaitGroup
		mu   sync.Mutex
		errs []error
	)
	appendErr := func(targetErr error) {
		mu.Lock()
		errs = append(errs, targetErr)
		mu.Unlock()
	}

loop:
	for _, svr := range svrs {
		select {
		case sem <- struct{}{}:
		case <-ctx.Done():
			appendErr(ctx.Err())
			break loop
		}
		wg.Add(1)
		go func(node native.Server) {
			defer func() {
				<-sem
				wg.Done()
			}()
			conn, errc := node.Opendb("")
			if errc != nil {
				logger.Error("Connect %s failed:%s", node.ServerName, errc.Error())
				appendErr(fmt.Errorf("连接实例%s: %s:%d 失败:%s", node.ServerName, node.Host, node.Port, errc.Error()))
				return
			}
			defer conn.Close()

			nodeMap := resolveBlockingMapForServer(node, blockingTableMap)
			if qerr := e.checkBlockingFromProcesslist(ctx, conn, nodeMap); qerr != nil {
				appendErr(fmt.Errorf("检查实例%s: %s:%d 存在阻塞风险:%s,手动解决后可重试", node.ServerName, node.Host, node.Port, qerr.Error()))
			}
		}(svr)
	}
	wg.Wait()
	if len(errs) > 0 {
		return errors.Join(errs...)
	}

	// 对 spider slave 及运维临时节点进一步的试锁检查，按 host:port 去重避免重复检查。
	checkSpiderSvrs, err := tdbctlConn.GetSlaveSpiderNodes()
	if err != nil {
		logger.Error("GetSlaveSpiderNodes failed:%s", err.Error())
		return err
	}
	if mntSpiders, ok := e.Params.MntSpiderInstance[port]; ok {
		for _, mntSpider := range mntSpiders {
			mntSvr, errx := tdbctlConn.GetSpiderNode(mntSpider.Host, mntSpider.Port)
			if errx != nil {
				logger.Error("查询运维节点[%s:%d]路由失败:%s", mntSpider.Host, mntSpider.Port, errx.Error())
				return errx
			}
			checkSpiderSvrs = append(checkSpiderSvrs, mntSvr)
		}
	}
	seenNodes := make(map[string]struct{}, len(checkSpiderSvrs))
	for _, svr := range checkSpiderSvrs {
		key := fmt.Sprintf("%s:%d", svr.Host, svr.Port)
		if _, dup := seenNodes[key]; dup {
			continue
		}
		seenNodes[key] = struct{}{}
		if err = ctx.Err(); err != nil {
			return err
		}
		if err = func(node native.Server) error {
			conn, errc := node.Opendb("")
			if errc != nil {
				logger.Error("Connect %s failed:%s", node.ServerName, errc.Error())
				return errc
			}
			defer conn.Close()
			if lockErr := e.checkBlockingTables(ctx, conn, blockingTableMap); lockErr != nil {
				return fmt.Errorf("检查实例%s: %s:%d 存在阻塞风险:%s,手动解决后可重试", node.ServerName, node.Host, node.Port, lockErr.Error())
			}
			return nil
		}(svr); err != nil {
			return err
		}
	}
	return nil
}

// buildIdentBoundaryRegexp 构造忽略大小写、按 MySQL 标识符边界匹配的正则，兼容反引号与含点名称。
func buildIdentBoundaryRegexp(ident string) *regexp.Regexp {
	return regexp.MustCompile(`(?i)(?:^|[^a-zA-Z0-9_$])` + regexp.QuoteMeta(ident) + `(?:$|[^a-zA-Z0-9_$])`)
}

// truncateRunes 按 Unicode 字符数截断过长 SQL 摘要，避免截断多字节字符。
func truncateRunes(s string, maxRunes int) string {
	r := []rune(s)
	if len(r) <= maxRunes {
		return s
	}
	return string(r[:maxRunes]) + "..."
}

type blockingDBMatcher struct {
	db     string
	dbRe   *regexp.Regexp
	tblRes []*regexp.Regexp
}

// matchBlockingProcesslist 按标识符边界正则与 pl.DB 三场景匹配阻塞查询，每条连接仅报告一次。
func matchBlockingProcesslist(plcs []native.SelectProcessListResp, nodeBlockingMap map[string][]string) []error {
	matchers := make([]blockingDBMatcher, 0, len(nodeBlockingMap))
	for db, tables := range nodeBlockingMap {
		uniqTables := lo.Uniq(tables)
		if len(uniqTables) == 0 {
			continue
		}
		tblRes := make([]*regexp.Regexp, 0, len(uniqTables))
		for _, tb := range uniqTables {
			tblRes = append(tblRes, buildIdentBoundaryRegexp(tb))
		}
		matchers = append(matchers, blockingDBMatcher{
			db:     db,
			dbRe:   buildIdentBoundaryRegexp(db),
			tblRes: tblRes,
		})
	}
	var errs []error
	for _, pl := range plcs {
		if !pl.Info.Valid {
			continue
		}
		sqlText := pl.Info.String
		plDB := ""
		if pl.DB.Valid {
			plDB = strings.TrimSpace(pl.DB.String)
		}
		matched := false
		for _, m := range matchers {
			if plDB != "" && !strings.EqualFold(plDB, m.db) {
				// 异库连接仅在 SQL 显式引用目标库名时才继续检查表名。
				if !m.dbRe.MatchString(sqlText) {
					continue
				}
			}
			for _, tbRe := range m.tblRes {
				if tbRe.MatchString(sqlText) {
					errs = append(errs, fmt.Errorf(
						"the processlist [id=%d, user=%s, db=%s, time=%ss, info=%s] is blocking ddl, please resolve it first",
						pl.ID, pl.User, plDB, pl.Time, truncateRunes(sqlText, 500),
					))
					matched = true
					break
				}
			}
			if matched {
				break
			}
		}
	}
	return errs
}

// checkBlockingFromProcesslist 查询节点上运行超过 60s 的活跃查询并匹配待变更库表。
func (e *ExecuteSQLFileComp) checkBlockingFromProcesslist(
	ctx context.Context, db *sql.DB, blockingTableMap map[string][]string,
) (err error) {
	var userExcluded = []string{"repl", "system user", "event_scheduler"}
	var plcs []native.SelectProcessListResp

	xdb := sqlx.NewDb(db, "mysql")
	udb := xdb.Unsafe()
	query, args, err := sqlx.In(
		"select * from information_schema.processlist where  Command <> 'Sleep' and Time > ? and User Not In (?)",
		60, userExcluded,
	)
	if err != nil {
		logger.Error("查询实例%s的processlist失败:%s", e.Params.Host, err.Error())
		return err
	}
	err = udb.SelectContext(ctx, &plcs, query, args...)
	if err != nil {
		return err
	}
	return errors.Join(matchBlockingProcesslist(plcs, blockingTableMap)...)
}

// unlockTables 使用独立短超时 context 执行解锁，避免主 ctx 已超时取消时无法释放表锁。
func unlockTables(conn *sql.Conn) {
	unlockCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	// nolint
	_, _ = conn.ExecContext(unlockCtx, "unlock tables;")
}

// checkBlockingTables 在目标节点上以 1s 锁超时分批执行 FLUSH TABLE ... WITH READ LOCK 试锁。
func (e *ExecuteSQLFileComp) checkBlockingTables(
	ctx context.Context, db *sql.DB, blockingTableMap map[string][]string,
) (err error) {
	conn, err := db.Conn(ctx)
	if err != nil {
		return err
	}
	// 先注册 Close 再注册 unlockTables，确保 LIFO 退出顺序为：先解锁、后归还连接。
	defer conn.Close()
	// 设置锁超时时间
	_, err = conn.ExecContext(ctx, "SET lock_wait_timeout = 1;")
	if err != nil {
		logger.Error("设置锁超时时间失败:%s", err.Error())
		return err
	}
	defer unlockTables(conn)
	logger.Info("blockingTableMap %v", blockingTableMap)
	// 首次检查
	var errs []error
	for dbName, blockingTable := range blockingTableMap {
		checkTables := lo.Uniq(blockingTable)
		chunkSize := 10
		if len(checkTables) >= 1000 {
			chunkSize = 100
		}
		for _, tbs := range lo.Chunk(checkTables, chunkSize) {
			if len(tbs) == 0 {
				continue
			}
			if err = ctx.Err(); err != nil {
				return err
			}
			_, err = conn.ExecContext(ctx, buildLockMoreTables(dbName, tbs))
			if err != nil && cmutil.NewMySQLError(err).Code != 1146 { // Table xxx  doesn't exist 忽略
				if chunkSize == 100 {
					unlockTables(conn)
					for _, ltbs := range lo.Chunk(tbs, 10) {
						if err = ctx.Err(); err != nil {
							return err
						}
						_, err = conn.ExecContext(ctx, buildLockMoreTables(dbName, ltbs))
						if err != nil && cmutil.NewMySQLError(err).Code != 1146 { // Table xxx  doesn't exist 忽略
							logger.Error("这些表%v存在活跃查询,可能会阻塞DDL的执行:%s", ltbs, err.Error())
							errs = append(errs, fmt.Errorf("这些表%v存在活跃查询,可能会阻塞DDL的执行:%s", ltbs, err.Error()))
						}
					}
				} else {
					logger.Error("这些表%v存在活跃查询,可能会阻塞DDL的执行:%s", tbs, err.Error())
					errs = append(errs, fmt.Errorf("这些表%v存在活跃查询,可能会阻塞DDL的执行:%s", tbs, err.Error()))
				}
			}
			unlockTables(conn)
		}
	}
	return errors.Join(errs...)
}

func buildLockMoreTables(db string, tables []string) string {
	items := []string{}
	for _, tb := range lo.Uniq(tables) {
		items = append(items, fmt.Sprintf("`%s`.`%s`", db, tb))
	}
	ql := fmt.Sprintf("flush table %s with read lock;", strings.Join(items, ","))
	logger.Info("lock more tables:%s", ql)
	return ql
}

// checkDuplicateObjects  判断每行变更对象，是否存在相同文件变更相同db的情况
func (e *ExecuteSQLFileComp) checkDuplicateObjects(port int) (err error) {
	var errs []error
	alldbs, err := e.dbConns[port].ShowDatabases()
	if err != nil {
		logger.Error("获取实例db list失败:%s", err.Error())
		return err
	}
	dbsExcluesysdbs := util.FilterOutStringSlice(alldbs, computil.GetGcsSystemDatabasesIgnoreTest(e.vermap[port]))
	m := make(map[int][]string)
	for _, f := range e.Params.ExecuteObjects {
		var realexcutedbs []string
		// 获得目标库 因为是通配符 所以需要获取完整名称
		intentionDbs, err := e.Match(dbsExcluesysdbs, f.ParseDbParamRe())
		if err != nil {
			return err
		}
		// 获得忽略库
		ignoreDbs, err := e.Match(dbsExcluesysdbs, f.ParseIgnoreDbParamRe())
		if err != nil {
			return err
		}
		// 获取最终需要执行的库
		realexcutedbs = util.FilterOutStringSlice(intentionDbs, ignoreDbs)
		m[f.LineId] = realexcutedbs
	}
	total := len(e.Params.ExecuteObjects)
	for i, baseObj := range e.Params.ExecuteObjects {
		for j := i + 1; j < total; j++ {
			nextObj := e.Params.ExecuteObjects[j]
			duplicateFiles := lo.Intersect(baseObj.SQLFiles, nextObj.SQLFiles)
			// 如果上一行于下一行存在文件交集
			if len(duplicateFiles) > 0 {
				// 	则判断上一行和下一行变更的db对象是否存在重叠
				baseObjdbs := m[baseObj.LineId]
				nextObjdbs := m[nextObj.LineId]
				duplicatedbs := lo.Intersect(baseObjdbs, nextObjdbs)
				if len(duplicatedbs) > 0 {
					errs = append(errs, fmt.Errorf("第%d行和第%d行存在变相同的db:%v,该文件会变更多次%v,", baseObj.LineId, nextObj.LineId, duplicatedbs,
						duplicateFiles))
				}
			}
		}
	}
	return errors.Join(errs...)
}

// Init 初始化任务目录、各端口 DB 连接及实例元数据（版本、字符集、socket）。
func (e *ExecuteSQLFileComp) Init() (err error) {
	e.cleanHistorySQLDir()
	e.taskdir = strings.TrimSpace(e.Params.FilePath)
	if e.taskdir == "" {
		e.taskdir = cst.BK_PKG_INSTALL_PATH
	}
	e.ports = make([]int, len(e.Params.Ports))
	e.dbConns = make(map[int]*native.DbWorker)
	e.vermap = make(map[int]string)
	e.socketmap = make(map[int]string)
	e.charsetmap = make(map[int]string)

	copy(e.ports, e.Params.Ports)
	for _, port := range e.ports {
		var ver, charset, socket string
		dbConn, err := native.InsObject{
			Host: e.Params.Host,
			Port: port,
			User: e.GeneralParam.RuntimeAccountParam.AdminUser,
			Pwd:  e.GeneralParam.RuntimeAccountParam.AdminPwd,
		}.Conn()
		if err != nil {
			logger.Error("Connect %d failed:%s", port, err.Error())
			return err
		}
		if ver, err = dbConn.SelectVersion(); err != nil {
			logger.Error("获取实例版本失败:%s", err.Error())
			return err
		}

		charset = e.Params.CharSet
		if e.Params.CharSet == cst.DefaultCharset {
			if charset, err = dbConn.ShowServerCharset(); err != nil {
				logger.Error("获取实例的字符集失败：%s", err.Error())
				return err
			}
		}
		if socket, err = dbConn.ShowSocket(); err != nil {
			logger.Error("获取socket value 失败:%s", err.Error())
			return err
		}
		if !cmutil.FileExists(socket) {
			socket = ""
		}

		e.dbConns[port] = dbConn
		e.vermap[port] = ver
		e.socketmap[port] = socket
		e.charsetmap[port] = charset
	}
	return nil
}

// OutputCtx 输出执行耗时结果，按端口分组；组内每条记录对应 文件×库
func (e *ExecuteSQLFileComp) OutputCtx() error {
	result := make(map[int][]SQLFileExecResult)
	for _, r := range e.execResults {
		result[r.Port] = append(result[r.Port], r)
	}
	return components.PrintOutputCtx(result)
}

// Execute 逐端口执行 SQL 文件导入，并打印端口级进度。
func (e *ExecuteSQLFileComp) Execute() (err error) {
	defer e.closeDb()
	totalPorts := len(e.ports)
	for i, port := range e.ports {
		logger.Info("[端口进度 %d/%d] 开始在 %s:%d 执行 SQL 导入", i+1, totalPorts, e.Params.Host, port)
		if err = e.executeOne(port); err != nil {
			logger.Error("execute at %d failed: %s", port, err.Error())
			return err
		}
	}
	return nil
}

func (e *ExecuteSQLFileComp) closeDb() {
	for _, port := range e.ports {
		if dbConn, ok := e.dbConns[port]; ok {
			if dbConn != nil {
				dbConn.Close()
			}
		}
	}
}

const ddlExecuteByCtlHeader = "/*!50600 SET ddl_execute_by_ctl=1*/;"

// prependLineIfAbsent 在文件首行流式插入 headerLine（剥离头部 UTF-8 BOM，已存在则幂等跳过）。
func prependLineIfAbsent(filePath, headerLine string) error {
	src, err := os.Open(filePath)
	if err != nil {
		return err
	}
	defer src.Close()

	info, err := src.Stat()
	if err != nil {
		return err
	}

	reader := bufio.NewReader(src)
	firstLine, readErr := reader.ReadString('\n')
	if readErr != nil && !errors.Is(readErr, io.EOF) {
		return readErr
	}
	cleanFirstLine := strings.TrimPrefix(firstLine, "\xef\xbb\xbf")
	if strings.TrimSpace(cleanFirstLine) == headerLine {
		return nil
	}

	tmp, err := os.CreateTemp(filepath.Dir(filePath), ".ddl_ctl_*.tmp")
	if err != nil {
		return err
	}
	tmpPath := tmp.Name()
	cleanup := true
	defer func() {
		if cleanup {
			_ = os.Remove(tmpPath)
		}
	}()

	if _, err = tmp.WriteString(headerLine + "\n"); err != nil {
		_ = tmp.Close()
		return err
	}
	if cleanFirstLine != "" {
		if _, err = tmp.WriteString(cleanFirstLine); err != nil {
			_ = tmp.Close()
			return err
		}
	}
	if !errors.Is(readErr, io.EOF) {
		if _, err = io.Copy(tmp, reader); err != nil {
			_ = tmp.Close()
			return err
		}
	}
	if err = tmp.Chmod(info.Mode()); err != nil {
		_ = tmp.Close()
		return err
	}
	if err = tmp.Sync(); err != nil {
		_ = tmp.Close()
		return err
	}
	if err = tmp.Close(); err != nil {
		return err
	}
	if err = src.Close(); err != nil {
		return err
	}
	if err = os.Rename(tmpPath, filePath); err != nil {
		return err
	}
	cleanup = false
	return nil
}

// OpenDdlExecuteByCtl 在每个待执行 SQL 文件首行幂等插入 ddl_execute_by_ctl=1 开关。
// 此方法仅用于 spider 集群变更，流式读写替代 shell sed 拼接。
func (e *ExecuteSQLFileComp) OpenDdlExecuteByCtl() (err error) {
	seen := make(map[string]struct{})
	for _, f := range e.Params.ExecuteObjects {
		for _, sqlFile := range f.SQLFiles {
			if _, ok := seen[sqlFile]; ok {
				continue
			}
			seen[sqlFile] = struct{}{}
			filePath := path.Join(e.taskdir, sqlFile)
			if err = prependLineIfAbsent(filePath, ddlExecuteByCtlHeader); err != nil {
				logger.Error("prepend ddl_execute_by_ctl failed at %s:%s", sqlFile, err.Error())
				return err
			}
			logger.Info("prepend ddl_execute_by_ctl at %s success", sqlFile)
		}
	}
	return nil
}

type sqlExecPlanItem struct {
	lineID  int
	sqlFile string
	dbName  string
}

// formatPendingExecItems 格式化未执行项预览，最多展示 maxDisplay 项。
func formatPendingExecItems(pending []sqlExecPlanItem, maxDisplay int) string {
	if len(pending) == 0 {
		return "无"
	}
	limit := len(pending)
	if maxDisplay > 0 && limit > maxDisplay {
		limit = maxDisplay
	}
	parts := make([]string, 0, limit)
	for _, item := range pending[:limit] {
		parts = append(parts, fmt.Sprintf("%s@%s", item.sqlFile, item.dbName))
	}
	if len(pending) > limit {
		return fmt.Sprintf("%s ... 等共 %d 项", strings.Join(parts, ", "), len(pending))
	}
	return strings.Join(parts, ", ")
}

// executeOne 先展开全部变更对象形成有序执行计划，再按 文件×库 顺序执行并输出进度与汇总。
func (e *ExecuteSQLFileComp) executeOne(port int) (err error) {
	alldbs, err := e.dbConns[port].ShowDatabases()
	if err != nil {
		logger.Error("获取实例db list失败:%s", err.Error())
		return err
	}
	dbsExcluesysdbs := util.FilterOutStringSlice(alldbs, computil.GetGcsSystemDatabasesIgnoreTest(e.vermap[port]))

	var plan []sqlExecPlanItem
	for _, f := range e.Params.ExecuteObjects {
		var realexcutedbs, intentionDbs, ignoreDbs []string
		// 获得目标库 因为是通配符 所以需要获取完整名称
		intentionDbs, err = e.Match(dbsExcluesysdbs, f.ParseDbParamRe())
		if err != nil {
			return err
		}
		// 获得忽略库
		ignoreDbs, err = e.Match(dbsExcluesysdbs, f.ParseIgnoreDbParamRe())
		if err != nil {
			return err
		}
		// 获取最终需要执行的库
		realexcutedbs = util.FilterOutStringSlice(intentionDbs, ignoreDbs)
		if len(realexcutedbs) == 0 {
			return fmt.Errorf("没有适配到任何db")
		}
		for _, sqlFile := range f.SQLFiles {
			for _, dbName := range realexcutedbs {
				plan = append(plan, sqlExecPlanItem{
					lineID:  f.LineId,
					sqlFile: sqlFile,
					dbName:  dbName,
				})
			}
		}
	}

	total := len(plan)
	portStart := time.Now()
	logger.Info("[port=%d] 开始执行 SQL 导入: 共 %d 组变更对象, 累计 %d 个执行项 (文件×库)", port, len(e.Params.ExecuteObjects), total)

	client := mysqlutil.ExecuteSqlAtLocal{
		IsForce:          e.Params.Force,
		Charset:          e.charsetmap[port],
		NeedShowWarnings: false,
		Host:             e.Params.Host,
		Port:             port,
		Socket:           e.socketmap[port],
		WorkDir:          e.taskdir,
		User:             e.GeneralParam.RuntimeAccountParam.AdminUser,
		Password:         e.GeneralParam.RuntimeAccountParam.AdminPwd,
		InitCommand:      sessionTcAdminInitCommand(e.needSessionTcAdmin),
	}

	succeeded := 0
	for idx, item := range plan {
		step := idx + 1
		pendingBefore := total - idx
		logger.Info(
			"[port=%d] [进度 %d/%d] 开始执行: line_id=%d, file=%s, db=%s (已完成: %d, 待执行: %d)",
			port, step, total, item.lineID, item.sqlFile, item.dbName, succeeded, pendingBefore,
		)
		start := time.Now()
		err = client.ExecuteSqlByMySQLClientOne(item.sqlFile, item.dbName, true)
		durSec := int(time.Since(start).Seconds())
		e.execResults = append(e.execResults, SQLFileExecResult{
			Port:     port,
			SQLFile:  item.sqlFile,
			DBName:   item.dbName,
			Duration: durSec,
			Success:  err == nil,
		})
		if err != nil {
			unexecuted := total - step
			totalDur := int(time.Since(portStart).Seconds())
			logger.Error(
				"[port=%d] [进度 %d/%d] 执行失败: line_id=%d, file=%s, db=%s, 耗时=%ds, err=%s (已成功: %d, 失败: 1, 未执行: %d)",
				port, step, total, item.lineID, item.sqlFile, item.dbName, durSec, err.Error(), succeeded, unexecuted,
			)
			logger.Error(
				"[port=%d] SQL 导入中断: 总计 %d, 已成功 %d, 失败 1, 未执行 %d, 总耗时 %ds; 失败项: [line_id=%d %s@%s]; 未执行项(%d): %s",
				port, total, succeeded, unexecuted, totalDur, item.lineID, item.sqlFile, item.dbName,
				unexecuted, formatPendingExecItems(plan[idx+1:], 10),
			)
			return err
		}
		succeeded++
		logger.Info(
			"[port=%d] [进度 %d/%d] 执行成功: line_id=%d, file=%s, db=%s, 耗时=%ds (已成功: %d, 未执行: %d)",
			port, step, total, item.lineID, item.sqlFile, item.dbName, durSec, succeeded, total-step,
		)
	}
	logger.Info(
		"[port=%d] SQL 导入完成: 总计 %d, 已成功 %d, 失败 0, 未执行 0, 总耗时 %ds",
		port, total, succeeded, int(time.Since(portStart).Seconds()),
	)
	return nil
}

// Match 根据show databases 返回的实际db,匹配出dbname
//
//	@receiver e
//	@receiver regularDbNames
//	@return matched
func (e *ExecuteSQLFileComp) Match(dbsExculeSysdb, regularDbNames []string) (matched []string, err error) {
	for _, regexpStr := range regularDbNames {
		re, err := regexp.Compile(regexpStr)
		if err != nil {
			logger.Error(" regexp.Compile(%s) failed:%s", regexpStr, err.Error())
			return nil, err
		}
		for _, db := range dbsExculeSysdb {
			if re.MatchString(db) {
				matched = append(matched, db)
			}
		}
	}
	return
}

// ParseDbParamRe TODO
// ConvertDbParamToRegular 解析DbNames参数成正则参数
//
//	@receiver e
func (e *ExecuteSQLFileObj) ParseDbParamRe() (s []string) {
	return changeToMatch(e.DbNames)
}

// ParseIgnoreDbParamRe  解析IgnoreDbNames参数成正则参数
//
//	@receiver e
//	@return []string
func (e *ExecuteSQLFileObj) ParseIgnoreDbParamRe() (s []string) {
	return changeToMatch(e.IgnoreDbNames)
}

// changeToMatch 将输入的参数转成正则匹配的格式
//
//	@receiver input
//	@return []string
func changeToMatch(input []string) []string {
	var result []string
	for _, str := range input {
		str = strings.ReplaceAll(str, "$", `\$`)
		str = strings.ReplaceAll(str, "?", ".")
		str = strings.ReplaceAll(str, "%", ".*")
		str = `^` + str + `$`
		result = append(result, str)
	}
	return result
}
