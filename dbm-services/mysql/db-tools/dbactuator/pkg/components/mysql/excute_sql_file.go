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
			fileContent, err := readFile(filePath)
			if err != nil {
				logger.Error("读取SQL文件%s失败:%s", filePath, err.Error())
				return err
			}
			sum := sha256.Sum256(fileContent)
			hashsum := hex.EncodeToString(sum[:])
			if existFile, ok := hashMap[hashsum]; ok {
				return fmt.Errorf("文件内容重复, 文件: %s 和 %s 的hash相同, 请检查", sqlFile, existFile)
			}
			hashMap[hashsum] = sqlFile
		}
	}
	return nil
}

func (e *ExecuteSQLFileComp) parseBlockingTables(port int) (blockingTableMap map[string][]string, err error) {
	blockingTableMap = make(map[string][]string)
	alldbs, err := e.dbConns[port].ShowDatabases()
	if err != nil {
		logger.Error("获取实例db list失败:%s", err.Error())
		return nil, err
	}
	dbsExcluesysdbs := util.FilterOutStringSlice(alldbs, computil.GetGcsSystemDatabasesIgnoreTest("5.7"))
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
		for _, dbName := range realexcutedbs {
			for _, sqlFile := range f.SQLFiles {
				var fileContent []byte
				fileContent, err = readFile(path.Join(e.taskdir, sqlFile))
				if err != nil {
					logger.Error("读取文件%s失败:%s", path.Join(e.taskdir, sqlFile), err.Error())
					return nil, err
				}
				var sqlLines []string
				sqlLines, err = ghost.ParseSQLFile(string(fileContent))
				if err != nil {
					logger.Error("解析sql文件%s失败:%s", sqlFile, err.Error())
					return nil, err
				}
				var realdb string
				realdb = dbName
				for _, sqlLine := range sqlLines {
					var db, tb string
					isUseDb, thedb := ghost.IsUseDb(sqlLine)
					if isUseDb {
						realdb = thedb
						continue
					}
					isAlter, _ := ghost.IsAlterSQL(sqlLine)
					if isAlter {
						db, tb, err = ghost.ParseSqlSchemaInfo(sqlLine)
						if err != nil {
							return nil, err
						}
						if lo.IsNotEmpty(db) {
							realdb = db
						}
						blockingTableMap[realdb] = append(blockingTableMap[realdb], tb)
					}
				}
			}
		}
	}
	return blockingTableMap, nil
}

// readFile 按行读取并过滤--开头的行
func readFile(file string) (content []byte, err error) {
	f, err := os.Open(file)
	if err != nil {
		return nil, err
	}
	defer f.Close()

	var filtered []string
	var buf []byte
	reader := bufio.NewReader(f)
	for {
		line, isPrefix, err := reader.ReadLine()
		if err != nil {
			if err == io.EOF {
				break
			}
			logger.Error("read Line Error %s", err.Error())
			return nil, err
		}
		buf = append(buf, line...)
		if isPrefix {
			continue
		}
		bs := buf
		buf = []byte{}
		lineStr := string(bs)
		trimmed := strings.TrimSpace(lineStr)
		if trimmed == "" || strings.HasPrefix(trimmed, "/*!") || strings.HasPrefix(trimmed, "--") {
			continue
		}
		filtered = append(filtered, lineStr)
	}
	return []byte(strings.Join(filtered, "\n")), nil
}

// CheckBlockingDDLPcls check ddl blocking at spider
func (e *ExecuteSQLFileComp) CheckBlockingDDLPcls() (err error) {
	defer e.closeDb()
	for _, port := range e.ports {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Minute)
		defer cancel()
		done := make(chan error, 1)
		go func() {
			done <- e.checkBlockingAtSpiderOne(port)
		}()
		select {
		case err = <-done:
			if err != nil {
				logger.Error("check ddl blocking at %s:%d failed: %s", e.Params.Host, port, err.Error())
				return err
			}
		case <-ctx.Done():
			logger.Error("check ddl blocking at %s:%d timeout", e.Params.Host, port)
			return fmt.Errorf("check ddl blocking at %s:%d timeout", e.Params.Host, port)
		}
	}
	return nil
}

