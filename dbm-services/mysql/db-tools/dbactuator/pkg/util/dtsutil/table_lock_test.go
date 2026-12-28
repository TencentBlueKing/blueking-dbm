/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package dtsutil

import (
	"database/sql/driver"
	"encoding/json"
	"strings"
	"testing"

	"github.com/DATA-DOG/go-sqlmock"
	"github.com/stretchr/testify/require"
)

func schemataArgs(likePat, extraMeta string) []driver.Value {
	excluded := excludedSchemasForScope(extraMeta)
	args := make([]driver.Value, 0, 1+len(excluded))
	args = append(args, likePat)
	for _, name := range excluded {
		args = append(args, name)
	}
	return args
}

func TestBuildFlushTablesReadLockSQL(t *testing.T) {
	sql, err := BuildFlushTablesReadLockSQL([]LockedTable{
		{Schema: "app", Table: "t1"},
		{Schema: "app", Table: "t2"},
	})
	require.NoError(t, err)
	require.Equal(t, "FLUSH TABLES `app`.`t1`,`app`.`t2` WITH READ LOCK", sql)
	require.False(t, strings.Contains(sql, "FLUSH TABLES WITH READ LOCK"))
}

func TestBuildFlushTablesReadLockSQLRejectEmpty(t *testing.T) {
	_, err := BuildFlushTablesReadLockSQL(nil)
	require.Error(t, err)
}

func TestValidateFlushSQLBudget(t *testing.T) {
	sql := "FLUSH TABLES `app`.`t1` WITH READ LOCK"
	require.NoError(t, ValidateFlushSQLBudget(sql, 4*1024*1024))

	huge := "FLUSH TABLES " + strings.Repeat("`db`.`t`,", 2000) + "`db`.`x` WITH READ LOCK"
	err := ValidateFlushSQLBudget(huge, PacketMarginBytes+10)
	require.Error(t, err)
}

func TestTableItemUnmarshal(t *testing.T) {
	var items []TableItem
	require.NoError(t, json.Unmarshal([]byte(`[{"db":"app","table":"t1"},"app.t2",{"schema":"s","table":"t3"}]`), &items))
	require.Equal(t, "app", items[0].Schema)
	require.Equal(t, "t1", items[0].Table)
	require.Equal(t, "app", items[1].Schema)
	require.Equal(t, "t2", items[1].Table)
	require.Equal(t, "s", items[2].Schema)
}

func TestSyncScopeIsEmpty(t *testing.T) {
	require.True(t, (*SyncScope)(nil).IsEmpty())
	require.True(t, (&SyncScope{}).IsEmpty())
	require.False(t, (&SyncScope{DoDBs: []string{"app"}, DoTables: []TableItem{{Schema: "*", Table: "*"}}}).IsEmpty())
	require.False(t, (&SyncScope{TableRoutes: []TableRoute{{SourceDB: "app", SourceTable: "t1"}}}).IsEmpty())
}

func TestSyncScopeFourColumnUnmarshal(t *testing.T) {
	var scope SyncScope
	raw := `{"do_dbs":["db*"],"ignore_dbs":["db3"],"do_tables":[{"schema":"*","table":"tb*"}],"ignore_tables":["tb1*"]}`
	require.NoError(t, json.Unmarshal([]byte(raw), &scope))
	require.Equal(t, []string{"db*"}, scope.DoDBs)
	require.Equal(t, []TableItem{{Schema: "*", Table: "tb*"}}, scope.DoTables)
	require.Equal(t, []TableItem{{Schema: "*", Table: "tb1*"}}, scope.IgnoreTables)
}

func TestTableRouteUnmarshalAndAccessors(t *testing.T) {
	var scope SyncScope
	raw := `{
		"table_routes": [
			{"source_db": "db_x", "source_table": "t1", "target_db": "db_y"},
			{"source_db_pattern": "shard_*", "source_table_pattern": "t_*", "source_name": "src1"}
		]
	}`
	require.NoError(t, json.Unmarshal([]byte(raw), &scope))
	require.Len(t, scope.TableRoutes, 2)
	require.Equal(t, "db_x", scope.TableRoutes[0].SourceSchema())
	require.Equal(t, "t1", scope.TableRoutes[0].SourceTableName())
	require.Equal(t, "db_y", scope.TableRoutes[0].TargetDB)
	require.Equal(t, "shard_*", scope.TableRoutes[1].SourceSchema())
	require.Equal(t, "t_*", scope.TableRoutes[1].SourceTableName())
	require.Equal(t, "src1", scope.TableRoutes[1].SourceName)
}

