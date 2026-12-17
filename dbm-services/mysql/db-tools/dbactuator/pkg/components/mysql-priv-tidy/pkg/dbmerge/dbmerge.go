// Package dbmerge 实现把一个账号在目标库模式范围内的库级权限合并成一条 GRANT 的完整流程:
// 读取权限、计算方案、按 line/json 输出方案, 以及 execute 模式下执行并校验
package dbmerge

import (
	"errors"
	"fmt"
	"io"
	"os"
	"strings"

	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql-priv-tidy/pkg/merger"

	"github.com/jmoiron/sqlx"
)

// 输出格式
const (
	OutputLine = "line"
	OutputJSON = "json"
)

// Options 是 dbmerge 的输入参数, 与 mysql-priv-tidy dbmerge 的命令行参数一一对应
type Options struct {
	Host              string
	Port              int
	LoginUser         string
	LoginPassword     string
	GrantsFile        string
	TargetUser        string
	TargetDbPattern   string
	DryRun            bool
	Execute           bool
	AllowUnknownGrant bool
	Output            string
	Out               io.Writer
}

// Run 执行 dbmerge: 读取权限, 计算整理方案, 按 Output(line/json) 输出, Execute 时执行并校验
// JSON 输出时即使失败也会输出包含 error 字段的结果, 同时返回错误
func Run(opts Options) error {
	out := opts.Out
	if out == nil {
		out = os.Stdout
	}
	format := opts.Output
	if format == "" {
		format = OutputLine
	}
	if format != OutputLine && format != OutputJSON {
		return fmt.Errorf("invalid output format %q, expect %q or %q", opts.Output, OutputLine, OutputJSON)
	}

	res := newResult(opts)
	err := run(opts, format, out, res)
	if format == OutputJSON {
		if err != nil {
			res.Error = err.Error()
		}
		if werr := res.writeJSON(out); werr != nil && err == nil {
			err = werr
		}
	}
	return err
}

func run(opts Options, format string, out io.Writer, res *Result) error {
	if opts.DryRun == opts.Execute {
		return errors.New("--dry-run 和 --execute 必须且只能指定一个")
	}
	account, err := merger.ParseAccount(opts.TargetUser)
	if err != nil {
		return err
	}
	if opts.Execute && opts.GrantsFile != "" {
		return fmt.Errorf("--execute can not be used with --grants-file")
	}

	var (
		db         *sqlx.DB
		showGrants func() ([]string, error)
		inst       *merger.Instance
	)
	if opts.GrantsFile == "" {
		if db, err = openDB(opts); err != nil {
			return err
		}
		defer func() { _ = db.Close() }()

		if inst, err = queryInstance(db); err != nil {
			return err
		}
		showGrants = func() ([]string, error) { return showGrantsFor(db, account) }
	} else {
		grants, err := readGrantsFile(opts.GrantsFile)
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
	plan, err := merger.BuildPlan(account, opts.TargetDbPattern, grants, inst,
		&merger.Options{AllowUnknownGrants: opts.AllowUnknownGrant})
	if plan != nil {
		res.fillPlan(plan)
		if format == OutputLine {
			plan.Render(out)
		}
	}
	if err != nil {
		return err
	}
	// 无需整理(没有可整理项或已收敛): 不会产生语句, 输出到整理语句为止
	if len(plan.Statements) == 0 {
		return nil
	}

	if opts.DryRun {
		if format == OutputLine {
			fmt.Fprintf(out, "\n(--dry-run: 以上语句未执行, 确认无误后用 --execute 执行)\n")
		}
		return nil
	}
	return executePlan(db, plan, account, showGrants, inst, opts, format, out, res)
}

// executePlan 执行方案并校验结果, 任一语句执行失败或校验未收敛都返回错误, 以非零状态退出
func executePlan(db *sqlx.DB, plan *merger.Plan, account merger.Account,
	showGrants func() ([]string, error), inst *merger.Instance, opts Options,
	format string, out io.Writer, res *Result) error {
	if format == OutputLine {
		fmt.Fprintf(out, "\n================ 执行 ================\n")
	}
	var execErr error
	for _, stmt := range plan.Statements {
		executed := ExecutedStatement{Statement: stmt}
		if _, err := db.Exec(stmt); err != nil {
			executed.Error = err.Error()
			res.Executed = append(res.Executed, executed)
			if format == OutputLine {
				fmt.Fprintf(out, "[FAIL] %s\n        %v\n", stmt, err)
				fmt.Fprintf(out, "已执行的语句不会回滚, 排查后可重新 --execute\n")
			}
			execErr = fmt.Errorf("execute %q: %w", stmt, err)
			break
		}
		executed.OK = true
		res.Executed = append(res.Executed, executed)
		if format == OutputLine {
			fmt.Fprintf(out, "[OK]   %s\n", stmt)
		}
	}

	return errors.Join(execErr,
		showResult(account, opts, showGrants, inst, format, out, res))
}

// showResult 展示执行后的权限, 并校验目标范围内的库级权限是否已全部收敛
func showResult(account merger.Account, opts Options, showGrants func() ([]string, error),
	inst *merger.Instance, format string, out io.Writer, res *Result) error {
	grants, err := showGrants()
	if err != nil {
		return err
	}
	plan, err := merger.BuildPlan(account, opts.TargetDbPattern, grants, inst,
		&merger.Options{AllowUnknownGrants: opts.AllowUnknownGrant})
	if err != nil {
		return err
	}

	res.AfterGrants = nonNilStrings(plan.Original)
	res.AfterStatus = statusCode(plan.Status())
	res.Residual = toSources(plan.Residual())
	if format == OutputLine {
		fmt.Fprintf(out, "\n================ 整理后权限 ================\n")
		fmt.Fprintf(out, "SHOW GRANTS FOR %s;\n", account)
		for _, line := range plan.Original {
			fmt.Fprintf(out, "%s\n", line)
		}
	}

	target := merger.QuoteIdentifier(opts.TargetDbPattern) + ".*"
	if format == OutputLine {
		fmt.Fprintf(out, "\n================ 校验 ================\n")
	}
	switch status := plan.Status(); status {
	case merger.StatusSettled:
		if format == OutputLine {
			fmt.Fprintf(out, "已收敛: %s\n", status)
		}
		return nil
	case merger.StatusNothing:
		if format == OutputLine {
			fmt.Fprintf(out, "没有可整理项: %s\n", status)
		}
		return nil
	default:
		if format == OutputLine {
			fmt.Fprintf(out, "未收敛: %s\n", status)
		}
	}

	if format == OutputLine {
		fmt.Fprintf(out, "%s 范围内未收敛的库级权限:\n", target)
		for _, s := range plan.Residual() {
			fmt.Fprintf(out, "  %s.* : %s\n", merger.QuoteIdentifier(s.Pattern), strings.Join(s.Privileges, ", "))
		}
	}
	return fmt.Errorf("整理后 %s 范围内的库级权限未全部收敛到目标模式上", target)
}
