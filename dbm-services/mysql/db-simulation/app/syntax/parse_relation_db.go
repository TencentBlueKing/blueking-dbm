/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package syntax

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime/debug"
	"slices"
	"strings"
	"sync"

	"github.com/samber/lo"

	"dbm-services/common/go-pubpkg/logger"
)

// AnalyzeConcurrency 解析并发度
const AnalyzeConcurrency = 10

// DoParseRelationDbs parse relation db from sql file
func (tf *TmysqlParseFile) DoParseRelationDbs(version string) (createDbs, relationDbs, allCommands []string,
	dumpAll bool,
	err error) {
	logger.Info("doing....")
	tf.result = make(map[string]*CheckInfo)
	tf.tmpWorkdir = tf.BaseWorkdir
	tf.mu = sync.Mutex{}

	if !tf.IsLocalFile {
		if err = tf.Init(); err != nil {
			logger.Error("Do init failed %s", err.Error())
			return nil, nil, nil, false, err
		}
		if err = tf.Downloadfile(); err != nil {
			logger.Error("failed to download sql file from the product library %s", err.Error())
			return nil, nil, nil, false, err
		}
	}
	logger.Info("all sql files download ok ~")
	executedSqlFileChan := make(chan string, len(tf.uniqueFileNames()))
	go func() {
		if err = tf.Execute(executedSqlFileChan, version); err != nil {
			logger.Error("failed to execute tmysqlparse: %s", err.Error())
		}
		close(executedSqlFileChan)
	}()

	logger.Info("start to analyze the parsing result")
	createDbs, relationDbs, allCommands, dumpAll, err = tf.doParseInchan(executedSqlFileChan, version)
	if err != nil {
		logger.Error("failed to analyze the parsing result:%s", err.Error())
		return nil, nil, nil, false, err
	}
	logger.Info("createDbs:%v", createDbs)
	logger.Info("relationDbs:%v", relationDbs)
	logger.Info("all commands: %v", allCommands)
	logger.Info("dumpAll:%v", dumpAll)
	dumpDbs := []string{}
	for _, d := range relationDbs {
		if slices.Contains(createDbs, d) {
			continue
		}
		dumpDbs = append(dumpDbs, d)
	}
	return lo.Uniq(createDbs), lo.Uniq(dumpDbs), lo.Uniq(allCommands), dumpAll, nil
}

// doParseInchan RelationDbs do parse relation db
func (t *TmysqlParse) doParseInchan(executedSqlFileCh chan string,
	mysqlVersion string) (createDbs []string, relationDbs []string, allCommands []string, dumpAll bool, err error) {
	var errs []error
	c := make(chan struct{}, AnalyzeConcurrency)
	errChan := make(chan error)
	wg := &sync.WaitGroup{}
	//  stopChan len 必须要和 AnalyzeConcurrency 保持一致
	stopChan := make(chan struct{}, AnalyzeConcurrency)

	for sqlfile := range executedSqlFileCh {
		wg.Add(1)
		go func(fileName string) {
			defer wg.Done()

			c <- struct{}{}
			defer func() { <-c }()

			cdbs, dbs, commands, dumpAllDbs, err := t.analyzeRelationDbs(fileName, mysqlVersion)
			logger.Info("createDbs:%v,dbs:%v,dumpAllDbs:%v,err:%v", cdbs, dbs, dumpAllDbs, err)
			if err != nil {
				logger.Error("analyzeRelationDbs failed %s", err.Error())
				select {
				case errChan <- err:
				default:
					logger.Warn("errChan full, error dropped")
				}
				return
			}
			// 如果有dumpall 则直接返回退出,不在继续分析
			if dumpAllDbs {
				t.mu.Lock()
				dumpAll = true
				t.mu.Unlock()
				stopChan <- struct{}{}
				return
			}
			t.mu.Lock()
			relationDbs = append(relationDbs, dbs...)
			createDbs = append(createDbs, cdbs...)
			allCommands = append(allCommands, commands...)
			t.mu.Unlock()
		}(sqlfile)
	}

	go func() {
		wg.Wait()
		close(errChan)
		stopChan <- struct{}{}
	}()

	for {
		select {
		case err := <-errChan:
			errs = append(errs, err)
		case <-stopChan:
			return createDbs, relationDbs, allCommands, dumpAll, errors.Join(errs...)
		}
	}
}

