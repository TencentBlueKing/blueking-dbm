package doris

import (
	"database/sql"
	"fmt"
	"regexp"
	"strings"
	"time"
	"unicode/utf8"

	"dbm-services/bigdata/db-tools/dbactuator/pkg/util/dorisutil"
)

// auditLogTableName 是集群共享的审计表，查任意一台 FE 都能读到。
const auditLogTableName = "__internal_schema.audit_log"

// auditStmtColumn 是审计表中保存 SQL 原文的列。Doris 2.1 及以上版本的 audit_log 都使用该列名。
const auditStmtColumn = "stmt"

// 以下上限与 MCP 入参（dbm-ui serializers/doris_slow_query.py）一一对应，修改时两端同步。
const (
	// defaultAuditLimit 未传 limit 时返回的行数，对应 DEFAULT_QUERY_LIMIT。
	defaultAuditLimit = 20
	// maxAuditLimit 单次最多返回的行数，避免结果过大，对应 MAX_QUERY_LIMIT。
	maxAuditLimit = 50
	// maxAuditStatement 单条语句在执行端保留的最大字节数。超出后截断并标记 stmt_truncated。
	maxAuditStatement = 16384
	// minAuditQueryTimeMs 慢查询耗时下限，5 秒。query_time 的单位是毫秒，对应 MIN_QUERY_TIME_MS。
	minAuditQueryTimeMs = 5000
	// defaultAuditQueryTimeMs 未传耗时时使用的默认值，10 秒，对应 DEFAULT_MIN_QUERY_TIME_MS。
	defaultAuditQueryTimeMs = 10000
	// maxAuditQueryWindowDays 单次查询的最大时间跨度（天），对应 MAX_QUERY_WINDOW_DAYS。
	maxAuditQueryWindowDays = 7
	// maxAuditQueryWindow 是 maxAuditQueryWindowDays 对应的时长，end - start 允许等于该值。
	maxAuditQueryWindow = maxAuditQueryWindowDays * 24 * time.Hour
)

// auditExcludedUsers 是不参与慢查询分析的 Doris 内置管理账号。
// MCP 以 admin 账号执行本命令，因此本命令自身对审计表的查询也会被排除。
var auditExcludedUsers = []string{"root", "admin"}

// dorisTruncatedStatementPattern 匹配 Doris 截断 SQL 时追加的尾注。
var dorisTruncatedStatementPattern = regexp.MustCompile(
	`(?i)\.\.\.\s*/\*\s*truncated\s+audit_plugin_max_sql_length\s*=\s*\d+\s*\*/\s*$`,
)

// auditLogsResult 是审计查询返回给调用方的数据。HasMore 表示还有未返回的行。
type auditLogsResult struct {
	Table   string                   `json:"table"`
	Rows    []map[string]interface{} `json:"rows"`
	Count   int                      `json:"count"`
	HasMore bool                     `json:"has_more"`
}

// auditColumns 是希望返回的列。实际 SELECT 只取当前表上存在的子集。
var auditColumns = []string{
	"query_id",
	"time",
	"state",
	"error_code",
	"error_message",
	"query_time",
	"scan_bytes",
	"scan_rows",
	"cpu_time_ms",
	"peak_memory_bytes",
	auditStmtColumn,
	"db",
	"catalog",
	"return_rows",
	"sql_digest",
	"is_query",
	"client_ip",
	"user",
	"frontend_ip",
}

// queryAuditLogs 按时间范围和耗时查询审计日志，并标记被截断的语句。
func queryAuditLogs(db *sql.DB, params *SlowQueryParams) (*auditLogsResult, error) {
	start, end, err := validateQueryTimeRange(params.StartTime, params.EndTime)
	if err != nil {
		return nil, err
	}
	minQueryTimeMs := params.MinQueryTimeMs
	if minQueryTimeMs == 0 {
		minQueryTimeMs = defaultAuditQueryTimeMs
	}
	if err = validateAuditFilterParams(minQueryTimeMs, params.DBName); err != nil {
		return nil, err
	}
	limit := params.Limit
	if limit <= 0 {
		limit = defaultAuditLimit
	}
	if limit > maxAuditLimit {
		limit = maxAuditLimit
	}

	table := auditLogTableName
	// 不同 Doris 版本的 audit_log 列不完全一样，只查询表上真实存在、并且本命令认识的列。
	columns, columnErr := dorisutil.ListTableColumns(db, table)
	if columnErr != nil {
		return nil, fmt.Errorf("Doris audit log table %s is unavailable: %w", table, columnErr)
	}
	selectColumns := intersectColumns(auditColumns, columns)
	if !containsColumn(selectColumns, "time") || !containsColumn(selectColumns, "query_time") ||
		!containsColumn(selectColumns, auditStmtColumn) {
		return nil, fmt.Errorf("Doris audit log table %s has no required columns", table)
	}

	query, args := buildAuditLogSQL(selectColumns, table, start, end, minQueryTimeMs, params.DBName, limit)
	result, queryErr := dorisutil.QueryRows(db, query, args...)
	if queryErr != nil {
		return nil, fmt.Errorf("query Doris audit log table %s: %w", table, queryErr)
	}
	hasMore := len(result) > limit
	if hasMore {
		result = result[:limit]
	}
	for _, row := range result {
		normalizeAuditRow(row)
	}
	return &auditLogsResult{Table: table, Rows: result, Count: len(result), HasMore: hasMore}, nil
}

