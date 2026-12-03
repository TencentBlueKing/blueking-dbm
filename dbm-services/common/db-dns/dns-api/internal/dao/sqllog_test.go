package dao

import (
	"testing"
	"time"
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

func ptrInt64(i int64) *int64 {
	return &i
}