func TestGlobToSQLLike(t *testing.T) {
	// * → %；字面 _/% 转义，避免被 LIKE 当成元字符
	require.Equal(t, "shard\\_%", globToSQLLike("shard_*"))
	require.Equal(t, "a\\_b%", globToSQLLike("a_b*"))
	require.Equal(t, "shard\\_\\%", globToSQLLike("shard_%"))
}

func TestExpandSyncScopeTableRoutesExact(t *testing.T) {
	db, mock, err := sqlmock.New()
	require.NoError(t, err)
	defer db.Close()

	scope := &SyncScope{
		TableRoutes: []TableRoute{{SourceDB: "app", SourceTable: "t1"}},
	}
	tables, err := ExpandSyncScope(db, scope)
	require.NoError(t, err)
	require.Equal(t, []LockedTable{{Schema: "app", Table: "t1"}}, tables)
	require.NoError(t, mock.ExpectationsWereMet())
}

func TestExpandSyncScopeTableRoutesOnlyStarTable(t *testing.T) {
	db, mock, err := sqlmock.New()
	require.NoError(t, err)
	defer db.Close()

	mock.ExpectQuery(`FROM information_schema\.TABLES`).
		WithArgs("app").
		WillReturnRows(sqlmock.NewRows([]string{"TABLE_SCHEMA", "TABLE_NAME"}).
			AddRow("app", "t1").
			AddRow("app", "t2"))

	scope := &SyncScope{
		TableRoutes: []TableRoute{{SourceDB: "app", SourceTable: "*"}},
	}
	tables, err := ExpandSyncScope(db, scope)
	require.NoError(t, err)
	require.Equal(t, []LockedTable{
		{Schema: "app", Table: "t1"},
		{Schema: "app", Table: "t2"},
	}, tables)
	require.NoError(t, mock.ExpectationsWereMet())
}

func TestExpandSyncScopeTableRoutesRejectRegex(t *testing.T) {
	db, mock, err := sqlmock.New()
	require.NoError(t, err)
	defer db.Close()

	_, err = ExpandSyncScope(db, &SyncScope{
		TableRoutes: []TableRoute{{SourceDBPattern: "~^shard_", SourceTable: "*"}},
	})
	require.Error(t, err)
	require.Contains(t, err.Error(), "正则")
	require.NoError(t, mock.ExpectationsWereMet())
}

func TestExpandSyncScopeTableRoutesRejectEmptyExpand(t *testing.T) {
	// 旧 bug：IsEmpty 因 table_routes 非空通过，但 Expand 忽略 routes → 空清单。
	// 现应能展开 exact route，不再因「忽略 routes」失败。
	db, _, err := sqlmock.New()
	require.NoError(t, err)
	defer db.Close()
	tables, err := ExpandSyncScope(db, &SyncScope{
		TableRoutes: []TableRoute{{SourceDB: "only_via_route", SourceTable: "t"}},
	})
	require.NoError(t, err)
	require.Len(t, tables, 1)
}

