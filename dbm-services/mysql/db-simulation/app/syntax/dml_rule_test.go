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

	"dbm-services/mysql/db-simulation/app"
)

func int64Ptr(v int64) *int64 { return &v }

func TestCollectAllBaseTableRefs(t *testing.T) {
	allRefs := []TableReference{
		{DbName: "Db1", TableName: "T1", Role: "base"},
		{DbName: "db1", TableName: "t1", Role: "base"},
		{DbName: "", TableName: "", Role: "derived"},
		{DbName: "", TableName: "dual", Role: "base"},
		{DbName: "", TableName: "t2", Role: "base"},
	}
	tables := []TableReference{
		{DbName: "", TableName: ""},
		{DbName: "db2", TableName: "t3"},
	}
	subqueries := []SubqueryInfo{
		{
			Source: "where",
			Select: &SelectClause{
				TableReferences: []TableReference{
					{DbName: "db3", TableName: "t4", Role: "base"},
					{DbName: "", TableName: "tmp", Role: "derived"},
				},
			},
		},
	}

	got := collectAllBaseTableRefs(allRefs, nil, tables, subqueries, "curdb")
	expected := []TableReference{
		{DbName: "Db1", TableName: "T1"},
		{DbName: "curdb", TableName: "t2"},
		{DbName: "db2", TableName: "t3"},
		{DbName: "db3", TableName: "t4"},
	}
	assert.Equal(t, expected, got)

	raw, err := json.Marshal(got)
	require.NoError(t, err)
	assert.NotContains(t, string(raw), `"role"`)
}

func TestCollectAllBaseTableRefsKeepEmptyDb(t *testing.T) {
	got := collectAllBaseTableRefs(nil, []TableReference{{TableName: "t1", Role: "base"}}, nil, nil, "")
	assert.Equal(t, []TableReference{{DbName: "", TableName: "t1"}}, got)
}

func TestFindSysDbRefs(t *testing.T) {
	res := ParseLineQueryBase{Command: SQLTypeSelect, Line: 1}
	line := []byte(`{
		"command": "select",
		"all_table_references": [
			{"db_name": "biz_db", "table_name": "t1", "role": "base"},
			{"db_name": "MySQL", "table_name": "user", "role": "base"},
			{"db_name": "mysql", "table_name": "db", "role": "base"},
			{"db_name": "information_schema", "table_name": "tables", "role": "base"}
		]
	}`)
	assert.Equal(t, []string{"MySQL", "information_schema"}, FindSysDbRefs(res, line))

	// 多表 DML JOIN 系统库
	multiLine := []byte(`{
		"command": "update_multi",
		"tables": [
			{"db_name": "", "table_name": ""},
			{"db_name": "biz_db", "table_name": "t1"},
			{"db_name": "mysql", "table_name": "user"}
		]
	}`)
	assert.Equal(t, []string{"mysql"}, FindSysDbRefs(ParseLineQueryBase{Command: SQLTypeUpdateMulti}, multiLine))

	// 普通业务库不误报
	normalLine := []byte(`{
		"command": "insert_select",
		"subqueries": [{"source": "select", "select": {"table_references": [{"db_name": "biz_db", "table_name": "t2", "role": "base"}]}}]
	}`)
	assert.Empty(t, FindSysDbRefs(ParseLineQueryBase{Command: SQLTypeInsertSelect, HasSubQuery: true}, normalLine))
}

