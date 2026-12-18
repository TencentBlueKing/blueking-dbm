package logger

import (
	"bk-dnsapi/pkg/logger/base"
	"context"
	"fmt"
	"testing"
)

func TestTraceIDContext(t *testing.T) {
	if got := TraceID(context.Background()); got != "" {
		t.Fatalf("TraceID(background) = %q, want empty", got)
	}
	if got := TraceID(nil); got != "" {
		t.Fatalf("TraceID(nil) = %q, want empty", got)
	}
	if got := TraceID(WithTraceID(context.Background(), "abc123")); got != "abc123" {
		t.Fatalf("TraceID = %q, want abc123", got)
	}
	if got := TraceID(WithTraceID(nil, "ctxnil")); got != "ctxnil" {
		t.Fatalf("TraceID(WithTraceID(nil)) = %q, want ctxnil", got)
	}
}

func TestInfoCtxAddsTraceID(t *testing.T) {
	old := DefaultLogger
	fl := &fakeLogger{}
	InitLogger(fl)
	defer InitLogger(old)

	InfoCtx(context.Background(), "no trace %d", 1)
	InfoCtx(WithTraceID(context.Background(), "abc123"), "with trace %d", 2)
	ErrorCtx(WithTraceID(context.Background(), "abc123"), "err %s", "x")

	if len(fl.logs) != 3 {
		t.Fatalf("logs = %d, want 3", len(fl.logs))
	}
	if fl.logs[0] != "no trace 1" {
		t.Errorf("log[0] = %q", fl.logs[0])
	}
	if fl.logs[1] != "trace_id[abc123] with trace 2" {
		t.Errorf("log[1] = %q", fl.logs[1])
	}
	if fl.logs[2] != "trace_id[abc123] err x" {
		t.Errorf("log[2] = %q", fl.logs[2])
	}
}

type fakeLogger struct {
	logs []string
}

func (f *fakeLogger) ImpleLogger() {}
func (f *fakeLogger) Init()        {}
func (f *fakeLogger) Debug(format string, args ...interface{}) {
	f.logs = append(f.logs, fmt.Sprintf(format, args...))
}
func (f *fakeLogger) Info(format string, args ...interface{}) {
	f.logs = append(f.logs, fmt.Sprintf(format, args...))
}
func (f *fakeLogger) Warn(format string, args ...interface{}) {}
func (f *fakeLogger) Error(format string, args ...interface{}) {
	f.logs = append(f.logs, fmt.Sprintf(format, args...))
}
func (f *fakeLogger) Fatal(format string, args ...interface{}) {}
func (f *fakeLogger) Panic(format string, args ...interface{}) {}
func (f *fakeLogger) WithFields(map[string]interface{}) base.ILogger {
	return f
}