func TestExpandSyncScopeFourColumnDbTableFilter(t *testing.T) {
	db, mock, err := sqlmock.New()
	require.NoError(t, err)
	defer db.Close()

	mock.ExpectQuery(`FROM information_schema\.SCHEMATA`).
		WithArgs(schemataArgs("db%", "")...).
		WillReturnRows(sqlmock.NewRows([]string{"SCHEMA_NAME"}).
			AddRow("db1").AddRow("db2").AddRow("db3"))
	mock.ExpectQuery(`FROM information_schema\.TABLES`).
		WithArgs("db1", "tb%").
		WillReturnRows(sqlmock.NewRows([]string{"TABLE_SCHEMA", "TABLE_NAME"}).
			AddRow("db1", "tb2").AddRow("db1", "tb10"))
	mock.ExpectQuery(`FROM information_schema\.TABLES`).
		WithArgs("db2", "tb%").
		WillReturnRows(sqlmock.NewRows([]string{"TABLE_SCHEMA", "TABLE_NAME"}).
			AddRow("db2", "tb2").AddRow("db2", "tb10"))

	scope := &SyncScope{
		DoDBs:        []string{"db*"},
		IgnoreDBs:    []string{"db3"},
		DoTables:     []TableItem{{Schema: "*", Table: "tb*"}},
		IgnoreTables: []TableItem{{Schema: "*", Table: "tb1*"}},
	}
	tables, err := ExpandSyncScope(db, scope)
	require.NoError(t, err)
	require.Equal(t, []LockedTable{
		{Schema: "db1", Table: "tb2"},
		{Schema: "db2", Table: "tb2"},
	}, tables)
	require.NoError(t, mock.ExpectationsWereMet())
}

func TestExpandSyncScopeFourColumnBackupPercent(t *testing.T) {
	db, mock, err := sqlmock.New()
	require.NoError(t, err)
	defer db.Close()

	mock.ExpectQuery(`FROM information_schema\.SCHEMATA`).
		WithArgs(schemataArgs("db%", "")...).
		WillReturnRows(sqlmock.NewRows([]string{"SCHEMA_NAME"}).AddRow("db1"))
	mock.ExpectQuery(`FROM information_schema\.TABLES`).
		WithArgs("db1", "tb%").
		WillReturnRows(sqlmock.NewRows([]string{"TABLE_SCHEMA", "TABLE_NAME"}).AddRow("db1", "tb2"))

	tables, err := ExpandSyncScope(db, &SyncScope{
		DoDBs:    []string{"db%"},
		DoTables: []TableItem{{Schema: "*", Table: "tb%"}},
	})
	require.NoError(t, err)
	require.Equal(t, []LockedTable{{Schema: "db1", Table: "tb2"}}, tables)
	require.NoError(t, mock.ExpectationsWereMet())
}

func TestExpandSyncScopeFourColumnRejectRegex(t *testing.T) {
	db, mock, err := sqlmock.New()
	require.NoError(t, err)
	defer db.Close()

	_, err = ExpandSyncScope(db, &SyncScope{
		DoDBs:    []string{"~^pre.*mid$"},
		DoTables: []TableItem{{Schema: "*", Table: "*"}},
	})
	require.Error(t, err)
	require.Contains(t, err.Error(), "正则")
	require.NoError(t, mock.ExpectationsWereMet())
}

func TestExpandSyncScopeFourColumnFiltersSystemDBs(t *testing.T) {
	db, mock, err := sqlmock.New()
	require.NoError(t, err)
	defer db.Close()

	mock.ExpectQuery(`FROM information_schema\.SCHEMATA`).
		WithArgs(schemataArgs("%", "")...).
		WillReturnRows(sqlmock.NewRows([]string{"SCHEMA_NAME"}).
			AddRow("app").AddRow("db_infobase").AddRow("test"))
	mock.ExpectQuery(`FROM information_schema\.TABLES`).
		WithArgs("app").
		WillReturnRows(sqlmock.NewRows([]string{"TABLE_SCHEMA", "TABLE_NAME"}).AddRow("app", "t1"))

	tables, err := ExpandSyncScope(db, &SyncScope{
		DoDBs:    []string{"*"},
		DoTables: []TableItem{{Schema: "*", Table: "*"}},
	})
	require.NoError(t, err)
	require.Equal(t, []LockedTable{{Schema: "app", Table: "t1"}}, tables)
	require.NoError(t, mock.ExpectationsWereMet())
}

func TestExpandSyncScopeFourColumnKeepsExactTest(t *testing.T) {
	db, mock, err := sqlmock.New()
	require.NoError(t, err)
	defer db.Close()

	mock.ExpectQuery(`FROM information_schema\.TABLES`).
		WithArgs("test").
		WillReturnRows(sqlmock.NewRows([]string{"TABLE_SCHEMA", "TABLE_NAME"}).AddRow("test", "t1"))

	tables, err := ExpandSyncScope(db, &SyncScope{
		DoDBs:    []string{"test"},
		DoTables: []TableItem{{Schema: "*", Table: "*"}},
	})
	require.NoError(t, err)
	require.Equal(t, []LockedTable{{Schema: "test", Table: "t1"}}, tables)
	require.NoError(t, mock.ExpectationsWereMet())
}

