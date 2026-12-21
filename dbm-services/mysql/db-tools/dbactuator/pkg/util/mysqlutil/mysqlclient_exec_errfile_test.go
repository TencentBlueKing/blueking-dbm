/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package mysqlutil_test

import (
	"os"
	"path"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"dbm-services/mysql/db-tools/dbactuator/pkg/core/cst"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/mysqlutil"
)

func TestExecuteSqlByMySQLClientOneRequireWorkDir(t *testing.T) {
	t.Parallel()
	err := mysqlutil.ExecuteSqlAtLocal{}.ExecuteSqlByMySQLClientOne("a.sql", "db1", false)
	if err == nil {
		t.Fatal("expected error when WorkDir is empty")
	}
	if !strings.Contains(err.Error(), "WorkDir") {
		t.Fatalf("unexpected error: %v", err)
	}
}

func TestBuildExecuteErrFileBase(t *testing.T) {
	t.Parallel()
	tests := []struct {
		name    string
		sqlfile string
		db      string
		want    string
	}{
		{
			name:    "basename with db",
			sqlfile: "a.sql",
			db:      "db1",
			want:    "a.sql.db1.err",
		},
		{
			name:    "path-like sqlfile uses basename",
			sqlfile: "scripts/install_spider.sql",
			db:      "db1",
			want:    "install_spider.sql.db1.err",
		},
		{
			name:    "empty db omits double-dot",
			sqlfile: "scripts/install_spider.sql",
			db:      "",
			want:    "install_spider.sql.err",
		},
		{
			name:    "whitespace db treated as empty",
			sqlfile: "/usr/local/mysql/scripts/install_spider.sql",
			db:      "  ",
			want:    "install_spider.sql.err",
		},
	}
	for _, tt := range tests {
		tt := tt
		t.Run(tt.name, func(t *testing.T) {
			t.Parallel()
			got := mysqlutil.BuildExecuteErrFileBase(tt.sqlfile, tt.db)
			if got != tt.want {
				t.Fatalf("BuildExecuteErrFileBase(%q, %q)=%q, want %q", tt.sqlfile, tt.db, got, tt.want)
			}
		})
	}
}

func TestExecuteCommandOpenErrFileFailed(t *testing.T) {
	dir := t.TempDir()
	// Linux NAME_MAX is typically 255; a 300-char basename makes OpenFile fail.
	longName := strings.Repeat("a", 300) + ".err"
	e := mysqlutil.ExecuteSqlAtLocal{
		ErrFile: path.Join(dir, longName),
	}
	err := e.ExecuteCommand("echo ok", false)
	if err == nil {
		t.Fatal("expected non-nil error when opening overlong ErrFile fails")
	}
	if !strings.Contains(err.Error(), "打开错误日志失败") {
		t.Fatalf("unexpected error: %v", err)
	}
}

func TestExecuteCommandOpenErrFileOK(t *testing.T) {
	dir := t.TempDir()
	e := mysqlutil.ExecuteSqlAtLocal{
		ErrFile: path.Join(dir, "commandTest.err"),
	}
	err := e.ExecuteCommand("echo ok", false)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
}

func TestExecuteCommandIgnoreStdoOpenErrFileFailed(t *testing.T) {
	dir := t.TempDir()
	longName := strings.Repeat("b", 300) + ".err"
	e := mysqlutil.ExecuteSqlAtLocal{
		ErrFile: path.Join(dir, longName),
	}
	err := e.ExecuteCommandIgnoreStdo("echo ok")
	if err == nil {
		t.Fatal("expected non-nil error when opening overlong ErrFile fails")
	}
	if !strings.Contains(err.Error(), "打开错误日志失败") {
		t.Fatalf("unexpected error: %v", err)
	}
}

func TestCheckMyExecuteErrFileNameLen(t *testing.T) {
	t.Parallel()
	if len(mysqlutil.ErrLogTimestampPlaceholder) != len(time.Now().Format(cst.TimeLayoutDir)) {
		t.Fatalf("timestamp placeholder length mismatch: placeholder=%d layout=%d",
			len(mysqlutil.ErrLogTimestampPlaceholder), len(time.Now().Format(cst.TimeLayoutDir)))
	}

	// {sqlfile}.{db}.{14}.{err4} = 255 => sqlfile+db = 255-1-1-14-4 = 235
	okSQL := strings.Repeat("a", 171)
	okDB := strings.Repeat("b", 64) // 171+1+64+1+14+4 = 255
	if err := mysqlutil.CheckMyExecuteErrFileNameLen(okSQL, okDB); err != nil {
		t.Fatalf("expected pass at NAME_MAX boundary, got %v", err)
	}

	tooLongSQL := strings.Repeat("a", 172)
	if err := mysqlutil.CheckMyExecuteErrFileNameLen(tooLongSQL, okDB); err == nil {
		t.Fatal("expected error when err base exceeds NAME_MAX")
	} else if !strings.Contains(err.Error(), "err log 文件名过长") {
		t.Fatalf("unexpected error: %v", err)
	}

	// open-area schema style: {schema}.sql.{newdb}.new.{newdb}.{ts}.err
	// len = len(schema) + 2*len(newdb) + 29; with newdb=64 need schema > 98 to exceed 255
	schema := strings.Repeat("s", 100)
	newDB := strings.Repeat("d", 64)
	schemaFile := schema + ".sql." + newDB + ".new"
	if err := mysqlutil.CheckMyExecuteErrFileNameLen(schemaFile, newDB); err == nil {
		t.Fatal("expected error for long open-area schema err file name")
	}
}

