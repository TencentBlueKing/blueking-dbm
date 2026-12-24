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
	"os"
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"dbm-services/mysql/db-simulation/app/syntax/injectrule"
)

func TestToInjectRuleLine(t *testing.T) {
	t.Parallel()

	t.Run("recursive rollup and base table filtering", func(t *testing.T) {
		t.Parallel()
		line := InjectParseLine{
			Command:     SQLTypeDelete,
			QueryString: "DELETE FROM db1.t1 WHERE id IN (SELECT id FROM (SELECT id FROM db2.t2) dt)",
			HasSubQuery: true,
			Tables: []TableReference{
				{DbName: "db1", TableName: "t1", Role: "base"},
				{DbName: "", TableName: ""},
			},
			TableReferences: []TableReference{
				{DbName: "", TableName: "dt", Role: "derived"},
				{DbName: "", TableName: "dual"},
			},
			IntoTarget:         "variable",
			HasComments:        true,
			DangerousFunctions: []string{"SLEEP", "sleep"},
			PredicateFeatures: &PredicateFeatures{
				HasOr:        false,
				HasTautology: true,
			},
			Subqueries: []SubqueryInfo{
				{Source: "where", Select: nil},
				{
					Source: "where",
					Select: &SelectClause{
						TableReferences: []TableReference{
							{DbName: "", TableName: "dt", Role: "derived"},
						},
						Subqueries: []SubqueryInfo{
							{
								Source: "from",
								Select: &SelectClause{
									AllTableReferences: []TableReference{
										{DbName: "db2", TableName: "t2", Role: "base"},
										{DbName: "DB2", TableName: "T2", Role: "base"},
										{DbName: "", TableName: "tmp", Role: "derived"},
									},
									Union:              &UnionInfo{Present: true, Branches: 2},
									IntoTarget:         "outfile",
									DangerousFunctions: []string{"load_file", "sleep"},
									PredicateFeatures: &PredicateFeatures{
										HasOr:        true,
										HasTautology: true,
									},
								},
							},
						},
					},
				},
			},
		}

		got := toInjectRuleLine(line)
		assert.Equal(t, SQLTypeDelete, got.Command)
		assert.True(t, got.HasSubQuery)
		assert.True(t, got.HasUnion)
		assert.True(t, got.HasComments)
		assert.True(t, got.HasOrTautology)
		assert.Equal(t, "outfile", got.IntoTarget)
		assert.Equal(t, []string{"sleep", "load_file"}, got.DangerousFunctions)
		assert.Equal(t, []injectrule.TableReference{
			{DbName: "db1", TableName: "t1"},
			{DbName: "db2", TableName: "t2"},
		}, got.TableReferences)
	})

	t.Run("has_tautology without has_or stays false", func(t *testing.T) {
		t.Parallel()
		line := InjectParseLine{
			Command:     SQLTypeSelect,
			QueryString: "SELECT * FROM t1 WHERE 1=1 AND id=1",
			PredicateFeatures: &PredicateFeatures{
				HasOr:        false,
				HasTautology: true,
			},
		}

		got := toInjectRuleLine(line)
		assert.False(t, got.HasOrTautology)
	})

	t.Run("maxSubqueryDepth stops deep recursion", func(t *testing.T) {
		t.Parallel()
		deep := &SelectClause{
			Union:              &UnionInfo{Present: true, Branches: 2},
			DangerousFunctions: []string{"sleep"},
		}
		cur := deep
		for i := 0; i < maxSubqueryDepth+2; i++ {
			cur = &SelectClause{
				Subqueries: []SubqueryInfo{
					{Source: "where", Select: cur},
				},
			}
		}

		got := toInjectRuleLine(InjectParseLine{
			Command:    SQLTypeSelect,
			Subqueries: cur.Subqueries,
		})
		assert.False(t, got.HasUnion)
		assert.Empty(t, got.DangerousFunctions)
	})
}

func TestEvaluateInjectRulesWithSubqueryRollup(t *testing.T) {
	t.Parallel()

	t.Run("select literal injection keywords not flagged", func(t *testing.T) {
		t.Parallel()
		got := EvaluateInjectRules([]InjectParseLine{
			{
				Command:     SQLTypeSelect,
				QueryString: "SELECT 'UNION SELECT SLEEP(5) INTO OUTFILE LOAD_FILE OR 1=1 -- #'",
			},
		}, true)
		assert.False(t, got.IsInject, "reason=%s", got.Reason)
	})

	t.Run("delete subquery structured rollup flagged", func(t *testing.T) {
		t.Parallel()
		got := EvaluateInjectRules([]InjectParseLine{
			{
				Command:     SQLTypeDelete,
				QueryString: "DELETE FROM t1 WHERE id IN (SELECT id FROM t2)",
				HasSubQuery: true,
				Subqueries: []SubqueryInfo{
					{
						Source: "where",
						Select: &SelectClause{
							Union:              &UnionInfo{Present: true, Branches: 2},
							DangerousFunctions: []string{"sleep"},
						},
					},
				},
			},
		}, false)
		assert.True(t, got.IsInject)
		assert.Contains(t, got.Reason, "UNION")
		assert.Contains(t, got.Reason, "SLEEP")
	})
}

func TestEvaluateInjectRulesRealBinary(t *testing.T) {
	const binPath = "/data/tmysqlparse"
	info, err := os.Stat(binPath)
	if err != nil || info.IsDir() || info.Mode()&0111 == 0 {
		t.Skip("skip: /data/tmysqlparse not available or not executable")
	}

	tmpDir := t.TempDir()
	cases := []struct {
		name               string
		sql                string
		wantInject         bool
		wantReasonContains []string
	}{
		{
			name:       "select literal not inject",
			sql:        "SELECT 'UNION SELECT SLEEP(5) INTO OUTFILE LOAD_FILE OR 1=1 -- #';\n",
			wantInject: false,
		},
		{
			name:               "select union",
			sql:                "SELECT id FROM t1 UNION SELECT id FROM t2;\n",
			wantInject:         true,
			wantReasonContains: []string{"UNION"},
		},
		{
			name:               "select into outfile",
			sql:                "SELECT id FROM t1 INTO OUTFILE '/tmp/out.txt';\n",
			wantInject:         true,
			wantReasonContains: []string{"OUTFILE"},
		},
		{
			name:               "update sleep fallback",
			sql:                "UPDATE t1 SET a = 1 WHERE SLEEP(5);\n",
			wantInject:         true,
			wantReasonContains: []string{"SLEEP"},
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			sqlFile := "check.sql"
			require.NoError(t, os.WriteFile(filepath.Join(tmpDir, sqlFile), []byte(tc.sql), 0600))
			tf := &TmysqlParseFile{
				TmysqlParse: TmysqlParse{
					BaseWorkdir:        tmpDir,
					TmysqlParseBinPath: binPath,
				},
				Param: CheckSQLFileParam{
					FileNames: []string{sqlFile},
				},
				IsLocalFile: true,
			}
			got, derr := tf.DoInjectCheck("5.7", false)
			require.NoError(t, derr)
			assert.Equal(t, tc.wantInject, got.IsInject, "reason=%s", got.Reason)
			for _, part := range tc.wantReasonContains {
				assert.Contains(t, got.Reason, part)
			}
		})
	}
}
