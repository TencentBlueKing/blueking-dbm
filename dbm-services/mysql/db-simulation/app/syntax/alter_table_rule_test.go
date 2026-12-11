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
	"strings"
	"testing"
	"unicode/utf8"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"dbm-services/mysql/db-simulation/app"
	"dbm-services/mysql/db-simulation/app/config"
)

const (
	extraMsgChangeColumn   = "变更字段类型会阻塞当前表的读写！！！"
	extraMsgDropPrimary    = "单独删除主键会重建表且不允许并发 DML，会阻塞当前表的读写！！！"
	extraMsgConvertCharset = "CONVERT TO CHARACTER SET 会重建表且不允许并发 DML，会阻塞当前表的读写！！！"
)

func newHighRiskTypeRule(extra map[string]string) *RuleItem {
	rule := &RuleItem{
		Expr: " Val in Item ",
		Item: []string{
			"drop_column", "drop_key", "change_column", "rename_table", "rename_key", HighRiskConvertCharset,
		},
		Desc:            "高危变更类型",
		Suggestion:      "请在变更表时避免使用高危变更类型",
		ExtraMessageMap: extra,
	}
	return rule
}

func TestParseExtraMessageMap_ChangeColumn(t *testing.T) {
	rule := newHighRiskTypeRule(map[string]string{
		"change_column": extraMsgChangeColumn,
	})
	require.NoError(t, rule.compile())

	r := &CheckerResult{ObjName: "t1"}
	r.Parse(rule, "change_column", "字段: foo")

	require.Len(t, r.RiskWarns, 1)
	msg := r.RiskWarns[0]
	assert.True(t, strings.HasPrefix(msg, extraMsgChangeColumn), "extra_message 应置于告警最前: %s", msg)
	assert.Contains(t, msg, "高危变更类型")
	assert.Contains(t, msg, "change_column")
	assert.Contains(t, msg, "字段: foo")
	assert.Contains(t, msg, "请在变更表时避免使用高危变更类型")
}

func TestParseExtraMessageMap_DropPrimary(t *testing.T) {
	rule := newHighRiskTypeRule(map[string]string{
		"drop_primary": extraMsgDropPrimary,
	})
	require.NoError(t, rule.compile())

	r := &CheckerResult{ObjName: "t1"}
	// 匹配值仍是 drop_key；额外文案按 drop_primary 查
	r.ParseWithExtraKey(rule, "drop_key", "drop_primary", "主键")

	require.Len(t, r.RiskWarns, 1)
	msg := r.RiskWarns[0]
	assert.True(t, strings.HasPrefix(msg, extraMsgDropPrimary), "extra_message 应置于告警最前: %s", msg)
	assert.Contains(t, msg, "当前值:drop_key")
	assert.Contains(t, msg, "主键")
	assert.NotContains(t, msg, "当前值:drop_primary")
}

func TestParseExtraMessageMap_DropColumnNoExtra(t *testing.T) {
	rule := newHighRiskTypeRule(map[string]string{
		"change_column": extraMsgChangeColumn,
		"drop_primary":  extraMsgDropPrimary,
	})
	require.NoError(t, rule.compile())

	r := &CheckerResult{ObjName: "t1"}
	r.Parse(rule, "drop_column", "字段: bar")

	require.Len(t, r.RiskWarns, 1)
	msg := r.RiskWarns[0]
	assert.Contains(t, msg, "字段: bar")
	assert.NotContains(t, msg, extraMsgChangeColumn)
	assert.NotContains(t, msg, extraMsgDropPrimary)
}

func TestParseExtraMessageMap_EmptyMap(t *testing.T) {
	rule := newHighRiskTypeRule(nil)
	require.NoError(t, rule.compile())

	r := &CheckerResult{ObjName: "t1"}
	r.Parse(rule, "change_column", "")

	require.Len(t, r.RiskWarns, 1)
	msg := r.RiskWarns[0]
	assert.Contains(t, msg, "高危变更类型")
	assert.NotContains(t, msg, "变更字段类型会全局锁表！！！")
	// 空 additional/extra 不应留下多余空行噪音：去掉首尾空白后不应以换行开头的连续空段破坏可读性
	assert.False(t, strings.Contains(msg, "\n\n\n"))
}