// checkBlockingAtSpiderOne Slave check may blocking tables at spider slave
func (e *ExecuteSQLFileComp) checkBlockingAtSpiderOne(port int) (err error) {
	blockingTableMap, err := e.parseBlockingTables(port)
	if err != nil {
		return err
	}
	tdbctlConn := &native.TdbctlDbWork{DbWorker: *e.dbConns[port]}
	var svrs []native.Server
	svrs, err = tdbctlConn.GetBlockingCheckNode()
	if err != nil {
		logger.Error("GetBlockingCheckNode failed:%s", err.Error())
		return err
	}
	if len(svrs) == 0 {
		return fmt.Errorf("没有找到检查节点,请检查集群中控路由是否正确")
	}
	ctrl := make(chan struct{}, 10)
	errChan := make(chan error)
	wg := sync.WaitGroup{}
	for _, svr := range svrs {
		conn, errc := svr.Opendb("")
		if errc != nil {
			logger.Error("Connect %s failed:%s", svr.ServerName, errc.Error())
			return errc
		}
		wg.Add(1)
		ctrl <- struct{}{}
		go func(gconn *sql.DB) {
			defer func() { <-ctrl; wg.Done() }()
			err = e.checkBlockingFromProcesslist(gconn, blockingTableMap)
			if err != nil {
				errChan <- fmt.Errorf("检查实例%s: %s:%d 存在阻塞风险:%s,手动解决后可重试", svr.ServerName, svr.Host, svr.Port, err.Error())
			}
		}(conn)
	}
	go func() {
		wg.Wait()
		close(errChan)
	}()
	errs := make([]error, 0)
	for err := range errChan {
		errs = append(errs, err)
	}
	if len(errs) > 0 {
		return errors.Join(errs...)
	}
	// 对spider slave 进一步的检查
	checkSpiderSvrs, err := tdbctlConn.GetSlaveSpiderNodes()
	if err != nil {
		logger.Error("GetSlaveSpiderNodes failed:%s", err.Error())
		return err
	}
	// 加入检查临时节点，临时节点在中控没有特征，只能外部传入进来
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
	for _, svr := range checkSpiderSvrs {
		conn, errc := svr.Opendb("")
		if errc != nil {
			logger.Error("Connect %s failed:%s", svr.ServerName, errc.Error())
			return errc
		}
		err = e.checkBlockingTables(conn, blockingTableMap)
		if err != nil {
			return fmt.Errorf("检查实例%s: %s:%d 存在阻塞风险:%s,手动解决后可重试", svr.ServerName, svr.Host, svr.Port, err.Error())
		}
	}
	return err
}

func (e *ExecuteSQLFileComp) checkBlockingFromProcesslist(db *sql.DB, blockingTableMap map[string][]string) (
	err error) {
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
	err = udb.Select(&plcs, query, args...)
	if err != nil {
		return err
	}
	var errs []error
	for _, pl := range plcs {
		if !pl.Info.Valid {
			continue
		}
		for _, tables := range blockingTableMap {
			for _, tb := range tables {
				if strings.Contains(pl.Info.String, tb) {
					errs = append(errs, fmt.Errorf("the processlist [%s] is blocking ddl, please resolve it first", pl.Info.String))
				}
			}
		}

	}
	return errors.Join(errs...)
}

