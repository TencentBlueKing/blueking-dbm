/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package handler

import (
	"context"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/gin-gonic/gin"

	"dbm-services/common/go-pubpkg/bkrepo"
	"dbm-services/common/go-pubpkg/errno"
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mysql/db-simulation/app/config"
	"dbm-services/mysql/db-simulation/app/rewrite"
	"dbm-services/mysql/db-simulation/app/tmysqlver"
	"dbm-services/mysql/db-simulation/pkg/util"
)

const (
	rewriteTimeout               = 5 * time.Minute
	rewriteResponseHeaderTimeout = 30 * time.Second
)

// SQLRewriteHandler SQL 文件改写 handler。
type SQLRewriteHandler struct {
	BaseHandler
}

// RegisterRouter 注册 /syntax/rewrite/* 路由
func (s *SQLRewriteHandler) RegisterRouter(engine *gin.Engine) {
	engine.POST("/syntax/rewrite/file", s.RewriteSQLFile)
}

// RewriteSQLFileParam 文件改写请求参数。sql_file 是纯文件名，不是本地路径。
// Version 为可选的源实例版本字符串（如 "MySQL-8.0"、"8.0.28"），映射后传给 tmysqlparse --mysql-version。
type RewriteSQLFileParam struct {
	BkRepoBasePath string `json:"bk_repo_base_path" binding:"required"`
	SQLFile        string `json:"sql_file" binding:"required"`
	UploadPath     string `json:"upload_path"`
	UploadFileName string `json:"upload_file_name"`
	Version        string `json:"version"`
	DryRun         bool   `json:"dry_run"`
}

var (
	rewriteClientOnce sync.Once
	rewriteClient     *bkrepo.BkRepoClient
)

func newRewriteHTTPClient() *http.Client {
	var transport http.RoundTripper = http.DefaultTransport
	if dt, ok := http.DefaultTransport.(*http.Transport); ok {
		cloned := dt.Clone()
		cloned.ResponseHeaderTimeout = rewriteResponseHeaderTimeout
		transport = cloned
	}
	return &http.Client{
		Transport: transport,
		Timeout:   rewriteTimeout,
	}
}

// getRewriteBkRepoClient 懒加载 bkrepo 客户端单例，不持有请求态数据。
func getRewriteBkRepoClient() *bkrepo.BkRepoClient {
	rewriteClientOnce.Do(func() {
		rewriteClient = &bkrepo.BkRepoClient{
			Client:          newRewriteHTTPClient(),
			BkRepoProject:   config.GAppConfig.BkRepo.Project,
			BkRepoPubBucket: config.GAppConfig.BkRepo.PublicBucket,
			BkRepoUser:      config.GAppConfig.BkRepo.User,
			BkRepoPwd:       config.GAppConfig.BkRepo.Pwd,
			BkRepoEndpoint:  config.GAppConfig.BkRepo.EndPointUrl,
		}
	})
	return rewriteClient
}

// RewriteSQLFile 下载 SQL 文件、改写、检查语法、上传制品库，并返回改写信息。
// handler 只做参数校验、临时目录与响应编排，业务逻辑在 app/rewrite。
func (s *SQLRewriteHandler) RewriteSQLFile(c *gin.Context) {
	var param RewriteSQLFileParam
	if err := s.Prepare(c, &param); err != nil {
		logger.Error("RewriteSQLFile prepare failed: %s", err.Error())
		return
	}
	if err := util.ValidateSQLFileName(param.SQLFile); err != nil {
		s.SendResponse(c, errno.ErrInputParameter.Add(err.Error()), nil)
		return
	}
	if err := util.ValidateBkRepoPath(param.BkRepoBasePath); err != nil {
		s.SendResponse(c, errno.ErrInputParameter.Add(err.Error()), nil)
		return
	}

	uploadPath := param.UploadPath
	if uploadPath == "" {
		uploadPath = param.BkRepoBasePath
	}
	if err := util.ValidateBkRepoPath(uploadPath); err != nil {
		s.SendResponse(c, errno.ErrInputParameter.Add(err.Error()), nil)
		return
	}
	uploadFileName := param.UploadFileName
	if uploadFileName == "" {
		uploadFileName = strings.TrimSuffix(param.SQLFile, filepath.Ext(param.SQLFile)) + "_rewritten.sql"
	}
	if err := util.ValidateSQLFileName(uploadFileName); err != nil {
		s.SendResponse(c, errno.ErrInputParameter.Add(err.Error()), nil)
		return
	}

	// 每个请求独立临时目录，避免并发请求共用目录。
	tmpDir, err := os.MkdirTemp(workdir, "sql-rewrite-")
	if err != nil {
		s.SendResponse(c, err, nil)
		return
	}
	defer func() {
		if rmErr := os.RemoveAll(tmpDir); rmErr != nil {
			logger.Warn("remove tmp dir %s failed: %s", tmpDir, rmErr.Error())
		}
	}()

	version := ""
	if v := strings.TrimSpace(param.Version); v != "" {
		if rebuilt := tmysqlver.Rebuild([]string{v}); len(rebuilt) > 0 {
			version = rebuilt[0]
		}
	}

	ctx, cancel := context.WithTimeout(c.Request.Context(), rewriteTimeout)
	defer cancel()
	spec := rewrite.Spec{
		BasePath:       param.BkRepoBasePath,
		SQLFile:        param.SQLFile,
		UploadPath:     uploadPath,
		UploadFileName: uploadFileName,
		Version:        version,
		Workdir:        tmpDir,
		ParserBin:      tmysqlParserBin,
		DryRun:         param.DryRun,
		Client:         getRewriteBkRepoClient(),
	}
	res, err := rewrite.Run(ctx, spec)
	// 失败时 data 仍返回完整结果，便于排查改写统计与语法错误明细。
	s.SendResponse(c, err, &res)
}
