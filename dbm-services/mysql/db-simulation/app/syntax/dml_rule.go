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
	"fmt"
	"strings"

	"dbm-services/common/go-pubpkg/logger"
)

// maxSubqueryDepth 子查询递归最大深度，防止畸形或极深嵌套 SQL 导致栈溢出
const maxSubqueryDepth = 32

// isValidBaseTableRef 判断表引用是否为有效的真实基表（严格白名单过滤）
// 仅保留 role 为空或 "base"、表名非空且非虚拟表 dual 的记录
func isValidBaseTableRef(r TableReference) bool {
	if r.Role != "" && r.Role != "base" {
		return false
	}
	tbl := strings.TrimSpace(r.TableName)
	if tbl == "" {
		return false
	}
	if r.DbName == "" && strings.EqualFold(tbl, "dual") {
		return false
	}
	return true
}

// formatQualifiedTable 将表引用格式化为 db.table 或 table
func formatQualifiedTable(r TableReference) string {
	if r.DbName != "" {
		return r.DbName + "." + r.TableName
	}
	return r.TableName
}

// collectAllBaseTableRefs 统一收集 SELECT/多表 DML/子查询中的所有有效基表引用
// 特性：
//  1. 严格白名单过滤 role == "" || role == "base"、非空表名与非虚拟表 dual；
//  2. 若传入非空 currentDb 且引用缺少 db_name，则回填 currentDb；
//  3. 按 (lower(db), lower(table)) 保序去重，并保留首次出现的原始大小写；
//  4. 返回元素显式清空 Role，配合 json:"role,omitempty" 保护对外 JSON 契约。
func collectAllBaseTableRefs(
	allRefs, fallbackRefs, tables []TableReference,
	subqueries []SubqueryInfo,
	currentDb string,
) []TableReference {
	seen := make(map[string]struct{})
	out := make([]TableReference, 0)

	appendRef := func(r TableReference) {
		if !isValidBaseTableRef(r) {
			return
		}
		db := strings.TrimSpace(r.DbName)
		tbl := strings.TrimSpace(r.TableName)
		if db == "" && currentDb != "" {
			db = currentDb
		}
		key := strings.ToLower(db) + "\x00" + strings.ToLower(tbl)
		if _, ok := seen[key]; ok {
			return
		}
		seen[key] = struct{}{}
		out = append(out, TableReference{DbName: db, TableName: tbl})
	}

	if len(allRefs) > 0 {
		for _, r := range allRefs {
			appendRef(r)
		}
	} else {
		for _, r := range fallbackRefs {
			appendRef(r)
		}
	}
	for _, r := range tables {
		appendRef(r)
	}
	collectSubqueryBaseTableRefs(subqueries, 0, appendRef)
	return out
}

// collectSubqueryBaseTableRefs 递归遍历子查询节点，收集其中的基表引用
func collectSubqueryBaseTableRefs(subqueries []SubqueryInfo, depth int, appendRef func(TableReference)) {
	if depth >= maxSubqueryDepth {
		return
	}
	for _, sq := range subqueries {
		if sq.Select == nil {
			continue
		}
		if len(sq.Select.AllTableReferences) > 0 {
			for _, r := range sq.Select.AllTableReferences {
				appendRef(r)
			}
		} else {
			for _, r := range sq.Select.TableReferences {
				appendRef(r)
			}
		}
		if len(sq.Select.Subqueries) > 0 {
			collectSubqueryBaseTableRefs(sq.Select.Subqueries, depth+1, appendRef)
		}
	}
}

// FindSysDbRefs 从语句 JSON 行中提取跨库、多表或子查询引用的系统库名（保序去重）
// 复用 isSysDbName 与 sysDbNames，仅检查显式携带库名（DbName != ""）的基表引用
func FindSysDbRefs(res ParseLineQueryBase, line []byte) []string {
	var refLine tableRefParseLine
	if err := json.Unmarshal(line, &refLine); err != nil {
		logger.Warn("unmarshal tableRefParseLine failed for cmd=%s line=%d: %s", res.Command, res.Line, err.Error())
		return nil
	}
	refs := collectAllBaseTableRefs(refLine.AllTableReferences, refLine.TableReferences, refLine.Tables, refLine.Subqueries, "")
	seen := make(map[string]struct{})
	sysDbs := make([]string, 0)
	for _, r := range refs {
		if r.DbName == "" || !isSysDbName(r.DbName) {
			continue
		}
		key := strings.ToLower(r.DbName)
		if _, ok := seen[key]; ok {
			continue
		}
		seen[key] = struct{}{}
		sysDbs = append(sysDbs, r.DbName)
	}
	return sysDbs
}

