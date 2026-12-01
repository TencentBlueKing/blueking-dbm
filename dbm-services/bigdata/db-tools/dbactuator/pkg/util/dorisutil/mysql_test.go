package dorisutil

import "testing"

// 测试夹具。端口只用于构造参数，校验在拨号前失败，不会真的连接。
const (
	testFEHost      = "127.0.0.1"
	testFEQueryPort = 9030
	testFEUser      = "root"
)

// TestOpenMySQLRejectsIncompleteTarget 确认缺主机或用户时在拨号前失败。
func TestOpenMySQLRejectsIncompleteTarget(t *testing.T) {
	_, err := OpenMySQL(MySQLOptions{User: testFEUser, Port: testFEQueryPort})
	if err == nil {
		t.Fatal("expected missing host to fail before dialing")
	}
	_, err = OpenMySQL(MySQLOptions{Host: testFEHost, Port: testFEQueryPort})
	if err == nil {
		t.Fatal("expected missing user to fail before dialing")
	}
}
