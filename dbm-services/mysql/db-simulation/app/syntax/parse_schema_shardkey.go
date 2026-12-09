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

// SchemaTableShardKey 单张表的分片键与行号信息
type SchemaTableShardKey struct {
	TableName string  `json:"table_name"`
	ShardKey  *string `json:"shard_key"`
	Line      int64   `json:"line"`
}

// SchemaDbTableShardKeys 单个库及其包含的表分片键清单
type SchemaDbTableShardKeys struct {
	DbName     string                `json:"db_name"`
	TableCount int                   `json:"table_count"`
	Tables     []SchemaTableShardKey `json:"tables"`
}

// SchemaShardKeyResult 表结构文件分片键解析结果
type SchemaShardKeyResult struct {
	DbTables        []SchemaDbTableShardKeys `json:"db_tables"`
	DbCount         int                      `json:"db_count"`
	TotalTableCount int                      `json:"total_table_count"`
}

// ParseSchemaShardKeys 解析单个表结构 SQL 文件，按库聚合 CREATE TABLE 的表名、shard_key 及起始行号。
// 严格模式：任一语句解析失败(ErrorCode != 0)即整体报错；重名表不去重，按文件中出现顺序保留。
func (tf *TmysqlParseFile) ParseSchemaShardKeys(version string) (*SchemaShardKeyResult, error) {
	byFile, err := tf.DoParseSQLTablesByFile(version)
	if err != nil {
		return nil, err
	}
	files := tf.uniqueFileNames()
	if len(files) == 0 {
		return &SchemaShardKeyResult{DbTables: make([]SchemaDbTableShardKeys, 0)}, nil
	}
	fileName := files[0]
	return aggregateSchemaShardKeys(fileName, byFile[fileName])
}

func aggregateSchemaShardKeys(fileName string, queries []ParseIncludeTableBase) (*SchemaShardKeyResult, error) {
	var dbOrder []string
	dbTables := make(map[string][]SchemaTableShardKey)
	currentDb := ""

	for _, q := range queries {
		if q.ErrorCode != 0 {
			errLine := q.ErrorLine
			if errLine == 0 {
				errLine = q.Line
			}
			return nil, fmt.Errorf("file %s line %d query_id %d parse failed: %s",
				fileName, errLine, q.QueryID, q.ErrorMsg)
		}
		switch q.Command {
		case SQLTypeUseDb:
			if lo.IsNotEmpty(q.DbName) {
				currentDb = q.DbName
			}
		case SQLTypeCreateTable:
			if lo.IsEmpty(q.TableName) {
				continue
			}
			db := resolveDbName(q.DbName, currentDb)
			if _, ok := dbTables[db]; !ok {
				dbOrder = append(dbOrder, db)
			}
			dbTables[db] = append(dbTables[db], SchemaTableShardKey{
				TableName: q.TableName,
				ShardKey:  q.ShardKey,
				Line:      q.Line,
			})
		}
	}

	result := &SchemaShardKeyResult{
		DbTables: make([]SchemaDbTableShardKeys, 0, len(dbOrder)),
		DbCount:  len(dbOrder),
	}
	for _, db := range dbOrder {
		tables := dbTables[db]
		result.TotalTableCount += len(tables)
		result.DbTables = append(result.DbTables, SchemaDbTableShardKeys{
			DbName:     db,
			TableCount: len(tables),
			Tables:     tables,
		})
	}
	return result, nil
}
