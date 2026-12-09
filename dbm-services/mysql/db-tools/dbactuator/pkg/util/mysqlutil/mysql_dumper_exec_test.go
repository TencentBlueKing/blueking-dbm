/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package mysqlutil

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

var (
	_ Dumper = (*MySQLDumperTogetherExec)(nil)
	_ Dumper = (*MySQLDumperAppendExec)(nil)
)

func TestBuildDumpArgsAndSanitize(t *testing.T) {
	m := &MySQLDumper{
		Ip:           "127.0.0.1",
		Port:         3306,
		DbBackupUser: "admin",
		DbBackupPwd:  "p$ss'word",
		Charset:      "utf8mb4",
		Where:        "create_time > '2026-6-1'",
		IgnoreTables: []string{"_coding$auth_isasx_xas3.t$ignore"},
		MySQLDumpOption: MySQLDumpOption{
			DumpSchema:   true,
			AddDropTable: true,
			DumpRoutine:  true,
			DumpEvent:    true,
			Quick:        true,
			Force:        true,
		},
	}
	args := m.buildDumpArgs([]string{"_coding$auth_isasx_xas3"}, []string{"tbl$auth_1"})
	for _, want := range []string{
		"-p" + "p$ss'word",
		"--where=create_time > '2026-6-1'",
		"_coding$auth_isasx_xas3",
		"tbl$auth_1",
		"--ignore-table=_coding$auth_isasx_xas3.t$ignore",
	} {
		if !slices.Contains(args, want) {
			t.Fatalf("buildDumpArgs missing %q, got %v", want, args)
		}
	}

	sanitized := sanitizeDumpArgs(args)
	if strings.Contains(sanitized, "p$ss'word") {
		t.Fatalf("sanitizeDumpArgs leaked password: %s", sanitized)
	}
	if !strings.Contains(sanitized, "-pxxxx") {
		t.Fatalf("sanitizeDumpArgs missing masked password: %s", sanitized)
	}
}

func TestMySQLDumperTogetherExecPreservesDollar(t *testing.T) {
	tmpDir := t.TempDir()
	fakeDump := filepath.Join(tmpDir, "fake_mysqldump.sh")
	script := `#!/bin/sh
for arg in "$@"; do
  printf 'ARG=%s\n' "$arg"
done
echo "-- Dump completed on 2026-12-09 19:00:00"
`
	if err := os.WriteFile(fakeDump, []byte(script), 0755); err != nil {
		t.Fatalf("write fake mysqldump failed: %v", err)
	}

	dumper := &MySQLDumperTogetherExec{
		MySQLDumper: MySQLDumper{
			DumpDir:      tmpDir,
			DumpCmdFile:  fakeDump,
			Ip:           "127.0.0.1",
			Port:         3306,
			DbBackupUser: "admin",
			DbBackupPwd:  "pwd$123",
			DbNames:      []string{"_coding$auth_isasx_xas3", "normal_db"},
			IgnoreTables: []string{"_coding$auth_isasx_xas3.t$1"},
			Charset:      "utf8mb4",
			MySQLDumpOption: MySQLDumpOption{
				DumpSchema:   true,
				AddDropTable: true,
			},
		},
		OutputfileName: "together.sql",
	}
	if err := dumper.Dump(); err != nil {
		t.Fatalf("MySQLDumperTogetherExec.Dump failed: %v", err)
	}

	contentBytes, err := os.ReadFile(filepath.Join(tmpDir, "together.sql"))
	if err != nil {
		t.Fatalf("read output failed: %v", err)
	}
	content := string(contentBytes)
	for _, want := range []string{
		"ARG=_coding$auth_isasx_xas3\n",
		"ARG=--ignore-table=_coding$auth_isasx_xas3.t$1\n",
		"ARG=-ppwd$123\n",
	} {
		if !strings.Contains(content, want) {
			t.Fatalf("expected %q in output, got:\n%s", want, content)
		}
	}
}

