package dorisutil

import "testing"

// testDBName、testTableName 是测试用库表名，不使用任何线上真实名称。
const (
	testDBName    = "test_db"
	testTableName = "test_table"
)

// TestSafeIdentifier 确认普通标识符通过，空串和 SQL 片段不通过。
func TestSafeIdentifier(t *testing.T) {
	if !SafeIdentifier(testDBName) {
		t.Fatal("expected ordinary identifier to pass")
	}
	if SafeIdentifier(testDBName + "' OR 1=1--") {
		t.Fatal("expected quoted SQL fragment to fail")
	}
	if SafeIdentifier("") {
		t.Fatal("expected empty identifier to fail")
	}
}

// TestQuoteQualifiedIdentifier 确认库名和表名分别加反引号。
func TestQuoteQualifiedIdentifier(t *testing.T) {
	quoted := QuoteQualifiedIdentifier(testDBName + "." + testTableName)
	if quoted != "`"+testDBName+"`.`"+testTableName+"`" {
		t.Fatalf("unexpected quoted identifier: %s", quoted)
	}
}

// TestQueryRowsRejectsNilDB 确认空连接在执行前失败。
func TestQueryRowsRejectsNilDB(t *testing.T) {
	if _, err := QueryRows(nil, "SELECT 1"); err == nil {
		t.Fatal("expected nil db to fail")
	}
}

// TestRowStringIgnoresCase 确认列名忽略大小写，字节列会转成字符串。
func TestRowStringIgnoresCase(t *testing.T) {
	createSQL := "CREATE TABLE " + testTableName
	row := map[string]interface{}{"Create Table": []byte(createSQL)}
	got, ok := RowString(row, "create table")
	if !ok || got != createSQL {
		t.Fatalf("expected create statement, got %q ok=%v", got, ok)
	}
}
