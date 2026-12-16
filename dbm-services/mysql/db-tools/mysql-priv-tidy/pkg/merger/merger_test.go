package merger

import (
	"bytes"
	"errors"
	"fmt"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"testing"
)

var sampleGrants = []string{
	"GRANT SHOW DATABASES ON *.* TO 'demo_user'@'1.1.1.1' IDENTIFIED BY PASSWORD '*FAKEPASSWORDHASH0000000000000000000000000000'",
	"GRANT SELECT, INSERT, UPDATE ON `dbTest1`.* TO 'demo_user'@'1.1.1.1'",
	"GRANT SELECT, INSERT, UPDATE, DELETE, CREATE ON `dbTest2`.* TO 'demo_user'@'1.1.1.1'",
	"GRANT SELECT, INSERT, UPDATE, DELETE ON `dbTest3`.* TO 'demo_user'@'1.1.1.1'",
	"GRANT SELECT, SHOW VIEW ON `dbTest4`.* TO 'demo_user'@'1.1.1.1'",
	"GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, SHOW VIEW ON `db%`.* TO 'demo_user'@'1.1.1.1'",
}

func TestBuildPlanSample(t *testing.T) {
	account, err := ParseAccount(`demo_user@'1.1.1.1'`)
	if err != nil {
		t.Fatal(err)
	}
	plan, err := BuildPlan(account, "db%", sampleGrants, nil, nil)
	if err != nil {
		t.Fatal(err)
	}

	wantMerged := []string{"CREATE", "DELETE", "INSERT", "SELECT", "SHOW VIEW", "UPDATE"}
	if !slices.Equal(plan.Merged, wantMerged) {
		t.Fatalf("merged = %v, want %v", plan.Merged, wantMerged)
	}
	if !plan.TargetPresent {
		t.Fatal("target should be present")
	}
	if len(plan.Sources) != 5 {
		t.Fatalf("sources = %d, want 5", len(plan.Sources))
	}
	if len(plan.Kept) != 1 {
		t.Fatalf("kept = %v, want the global grant only", plan.Kept)
	}

	// 目标已存在且权限一致, 仍然先 GRANT 一遍确保目标权限存在, 再 REVOKE 其余 4 条
	wantStmts := []string{
		"GRANT CREATE, DELETE, INSERT, SELECT, SHOW VIEW, UPDATE ON `db%`.* TO 'demo_user'@'1.1.1.1'",
		"REVOKE INSERT, SELECT, UPDATE ON `dbTest1`.* FROM 'demo_user'@'1.1.1.1'",
		"REVOKE CREATE, DELETE, INSERT, SELECT, UPDATE ON `dbTest2`.* FROM 'demo_user'@'1.1.1.1'",
		"REVOKE DELETE, INSERT, SELECT, UPDATE ON `dbTest3`.* FROM 'demo_user'@'1.1.1.1'",
		"REVOKE SELECT, SHOW VIEW ON `dbTest4`.* FROM 'demo_user'@'1.1.1.1'",
	}
	if !slices.Equal(plan.Statements, wantStmts) {
		t.Fatalf("statements = %v, want %v", plan.Statements, wantStmts)
	}

	wantGrants := []string{
		"GRANT SHOW DATABASES ON *.* TO 'demo_user'@'1.1.1.1' IDENTIFIED BY PASSWORD '*FAKEPASSWORDHASH0000000000000000000000000000'",
		"GRANT CREATE, DELETE, INSERT, SELECT, SHOW VIEW, UPDATE ON `db%`.* TO 'demo_user'@'1.1.1.1'",
	}
	if !slices.Equal(plan.ExpectedGrants(), wantGrants) {
		t.Fatalf("expected grants = %v", plan.ExpectedGrants())
	}
}