// dmlOuterObjName 提取外层 DML 规则告警的对象表名
// 单表 DML 直接取 tableName；多表 DML 从 tables 中按白名单过滤保序去重后用逗号拼接
func dmlOuterObjName(tableName string, tables []TableReference) string {
	if strings.TrimSpace(tableName) != "" {
		return tableName
	}
	seen := make(map[string]struct{})
	names := make([]string, 0, len(tables))
	for _, r := range tables {
		if !isValidBaseTableRef(r) {
			continue
		}
		q := formatQualifiedTable(r)
		key := strings.ToLower(q)
		if _, ok := seen[key]; ok {
			continue
		}
		seen[key] = struct{}{}
		names = append(names, q)
	}
	return strings.Join(names, ",")
}

// checkDMLOuterWhere 检查外层 UPDATE/DELETE（含 multi）是否包含 WHERE 或 LIMIT > 0
func checkDMLOuterWhere(r *CheckerResult, rule *RuleItem, hasWhere bool, limit int) {
	if rule == nil {
		return
	}
	r.Parse(rule, hasWhere || limit > 0, "")
}

// checkDMLSubquery 递归检查 DML 子查询各查询块是否缺少 WHERE 或 LIMIT
// 逐 query_block 独立判定，避免外层 LIMIT 误放行无条件分支；多处命中合并为一条告警
func checkDMLSubquery(r *CheckerResult, rule *RuleItem, subqueries []SubqueryInfo) {
	if rule == nil || len(subqueries) == 0 {
		return
	}
	seen := make(map[string]struct{})
	riskTables := make([]string, 0)
	addRiskTables := func(refs []TableReference) {
		for _, ref := range refs {
			if !isValidBaseTableRef(ref) {
				continue
			}
			q := formatQualifiedTable(ref)
			key := strings.ToLower(q)
			if _, ok := seen[key]; ok {
				continue
			}
			seen[key] = struct{}{}
			riskTables = append(riskTables, q)
		}
	}
	walkSubqueryWhere(subqueries, 0, addRiskTables)
	if len(riskTables) > 0 {
		r.Parse(rule, false, fmt.Sprintf("子查询涉及表:[%s]", strings.Join(riskTables, ",")))
	}
}

// walkSubqueryWhere DFS 遍历子查询并逐查询块检查条件
func walkSubqueryWhere(subqueries []SubqueryInfo, depth int, addRiskTables func([]TableReference)) {
	if depth >= maxSubqueryDepth {
		return
	}
	for _, sq := range subqueries {
		sel := sq.Select
		if sel == nil {
			continue
		}
		if len(sel.QueryBlocks) > 0 {
			for _, block := range sel.QueryBlocks {
				if !hasConditionOrLimit(block.HasWhere, block.HasLimit, block.Limit) {
					addRiskTables(block.TableReferences)
				}
			}
		} else if !hasConditionOrLimit(sel.HasWhere, sel.HasLimit, sel.Limit) {
			addRiskTables(sel.TableReferences)
		}
		if len(sel.Subqueries) > 0 {
			walkSubqueryWhere(sel.Subqueries, depth+1, addRiskTables)
		}
	}
}

// hasConditionOrLimit 判断查询块是否存在 WHERE、LIMIT 或正数 Limit 值
func hasConditionOrLimit(hasWhere, hasLimit bool, limit *int64) bool {
	return hasWhere || hasLimit || (limit != nil && *limit > 0)
}

// checkDMLInsertSelectStar 检查 INSERT/REPLACE ... SELECT 顶层查询块是否使用了 SELECT *
// 仅检查 source == "" || source == "select" 的 query_blocks[*].has_select_star（空 blocks 回退 select.has_select_star），
// 避免误杀 EXISTS (SELECT *)、派生表内 SELECT * 及 COUNT(*)
func checkDMLInsertSelectStar(r *CheckerResult, rule *RuleItem, subqueries []SubqueryInfo) {
	if rule == nil || len(subqueries) == 0 {
		return
	}
	for _, sq := range subqueries {
		if sq.Select == nil || (sq.Source != "" && sq.Source != "select") {
			continue
		}
		if len(sq.Select.QueryBlocks) > 0 {
			for _, block := range sq.Select.QueryBlocks {
				if block.HasSelectStar {
					r.Parse(rule, true, "")
					return
				}
			}
			continue
		}
		if sq.Select.HasSelectStar {
			r.Parse(rule, true, "")
			return
		}
	}
}

