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
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"

	"github.com/samber/lo"

	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mysql/db-simulation/app/syntax/injectrule"
)

// DoInjectCheck 对本地 SQL 文件执行 tmysqlparse，并做静态注入启发式检测。
func (tf *TmysqlParseFile) DoInjectCheck(version string, judgeSubqueryDiffTable bool) (InjectCheckResult, error) {
	tf.result = make(map[string]*CheckInfo)
	tf.tmpWorkdir = tf.BaseWorkdir
	tf.mu = sync.Mutex{}

	if !tf.IsLocalFile {
		if err := tf.Init(); err != nil {
			logger.Error("Do init failed %s", err.Error())
			return InjectCheckResult{}, err
		}
		if err := tf.Downloadfile(); err != nil {
			logger.Error("failed to download sql file from the product library %s", err.Error())
			return InjectCheckResult{}, err
		}
	}

	executedSqlFileChan := make(chan string, len(tf.uniqueFileNames()))
	var execErr error
	go func() {
		execErr = tf.Execute(executedSqlFileChan, version)
		if execErr != nil {
			logger.Error("failed to execute tmysqlparse: %s", execErr.Error())
		}
		close(executedSqlFileChan)
	}()

	var lines []InjectParseLine
	for fileName := range executedSqlFileChan {
		items, perr := tf.parseInjectLines(fileName, version)
		if perr != nil {
			return InjectCheckResult{}, perr
		}
		lines = append(lines, items...)
	}
	if execErr != nil {
		return InjectCheckResult{}, execErr
	}
	for _, line := range lines {
		if line.ErrorCode != 0 {
			msg := line.ErrorMsg
			if msg == "" {
				msg = fmt.Sprintf("sql syntax error, error_code=%d", line.ErrorCode)
			}
			return InjectCheckResult{}, fmt.Errorf("%s", msg)
		}
	}
	return EvaluateInjectRules(lines, judgeSubqueryDiffTable), nil
}

// parseInjectLines 逐行读取 tmysqlparse NDJSON，反序列化为 InjectParseLine。
func (t *TmysqlParse) parseInjectLines(inputFileName, mysqlVersion string) (queries []InjectParseLine, err error) {
	filePath := t.getAbsOutputFilePath(inputFileName, mysqlVersion)
	cleanPath := filepath.Clean(filePath)
	baseDir := filepath.Clean(t.tmpWorkdir)
	if t.tmpWorkdir == "" {
		baseDir = filepath.Clean(t.BaseWorkdir)
	}
	if !strings.HasPrefix(cleanPath, baseDir+string(filepath.Separator)) && cleanPath != baseDir {
		logger.Error("attempted path traversal attack: %s", cleanPath)
		return nil, fmt.Errorf("invalid file path")
	}
	fi, errx := os.Stat(cleanPath)
	if errx != nil {
		logger.Error("file stat failed: %s", errx.Error())
		return nil, errx
	}
	if fi.IsDir() {
		logger.Error("path is directory: %s", cleanPath)
		return nil, fmt.Errorf("invalid file type")
	}

	f, err := os.OpenFile(cleanPath, os.O_RDONLY, 0400)
	if err != nil {
		logger.Error("open file failed: %s", err.Error())
		return nil, err
	}
	defer f.Close()

	reader := bufio.NewReader(f)
	for {
		line, errx := reader.ReadBytes(byte('\n'))
		if errx != nil {
			if errx == io.EOF {
				if len(line) > 0 {
					item, uerr := unmarshalInjectLine(line)
					if uerr != nil {
						return nil, uerr
					}
					if shouldKeepInjectLine(item) {
						queries = append(queries, item)
					}
				}
				break
			}
			logger.Error("read Line Error %s", errx.Error())
			return nil, errx
		}
		if len(line) == 1 && line[0] == byte('\n') {
			continue
		}
		item, uerr := unmarshalInjectLine(line)
		if uerr != nil {
			return nil, uerr
		}
		if shouldKeepInjectLine(item) {
			queries = append(queries, item)
		}
	}
	return queries, nil
}

func unmarshalInjectLine(line []byte) (InjectParseLine, error) {
	var baseRes InjectParseLine
	if err := json.Unmarshal(line, &baseRes); err != nil {
		logger.Error("json unmarshal line:%s failed %s", string(line), err.Error())
		return baseRes, err
	}
	return baseRes, nil
}

// shouldKeepInjectLine 过滤仅含版本元信息、无 command 的尾行
func shouldKeepInjectLine(item InjectParseLine) bool {
	if item.ErrorCode != 0 {
		return true
	}
	return lo.IsNotEmpty(item.Command)
}

// isIntoFileTarget 判断 into_target 是否为文件写出目标（outfile / dumpfile）。
func isIntoFileTarget(target string) bool {
	return strings.EqualFold(target, "outfile") || strings.EqualFold(target, "dumpfile")
}

