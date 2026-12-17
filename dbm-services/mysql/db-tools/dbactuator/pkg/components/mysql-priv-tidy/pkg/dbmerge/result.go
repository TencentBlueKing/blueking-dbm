package dbmerge

import (
	"encoding/json"
	"io"

	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql-priv-tidy/pkg/merger"
)

// Result 是 Output 为 json 时的输出结构
type Result struct {
	Account        string   `json:"account"`
	Target         string   `json:"target_db_pattern"`
	Mode           string   `json:"mode"`
	Original       []string `json:"original_grants"`
	Incomplete     bool     `json:"incomplete"`
	TargetPresent  bool     `json:"target_present"`
	Merged         []string `json:"merged_privileges"`
	Sources        []Source `json:"sources"`
	Kept           []string `json:"kept_grants"`
	ObjectGrants   []string `json:"object_grants"`
	UnknownGrants  []string `json:"unknown_grants"`
	ForeignGrants  []string `json:"foreign_grants"`
	DatabasesKnown bool     `json:"databases_known"`
	NewlyCovered   []string `json:"newly_covered"`
	Status         string   `json:"status,omitempty"`
	Statements     []string `json:"statements"`
	ExpectedGrants []string `json:"expected_grants"`

	// 以下字段只在 execute 模式执行后填充
	Executed    []ExecutedStatement `json:"executed,omitempty"`
	AfterGrants []string            `json:"after_grants,omitempty"`
	AfterStatus string              `json:"after_status,omitempty"`
	Residual    []Source            `json:"residual,omitempty"`

	// Error 是本次运行失败的原因, 与返回的错误一致
	Error string `json:"error,omitempty"`
}

// Source 是一条库级权限: 库模式及其权限项
type Source struct {
	Pattern    string   `json:"pattern"`
	Privileges []string `json:"privileges"`
}

// ExecutedStatement 是 execute 模式下单条语句的执行结果
type ExecutedStatement struct {
	Statement string `json:"statement"`
	OK        bool   `json:"ok"`
	Error     string `json:"error,omitempty"`
}

func newResult(opts Options) *Result {
	return &Result{
		Account:        opts.TargetUser,
		Target:         opts.TargetDbPattern,
		Mode:           modeName(opts),
		Original:       []string{},
		Merged:         []string{},
		Sources:        []Source{},
		Kept:           []string{},
		ObjectGrants:   []string{},
		UnknownGrants:  []string{},
		ForeignGrants:  []string{},
		NewlyCovered:   []string{},
		Statements:     []string{},
		ExpectedGrants: []string{},
	}
}

// fillPlan 把计算出的方案填入结果
func (r *Result) fillPlan(p *merger.Plan) {
	r.Account = p.Account.String()
	r.Target = p.Target
	r.Original = nonNilStrings(p.Original)
	r.Incomplete = p.Incomplete
	r.Kept = nonNilStrings(p.Kept)
	r.ObjectGrants = nonNilStrings(p.ObjectGrants)
	r.UnknownGrants = nonNilStrings(p.UnknownGrants)
	r.ForeignGrants = nonNilStrings(p.ForeignGrants)
	r.Sources = toSources(p.Sources)
	if p.Incomplete {
		return
	}
	r.TargetPresent = p.TargetPresent
	r.Merged = nonNilStrings(p.Merged)
	r.DatabasesKnown = p.DatabasesKnown
	r.NewlyCovered = nonNilStrings(p.NewlyCovered)
	r.Status = statusCode(p.Status())
	r.Statements = nonNilStrings(p.Statements)
	if len(p.Statements) > 0 {
		r.ExpectedGrants = nonNilStrings(p.ExpectedGrants())
	}
}

// writeJSON 把结果以缩进 JSON 输出到 w
func (r *Result) writeJSON(w io.Writer) error {
	enc := json.NewEncoder(w)
	enc.SetIndent("", "  ")
	enc.SetEscapeHTML(false)
	return enc.Encode(r)
}

func nonNilStrings(s []string) []string {
	if s == nil {
		return []string{}
	}
	return s
}

func toSources(sources []merger.Source) []Source {
	res := make([]Source, 0, len(sources))
	for _, s := range sources {
		res = append(res, Source{
			Pattern:    s.Pattern,
			Privileges: nonNilStrings(s.Privileges),
		})
	}
	return res
}

func statusCode(s merger.Status) string {
	switch s {
	case merger.StatusSettled:
		return "settled"
	case merger.StatusPending:
		return "pending"
	default:
		return "nothing"
	}
}

func modeName(opts Options) string {
	switch {
	case opts.DryRun:
		return "dry-run"
	case opts.Execute:
		return "execute"
	default:
		return ""
	}
}