// checkSelectIntoOutfile 检查 SELECT 是否包含 INTO OUTFILE / INTO DUMPFILE
// 由规则 item 精确匹配 ["outfile", "dumpfile"]，不会误杀 INTO @var ("variable")
func checkSelectIntoOutfile(r *CheckerResult, rule *RuleItem, intoTarget string) {
	if rule == nil || intoTarget == "" {
		return
	}
	r.Parse(rule, intoTarget, "")
}

// checkDangerousFunctions 递归收集并检查 SELECT 及子查询中的危险函数（如 load_file/sleep/benchmark）
func checkDangerousFunctions(r *CheckerResult, rule *RuleItem, top []string, subqueries []SubqueryInfo) {
	if rule == nil {
		return
	}
	funcs := collectDangerousFunctions(top, subqueries)
	for _, fn := range funcs {
		r.Parse(rule, fn, "")
	}
}

// collectDangerousFunctions 递归收集危险函数名（小写、保序去重）
func collectDangerousFunctions(top []string, subqueries []SubqueryInfo) []string {
	seen := make(map[string]struct{})
	out := make([]string, 0)
	add := func(fns []string) {
		for _, fn := range fns {
			norm := strings.ToLower(strings.TrimSpace(fn))
			if norm == "" {
				continue
			}
			if _, ok := seen[norm]; ok {
				continue
			}
			seen[norm] = struct{}{}
			out = append(out, norm)
		}
	}
	add(top)
	walkSubqueryDangerousFuncs(subqueries, 0, add)
	return out
}

// walkSubqueryDangerousFuncs 递归遍历子查询并收集 dangerous_functions（带深度上限保护）
func walkSubqueryDangerousFuncs(subqueries []SubqueryInfo, depth int, add func([]string)) {
	if depth >= maxSubqueryDepth {
		return
	}
	for _, sq := range subqueries {
		if sq.Select == nil {
			continue
		}
		add(sq.Select.DangerousFunctions)
		if len(sq.Select.Subqueries) > 0 {
			walkSubqueryDangerousFuncs(sq.Select.Subqueries, depth+1, add)
		}
	}
}

// checkSelectLockOption 递归收集并检查 SELECT 及子查询中的加锁读选项
func checkSelectLockOption(r *CheckerResult, rule *RuleItem, top string, subqueries []SubqueryInfo) {
	if rule == nil {
		return
	}
	opts := collectLockOptions(top, subqueries)
	for _, opt := range opts {
		r.Parse(rule, opt, "")
	}
}

// collectLockOptions 递归收集有效加锁读选项（小写、过滤 "" 与 "none"、保序去重）
func collectLockOptions(top string, subqueries []SubqueryInfo) []string {
	seen := make(map[string]struct{})
	out := make([]string, 0)
	add := func(opt string) {
		norm := strings.ToLower(strings.TrimSpace(opt))
		if norm == "" || norm == "none" {
			return
		}
		if _, ok := seen[norm]; ok {
			return
		}
		seen[norm] = struct{}{}
		out = append(out, norm)
	}
	add(top)
	walkSubqueryLockOptions(subqueries, 0, add)
	return out
}

// walkSubqueryLockOptions 递归遍历子查询并收集 lock_option（带深度上限保护）
func walkSubqueryLockOptions(subqueries []SubqueryInfo, depth int, add func(string)) {
	if depth >= maxSubqueryDepth {
		return
	}
	for _, sq := range subqueries {
		if sq.Select == nil {
			continue
		}
		add(sq.Select.LockOption)
		if len(sq.Select.Subqueries) > 0 {
			walkSubqueryLockOptions(sq.Select.Subqueries, depth+1, add)
		}
	}
}

