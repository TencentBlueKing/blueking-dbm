package mysql

import (
	"encoding/json"
	"io"
	"os"
	"strings"
	"testing"

	"dbm-services/mysql/db-tools/dbactuator/pkg/components"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql-priv-tidy/pkg/dbmerge"
)

// captureStdout 捕获 fn 执行期间写到标准输出的内容
func captureStdout(t *testing.T, fn func() error) (string, error) {
	t.Helper()
	old := os.Stdout
	r, w, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	os.Stdout = w
	runErr := fn()
	_ = w.Close()
	os.Stdout = old
	b, err := io.ReadAll(r)
	if err != nil {
		t.Fatal(err)
	}
	_ = r.Close()
	return string(b), runErr
}

func TestPrivMergeDBCompInitFillsAdminAccount(t *testing.T) {
	comp := PrivMergeDBComp{
		GeneralParam: &components.GeneralParam{
			RuntimeAccountParam: components.RuntimeAccountParam{
				MySQLAccountParam: components.MySQLAccountParam{
					MySQLAdminAccount: components.MySQLAdminAccount{AdminUser: "admin", AdminPwd: "pwd"},
				},
			},
		},
		Params: PrivMergeDBParam{},
	}
	if err := comp.Init(); err != nil {
		t.Fatal(err)
	}
	if comp.Params.Host != "127.0.0.1" || comp.Params.Port != 3306 {
		t.Fatalf("host/port = %q/%d, want 127.0.0.1/3306", comp.Params.Host, comp.Params.Port)
	}
	if comp.Params.LoginUser != "admin" || comp.Params.LoginPassword != "pwd" {
		t.Fatalf("login account = %q/%q, want admin/pwd", comp.Params.LoginUser, comp.Params.LoginPassword)
	}

	// 显式指定登录账号时不被覆盖
	comp.Params.LoginUser, comp.Params.LoginPassword = "root", "rootpwd"
	if err := comp.Init(); err != nil {
		t.Fatal(err)
	}
	if comp.Params.LoginUser != "root" || comp.Params.LoginPassword != "rootpwd" {
		t.Fatalf("login account = %q/%q, want root/rootpwd", comp.Params.LoginUser, comp.Params.LoginPassword)
	}
}

func TestPrivMergeDBCompRunJSONOnError(t *testing.T) {
	comp := PrivMergeDBComp{
		Params: PrivMergeDBParam{
			Host:            "127.0.0.1",
			Port:            3306,
			TargetUser:      "u@h",
			TargetDbPattern: "db%",
			Output:          "json",
		},
	}
	out, err := captureStdout(t, comp.Run)
	if err == nil {
		t.Fatal("expect error when neither dry_run nor execute is set")
	}
	out = strings.TrimSpace(out)
	if !strings.HasPrefix(out, "<ctx>") || !strings.HasSuffix(out, "</ctx>") {
		t.Fatalf("json output should be wrapped in <ctx>, got %q", out)
	}
	body := strings.TrimSuffix(strings.TrimPrefix(out, "<ctx>"), "</ctx>")
	var got dbmerge.Result
	if jerr := json.Unmarshal([]byte(body), &got); jerr != nil {
		t.Fatalf("invalid json in ctx: %v\n%s", jerr, body)
	}
	if got.Error == "" {
		t.Fatalf("expect error field in json result: %+v", got)
	}
}
