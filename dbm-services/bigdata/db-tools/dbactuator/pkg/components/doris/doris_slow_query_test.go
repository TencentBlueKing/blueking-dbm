package doris

import (
	"fmt"
	"strings"
	"testing"
	"time"
	"unicode/utf8"
)

// 测试夹具。耗时阈值引用正式常量，避免和实现各写一套数字。
const (
	expectedPartitionCount = 2
	validMinQueryTimeMs    = defaultAuditQueryTimeMs
	invalidMinQueryTimeMs  = minAuditQueryTimeMs - 1
	minimumMinQueryTimeMs  = minAuditQueryTimeMs
	testQueryPort          = 9030
	// testDBName、testTableName 是测试用库表名，不使用任何线上真实名称。
	testDBName    = "test_db"
	testTableName = "test_table"
	// shrinkOnUpperChar 转大写后变成 1 字节的 "S"，自身是 2 字节，用来构造大小写转换前后字节长度不一致的 DDL。
	shrinkOnUpperChar = "ſ"
	// shrinkOnUpperRepeat 足够让旧实现的下标向前错位到列定义里的括号。
	shrinkOnUpperRepeat = 64
)

// TestClipPartitionDefinitionsWithCaseLengthChange 确认注释里有转大写后字节长度会变的字符时，
// 仍能在原串上定位 PARTITION BY，正确裁剪分区列表且不改动列定义。
func TestClipPartitionDefinitionsWithCaseLengthChange(t *testing.T) {
	// 带特殊字符注释的列在前，带括号的列紧挨 ENGINE，旧实现错位后会把 varchar(32) 当成分区键。
	commentDef := "  `dt` int NOT NULL COMMENT \"" + strings.Repeat(shrinkOnUpperChar, shrinkOnUpperRepeat) + "\",\n"
	columnDef := "  `name` varchar(32) NOT NULL\n"
	createSQL := "CREATE TABLE `" + testTableName + "` (\n" +
		commentDef +
		columnDef +
		") ENGINE=OLAP\n" +
		"PARTITION BY RANGE(`dt`)\n" +
		"(PARTITION p1 VALUES [(\"20260101\"), (\"20260102\")),\n" +
		"PARTITION p2 VALUES [(\"20260102\"), (\"20260103\")))\n" +
		"DISTRIBUTED BY HASH(`id`) BUCKETS 8"

	clipped, count, _, didClip := clipPartitionDefinitions(createSQL)
	if !didClip {
		t.Fatalf("expected partition definitions to be clipped: %s", clipped)
	}
	if count != expectedPartitionCount {
		t.Fatalf("expected %d partitions, got %d", expectedPartitionCount, count)
	}
	if !strings.Contains(clipped, columnDef) {
		t.Fatalf("clipped DDL changed column definition: %s", clipped)
	}
	if !strings.Contains(clipped, "PARTITION BY RANGE(`dt`)") {
		t.Fatalf("clipped DDL lost partition key: %s", clipped)
	}
}

// TestClipPartitionDefinitions 确认分区列表被替换，分布子句仍保留。
func TestClipPartitionDefinitions(t *testing.T) {
	createSQL := "CREATE TABLE `" + testTableName + "` (\n" +
		"  `dt` int NOT NULL\n" +
		") ENGINE=OLAP\n" +
		"PARTITION BY RANGE(`dt`)\n" +
		"(PARTITION p1 VALUES [(\"20260101\"), (\"20260102\")),\n" +
		"PARTITION p2 VALUES [(\"20260102\"), (\"20260103\")))\n" +
		"DISTRIBUTED BY HASH(`id`) BUCKETS 8"

	clipped, count, partitionRange, didClip := clipPartitionDefinitions(createSQL)
	if !didClip {
		t.Fatal("expected partition definitions to be clipped")
	}
	if count != expectedPartitionCount {
		t.Fatalf("expected %d partitions, got %d", expectedPartitionCount, count)
	}
	expectedSummary := fmt.Sprintf("%d partition definitions omitted", expectedPartitionCount)
	if !strings.Contains(clipped, expectedSummary) {
		t.Fatalf("clipped DDL does not contain partition summary: %s", clipped)
	}
	if !strings.Contains(clipped, "DISTRIBUTED BY HASH(`id`) BUCKETS 8") {
		t.Fatalf("clipped DDL lost distribution clause: %s", clipped)
	}
	if partitionRange == "" {
		t.Fatal("expected a partition range summary")
	}
}

