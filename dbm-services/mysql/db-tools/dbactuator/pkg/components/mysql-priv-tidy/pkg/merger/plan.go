package merger

import (
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"
)

// Status 表示目标范围内库级权限的整理状态
type Status int

const (
	// StatusNothing 目标范围内没有库级权限, 没有可整理项
	StatusNothing Status = iota
	// StatusPending 目标范围内有库级权限尚未收敛到目标模式上
	StatusPending
	// StatusSettled 目标范围内的库级权限已全部收敛到目标模式上
	StatusSettled
)

func (s Status) String() string {
	switch s {
	case StatusNothing:
		return "目标范围内没有库级权限, 没有可整理项"
	case StatusPending:
		return "目标范围内仍有未收敛到目标模式上的库级权限"
	default:
		return "目标范围内的库级权限已全部收敛到目标模式上"
	}
}

// Options 控制 BuildPlan 对部分权限形态的处理
type Options struct {
	// AllowUnknownGrants 允许无法识别的 GRANT 行保持不变, 默认报错
	AllowUnknownGrants bool
}

// Instance 是账号所在实例的信息, 只有在线模式下才能获取到
// 离线模式(只有 SHOW GRANTS 的输出)传 nil, 依赖实例信息的检查会被跳过
type Instance struct {
	// Databases 是实例上现存的库名
	Databases []string
	// PartialRevokes 表示实例开启了 partial_revokes
	PartialRevokes bool
	// MandatoryRoles 是实例的 mandatory_roles 设置, 非空表示所有账号都涉及角色
	MandatoryRoles string
}

// Source 是一条被并入目标的库级权限, 带 WITH GRANT OPTION 的权限不支持合并
type Source struct {
	Pattern    string
	Privileges []string
}

// Conflict 是一条无法并入目标的库级权限
type Conflict struct {
	Pattern string
	// Witness 是一个被该模式覆盖、但不被目标覆盖的示例库名
	Witness string
}

// CoverageError 表示已有库级权限的范围超出目标模式, 合并后会有权限遗漏
type CoverageError struct {
	Target    string
	Conflicts []Conflict
}

func (e *CoverageError) Error() string {
	var b strings.Builder
	fmt.Fprintf(&b, "已有库级权限的范围超出目标模式 %s, 无法安全合并:", QuoteIdentifier(e.Target)+".*")
	for _, c := range e.Conflicts {
		// witness 可能是空串或含不可打印字符, 用引号包住才能看清
		fmt.Fprintf(&b, "\n  %s.* 覆盖了目标之外的库 (如 %s)", QuoteIdentifier(c.Pattern), strconv.Quote(c.Witness))
	}
	b.WriteString("\n请调整 --target-db-pattern 使其完全覆盖上述模式, 或先手工处理这些权限")
	return b.String()
}

// UnsupportedError 表示存在本工具不处理的权限形态(带 WITH GRANT OPTION 的库级权限, 角色,
// partial_revokes 权限限制等), 不会生成任何语句
type UnsupportedError struct {
	Reasons []string
}

func (e *UnsupportedError) Error() string {
	var b strings.Builder
	b.WriteString("存在不支持的权限形态, 无法合并:")
	for _, r := range e.Reasons {
		fmt.Fprintf(&b, "\n  %s", r)
	}
	b.WriteString("\n请先手工处理这些权限后再整理")
	return b.String()
}

// Plan 是把一个账号的库级权限整理到目标模式上的完整方案
type Plan struct {
	Account Account
	Target  string

	// Original 是 SHOW GRANTS 的原始输出
	Original []string

	// TargetPresent 表示目标模式上已经有权限
	TargetPresent bool
	// Merged 是合并后的目标权限
	Merged []string

	// Sources 是被并入目标的已有库级权限(含目标自身)
	Sources []Source
	// Kept 是与目标无关、保持不变的权限(全局权限, 范围不相交的库级权限等)
	Kept []string

	// ObjectGrants 是对象级权限(表级/列级/例程级), 工具不支持, 报错时单独展示
	ObjectGrants []string
	// UnknownGrants 是无法识别的 GRANT 行, 默认报错, 单独展示
	UnknownGrants []string
	// ForeignGrants 是 TO 后面账号与 --target-user 不一致的 GRANT 行, 一律报错, 单独展示
	ForeignGrants []string

	// DatabasesKnown 表示已查询过实例上的现存库(在线模式)
	DatabasesKnown bool
	// NewlyCovered 是被目标模式覆盖、却没有被任何已有库级权限覆盖的现存库
	// 合并后账号会在这些库上新增获得目标模式上的库级权限
	NewlyCovered []string

	// Incomplete 表示因覆盖冲突或不支持的权限形态未能生成方案, 此时只有 Original 可用
	Incomplete bool

	// Statements 是待执行语句, GRANT 在前, REVOKE 在后; 中断后重新执行结果不变
	Statements []string
}

