/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package mysql

import (
	"slices"
	"testing"
)

func TestChangeToMatchCases(t *testing.T) {
	allDbs := []string{
		"_coding$auth_isasx_xas3",
		"_coding$a",
		"_coding",
		"$prefix_db",
		"db_suffix$",
		"a$b$c",
		"app_db_1",
		"app_db_22",
		"my-db-1",
	}

	cases := []struct {
		name    string
		dbNames []string
		want    []string
	}{
		{
			name:    "exact match db with middle dollar",
			dbNames: []string{"_coding$auth_isasx_xas3"},
			want:    []string{"_coding$auth_isasx_xas3"},
		},
		{
			name:    "leading trailing and multiple dollars",
			dbNames: []string{"$prefix_db", "db_suffix$", "a$b$c"},
			want:    []string{"$prefix_db", "db_suffix$", "a$b$c"},
		},
		{
			name:    "percent wildcard with dollar",
			dbNames: []string{"_coding$%"},
			want:    []string{"_coding$auth_isasx_xas3", "_coding$a"},
		},
		{
			name:    "question wildcard with dollar matches single char only",
			dbNames: []string{"_coding$?"},
			want:    []string{"_coding$a"},
		},
		{
			name:    "standard wildcards and hyphen",
			dbNames: []string{"app_db_?", "my-db-%"},
			want:    []string{"app_db_1", "my-db-1"},
		},
		{
			name:    "dollar pattern does not match prefix without dollar",
			dbNames: []string{"_coding$"},
			want:    nil,
		},
		{
			name:    "match all via percent",
			dbNames: []string{"%"},
			want:    allDbs,
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			obj := ExecuteSQLFileObj{DbNames: tc.dbNames}
			got, err := match(allDbs, obj.ParseDbParamRe())
			if err != nil {
				t.Fatalf("match(%v) failed: %v", tc.dbNames, err)
			}
			if !slices.Equal(got, tc.want) {
				t.Fatalf("match(%v) = %v, want %v", tc.dbNames, got, tc.want)
			}
		})
	}
}

func TestGetDumpdbsWithDollarAndIgnore(t *testing.T) {
	allDbs := []string{
		"mysql",
		"information_schema",
		"bak_cbs_20261209",
		"_coding$auth_isasx_xas3",
		"_coding$ignore_me",
		"normal_db",
	}

	t.Run("execute objects include and ignore dollar dbs", func(t *testing.T) {
		comp := &SemanticDumpSchemaComp{
			Params: DumpSchemaParam{
				DumpAll: false,
				ExecuteObjects: []ExecuteSQLFileObj{
					{
						DbNames:       []string{"_coding$%"},
						IgnoreDbNames: []string{"_coding$ignore_me"},
					},
				},
				ParseNeedDumpDbs: []string{"normal_db"},
			},
		}
		got, err := comp.getDumpdbs(allDbs, "5.7.20")
		if err != nil {
			t.Fatalf("getDumpdbs failed: %v", err)
		}
		want := []string{"_coding$auth_isasx_xas3", "normal_db"}
		if !slices.Equal(got, want) {
			t.Fatalf("getDumpdbs = %v, want %v", got, want)
		}
	})

	t.Run("dump all keeps dollar dbs and skips system and bak_cbs", func(t *testing.T) {
		comp := &SemanticDumpSchemaComp{
			Params: DumpSchemaParam{DumpAll: true},
		}
		got, err := comp.getDumpdbs(allDbs, "5.7.20")
		if err != nil {
			t.Fatalf("getDumpdbs(DumpAll) failed: %v", err)
		}
		want := []string{"_coding$auth_isasx_xas3", "_coding$ignore_me", "normal_db"}
		if !slices.Equal(got, want) {
			t.Fatalf("getDumpdbs(DumpAll) = %v, want %v", got, want)
		}
	})
}
