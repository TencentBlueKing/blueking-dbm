package cmd

import (
	"errors"
	"fmt"
	"os"

	"github.com/spf13/cobra"
)

// 连接参数, 离线输入和执行方式对所有子命令通用
var (
	host                     string
	port                     int
	loginUser, loginPassword string
	grantsFile               string
	dryRun, execute          bool
	allowUnknownGrant        bool
)

// rootCmd 是 mysql-priv-tidy 的根命令, 本身不执行功能, 具体功能见各子命令
var rootCmd = &cobra.Command{
	Use:   "mysql-priv-tidy",
	Short: "整理 MySQL 账号权限的工具集",
	Long: `整理 MySQL 账号权限的工具集, 具体功能由子命令提供.

连接参数(--host/--port/--login-user/--login-password), 离线输入(--grants-file)
和执行方式(--dry-run/--execute) 是所有子命令通用的参数.`,
	SilenceUsage:  true,
	SilenceErrors: true,
}

func init() {
	flags := rootCmd.PersistentFlags()
	flags.StringVar(&host, "host", "127.0.0.1", "mysql host")
	flags.IntVar(&port, "port", 3306, "mysql port")
	flags.StringVar(&loginUser, "login-user", "root", "mysql login user")
	flags.StringVar(&loginPassword, "login-password", "", "mysql login password")
	flags.StringVar(&grantsFile, "grants-file", "",
		"read SHOW GRANTS output from file instead of connecting to mysql (can only be used with --dry-run)")
	flags.BoolVar(&dryRun, "dry-run", false, "only print the plan, do not execute")
	flags.BoolVar(&execute, "execute", false, "execute the plan and show the result")
	flags.BoolVar(&allowUnknownGrant, "allow-unknown-grant", false,
		"keep unrecognized GRANT lines unchanged instead of failing")
}

// validateMode 校验通用的执行方式参数: --dry-run 与 --execute 必须且只能指定一个
// 没有用 cobra 的 MarkFlagsOneRequired: 它只对标在本命令上的参数生效, 根命令的通用参数需要每个子命令各自标记
func validateMode() error {
	if dryRun == execute {
		return errors.New("--dry-run 和 --execute 必须且只能指定一个")
	}
	return nil
}

// Execute 执行根命令, 出错时以非零状态退出
func Execute() {
	if err := rootCmd.Execute(); err != nil {
		fmt.Fprintf(os.Stderr, "Error: %v\n", err)
		os.Exit(1)
	}
}
