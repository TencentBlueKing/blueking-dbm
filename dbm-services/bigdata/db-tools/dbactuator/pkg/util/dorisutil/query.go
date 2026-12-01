package dorisutil

import (
	"database/sql"
	"fmt"
	"regexp"
	"strings"
	"time"
)

// 库名、表名、列名只允许 ASCII 字母、数字和下划线，最长 64。
var safeIdentifier = regexp.MustCompile(`^[A-Za-z0-9_]{1,64}$`)

// SafeIdentifier 判断名字能否直接放进 Doris SQL 标识符。
func SafeIdentifier(name string) bool {
	return safeIdentifier.MatchString(name)
}

// QuoteIdentifier 给单个标识符加反引号。
func QuoteIdentifier(identifier string) string {
	return "`" + strings.ReplaceAll(identifier, "`", "``") + "`"
}

// QuoteQualifiedIdentifier 给 db.table 这类点分标识符的每一段加反引号。
func QuoteQualifiedIdentifier(identifier string) string {
	parts := strings.Split(identifier, ".")
	for i, part := range parts {
		parts[i] = QuoteIdentifier(part)
	}
	return strings.Join(parts, ".")
}

// ListTableColumns 执行 SHOW COLUMNS，返回小写列名到表上原始列名的映射。
// table 传 db.table 这样的原始名字，由这里加反引号。
// 只保留字母、数字、下划线组成的列名，调用方可以把值直接交给 QuoteIdentifier。
func ListTableColumns(db *sql.DB, table string) (map[string]string, error) {
	rows, err := QueryRows(db, "SHOW COLUMNS FROM "+QuoteQualifiedIdentifier(table))
	if err != nil {
		return nil, err
	}
	columns := make(map[string]string, len(rows))
	for _, row := range rows {
		field, ok := RowString(row, "Field")
		if ok && SafeIdentifier(field) {
			columns[strings.ToLower(field)] = field
		}
	}
	return columns, nil
}

// QueryRows 执行一条 SQL，把每一行扫成列名到值的映射。
// []byte 转成字符串，time.Time 转成 Doris 时间文本，方便调用方直接解析。
func QueryRows(db *sql.DB, query string, args ...interface{}) ([]map[string]interface{}, error) {
	if db == nil {
		return nil, fmt.Errorf("doris mysql db is nil")
	}
	rows, err := db.Query(query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	columns, err := rows.Columns()
	if err != nil {
		return nil, err
	}
	result := make([]map[string]interface{}, 0)
	for rows.Next() {
		values := make([]interface{}, len(columns))
		pointers := make([]interface{}, len(columns))
		for i := range values {
			pointers[i] = &values[i]
		}
		if err = rows.Scan(pointers...); err != nil {
			return nil, err
		}
		row := make(map[string]interface{}, len(columns))
		for i, column := range columns {
			row[column] = cellValue(values[i])
		}
		result = append(result, row)
	}
	return result, rows.Err()
}

// RowString 按列名（忽略大小写）取出字符串值。
func RowString(row map[string]interface{}, key string) (string, bool) {
	for name, value := range row {
		if strings.EqualFold(name, key) {
			return ValueString(value), true
		}
	}
	return "", false
}

// ValueString 把查询单元格转成字符串。
func ValueString(value interface{}) string {
	switch typed := value.(type) {
	case nil:
		return ""
	case []byte:
		return string(typed)
	case string:
		return typed
	default:
		return fmt.Sprint(typed)
	}
}

// cellValue 把驱动返回的字节和时间转成可直接放进 JSON 的值。
func cellValue(value interface{}) interface{} {
	switch typed := value.(type) {
	case []byte:
		return string(typed)
	case time.Time:
		return typed.Format("2006-01-02 15:04:05.999")
	default:
		return value
	}
}
