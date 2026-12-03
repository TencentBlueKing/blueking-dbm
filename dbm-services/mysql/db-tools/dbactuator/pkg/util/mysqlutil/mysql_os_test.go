package mysqlutil_test

import (
	"testing"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/mysqlutil"
)

func TestMySQLVersionParse(t *testing.T) {
	t.Log(" start mysql version Parse")
	ver := "mysql-5.6.24-linux-x86_64-tmysql-2.2.3-gcs.tar.gz"
	verNu := cmutil.MySQLVersionParse(ver)
	t.Logf("%s parse version is:%d", ver, verNu)
	ver_maria := "mariadb-10.3.7-linux-x86_64-tspider-3.7.6-gcs.tar.gz"
	verNu = cmutil.SpiderVersionParse(ver_maria)
	t.Logf("%s parse version is:%d", ver_maria, verNu)
}

func TestMajorVersion(t *testing.T) {
	t.Logf("major Version:%s", mysqlutil.GetMajorVersion(5006024))
}

func TestGenMysqlServerId(t *testing.T) {
	const mysqlServerIDMax uint64 = 1<<32 - 1
	ip := "127.0.0.1"

	left, err := mysqlutil.GenMysqlServerId(ip, 20063)
	if err != nil {
		t.Fatalf("gen 20063: %v", err)
	}
	right, err := mysqlutil.GenMysqlServerId(ip, 20127)
	if err != nil {
		t.Fatalf("gen 20127: %v", err)
	}
	if left == right {
		t.Fatalf("ports in the same old slot collided: %d", left)
	}
	if left > mysqlServerIDMax || right > mysqlServerIDMax || left == 0 || right == 0 {
		t.Fatalf("server_id out of range: %d %d", left, right)
	}

	again, err := mysqlutil.GenMysqlServerId(ip, 20063)
	if err != nil {
		t.Fatalf("gen again: %v", err)
	}
	if again != left {
		t.Fatalf("same ip and port changed: %d %d", left, again)
	}

	seen := make(map[uint64]int, 1024)
	for port := 20000; port < 21024; port++ {
		id, genErr := mysqlutil.GenMysqlServerId(ip, port)
		if genErr != nil {
			t.Fatalf("gen %d: %v", port, genErr)
		}
		if id == 0 || id > mysqlServerIDMax {
			t.Fatalf("port %d server_id %d out of range", port, id)
		}
		if prev, ok := seen[id]; ok {
			t.Fatalf("port %d collided with %d: %d", port, prev, id)
		}
		seen[id] = port
	}
	if len(seen) != 1024 {
		t.Fatalf("unique count = %d, want 1024", len(seen))
	}

	first, err := mysqlutil.GenMysqlServerId(ip, 20000)
	if err != nil {
		t.Fatalf("gen 20000: %v", err)
	}
	wrapped, err := mysqlutil.GenMysqlServerId(ip, 21024)
	if err != nil {
		t.Fatalf("gen 20512: %v", err)
	}
	if first != wrapped {
		t.Fatalf("ports 1024 apart should match: %d %d", first, wrapped)
	}
	if err = mysqlutil.CheckMysqlServerIDCapacity(1024); err != nil {
		t.Fatalf("1024 instances should pass: %v", err)
	}
	if err = mysqlutil.CheckMysqlServerIDCapacity(1025); err == nil {
		t.Fatal("1025 instances should fail")
	}
	if err = mysqlutil.CheckMysqlServerIDPorts([]int{20000, 20001, 21023}); err != nil {
		t.Fatalf("distinct port slots should pass: %v", err)
	}
	if err = mysqlutil.CheckMysqlServerIDPorts([]int{20000, 21024}); err == nil {
		t.Fatal("non-consecutive ports in the same slot should fail")
	}
	tooManyPorts := make([]int, 1025)
	for i := range tooManyPorts {
		tooManyPorts[i] = 20000 + i
	}
	if err = mysqlutil.CheckMysqlServerIDPorts(tooManyPorts); err == nil {
		t.Fatal("1025 ports should fail")
	}

	other, err := mysqlutil.GenMysqlServerId("127.0.0.2", 20000)
	if err != nil {
		t.Fatalf("gen other host: %v", err)
	}
	if other == first {
		t.Fatalf("different hosts got the same server_id %d", other)
	}

	if _, err = mysqlutil.GenMysqlServerId("not-an-ip", 20000); err == nil {
		t.Fatal("invalid ip should fail")
	}
	if _, err = mysqlutil.GenMysqlServerId(ip, -1); err == nil {
		t.Fatal("negative port should fail")
	}
	if _, err = mysqlutil.GenMysqlServerId(ip, 65536); err == nil {
		t.Fatal("port above 65535 should fail")
	}
}