func TestBuildPlanCoverageError(t *testing.T) {
	account := Account{User: "u", Host: "h"}
	grants := []string{
		"GRANT SELECT ON `d%`.* TO 'u'@'h'",
		"GRANT SELECT ON `dbX`.* TO 'u'@'h'",
		"GRANT SELECT ON `other`.* TO 'u'@'h'",
	}
	plan, err := BuildPlan(account, "db%", grants, nil, nil)
	var ce *CoverageError
	if !errors.As(err, &ce) {
		t.Fatalf("expect CoverageError, got %v", err)
	}
	if len(ce.Conflicts) != 1 || ce.Conflicts[0].Pattern != "d%" {
		t.Fatalf("conflicts = %+v", ce.Conflicts)
	}
	if w := ce.Conflicts[0].Witness; !likeMatch("d%", w) || likeMatch("db%", w) {
		t.Fatalf("bad witness %q", w)
	}
	// 示例库名在错误信息里必须可辨认
	if !strings.Contains(ce.Error(), strconv.Quote(ce.Conflicts[0].Witness)) {
		t.Fatalf("witness not quoted in error: %s", ce.Error())
	}
	if plan == nil || len(plan.Original) != 3 {
		t.Fatal("plan with original grants should be returned")
	}
	if len(plan.Statements) != 0 {
		t.Fatalf("no statement should be generated on coverage error, got %v", plan.Statements)
	}
}