// injectRollupFlags 用于在递归遍历子查询时上卷注入检测所需的结构化标志。
type injectRollupFlags struct {
	hasUnion       bool
	intoTarget     string
	hasOrTautology bool
	dangerousFns   []string
	seenFns        map[string]struct{}
}

// addDangerousFns 将危险函数名标准化为小写并保序去重合并。
func (f *injectRollupFlags) addDangerousFns(fns []string) {
	for _, fn := range fns {
		norm := strings.ToLower(strings.TrimSpace(fn))
		if norm == "" {
			continue
		}
		if _, ok := f.seenFns[norm]; ok {
			continue
		}
		f.seenFns[norm] = struct{}{}
		f.dangerousFns = append(f.dangerousFns, norm)
	}
}

// mergeIntoTarget 合并 INTO 目标，优先保留文件写出目标（outfile/dumpfile）。
func (f *injectRollupFlags) mergeIntoTarget(target string) {
	trimmed := strings.TrimSpace(target)
	if trimmed == "" {
		return
	}
	if isIntoFileTarget(trimmed) {
		f.intoTarget = strings.ToLower(trimmed)
		return
	}
	if f.intoTarget == "" {
		f.intoTarget = strings.ToLower(trimmed)
	}
}

// rollupSubqueryInjectFlags 递归聚合子查询中的注入特征标志（带 maxSubqueryDepth 与 nil 防护）。
func rollupSubqueryInjectFlags(subqueries []SubqueryInfo, depth int, flags *injectRollupFlags) {
	if depth >= maxSubqueryDepth {
		return
	}
	for _, sq := range subqueries {
		if sq.Select == nil {
			continue
		}
		if sq.Select.Union != nil && sq.Select.Union.Present {
			flags.hasUnion = true
		}
		flags.addDangerousFns(sq.Select.DangerousFunctions)
		flags.mergeIntoTarget(sq.Select.IntoTarget)
		if sq.Select.PredicateFeatures != nil &&
			sq.Select.PredicateFeatures.HasOr &&
			sq.Select.PredicateFeatures.HasTautology {
			flags.hasOrTautology = true
		}
		if len(sq.Select.Subqueries) > 0 {
			rollupSubqueryInjectFlags(sq.Select.Subqueries, depth+1, flags)
		}
	}
}

// toInjectRuleLine 将 InjectParseLine 转换为 injectrule.ParseLine。
// 递归聚合自身及 Subqueries（带 maxSubqueryDepth 防护）中的结构化注入标志，
// 仅当 PredicateFeatures 同时满足 HasOr && HasTautology 时置位 HasOrTautology；
// 并通过 collectAllBaseTableRefs 提取去重、过滤非基表（derived/空占位/dual）后的表引用。
func toInjectRuleLine(line InjectParseLine) injectrule.ParseLine {
	flags := &injectRollupFlags{
		hasUnion: line.Union != nil && line.Union.Present,
		hasOrTautology: line.PredicateFeatures != nil &&
			line.PredicateFeatures.HasOr &&
			line.PredicateFeatures.HasTautology,
		seenFns: make(map[string]struct{}),
	}
	flags.addDangerousFns(line.DangerousFunctions)
	flags.mergeIntoTarget(line.IntoTarget)
	if len(line.Subqueries) > 0 {
		rollupSubqueryInjectFlags(line.Subqueries, 0, flags)
	}

	baseRefs := collectAllBaseTableRefs(
		line.AllTableReferences,
		line.TableReferences,
		line.Tables,
		line.Subqueries,
		"",
	)
	refs := make([]injectrule.TableReference, 0, len(baseRefs))
	for _, r := range baseRefs {
		refs = append(refs, injectrule.TableReference{
			DbName:    r.DbName,
			TableName: r.TableName,
		})
	}

	return injectrule.ParseLine{
		Command:            line.Command,
		QueryString:        line.QueryString,
		HasSubQuery:        line.HasSubQuery,
		TableReferences:    refs,
		HasUnion:           flags.hasUnion,
		DangerousFunctions: flags.dangerousFns,
		IntoTarget:         flags.intoTarget,
		HasComments:        line.HasComments,
		HasOrTautology:     flags.hasOrTautology,
	}
}

// EvaluateInjectRules 对解析结果做静态注入启发式判定。
func EvaluateInjectRules(lines []InjectParseLine, judgeSubqueryDiffTable bool) InjectCheckResult {
	ruleLines := make([]injectrule.ParseLine, 0, len(lines))
	for _, line := range lines {
		ruleLines = append(ruleLines, toInjectRuleLine(line))
	}
	got := injectrule.Evaluate(ruleLines, judgeSubqueryDiffTable)
	return InjectCheckResult{
		IsInject: got.IsInject,
		Reason:   got.Reason,
	}
}