// TestValidateQueryTimeRange 确认合法时间会被规范化，颠倒和注入会失败。
func TestValidateQueryTimeRange(t *testing.T) {
	start, end, err := validateQueryTimeRange("2026-11-20T00:00:00", "2026-11-20 01:00:00")
	if err != nil {
		t.Fatalf("expected valid query range: %v", err)
	}
	if start != "2026-11-20 00:00:00" || end != "2026-11-20 01:00:00" {
		t.Fatalf("expected canonicalized timestamps, got %q and %q", start, end)
	}
	if _, _, err := validateQueryTimeRange("2026-11-20 01:00:00", "2026-11-20 00:00:00"); err == nil {
		t.Fatal("expected reversed query range to fail")
	}
	if _, _, err := validateQueryTimeRange("2026-11-20 00:00:00' OR '1'='1", "2026-11-20 01:00:00"); err == nil {
		t.Fatal("expected SQL injection in start_time to fail")
	}
}

// TestValidateQueryTimeRangeMaxWindow 确认跨度正好等于上限可以通过，多 1 秒失败。
func TestValidateQueryTimeRangeMaxWindow(t *testing.T) {
	startAt := time.Date(2026, 11, 20, 0, 0, 0, 0, time.Local)
	start := formatCanonicalDorisTime(startAt)
	maxEnd := formatCanonicalDorisTime(startAt.Add(maxAuditQueryWindow))
	if _, _, err := validateQueryTimeRange(start, maxEnd); err != nil {
		t.Fatalf("expected window of exactly %d days to pass: %v", maxAuditQueryWindowDays, err)
	}
	overEnd := formatCanonicalDorisTime(startAt.Add(maxAuditQueryWindow + time.Second))
	if _, _, err := validateQueryTimeRange(start, overEnd); err == nil {
		t.Fatalf("expected window over %d days to fail", maxAuditQueryWindowDays)
	}
}

// TestBuildAuditLogSQLExcludesAdminUsers 确认按用户排除内置管理账号，且不再按语句文本过滤。
func TestBuildAuditLogSQLExcludesAdminUsers(t *testing.T) {
	columns := []string{"time", "query_time", "stmt", "db", "is_query", "user"}
	query, args := buildAuditLogSQL(columns, auditLogTableName, "2026-11-20 00:00:00", "2026-11-20 01:00:00",
		validMinQueryTimeMs, "", defaultAuditLimit)
	if strings.Contains(query, "NOT LIKE") {
		t.Fatalf("statement text filter should be removed: %s", query)
	}
	placeholders := strings.TrimSuffix(strings.Repeat("?, ", len(auditExcludedUsers)), ", ")
	if !strings.Contains(query, fmt.Sprintf("`user` NOT IN (%s)", placeholders)) {
		t.Fatalf("expected user exclusion filter: %s", query)
	}
	if strings.Count(query, "?") != len(args) {
		t.Fatalf("placeholder count %d does not match args %d", strings.Count(query, "?"), len(args))
	}
	for _, user := range auditExcludedUsers {
		found := false
		for _, arg := range args {
			if arg == user {
				found = true
			}
		}
		if !found {
			t.Fatalf("expected excluded user %q in args: %#v", user, args)
		}
	}
	if args[len(args)-1] != defaultAuditLimit+1 {
		t.Fatalf("expected last arg to be limit+1, got %#v", args[len(args)-1])
	}
}

// TestBuildAuditLogSQLWithoutUserColumn 确认表上没有 user 列时不追加用户过滤。
func TestBuildAuditLogSQLWithoutUserColumn(t *testing.T) {
	columns := []string{"time", "query_time", "stmt"}
	query, args := buildAuditLogSQL(columns, auditLogTableName, "2026-11-20 00:00:00", "2026-11-20 01:00:00",
		validMinQueryTimeMs, "", defaultAuditLimit)
	if strings.Contains(query, "`user`") {
		t.Fatalf("user filter should be skipped when column is absent: %s", query)
	}
	if strings.Count(query, "?") != len(args) {
		t.Fatalf("placeholder count %d does not match args %d", strings.Count(query, "?"), len(args))
	}
}

