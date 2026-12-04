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
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path"
	"path/filepath"
	"strings"

	"dbm-services/common/go-pubpkg/bkrepo"
	"dbm-services/common/go-pubpkg/errno"
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mysql/db-simulation/pkg/util"
)

const (
	parseOutName  = "dump.json"
	verifyOutName = "verify.json"
)

// Run 下载、改写、语法复检、上传，返回完整结果。
// 系统级失败返回普通 error；语法失败与上传失败返回 errno 类型，便于 handler 带出业务 code。
func Run(ctx context.Context, spec Spec) (Result, error) {
	if spec.UploadPath == "" {
		spec.UploadPath = spec.BasePath
	}
	fullPath := path.Join(spec.UploadPath, spec.UploadFileName)
	res := Result{
		SourceFile:    spec.SQLFile,
		RewrittenFile: spec.UploadFileName,
		DryRun:        spec.DryRun,
		Tables:        make([]TableInfo, 0),
		Syntax:        SyntaxResult{Failures: make([]SyntaxFailure, 0)},
	}

	if err := util.ValidateBkRepoPath(spec.BasePath); err != nil {
		return res, err
	}
	if err := util.ValidateBkRepoPath(spec.UploadPath); err != nil {
		return res, err
	}
	if err := util.ValidateSQLFileName(spec.SQLFile); err != nil {
		return res, err
	}
	localPath, err := util.SQLFilePath(spec.Workdir, spec.SQLFile)
	if err != nil {
		return res, err
	}
	rewrittenPath, err := util.SQLFilePath(spec.Workdir, spec.UploadFileName)
	if err != nil {
		return res, err
	}
	if err := probeCapability(ctx, spec.ParserBin); err != nil {
		return res, err
	}

	client := spec.Client
	if client == nil && !spec.DryRun {
		return res, fmt.Errorf("bkrepo client is required when dry_run is false")
	}
	if client != nil {
		if err := client.Download(spec.BasePath, spec.SQLFile, spec.Workdir); err != nil {
			return res, fmt.Errorf("download %s from bkrepo failed: %w", spec.SQLFile, err)
		}
	}

	src, err := os.ReadFile(localPath)
	if err != nil {
		return res, fmt.Errorf("read source sql file failed: %w", err)
	}
	res.SourceSHA256 = sha256Hex(src)
	qlen := maxQueryLength(len(src))

	parseOut := filepath.Join(spec.Workdir, parseOutName)
	if err := runParser(ctx, spec.ParserBin, localPath, parseOut, qlen, true); err != nil {
		return res, err
	}
	lines, err := readParseLines(parseOut)
	if err != nil {
		return res, err
	}
	// 源解析出错时 tmysqlparse 仍会生成空的改写文件，必须先拦下语法明细再消费它。
	if failures := syntaxFailures(lines); len(failures) > 0 {
		res.Syntax = SyntaxResult{
			Passed:               false,
			ParsedStatementCount: len(lines),
			Failures:             failures,
		}
		res.Upload = UploadResult{
			Status:   UploadFailed,
			FullPath: fullPath,
			Message:  "source sql syntax error, not rewritten or uploaded",
		}
		return res, errno.ErrInputParameter.Add("source sql syntax check failed")
	}
	res.StatementCount = len(lines)
	res.CreateTableCount = countCreateTables(lines)

	// tmysqlparse 直接产出完整单文件，非建表语句由解析器复制，不再自行拼接。
	rewritten, err := os.ReadFile(rewriteFilePath(localPath))
	if err != nil {
		return res, fmt.Errorf("read rewritten sql file failed: %w", err)
	}
	res.Tables = tableInfos(lines)
	res.RewrittenSHA256 = sha256Hex(rewritten)
	res.RewrittenSize = int64(len(rewritten))
	if err := os.WriteFile(rewrittenPath, rewritten, 0640); err != nil {
		return res, fmt.Errorf("write rewritten sql file failed: %w", err)
	}

	syntax, err := verifySyntax(ctx, spec.ParserBin, rewrittenPath,
		filepath.Join(spec.Workdir, verifyOutName), qlen, len(lines), res.CreateTableCount)
	if err != nil {
		return res, err
	}
	res.Syntax = syntax

	if !syntax.Passed {
		res.Upload = UploadResult{
			Status:   UploadFailed,
			FullPath: fullPath,
			SHA256:   res.RewrittenSHA256,
			Size:     res.RewrittenSize,
			Message:  "syntax check failed, not uploaded",
		}
		return res, errno.ErrInputParameter.Add("rewrite sql syntax check failed")
	}
	if spec.DryRun {
		res.Upload = UploadResult{
			Status:   UploadSkipped,
			FullPath: fullPath,
			SHA256:   res.RewrittenSHA256,
			Size:     res.RewrittenSize,
			Message:  "dry_run",
		}
		return res, nil
	}

	res.Upload = upload(client, spec, rewrittenPath, fullPath, res.RewrittenSHA256, res.RewrittenSize)
	switch res.Upload.Status {
	case UploadSuccess, UploadSkipped:
		return res, nil
	default:
		return res, errno.ErrInvokeAPI.Add(res.Upload.Message)
	}
}

// upload 先做 sha256 幂等预检，再上传并反查。无法证明服务端未写入时返回 unknown。
func upload(client *bkrepo.BkRepoClient, spec Spec, localPath, fullPath, digest string, size int64) UploadResult {
	base := UploadResult{FullPath: fullPath, SHA256: digest, Size: size}

	if info, err := client.QueryFileNodeInfo(spec.UploadPath, spec.UploadFileName); err == nil &&
		strings.EqualFold(info.Sha256, digest) {
		base.Status = UploadSkipped
		base.Message = "target already exists with identical sha256"
		return base
	}

	resp, err := client.Upload(localPath, spec.UploadFileName, spec.UploadPath)
	if err != nil {
		// 超时、网络中断、非 200 都无法证明服务端未写入，不能折叠成 failed。
		base.Status = UploadUnknown
		base.Message = fmt.Sprintf("upload result unknown: %v", err)
		logger.Warn("rewrite sql upload unknown: %s", err.Error())
		return base
	}
	if resp == nil || resp.Code != 0 {
		base.Status = UploadFailed
		if resp != nil {
			base.Message = fmt.Sprintf("bkrepo rejected upload: code=%d message=%s", resp.Code, resp.Message)
		} else {
			base.Message = "bkrepo returned empty upload response"
		}
		return base
	}

	// 上传响应只校验 data 是否畸形；是否真的写入以反查 sha256 为准。
	// full_path 统一用逻辑路径，不再被服务端返回的 FullPath 覆盖。
	if !json.Valid(resp.Data) {
		base.Status = UploadUnknown
		base.Message = "decode upload response failed: invalid data payload"
		return base
	}

	info, err := client.QueryFileNodeInfo(spec.UploadPath, spec.UploadFileName)
	if err != nil || !strings.EqualFold(info.Sha256, digest) {
		base.Status = UploadUnknown
		base.Message = "post-upload sha256 verification inconclusive"
		return base
	}
	base.Status = UploadSuccess
	return base
}

// sha256Hex 计算字节内容的 sha256，用于幂等预检与响应。
func sha256Hex(b []byte) string {
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:])
}
