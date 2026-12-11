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
	"regexp"
	"strings"

	"github.com/samber/lo"

	"dbm-services/mysql/db-simulation/app/config"
)

// Checker syntax checker
func (c AlterTableResult) Checker(mysqlVersion string) (r *CheckerResult) {
	return c.checkWithClusterEngines(mysqlVersion, nil)
}

func (c AlterTableResult) checkWithClusterEngines(mysqlVersion string, clusters []ClusterInfo) (r *CheckerResult) {
	r = &CheckerResult{
		ObjName: c.TableName,
	}
	for _, alterCmd := range c.AlterCommands {
		objDesc := alterCmd.RiskObjectDesc()
		// HighRiskTypeVal：多数用解析 type；CONVERT TO 派生为 convert_charset（避免 table_options 整类误伤）
		// ExtraMessageKey：drop_primary / convert_charset 等专属文案 key
		r.ParseWithExtraKey(
			R.AlterTableRule.HighRiskType,
			alterCmd.HighRiskTypeVal(),
			alterCmd.ExtraMessageKey(),
			objDesc,
		)
		r.Parse(R.AlterTableRule.HighRiskPkAlterType, alterCmd.GetPkAlterType(), objDesc)
		r.Parse(R.AlterTableRule.AlterUseAfter, alterCmd.After, "")
		// 如果是增加字段，需要判断增加的字段名称是否是关键字
		if alterCmd.Type == AlterTypeAddColumn {
			r.ParseBuiltinRisk(func() (bool, string) {
				return KeyWordValidator(mysqlVersion, alterCmd.ColDef.ColName)
			})
		}
	}
	r.Parse(R.AlterTableRule.AddColumnMixed, c.GetAllAlterType(), "")
	r.ParseBuiltinBan(c.JsonColumInvalidDefaultCheck)
	parseEngineMismatch(r, c.SpecifiedEngine(), clusters)
	return
}

// SpecifiedEngine returns ENGINE from ALTER TABLE table_options, if any.
func (c AlterTableResult) SpecifiedEngine() string {
	for _, cmd := range c.AlterCommands {
		if cmd.Type != AlterTypeTableOptions {
			continue
		}
		if engine := optionStringValue(cmd.TableOptions, "engine"); engine != "" {
			return engine
		}
	}
	return ""
}

// HighRiskTypeVal 返回 HighRiskType 规则匹配用的 Val
// CONVERT TO CHARACTER SET 的解析 type 是 table_options，仅 convert 派生为 convert_charset 进入 item
func (a AlterCommand) HighRiskTypeVal() string {
	if a.Type == AlterTypeTableOptions && a.Action == AlterActionConvert {
		return HighRiskConvertCharset
	}
	return a.Type
}

// ExtraMessageKey 返回 ExtraMessageMap 查找 key
// - DROP PRIMARY KEY：type 仍是 drop_key，文案 key 用 drop_primary
// - CONVERT TO CHARACTER SET：文案 key 用 convert_charset
func (a AlterCommand) ExtraMessageKey() string {
	if a.Type == AlterTypeDropKey && a.DropPrimary {
		return "drop_primary"
	}
	if a.Type == AlterTypeTableOptions && a.Action == AlterActionConvert {
		return HighRiskConvertCharset
	}
	return a.Type
}