// TestValidateAuditFilterParams 确认耗时下限和库名字符校验。
func TestValidateAuditFilterParams(t *testing.T) {
	if err := validateAuditFilterParams(validMinQueryTimeMs, testDBName); err != nil {
		t.Fatalf("expected valid audit filter params: %v", err)
	}
	if err := validateAuditFilterParams(invalidMinQueryTimeMs, ""); err == nil {
		t.Fatal("expected min_query_time_ms below minimum to fail")
	}
	if err := validateAuditFilterParams(minimumMinQueryTimeMs, testDBName+"' OR 1=1--"); err == nil {
		t.Fatal("expected SQL injection in db_name to fail")
	}
}

// TestNormalizeAuditRowMarksBothTruncationSources 确认 Doris 尾注和执行端截断都标记 stmt_truncated。
func TestNormalizeAuditRowMarksBothTruncationSources(t *testing.T) {
	dorisRow := map[string]interface{}{
		"stmt": "SELECT ... /* truncated audit_plugin_max_sql_length=4096 */",
	}
	normalizeAuditRow(dorisRow)
	if dorisRow["stmt_truncated"] != true {
		t.Fatalf("expected Doris-truncated statement to be marked: %#v", dorisRow)
	}

	longStmt := strings.Repeat("x", maxAuditStatement+1)
	jobRow := map[string]interface{}{"stmt": longStmt}
	normalizeAuditRow(jobRow)
	if jobRow["stmt_truncated"] != true {
		t.Fatalf("expected actuator-truncated statement to be marked: %#v", jobRow)
	}
	if len(jobRow["stmt"].(string)) != maxAuditStatement {
		t.Fatalf("expected actuator statement to be clipped to %d bytes", maxAuditStatement)
	}

	completeRow := map[string]interface{}{"stmt": "SELECT 1"}
	normalizeAuditRow(completeRow)
	if completeRow["stmt_truncated"] != false {
		t.Fatalf("expected complete statement not to be marked: %#v", completeRow)
	}
}

// TestNormalizeAuditRowKeepsUTF8Boundary 确认执行端截断不会切开多字节字符。
func TestNormalizeAuditRowKeepsUTF8Boundary(t *testing.T) {
	const multiByteChar = "中"
	// 重复次数使总长度刚好越过上限，且上限落在某个字符的中间。
	repeat := maxAuditStatement/len(multiByteChar) + 1
	row := map[string]interface{}{auditStmtColumn: strings.Repeat(multiByteChar, repeat)}
	normalizeAuditRow(row)
	stmt := row[auditStmtColumn].(string)
	if !utf8.ValidString(stmt) {
		t.Fatal("truncated statement is not valid UTF-8")
	}
	if len(stmt) > maxAuditStatement {
		t.Fatalf("truncated statement has %d bytes, limit is %d", len(stmt), maxAuditStatement)
	}
	if len(stmt) != (maxAuditStatement/len(multiByteChar))*len(multiByteChar) {
		t.Fatalf("expected truncation at the last complete character, got %d bytes", len(stmt))
	}
	if row["stmt_truncated"] != true {
		t.Fatalf("expected truncated statement to be marked: %#v", row["stmt_truncated"])
	}
}

// TestAuditColumnsUseStmtOnly 确认只查询 stmt 列，不再兼容 sql 列。
func TestAuditColumnsUseStmtOnly(t *testing.T) {
	if !containsColumn(auditColumns, auditStmtColumn) {
		t.Fatalf("audit columns must contain %s", auditStmtColumn)
	}
	if containsColumn(auditColumns, "sql") {
		t.Fatal("audit columns must not contain sql")
	}
	row := map[string]interface{}{auditStmtColumn: "SELECT 1"}
	normalizeAuditRow(row)
	if _, ok := row["sql"]; ok {
		t.Fatalf("normalized row must not contain sql: %#v", row)
	}
}

// TestParamsStringRedactsPassword 确认参数被打印时不包含密码。
func TestParamsStringRedactsPassword(t *testing.T) {
	p := SlowQueryParams{
		Host:      "127.0.0.1",
		QueryPort: testQueryPort,
		UserName:  "root",
		Password:  "s3cr3tPass!",
		SQLType:   SQLTypeAuditLogs,
	}
	if strings.Contains(p.String(), "s3cr3tPass!") {
		t.Fatalf("Password leaked in String(): %s", p.String())
	}
}
