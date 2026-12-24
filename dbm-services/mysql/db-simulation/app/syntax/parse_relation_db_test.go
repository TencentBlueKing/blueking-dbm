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
	"slices"
	"strings"
	"testing"
)

func setupMockParseOutput(t *testing.T, lines []string) (*TmysqlParse, string) {
	t.Helper()
	dir := t.TempDir()
	sqlFile := "test.sql"
	version := "5.7"
	tp := &TmysqlParse{
		BaseWorkdir: dir,
		tmpWorkdir:  dir,
	}
	outPath := tp.getAbsOutputFilePath(sqlFile, version)
	if err := os.MkdirAll(filepath.Dir(outPath), 0700); err != nil {
		t.Fatal(err)
	}
	content := strings.Join(lines, "\n") + "\n"
	if err := os.WriteFile(outPath, []byte(content), 0600); err != nil {
		t.Fatal(err)
	}
	return tp, sqlFile
}

func assertContainsAll(t *testing.T, got []string, want []string) {
	t.Helper()
	for _, w := range want {
		if !slices.Contains(got, w) {
			t.Fatalf("expected %v to contain %q", got, w)
		}
	}
}

func TestAnalyzeRelationDbsSubqueryAndMultiTable(t *testing.T) {
	tests := []struct {
		name        string
		lines       []string
		wantDbs     []string
		wantDumpAll bool
		wantCmds    []string
	}{
		{
			name: "insert_select_cross_db",
			lines: []string{
				`{"query_id":1,"command":"change_db","db_name":"db1"}`,
				`{"query_id":2,"command":"insert_select","db_name":"","table_name":"t1","has_subquery":true,"subqueries":[{"source":"select","select":{"all_table_references":[{"db_name":"db2","table_name":"t2","role":"base"}],"table_references":[{"db_name":"db2","table_name":"t2","role":"base"}]}}]}`,
			},
			wantDbs:     []string{"db1", "db2"},
			wantDumpAll: false,
			wantCmds:    []string{"change_db", "insert_select"},
		},
		{
			name: "replace_select_nested_subquery_filters_derived",
			lines: []string{
				`{"query_id":1,"command":"change_db","db_name":"db1"}`,
				`{"query_id":2,"command":"replace_select","db_name":"","table_name":"t1","has_subquery":true,"subqueries":[{"source":"select","select":{"table_references":[{"db_name":"","table_name":null,"role":"derived"}],"all_table_references":[{"db_name":"db2","table_name":"t2","role":"base"},{"db_name":"","table_name":"","role":"derived"}],"subqueries":[{"source":"from","select":{"all_table_references":[{"db_name":"db3","table_name":"t3","role":"base"}]}}]}}]}`,
			},
			wantDbs:     []string{"db1", "db2", "db3"},
			wantDumpAll: false,
			wantCmds:    []string{"change_db", "replace_select"},
		},
		{
			name: "update_multi_and_delete_multi_with_empty_placeholder",
			lines: []string{
				`{"query_id":1,"command":"update_multi","db_name":"","tables":[{"db_name":"","table_name":""},{"db_name":"db1","table_name":"t1"},{"db_name":"db2","table_name":"t2"}]}`,
				`{"query_id":2,"command":"delete_multi","db_name":"","tables":[{"db_name":"","table_name":""},{"db_name":"db3","table_name":"t3"},{"db_name":"db1","table_name":"t1"}]}`,
			},
			wantDbs:     []string{"db1", "db2", "db3"},
			wantDumpAll: false,
			wantCmds:    []string{"update_multi", "delete_multi"},
		},
		{
			name: "missing_use_with_unqualified_subquery_falls_back_dump_all",
			lines: []string{
				`{"query_id":1,"command":"insert_select","db_name":"db1","table_name":"t1","has_subquery":true,"subqueries":[{"source":"select","select":{"all_table_references":[{"db_name":"","table_name":"t2","role":"base"}]}}]}`,
			},
			wantDumpAll: true,
		},
		{
			name: "missing_use_with_unqualified_multi_dml_falls_back_dump_all",
			lines: []string{
				`{"query_id":1,"command":"update_multi","db_name":"","tables":[{"db_name":"db1","table_name":"t1"},{"db_name":"","table_name":"t2"}]}`,
			},
			wantDumpAll: true,
		},
		{
			name: "old_parser_without_subqueries_falls_back_dump_all",
			lines: []string{
				`{"query_id":1,"command":"change_db","db_name":"db1"}`,
				`{"query_id":2,"command":"insert_select","db_name":"db1","table_name":"t1","has_subquery":true}`,
			},
			wantDumpAll: true,
		},
		{
			name: "create_procedure_keeps_dump_all",
			lines: []string{
				`{"query_id":1,"command":"change_db","db_name":"db1"}`,
				`{"query_id":2,"command":"create_procedure","db_name":"db1"}`,
			},
			wantDumpAll: true,
		},
		{
			name: "create_table_like_keeps_dump_all",
			lines: []string{
				`{"query_id":1,"command":"change_db","db_name":"db1"}`,
				`{"query_id":2,"command":"create_table","db_name":"db1","table_name":"t2","is_create_table_like":true}`,
			},
			wantDumpAll: true,
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			tp, sqlFile := setupMockParseOutput(t, tt.lines)
			_, relDbs, cmds, dumpAll, err := tp.analyzeRelationDbs(sqlFile, "5.7")
			if err != nil {
				t.Fatalf("unexpected err: %v", err)
			}
			if dumpAll != tt.wantDumpAll {
				t.Fatalf("dumpAll=%v, want %v (relDbs=%v, cmds=%v)", dumpAll, tt.wantDumpAll, relDbs, cmds)
			}
			if !tt.wantDumpAll {
				assertContainsAll(t, relDbs, tt.wantDbs)
				if len(relDbs) != len(tt.wantDbs) {
					t.Fatalf("relDbs=%v, want exactly %v", relDbs, tt.wantDbs)
				}
				assertContainsAll(t, cmds, tt.wantCmds)
			}
		})
	}
}

