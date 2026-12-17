package merger

import (
	"fmt"
	"io"
	"strings"
	"text/tabwriter"
)

// Render 输出原始权限, 合并后的权限明细, 以及待执行语句
// 在线模式下还会给出目标模式新增覆盖的现存库, 这是合并唯一会放大权限范围的地方
func (p *Plan) Render(w io.Writer) {
	fmt.Fprintf(w, "================ 原始权限(紧急情况可用于回滚) ================\n")
	fmt.Fprintf(w, "-- > SHOW GRANTS FOR %s;\n", p.Account)
	for _, line := range p.Original {
		fmt.Fprintf(w, "%s;\n", line)
	}
	fmt.Fprintln(w)

	if p.Incomplete {
		p.renderRejectedGrants(w)
		fmt.Fprintf(w, "(存在覆盖冲突或不支持的权限形态, 未生成整理方案, 原因见错误信息)\n")
		return
	}

	fmt.Fprintf(w, "================ 权限明细 ================\n")
	fmt.Fprintf(w, "目标库模式: %s.*\n", QuoteIdentifier(p.Target))

	fmt.Fprintf(w, "\n-- 库级权限(合并后)\n")
	tw := tabwriter.NewWriter(w, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "库模式\t权限\t说明")
	if len(p.Merged) == 0 {
		fmt.Fprintf(tw, "%s.*\t%s\t目标范围内没有库级权限, 无需整理\n", QuoteIdentifier(p.Target), "(无)")
	} else {
		mergedStr := strings.Join(p.Merged, ", ")
		note := "目标(新建)"
		if p.TargetPresent {
			note = "目标(已有)"
			if len(p.Residual()) > 0 {
				note = "目标(已有, 仍执行 GRANT 确保存在)"
			}
		}
		fmt.Fprintf(
			tw, "%s.*\t%s\t%s, 合并后共 %d 项\n",
			QuoteIdentifier(p.Target), mergedStr, note, len(p.Merged),
		)
		for _, s := range p.Sources {
			if s.Pattern == p.Target {
				continue
			}
			fmt.Fprintf(
				tw, "%s.*\t%s\t并入目标后 REVOKE\n",
				QuoteIdentifier(s.Pattern), strings.Join(s.Privileges, ", "),
			)
		}
	}
	_ = tw.Flush()

	p.renderCoverage(w)

	p.renderRejectedGrants(w)
	if len(p.Kept) > 0 { // 不用输出，没啥意义
		/*
			fmt.Fprintf(w, "\n-- 与目标无关的权限(保持不变)\n")
			for _, line := range p.Kept {
				fmt.Fprintf(w, "  %s;\n", line)
			}
		*/
	}
	fmt.Fprintln(w)

	fmt.Fprintf(w, "================ 整理语句(请确认!) ================\n")
	if len(p.Statements) == 0 {
		fmt.Fprintf(w, "(无需整理: %s)\n", p.Status())
	}
	for _, stmt := range p.Statements {
		fmt.Fprintf(w, "%s;\n", stmt)
	}

	// 无需整理(没有可整理项或已收敛)时不产生语句, 原始权限就是最终状态, 不必再输出预期结果
	if len(p.Statements) == 0 {
		return
	}

	fmt.Fprintf(w, "\n================ 预期整理结果 ================\n")
	fmt.Fprintf(w, "-- > SHOW GRANTS FOR %s;\n", p.Account)
	for _, line := range p.ExpectedGrants() {
		fmt.Fprintf(w, "%s;\n", line)
	}
}

// renderRejectedGrants 单独展示工具不处理或无法识别的 GRANT 行
func (p *Plan) renderRejectedGrants(w io.Writer) {
	if len(p.ForeignGrants) > 0 {
		fmt.Fprintf(w, "\n-- 属于其它账号的 GRANT 行(与 --target-user 不一致)\n")
		for _, line := range p.ForeignGrants {
			fmt.Fprintf(w, "  %s;\n", line)
		}
	}
	if len(p.ObjectGrants) > 0 {
		fmt.Fprintf(w, "\n-- 对象级权限(表级/列级/例程级), 不支持合并\n")
		for _, line := range p.ObjectGrants {
			fmt.Fprintf(w, "  %s;\n", line)
		}
	}
	if len(p.UnknownGrants) > 0 {
		note := "无法识别的 GRANT 行"
		if !p.Incomplete {
			note += "(已通过 --allow-unknown-grant 放行, 保持不变)"
		}
		fmt.Fprintf(w, "\n-- %s\n", note)
		for _, line := range p.UnknownGrants {
			fmt.Fprintf(w, "  %s;\n", line)
		}
	}
}

// renderCoverage 提示目标模式相对已有库级权限新增覆盖的现存库, 没有新增覆盖时不输出
func (p *Plan) renderCoverage(w io.Writer) {
	switch {
	case !p.DatabasesKnown:
		fmt.Fprintf(w, "\n-- 权限范围变化\n")
		fmt.Fprintf(w, "离线模式未查询实例上的现存库, 无法判断目标模式是否会新增覆盖已有的库\n")
	case len(p.NewlyCovered) > 0:
		fmt.Fprintf(w, "\n-- 权限范围变化\n")
		fmt.Fprintf(
			w, "注意: 目标模式将新增覆盖 %d 个现存库, 合并后账号会在这些库上获得上述库级权限:\n",
			len(p.NewlyCovered),
		)
		fmt.Fprintf(w, "  %s\n", strings.Join(p.NewlyCovered, ", "))
	}
}

// ExpectedGrants 返回整理完成后 SHOW GRANTS 预期输出的语句行
func (p *Plan) ExpectedGrants() (res []string) {
	for _, line := range p.Kept {
		res = append(res, line)
	}
	if len(p.Merged) > 0 {
		res = append(res, p.grantStatement())
	}
	return res
}