func TestMySQLDumperAppendExecMultiDbAndDollar(t *testing.T) {
	tmpDir := t.TempDir()
	fakeDump := filepath.Join(tmpDir, "fake_mysqldump.sh")
	script := `#!/bin/sh
for arg in "$@"; do
  printf -- '-- ARG=%s\n' "$arg"
  if [ "$arg" = "not_exist_tbl" ]; then
    echo 'mysqldump: Couldn'\''t find table: "not_exist_tbl"' >&2
    exit 2
  fi
done
echo "/*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, FOREIGN_KEY_CHECKS=0 */;"
echo "-- Dump completed on 2026-12-09 19:00:00"
`
	if err := os.WriteFile(fakeDump, []byte(script), 0755); err != nil {
		t.Fatalf("write fake mysqldump failed: %v", err)
	}

	outFile := filepath.Join(tmpDir, "append.sql")
	if err := os.WriteFile(outFile, []byte("STALE_PREVIOUS_RUN\n"), 0644); err != nil {
		t.Fatalf("write stale output failed: %v", err)
	}

	dumper := &MySQLDumperAppendExec{
		MySQLDumper: MySQLDumper{
			DumpDir:      tmpDir,
			DumpCmdFile:  fakeDump,
			Ip:           "127.0.0.1",
			Port:         3306,
			DbBackupUser: "admin",
			DbBackupPwd:  "pwd",
			DbNames:      []string{"_coding$auth_isasx_xas3", "qsmgame_mail_1391"},
			MySQLDumpOption: MySQLDumpOption{
				DumpSchema: true,
				Force:      true,
			},
		},
		OutputfileName: "append.sql",
		DumpMap: map[string][]string{
			"_coding$auth_isasx_xas3": {"tbl$auth_1", "not_exist_tbl"},
			"qsmgame_mail_1391":       {"t_mail"},
		},
	}
	if err := dumper.Dump(); err != nil {
		t.Fatalf("MySQLDumperAppendExec.Dump failed: %v", err)
	}

	contentBytes, err := os.ReadFile(outFile)
	if err != nil {
		t.Fatalf("read output failed: %v", err)
	}
	content := string(contentBytes)
	if strings.Contains(content, "STALE_PREVIOUS_RUN") {
		t.Fatalf("stale content was not truncated:\n%s", content)
	}
	for _, want := range []string{
		"USE `_coding$auth_isasx_xas3`;",
		"-- ARG=_coding$auth_isasx_xas3",
		"-- ARG=tbl$auth_1",
		"USE `qsmgame_mail_1391`;",
		"/*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, FOREIGN_KEY_CHECKS=0 */;",
	} {
		if !strings.Contains(content, want) {
			t.Fatalf("missing %q in output:\n%s", want, content)
		}
	}
}

func TestMySQLDumperAppendExecReturnsRealError(t *testing.T) {
	tmpDir := t.TempDir()
	fakeDump := filepath.Join(tmpDir, "fake_mysqldump_err.sh")
	script := `#!/bin/sh
echo "mysqldump: Got error: 1045: Access denied" >&2
exit 2
`
	if err := os.WriteFile(fakeDump, []byte(script), 0755); err != nil {
		t.Fatalf("write fake mysqldump failed: %v", err)
	}

	dumper := &MySQLDumperAppendExec{
		MySQLDumper: MySQLDumper{
			DumpDir:      tmpDir,
			DumpCmdFile:  fakeDump,
			Ip:           "127.0.0.1",
			Port:         3306,
			DbBackupUser: "admin",
			DbBackupPwd:  "pwd",
			DbNames:      []string{"_coding$auth_isasx_xas3"},
		},
		OutputfileName: "err.sql",
		DumpMap: map[string][]string{
			"_coding$auth_isasx_xas3": {"t1"},
		},
	}
	if err := dumper.Dump(); err == nil || !strings.Contains(err.Error(), "Access denied") {
		t.Fatalf("expected Access denied error, got: %v", err)
	}
}