func TestBuildPlanNewTarget(t *testing.T) {
	account := Account{User: "u", Host: "h"}
	grants := []string{
		"GRANT SELECT, INSERT ON `dbA`.* TO 'u'@'h'",
		"GRANT DELETE ON `db_B`.* TO 'u'@'h'",
		"GRANT ALL ON `dbc`.* TO 'u'@'h'",
	}
	plan, err := BuildPlan(account, "db%", grants, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(plan.Merged, []string{allPrivileges}) {
		t.Fatalf("merged = %v", plan.Merged)
	}
	if plan.TargetPresent {
		t.Fatal("target should not be present")
	}
	want := []string{
		"GRANT ALL PRIVILEGES ON `db%`.* TO 'u'@'h'",
		"REVOKE INSERT, SELECT ON `dbA`.* FROM 'u'@'h'",
		"REVOKE DELETE ON `db_B`.* FROM 'u'@'h'",
		"REVOKE ALL PRIVILEGES ON `dbc`.* FROM 'u'@'h'",
	}
	if !slices.Equal(plan.Statements, want) {
		t.Fatalf("statements = %#v", plan.Statements)
	}

	after := []string{
		"GRANT ALL PRIVILEGES ON `db%`.* TO 'u'@'h'",
	}
	plan, err = BuildPlan(account, "db%", after, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	// 已收敛, 没有待 REVOKE 的权限, 不产生任何语句
	if plan.Status() != StatusSettled || len(plan.Statements) != 0 {
		t.Fatalf("plan should be settled, status %v statements %v", plan.Status(), plan.Statements)
	}
}

// dbPatternOf 取出语句里 ON `pattern`.* 的库模式, 用于在测试里模拟语句的执行
var stmtPatternRe = regexp.MustCompile("ON `([^`]+)`\\.\\*")

func dbPatternOf(t *testing.T, stmt string) string {
	m := stmtPatternRe.FindStringSubmatch(stmt)
	if m == nil {
		t.Fatalf("no db pattern in %q", stmt)
	}
	return m[1]
}

// apply 模拟在实例上执行一条方案语句后 SHOW GRANTS 输出的变化
func apply(t *testing.T, grants []string, stmt string) []string {
	pat := dbPatternOf(t, stmt)
	var res []string
	if strings.HasPrefix(stmt, "GRANT ") {
		res = append(res, stmt)
	}
	for _, g := range grants {
		// 全局等其它层级的权限行不含 ON `pattern`.*, 原样保留
		if m := stmtPatternRe.FindStringSubmatch(g); m != nil && m[1] == pat {
			continue
		}
		res = append(res, g)
	}
	return res
}

func TestBuildPlanIdempotent(t *testing.T) {
	account := Account{User: "u", Host: "h"}
	for name, grants := range map[string][]string{
		// 目标模式上还没有权限: 先 GRANT 再 REVOKE
		"new target": {
			"GRANT SELECT, INSERT ON `dbA`.* TO 'u'@'h'",
			"GRANT DELETE ON `dbB`.* TO 'u'@'h'",
			"GRANT SELECT ON *.* TO 'u'@'h'",
		},
		// 目标模式上已有部分权限: 先补 GRANT 再 REVOKE
		"existing target": {
			"GRANT SELECT ON `db%`.* TO 'u'@'h'",
			"GRANT INSERT ON `dbA`.* TO 'u'@'h'",
			"GRANT DELETE ON `dbB`.* TO 'u'@'h'",
		},
	} {
		full, err := BuildPlan(account, "db%", grants, nil, nil)
		if err != nil {
			t.Fatal(err)
		}

		// 上一次执行在任意一条语句之后中断(包括已执行过新的 GRANT), 再次 --execute 的结果都与一次完整执行一致
		for n := 0; n <= len(full.Statements); n++ {
			cur := grants
			for _, stmt := range full.Statements[:n] {
				cur = apply(t, cur, stmt)
			}
			again, err := BuildPlan(account, "db%", cur, nil, nil)
			if err != nil {
				t.Fatalf("%s: after %d statements: %v", name, n, err)
			}
			if !slices.Equal(again.ExpectedGrants(), full.ExpectedGrants()) {
				t.Fatalf("%s: after %d statements: expected grants = %v, want %v",
					name, n, again.ExpectedGrants(), full.ExpectedGrants())
			}
			// 只要还有待 REVOKE 的权限, 目标模式上的 GRANT 就会再次输出(幂等), REVOKE 只剩原方案尚未执行的部分;
			// 全部执行完之后已经收敛, 不再产生语句
			want := append(slices.Clone(full.Statements[:1:1]), full.Statements[max(n, 1):]...)
			if n == len(full.Statements) {
				want = nil
			}
			if !slices.Equal(again.Statements, want) {
				t.Fatalf("%s: after %d statements: statements = %v, want %v", name, n, again.Statements, want)
			}
			if n == len(full.Statements) && again.Status() != StatusSettled {
				t.Fatalf("%s: fully executed plan should be settled, got %v", name, again.Status())
			}
		}
	}
}

func TestPlanStatus(t *testing.T) {
	account := Account{User: "u", Host: "h"}
	for _, c := range []struct {
		grants []string
		want   Status
	}{
		{[]string{"GRANT SELECT ON *.* TO 'u'@'h'"}, StatusNothing},
		{[]string{"GRANT SELECT ON `foo`.* TO 'u'@'h'"}, StatusNothing},
		{[]string{"GRANT SELECT ON `db%`.* TO 'u'@'h'"}, StatusSettled},
		{[]string{"GRANT SELECT ON `db%`.* TO 'u'@'h'", "GRANT SELECT ON `dbA`.* TO 'u'@'h'"}, StatusPending},
		{[]string{"GRANT SELECT ON `dbA`.* TO 'u'@'h'"}, StatusPending},
	} {
		plan, err := BuildPlan(account, "db%", c.grants, nil, nil)
		if err != nil {
			t.Fatal(err)
		}
		if plan.Status() != c.want {
			t.Fatalf("grants %v: status = %v, want %v", c.grants, plan.Status(), c.want)
		}
		// 只有存在待 REVOKE 的权限时才产生语句
		if (len(plan.Statements) == 0) != (c.want != StatusPending) {
			t.Fatalf("grants %v: statements = %v under status %v", c.grants, plan.Statements, plan.Status())
		}
	}
}

func TestBuildPlanNewlyCovered(t *testing.T) {
	account := Account{User: "demo_user", Host: "1.1.1.1"}
	inst := &Instance{Databases: []string{"dbTest1", "dbTest2", "dbNew", "other"}}
	plan, err := BuildPlan(account, "db%", sampleGrants[:5], inst, nil)
	if err != nil {
		t.Fatal(err)
	}
	// 目标模式 db% 上还没有权限, dbTest1/dbTest2 已有权限, 只有 dbNew 是合并后新增覆盖的
	if !plan.DatabasesKnown || !slices.Equal(plan.NewlyCovered, []string{"dbNew"}) {
		t.Fatalf("newly covered = %v, known = %v", plan.NewlyCovered, plan.DatabasesKnown)
	}

	// 离线模式不知道实例上有哪些库
	plan, err = BuildPlan(account, "db%", sampleGrants, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	if plan.DatabasesKnown || plan.NewlyCovered != nil {
		t.Fatalf("offline plan should not know databases: %+v", plan)
	}
}

func TestBuildPlanAllDatabasesPattern(t *testing.T) {
	account := Account{User: "u", Host: "h"}
	inst := &Instance{Databases: []string{"dbA", "dbB", "mysql"}}
	plan, err := BuildPlan(account, "%", []string{"GRANT SELECT ON `dbA`.* TO 'u'@'h'"}, inst, nil)
	if err != nil {
		t.Fatal(err)
	}
	// '%' 是库级模式(写入 mysql.db), 不能翻译成全局权限 *.*(写入 mysql.user)
	want := []string{
		"GRANT SELECT ON `%`.* TO 'u'@'h'",
		"REVOKE SELECT ON `dbA`.* FROM 'u'@'h'",
	}
	if !slices.Equal(plan.Statements, want) {
		t.Fatalf("statements = %#v", plan.Statements)
	}
	if !slices.Equal(plan.NewlyCovered, []string{"dbB", "mysql"}) {
		t.Fatalf("newly covered = %v", plan.NewlyCovered)
	}
}

func TestBuildPlanUnsupported(t *testing.T) {
	account := Account{User: "u", Host: "h"}
	for name, c := range map[string]struct {
		grants []string
		inst   *Instance
	}{
		// 带 WITH GRANT OPTION 的库级权限不参与合并, 包括目标模式自身
		"grant option on source": {grants: []string{
			"GRANT SELECT ON `dbA`.* TO 'u'@'h' WITH GRANT OPTION",
			"GRANT SELECT ON `db%`.* TO 'u'@'h'",
		}},
		"grant option on target": {grants: []string{
			"GRANT SELECT ON `db%`.* TO 'u'@'h' WITH GRANT OPTION",
		}},
		"role granted": {grants: []string{
			"GRANT `role1`@`%` TO `u`@`h` WITH ADMIN OPTION",
			"GRANT SELECT ON `db%`.* TO `u'@'h'",
		}},
		"mandatory roles": {grants: []string{"GRANT SELECT ON `db%`.* TO 'u'@'h'"},
			inst: &Instance{MandatoryRoles: "`role1`@`%`"}},
		"partial revokes on": {grants: []string{"GRANT SELECT ON `db%`.* TO 'u'@'h'"},
			inst: &Instance{PartialRevokes: true}},
		"partial revoke line": {grants: []string{
			"GRANT SELECT ON `db%`.* TO 'u'@'h'",
			"REVOKE SELECT ON `dbSecret`.* FROM 'u'@'h'",
		}},
	} {
		plan, err := BuildPlan(account, "db%", c.grants, c.inst, nil)
		var ue *UnsupportedError
		if !errors.As(err, &ue) {
			t.Fatalf("%s: expect UnsupportedError, got %v", name, err)
		}
		if !plan.Incomplete || len(plan.Statements) != 0 {
			t.Fatalf("%s: no statement should be generated, got %v", name, plan.Statements)
		}
		if len(plan.Original) != len(c.grants) {
			t.Fatalf("%s: plan should keep the original grants", name)
		}
		// 不支持的权限形态与覆盖冲突一起报告
		if !strings.Contains(fmt.Sprint(err), "不支持") {
			t.Fatalf("%s: error = %v", name, err)
		}
	}
}

func TestBuildPlanKeepsUnrelatedGrants(t *testing.T) {
	account := Account{User: "u", Host: "h"}
	grants := []string{
		"GRANT SELECT ON `foo%`.* TO 'u'@'h'",
		"GRANT PROXY ON ''@'' TO 'u'@'h' WITH GRANT OPTION",
		"GRANT BACKUP_ADMIN ON *.* TO `u`@`h`",
		"GRANT SELECT ON `db%`.* TO `u`@`h`",
	}
	plan, err := BuildPlan(account, "db%", grants, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	if len(plan.ObjectGrants) != 0 || len(plan.UnknownGrants) != 0 {
		t.Fatalf("object/unknown grants should be empty: %v %v", plan.ObjectGrants, plan.UnknownGrants)
	}
	if len(plan.Kept) != 3 {
		t.Fatalf("kept = %v, want foo%%, proxy and the global grant", plan.Kept)
	}
	// 已收敛, 不产生任何语句
	if len(plan.Statements) != 0 {
		t.Fatalf("statements = %v", plan.Statements)
	}
}

func TestBuildPlanRejectedGrants(t *testing.T) {
	account := Account{User: "u", Host: "h"}
	for name, c := range map[string]struct {
		grants      []string
		wantObject  []string
		wantUnknown []string
	}{
		"table level": {grants: []string{
			"GRANT SELECT ON `dbA`.`t1` TO 'u'@'h'",
		}, wantObject: []string{"GRANT SELECT ON `dbA`.`t1` TO 'u'@'h'"}},
		"column level": {grants: []string{
			"GRANT SELECT (c1, c2) ON `dbA`.`t1` TO `u`@`h`",
		}, wantObject: []string{"GRANT SELECT (c1, c2) ON `dbA`.`t1` TO `u`@`h`"}},
		"routine level": {grants: []string{
			"GRANT EXECUTE ON FUNCTION `dbA`.`f1` TO `u`@`h`",
		}, wantObject: []string{"GRANT EXECUTE ON FUNCTION `dbA`.`f1` TO `u`@`h`"}},
		// 列级写法落在库级上, parseGrantLine 返回错误, 归入无法识别
		"unknown grant": {grants: []string{
			"GRANT SELECT (c1) ON `db`.* TO 'u'@'h'",
		}, wantUnknown: []string{"GRANT SELECT (c1) ON `db`.* TO 'u'@'h'"}},
		"both": {grants: []string{
			"GRANT SELECT ON `dbA`.* TO 'u'@'h'",
			"GRANT SELECT ON `dbA`.`t1` TO 'u'@'h'",
			"GRANT SELECT ON ''@'' TO 'u'@'h'",
		}, wantObject: []string{"GRANT SELECT ON `dbA`.`t1` TO 'u'@'h'"},
			wantUnknown: []string{"GRANT SELECT ON ''@'' TO 'u'@'h'"}},
	} {
		t.Run(name, func(t *testing.T) {
			plan, err := BuildPlan(account, "db%", c.grants, nil, nil)
			var ue *UnsupportedError
			if !errors.As(err, &ue) {
				t.Fatalf("expect UnsupportedError, got %v", err)
			}
			if !slices.Equal(plan.ObjectGrants, c.wantObject) || !slices.Equal(plan.UnknownGrants, c.wantUnknown) {
				t.Fatalf("object = %v, unknown = %v", plan.ObjectGrants, plan.UnknownGrants)
			}
			if !plan.Incomplete || len(plan.Statements) != 0 {
				t.Fatalf("no statement should be generated, got %v", plan.Statements)
			}
			// 不支持的行必须单独展示, 不能混在其它明细里
			var b bytes.Buffer
			plan.Render(&b)
			out := b.String()
			if len(c.wantObject) > 0 && !strings.Contains(out, "对象级权限(表级/列级/例程级), 不支持合并") {
				t.Fatalf("object grants should be shown in a separate section:\n%s", out)
			}
			if len(c.wantUnknown) > 0 && !strings.Contains(out, "无法识别的 GRANT 行") {
				t.Fatalf("unknown grants should be shown in a separate section:\n%s", out)
			}
			for _, line := range append(append([]string{}, c.wantObject...), c.wantUnknown...) {
				if !strings.Contains(out, "  "+line+";") {
					t.Fatalf("grant line %q not shown:\n%s", line, out)
				}
			}
		})
	}
}

func TestBuildPlanForeignGrants(t *testing.T) {
	account := Account{User: "app_user", Host: "%"}
	foreign := []string{
		"GRANT EXECUTE ON `mydb`.* TO 'app_user'@'%'",
		"GRANT CREATE ROUTINE, ALTER ROUTINE ON `mydb`.* TO 'dev_user'@'%'",
		"GRANT PROXY ON ''@'' TO `dev_user`@`%` WITH GRANT OPTION",
	}
	// 8.0 反引号写法和 5.7 单引号写法指向同一账号, 不应报错
	valid := []string{
		"GRANT EXECUTE ON `mydb`.* TO `app_user`@`%`",
	}
	plan, err := BuildPlan(account, "mydb%", append(append([]string{}, foreign[0]), valid...), nil, nil)
	if err != nil {
		t.Fatalf("same account in different quoting should be accepted: %v", err)
	}
	// 两种引号写法指向同一账号, 同一库模式的两行聚合为一条
	if len(plan.ForeignGrants) != 0 || len(plan.Sources) != 1 {
		t.Fatalf("both quoting forms should be merged: %+v", plan)
	}

	for name, opts := range map[string]*Options{
		"default":       nil,
		"allow unknown": {AllowUnknownGrants: true}, // 放行开关不能放行其它账号的行
	} {
		t.Run(name, func(t *testing.T) {
			plan, err := BuildPlan(account, "mydb%", append(append([]string{}, foreign...), valid...), nil, opts)
			var ue *UnsupportedError
			if !errors.As(err, &ue) {
				t.Fatalf("expect UnsupportedError, got %v", err)
			}
			if want := foreign[1:]; !slices.Equal(plan.ForeignGrants, want) {
				t.Fatalf("foreign grants = %v, want %v", plan.ForeignGrants, want)
			}
			if !plan.Incomplete || len(plan.Statements) != 0 || len(plan.Sources) != 0 {
				t.Fatalf("no plan should be generated: %+v", plan)
			}
			var b bytes.Buffer
			plan.Render(&b)
			if !strings.Contains(b.String(), "属于其它账号的 GRANT 行") {
				t.Fatalf("foreign grants should be shown in a separate section:\n%s", b.String())
			}
			for _, line := range foreign[1:] {
				if !strings.Contains(b.String(), "  "+line+";") {
					t.Fatalf("line %q not shown:\n%s", line, b.String())
				}
			}
		})
	}
}

func TestBuildPlanAggregatesSources(t *testing.T) {
	account := Account{User: "u", Host: "h"}
	// 整实例导出文件里的形态: 语句自带分号, 同一账号同一库的行重复出现, 同一库模式也可能分成多行授权
	grants := []string{
		"GRANT SELECT ON `dbA`.* TO 'u'@'h';",
		"GRANT SELECT ON `dbA`.* TO 'u'@'h';",
		"GRANT INSERT ON `dbA`.* TO 'u'@'h';",
		"GRANT ALL ON `dbB`.* TO 'u'@'h';",
		"GRANT SUPER ON *.* TO 'u'@'h';",
	}
	plan, err := BuildPlan(account, "db%", grants, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	want := []Source{
		{Pattern: "dbA", Privileges: []string{"INSERT", "SELECT"}},
		{Pattern: "dbB", Privileges: []string{allPrivileges}},
	}
	if len(plan.Sources) != len(want) {
		t.Fatalf("sources = %+v, want %+v", plan.Sources, want)
	}
	for i, w := range want {
		if plan.Sources[i].Pattern != w.Pattern || !slices.Equal(plan.Sources[i].Privileges, w.Privileges) {
			t.Fatalf("sources = %+v, want %+v", plan.Sources, want)
		}
	}
	// 每个库模式只 REVOKE 一次
	wantStmts := []string{
		"GRANT ALL PRIVILEGES ON `db%`.* TO 'u'@'h'",
		"REVOKE INSERT, SELECT ON `dbA`.* FROM 'u'@'h'",
		"REVOKE ALL PRIVILEGES ON `dbB`.* FROM 'u'@'h'",
	}
	if !slices.Equal(plan.Statements, wantStmts) {
		t.Fatalf("statements = %v, want %v", plan.Statements, wantStmts)
	}
	// 原始权限去掉行尾分号, 渲染时再补上
	for _, line := range plan.Original {
		if strings.HasSuffix(line, ";") {
			t.Fatalf("original line should not end with semicolon: %q", line)
		}
	}
}

func TestReadAccount(t *testing.T) {
	for _, c := range []struct {
		in   string
		want Account
	}{
		{`'u'@'h'`, Account{User: "u", Host: "h"}},
		{"`u`@`h`", Account{User: "u", Host: "h"}},
		{`u@h`, Account{User: "u", Host: "h"}},
		{`'x@y'@'%.example.com'`, Account{User: "x@y", Host: "%.example.com"}},
		{`'a''b'@'h' WITH GRANT OPTION`, Account{User: "a'b", Host: "h"}},
		{`'u'@'h' IDENTIFIED BY PASSWORD '*HASH'`, Account{User: "u", Host: "h"}},
		{`u@h;`, Account{User: "u", Host: "h"}},
	} {
		got, _, err := readAccount(c.in)
		if err != nil || got != c.want {
			t.Fatalf("readAccount(%q) = %+v, %v, want %+v", c.in, got, err, c.want)
		}
	}
	if _, err := grantAccount("GRANT SELECT ON `db`.* TO 'u'@'h'"); err != nil {
		t.Fatal(err)
	}
}

func TestBuildPlanAllowUnknownGrant(t *testing.T) {
	account := Account{User: "u", Host: "h"}
	unknown := "GRANT SELECT (c1) ON `db`.* TO 'u'@'h'" // 列级写法落在库级上, 解析失败
	grants := []string{"GRANT SELECT ON `dbA`.* TO 'u'@'h'", unknown}

	// 默认报错
	if _, err := BuildPlan(account, "db%", grants, nil, nil); !errors.As(err, new(*UnsupportedError)) {
		t.Fatalf("unknown grant should fail by default, got %v", err)
	}

	plan, err := BuildPlan(account, "db%", grants, nil, &Options{AllowUnknownGrants: true})
	if err != nil {
		t.Fatal(err)
	}
	if plan.Incomplete || len(plan.Statements) == 0 {
		t.Fatalf("plan should be usable, incomplete=%v statements=%v", plan.Incomplete, plan.Statements)
	}
	if !slices.Equal(plan.UnknownGrants, []string{unknown}) {
		t.Fatalf("unknown grants = %v", plan.UnknownGrants)
	}
	var b bytes.Buffer
	plan.Render(&b)
	if !strings.Contains(b.String(), "已通过 --allow-unknown-grant 放行") {
		t.Fatalf("allowed unknown grants should still be shown:\n%s", b.String())
	}
}

func TestParseGrantLine(t *testing.T) {
	g, err := parseGrantLine("GRANT SELECT, insert,SHOW VIEW ON `db%`.* TO 'u'@'h' WITH GRANT OPTION;")
	if err != nil {
		t.Fatal(err)
	}
	if g.level != levelDB || g.dbPattern != "db%" || !g.grantOption {
		t.Fatalf("got %+v", g)
	}
	if !slices.Equal(g.privileges, []string{"SELECT", "INSERT", "SHOW VIEW"}) {
		t.Fatalf("privileges = %v", g.privileges)
	}

	g, err = parseGrantLine("GRANT SELECT (c1, c2) ON `db`.`t` TO 'u'@'h'")
	if err != nil || g.level != levelTable || g.dbPattern != "db" || g.table != "t" {
		t.Fatalf("got %+v, err %v", g, err)
	}

	g, err = parseGrantLine("GRANT SELECT ON *.* TO 'u'@'h' IDENTIFIED BY PASSWORD '*ABC'")
	if err != nil || g.level != levelGlobal {
		t.Fatalf("got %+v, err %v", g, err)
	}

	if _, err = parseGrantLine("GRANT SELECT (c1) ON `db`.* TO 'u'@'h'"); err == nil {
		t.Fatal("column privilege on db level should fail")
	}
}

func TestParseAccount(t *testing.T) {
	for in, want := range map[string]Account{
		`xxx@1.1.1.1`:     {User: "xxx", Host: "1.1.1.1"},
		`xxx@'1.1.1.1'`:   {User: "xxx", Host: "1.1.1.1"},
		"'xxx'@`1.1.1.1`": {User: "xxx", Host: "1.1.1.1"},
		`x@y@%.a`:         {User: "x@y", Host: "%.a"},
	} {
		got, err := ParseAccount(in)
		if err != nil || got != want {
			t.Fatalf("ParseAccount(%q) = %+v, %v, want %+v", in, got, err, want)
		}
	}
	if _, err := ParseAccount("xxx"); err == nil {
		t.Fatal("account without host should fail")
	}
	got := Account{User: "a'b", Host: "h"}.String()
	if got != `'a''b'@'h'` {
		t.Fatalf("account = %s", got)
	}
}

func TestRenderStopsWhenNoStatements(t *testing.T) {
	for name, c := range map[string]struct {
		grants []string
		status Status
	}{
		// 没有可整理项 / 已收敛时不产生语句, 输出到整理语句为止
		"nothing": {grants: []string{"GRANT SELECT ON *.* TO 'u'@'h'"}, status: StatusNothing},
		"settled": {grants: []string{"GRANT SELECT ON `db%`.* TO 'u'@'h'"}, status: StatusSettled},
		// 有待执行的语句时, 后面才输出预期整理结果
		"pending": {grants: []string{"GRANT SELECT ON `dbA`.* TO 'u'@'h'"}, status: StatusPending},
	} {
		t.Run(name, func(t *testing.T) {
			plan, err := BuildPlan(Account{User: "u", Host: "h"}, "db%", c.grants, nil, nil)
			if err != nil {
				t.Fatal(err)
			}
			var b bytes.Buffer
			plan.Render(&b)
			// 预期整理结果按可执行的 SQL 输出, 行尾可能带分号
			out := strings.TrimSuffix(strings.TrimSpace(b.String()), ";")
			if plan.Status() != c.status {
				t.Fatalf("status = %v, want %v", plan.Status(), c.status)
			}

			if c.status == StatusPending {
				expected := plan.ExpectedGrants()
				if !strings.HasSuffix(out, expected[len(expected)-1]) {
					t.Fatalf("render output should end with expected grants:\n%s", out)
				}
				return
			}
			if want := "(无需整理: " + c.status.String() + ")"; !strings.HasSuffix(out, want) {
				t.Fatalf("render output should stop at %q:\n%s", want, out)
			}
		})
	}
}

func TestRenderCoverageSection(t *testing.T) {
	account := Account{User: "u", Host: "h"}
	for name, c := range map[string]struct {
		inst        *Instance
		wantSection bool // 是否输出 "权限范围变化" 一节
	}{
		// 已有库级权限已经覆盖了目标范围内的现存库, 没有新增覆盖时不输出
		"no new coverage": {inst: &Instance{Databases: []string{"dbA", "other"}}},
		"newly covered":   {inst: &Instance{Databases: []string{"dbA", "dbNew"}}, wantSection: true},
		// 离线模式不知道现存库, 仍然提示无法判断
		"offline": {wantSection: true},
	} {
		t.Run(name, func(t *testing.T) {
			plan, err := BuildPlan(account, "db%", []string{
				"GRANT SELECT ON `dbA`.* TO 'u'@'h'",
			}, c.inst, nil)
			if err != nil {
				t.Fatal(err)
			}
			var b bytes.Buffer
			plan.Render(&b)
			if got := strings.Contains(b.String(), "权限范围变化"); got != c.wantSection {
				t.Fatalf("coverage section shown = %v, want %v:\n%s", got, c.wantSection, b.String())
			}
		})
	}
}

func TestComparePatterns(t *testing.T) {
	cases := []struct {
		a, b               string
		onlyA, onlyB, both bool
	}{
		{a: "dbTest1", b: "db%", onlyB: true, both: true},
		{a: "d%", b: "db%", onlyA: true, both: true},
		{a: "db_", b: "db%", onlyB: true, both: true},
		{a: "db%", b: "db%%", both: true},
		{a: "dbc%", b: "db%", onlyB: true, both: true},
		{a: "foo%", b: "db%", onlyA: true, onlyB: true},
		{a: "%x", b: "db%", onlyA: true, onlyB: true, both: true},
		{a: "db%x", b: "db%", onlyB: true, both: true},
		{a: "d_a%", b: "db%", onlyA: true, onlyB: true, both: true},
		{a: "db_", b: "db__", onlyA: true, onlyB: true},
		{a: "d%b", b: "db%", onlyA: true, onlyB: true, both: true},
	}
	for i, c := range cases {
		got := comparePatterns(c.a, c.b)
		if got.onlyA != c.onlyA || got.onlyB != c.onlyB || got.both != c.both {
			t.Fatalf("case %d %q vs %q: got %+v", i, c.a, c.b, got)
		}
		// 示例库名不限定具体值, 但必须真实体现对应的覆盖关系
		if got.onlyA != (got.witnessOnlyA != "") || got.onlyB != (got.witnessOnlyB != "") ||
			got.both != (got.witnessBoth != "") {
			t.Fatalf("case %d: witness missing, got %+v", i, got)
		}
		if w := got.witnessOnlyA; w != "" && (!likeMatch(c.a, w) || likeMatch(c.b, w)) {
			t.Fatalf("case %d: bad witnessOnlyA %q", i, w)
		}
		if w := got.witnessOnlyB; w != "" && (!likeMatch(c.b, w) || likeMatch(c.a, w)) {
			t.Fatalf("case %d: bad witnessOnlyB %q", i, w)
		}
		if w := got.witnessBoth; w != "" && (!likeMatch(c.a, w) || !likeMatch(c.b, w)) {
			t.Fatalf("case %d: bad witnessBoth %q", i, w)
		}
	}
}

func TestLikeMatch(t *testing.T) {
	cases := []struct {
		pattern, s string
		want       bool
	}{
		{"db%", "db", true},
		{"db%", "dbA", true},
		{"db%", "da", false},
		{"db_", "dbA", true},
		{"db_", "db", false},
		{"db_", "dbAB", false},
		{"d%b", "db", true},
		{"d%b", "dxxb", true},
		{"d%b", "dxx", false},
		{"dbA", "dbA", true},
		{"dbA", "dba", false},
		{"a_b%", "a%b", true},
	}
	for i, c := range cases {
		if got := likeMatch(c.pattern, c.s); got != c.want {
			t.Fatalf("case %d likeMatch(%q, %q) = %v, want %v", i, c.pattern, c.s, got, c.want)
		}
	}
}