// buildAuditLogSQL 只拼接已确认存在的列。多查一条用来判断 has_more。
func buildAuditLogSQL(selectColumns []string, table, start, end string, minQueryTimeMs int64, dbName string, limit int) (string, []interface{}) {
	query := fmt.Sprintf(
		"SELECT %s FROM %s WHERE `time` >= ? AND `time` < ? AND `query_time` >= ?",
		quoteColumnList(selectColumns),
		dorisutil.QuoteQualifiedIdentifier(table),
	)
	args := []interface{}{start, end, minQueryTimeMs}
	if containsColumn(selectColumns, "db") && dbName != "" {
		query += " AND `db` = ?"
		args = append(args, dbName)
	}
	if containsColumn(selectColumns, "is_query") {
		query += " AND `is_query` = 1"
	}
	if containsColumn(selectColumns, "user") && len(auditExcludedUsers) > 0 {
		placeholders := strings.TrimSuffix(strings.Repeat("?, ", len(auditExcludedUsers)), ", ")
		query += fmt.Sprintf(" AND `user` NOT IN (%s)", placeholders)
		for _, user := range auditExcludedUsers {
			args = append(args, user)
		}
	}
	query += " ORDER BY `query_time` DESC LIMIT ?"
	args = append(args, limit+1)
	return query, args
}

// validateAuditFilterParams 校验耗时下限和库名字符，避免把调用方输入直接拼进 SQL。
func validateAuditFilterParams(minQueryTimeMs int64, dbName string) error {
	if minQueryTimeMs < minAuditQueryTimeMs {
		return fmt.Errorf("min_query_time_ms must be >= %d", minAuditQueryTimeMs)
	}
	if dbName != "" && !dorisutil.SafeIdentifier(dbName) {
		return fmt.Errorf("db_name may contain only letters, digits, and underscores (max 64 chars)")
	}
	return nil
}

// validateQueryTimeRange 按集群本地时间解析起止时间。结束时间必须晚于开始时间，
// 且跨度不超过 maxAuditQueryWindow。
func validateQueryTimeRange(startTime, endTime string) (string, string, error) {
	if startTime == "" || endTime == "" {
		return "", "", fmt.Errorf("start_time and end_time are required")
	}
	layouts := []string{
		"2006-01-02 15:04:05",
		"2006-01-02 15:04:05.000",
		"2006-01-02T15:04:05",
		"2006-01-02T15:04:05.000",
	}
	var startParsed, endParsed time.Time
	var startOK, endOK bool
	for _, layout := range layouts {
		if !startOK {
			if parsed, err := time.ParseInLocation(layout, startTime, time.Local); err == nil {
				startParsed = parsed
				startOK = true
			}
		}
		if !endOK {
			if parsed, err := time.ParseInLocation(layout, endTime, time.Local); err == nil {
				endParsed = parsed
				endOK = true
			}
		}
	}
	if !startOK || !endOK || !endParsed.After(startParsed) {
		return "", "", fmt.Errorf("start_time and end_time must be valid times and end_time must be after start_time")
	}
	if endParsed.Sub(startParsed) > maxAuditQueryWindow {
		return "", "", fmt.Errorf("time range between start_time and end_time must not exceed %d days", maxAuditQueryWindowDays)
	}
	return formatCanonicalDorisTime(startParsed), formatCanonicalDorisTime(endParsed), nil
}

// formatCanonicalDorisTime 把时间规范成 Doris 可比较的文本，无小数时不补 .000。
func formatCanonicalDorisTime(t time.Time) string {
	if t.Nanosecond() != 0 {
		return t.Format("2006-01-02 15:04:05.000")
	}
	return t.Format("2006-01-02 15:04:05")
}

// intersectColumns 保留两边都有的列，并使用表上的原始列名。
func intersectColumns(wanted []string, available map[string]string) []string {
	result := make([]string, 0, len(wanted))
	for _, column := range wanted {
		if actual, ok := available[strings.ToLower(column)]; ok && dorisutil.SafeIdentifier(actual) {
			result = append(result, actual)
		}
	}
	return result
}

// containsColumn 按列名判断，忽略大小写。
func containsColumn(columns []string, wanted string) bool {
	for _, column := range columns {
		if strings.EqualFold(column, wanted) {
			return true
		}
	}
	return false
}

// quoteColumnList 把列名列表变成反引号包裹的 SELECT 列表。
func quoteColumnList(columns []string) string {
	quoted := make([]string, 0, len(columns))
	for _, column := range columns {
		quoted = append(quoted, dorisutil.QuoteIdentifier(column))
	}
	return strings.Join(quoted, ", ")
}

// normalizeAuditRow 标记 Doris 或执行端造成的 stmt 截断。执行端按字节上限截断，但不会切开 UTF-8 字符。
func normalizeAuditRow(row map[string]interface{}) {
	stmtTruncated := false
	if stmt, ok := row[auditStmtColumn].(string); ok {
		stmtTruncated = dorisTruncatedStatementPattern.MatchString(strings.TrimSpace(stmt))
		if len(stmt) > maxAuditStatement {
			row[auditStmtColumn] = truncateUTF8(stmt, maxAuditStatement)
			stmtTruncated = true
		}
	}
	row["stmt_truncated"] = stmtTruncated
}

// truncateUTF8 把字符串截到不超过 maxBytes 字节，并回退到最后一个完整字符的边界。
func truncateUTF8(value string, maxBytes int) string {
	if len(value) <= maxBytes {
		return value
	}
	cut := maxBytes
	for cut > 0 && !utf8.RuneStart(value[cut]) {
		cut--
	}
	return value[:cut]
}
