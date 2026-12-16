package cmd

import (
	"errors"
	"fmt"
	"os"
	"strings"

	"dbm-services/mysql/db-tools/mysql-priv-tidy/pkg/merger"

	"github.com/jmoiron/sqlx"
	"github.com/spf13/cobra"
)

var (
	accountStr, targetDbPattern string
)

var subCmdDbMerge = &cobra.Command{
	Use:   "dbmerge",
	Short: "把一个账号在目标库模式范围内的库级权限合并成一条 GRANT",
	Long: `把一个账号(仅 user@host 这一个账号)落在 --target-db-pattern 范围内的库级权限,
合并成目标模式上的一条 GRANT, 并 REVOKE 掉被并入的那些权限.
存在需要 REVOKE 的权限时, 即使目标模式上已有相同权限, 也会先执行一遍 GRANT(幂等)来确保目标权限存在;
没有需要整理的权限时不产生任何语句.

必须指定 --dry-run(只输出方案) 或 --execute(执行方案) 其一. 执行可以重复:
执行中断后再次 --execute, 最终结果与一次完整执行相同.

示例:
  mysql-priv-tidy dbmerge --host 1.1.1.2 --port 3306 --login-user root --login-password 'xxx' \
      --user demo_user@'1.1.1.1' --target-db-pattern 'db%' --dry-run

  # 不连数据库, 直接用 SHOW GRANTS 的输出文件做离线计算
  mysql-priv-tidy dbmerge --grants-file grants.txt --user demo_user@'1.1.1.1' --target-db-pattern 'db%' --dry-run

  # 执行整理语句, 并展示整理后的权限
  mysql-priv-tidy dbmerge --host 1.1.1.2 --port 3306 --user demo_user@'1.1.1.1' --target-db-pattern 'db%' --execute

以下情况直接报错且不生成任何语句:
  - 账号已有库级权限覆盖了目标模式之外的库(如目标 db% 而已有 d%)
  - 待整理的库级权限带有 WITH GRANT OPTION
  - 账号涉及角色(role), 或实例设置了 mandatory_roles
  - 实例开启了 partial_revokes(8.0.16+), 或 SHOW GRANTS 输出里有 REVOKE 行(权限限制)
  - 存在表级/列级/例程级权限, 或无法识别的 GRANT 行(单独展示; 后者可用 --allow-unknown-grant 放行)
  - 输入里有属于其它账号的 GRANT 行(单独展示, 不受 --allow-unknown-grant 放行)

注意:
  - --target-db-pattern 是库级模式, 写入 mysql.db; '%' 不会转换成全局权限 *.*(写入 mysql.user)
  - 合并会把目标模式范围内的所有库(包括账号目前没有权限的库)一次性赋给账号,
    在线模式下会列出这些新增覆盖的现存库, 执行前请确认`,
	Args: cobra.NoArgs,
	RunE: runDbMerge,
}

func init() {
	subCmdDbMerge.Flags().StringVar(&accountStr, "user", "", "the account to tidy, only this exact account, e.g. xxx@'1.1.1.1'")
	subCmdDbMerge.Flags().StringVar(&targetDbPattern, "target-db-pattern", "", "target db pattern, e.g. 'db%'")

	_ = subCmdDbMerge.MarkFlagRequired("user")
	_ = subCmdDbMerge.MarkFlagRequired("target-db-pattern")

	rootCmd.AddCommand(subCmdDbMerge)
}

func runDbMerge(cmd *cobra.Command, args []string) error {
	if err := validateMode(); err != nil {
		return err
	}
	account, err := merger.ParseAccount(accountStr)
	if err != nil {
		return err
	}
	if execute && grantsFile != "" {
		return fmt.Errorf("--execute can not be used with --grants-file")
	}

	var (
		db         *sqlx.DB
		showGrants func() ([]string, error)
		inst       *merger.Instance
	)
	if grantsFile == "" {
		if db, err = openDB(); err != nil {
			return err
		}
		defer func() { _ = db.Close() }()

		if inst, err = queryInstance(db); err != nil {
			return err
		}
		showGrants = func() ([]string, error) { return showGrantsFor(db, account) }
	} else {
		grants, err := readGrantsFile(grantsFile)
		if err != nil {
			return err
		}
		showGrants = func() ([]string, error) { return grants, nil }
	}

	grants, err := showGrants()
	if err != nil {
		return err
	}

	// 方案只在这里渲染一次, --execute 时之后展示的是实际执行结果
	plan, err := merger.BuildPlan(account, targetDbPattern, grants, inst,
		&merger.Options{AllowUnknownGrants: allowUnknownGrant})
	if plan != nil {
		plan.Render(os.Stdout)
	}
	if err != nil {
		return err
	}
	// 无需整理(没有可整理项或已收敛): 不会产生语句, 输出到整理语句为止
	if len(plan.Statements) == 0 {
		return nil
	}

	if dryRun {
		fmt.Printf("\n(--dry-run: 以上语句未执行, 确认无误后用 --execute 执行)\n")
		return nil
	}
	return executePlan(db, plan, account, showGrants, inst)
}

// executePlan 执行方案并校验结果, 任一语句执行失败或校验未收敛都返回错误, 以非零状态退出
func executePlan(db *sqlx.DB, plan *merger.Plan, account merger.Account,
	showGrants func() ([]string, error), inst *merger.Instance) error {
	fmt.Printf("\n================ 执行 ================\n")
	var execErr error
	for _, stmt := range plan.Statements {
		if _, err := db.Exec(stmt); err != nil {
			fmt.Printf("[FAIL] %s\n        %v\n", stmt, err)
			fmt.Printf("已执行的语句不会回滚, 排查后可重新 --execute\n")
			execErr = fmt.Errorf("execute %q: %w", stmt, err)
			break
		}
		fmt.Printf("[OK]   %s\n", stmt)
	}

	return errors.Join(execErr, showResult(account, showGrants, inst))
}

// showResult 展示执行后的权限, 并校验目标范围内的库级权限是否已全部收敛
func showResult(account merger.Account, showGrants func() ([]string, error), inst *merger.Instance) error {
	grants, err := showGrants()
	if err != nil {
		return err
	}
	plan, err := merger.BuildPlan(account, targetDbPattern, grants, inst,
		&merger.Options{AllowUnknownGrants: allowUnknownGrant})
	if err != nil {
		return err
	}

	fmt.Printf("\n================ 整理后权限 ================\n")
	fmt.Printf("SHOW GRANTS FOR %s;\n", account)
	for _, line := range plan.Original {
		fmt.Printf("%s\n", line)
	}

	fmt.Printf("\n================ 校验 ================\n")
	target := merger.QuoteIdentifier(targetDbPattern) + ".*"
	switch status := plan.Status(); status {
	case merger.StatusSettled:
		fmt.Printf("已收敛: %s\n", status)
		return nil
	case merger.StatusNothing:
		fmt.Printf("没有可整理项: %s\n", status)
		return nil
	default:
		fmt.Printf("未收敛: %s\n", status)
	}

	fmt.Printf("%s 范围内未收敛的库级权限:\n", target)
	for _, s := range plan.Residual() {
		fmt.Printf("  %s.* : %s\n", merger.QuoteIdentifier(s.Pattern), strings.Join(s.Privileges, ", "))
	}
	return fmt.Errorf("整理后 %s 范围内的库级权限未全部收敛到目标模式上", target)
}