func TestParseSpecialSQLFileKeepsCurrentDbAndMergesRefs(t *testing.T) {
	lines := []string{
		`{"query_id":1,"command":"change_db","db_name":"db1"}`,
		// 跨库语句自带 db_name=db2，不能污染后续无库名前缀语句的 currentDb
		`{"query_id":2,"command":"insert_select","db_name":"db2","table_name":"t2","has_subquery":true,"subqueries":[{"source":"select","select":{"table_references":[{"db_name":"","table_name":null,"role":"derived"}],"all_table_references":[{"db_name":"","table_name":"src1","role":"base"},{"db_name":"db3","table_name":"src3","role":"base"}]}}]}`,
		// 后续无库名前缀语句仍应归属 db1
		`{"query_id":3,"command":"update","db_name":"","table_name":"t1","has_where":true}`,
		// 多表 delete_multi，过滤空占位项
		`{"query_id":4,"command":"delete_multi","db_name":"","tables":[{"db_name":"","table_name":""},{"db_name":"db4","table_name":"t4"}]}`,
		// CREATE TABLE 带外键引用
		`{"query_id":5,"command":"create_table","db_name":"","table_name":"child","create_definitions":{"col_defs":[],"key_defs":[{"key_name":"fk_p","foreign_key":true,"reference_definition":{"ref_db":"","ref_table":"parent"}}]}}`,
	}

	tp, sqlFile := setupMockParseOutput(t, lines)
	m, err := tp.parseSpecialSQLFile(sqlFile, "5.7")
	if err != nil {
		t.Fatalf("unexpected err: %v", err)
	}

	assertContainsAll(t, m["db1"], []string{"src1", "t1", "child", "parent"})
	assertContainsAll(t, m["db2"], []string{"t2"})
	assertContainsAll(t, m["db3"], []string{"src3"})
	assertContainsAll(t, m["db4"], []string{"t4"})
	if slices.Contains(m["db2"], "t1") {
		t.Fatalf("currentDb polluted by db2 statement: %+v", m)
	}
	if _, hasEmpty := m[""]; hasEmpty {
		t.Fatalf("unexpected empty db bucket: %+v", m)
	}
}

func TestUnmarshalIncludeTableLineTableReferences(t *testing.T) {
	// 普通单表语句不含 all_table_references/tables/subqueries，应保持 TableReferences 为 nil 且 JSON 不输出
	plainLine := []byte(`{"query_id":1,"command":"update","db_name":"db1","table_name":"t1"}`)
	plain, err := unmarshalIncludeTableLine(plainLine)
	if err != nil {
		t.Fatalf("unexpected err: %v", err)
	}
	if plain.TableReferences != nil {
		t.Fatalf("plain line should keep nil TableReferences, got %+v", plain.TableReferences)
	}
	rawPlain, err := json.Marshal(plain)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(rawPlain), "table_references") {
		t.Fatalf("plain JSON should omit table_references, got %s", string(rawPlain))
	}

	// 含子查询的语句应提取有效基表且不泄漏 role 字段
	subLine := []byte(`{"query_id":2,"command":"insert_select","db_name":"db1","table_name":"t1","subqueries":[{"source":"select","select":{"all_table_references":[{"db_name":"db2","table_name":"t2","role":"base"},{"db_name":"","table_name":null,"role":"derived"}]}}]}`)
	sub, err := unmarshalIncludeTableLine(subLine)
	if err != nil {
		t.Fatalf("unexpected err: %v", err)
	}
	if len(sub.TableReferences) != 1 || sub.TableReferences[0].DbName != "db2" || sub.TableReferences[0].TableName != "t2" {
		t.Fatalf("unexpected refs: %+v", sub.TableReferences)
	}
	rawSub, err := json.Marshal(sub)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(rawSub), `"role"`) {
		t.Fatalf("JSON output must not leak role: %s", string(rawSub))
	}
}
