package dao

import (
	"database/sql/driver"
	"fmt"
	"reflect"
	"strconv"
	"strings"
	"time"

	"bk-dnsapi/pkg/logger"
)

// sqlLogger 把 gorm 实际执行的 SQL 输出到应用日志。
// gorm 只在 logMode 为 detailed 时回调 Print，所以 InitDnsDB 中固定开启 LogMode，
// 是否输出由本实现决定（见 InitDnsDB 注释）
type sqlLogger struct {
	traceID string
}

// NewSQLLogger 构造 gorm 的 SQL 日志输出实现
func NewSQLLogger() *sqlLogger {
	return &sqlLogger{}
}

// NewSQLLoggerWithTrace 构造带 trace id 的 SQL 日志输出实现，日志中会带上 trace_id，
// 便于按一次接口调用追踪所有 SQL
func NewSQLLoggerWithTrace(traceID string) *sqlLogger {
	return &sqlLogger{traceID: traceID}
}

// Print 实现 gorm 的 logger 接口。values 由 gorm 传入：
// 执行 SQL 时为 ["sql", 调用位置, 耗时, 带占位符的 SQL, 参数列表, 影响行数]；
// 其它情况（如写库报错）为 ["log"|"error", 调用位置, error]
func (l *sqlLogger) Print(values ...interface{}) {
	if len(values) < 2 {
		return
	}
	level, _ := values[0].(string)
	source, _ := values[1].(string)
	if level != "sql" {
		logger.Error("gorm %s. source[%s], trace_id[%s], error[%v]", level, source, l.traceID, values[2:])
		return
	}
	if len(values) < 6 {
		return
	}
	query, _ := values[3].(string)
	vars, _ := values[4].([]interface{})
	cost, _ := values[2].(time.Duration)
	rows, _ := values[5].(int64)
	logger.Info("gorm sql. sql[%s], rows[%d], cost[%s], trace_id[%s], source[%s]",
		formatSQL(query, vars), rows, cost, l.traceID, source)
}

// formatSQL 把占位符替换成实际参数，得到可直接执行的 SQL 文本。
// 单引号内的 ? 不做替换；参数比占位符少时保留原占位符
func formatSQL(query string, vars []interface{}) string {
	if len(vars) == 0 {
		return compactSQL(query)
	}
	var b strings.Builder
	b.Grow(len(query) + 16*len(vars))
	vi := 0
	inQuote := false
	for i := 0; i < len(query); i++ {
		c := query[i]
		switch {
		case c == '\'':
			// 连续的 '' 是转义后的单引号，不切换引号状态
			if inQuote && i+1 < len(query) && query[i+1] == '\'' {
				b.WriteString("''")
				i++
				continue
			}
			inQuote = !inQuote
			b.WriteByte(c)
		case c == '?' && !inQuote:
			if vi < len(vars) {
				b.WriteString(formatSQLValue(vars[vi]))
				vi++
			} else {
				b.WriteByte(c)
			}
		default:
			b.WriteByte(c)
		}
	}
	return compactSQL(b.String())
}

// formatSQLValue 把单个参数格式化成 SQL 字面量
func formatSQLValue(v interface{}) string {
	if v == nil {
		return "NULL"
	}
	switch t := v.(type) {
	case time.Time:
		if t.IsZero() {
			return "'0000-00-00 00:00:00'"
		}
		return "'" + t.Format("2006-01-02 15:04:05") + "'"
	case []byte:
		return quoteSQL(string(t))
	case string:
		return quoteSQL(t)
	case driver.Valuer:
		val, err := t.Value()
		if err != nil {
			return "NULL"
		}
		return formatSQLValue(val)
	}

	rv := reflect.ValueOf(v)
	switch rv.Kind() {
	case reflect.Ptr, reflect.Interface:
		if rv.IsNil() {
			return "NULL"
		}
		return formatSQLValue(rv.Elem().Interface())
	case reflect.String:
		return quoteSQL(rv.String())
	case reflect.Bool:
		if rv.Bool() {
			return "1"
		}
		return "0"
	case reflect.Int, reflect.Int8, reflect.Int16, reflect.Int32, reflect.Int64:
		return strconv.FormatInt(rv.Int(), 10)
	case reflect.Uint, reflect.Uint8, reflect.Uint16, reflect.Uint32, reflect.Uint64, reflect.Uintptr:
		return strconv.FormatUint(rv.Uint(), 10)
	case reflect.Float32, reflect.Float64:
		return strconv.FormatFloat(rv.Float(), 'f', -1, 64)
	case reflect.Slice, reflect.Array:
		// gorm 会把切片参数展开成多个占位符，走到这里说明没有展开，按字面量拼接
		items := make([]string, 0, rv.Len())
		for i := 0; i < rv.Len(); i++ {
			items = append(items, formatSQLValue(rv.Index(i).Interface()))
		}
		return strings.Join(items, ",")
	}
	return quoteSQL(fmt.Sprintf("%v", v))
}

// quoteSQL 按 MySQL 的转义规则给字符串加单引号
func quoteSQL(s string) string {
	var b strings.Builder
	b.Grow(len(s) + 2)
	b.WriteByte('\'')
	for i := 0; i < len(s); i++ {
		switch c := s[i]; c {
		case '\\', '\'':
			b.WriteByte('\\')
			b.WriteByte(c)
		case '\n':
			b.WriteString(`\n`)
		case '\r':
			b.WriteString(`\r`)
		case '\t':
			b.WriteString(`\t`)
		case 0:
			b.WriteString(`\0`)
		default:
			b.WriteByte(c)
		}
	}
	b.WriteByte('\'')
	return b.String()
}

// compactSQL 去掉换行和制表符，避免一条 SQL 在日志里被拆成多行
func compactSQL(s string) string {
	r := strings.NewReplacer("\r\n", " ", "\n", " ", "\r", " ", "\t", " ")
	return strings.TrimSpace(r.Replace(s))
}