func (e *ExecuteSQLFileComp) checkBlockingTables(db *sql.DB, blockingTableMap map[string][]string) (err error) {
	conn, err := db.Conn(context.Background())
	if err != nil {
		return err
	}
	defer conn.Close()
	// 设置锁超时时间
	_, err = conn.ExecContext(context.Background(), "SET lock_wait_timeout = 1;")
	if err != nil {
		logger.Error("设置锁超时时间失败:%s", err.Error())
		return err
	}
	// nolint
	defer conn.ExecContext(context.Background(), "unlock tables;")
	logger.Info("blockingTableMap %v", blockingTableMap)
	// 首次检查
	var errs []error
	for db, blockingTable := range blockingTableMap {
		checkTables := lo.Uniq(blockingTable)
		chunkSize := 10
		if len(checkTables) >= 1000 {
			chunkSize = 100
		}
		for _, tbs := range lo.Chunk(checkTables, chunkSize) {
			if len(tbs) == 0 {
				continue
			}
			_, err = conn.ExecContext(context.Background(), buildLockMoreTables(db, tbs))
			if err != nil && cmutil.NewMySQLError(err).Code != 1146 { // Table xxx  doesn't exist 忽略
				if chunkSize == 100 {
					// nolint
					conn.ExecContext(context.Background(), "unlock tables;")
					for _, ltbs := range lo.Chunk(tbs, 10) {
						_, err = conn.ExecContext(context.Background(), buildLockMoreTables(db, ltbs))
						if err != nil && cmutil.NewMySQLError(err).Code != 1146 { // Table xxx  doesn't exist 忽略
							logger.Error("这些表%v存在活跃查询,可能会阻塞DDL的执行:%s", tbs, err.Error())
							errs = append(errs, fmt.Errorf("这些表%v存在活跃查询,可能会阻塞DDL的执行:%s", tbs, err.Error()))
						}
					}
				} else {
					logger.Error("这些表%v存在活跃查询,可能会阻塞DDL的执行:%s", tbs, err.Error())
					errs = append(errs, fmt.Errorf("这些表%v存在活跃查询,可能会阻塞DDL的执行:%s", tbs, err.Error()))
				}
			}
			// nolint 解锁
			conn.ExecContext(context.Background(), "unlock tables;")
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
						duplicatedbs))
				}
			}
		}
	}
	return errors.Join(errs...)
}

// Init init
func (e *ExecuteSQLFileComp) Init() (err error) {
	e.cleanHistorySQLDir()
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
		e.taskdir = strings.TrimSpace(e.Params.FilePath)
		if e.taskdir == "" {
			e.taskdir = cst.BK_PKG_INSTALL_PATH
		}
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

// Execute execute
func (e *ExecuteSQLFileComp) Execute() (err error) {
	defer e.closeDb()
	for _, port := range e.ports {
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

// OpenDdlExecuteByCtl tendbcluster变更时候 sed 之前考虑是否需要保留源文件
// 此方法仅用于spider集群变更
func (e *ExecuteSQLFileComp) OpenDdlExecuteByCtl() (err error) {
	for _, f := range e.Params.ExecuteObjects {
		for _, sqlFile := range f.SQLFiles {
			stdout, err := osutil.StandardShellCommand(
				false,
				fmt.Sprintf(`sed -i '1 i\/*!50600 SET ddl_execute_by_ctl=1*/;' %s`, path.Join(e.taskdir, sqlFile)),
			)
			if err != nil {
				logger.Error("sed insert ddl_execute_by_ctl failed %s,stdout:%s", err.Error(), stdout)
				return err
			}
			logger.Info("sed at %s,stdout:%s", sqlFile, stdout)
		}
	}
	return
}

// executeOne 执行导入SQL文件
//
//	@receiver e
//	@return err
func (e *ExecuteSQLFileComp) executeOne(port int) (err error) {
	alldbs, err := e.dbConns[port].ShowDatabases()
	if err != nil {
		logger.Error("获取实例db list失败:%s", err.Error())
		return err
	}
	dbsExcluesysdbs := util.FilterOutStringSlice(alldbs, computil.GetGcsSystemDatabasesIgnoreTest(e.vermap[port]))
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
		logger.Info("will real excute on %v", realexcutedbs)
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
		for _, sqlFile := range f.SQLFiles {
			for _, dbName := range realexcutedbs {
				start := time.Now()
				err = client.ExecuteSqlByMySQLClientOne(sqlFile, dbName, true)
				e.execResults = append(e.execResults, SQLFileExecResult{
					Port:     port,
					SQLFile:  sqlFile,
					DBName:   dbName,
					Duration: int(time.Since(start).Seconds()),
					Success:  err == nil,
				})
				if err != nil {
					logger.Error("执行%s文件失败, db:%s :%s", sqlFile, dbName, err.Error())
					return err
				}
			}
		}
	}
	return err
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