func TestDMLOuterAndSubqueryNoWhere(t *testing.T) {
	// 多表 UPDATE 外层无 WHERE，ObjName 应拼接有效基表并过滤空占位
	updMulti := UpdateResult{
		ParseBase: ParseBase{Command: SQLTypeUpdateMulti},
		Tables: []TableReference{
			{DbName: "", TableName: ""},
			{DbName: "db1", TableName: "t1"},
			{DbName: "db2", TableName: "t2"},
		},
		HasWhere: false,
	}
	res := updMulti.Checker("")
	assert.Empty(t, res.BanWarns)
	require.Len(t, res.RiskWarns, 1)
	assert.Contains(t, res.RiskWarns[0], "表名:db1.t1,db2.t2")

	// 3 层嵌套子查询 + 多分支合并为 1 条告警（保序去重）
	del := DeleteResult{
		ParseBase:   ParseBase{Command: SQLTypeDelete},
		TableName:   "t1",
		HasWhere:    true,
		HasSubQuery: true,
		Subqueries: []SubqueryInfo{
			{
				Source: "where",
				Select: &SelectClause{
					HasLimit: true, // 外层有 limit，但不应放行无条件 query_block
					QueryBlocks: []SelectQueryBlock{
						{
							HasWhere:        false,
							TableReferences: []TableReference{{DbName: "", TableName: "t2", Role: "base"}},
						},
						{
							HasWhere:        true,
							TableReferences: []TableReference{{DbName: "", TableName: "t_safe", Role: "base"}},
						},
						{
							HasWhere:        false,
							TableReferences: []TableReference{{DbName: "db2", TableName: "t3", Role: "base"}},
						},
					},
					Subqueries: []SubqueryInfo{
						{
							Source: "from",
							Select: &SelectClause{
								TableReferences: []TableReference{{DbName: "", TableName: "tmp", Role: "derived"}},
								Subqueries: []SubqueryInfo{
									{
										Source: "derived",
										Select: &SelectClause{
											HasWhere: false,
											TableReferences: []TableReference{
												{DbName: "", TableName: "t2", Role: "base"}, // 与上层重复，去重
												{DbName: "", TableName: "t4", Role: "base"},
											},
										},
									},
								},
							},
						},
					},
				},
			},
		},
	}
	res = del.Checker("")
	require.Len(t, res.RiskWarns, 1)
	assert.Contains(t, res.RiskWarns[0], "子查询涉及表:[t2,db2.t3,t4]")

	// 无表 SELECT 1 / FROM dual 不告警
	insDual := InsertResult{
		ParseBase:   ParseBase{Command: SQLTypeInsertSelect},
		TableName:   "t1",
		HasSubQuery: true,
		Subqueries: []SubqueryInfo{
			{
				Source: "select",
				Select: &SelectClause{
					HasWhere:        false,
					TableReferences: []TableReference{{DbName: "", TableName: "dual", Role: "base"}},
				},
			},
		},
	}
	assert.True(t, insDual.Checker("").IsPass())

	// 内外层双命中
	updBoth := UpdateResult{
		ParseBase:   ParseBase{Command: SQLTypeUpdate},
		TableName:   "t1",
		HasWhere:    false,
		HasSubQuery: true,
		Subqueries: []SubqueryInfo{
			{
				Source: "where",
				Select: &SelectClause{
					HasWhere:        false,
					TableReferences: []TableReference{{TableName: "t2", Role: "base"}},
				},
			},
		},
	}
	res = updBoth.Checker("")
	assert.Len(t, res.RiskWarns, 2)

	// Spider 通道一致拦截
	spiderRes := updBoth.SpiderChecker("")
	assert.Len(t, spiderRes.RiskWarns, 2)

	// 子查询带正数 Limit 视为有条件
	insLimit := InsertResult{
		ParseBase:   ParseBase{Command: SQLTypeReplaceSelect},
		TableName:   "t1",
		HasSubQuery: true,
		Subqueries: []SubqueryInfo{
			{
				Source: "select",
				Select: &SelectClause{
					QueryBlocks: []SelectQueryBlock{
						{
							HasWhere:        false,
							Limit:           int64Ptr(10),
							TableReferences: []TableReference{{TableName: "t2", Role: "base"}},
						},
					},
				},
			},
		},
	}
	assert.True(t, insLimit.Checker("").IsPass())
}

func TestDMLInsertSelectStar(t *testing.T) {
	// 顶层 SELECT * -> 告警
	insStar := InsertResult{
		ParseBase:   ParseBase{Command: SQLTypeInsertSelect},
		TableName:   "t1",
		HasSubQuery: true,
		Subqueries: []SubqueryInfo{
			{
				Source: "select",
				Select: &SelectClause{
					HasSelectStar: true,
					QueryBlocks: []SelectQueryBlock{
						{HasWhere: true, HasSelectStar: true},
					},
				},
			},
		},
	}
	assert.Len(t, insStar.Checker("").RiskWarns, 1)

	// EXISTS (SELECT *) 或派生表内 SELECT *：外层 HasSelectStar=true 但 QueryBlocks[0].HasSelectStar=false -> 不误报
	insExists := InsertResult{
		ParseBase:   ParseBase{Command: SQLTypeInsertSelect},
		TableName:   "t1",
		HasSubQuery: true,
		Subqueries: []SubqueryInfo{
			{
				Source: "select",
				Select: &SelectClause{
					HasSelectStar: true,
					QueryBlocks: []SelectQueryBlock{
						{HasWhere: true, HasSelectStar: false},
					},
				},
			},
		},
	}
	assert.True(t, insExists.Checker("").IsPass())

	// 空 QueryBlocks 回退 Select.HasSelectStar
	insFallback := InsertResult{
		ParseBase:   ParseBase{Command: SQLTypeReplaceSelect},
		TableName:   "t1",
		HasSubQuery: true,
		Subqueries: []SubqueryInfo{
			{
				Source: "select",
				Select: &SelectClause{HasWhere: true, HasSelectStar: true},
			},
		},
	}
	assert.Len(t, insFallback.Checker("").RiskWarns, 1)

	// 非 select source 不触发
	insValues := InsertResult{
		ParseBase:   ParseBase{Command: SQLTypeInsert},
		TableName:   "t1",
		HasSubQuery: true,
		Subqueries: []SubqueryInfo{
			{
				Source: "values",
				Select: &SelectClause{HasWhere: true, HasSelectStar: true},
			},
		},
	}
	assert.True(t, insValues.Checker("").IsPass())
}