func TestAlterCommandRiskObjectDesc(t *testing.T) {
	cases := []struct {
		name string
		cmd  AlterCommand
		want string
	}{
		{
			name: "change_column",
			cmd: AlterCommand{
				Type:   "change_column",
				ColDef: ColDef{ColName: "foo"},
			},
			want: "字段: foo",
		},
		{
			name: "drop_column",
			cmd: AlterCommand{
				Type:   AlterTypeDropColumn,
				ColDef: ColDef{ColName: "bar"},
			},
			want: "字段: bar",
		},
		{
			name: "rename_key",
			cmd: AlterCommand{
				Type:       "rename_key",
				OldKeyName: "idx_a",
				NewKeyName: "idx_b",
			},
			want: "索引: idx_a→idx_b",
		},
		{
			name: "drop_key",
			cmd: AlterCommand{
				Type:   AlterTypeDropKey,
				KeyDef: KeyDef{KeyName: "idx_c"},
			},
			want: "索引: idx_c",
		},
		{
			name: "drop_primary",
			cmd: AlterCommand{
				Type:        AlterTypeDropKey,
				DropPrimary: true,
			},
			want: "主键",
		},
		{
			name: "rename_table",
			cmd: AlterCommand{
				Type:      "rename_table",
				TableName: "new_t",
			},
			want: "表: new_t",
		},
		{
			name: "convert_charset",
			cmd: AlterCommand{
				Type:   AlterTypeTableOptions,
				Action: AlterActionConvert,
			},
			want: "字符集转换",
		},
		{
			name: "default_charset_no_desc",
			cmd: AlterCommand{
				Type:   AlterTypeTableOptions,
				Action: "default",
			},
			want: "",
		},
		{
			name: "empty",
			cmd:  AlterCommand{Type: "change_column"},
			want: "",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			assert.Equal(t, tc.want, tc.cmd.RiskObjectDesc())
		})
	}
}

func TestAlterCommandExtraMessageKey(t *testing.T) {
	assert.Equal(t, "drop_primary", AlterCommand{Type: AlterTypeDropKey, DropPrimary: true}.ExtraMessageKey())
	assert.Equal(t, "drop_key", AlterCommand{Type: AlterTypeDropKey}.ExtraMessageKey())
	assert.Equal(t, "change_column", AlterCommand{Type: "change_column"}.ExtraMessageKey())
	assert.Equal(t, HighRiskConvertCharset, AlterCommand{
		Type: AlterTypeTableOptions, Action: AlterActionConvert,
	}.ExtraMessageKey())
	assert.Equal(t, AlterTypeTableOptions, AlterCommand{
		Type: AlterTypeTableOptions, Action: "default",
	}.ExtraMessageKey())
}

func TestAlterCommandHighRiskTypeVal(t *testing.T) {
	assert.Equal(t, HighRiskConvertCharset, AlterCommand{
		Type: AlterTypeTableOptions, Action: AlterActionConvert,
	}.HighRiskTypeVal())
	assert.Equal(t, AlterTypeTableOptions, AlterCommand{
		Type: AlterTypeTableOptions, Action: "default",
	}.HighRiskTypeVal())
	assert.Equal(t, "drop_key", AlterCommand{Type: AlterTypeDropKey, DropPrimary: true}.HighRiskTypeVal())
}