func TestBuildLoadSQLArgs(t *testing.T) {
	t.Parallel()
	tests := []struct {
		name     string
		exec     mysqlutil.ExecuteSqlAtLocal
		db       string
		wantBin  string
		wantArgs []string
	}{
		{
			name: "tcp full options with dollar db",
			exec: mysqlutil.ExecuteSqlAtLocal{
				MySQLBinPath: "/usr/bin/mysql",
				IsForce:      true,
				User:         "admin",
				Password:     "p w$d'1",
				Host:         "127.0.0.1",
				Port:         3306,
				Charset:      "utf8mb4",
				InitCommand:  "SET SESSION tc_admin=1",
			},
			db:      "_coding$auth_isasx_xas3",
			wantBin: "/usr/bin/mysql",
			wantArgs: []string{
				"-f", "--safe_updates=0", "-u", "admin", "-pp w$d'1",
				"-h127.0.0.1", "-P", "3306",
				"--default-character-set=utf8mb4",
				"--init-command=SET SESSION tc_admin=1",
				"-vvv", "_coding$auth_isasx_xas3",
			},
		},
		{
			name: "socket whitespace db and empty password omitted",
			exec: mysqlutil.ExecuteSqlAtLocal{
				User:   "root",
				Socket: "/tmp/mysql.sock",
			},
			db:      " ",
			wantBin: cst.MySQLClientPath,
			wantArgs: []string{
				"--safe_updates=0", "-u", "root",
				"--socket=/tmp/mysql.sock",
				"-vvv",
			},
		},
	}
	for _, tt := range tests {
		tt := tt
		t.Run(tt.name, func(t *testing.T) {
			t.Parallel()
			gotBin, gotArgs := tt.exec.BuildLoadSQLArgs(tt.db)
			if gotBin != tt.wantBin {
				t.Fatalf("bin = %q, want %q", gotBin, tt.wantBin)
			}
			if !reflect.DeepEqual(gotArgs, tt.wantArgs) {
				t.Fatalf("args = %#v, want %#v", gotArgs, tt.wantArgs)
			}
		})
	}
}

func TestExecuteSqlByMySQLClientOneArgsAndStdin(t *testing.T) {
	dir := t.TempDir()
	// 假 mysql 脚本：把参数和 stdin 原样写入 out.txt，用于验证不经 shell 展开。
	outFile := filepath.Join(dir, "out.txt")
	fakeBin := filepath.Join(dir, "fake_mysql.sh")
	script := "#!/bin/sh\n{\n  for a in \"$@\"; do printf 'ARG:%s\\n' \"$a\"; done\n  printf 'STDIN:'\n  cat\n} > \"" + outFile + "\"\n"
	if err := os.WriteFile(fakeBin, []byte(script), 0755); err != nil {
		t.Fatal(err)
	}

	sqlName := "has space$1.sql"
	sqlBody := "SELECT 1;\n"
	if err := os.WriteFile(filepath.Join(dir, sqlName), []byte(sqlBody), 0644); err != nil {
		t.Fatal(err)
	}

	e := mysqlutil.ExecuteSqlAtLocal{
		MySQLBinPath: fakeBin,
		WorkDir:      dir,
		User:         "admin",
		Password:     "pass with space",
		Host:         "127.0.0.1",
		Port:         3306,
	}
	dbName := "_coding$auth"
	if err := e.ExecuteSqlByMySQLClientOne(sqlName, dbName, true); err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	got, err := os.ReadFile(outFile)
	if err != nil {
		t.Fatal(err)
	}
	content := string(got)
	if !strings.Contains(content, "ARG:"+dbName+"\n") {
		t.Fatalf("db arg should not be expanded by shell, got:\n%s", content)
	}
	if !strings.Contains(content, "ARG:-ppass with space\n") {
		t.Fatalf("password arg should be passed verbatim, got:\n%s", content)
	}
	if !strings.Contains(content, "STDIN:"+sqlBody) {
		t.Fatalf("stdin content mismatch, got:\n%s", content)
	}

	// 文件不存在时应在 open 阶段直接报错，不触发子进程执行。
	err = e.ExecuteSqlByMySQLClientOne("missing.sql", dbName, true)
	if err == nil || !strings.Contains(err.Error(), "打开SQL文件失败") {
		t.Fatalf("expected open file error, got: %v", err)
	}
}
