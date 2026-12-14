/**
 * MIT License
 *
 * Copyright (c) 2023 腾讯蓝鲸
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

package main

import (
	"bytes"
	"context"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/config"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/page"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/session"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/shell"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/storage"

	"gorm.io/driver/mysql"
	"gorm.io/gorm"
	gormlogger "gorm.io/gorm/logger"
)

var errStoragePath = errors.New("storage path used")

type testApp struct {
	*app
	out      *bytes.Buffer
	errOut   *bytes.Buffer
	exitCode int
	closed   atomic.Bool
}

// newTestApp builds an app whose storage is a dry-run gorm DB (or openErr) and whose
// Admin endpoint is adminURL.
func newTestApp(t *testing.T, adminURL string, openErr error) *testApp {
	t.Helper()

	ta := &testApp{app: newApp(), out: &bytes.Buffer{}, errOut: &bytes.Buffer{}, exitCode: -1}
	ta.stdout, ta.stderr, ta.stdin = ta.out, ta.errOut, strings.NewReader("")
	ta.configFile = filepath.Join(t.TempDir(), "absent.yaml")
	ta.isTerminal = func() bool { return false }
	ta.exit = func(code int) { ta.exitCode = code }
	ta.newSession = func(*config.Config) *session.Session {
		sess := session.New(&config.Config{
			Admin:   config.AdminConfig{Endpoint: adminURL, Timeout: 5 * time.Second},
			Storage: config.StorageConfig{Endpoint: "127.0.0.1:3306", User: "u", Timeout: time.Second},
		})
		sess.SetStoreOpener(func(context.Context, config.StorageConfig) (*storage.Store, error) {
			if openErr != nil {
				return nil, openErr
			}
			return dryRunStore(t, func() { ta.closed.Store(true) }), nil
		})
		return sess
	}

	return ta
}

func dryRunStore(t *testing.T, onClose func()) *storage.Store {
	t.Helper()

	db, err := gorm.Open(mysql.New(mysql.Config{
		DSN:                       "user:pass@tcp(127.0.0.1:3306)/dbha_data",
		SkipInitializeWithVersion: true,
	}), &gorm.Config{DryRun: true, DisableAutomaticPing: true, Logger: gormlogger.Default.LogMode(gormlogger.Silent)})
	if err != nil {
		t.Fatalf("open dry run db failed: %v", err)
	}

	store := storage.NewWithDB(db, time.Second, onClose)
	store.SetTxRunner(func(ctx context.Context, fn func(tx *gorm.DB) error) error {
		return fn(db.WithContext(ctx))
	})

	return store
}

func (ta *testApp) pipe(t *testing.T, input string) error {
	t.Helper()

	if _, err := ta.session(); err != nil {
		t.Fatalf("session failed: %v", err)
	}

	return shell.RunPipe(context.Background(), strings.NewReader(input), ta.out, ta.errOut, ta.newShellRootCmd)
}

func TestShellTreeShape(t *testing.T) {
	t.Parallel()

	ta := newTestApp(t, "", nil)
	shellRoot := ta.newShellRootCmd()

	for _, name := range []string{flagConfig, flagAdminEndpoint, flagStorageEndpoint, flagStorageUser,
		flagStoragePassword, flagStorageTimeout, flagAdminTimeout} {
		if shellRoot.PersistentFlags().Lookup(name) != nil {
			t.Errorf("shell tree must not register connection flag --%s", name)
		}
	}

	if shellRoot.PersistentFlags().Lookup(flagOutput) == nil {
		t.Error("shell tree must keep --output")
	}

	names := map[string]bool{}
	for _, c := range shellRoot.Commands() {
		names[c.Name()] = true
	}

	if names[cmdUseShell] || !names[cmdUseExit] || !names[cmdUseNext] || !names[cmdUseSwitchLog] {
		t.Fatalf("shell commands = %v", names)
	}

	names = map[string]bool{}
	for _, c := range ta.newRootCmd().Commands() {
		names[c.Name()] = true
	}

	if !names[cmdUseShell] || names[cmdUseExit] || names[cmdUseNext] {
		t.Fatalf("non-interactive commands = %v", names)
	}
}

func TestShellFlagsDoNotLeakBetweenLines(t *testing.T) {
	t.Parallel()

	var hits atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		hits.Add(1)
		_, _ = io.WriteString(w, `{"data":[{"uid":1,"sw_id":1,"ip":"127.0.0.1","port":3306}],"code":0}`)
	}))
	t.Cleanup(srv.Close)

	ta := newTestApp(t, srv.URL, errStoragePath)

	err := ta.pipe(t, "switch-log --sw-id 1 --ip 127.0.0.1 --port 3306\nswitch-log --ip 127.0.0.1 --port 3306\n")
	if !errors.Is(err, shell.ErrLinesFailed) {
		t.Fatalf("err: %v, want the second line to fail on storage", err)
	}

	if hits.Load() != 1 {
		t.Fatalf("admin hits = %d, want 1", hits.Load())
	}

	if strings.Contains(ta.errOut.String(), "line: 1") ||
		!strings.Contains(ta.errOut.String(), "line: 2, errmsg: "+errStoragePath.Error()) {
		t.Fatalf("second line must use storage, not a leaked --sw-id: %q", ta.errOut.String())
	}
}

func TestShellRejectsConnectionFlagsAndNesting(t *testing.T) {
	t.Parallel()

	ta := newTestApp(t, "", nil)

	err := ta.pipe(t, "status --storage-endpoint 127.0.0.1:1 --ip 127.0.0.1 --port 3306\nshell\n-c x servers\n")
	if !errors.Is(err, shell.ErrLinesFailed) {
		t.Fatalf("err: %v", err)
	}

	for _, want := range []string{
		"line: 1, errmsg: unknown flag: --storage-endpoint",
		`line: 2, errmsg: unknown command "shell"`,
		"line: 3, errmsg: unknown shorthand flag: 'c'",
	} {
		if !strings.Contains(ta.errOut.String(), want) {
			t.Errorf("stderr missing %q: %q", want, ta.errOut.String())
		}
	}
}

func TestNextContinuesLastPage(t *testing.T) {
	t.Parallel()

	ta := newTestApp(t, "", nil)

	if err := ta.pipe(t, "next\n"); err == nil ||
		!strings.Contains(ta.errOut.String(), "no previous paginated command") {
		t.Fatalf("next without history: err: %v, stderr: %q", err, ta.errOut.String())
	}

	sess, _ := ta.session()
	scope := page.Scope(cmdUseSwitchLog, "127.0.0.1", "3306", "0", "")
	sess.SetLastPage(session.LastPage{
		Args:       []string{cmdUseSwitchLog, "--ip=127.0.0.1", "--port=3306"},
		NextCursor: page.Encode(page.Cursor{Command: cmdUseSwitchLog, Scope: scope, ID: 10}),
		HasMore:    true,
	})

	ta.errOut.Reset()
	if err := ta.pipe(t, "next\n"); err != nil {
		t.Fatalf("next failed: %v, stderr: %q", err, ta.errOut.String())
	}

	if !strings.Contains(ta.out.String(), "SWITCH_ID") {
		t.Fatalf("next must rerun switch-log, stdout: %q", ta.out.String())
	}

	if last := sess.GetLastPage(); last == nil || last.HasMore {
		t.Fatalf("last page after final page = %+v", last)
	}

	ta.out.Reset()
	if err := ta.pipe(t, "n\n"); err != nil || !strings.Contains(ta.out.String(), "no more results") {
		t.Fatalf("next after the last page: err: %v, stdout: %q", err, ta.out.String())
	}
}

func TestRecordPageDropsCursorAndAll(t *testing.T) {
	t.Parallel()

	ta := newTestApp(t, "", nil)

	if err := ta.pipe(t, "switch-log --ip 127.0.0.1 --port 3306 --limit 5 --all -o json\n"); err != nil {
		t.Fatalf("pipe failed: %v, stderr: %q", err, ta.errOut.String())
	}

	sess, _ := ta.session()
	last := sess.GetLastPage()
	if last == nil {
		t.Fatal("paginated command must be recorded")
	}

	args := strings.Join(last.Args, " ")
	for _, want := range []string{"switch-log", "--ip=127.0.0.1", "--port=3306", "--limit=5"} {
		if !strings.Contains(args, want) {
			t.Errorf("args %q missing %q", args, want)
		}
	}

	if strings.Contains(args, "--all") || strings.Contains(args, "--cursor") {
		t.Fatalf("args %q must not keep --all or --cursor", args)
	}
}

func TestExitClosesSession(t *testing.T) {
	t.Parallel()

	ta := newTestApp(t, "", nil)

	if err := ta.pipe(t, "status --ip 127.0.0.1 --port 3306\nquit\n"); err != nil {
		t.Fatalf("pipe failed: %v, stderr: %q", err, ta.errOut.String())
	}

	if ta.exitCode != 0 || !ta.closed.Load() {
		t.Fatalf("exit code: %d, store closed: %v", ta.exitCode, ta.closed.Load())
	}
}

func TestRootWithoutTerminal(t *testing.T) {
	t.Parallel()

	ta := newTestApp(t, "", nil)

	if err := ta.execute(context.Background()); err != nil {
		t.Fatalf("root without terminal failed: %v", err)
	}

	if !strings.Contains(ta.out.String(), "Usage:") {
		t.Fatalf("root without terminal must print help: %q", ta.out.String())
	}
}

func TestShellCommandReadsPipedStdin(t *testing.T) {
	t.Parallel()

	ta := newTestApp(t, "", nil)
	ta.stdin = strings.NewReader("# only a comment\nnext\n")

	root := ta.newRootCmd()
	root.SetArgs([]string{cmdUseShell})

	err := root.ExecuteContext(context.Background())
	if !errors.Is(err, shell.ErrLinesFailed) || !strings.Contains(ta.errOut.String(), "line: 2") {
		t.Fatalf("err: %v, stderr: %q", err, ta.errOut.String())
	}
}

func TestInvalidOutputRejected(t *testing.T) {
	t.Parallel()

	ta := newTestApp(t, "", nil)

	root := ta.newRootCmd()
	root.SetArgs([]string{cmdUseStatus, "--ip", "127.0.0.1", "--port", "3306", "-o", "xml"})

	if err := root.ExecuteContext(context.Background()); err == nil || !strings.Contains(err.Error(), "output") {
		t.Fatalf("err: %v, want invalid output", err)
	}
}