func TestAlterTableChecker_HighRiskTypeExtraMessage(t *testing.T) {
	if R == nil || R.AlterTableRule.HighRiskType == nil {
		t.Skip("rules not loaded")
	}
	// 确保测试使用带 extra_message_map 的规则（与 rule.yaml 一致）
	orig := R.AlterTableRule.HighRiskType
	rule := newHighRiskTypeRule(map[string]string{
		"change_column":        extraMsgChangeColumn,
		"drop_primary":         extraMsgDropPrimary,
		HighRiskConvertCharset: extraMsgConvertCharset,
	})
	require.NoError(t, rule.compile())
	R.AlterTableRule.HighRiskType = rule
	defer func() { R.AlterTableRule.HighRiskType = orig }()

	result := AlterTableResult{
		TableName: "t1",
		AlterCommands: []AlterCommand{
			{
				Type:   "change_column",
				ColDef: ColDef{ColName: "foo", DataType: "int"},
			},
			{
				Type:        AlterTypeDropKey,
				DropPrimary: true,
			},
			{
				Type:   AlterTypeTableOptions,
				Action: AlterActionConvert,
				TableOptions: []TableOption{
					{Key: "character_set", Value: "utf8mb4"},
				},
			},
			{
				// DEFAULT CHARACTER SET：不应命中 HighRiskType
				Type:   AlterTypeTableOptions,
				Action: "default",
				TableOptions: []TableOption{
					{Key: "character_set", Value: "utf8mb4"},
				},
			},
		},
	}
	cr := result.Checker("5.7")
	require.NotNil(t, cr)
	joined := strings.Join(cr.RiskWarns, "\n")
	assert.Contains(t, joined, "字段: foo")
	assert.Contains(t, joined, extraMsgChangeColumn)
	assert.Contains(t, joined, "主键")
	assert.Contains(t, joined, "当前值:drop_key")
	assert.Contains(t, joined, extraMsgDropPrimary)
	assert.NotContains(t, joined, "当前值:drop_primary")
	assert.Contains(t, joined, "当前值:convert_charset")
	assert.Contains(t, joined, "字符集转换")
	assert.Contains(t, joined, extraMsgConvertCharset)
	assert.NotContains(t, joined, "当前值:table_options")
}

func TestYamlExtraMessageMapLoad(t *testing.T) {
	if R == nil || R.AlterTableRule.HighRiskType == nil {
		t.Skip("rules not loaded")
	}
	msg, ok := R.AlterTableRule.HighRiskType.ExtraMessageMap["change_column"]
	if !ok || msg == "" {
		// 测试环境可能加载到 minimal rule，此时跳过
		t.Skip("extra_message_map not loaded from rule.yaml")
	}
	assert.Equal(t, extraMsgChangeColumn, msg)
	assert.Equal(t, extraMsgDropPrimary, R.AlterTableRule.HighRiskType.ExtraMessageMap["drop_primary"])
	assert.Equal(t, extraMsgConvertCharset, R.AlterTableRule.HighRiskType.ExtraMessageMap[HighRiskConvertCharset])
}

func TestShouldCheckTmysqlInstantAddColumn(t *testing.T) {
	orig := config.GAppConfig.AssumeTmysqlByVersion
	defer func() { config.GAppConfig.AssumeTmysqlByVersion = orig }()

	config.GAppConfig.AssumeTmysqlByVersion = false
	assert.True(t, shouldCheckTmysqlInstantAddColumn(true, "5.7.20"))
	assert.True(t, shouldCheckTmysqlInstantAddColumn(true, "8.0.18"))
	assert.False(t, shouldCheckTmysqlInstantAddColumn(false, "5.7.20"))

	config.GAppConfig.AssumeTmysqlByVersion = true
	assert.True(t, shouldCheckTmysqlInstantAddColumn(false, "5.5.24"))
	assert.True(t, shouldCheckTmysqlInstantAddColumn(false, "5.6.24"))
	assert.True(t, shouldCheckTmysqlInstantAddColumn(false, "5.7.20"))
	assert.False(t, shouldCheckTmysqlInstantAddColumn(false, "8.0.18"))
	assert.False(t, shouldCheckTmysqlInstantAddColumn(false, ""))
}

