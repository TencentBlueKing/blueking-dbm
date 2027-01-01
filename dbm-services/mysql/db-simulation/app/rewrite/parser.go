/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package rewrite

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

// parsedLine 与 app/syntax.ParseLineQueryBase 的 NDJSON 字段对齐，只取本功能需要的字段。
// 不直接 import app/syntax，避免把规则加载与 DB 初始化的副作用带进纯函数包。
type parsedLine struct {
	Command     string  `json:"command"`
	Line        int64   `json:"line"`
	ErrorLine   int64   `json:"error_line"`
	QueryString string  `json:"query_string"`
	TableName   string  `json:"table_name"`
	ShardKey    *string `json:"shard_key"`
	ErrorCode   int     `json:"error_code"`
	ErrorMsg    string  `json:"error_msg"`
}

// maxQueryLength 保证语法错误明细里的 query_string 不会被 --print-query-length 截断。
func maxQueryLength(fileSize int) int {
	if n := fileSize * 2; n > 1<<20 {
		return n
	}
	return 1 << 20
}

// parserArgs 构造 tmysqlparse 的参数数组，文件名只作为参数值传递，不拼进 shell。
// version 非空时追加 --mysql-version，避免高版本语法/排序规则按默认低版本解析失败。
func parserArgs(sqlFile, outPath, version string, qlen int, withRewrite bool) []string {
	args := []string{
		"--sql-file=" + sqlFile,
		"--output-path=" + outPath,
		"--output-format=JSON_LINE_PER_OBJECT",
		"--print-query-mode=2",
		fmt.Sprintf("--print-query-length=%d", qlen),
	}
	if version != "" {
		args = append(args, "--mysql-version="+version)
	}
	if withRewrite {
		args = append(args, "--output-rewrite-sql")
	}
	return args
}

// runParser 执行一次解析。withRewrite 为真时同时生成 <stem>_rewrite.sql 单文件。
func runParser(ctx context.Context, bin, sqlFile, outPath, version string, qlen int, withRewrite bool) error {
	out, err := exec.CommandContext(ctx, bin, parserArgs(sqlFile, outPath, version, qlen, withRewrite)...).CombinedOutput()
	if err != nil {
		return fmt.Errorf("run tmysqlparse failed: %w: %s", err, strings.TrimSpace(string(out)))
	}
	return nil
}

// readParseLines 逐行读 NDJSON。末行只有版本元信息，command 与 error_code 都为空，跳过；
// 缺 command 但带 error_code 的错误行必须保留，否则语法错误会被静默吞掉。
func readParseLines(path string) ([]parsedLine, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()

	reader := bufio.NewReaderSize(f, 64*1024)
	lines := make([]parsedLine, 0)
	for {
		line, readErr := reader.ReadBytes('\n')
		if readErr != nil && !errors.Is(readErr, io.EOF) {
			return nil, readErr
		}
		raw := bytes.TrimSpace(line)
		if len(raw) > 0 {
			var p parsedLine
			if err := json.Unmarshal(raw, &p); err != nil {
				return nil, fmt.Errorf("decode parse line failed: %w", err)
			}
			if p.Command != "" || p.ErrorCode != 0 {
				lines = append(lines, p)
			}
		}
		if errors.Is(readErr, io.EOF) {
			break
		}
	}
	return lines, nil
}

// probeCapability 确认容器内的 tmysqlparse 支持单文件改写输出。
// 旧版 --output-rewrite-sql 只生成每表一个改写块，必须由调用方自行拼接；
// 现有流程直接消费单文件产物，因此要按 help 里的新语义串判定，不能只看选项名。
func probeCapability(ctx context.Context, bin string) error {
	out, err := exec.CommandContext(ctx, bin, "--help").CombinedOutput()
	if err != nil {
		return fmt.Errorf("probe tmysqlparse failed: %w: %s", err, strings.TrimSpace(string(out)))
	}
	if !bytes.Contains(out, []byte("Generate <input>_rewrite.sql")) {
		return fmt.Errorf("tmysqlparse %s lacks single-file --output-rewrite-sql, upgrade required", bin)
	}
	return nil
}

// rewriteFilePath 由 --sql-file 推导单文件改写产物路径。
// tmysqlparse 把 <stem>_rewrite.sql 放在输入文件同目录，与 --output-path 无关。
func rewriteFilePath(sqlFile string) string {
	stem := strings.TrimSuffix(filepath.Base(sqlFile), filepath.Ext(sqlFile))
	return filepath.Join(filepath.Dir(sqlFile), stem+"_rewrite.sql")
}

// syntaxFailures 收集 NDJSON 里的解析错误，源解析与改写后复检共用同一套判定。
// tmysqlparse 遇到语法错会停止解析后续语句，错误明细是唯一可信的诊断来源。
func syntaxFailures(lines []parsedLine) []SyntaxFailure {
	failures := make([]SyntaxFailure, 0)
	for _, p := range lines {
		if p.ErrorCode == 0 {
			continue
		}
		line := p.ErrorLine
		if line == 0 {
			line = p.Line
		}
		failures = append(failures, SyntaxFailure{
			Line:      line,
			ErrorCode: p.ErrorCode,
			ErrorMsg:  p.ErrorMsg,
			SQLText:   p.QueryString,
		})
	}
	return failures
}

// verifySyntax 对改写后的文件再解析一次，断言语句数、建表数一致且逐行无错误码。
func verifySyntax(ctx context.Context, bin, sqlFile, outPath, version string, qlen, wantLines, wantCreates int) (SyntaxResult, error) {
	result := SyntaxResult{Failures: make([]SyntaxFailure, 0)}
	if err := runParser(ctx, bin, sqlFile, outPath, version, qlen, false); err != nil {
		return result, err
	}
	lines, err := readParseLines(outPath)
	if err != nil {
		return result, err
	}
	result.Failures = syntaxFailures(lines)
	result.ParsedStatementCount = len(lines)
	result.Passed = len(result.Failures) == 0 && len(lines) == wantLines &&
		countCreateTables(lines) == wantCreates
	return result, nil
}

// countCreateTables 统计 NDJSON 中的建表语句数。
func countCreateTables(lines []parsedLine) int {
	n := 0
	for _, p := range lines {
		if p.Command == createTableCommand {
			n++
		}
	}
	return n
}

// tableInfos 由源解析结果生成响应里的建表清单。
// 单文件改写由 tmysqlparse 完成，推导出 shard_key 的表才会被改写。
func tableInfos(lines []parsedLine) []TableInfo {
	tables := make([]TableInfo, 0)
	for _, p := range lines {
		if p.Command != createTableCommand {
			continue
		}
		tables = append(tables, TableInfo{
			TableName: p.TableName,
			Line:      p.Line,
			ShardKey:  p.ShardKey,
			Changed:   p.ShardKey != nil,
		})
	}
	return tables
}