// BuildPlan 根据 SHOW GRANTS 的输出计算整理方案
// inst 是实例信息, 离线模式下为 nil; opts 为 nil 表示使用默认选项
// 返回 CoverageError / UnsupportedError 时, plan 里的 Original 仍然可用, 但不会生成任何语句
func BuildPlan(account Account, target string, grants []string, inst *Instance, opts *Options) (*Plan, error) {
	if target == "" || target == "*" {
		return nil, fmt.Errorf("invalid target db pattern %q", target)
	}
	if strings.ContainsAny(target, "`'") {
		return nil, fmt.Errorf("target db pattern %q can not contain quote characters", target)
	}

	p := &Plan{Account: account, Target: target}
	for _, line := range grants {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		// SHOW GRANTS 的输出不带分号, 权限导出文件里的语句自带分号, 统一去掉
		p.Original = append(p.Original, strings.TrimRight(line, "; \t"))
	}

	var conflicts []Conflict
	var unsupported []string
	var objectGrants, unknownGrants, foreignGrants []string
	// 同一个库模式可能在输入里出现多行(如整实例导出文件里重复的授权), 按模式聚合权限并集
	sourcePrivs := map[string]map[string]struct{}{}
	if inst != nil {
		if inst.PartialRevokes {
			unsupported = append(unsupported, "实例开启了 partial_revokes, 权限限制不参与合并")
		}
		if inst.MandatoryRoles != "" {
			unsupported = append(unsupported,
				fmt.Sprintf("实例设置了 mandatory_roles(%s), 账号权限涉及角色", inst.MandatoryRoles))
		}
	}

	for _, line := range p.Original {
		upper := strings.ToUpper(line)
		if strings.HasPrefix(upper, "REVOKE ") {
			// SHOW GRANTS 只在 partial_revokes 开启时才会输出 REVOKE 行(权限限制)
			unsupported = append(unsupported, "权限限制(实例开启了 partial_revokes): "+line)
			continue
		}
		if !strings.HasPrefix(upper, "GRANT ") {
			p.Kept = append(p.Kept, line)
			continue
		}
		if !isGrantLine(line) {
			// 没有 ON 子句的 GRANT 是角色授权, 如 GRANT `r1`@`%` TO `u`@`h`
			unsupported = append(unsupported, "角色授权: "+line)
			continue
		}
		// 所有 GRANT 行都必须属于 --target-user 指定的账号, 否则会生成针对错误账号的方案
		acc, accErr := grantAccount(line)
		if accErr != nil || acc != account {
			foreignGrants = append(foreignGrants, line)
			continue
		}
		// PROXY 是已知的全局代理权限, 不参与库级合并, 但也不算无法识别
		if grantProxyRe.MatchString(line) {
			p.Kept = append(p.Kept, line)
			continue
		}
		g, err := parseGrantLine(line)
		if err != nil {
			// 解析失败也归入无法识别的 GRANT 行, 统一展示并报错, 而不是直接返回 nil plan
			unknownGrants = append(unknownGrants, line)
			continue
		}

		switch g.level {
		case levelDB:
			rel := comparePatterns(g.dbPattern, target)
			switch {
			case !rel.both:
				// 与目标没有交集, 不受影响
				p.Kept = append(p.Kept, line)
			case rel.onlyA:
				conflicts = append(conflicts, Conflict{Pattern: g.dbPattern, Witness: rel.witnessOnlyA})
			default:
				if g.grantOption {
					unsupported = append(unsupported, "待整理的库级权限带 WITH GRANT OPTION: "+line)
					continue
				}
				if sourcePrivs[g.dbPattern] == nil {
					sourcePrivs[g.dbPattern] = map[string]struct{}{}
				}
				for _, priv := range g.privileges {
					sourcePrivs[g.dbPattern][priv] = struct{}{}
				}
			}
		case levelTable, levelRoutine:
			// 对象级权限不参与库级合并, 但合并会改变它们生效的语义, 直接报错退出
			objectGrants = append(objectGrants, line)
		case levelGlobal:
			// 全局权限不参与库级合并, 保持不变
			p.Kept = append(p.Kept, line)
		default:
			// levelOther: 无法识别权限层级的 GRANT 行
			unknownGrants = append(unknownGrants, line)
		}
	}

	p.ObjectGrants, p.UnknownGrants, p.ForeignGrants = objectGrants, unknownGrants, foreignGrants
	if len(foreignGrants) > 0 {
		unsupported = append(unsupported,
			fmt.Sprintf("%d 条 GRANT 行的账号与 --target-user 不一致, 请检查输入文件(明细见上方)", len(foreignGrants)))
	}
	if len(objectGrants) > 0 {
		unsupported = append(unsupported,
			fmt.Sprintf("%d 条对象级权限(表级/列级/例程级), 工具不处理(明细见上方)", len(objectGrants)))
	}
	if len(unknownGrants) > 0 && (opts == nil || !opts.AllowUnknownGrants) {
		unsupported = append(unsupported,
			fmt.Sprintf("%d 条无法识别的 GRANT 行, 可用 --allow-unknown-grant 放行(明细见上方)", len(unknownGrants)))
	}

	var errs []error
	if len(unsupported) > 0 {
		errs = append(errs, &UnsupportedError{Reasons: unsupported})
	}
	if len(conflicts) > 0 {
		errs = append(errs, &CoverageError{Target: target, Conflicts: conflicts})
	}
	if len(errs) > 0 {
		p.Incomplete = true
		// 未生成方案时清掉分类的中间结果, 只保留可用于展示的字段
		p.Kept, p.Sources, p.NewlyCovered = nil, nil, nil
		p.TargetPresent = false
		return p, errors.Join(errs...)
	}

	patterns := make([]string, 0, len(sourcePrivs))
	for pattern := range sourcePrivs {
		patterns = append(patterns, pattern)
	}
	slices.Sort(patterns)
	for _, pattern := range patterns {
		p.Sources = append(p.Sources, Source{
			Pattern: pattern, Privileges: normalizedPrivileges(sortedKeys(sourcePrivs[pattern])),
		})
	}

	p.DatabasesKnown = inst != nil
	var databases []string
	if inst != nil {
		databases = inst.Databases
	}
	p.NewlyCovered = newlyCovered(target, p.Sources, databases)
	p.build()
	return p, nil
}

