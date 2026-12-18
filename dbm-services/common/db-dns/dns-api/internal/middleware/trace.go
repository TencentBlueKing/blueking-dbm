package middleware

import (
	"bk-dnsapi/pkg/logger"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"go.opentelemetry.io/otel/trace"
)

const (
	// TraceIDKey 存放在 gin.Context 中的 trace id 的 key
	TraceIDKey = "trace_id"
	// TraceIDHeader 请求与响应中携带 trace id 的 header
	TraceIDHeader = "X-Trace-Id"
	// RequestIDHeader 上游可能使用的请求 id header，兼容透传
	RequestIDHeader = "X-Request-Id"
)

// TraceID 获取本次请求的 trace id，取不到返回空字符串
func TraceID(c *gin.Context) string {
	if c == nil {
		return ""
	}
	if v, ok := c.Get(TraceIDKey); ok {
		if s, ok := v.(string); ok {
			return s
		}
	}
	return ""
}

// RequestLogger 为每个请求生成/透传 trace id，并把请求开始、结束(含耗时)记录到日志。
// 需要在 otelgin 中间件之后注册，这样能复用 otel 生成的 trace id。
func RequestLogger() gin.HandlerFunc {
	return func(c *gin.Context) {
		start := time.Now()
		traceID := resolveTraceID(c)
		c.Set(TraceIDKey, traceID)
		// 同时放进 request context，dao 层的 SQL 日志据此带上 trace id
		c.Request = c.Request.WithContext(logger.WithTraceID(c.Request.Context(), traceID))
		// 先写响应头，即使后续 handler panic 客户端也能拿到 trace id 定位日志
		c.Header(TraceIDHeader, traceID)

		method := c.Request.Method
		path := c.Request.URL.Path
		query := sanitize(c.Request.URL.RawQuery)
		logger.Info("http request start. trace_id[%s], method[%s], path[%s], query[%s], client_ip[%s]",
			traceID, method, path, query, c.ClientIP())

		c.Next()

		logger.Info("http request end. trace_id[%s], method[%s], path[%s], route[%s], query[%s], status[%d], cost[%s]",
			traceID, method, path, c.FullPath(), query, c.Writer.Status(), time.Since(start))
	}
}

// resolveTraceID 优先透传上游传入的 trace id，其次使用 otel span 的 trace id，最后本地生成
func resolveTraceID(c *gin.Context) string {
	for _, h := range []string{TraceIDHeader, RequestIDHeader} {
		if id := normalizeTraceID(c.GetHeader(h)); id != "" {
			return id
		}
	}
	if span := trace.SpanFromContext(c.Request.Context()); span != nil {
		if sc := span.SpanContext(); sc.IsValid() {
			if id := normalizeTraceID(sc.TraceID().String()); id != "" {
				return id
			}
		}
	}
	return newTraceID()
}

// normalizeTraceID 只接受 1~64 位字母、数字、'-'、'_'、'.'，避免不可信输入污染日志
func normalizeTraceID(s string) string {
	s = strings.TrimSpace(s)
	if s == "" || len(s) > 64 {
		return ""
	}
	for i := 0; i < len(s); i++ {
		ch := s[i]
		ok := (ch >= '0' && ch <= '9') || (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') ||
			ch == '-' || ch == '_' || ch == '.'
		if !ok {
			return ""
		}
	}
	return s
}

// newTraceID 生成 32 位十六进制 trace id
func newTraceID() string {
	b := make([]byte, 16)
	if _, err := rand.Read(b); err != nil {
		return fmt.Sprintf("%d", time.Now().UnixNano())
	}
	return hex.EncodeToString(b)
}

// sanitize 去掉换行、制表符，避免日志被拆成多行
func sanitize(s string) string {
	return strings.NewReplacer("\r", " ", "\n", " ", "\t", " ").Replace(s)
}
