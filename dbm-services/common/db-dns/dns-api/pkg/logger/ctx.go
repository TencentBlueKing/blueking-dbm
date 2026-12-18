package logger

import (
	"context"
	"fmt"
)

type traceIDKey struct{}

// WithTraceID 把 trace id 放入 context，用于在日志中把一次调用的所有记录串起来
func WithTraceID(ctx context.Context, traceID string) context.Context {
	if ctx == nil {
		ctx = context.Background()
	}
	return context.WithValue(ctx, traceIDKey{}, traceID)
}

// TraceID 从 context 取出 trace id，取不到返回空字符串
func TraceID(ctx context.Context) string {
	if ctx == nil {
		return ""
	}
	if v, ok := ctx.Value(traceIDKey{}).(string); ok {
		return v
	}
	return ""
}

// InfoCtx 带 trace id 输出 info 日志：context 中有 trace id 时在内容前追加 trace_id[...]
func InfoCtx(ctx context.Context, format string, args ...interface{}) {
	logWithTrace(ctx, DefaultLogger.Info, format, args...)
}

// ErrorCtx 带 trace id 输出 error 日志
func ErrorCtx(ctx context.Context, format string, args ...interface{}) {
	logWithTrace(ctx, DefaultLogger.Error, format, args...)
}

// DebugCtx 带 trace id 输出 debug 日志
func DebugCtx(ctx context.Context, format string, args ...interface{}) {
	logWithTrace(ctx, DefaultLogger.Debug, format, args...)
}

func logWithTrace(ctx context.Context, logf func(format string, args ...interface{}),
	format string, args ...interface{}) {
	id := TraceID(ctx)
	if id == "" {
		logf(format, args...)
		return
	}
	newArgs := make([]interface{}, 0, len(args)+1)
	newArgs = append(newArgs, id)
	newArgs = append(newArgs, args...)
	logf(fmt.Sprintf("trace_id[%%s] %s", format), newArgs...)
}