// analyzeRelationDbs 分析变更sql相关的db
func (t *TmysqlParse) analyzeRelationDbs(inputfileName, mysqlVersion string) (
	createDbs []string,
	relationDbs []string,
	allCommandType []string,
	dumpAll bool,
	err error) {
	// 使用 defer 统一处理返回值去重，避免在每个 return 语句中重复调用
	defer func() {
		createDbs = lo.Uniq(createDbs)
		relationDbs = lo.Uniq(relationDbs)
		allCommandType = lo.Uniq(allCommandType)
	}()

	defer func() {
		if r := recover(); r != nil {
			logger.Error("panic error:%v,stack:%s", r, string(debug.Stack()))
		}
	}()
	f, err := os.Open(t.getAbsOutputFilePath(inputfileName, mysqlVersion))
	if err != nil {
		logger.Error("open file failed %s", err.Error())
		return nil, nil, nil, false, err
	}
	defer f.Close()
	reader := bufio.NewReader(f)
	currentDb := ""
	for {
		line, errx := reader.ReadBytes(byte('\n'))
		if errx != nil {
			if errx == io.EOF {
				break
			}
			logger.Error("read Line Error %s", errx.Error())
			return nil, nil, nil, false, errx
		}
		if len(line) == 1 && line[0] == byte('\n') {
			continue
		}
		var res ParseLineQueryBase
		if err = json.Unmarshal(line, &res); err != nil {
			logger.Error("json unmarshal line:%s failed %s", string(line), err.Error())
			return nil, nil, nil, false, err
		}
		//  ErrorCode !=0 就是语法错误
		if res.ErrorCode != 0 {
			return nil, nil, nil, false, fmt.Errorf("%s", res.ErrorMsg)
		}
		if lo.IsEmpty(res.Command) {
			continue
		}
		if res.Command == SQLTypeUseDb {
			currentDb = res.DbName
		}
		if lo.IsNotEmpty(res.DbName) {
			relationDbs = append(relationDbs, res.DbName)
		}
		// create db not need dump db
		if slices.Contains([]string{SQLTypeCreateDb}, res.Command) {
			createDbs = append(createDbs, res.DbName)
			continue
		}
		if slices.Contains([]string{SQLTypeCreateProcedure, SQLTypeCreateFunction, SQLTypeCreateView, SQLTypeCreateTrigger},
			res.Command) {
			return nil, relationDbs, allCommandType, true, nil
		}
		extraDbs, needDumpAll, extraErr := collectRelationDbsFromLine(res, line, currentDb)
		if extraErr != nil {
			return nil, nil, nil, false, extraErr
		}
		relationDbs = append(relationDbs, extraDbs...)
		if needDumpAll {
			return nil, relationDbs, allCommandType, true, nil
		}
		if res.Command == SQLTypeCreateTable {
			var c CreateTableResult
			if err = json.Unmarshal(line, &c); err != nil {
				logger.Error("json unmarshal line:%s failed %s", string(line), err.Error())
				return nil, nil, nil, false, err
			}
			// 需要排除create table like
			if c.IsCreateTableLike || c.IsCreateTableSelect {
				return nil, relationDbs, allCommandType, true, nil
			}
		}
		allCommandType = append(allCommandType, res.Command)
	}
	return createDbs, relationDbs, allCommandType, false, nil
}

