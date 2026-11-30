/*
TencentBlueKing is pleased to support the open source community by making
蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.

Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.

Licensed under the MIT License (the "License");
you may not use this file except in compliance with the License.

You may obtain a copy of the License at
https://opensource.org/licenses/MIT

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
*/

package middleware

import (
	"bytes"
	"dbm-services/common/go-pubpkg/apm/metric"
	"dbm-services/common/go-pubpkg/apm/trace"
	"io"
	dbslogger "k8s-dbs/logger"
	"log/slog"
	"net/http"

	"github.com/gin-gonic/gin"
	"go.opentelemetry.io/contrib/instrumentation/github.com/gin-gonic/gin/otelgin"
	"go.uber.org/zap"
)

// RegisterMiddleWare 注册认证、观测与业务中间件，必须早于路由注册。
func RegisterMiddleWare(engine *gin.Engine, verifier *GatewayJWTVerifier) {
	trace.Setup()
	registerMiddlewareWithDeps(engine, verifier, dbslogger.InitLogger(), metric.NewPrometheus(""), APIAuthMiddleware())
	slog.Info("Finish initial middleware...")
}

func registerMiddlewareWithDeps(
	engine *gin.Engine,
	verifier *GatewayJWTVerifier,
	logger *zap.Logger,
	prometheus *metric.Prometheus,
	iam gin.HandlerFunc,
) {
	engine.Use(AccessLogMiddleware(logger), SafeRecoveryMiddleware(logger))
	engine.Use(otelgin.Middleware("k8s_dbs"), prometheus.HandlerFunc())
	engine.Use(verifier.Middleware())
	engine.Use(LogMiddleware(logger), APIMetricsMiddleware(), iam)
	prometheus.SetMetricsPath(engine)
}

const maxReqBodySize = 8 * 1024 * 1024 // 8 MB，防止超大请求体导致 OOM

// ParseReqBody 获取请求消息体
func ParseReqBody(c *gin.Context) []byte {
	var reqBody []byte
	if c.Request.Body != nil {
		// 限制请求体大小，防止恶意/意外超大请求体耗尽内存
		c.Request.Body = http.MaxBytesReader(c.Writer, c.Request.Body, maxReqBodySize)
		// 复制一份请求体，因为 c.Request.Body 只能读取一次
		reqBodyBytes, err := io.ReadAll(c.Request.Body)
		if err != nil {
			slog.Warn("failed to read request body", "error", err)
			return nil
		}
		reqBody = reqBodyBytes
		// 恢复请求体，以便后续 handler 正常读取
		c.Request.Body = io.NopCloser(bytes.NewBuffer(reqBodyBytes))
	}
	return reqBody
}

// DbsResponseWriter 用于捕获 Gin 的响应内容
type DbsResponseWriter struct {
	gin.ResponseWriter
	body *bytes.Buffer
}

func (d *DbsResponseWriter) Write(b []byte) (int, error) {
	d.body.Write(b)                  // 捕获响应内容
	return d.ResponseWriter.Write(b) // 正常写入响应
}
