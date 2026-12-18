package dao

import (
	"bk-dnsapi/pkg/logger"
	"bk-dnsapi/pkg/logger/base"
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/jinzhu/gorm"
)

func TestFormatSQL(t *testing.T) {
	now := time.Date(2026, 12, 2, 16, 27, 14, 0, time.Local)
	cases := []struct {
		name  string
		query string
		vars  []interface{}
		want  string
	}{
		{
			name:  "no vars",
			query: "select count(*) from tb_dns_base",
			want:  "select count(*) from tb_dns_base",
		},
		{
			name:  "string var",
			query: "select * from tb_dns_base where domain_name = ?",
			vars:  []interface{}{"a.test.db."},
			want:  "select * from tb_dns_base where domain_name = 'a.test.db.'",
		},
		{
			name:  "like var keeps percent",
			query: "select * from tb_dns_base where domain_name like ?",
			vars:  []interface{}{"%5003.wdzykuafuzhan.7.qxzb.db%"},
			want:  "select * from tb_dns_base where domain_name like '%5003.wdzykuafuzhan.7.qxzb.db%'",
		},
		{
			name:  "int nil bool time",
			query: "insert into t (a, b, c, d, e) values (?, ?, ?, ?, ?)",
			vars:  []interface{}{20, nil, true, now, false},
			want:  "insert into t (a, b, c, d, e) values (20, NULL, 1, '2026-12-02 16:27:14', 0)",
		},
		{
			name:  "escape quote and backslash",
			query: "select * from t where manager = ?",
			vars:  []interface{}{`O'Rei\ly`},
			want:  `select * from t where manager = 'O\'Rei\\ly'`,
		},
		{
			name:  "placeholder more than vars",
			query: "select * from t where a = ? and b = ?",
			vars:  []interface{}{1},
			want:  "select * from t where a = 1 and b = ?",
		},
		{
			name:  "question mark inside quote is not replaced",
			query: "select * from t where remark = 'why?' and uid = ?",
			vars:  []interface{}{3},
			want:  "select * from t where remark = 'why?' and uid = 3",
		},
		{
			name:  "escaped single quote inside literal",
			query: "select * from t where remark = 'it''s ok' and uid = ?",
			vars:  []interface{}{4},
			want:  "select * from t where remark = 'it''s ok' and uid = 4",
		},
		{
			name:  "slice var is joined",
			query: "select * from t where domain_name in (?)",
			vars:  []interface{}{[]string{"a.test.db.", "b.test.db."}},
			want:  "select * from t where domain_name in ('a.test.db.','b.test.db.')",
		},
		{
			name:  "newline is compacted",
			query: "select *\nfrom tb_dns_base\n\twhere uid = ?",
			vars:  []interface{}{1},
			want:  "select * from tb_dns_base  where uid = 1",
		},
		{
			name:  "pointer var",
			query: "select * from t where domain_type = ?",
			vars:  []interface{}{ptrInt64(1)},
			want:  "select * from t where domain_type = 1",
		},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got := formatSQL(c.query, c.vars); got != c.want {
				t.Fatalf("formatSQL got [%s], want [%s]", got, c.want)
			}
		})
	}
}

func TestSQLLoggerPrint(t *testing.T) {
	l := NewSQLLogger()
	// 执行 SQL 的入参格式
	l.Print("sql", "/path/to/repo.go:82", 1200*time.Microsecond,
		"select * from tb_dns_base where uid = ?", []interface{}{1}, int64(1))
	// 写库失败的入参格式
	l.Print("log", "/path/to/repo.go:100", "duplicate entry")
	// 异常入参不应 panic
	l.Print()
	l.Print("sql")
}

func TestSQLLoggerWithTraceID(t *testing.T) {
	old := logger.DefaultLogger
	fl := &fakeLogger{}
	logger.InitLogger(fl)
	defer logger.InitLogger(old)

	(&sqlLogger{traceID: "trace-abc123"}).Print("sql", "/path/to/repo.go:82", time.Millisecond,
		"select * from tb_dns_base where uid = ?", []interface{}{1}, int64(1))
	if len(fl.logs) != 1 {
		t.Fatalf("logs = %d, want 1", len(fl.logs))
	}
	if !strings.Contains(fl.logs[0], "trace_id[trace-abc123]") {
		t.Errorf("log %q missing trace_id", fl.logs[0])
	}
	if !strings.Contains(fl.logs[0], "cost[1ms]") {
		t.Errorf("log %q missing cost", fl.logs[0])
	}

	// 写库失败分支同样带 trace id
	(&sqlLogger{traceID: "trace-abc123"}).Print("log", "/path/to/repo.go:100", "duplicate entry")
	if len(fl.logs) != 2 || !strings.Contains(fl.logs[1], "trace_id[trace-abc123]") {
		t.Errorf("error log should contain trace_id, got %#v", fl.logs)
	}
}

// fakeLogger 捕获日志输出，验证 SQL 日志内容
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

func TestDBUsesTraceLogger(t *testing.T) {
	root, err := gorm.Open("mysql", &fakeSQLCommon{})
	if err != nil {
		t.Fatalf("gorm.Open: %v", err)
	}
	root.LogMode(true)
	root.SetLogger(NewSQLLogger())
	oldDB := DnsDB
	DnsDB = root
	defer func() { DnsDB = oldDB }()

	oldLogger := logger.DefaultLogger
	fl := &fakeLogger{}
	logger.InitLogger(fl)
	defer logger.InitLogger(oldLogger)

	ctx := logger.WithTraceID(context.Background(), "trace-xyz")
	db := DB(ctx)
	if db == nil {
		t.Fatal("DB(ctx) returned nil")
	}
	if db == DnsDB {
		t.Fatal("DB(ctx) should return a new session, not the global DnsDB")
	}
	if err := db.Exec("update t set a = 1").Error; err != nil {
		t.Fatalf("exec failed: %v", err)
	}
	found := false
	for _, l := range fl.logs {
		if strings.Contains(l, "trace_id[trace-xyz]") && strings.Contains(l, "update t set a = 1") {
			found = true
		}
	}
	if !found {
		t.Errorf("sql log missing trace_id, logs: %#v", fl.logs)
	}

	// 全局 DnsDB 的 logger 不应被污染
	fl.logs = nil
	if err := DnsDB.Exec("delete from t").Error; err != nil {
		t.Fatalf("exec failed: %v", err)
	}
	for _, l := range fl.logs {
		if strings.Contains(l, "delete from t") && strings.Contains(l, "trace_id[trace-xyz]") {
			t.Errorf("global DnsDB logger should not carry per-request trace id: %q", l)
		}
	}
}

// fakeSQLCommon 满足 gorm.SQLCommon，仅用于验证会话 logger，不真正访问数据库
type fakeSQLCommon struct{}

func (f *fakeSQLCommon) Exec(query string, args ...interface{}) (sql.Result, error) {
	return fakeResult(0), nil
}
func (f *fakeSQLCommon) Prepare(query string) (*sql.Stmt, error) {
	return nil, errors.New("not supported")
}
func (f *fakeSQLCommon) Query(query string, args ...interface{}) (*sql.Rows, error) {
	return nil, errors.New("not supported")
}
func (f *fakeSQLCommon) QueryRow(query string, args ...interface{}) *sql.Row {
	return nil
}

type fakeResult int64

func (r fakeResult) LastInsertId() (int64, error) { return 0, nil }
func (r fakeResult) RowsAffected() (int64, error) { return int64(r), nil }

func ptrInt64(i int64) *int64 {
	return &i
}