func TestCheckTmysqlInstantAddColumn(t *testing.T) {
	addCol := func(col ColDef, after string) AlterCommand {
		return AlterCommand{Type: AlterTypeAddColumn, ColDef: col, After: after}
	}
	defaultAlgLock := []AlterCommand{
		{Type: "algorithm", Algorithm: "default"},
		{Type: "lock", Lock: "default"},
	}

	cases := []struct {
		name           string
		version        string
		sql            string
		cmds           []AlterCommand
		wantSubstrings []string
		wantNoSubstrs  []string
	}{
		{
			name:    "mysql80_ignored",
			version: "8.0.18",
			sql:     "ALTER TABLE t ADD COLUMN c INT DEFAULT 0 FIRST;",
			cmds:    append([]AlterCommand{addCol(ColDef{ColName: "c", Nullable: true, DefaultSpecified: true, DefaultVal: &DefaultVal{Type: "int_item", Value: "0"}}, "first")}, defaultAlgLock...),
		},
		{
			name:    "non_add_column_ignored",
			version: "5.7.20",
			sql:     "ALTER TABLE t DROP COLUMN c;",
			cmds:    append([]AlterCommand{{Type: AlterTypeDropColumn, ColDef: ColDef{ColName: "c"}}}, defaultAlgLock...),
		},
		{
			name:    "instant_ok_57",
			version: "5.7.20",
			sql:     "ALTER TABLE t ADD COLUMN a INT NOT NULL DEFAULT 0, ADD COLUMN b INT NULL COMMENT 'ALTER x SET DEFAULT 0 FIRST AS (1)';",
			cmds: append([]AlterCommand{
				addCol(ColDef{ColName: "a", Nullable: false, DefaultSpecified: true, DefaultVal: &DefaultVal{Type: "int_item", Value: "0"}}, ""),
				addCol(ColDef{ColName: "b", Nullable: true}, ""),
			}, defaultAlgLock...),
		},
		{
			name:           "nullable_explicit_default_null",
			version:        "5.7.20",
			sql:            "ALTER TABLE t ADD COLUMN c INT DEFAULT NULL;",
			cmds:           append([]AlterCommand{addCol(ColDef{ColName: "c", Nullable: true, DefaultSpecified: true}, "")}, defaultAlgLock...),
			wantSubstrings: []string{"字段 c：可空列显式 DEFAULT NULL，不支持快速加字段"},
		},
		{
			name:           "nullable_default_value",
			version:        "5.6.24",
			sql:            "ALTER TABLE t ADD COLUMN c INT DEFAULT 1;",
			cmds:           append([]AlterCommand{addCol(ColDef{ColName: "c", Nullable: true, DefaultSpecified: true, DefaultVal: &DefaultVal{Type: "int_item", Value: "1"}}, "")}, defaultAlgLock...),
			wantSubstrings: []string{"字段 c：可空列带默认值，不支持快速加字段"},
		},
		{
			name:    "55_nullable_func_item_no_warn",
			version: "5.5.24",
			sql:     "ALTER TABLE t ADD COLUMN c TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP;",
			cmds:    append([]AlterCommand{addCol(ColDef{ColName: "c", Nullable: true, DefaultSpecified: true, DefaultVal: &DefaultVal{Type: "func_item", Value: "CURRENT_TIMESTAMP"}}, "")}, defaultAlgLock...),
		},
		{
			name:           "57_nullable_func_item_warns",
			version:        "5.7.20",
			sql:            "ALTER TABLE t ADD COLUMN c TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP;",
			cmds:           append([]AlterCommand{addCol(ColDef{ColName: "c", Nullable: true, DefaultSpecified: true, DefaultVal: &DefaultVal{Type: "func_item", Value: "CURRENT_TIMESTAMP"}}, "")}, defaultAlgLock...),
			wantSubstrings: []string{"字段 c：可空列带默认值，不支持快速加字段"},
		},
		{
			name:           "first_keyword_varchar_warns",
			version:        "5.7.20",
			sql:            "ALTER TABLE t ADD COLUMN c VARCHAR(10) NOT NULL DEFAULT '' FIRST;",
			cmds:           append([]AlterCommand{addCol(ColDef{ColName: "c", Nullable: false}, "first")}, defaultAlgLock...),
			wantSubstrings: []string{"ALTER TABLE 使用 FIRST 不支持快速加字段"},
		},
		{
			name:           "drop_column_first_no_false_first_warn",
			version:        "5.7.20",
			sql:            "ALTER TABLE t ADD COLUMN c INT NOT NULL DEFAULT 0, DROP COLUMN first;",
			cmds:           append([]AlterCommand{addCol(ColDef{ColName: "c"}, ""), {Type: AlterTypeDropColumn, ColDef: ColDef{ColName: "first"}}}, defaultAlgLock...),
			wantSubstrings: []string{"混有 ADD COLUMN 以外的操作"},
			wantNoSubstrs:  []string{"使用 FIRST"},
		},
		{
			name:           "after_first_with_backtick_drop_index_55",
			version:        "5.5.24",
			sql:            "ALTER TABLE t ADD COLUMN c INT NOT NULL DEFAULT 0 AFTER first, DROP INDEX `first`;",
			cmds:           append([]AlterCommand{addCol(ColDef{ColName: "c"}, "first"), {Type: AlterTypeDropKey}}, defaultAlgLock...),
			wantSubstrings: []string{"混有 ADD COLUMN 以外的操作", "字段 c：tmysql5.5 使用 AFTER 不支持快速加字段"},
			wantNoSubstrs:  []string{"使用 FIRST"},
		},
		{
			name:           "after_first_with_drop_key_first_55",
			version:        "5.5.24",
			sql:            "ALTER TABLE t ADD COLUMN c INT NOT NULL DEFAULT 0 AFTER first, DROP KEY first;",
			cmds:           append([]AlterCommand{addCol(ColDef{ColName: "c"}, "first"), {Type: AlterTypeDropKey}}, defaultAlgLock...),
			wantSubstrings: []string{"字段 c：tmysql5.5 使用 AFTER 不支持快速加字段"},
			wantNoSubstrs:  []string{"使用 FIRST"},
		},
		{
			name:    "57_after_col_no_warn",
			version: "5.7.20",
			sql:     "ALTER TABLE t ADD COLUMN c INT NOT NULL DEFAULT 0 AFTER b;",
			cmds:    append([]AlterCommand{addCol(ColDef{ColName: "c"}, "b")}, defaultAlgLock...),
		},
		{
			name:           "auto_increment_warns",
			version:        "5.7.20",
			sql:            "ALTER TABLE t ADD COLUMN id INT NOT NULL AUTO_INCREMENT;",
			cmds:           append([]AlterCommand{addCol(ColDef{ColName: "id", AutoIncrement: true}, "")}, defaultAlgLock...),
			wantSubstrings: []string{"字段 id：AUTO_INCREMENT 列不支持快速加字段"},
		},
		{
			name:           "alter_set_default_warns",
			version:        "5.7.20",
			sql:            "ALTER TABLE t ADD COLUMN c INT NOT NULL DEFAULT 0, ALTER a SET DEFAULT 1;",
			cmds:           append([]AlterCommand{addCol(ColDef{ColName: "c"}, "")}, defaultAlgLock...),
			wantSubstrings: []string{"混有 SET/DROP DEFAULT"},
		},
		{
			name:           "56_algorithm_inplace_warns",
			version:        "5.6.24",
			sql:            "ALTER TABLE t ADD COLUMN c INT NOT NULL DEFAULT 0, ALGORITHM=INPLACE;",
			cmds:           []AlterCommand{addCol(ColDef{ColName: "c"}, ""), {Type: "algorithm", Algorithm: "inplace"}},
			wantSubstrings: []string{"ALGORITHM=INPLACE 不支持快速加字段"},
		},
		{
			name:           "57_algorithm_copy_warns",
			version:        "5.7.20",
			sql:            "ALTER TABLE t ADD COLUMN c INT NOT NULL DEFAULT 0, ALGORITHM=COPY;",
			cmds:           []AlterCommand{addCol(ColDef{ColName: "c"}, ""), {Type: "algorithm", Algorithm: "copy"}},
			wantSubstrings: []string{"ALGORITHM=COPY 不支持快速加字段"},
		},
		{
			name:    "57_algorithm_inplace_ok",
			version: "5.7.20",
			sql:     "ALTER TABLE t ADD COLUMN c INT NOT NULL DEFAULT 0, ALGORITHM=INPLACE;",
			cmds:    []AlterCommand{addCol(ColDef{ColName: "c"}, ""), {Type: "algorithm", Algorithm: "inplace"}},
		},
		{
			name:           "57_generated_column_short_syntax_warns",
			version:        "5.7.20",
			sql:            "ALTER TABLE t ADD COLUMN c INT AS (a + b);",
			cmds:           append([]AlterCommand{addCol(ColDef{ColName: "c"}, "")}, defaultAlgLock...),
			wantSubstrings: []string{"生成列不支持快速加字段"},
		},
		{
			name:           "57_generated_column_full_syntax_warns",
			version:        "5.7.20",
			sql:            "ALTER TABLE t ADD COLUMN c INT GENERATED ALWAYS AS (a + b) STORED;",
			cmds:           append([]AlterCommand{addCol(ColDef{ColName: "c"}, "")}, defaultAlgLock...),
			wantSubstrings: []string{"生成列不支持快速加字段"},
		},
		{
			name:           "57_backtick_as_index_no_generated_false_positive",
			version:        "5.7.20",
			sql:            "ALTER TABLE t ADD COLUMN c INT NOT NULL DEFAULT 0, ADD INDEX `as` (c);",
			cmds:           append([]AlterCommand{addCol(ColDef{ColName: "c"}, ""), {Type: "add_key"}}, defaultAlgLock...),
			wantSubstrings: []string{"混有 ADD COLUMN 以外的操作"},
			wantNoSubstrs:  []string{"生成列不支持快速加字段"},
		},
		{
			name:           "57_compressed_column_warns",
			version:        "5.7.20",
			sql:            "ALTER TABLE t ADD COLUMN c BLOB COLUMN_FORMAT COMPRESSED;",
			cmds:           append([]AlterCommand{addCol(ColDef{ColName: "c"}, "")}, defaultAlgLock...),
			wantSubstrings: []string{"COLUMN_FORMAT COMPRESSED 列不支持快速加字段"},
		},
		{
			name:           "55_alter_ignore_warns",
			version:        "5.5.24",
			sql:            "ALTER IGNORE TABLE t ADD COLUMN c INT NOT NULL DEFAULT 0;",
			cmds:           append([]AlterCommand{addCol(ColDef{ColName: "c"}, "")}, defaultAlgLock...),
			wantSubstrings: []string{"ALTER IGNORE 不支持快速加字段"},
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			r := &CheckerResult{ObjName: "t"}
			res := AlterTableResult{TableName: "t", AlterCommands: tc.cmds}
			res.checkTmysqlInstantAddColumn(r, tc.version, tc.sql)
			joined := strings.Join(r.RiskWarns, "\n")
			if len(tc.wantSubstrings) == 0 {
				assert.Empty(t, r.RiskWarns, "unexpected risk warns: %s", joined)
			}
			for _, sub := range tc.wantSubstrings {
				assert.Contains(t, joined, sub)
			}
			for _, sub := range tc.wantNoSubstrs {
				assert.NotContains(t, joined, sub)
			}
		})
	}
}