// RiskObjectDesc 返回高危变更对应的对象描述（字段/索引/表名），无则返回空串
func (a AlterCommand) RiskObjectDesc() string {
	switch a.Type {
	case AlterTypeAddColumn, AlterTypeDropColumn, "change_column", "modify_column":
		if a.ColDef.ColName != "" {
			return fmt.Sprintf("字段: %s", a.ColDef.ColName)
		}
	case "add_key", AlterTypeDropKey, "rename_key":
		if a.Type == AlterTypeDropKey && a.DropPrimary {
			return "主键"
		}
		if a.Type == "rename_key" && (a.OldKeyName != "" || a.NewKeyName != "") {
			return fmt.Sprintf("索引: %s→%s", a.OldKeyName, a.NewKeyName)
		}
		if a.KeyDef.KeyName != "" {
			return fmt.Sprintf("索引: %s", a.KeyDef.KeyName)
		}
		if a.OldKeyName != "" {
			return fmt.Sprintf("索引: %s", a.OldKeyName)
		}
	case AlterTypeTableOptions:
		if a.Action == AlterActionConvert {
			return "字符集转换"
		}
	case "rename_table":
		if a.TableName != "" {
			return fmt.Sprintf("表: %s", a.TableName)
		}
	}
	return ""
}

// GetAllAlterType get all alter types
// 对于 `alter table add a int(11),drop b,add d int(11);`
// 这种语句，我们需要把 alter type
// 也就是 add,drop,add 提取出来
// 去重后得到所有的alter types
func (c AlterTableResult) GetAllAlterType() (alterTypes []string) {
	for _, a := range c.AlterCommands {
		if !lo.Contains([]string{"algorithm", "lock"}, a.Type) {
			alterTypes = append(alterTypes, a.Type)
		}
	}
	return lo.Uniq(alterTypes)
}

// GetPkAlterType  get the primary key change type
//
//	@receiver a
func (a AlterCommand) GetPkAlterType() string {
	if a.ColDef.PrimaryKey {
		return a.Type
	}
	return ""
}

// GetAlterAlgorithm get the alter algorithm
//
//	@receiver a
func (a AlterCommand) GetAlterAlgorithm() string {
	return a.Algorithm
}

// JsonColumInvalidDefaultCheck 检查json列的默认值是否无效
func (c AlterTableResult) JsonColumInvalidDefaultCheck() (bool, string) {
	for _, alterCmd := range c.AlterCommands {
		if alterCmd.ColDef.DataType == JsonDataType {
			if alterCmd.ColDef.HasInvalidJsonDefault() {
				return true, fmt.Sprintf("json 列 %s 的默认值无效，不允许为 '' 或 'null'", alterCmd.ColDef.ColName)
			}
		}
	}
	return false, ""
}

const (
	instantVersion55 = "5.5"
	instantVersion56 = "5.6"
	instantVersion57 = "5.7"
)

var (
	// 原文匹配前先抹掉注释和字符串字面量，避免列注释里的关键字被误判。
	instantNoisePattern = regexp.MustCompile("(?s)/\\*.*?\\*/|--\\s[^\\n]*|\\#[^\\n]*|'(?:[^'\\\\]|\\\\.|'')*'|\"(?:[^\"\\\\]|\\\\.|\"\")*\"")
	// COLUMN 关键字可省略：ALTER c SET DEFAULT 0
	instantAlterDefaultPattern = regexp.MustCompile("(?i)\\bALTER\\s+(?:COLUMN\\s+)?`?[a-zA-Z0-9_$]+`?\\s+(?:SET|DROP)\\s+DEFAULT\\b")
	// 覆盖 GENERATED ALWAYS AS (...)、AS (...) VIRTUAL|STORED 及省略修饰符的 AS (...)
	instantGeneratedPattern   = regexp.MustCompile("(?i)\\bAS\\s*\\(")
	instantCompressedPattern  = regexp.MustCompile("(?i)\\bCOLUMN_FORMAT\\s+COMPRESSED\\b")
	instantAlterIgnorePattern = regexp.MustCompile("(?i)\\bALTER\\s+IGNORE\\s+TABLE\\b")
	// 解析器把 FIRST 和 AFTER first 都输出为 after:"first"，只能回原文区分。
	// 位置关键字 FIRST 不能带反引号；捕获前一个 token 以排除 AFTER/DROP/COLUMN/KEY/INDEX/TO/AS 等标识符上下文。
	instantTrailingFirstPattern = regexp.MustCompile("(?i)([^\\s,;]+)\\s+first\\s*(?:,|;|\\z)")
	instantNonFirstPrevTokens   = map[string]struct{}{
		"after":      {},
		"drop":       {},
		"column":     {},
		"key":        {},
		"index":      {},
		"constraint": {},
		"to":         {},
		"as":         {},
		"table":      {},
	}
)

