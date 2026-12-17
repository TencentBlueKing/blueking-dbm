package main

import (
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql-priv-tidy/pkg/dbmerge"

	"github.com/spf13/cobra"
)

var (
	accountStr, targetDbPattern string
)

var subCmdDbMerge = &cobra.Command{
	Use:   "mergedb",
	Short: "把一个账号在目标库模式范围内的库级权限合并成一条 GRANT",
	Long: `把一个账号(仅 user@host 这一个账号)落在 --target-db-pattern 范围内的库级权限,
合并成目标模式上的一条 GRANT, 并 REVOKE 掉被并入的那些权限.
存在需要 REVOKE 的权限时, 即使目标模式上已有相同权限, 也会先执行一遍 GRANT(幂等)来确保目标权限存在;
没有需要整理的权限时不产生任何语句.

必须指定 --dry-run(只输出方案) 或 --execute(执行方案) 其一. 执行可以重复:
执行中断后再次 --execute, 最终结果与一次完整执行相同.

示例:
  mysql-priv-tidy mergedb --host 1.1.1.2 --port 3306 --login-user root --login-password 'xxx' \
      --target-user demo_user@'1.1.1.1' --target-db-pattern 'db%' --dry-run

  # 不连数据库, 直接用 SHOW GRANTS 的输出文件做离线计算
  mysql-priv-tidy mergedb --grants-file grants.txt --target-user demo_user@'1.1.1.1' --target-db-pattern 'db%' --dry-run

  # 执行整理语句, 并展示整理后的权限
  mysql-priv-tidy mergedb --host 1.1.1.2 --port 3306 --target-user demo_user@'1.1.1.1' --target-db-pattern 'db%' --execute

  # 以 json 输出结果
  mysql-priv-tidy mergedb --host 1.1.1.2 --port 3306 --target-user demo_user@'1.1.1.1' --target-db-pattern 'db%' --dry-run --output json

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
	subCmdDbMerge.Flags().StringVar(&accountStr, "target-user", "", "the account to tidy, only this exact account, e.g. xxx@'1.1.1.1'")
	subCmdDbMerge.Flags().StringVar(&targetDbPattern, "target-db-pattern", "", "target db pattern, e.g. 'db%'")

	_ = subCmdDbMerge.MarkFlagRequired("target-user")
	_ = subCmdDbMerge.MarkFlagRequired("target-db-pattern")

	rootCmd.AddCommand(subCmdDbMerge)
}

func runDbMerge(cmd *cobra.Command, args []string) error {
	return dbmerge.Run(dbmerge.Options{
		Host:              host,
		Port:              port,
		LoginUser:         loginUser,
		LoginPassword:     loginPassword,
		GrantsFile:        grantsFile,
		TargetUser:        accountStr,
		TargetDbPattern:   targetDbPattern,
		DryRun:            dryRun,
		Execute:           execute,
		AllowUnknownGrant: allowUnknownGrant,
		Output:            outputFormat,
		Out:               cmd.OutOrStdout(),
	})
}