// collectRelationDbsFromLine 按需解析多表 DML、insert/replace select 及子查询语句的关联库。
// 若存在无法确定归属库的有效基表（无库名前缀且无 USE 上下文），或旧版 parser 未输出 subqueries，
// 则安全回退 dumpAll=true，宁可多 dump 绝不漏表。
func collectRelationDbsFromLine(res ParseLineQueryBase, line []byte, currentDb string) (dbs []string, dumpAll bool, err error) {
	isMulti := res.Command == SQLTypeUpdateMulti || res.Command == SQLTypeDeleteMulti
	hasSubqueryOrInsertSelect := res.HasSubQuery ||
		res.Command == SQLTypeInsertSelect ||
		res.Command == SQLTypeReplaceSelect
	if !isMulti && !hasSubqueryOrInsertSelect {
		return nil, false, nil
	}

	var refLine tableRefParseLine
	if err = json.Unmarshal(line, &refLine); err != nil {
		logger.Error("json unmarshal tableRefParseLine:%s failed %s", string(line), err.Error())
		return nil, false, err
	}

	if hasSubqueryOrInsertSelect {
		if len(refLine.Subqueries) == 0 {
			return nil, true, nil
		}
		refs := collectAllBaseTableRefs(refLine.AllTableReferences, refLine.TableReferences, refLine.Tables, refLine.Subqueries, "")
		for _, ref := range refs {
			if ref.DbName != "" {
				dbs = append(dbs, ref.DbName)
				continue
			}
			if currentDb == "" {
				return dbs, true, nil
			}
			dbs = append(dbs, currentDb)
		}
		return dbs, false, nil
	}

	for _, ref := range collectAllBaseTableRefs(nil, nil, refLine.Tables, nil, "") {
		if ref.DbName != "" {
			dbs = append(dbs, ref.DbName)
			continue
		}
		if currentDb == "" {
			return dbs, true, nil
		}
		dbs = append(dbs, currentDb)
	}
	return dbs, false, nil
}

// ParseSpecialTbls parse special tables
func (tf *TmysqlParseFile) ParseSpecialTbls(mysqlVersion string) (relationTbls []RelationTbl, err error) {
	m := make(map[string][]string)
	for _, fileName := range tf.uniqueFileNames() {
		mm, err := tf.parseSpecialSQLFile(fileName, mysqlVersion)
		if err != nil {
			logger.Error("parseAlterSQLFile failed %s", err.Error())
			return nil, err
		}
		for k, v := range mm {
			m[k] = append(m[k], v...)
		}
	}
	for k, v := range m {
		relationTbls = append(relationTbls, RelationTbl{
			DbName: k,
			Tbls:   lo.Uniq(v),
		})
	}
	return relationTbls, nil
}

// RelationTbl dunmp db and table
type RelationTbl struct {
	DbName string   `json:"db_name"`
	Tbls   []string `json:"tbls"`
}

// specialSQLParseLine 用于 parseSpecialSQLFile 解析顶层表、多表 DML 与子查询基表引用
type specialSQLParseLine struct {
	ParseIncludeTableBase
	Tables             []TableReference `json:"tables,omitempty"`
	AllTableReferences []TableReference `json:"all_table_references,omitempty"`
	Subqueries         []SubqueryInfo   `json:"subqueries,omitempty"`
}