// checkDeleteWithRule 按指定 DmlRule 检查 DELETE / DELETE_MULTI 语句
func (c DeleteResult) checkWithRule(rule DmlRule) *CheckerResult {
	r := &CheckerResult{ObjName: dmlOuterObjName(c.TableName, c.Tables)}
	checkDMLOuterWhere(r, rule.DmlNotHasWhere, c.HasWhere, c.Limit)
	checkDMLSubquery(r, rule.DmlSubqueryNotHasWhere, c.Subqueries)
	checkDangerousFunctions(r, rule.DmlDangerousFunctions, nil, c.Subqueries)
	checkSelectLockOption(r, rule.DmlSelectLockOption, "", c.Subqueries)
	return r
}

// checkUpdateWithRule 按指定 DmlRule 检查 UPDATE / UPDATE_MULTI 语句
func (c UpdateResult) checkWithRule(rule DmlRule) *CheckerResult {
	r := &CheckerResult{ObjName: dmlOuterObjName(c.TableName, c.Tables)}
	checkDMLOuterWhere(r, rule.DmlNotHasWhere, c.HasWhere, c.Limit)
	checkDMLSubquery(r, rule.DmlSubqueryNotHasWhere, c.Subqueries)
	checkDangerousFunctions(r, rule.DmlDangerousFunctions, nil, c.Subqueries)
	checkSelectLockOption(r, rule.DmlSelectLockOption, "", c.Subqueries)
	return r
}

// checkInsertWithRule 按指定 DmlRule 检查 INSERT / REPLACE / INSERT_SELECT / REPLACE_SELECT 语句
func (c InsertResult) checkWithRule(rule DmlRule) *CheckerResult {
	r := &CheckerResult{ObjName: c.TableName}
	checkDMLSubquery(r, rule.DmlSubqueryNotHasWhere, c.Subqueries)
	if c.Command == SQLTypeInsertSelect || c.Command == SQLTypeReplaceSelect {
		checkDMLInsertSelectStar(r, rule.DmlInsertSelectStar, c.Subqueries)
	}
	checkDangerousFunctions(r, rule.DmlDangerousFunctions, nil, c.Subqueries)
	checkSelectLockOption(r, rule.DmlSelectLockOption, "", c.Subqueries)
	return r
}

// checkSelectWithRule 按指定 DmlRule 检查 SELECT 语句（仅执行 INTO OUTFILE、危险函数与加锁读检查）
func (c SelectResult) checkWithRule(rule DmlRule) *CheckerResult {
	r := &CheckerResult{}
	checkSelectIntoOutfile(r, rule.SelectIntoOutfile, c.IntoTarget)
	checkDangerousFunctions(r, rule.DmlDangerousFunctions, c.DangerousFunctions, c.Subqueries)
	checkSelectLockOption(r, rule.DmlSelectLockOption, c.LockOption, c.Subqueries)
	return r
}

// Checker 检查 MySQL DELETE / DELETE_MULTI 语句
func (c DeleteResult) Checker(mysqlVersion string) *CheckerResult {
	return c.checkWithRule(R.DmlRule)
}

// SpiderChecker 检查 Spider DELETE / DELETE_MULTI 语句
func (c DeleteResult) SpiderChecker(mysqlVersion string) *CheckerResult {
	return c.checkWithRule(SR.DmlRule)
}

// Checker 检查 MySQL UPDATE / UPDATE_MULTI 语句
func (c UpdateResult) Checker(mysqlVersion string) *CheckerResult {
	return c.checkWithRule(R.DmlRule)
}

// SpiderChecker 检查 Spider UPDATE / UPDATE_MULTI 语句
func (c UpdateResult) SpiderChecker(mysqlVersion string) *CheckerResult {
	return c.checkWithRule(SR.DmlRule)
}

// Checker 检查 MySQL INSERT / REPLACE / INSERT_SELECT / REPLACE_SELECT 语句
func (c InsertResult) Checker(mysqlVersion string) *CheckerResult {
	return c.checkWithRule(R.DmlRule)
}

// SpiderChecker 检查 Spider INSERT / REPLACE / INSERT_SELECT / REPLACE_SELECT 语句
func (c InsertResult) SpiderChecker(mysqlVersion string) *CheckerResult {
	return c.checkWithRule(SR.DmlRule)
}

// Checker 检查 MySQL SELECT 语句
func (c SelectResult) Checker(mysqlVersion string) *CheckerResult {
	return c.checkWithRule(R.DmlRule)
}

// SpiderChecker 检查 Spider SELECT 语句
func (c SelectResult) SpiderChecker(mysqlVersion string) *CheckerResult {
	return c.checkWithRule(SR.DmlRule)
}