func isInstantAddColumnVersion(mysqlVersion string) bool {
	switch versionToken(mysqlVersion) {
	case instantVersion55, instantVersion56, instantVersion57:
		return true
	}
	return false
}

// shouldCheckTmysqlInstantAddColumn 决定本次语法检查是否启用 TenDB 快速加字段规则。
// 调用方显式传入 is_tmysql=true 始终启用；配置开启时，5.5/5.6/5.7 默认按 tmysql 处理。
func shouldCheckTmysqlInstantAddColumn(explicit bool, mysqlVersion string) bool {
	if explicit {
		return true
	}
	if !config.GAppConfig.AssumeTmysqlByVersion {
		return false
	}
	return isInstantAddColumnVersion(mysqlVersion)
}

func countInstantFirstKeyword(plainSQL string) int {
	matches := instantTrailingFirstPattern.FindAllStringSubmatch(plainSQL, -1)
	count := 0
	for _, m := range matches {
		if _, excluded := instantNonFirstPrevTokens[strings.ToLower(m[1])]; !excluded {
			count++
		}
	}
	return count
}

// checkTmysqlInstantAddColumn 只对确定不能走 TenDB 快速加字段的 DDL 输出高危预警。
// 能走快速加字段的语句、以及是否支持无法确定的语句，都不提示。
func (c AlterTableResult) checkTmysqlInstantAddColumn(r *CheckerResult, mysqlVersion, queryString string) {
	version := versionToken(mysqlVersion)
	if !isInstantAddColumnVersion(mysqlVersion) {
		return
	}

	// 不含 ADD COLUMN 的 ALTER 与快速加字段无关；GetAllAlterType 已过滤 algorithm/lock。
	alterTypes := c.GetAllAlterType()
	if !lo.Contains(alterTypes, AlterTypeAddColumn) {
		return
	}
	if len(alterTypes) > 1 {
		r.ParseBuiltinRisk(func() (bool, string) {
			return true, "ALTER TABLE 混有 ADD COLUMN 以外的操作，不支持快速加字段"
		})
	}

	hasAfterFirstCandidate := false
	for _, alterCmd := range c.AlterCommands {
		if alterCmd.Type == AlterTypeAddColumn && strings.EqualFold(alterCmd.After, "first") {
			hasAfterFirstCandidate = true
			break
		}
	}

	plainSQL := instantNoisePattern.ReplaceAllString(queryString, " ")
	firstCount := 0
	if hasAfterFirstCandidate {
		firstCount = countInstantFirstKeyword(plainSQL)
	}

	for _, alterCmd := range c.AlterCommands {
		if alterCmd.Type != AlterTypeAddColumn {
			continue
		}
		col := alterCmd.ColDef
		objDesc := fmt.Sprintf("字段 %s", col.ColName)
		isAfterFirst := strings.EqualFold(alterCmd.After, "first") && firstCount == 0

		// default_specified 表示语句里是否显式写了 DEFAULT；DEFAULT NULL 的 default_val 为 null。
		hasDefault := col.DefaultSpecified || col.DefaultVal != nil
		explicitNullDefault := col.DefaultSpecified && col.DefaultVal == nil
		if col.Nullable && hasDefault {
			// iWiki 记录 tendb1 只看 def，函数默认值可能仍走快速路径，无法确定，不提示。
			if version == instantVersion55 && col.DefaultVal != nil && strings.EqualFold(col.DefaultVal.Type, "func_item") {
				// 不提示
			} else if explicitNullDefault {
				r.ParseBuiltinRisk(func() (bool, string) {
					return true, fmt.Sprintf("%s：可空列显式 DEFAULT NULL，不支持快速加字段；去掉 DEFAULT 后语义不变，或确认走拷表", objDesc)
				})
			} else {
				r.ParseBuiltinRisk(func() (bool, string) {
					return true, fmt.Sprintf("%s：可空列带默认值，不支持快速加字段，请去掉 DEFAULT 或确认走拷表", objDesc)
				})
			}
		}

		// AFTER：只有 tendb1 任何 AFTER 都确定不支持；tendb2/3 是否末列无法判断，不提示。
		if version == instantVersion55 && (isAfterFirst || (alterCmd.After != "" && !strings.EqualFold(alterCmd.After, "first"))) {
			r.ParseBuiltinRisk(func() (bool, string) {
				return true, fmt.Sprintf("%s：tmysql5.5 使用 AFTER 不支持快速加字段", objDesc)
			})
		}

		// AUTO_INCREMENT 列必须带索引，三个版本都确定不支持快速加字段。
		if col.AutoIncrement {
			r.ParseBuiltinRisk(func() (bool, string) {
				return true, fmt.Sprintf("%s：AUTO_INCREMENT 列不支持快速加字段", objDesc)
			})
		}
	}

	// FIRST 三个版本都确定不支持快速加字段。FIRST 与 AFTER first 解析后无法区分，
	// 原文里同时出现两种写法时说不清是哪个字段，所以只提示到语句级。
	if firstCount > 0 {
		r.ParseBuiltinRisk(func() (bool, string) {
			return true, "ALTER TABLE 使用 FIRST 不支持快速加字段"
		})
	}

	// SET/DROP DEFAULT 被 tmysqlparse 吞掉，不产生 alter command，只能匹配原文。
	if instantAlterDefaultPattern.MatchString(plainSQL) {
		r.ParseBuiltinRisk(func() (bool, string) {
			return true, "ALTER TABLE 混有 SET/DROP DEFAULT，不支持快速加字段"
		})
	}

	// ALGORITHM：tendb2 只能 DEFAULT，tendb3 不能 COPY；解析器自动追加 algorithm=default，需忽略。
	for _, alterCmd := range c.AlterCommands {
		if alterCmd.Type != "algorithm" {
			continue
		}
		algorithm := strings.ToLower(alterCmd.Algorithm)
		switch version {
		case instantVersion56:
			if algorithm != "" && algorithm != "default" {
				r.ParseBuiltinRisk(func() (bool, string) {
					return true, fmt.Sprintf("ALGORITHM=%s 不支持快速加字段，tmysql5.6 只能使用 DEFAULT 或不写", strings.ToUpper(algorithm))
				})
			}
		case instantVersion57:
			if algorithm == "copy" {
				r.ParseBuiltinRisk(func() (bool, string) {
					return true, "ALGORITHM=COPY 不支持快速加字段，tmysql5.7 不能写 COPY"
				})
			}
		}
	}

	// 生成列与 Percona 压缩列仅 tendb3 确定不支持，解析器无对应字段，匹配原文。
	if version == instantVersion57 {
		if instantGeneratedPattern.MatchString(plainSQL) {
			r.ParseBuiltinRisk(func() (bool, string) {
				return true, "生成列不支持快速加字段"
			})
		}
		if instantCompressedPattern.MatchString(plainSQL) {
			r.ParseBuiltinRisk(func() (bool, string) {
				return true, "COLUMN_FORMAT COMPRESSED 列不支持快速加字段"
			})
		}
	}

	// ALTER IGNORE 仅 tendb1 语法支持，且确定不支持快速加字段，匹配原文。
	if version == instantVersion55 && instantAlterIgnorePattern.MatchString(plainSQL) {
		r.ParseBuiltinRisk(func() (bool, string) {
			return true, "ALTER IGNORE 不支持快速加字段"
		})
	}
}
