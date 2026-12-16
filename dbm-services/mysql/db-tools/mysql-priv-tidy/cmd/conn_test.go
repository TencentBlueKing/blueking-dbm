package cmd

import (
	"os"
	"path/filepath"
	"slices"
	"testing"
)

func TestReadGrantsFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "grants.txt")
	// 直接粘贴 mysql 客户端的表格输出: 带边框, 表头, CRLF 换行
	content := "+--------------------------------------------------------------+\r\n" +
		"| Grants for demo_user@1.1.1.1                                 |\r\n" +
		"+--------------------------------------------------------------+\r\n" +
		"| GRANT SELECT ON `db%`.* TO 'demo_user'@'1.1.1.1'             |\r\n" +
		"| REVOKE INSERT ON `dbSecret`.* FROM 'demo_user'@'1.1.1.1'     |\r\n" +
		"+--------------------------------------------------------------+\r\n" +
		"2 rows in set (0.00 sec)\r\n"
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}

	got, err := readGrantsFile(path)
	if err != nil {
		t.Fatal(err)
	}
	// REVOKE 行是 partial_revokes 的权限限制, 不能丢, 要交给 BuildPlan 报错
	want := []string{
		"GRANT SELECT ON `db%`.* TO 'demo_user'@'1.1.1.1'",
		"REVOKE INSERT ON `dbSecret`.* FROM 'demo_user'@'1.1.1.1'",
	}
	if !slices.Equal(got, want) {
		t.Fatalf("grants = %#v, want %#v", got, want)
	}
}

func TestReadGrantsFileMissing(t *testing.T) {
	if _, err := readGrantsFile(filepath.Join(t.TempDir(), "not_exists")); err == nil {
		t.Fatal("expect error for missing file")
	}
}
