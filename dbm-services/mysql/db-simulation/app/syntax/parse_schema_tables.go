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
	"fmt"

	"github.com/samber/lo"
)

// SchemaDbTables 单个库及其包含的表清单
type SchemaDbTables struct {
	DbName     string   `json:"db_name"`
	Tables     []string `json:"tables"`
	TableCount int      `json:"table_count"`
}

// SchemaTablesResult 表结构文件解析结果：库 -> 表清单及数量
type SchemaTablesResult struct {
	DbTables        []SchemaDbTables `json:"db_tables"`
	DbCount         int              `json:"db_count"`
	TotalTableCount int              `json:"total_table_count"`
}

// ParseSchemaDbTables 解析表结构 SQL 文件（mysqldump 产物），按库聚合 CREATE TABLE 语句。
// USE(change_db) 语句切换当前库上下文，未限定库名的 CREATE TABLE 归属当前库；
// 任一语句解析失败(ErrorCode != 0)即整体报错，顺带充当语法预检。
func (tf *TmysqlParseFile) ParseSchemaDbTables(version string) (*SchemaTablesResult, error) {
	byFile, err := tf.DoParseSQLTablesByFile(version)
	if err != nil {
		return nil, err
	}
	var dbOrder []string
	dbTables := make(map[string][]string)
	for _, fileName := range tf.uniqueFileNames() {
		currentDb := ""
		for _, q := range byFile[fileName] {
			if q.ErrorCode != 0 {
				return nil, fmt.Errorf("file %s query_id %d parse failed: %s", fileName, q.QueryID, q.ErrorMsg)
			}
			switch q.Command {
			case SQLTypeUseDb:
				if lo.IsNotEmpty(q.DbName) {
					currentDb = q.DbName
				}
			case SQLTypeCreateTable:
				db := resolveDbName(q.DbName, currentDb)
				if lo.IsEmpty(db) || lo.IsEmpty(q.TableName) {
					continue
				}
				if _, ok := dbTables[db]; !ok {
					dbOrder = append(dbOrder, db)
				}
				dbTables[db] = append(dbTables[db], q.TableName)
			}
		}
	}
	result := &SchemaTablesResult{DbTables: make([]SchemaDbTables, 0, len(dbOrder)), DbCount: len(dbOrder)}
	// 同一 db.table 在多文件间重复出现时去重，数量按去重后统计
	for _, db := range dbOrder {
		tables := lo.Uniq(dbTables[db])
		result.TotalTableCount += len(tables)
		result.DbTables = append(result.DbTables, SchemaDbTables{DbName: db, Tables: tables, TableCount: len(tables)})
	}
	return result, nil
}
