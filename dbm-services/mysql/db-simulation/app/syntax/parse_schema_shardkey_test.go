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
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func strPtr(s string) *string { return &s }

func TestAggregateSchemaShardKeys(t *testing.T) {
	t.Run("normal with use db, explicit db, nil shard_key, duplicate table", func(t *testing.T) {
		queries := []ParseIncludeTableBase{
			// 无 USE 且无库名前缀 -> 归入 ""
			{QueryID: 1, Command: SQLTypeCreateTable, TableName: "orphan_tbl", ShardKey: strPtr("id"), Line: 2},
			{QueryID: 2, Command: SQLTypeUseDb, DbName: "dbm20261020", Line: 5},
			{QueryID: 3, Command: SQLTypeCreateTable, DbName: "dbm20261020", TableName: "categories", ShardKey: strPtr("id"), Line: 7},
			// 隐式继承 USE 上下文
			{QueryID: 4, Command: SQLTypeCreateTable, TableName: "no_idx_tbl", ShardKey: nil, Line: 15},
			// 跨库显式指定
			{QueryID: 5, Command: SQLTypeCreateTable, DbName: "other_db", TableName: "products", ShardKey: strPtr("sku"), Line: 21},
			// 重名表保留两条
			{QueryID: 6, Command: SQLTypeCreateTable, DbName: "dbm20261020", TableName: "categories", ShardKey: strPtr("uid"), Line: 30},
			// 非 CREATE TABLE 忽略
			{QueryID: 7, Command: SQLTypeAlterTable, DbName: "dbm20261020", TableName: "categories", Line: 40},
		}

		res, err := aggregateSchemaShardKeys("schema.sql", queries)
		require.NoError(t, err)
		assert.Equal(t, 3, res.DbCount)
		assert.Equal(t, 5, res.TotalTableCount)
		require.Len(t, res.DbTables, 3)

		assert.Equal(t, "", res.DbTables[0].DbName)
		assert.Equal(t, 1, res.DbTables[0].TableCount)
		assert.Equal(t, SchemaTableShardKey{TableName: "orphan_tbl", ShardKey: strPtr("id"), Line: 2}, res.DbTables[0].Tables[0])

		assert.Equal(t, "dbm20261020", res.DbTables[1].DbName)
		assert.Equal(t, 3, res.DbTables[1].TableCount)
		assert.Equal(t, []SchemaTableShardKey{
			{TableName: "categories", ShardKey: strPtr("id"), Line: 7},
			{TableName: "no_idx_tbl", ShardKey: nil, Line: 15},
			{TableName: "categories", ShardKey: strPtr("uid"), Line: 30},
		}, res.DbTables[1].Tables)

		assert.Equal(t, "other_db", res.DbTables[2].DbName)
		assert.Equal(t, 1, res.DbTables[2].TableCount)
		assert.Equal(t, SchemaTableShardKey{TableName: "products", ShardKey: strPtr("sku"), Line: 21}, res.DbTables[2].Tables[0])

		// 验证 JSON 序列化时 nil shard_key 输出为 null
		raw, err := json.Marshal(res)
		require.NoError(t, err)
		assert.Contains(t, string(raw), `"table_name":"no_idx_tbl","shard_key":null,"line":15`)
	})

	t.Run("strict mode returns error on syntax failure", func(t *testing.T) {
		queries := []ParseIncludeTableBase{
			{QueryID: 1, Command: SQLTypeCreateTable, DbName: "db1", TableName: "t1", ShardKey: strPtr("id"), Line: 1},
			{QueryID: 2, ErrorCode: 1064, ErrorMsg: "syntax error", ErrorLine: 10},
		}
		res, err := aggregateSchemaShardKeys("bad.sql", queries)
		require.Error(t, err)
		assert.Nil(t, res)
		assert.Contains(t, err.Error(), "line 10")
		assert.Contains(t, err.Error(), "syntax error")
	})

	t.Run("empty file returns empty slice not null", func(t *testing.T) {
		res, err := aggregateSchemaShardKeys("empty.sql", nil)
		require.NoError(t, err)
		assert.Equal(t, 0, res.DbCount)
		assert.Equal(t, 0, res.TotalTableCount)
		assert.NotNil(t, res.DbTables)
		assert.Empty(t, res.DbTables)
	})
}

func TestParseIncludeTableLines_ShardKeyAndLine(t *testing.T) {
	workdir := t.TempDir()
	sqlFile := "schema.sql"
	content := "" +
		`{"query_id":1,"line":4,"command":"change_db","db_name":"dbm20261020"}` + "\n" +
		`{"query_id":2,"line":7,"command":"create_table","db_name":"dbm20261020","table_name":"categories","shard_key":"id"}` + "\n" +
		`{"query_id":3,"line":29,"command":"create_table","db_name":"dbm20261020","table_name":"no_idx_tbl","shard_key":null}` + "\n"
	require.NoError(t, os.WriteFile(filepath.Join(workdir, sqlFile+".json"), []byte(content), 0600))

	tp := &TmysqlParse{BaseWorkdir: workdir, tmpWorkdir: workdir}
	queries, err := tp.parseIncludeTableLines(sqlFile, "")
	require.NoError(t, err)

	res, err := aggregateSchemaShardKeys(sqlFile, queries)
	require.NoError(t, err)
	assert.Equal(t, 1, res.DbCount)
	assert.Equal(t, 2, res.TotalTableCount)
	require.Len(t, res.DbTables[0].Tables, 2)
	assert.Equal(t, int64(7), res.DbTables[0].Tables[0].Line)
	assert.Equal(t, strPtr("id"), res.DbTables[0].Tables[0].ShardKey)
	assert.Equal(t, int64(29), res.DbTables[0].Tables[1].Line)
	assert.Nil(t, res.DbTables[0].Tables[1].ShardKey)
}
