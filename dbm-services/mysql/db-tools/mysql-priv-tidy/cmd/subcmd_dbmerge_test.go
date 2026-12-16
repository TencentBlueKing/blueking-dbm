package cmd

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// resetFlags 清除上一次执行留下的参数状态, cobra 的 FlagSet 在多次 Execute 之间是复用的
func resetFlags() {
	dryRun, execute, grantsFile = false, false, ""
	for _, name := range []string{"dry-run", "execute"} {
		rootCmd.PersistentFlags().Lookup(name).Changed = false
	}
	for _, name := range []string{"user", "target-db-pattern"} {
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
			[]string{"--dry-run", "--grants-file", path, "dbmerge", "--user", "u@h", "--target-db-pattern", "db%"}, ""},
		{"common flags after subcommand",
			[]string{"dbmerge", "--user", "u@h", "--target-db-pattern", "db%", "--grants-file", path, "--dry-run"}, ""},
		{"neither dry-run nor execute",
			[]string{"dbmerge", "--user", "u@h", "--target-db-pattern", "db%"},
			"--dry-run 和 --execute 必须且只能指定一个"},
		{"both dry-run and execute",
			[]string{"dbmerge", "--user", "u@h", "--target-db-pattern", "db%", "--dry-run", "--execute"},
			"--dry-run 和 --execute 必须且只能指定一个"},
		{"execute with grants-file",
			[]string{"dbmerge", "--user", "u@h", "--target-db-pattern", "db%", "--grants-file", path, "--execute"},
			"--execute can not be used with --grants-file"},
		{"missing target-db-pattern",
			[]string{"dbmerge", "--user", "u@h", "--dry-run"}, `required flag(s) "target-db-pattern" not set`},
		{"unknown subcommand",
			[]string{"no-such-command"}, `unknown command "no-such-command"`},
	} {
		t.Run(c.name, func(t *testing.T) {
			resetFlags()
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