func TestSelectIntoOutfileDangerousFunctionsAndLockOption(t *testing.T) {
	// INTO OUTFILE / DUMPFILE -> Ban
	for _, target := range []string{"outfile", "dumpfile"} {
		sel := SelectResult{
			ParseBase:    ParseBase{Command: SQLTypeSelect},
			SelectClause: SelectClause{IntoTarget: target},
		}
		res := sel.Checker("")
		require.Len(t, res.BanWarns, 1, target)
	}
	// INTO @var / none / "" -> 不误报
	for _, target := range []string{"variable", "none", ""} {
		sel := SelectResult{
			ParseBase:    ParseBase{Command: SQLTypeSelect},
			SelectClause: SelectClause{IntoTarget: target},
		}
		assert.True(t, sel.Checker("").IsPass(), target)
	}

	// 危险函数去重保序，不误报 get_lock
	selFunc := SelectResult{
		ParseBase: ParseBase{Command: SQLTypeSelect},
		SelectClause: SelectClause{
			DangerousFunctions: []string{"SLEEP", "get_lock", "load_file"},
			Subqueries: []SubqueryInfo{
				{
					Source: "where",
					Select: &SelectClause{
						DangerousFunctions: []string{"sleep", "benchmark"},
					},
				},
			},
		},
	}
	res := selFunc.Checker("")
	require.Len(t, res.BanWarns, 3)
	assert.Contains(t, res.BanWarns[0], "sleep")
	assert.Contains(t, res.BanWarns[1], "load_file")
	assert.Contains(t, res.BanWarns[2], "benchmark")

	// 加锁读去重保序，不误报 none
	selLock := SelectResult{
		ParseBase: ParseBase{Command: SQLTypeSelect},
		SelectClause: SelectClause{
			LockOption: "for_update",
			Subqueries: []SubqueryInfo{
				{
					Source: "where",
					Select: &SelectClause{LockOption: "for_update"},
				},
				{
					Source: "where",
					Select: &SelectClause{LockOption: "lock_in_share_mode"},
				},
				{
					Source: "where",
					Select: &SelectClause{LockOption: "none"},
				},
			},
		},
	}
	res = selLock.Checker("")
	require.Len(t, res.RiskWarns, 2)
	assert.Contains(t, res.RiskWarns[0], "for_update")
	assert.Contains(t, res.RiskWarns[1], "lock_in_share_mode")
}

func TestDMLRuleNilAndDepthGuards(t *testing.T) {
	// 全 nil 规则下不 panic
	r := &CheckerResult{}
	checkDMLOuterWhere(r, nil, false, 0)
	checkDMLSubquery(r, nil, []SubqueryInfo{{Select: &SelectClause{}}})
	checkDMLInsertSelectStar(r, nil, []SubqueryInfo{{Source: "select", Select: &SelectClause{HasSelectStar: true}}})
	checkSelectIntoOutfile(r, nil, "outfile")
	checkDangerousFunctions(r, nil, []string{"sleep"}, nil)
	checkSelectLockOption(r, nil, "for_update", nil)
	assert.True(t, r.IsPass())

	// traverseRule 过滤 nil
	rules := traverseRule(DmlRule{DmlNotHasWhere: R.DmlRule.DmlNotHasWhere})
	assert.Len(t, rules, 1)

	// 深度超过 maxSubqueryDepth 不栈溢出
	deep := &SelectClause{
		HasWhere:        false,
		TableReferences: []TableReference{{TableName: "leaf", Role: "base"}},
	}
	for i := 0; i < maxSubqueryDepth+5; i++ {
		deep = &SelectClause{
			HasWhere:   true,
			Subqueries: []SubqueryInfo{{Source: "where", Select: deep}},
		}
	}
	assert.NotPanics(t, func() {
		res := &CheckerResult{}
		checkDMLSubquery(res, R.DmlRule.DmlSubqueryNotHasWhere, deep.Subqueries)
		assert.Empty(t, res.RiskWarns)
	})
}

func TestAnalyzeOneCrossSysDbBan(t *testing.T) {
	tmpDir := t.TempDir()
	sqlFile := "cross_sys.sql"
	outFile := filepath.Join(tmpDir, sqlFile+".json")
	content := `{"query_id":1,"command":"select","query_string":"SELECT * FROM mysql.user","all_table_references":[{"db_name":"mysql","table_name":"user","role":"base"}],"line":1}` + "\n" +
		`{"query_id":2,"command":"update_multi","query_string":"UPDATE biz.t1 JOIN information_schema.tables ON 1=1 SET t1.a=1","tables":[{"db_name":"","table_name":""},{"db_name":"biz","table_name":"t1"},{"db_name":"information_schema","table_name":"tables"}],"line":2}` + "\n"
	require.NoError(t, os.WriteFile(outFile, []byte(content), 0o600))

	p := &TmysqlParse{
		tmpWorkdir: tmpDir,
		result:     make(map[string]*CheckInfo),
	}
	require.NoError(t, p.AnalyzeOne(sqlFile, "", app.MySQL))
	info := p.result[sqlFile]
	require.NotNil(t, info)
	require.Len(t, info.BanWarnings, 2)
	assert.Contains(t, info.BanWarnings[0].WarnInfo, "mysql")
	assert.Contains(t, info.BanWarnings[1].WarnInfo, "information_schema")
}
