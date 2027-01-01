/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

// Package rewrite 把一份 mysqldump 表结构文件改写成带 shard key 注释的完整单文件。
// 完整改写由 tmysqlparse 的 --output-rewrite-sql 单文件输出完成，本包只做流程编排。
package rewrite

import "dbm-services/common/go-pubpkg/bkrepo"

// UploadStatus 是上传结果的密封状态，避免用多个 bool 拼出非法组合。
type UploadStatus string

// 上传结果的四种取值。unknown 表示无法确认服务端是否已经写入。
const (
	UploadSuccess UploadStatus = "success"
	UploadSkipped UploadStatus = "skipped"
	UploadFailed  UploadStatus = "failed"
	UploadUnknown UploadStatus = "unknown"
)

const createTableCommand = "create_table"

// Spec 是一次改写请求的全部输入。文件名与路径的有效性在 handler 边界校验。
// Version 为可选的 tmysqlparse --mysql-version 参数值，为空时不传。
type Spec struct {
	BasePath       string
	SQLFile        string
	UploadPath     string
	UploadFileName string
	Version        string
	Workdir        string
	ParserBin      string
	DryRun         bool
	Client         *bkrepo.BkRepoClient
}

// TableInfo 描述一张表的改写结果。ShardKey 为 nil 表示 tmysqlparse 推导不出分片列。
type TableInfo struct {
	TableName string  `json:"table_name"`
	Line      int64   `json:"line"`
	ShardKey  *string `json:"shard_key"`
	Changed   bool    `json:"changed"`
}

// SyntaxFailure 是解析器返回的单条语法错误。
type SyntaxFailure struct {
	Line      int64  `json:"line"`
	ErrorCode int    `json:"error_code"`
	ErrorMsg  string `json:"error_msg"`
	SQLText   string `json:"sql_text"`
}

// SyntaxResult 只表达语法可解析性，不含 Spider 建表规则告警。
type SyntaxResult struct {
	Passed               bool            `json:"passed"`
	ParsedStatementCount int             `json:"parsed_statement_count"`
	Failures             []SyntaxFailure `json:"failures"`
}

// UploadResult 是上传结果。unknown 时 FullPath 与 SHA256 仍然给出，供调用方反查。
type UploadResult struct {
	Status   UploadStatus `json:"status"`
	FullPath string       `json:"full_path"`
	SHA256   string       `json:"sha256"`
	Size     int64        `json:"size"`
	Message  string       `json:"message,omitempty"`
}

// Result 是一次改写的完整输出，由 Run 一次构造，handler 只负责序列化。
type Result struct {
	SourceFile       string       `json:"source_file"`
	SourceSHA256     string       `json:"source_sha256"`
	RewrittenFile    string       `json:"rewritten_file"`
	RewrittenSHA256  string       `json:"rewritten_sha256"`
	RewrittenSize    int64        `json:"rewritten_size"`
	StatementCount   int          `json:"statement_count"`
	CreateTableCount int          `json:"create_table_count"`
	DryRun           bool         `json:"dry_run"`
	Tables           []TableInfo  `json:"tables"`
	Syntax           SyntaxResult `json:"syntax"`
	Upload           UploadResult `json:"upload"`
}