func TestTruncateSQLText(t *testing.T) {
	short := "ALTER TABLE t ADD COLUMN a INT;"
	assert.Equal(t, short, truncateSQLText(short))

	longASCII := strings.Repeat("a", 200)
	gotASCII := truncateSQLText(longASCII)
	assert.Len(t, gotASCII, defaultSQLTextMaxBytes)

	// 多字节中文字符在 128 字节边界处不得切出非法 UTF-8
	longUTF8 := strings.Repeat("中", 60)
	gotUTF8 := truncateSQLText(longUTF8)
	assert.LessOrEqual(t, len(gotUTF8), defaultSQLTextMaxBytes)
	assert.True(t, utf8.ValidString(gotUTF8))
}

func TestGetCommandArgs_InstantPrintQueryLength(t *testing.T) {
	orig := config.GAppConfig.AssumeTmysqlByVersion
	defer func() { config.GAppConfig.AssumeTmysqlByVersion = orig }()
	config.GAppConfig.AssumeTmysqlByVersion = false

	base := TmysqlParse{tmpWorkdir: t.TempDir()}

	p := base
	p.IsTmysql = true
	args, err := p.getCommandArgs("a.sql", "5.7.20", app.MySQL)
	require.NoError(t, err)
	assert.Contains(t, args, "--print-query-length=1048576")

	// 8.0 不触发快速加字段，保持默认截断
	args, err = p.getCommandArgs("a.sql", "8.0.18", app.MySQL)
	require.NoError(t, err)
	assert.NotContains(t, args, "--print-query-length=1048576")

	// Spider 不触发快速加字段
	args, err = p.getCommandArgs("a.sql", "5.7.20", app.Spider)
	require.NoError(t, err)
	assert.NotContains(t, args, "--print-query-length=1048576")

	// 未开启 IsTmysql 且未开全局配置，保持默认截断
	p.IsTmysql = false
	args, err = p.getCommandArgs("a.sql", "5.7.20", app.MySQL)
	require.NoError(t, err)
	assert.NotContains(t, args, "--print-query-length=1048576")
}