func TestExpandSyncScopeFiltersDtsMetaSchemasCaseInsensitive(t *testing.T) {
	db, mock, err := sqlmock.New()
	require.NoError(t, err)
	defer db.Close()

	// 验证 SQL 使用参数化 LOWER(SCHEMA_NAME) NOT IN (?,...) 且包含 call 等关键字的自定义元库名也能正常传参
	mock.ExpectQuery(`LOWER\(SCHEMA_NAME\) NOT IN \(\?(?:,\?)+\)`).
		WithArgs(schemataArgs("%", "dts_callback_meta")...).
		WillReturnRows(sqlmock.NewRows([]string{"SCHEMA_NAME"}).
			AddRow("app").
			AddRow("infodba_dts").
			AddRow("INFODBA_DTS").
			AddRow("DTS_CALLBACK_META").
			AddRow("MYSQL").
			AddRow("TEST"))
	mock.ExpectQuery(`FROM information_schema\.TABLES`).
		WithArgs("app").
		WillReturnRows(sqlmock.NewRows([]string{"TABLE_SCHEMA", "TABLE_NAME"}).AddRow("app", "t1"))

	tables, err := ExpandSyncScope(db, &SyncScope{
		DoDBs:      []string{"*"},
		DoTables:   []TableItem{{Schema: "*", Table: "*"}},
		MetaSchema: "dts_callback_meta",
	})
	require.NoError(t, err)
	require.Equal(t, []LockedTable{{Schema: "app", Table: "t1"}}, tables)
	require.NoError(t, mock.ExpectationsWereMet())
}

func TestExpandSyncScopeRejectsOnlyForbiddenDtsMetaSchema(t *testing.T) {
	db, mock, err := sqlmock.New()
	require.NoError(t, err)
	defer db.Close()

	_, err = ExpandSyncScope(db, &SyncScope{
		DoDBs:    []string{"infodba_dts", "INFODBA_DTS"},
		DoTables: []TableItem{{Schema: "*", Table: "*"}},
	})
	require.Error(t, err)
	require.Contains(t, err.Error(), "展开结果为空")
	require.NoError(t, mock.ExpectationsWereMet())
}

func TestExpandSyncScopeTableRoutesSkipsForbiddenSchemas(t *testing.T) {
	db, mock, err := sqlmock.New()
	require.NoError(t, err)
	defer db.Close()

	tables, err := ExpandSyncScope(db, &SyncScope{
		TableRoutes: []TableRoute{
			{SourceDB: "infodba_dts", SourceTable: "conflict_records_v2"},
			{SourceDB: "INFODBA_DTS", SourceTable: "syncer_checkpoint"},
			{SourceDB: "custom_meta", SourceTable: "t1"},
			{SourceDB: "test", SourceTable: "t_keep"},
			{SourceDB: "app", SourceTable: "t1"},
		},
		MetaSchema: "custom_meta",
	})
	require.NoError(t, err)
	require.Equal(t, []LockedTable{
		{Schema: "test", Table: "t_keep"},
		{Schema: "app", Table: "t1"},
	}, tables)
	require.NoError(t, mock.ExpectationsWereMet())
}

func TestExpandSyncScopeFourColumnKeepsExactTestCaseInsensitive(t *testing.T) {
	db, mock, err := sqlmock.New()
	require.NoError(t, err)
	defer db.Close()

	mock.ExpectQuery(`FROM information_schema\.TABLES`).
		WithArgs("TEST").
		WillReturnRows(sqlmock.NewRows([]string{"TABLE_SCHEMA", "TABLE_NAME"}).AddRow("TEST", "t1"))

	tables, err := ExpandSyncScope(db, &SyncScope{
		DoDBs:    []string{"TEST"},
		DoTables: []TableItem{{Schema: "*", Table: "*"}},
	})
	require.NoError(t, err)
	require.Equal(t, []LockedTable{{Schema: "TEST", Table: "t1"}}, tables)
	require.NoError(t, mock.ExpectationsWereMet())
}
