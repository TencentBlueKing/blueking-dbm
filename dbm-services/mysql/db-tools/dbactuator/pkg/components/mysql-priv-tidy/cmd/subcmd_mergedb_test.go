package main

import (
	"bytes"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql-priv-tidy/pkg/dbmerge"
)

// resetFlags 清除上一次执行留下的参数状态, cobra 的 FlagSet 在多次 Execute 之间是复用的
func resetFlags() {
	dryRun, execute, grantsFile, outputFormat = false, false, "", "line"
	for _, name := range []string{"dry-run", "execute", "output"} {
		rootCmd.PersistentFlags().Lookup(name).Changed = false
	}
	for _, name := range []string{"target-user", "target-db-pattern"} {
		subCmdDbMerge.Flags().Lookup(name).Changed = false
	}
}

func TestDbMergeCommand(t *testing.T) {
	path := filepath.Join(t.TempDir(), "grants.txt")
	content := "GRANT SELECT ON `dbA`.* TO 'u'@'h'\nGRANT INSERT ON `dbB`.* TO 'u'@'h'\n"
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}

	// 用离线文件做输入, 测试不会去连接数据库
	for _, c := range []struct {
		name    string
		args    []string
		wantErr string // 为空表示应执行成功
	}{
		// 连接参数, --grants-file, --dry-run/--execute 是根命令的通用参数, 写在子命令前后都可以
		{"common flags before subcommand",
			[]string{"--dry-run", "--grants-file", path, "mergedb", "--target-user", "u@h", "--target-db-pattern", "db%"}, ""},
		{"common flags after subcommand",
			[]string{"mergedb", "--target-user", "u@h", "--target-db-pattern", "db%", "--grants-file", path, "--dry-run"}, ""},
		{"neither dry-run nor execute",
			[]string{"mergedb", "--target-user", "u@h", "--target-db-pattern", "db%"},
			"--dry-run 和 --execute 必须且只能指定一个"},
		{"both dry-run and execute",
			[]string{"mergedb", "--target-user", "u@h", "--target-db-pattern", "db%", "--dry-run", "--execute"},
			"--dry-run 和 --execute 必须且只能指定一个"},
		{"execute with grants-file",
			[]string{"mergedb", "--target-user", "u@h", "--target-db-pattern", "db%", "--grants-file", path, "--execute"},
			"--execute can not be used with --grants-file"},
		{"missing target-db-pattern",
			[]string{"mergedb", "--target-user", "u@h", "--dry-run"}, `required flag(s) "target-db-pattern" not set`},
		{"invalid output format",
			[]string{"mergedb", "--target-user", "u@h", "--target-db-pattern", "db%", "--grants-file", path, "--dry-run", "--output", "yaml"},
			`invalid output format "yaml"`},
		{"unknown subcommand",
			[]string{"no-such-command"}, `unknown command "no-such-command"`},
	} {
		t.Run(c.name, func(t *testing.T) {
			resetFlags()
			rootCmd.SetOut(io.Discard)
			defer rootCmd.SetOut(nil)
			rootCmd.SetArgs(c.args)
			err := rootCmd.Execute()
			switch {
			case c.wantErr == "" && err != nil:
				t.Fatalf("unexpected error: %v", err)
			case c.wantErr != "" && (err == nil || !strings.Contains(err.Error(), c.wantErr)):
				t.Fatalf("error = %v, want it contains %q", err, c.wantErr)
			}
		})
	}
}

func TestDbMergeJSONOutput(t *testing.T) {
	path := filepath.Join(t.TempDir(), "grants.txt")
	content := "GRANT SELECT ON `dbA`.* TO 'u'@'h'\nGRANT INSERT ON `dbB`.* TO 'u'@'h'\n"
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}

	resetFlags()
	defer resetFlags()
	var buf bytes.Buffer
	rootCmd.SetOut(&buf)
	defer rootCmd.SetOut(nil)
	rootCmd.SetArgs([]string{
		"mergedb", "--target-user", "u@h", "--target-db-pattern", "db%",
		"--grants-file", path, "--dry-run", "--output", "json",
	})
	if err := rootCmd.Execute(); err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	var got dbmerge.Result
	if err := json.Unmarshal(buf.Bytes(), &got); err != nil {
		t.Fatalf("output is not valid json: %v\n%s", err, buf.String())
	}
	if got.Account != `'u'@'h'` || got.Target != "db%" || got.Mode != "dry-run" {
		t.Fatalf("unexpected account/target/mode: %+v", got)
	}
	if got.Status != "pending" || got.Incomplete {
		t.Fatalf("status = %q, incomplete = %v", got.Status, got.Incomplete)
	}
	if len(got.Original) != 2 || len(got.Sources) != 2 || len(got.Statements) != 3 {
		t.Fatalf("unexpected original/sources/statements: %+v", got)
	}
	if len(got.ExpectedGrants) == 0 || got.Error != "" {
		t.Fatalf("unexpected expected_grants/error: %+v", got)
	}
}

func TestDbMergeJSONOutputOnError(t *testing.T) {
	path := filepath.Join(t.TempDir(), "grants.txt")
	content := "GRANT SELECT ON `db%`.* TO 'u'@'h'\nGRANT INSERT ON `d%`.* TO 'u'@'h'\n"
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}

	resetFlags()
	defer resetFlags()
	var buf bytes.Buffer
	rootCmd.SetOut(&buf)
	defer rootCmd.SetOut(nil)
	rootCmd.SetArgs([]string{
		"mergedb", "--target-user", "u@h", "--target-db-pattern", "db%",
		"--grants-file", path, "--dry-run", "--output", "json",
	})
	if err := rootCmd.Execute(); err == nil {
		t.Fatal("expect coverage conflict error")
	}

	var got dbmerge.Result
	if err := json.Unmarshal(buf.Bytes(), &got); err != nil {
		t.Fatalf("output is not valid json: %v\n%s", err, buf.String())
	}
	if !got.Incomplete || got.Error == "" || len(got.Statements) != 0 {
		t.Fatalf("unexpected result: %+v", got)
	}
}