// parseSpecialSQLFile 解析指定库表
func (t *TmysqlParse) parseSpecialSQLFile(inputFileName, mysqlVersion string) (m map[string][]string, err error) {
	// Secure file path handling
	filePath := t.getAbsOutputFilePath(inputFileName, mysqlVersion)

	// Validate file path is clean and within expected directory
	cleanPath := filepath.Clean(filePath)
	baseDir := filepath.Clean(t.BaseWorkdir) // Assuming BaseWorkdir is the safe base directory

	// Check if path is within base directory
	if !strings.HasPrefix(cleanPath, baseDir+string(filepath.Separator)) {
		logger.Error("attempted path traversal attack: %s", cleanPath)
		return nil, fmt.Errorf("invalid file path")
	}

	// Verify file exists and is regular file
	if fi, errx := os.Stat(cleanPath); errx != nil {
		logger.Error("file stat failed: %s", errx.Error())
		return nil, errx
	} else if fi.IsDir() {
		logger.Error("path is directory: %s", cleanPath)
		return nil, fmt.Errorf("invalid file type")
	}

	// Open with restricted permissions
	f, err := os.OpenFile(cleanPath, os.O_RDONLY, 0400)
	if err != nil {
		logger.Error("open file failed: %s", err.Error())
		return nil, err
	}
	m = make(map[string][]string)
	defer f.Close()
	reader := bufio.NewReader(f)
	currentDb := ""
	for {
		line, errx := reader.ReadBytes(byte('\n'))
		if errx != nil {
			if errx == io.EOF {
				break
			}
			logger.Error("read Line Error %s", errx.Error())
			return nil, errx
		}
		if len(line) == 1 && line[0] == byte('\n') {
			continue
		}
		var baseRes specialSQLParseLine
		if err = json.Unmarshal(line, &baseRes); err != nil {
			logger.Error("json unmarshal line:%s failed %s", string(line), err.Error())
			return nil, err
		}
		// 严格限定仅 change_db 更新 currentDb，禁止被单条语句自带的 db_name 污染后续语句
		if baseRes.Command == SQLTypeUseDb {
			currentDb = baseRes.DbName
		}
		stmtDb := resolveDbName(baseRes.DbName, currentDb)
		if lo.IsNotEmpty(baseRes.TableName) {
			m[stmtDb] = append(m[stmtDb], baseRes.TableName)
		}
		// 合并多表 DML、SELECT 与子查询中的全部有效基表引用
		for _, ref := range collectAllBaseTableRefs(baseRes.AllTableReferences, baseRes.TableReferences, baseRes.Tables, baseRes.Subqueries, "") {
			targetDb := resolveDbName(ref.DbName, currentDb)
			m[targetDb] = append(m[targetDb], ref.TableName)
		}
		// 额外解析 create_table / alter_table 中的外键引用 (reference_definition.ref_table)，
		// 把被引用的目标表也纳入相关表集合，避免 dump 时漏掉外键依赖
		if err = collectRefTables(line, stmtDb, baseRes.Command, m); err != nil {
			return nil, err
		}
	}
	return m, nil
}

// collectRefTables 解析 CREATE TABLE / ALTER TABLE 行中的外键引用，
// 把被引用的表归并到对应库的相关表集合
//   - 当 ref_db 为空时归属 currentDb（同库引用）；
//   - 当 ref_db 非空时归属 ref_db（跨库引用）。
//
// 仅对 create_table / alter_table 做二次反序列化，其它命令直接跳过，避免无谓开销
func collectRefTables(line []byte, currentDb, command string, m map[string][]string) error {
	switch command {
	case SQLTypeCreateTable:
		var c CreateTableResult
		if err := json.Unmarshal(line, &c); err != nil {
			logger.Error("json unmarshal create_table line:%s failed %s", string(line), err.Error())
			return err
		}
		for _, col := range c.CreateDefinitions.ColDefs {
			addRefTable(m, currentDb, col.ReferenceDefinition)
		}
		for _, key := range c.CreateDefinitions.KeyDefs {
			addRefTable(m, currentDb, key.ReferenceDefinition)
		}
	case SQLTypeAlterTable:
		var a AlterTableResult
		if err := json.Unmarshal(line, &a); err != nil {
			logger.Error("json unmarshal alter_table line:%s failed %s", string(line), err.Error())
			return err
		}
		for _, cmd := range a.AlterCommands {
			addRefTable(m, currentDb, cmd.ColDef.ReferenceDefinition)
			addRefTable(m, currentDb, cmd.KeyDef.ReferenceDefinition)
		}
	}
	return nil
}

// addRefTable 将外键引用的目标表追加到 m
// refDef 为 nil 或 RefTable 为空时跳过（没有外键引用）
func addRefTable(m map[string][]string, currentDb string, refDef *ReferenceDefinition) {
	if refDef == nil || refDef.RefTable == "" {
		return
	}
	targetDb := refDef.RefDb
	if targetDb == "" {
		targetDb = currentDb
	}
	m[targetDb] = append(m[targetDb], refDef.RefTable)
}
