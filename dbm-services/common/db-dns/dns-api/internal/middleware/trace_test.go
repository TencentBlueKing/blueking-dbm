package middleware

import (
	"bk-dnsapi/pkg/logger"
	"bk-dnsapi/pkg/logger/base"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	"github.com/gin-gonic/gin"
)

// fakeLogger 捕获日志输出用于断言
type fakeLogger struct {
	mu   sync.Mutex
	logs []string
}

func (f *fakeLogger) ImpleLogger()                             {}
func (f *fakeLogger) Init()                                    {}
func (f *fakeLogger) Debug(format string, args ...interface{}) {}
func (f *fakeLogger) Info(format string, args ...interface{}) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.logs = append(f.logs, fmt.Sprintf(format, args...))
}
func (f *fakeLogger) Warn(format string, args ...interface{})  {}
func (f *fakeLogger) Error(format string, args ...interface{}) {}
func (f *fakeLogger) Fatal(format string, args ...interface{}) {}
func (f *fakeLogger) Panic(format string, args ...interface{}) {}
func (f *fakeLogger) WithFields(map[string]interface{}) base.ILogger {
	return f
}

func newTestEngine() *gin.Engine {
	gin.SetMode(gin.TestMode)
	e := gin.New()
	e.Use(RequestLogger())
	return e
}

func TestRequestLoggerGeneratesTraceIDAndCost(t *testing.T) {
	old := logger.DefaultLogger
	fl := &fakeLogger{}
	logger.InitLogger(fl)
	defer logger.InitLogger(old)

	e := newTestEngine()
	var gotTraceID, gotCtxTraceID string
	e.GET("/ping", func(c *gin.Context) {
		gotTraceID = TraceID(c)
		gotCtxTraceID = logger.TraceID(c.Request.Context())
		c.JSON(http.StatusOK, gin.H{"ok": true})
	})

	w := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodGet, "/ping?a=1", nil)
	e.ServeHTTP(w, req)

	if w.Code != http.StatusOK {
		t.Fatalf("status = %d, want 200", w.Code)
	}
	hdr := w.Header().Get(TraceIDHeader)
	if len(hdr) != 32 {
		t.Errorf("X-Trace-Id header = %q, want 32 hex chars", hdr)
	}
	if gotTraceID != hdr {
		t.Errorf("context trace id = %q, want header %q", gotTraceID, hdr)
	}
	if gotCtxTraceID != hdr {
		t.Errorf("request context trace id = %q, want header %q", gotCtxTraceID, hdr)
	}
	if len(fl.logs) != 2 {
		t.Fatalf("logs = %d, want 2 (start + end)", len(fl.logs))
	}
	end := fl.logs[1]
	for _, want := range []string{"http request end", "trace_id[", "method[GET]", "path[/ping]", "query[a=1]"} {
		if !strings.Contains(end, want) {
			t.Errorf("end log %q missing %q", end, want)
		}
	}
}

func TestRequestLoggerPassthroughTraceID(t *testing.T) {
	e := newTestEngine()
	var got string
	e.GET("/x", func(c *gin.Context) {
		got = TraceID(c)
		c.Status(http.StatusNoContent)
	})

	w := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodGet, "/x", nil)
	req.Header.Set(TraceIDHeader, "trace-abc123")
	e.ServeHTTP(w, req)

	if got != "trace-abc123" || w.Header().Get(TraceIDHeader) != "trace-abc123" {
		t.Errorf("trace id not passed through, got=%q header=%q", got, w.Header().Get(TraceIDHeader))
	}
}

func TestRequestLoggerGeneratesUniqueTraceID(t *testing.T) {
	e := newTestEngine()
	e.GET("/x", func(c *gin.Context) { c.Status(http.StatusOK) })
	ids := map[string]bool{}
	for i := 0; i < 5; i++ {
		w := httptest.NewRecorder()
		e.ServeHTTP(w, httptest.NewRequest(http.MethodGet, "/x", nil))
		id := w.Header().Get(TraceIDHeader)
		if ids[id] {
			t.Fatalf("duplicate trace id %q", id)
		}
		ids[id] = true
	}
}

func TestNormalizeTraceID(t *testing.T) {
	cases := []struct {
		in   string
		want string
	}{
		{"", ""},
		{"  abc123  ", "abc123"},
		{"a-b_c.1", "a-b_c.1"},
		{"bad id", ""},
		{"bad\nid", ""},
		{strings.Repeat("a", 65), ""},
		{strings.Repeat("a", 64), strings.Repeat("a", 64)},
	}
	for _, c := range cases {
		if got := normalizeTraceID(c.in); got != c.want {
			t.Errorf("normalizeTraceID(%q) = %q, want %q", c.in, got, c.want)
		}
	}
}