// newlyCovered 返回现存库中被目标模式覆盖, 却没有被任何已有库级权限覆盖的库名
// 这些库在合并后会新增获得目标模式上的库级权限
func newlyCovered(target string, sources []Source, databases []string) (res []string) {
	for _, d := range databases {
		if !likeMatch(target, d) {
			continue
		}
		covered := false
		for _, s := range sources {
			if likeMatch(s.Pattern, d) {
				covered = true
				break
			}
		}
		if !covered {
			res = append(res, d)
		}
	}
	return res
}

func (p *Plan) build() {
	merged := map[string]struct{}{}
	for _, s := range p.Sources {
		for _, priv := range s.Privileges {
			merged[priv] = struct{}{}
		}
	}
	p.Merged = sortedKeys(merged)
	if slices.Contains(p.Merged, allPrivileges) {
		p.Merged = []string{allPrivileges}
	}

	for _, s := range p.Sources {
		if s.Pattern == p.Target {
			p.TargetPresent = true
		}
	}

	// 只有存在待 REVOKE 的权限时才输出 GRANT. GRANT 在前, 保证 REVOKE 的过程中账号始终保有目标范围内的权限
	// 目标模式上已有相同权限时也会输出: 重复执行是幂等的, 用来确保目标权限确实存在
	// 已经收敛或没有可整理项时不产生任何语句
	if len(p.Residual()) > 0 {
		p.Statements = append(p.Statements, p.grantStatement())
	}

	for _, s := range p.Sources {
		if s.Pattern != p.Target {
			p.Statements = append(p.Statements, p.revokeStatement(s))
		}
	}
}

// normalizedPrivileges 去重并按字典序排序, 与 SHOW GRANTS 的输出顺序保持一致
func normalizedPrivileges(privileges []string) []string {
	set := map[string]struct{}{}
	for _, priv := range privileges {
		set[priv] = struct{}{}
	}
	res := sortedKeys(set)
	if slices.Contains(res, allPrivileges) {
		return []string{allPrivileges}
	}
	return res
}

func (p *Plan) grantStatement() string {
	stmt := fmt.Sprintf(
		"GRANT %s ON %s.* TO %s",
		strings.Join(p.Merged, ", "), QuoteIdentifier(p.Target), p.Account,
	)
	return stmt
}

// revokeStatement 按这条权限原有的权限项精确回收, 与展示给用户确认的权限一一对应.
// 不用 REVOKE ALL PRIVILEGES: 取权限之后若这一行又被加上了新权限, ALL 会把目标权限没有覆盖到的新权限一并删掉,
// 而精确回收会把它留下来, 由执行后的校验报出未收敛
func (p *Plan) revokeStatement(s Source) string {
	return fmt.Sprintf(
		"REVOKE %s ON %s.* FROM %s", strings.Join(s.Privileges, ", "), QuoteIdentifier(s.Pattern), p.Account,
	)
}

// Residual 返回整理后仍然残留在目标范围内、却没有落到目标模式上的库级权限
func (p *Plan) Residual() (res []Source) {
	for _, s := range p.Sources {
		if s.Pattern != p.Target {
			res = append(res, s)
		}
	}
	return res
}

// Status 返回目标范围内库级权限的整理状态
func (p *Plan) Status() Status {
	switch {
	case len(p.Sources) == 0:
		return StatusNothing
	case len(p.Residual()) > 0:
		return StatusPending
	default:
		// 目标范围内的库级权限只剩目标模式这一条, 合并结果就是它自身的权限
		return StatusSettled
	}
}

func sortedKeys(m map[string]struct{}) []string {
	res := make([]string, 0, len(m))
	for k := range m {
		res = append(res, k)
	}
	slices.Sort(res)
	return res
}
