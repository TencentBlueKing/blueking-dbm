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
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/cli/config"
	"dbm-services/common/dbha-v2/internal/cli/discover"
	"dbm-services/common/dbha-v2/internal/cli/handler"
	"dbm-services/common/dbha-v2/internal/cli/session"
	"dbm-services/common/dbha-v2/internal/cli/storage"

	"gorm.io/driver/mysql"
	"gorm.io/gorm"
	gormlogger "gorm.io/gorm/logger"
)

type testApp struct {
	*app
	out    *bytes.Buffer
	errOut *bytes.Buffer
	closed atomic.Bool
}

func clearEnv(t *testing.T) {
	t.Helper()

	for _, k := range []string{
		config.EnvAdminEndpoint, config.EnvAdminTimeout, config.EnvStorageEndpoint,
		config.EnvStorageUser, config.EnvStoragePassword, config.EnvStorageTimeout, config.EnvTimezone,
	} {
		t.Setenv(k, "")
	}
}

func newIsolatedApp(t *testing.T, exe, wd string, tty bool, input string) *testApp {
	t.Helper()

	ta := &testApp{app: newApp(), out: &bytes.Buffer{}, errOut: &bytes.Buffer{}}
	ta.stdout = ta.out
	ta.stderr = ta.errOut
	ta.stdin = strings.NewReader(input)
	ta.isTerminal = func() bool { return tty }
	ta.discoverEnv = func(a *app) discover.Env {
		return discover.Env{
			GOOS:         "linux",
			Executable:   func() (string, error) { return exe, nil },
			EvalSymlinks: filepath.EvalSymlinks,
			Getwd:        func() (string, error) { return wd, nil },
			DefaultRoot:  "",
			IsTerminal:   a.isTerminal,
			Stdin:        a.stdin,
			Stderr:       a.stderr,
		}
	}
	ta.newSession = func(cfg *config.Config) *session.Session {
		sess := session.New(cfg)
		sess.SetStoreOpener(func(context.Context, config.StorageConfig) (*storage.Store, error) {
			return dryRunStore(t, func() { ta.closed.Store(true) }), nil
		})
		return sess
	}

	return ta
}

func (ta *testApp) run(args ...string) error {
	root := ta.newRootCmd()
	root.SetArgs(args)

	return root.ExecuteContext(context.Background())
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

func startMockAdmin(t *testing.T) (*httptest.Server, string) {
	t.Helper()

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/admin/meta/ha-servers":
			_, _ = io.WriteString(w, `{"data":{"servers":[{"role":"admin","ips":["127.0.0.1"]}]},"code":0}`)
		case "/api/admin/switchqueue/":
			_, _ = io.WriteString(w, `{"data":[],"code":0}`)
		case "/api/admin/switchlogs/":
			_, _ = io.WriteString(w, `{"data":[{"uid":1,"sw_id":1,"ip":"127.0.0.1","port":3306}],"code":0}`)
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(srv.Close)

	u, err := url.Parse(srv.URL)
	if err != nil {
		t.Fatalf("parse server url failed: %v", err)
	}

	_, port, err := net.SplitHostPort(u.Host)
	if err != nil {
		t.Fatalf("split host port failed: %v", err)
	}

	return srv, port
}

func writeMockAdminYAML(t *testing.T, root, port string) {
	t.Helper()

	etcDir := filepath.Join(root, "etc")
	if err := os.MkdirAll(etcDir, 0o755); err != nil {
		t.Fatalf("mkdir etc failed: %v", err)
	}

	body := fmt.Sprintf("web:\n  listenAddress: \"127.0.0.1:%s\"\nstorage:\n  endpoint: \"127.0.0.1:3306\"\n"+
		"  user: \"root\"\n  password: \"s3cr3t\"\n", port)
	if err := os.WriteFile(filepath.Join(etcDir, "admin.yaml"), []byte(body), 0o600); err != nil {
		t.Fatalf("write admin.yaml failed: %v", err)
	}
}

func TestRootHelpOnTerminalAndRemovedShellCommands(t *testing.T) {
	clearEnv(t)

	rootDir := t.TempDir()
	writeMockAdminYAML(t, rootDir, "50060")

	for _, tty := range []bool{true, false} {
		ta := newIsolatedApp(t, "", rootDir, tty, "yes\n")
		if err := ta.run(); err != nil {
			t.Fatalf("tty=%v root without args failed: %v", tty, err)
		}

		if !strings.Contains(ta.out.String(), "Usage:") || ta.errOut.Len() != 0 {
			t.Fatalf("tty=%v must only print help without discovery: out=%q, err=%q",
				tty, ta.out.String(), ta.errOut.String())
		}
	}

	ta := newIsolatedApp(t, "", rootDir, true, "yes\n")
	help := newIsolatedApp(t, "", rootDir, true, "yes\n")
	if err := help.run("--help"); err != nil || help.errOut.Len() != 0 || !strings.Contains(help.out.String(), "Usage:") {
		t.Fatal("help must print usage without discovery")
	}
	if err := ta.run(cmdUseVersion); err != nil || ta.errOut.Len() != 0 {
		t.Fatalf("version must not trigger discovery: err=%v, stderr=%q", err, ta.errOut.String())
	}

	for _, removed := range []string{"shell", "exit", "next"} {
		if err := ta.run(removed); err == nil || !strings.Contains(err.Error(), "unknown command") {
			t.Fatalf("command %q must not exist: %v", removed, err)
		}
	}
}

func TestVersionValidatesTimezoneFlag(t *testing.T) {
	clearEnv(t)

	ta := newIsolatedApp(t, "", t.TempDir(), false, "")
	err := ta.run("--timezone", "Mars/Phobos", cmdUseVersion)
	if err == nil || !strings.Contains(err.Error(), "invalid timezone") {
		t.Fatalf("invalid timezone must fail for version, err=%v", err)
	}
}

func TestFlagsValidatedBeforeDiscoveryAndNonPagedIgnoresLimit(t *testing.T) {
	clearEnv(t)

	srv, port := startMockAdmin(t)
	rootDir := t.TempDir()
	writeMockAdminYAML(t, rootDir, port)

	badArgsList := [][]string{
		{cmdUseServers, "--start", "bad"},
		{cmdUseServers, "--start", "2026-01-03T00:00:00Z", "--end", "2026-01-02T00:00:00Z"},
		{cmdUseServers, "--like", "bad\x1b"},
		{cmdUseStatus, "--limit", "0"},
		{cmdUseStatus, "--raw"},
		{cmdUseStatus, "--ip", "127.0.0.1", "--port", "3306", "--all"},
		{cmdUseStatus, "--ip", "127.0.0.1", "--port", "3306", "--no-pager", "--cursor", "bad"},
		{cmdUseSwitchLog, "--uid", "1", "--ip", "127.0.0.1", "--port", "3306", "--no-pager", "--all"},
		{cmdUseProbeVersion, "--no-pager", "--cursor", "bad"},
		{cmdUseStatus, "--ip", "127.0.0.1", "--port", "3306", "-o", "xml"},
		{cmdUseSwitchQueue, "--app", "-1"},
		{cmdUseSwitchQueue, "--app", "0"},
		{cmdUseSwitchQueue, "--app", "1", "--limit", "0"},
		{cmdUseSwitchQueue, "--start", "2026-01-02T00:00:00Z", "--end", "2026-01-02T00:00:00Z"},
		{cmdUseSwitchLog, "--ip", "127.0.0.1", "--port", "3306", "--limit", "0"},
		{cmdUseSwitchLog, "--sw-id", "sw-1", "--limit", "0"},
		{cmdUseSwitchLog, "--uid", "-1"},
		{cmdUseProbeVersion, "--list", "--limit", "0"},
		{cmdUseProbeVersion, "--active-within", "1h", "--start", "2026-01-02T00:00:00Z"},
		{cmdUseProbeVersion, "--active-within", "0", "--start", "2026-01-02T00:00:00Z"},
		{cmdUseSummary, "--active-within", "5m", "--start", "2026-01-02T00:00:00Z"},
		{cmdUseSummary, "--switch-within", "24h", "--end", "2026-01-02T00:00:00Z"},
	}

	for _, args := range badArgsList {
		ta := newIsolatedApp(t, "", rootDir, true, "yes\n")
		if err := ta.run(args...); err == nil {
			t.Fatalf("args %v must fail validation", args)
		}

		if ta.errOut.Len() != 0 {
			t.Fatalf("args %v prompted discovery before validation: %q", args, ta.errOut.String())
		}
	}

	taSummary := newIsolatedApp(t, "", rootDir, false, "")
	if err := taSummary.run("--admin-endpoint", srv.URL, "--storage-endpoint", "127.0.0.1:3306", "--storage-user", "u",
		cmdUseSummary, "--active-within", "0"); err != nil {
		t.Fatalf("summary --active-within 0 must be accepted: %v", err)
	}

	// Non-paged branches (precise status, switch-log --uid and probe-version without --list) ignore --limit.
	taAPI := newIsolatedApp(t, "", t.TempDir(), false, "")
	if err := taAPI.run("--admin-endpoint", srv.URL,
		cmdUseSwitchLog, "--uid", "1", "--ip", "127.0.0.1", "--port", "3306", "--limit", "0", "--no-pager"); err != nil {
		t.Fatalf("switch-log --uid must not validate --limit: %v", err)
	}

	taStatus := newIsolatedApp(t, "", t.TempDir(), false, "")
	if err := taStatus.run("--storage-endpoint", "127.0.0.1:3306", "--storage-user", "u",
		cmdUseStatus, "--ip", "127.0.0.1", "--port", "3306", "--limit", "0", "--no-pager"); err != nil {
		t.Fatalf("precise status must not validate --limit: %v", err)
	}

	taAgg := newIsolatedApp(t, "", t.TempDir(), false, "")
	if err := taAgg.run("--storage-endpoint", "127.0.0.1:3306", "--storage-user", "u",
		cmdUseProbeVersion, "--limit", "0", "--no-pager"); err != nil {
		t.Fatalf("probe-version without --list must not validate --limit: %v", err)
	}
}

// TestPagerHelp checks that only cursor-based commands expose the viewer.
func TestPagerHelp(t *testing.T) {
	for _, cmd := range newApp().newRootCmd().Commands() {
		paged := cmd.Flags().Lookup(flagCursor) != nil
		if (cmd.Flags().Lookup(flagNoPager) != nil) != paged || strings.Contains(cmd.Long, cmdPagerHelp) != paged {
			t.Fatalf("unexpected pager help for %s", cmd.Name())
		}
	}
}

// TestNoPagerOutput compares redirected output with and without explicit opt-out.
func TestNoPagerOutput(t *testing.T) {
	clearEnv(t)
	srv, _ := startMockAdmin(t)
	for _, args := range [][]string{
		{cmdUseStatus}, {cmdUseSwitchLog}, {cmdUseSwitchQueue},
		{cmdUseSwitchQueue, "--app", "1"}, {cmdUseProbeVersion, "--list", "--active-within", "0"},
	} {
		for _, mode := range [][]string{nil, {"-o", "json"}, {"--all"}, {"--all", "-o", "json"}} {
			base := []string{"--admin-endpoint", srv.URL, "--storage-endpoint", "127.0.0.1:3306", "--storage-user", "u"}
			base = append(append(base, args...), mode...)
			auto := newIsolatedApp(t, "", t.TempDir(), false, "")
			off := newIsolatedApp(t, "", t.TempDir(), false, "")
			if err := auto.run(base...); err != nil {
				t.Fatalf("%v: %s", base, err)
			}
			if err := off.run(append(base, "--no-pager")...); err != nil {
				t.Fatalf("%v --no-pager: %s", base, err)
			}
			auto.closeSession()
			off.closeSession()
			if auto.out.String() != off.out.String() || auto.errOut.String() != off.errOut.String() ||
				strings.Contains(auto.out.String(), "\x1b") {
				t.Fatalf("redirected output changed: %v", base)
			}
		}
	}
}

func TestSingleBackendCommandsAndPartialSummaryZeroRegression(t *testing.T) {
	clearEnv(t)

	srv, port := startMockAdmin(t)

	// Admin-only commands work without Storage.
	for _, args := range [][]string{
		{"--admin-endpoint", srv.URL, cmdUseServers},
		{"--admin-endpoint", srv.URL, cmdUseSwitchQueue, "--app", "1"},
		{"--admin-endpoint", srv.URL, cmdUseSwitchLog, "--uid", "1", "--ip", "127.0.0.1", "--port", "3306"},
	} {
		ta := newIsolatedApp(t, "", t.TempDir(), false, "")
		if err := ta.run(args...); err != nil {
			t.Fatalf("admin-only %v failed: %v", args, err)
		}
	}

	// Storage-only commands (including --all JSON pagination) work without Admin.
	for _, args := range [][]string{
		{"--storage-endpoint", "127.0.0.1:3306", "--storage-user", "u", cmdUseSwitchQueue, "--all"},
		{"--storage-endpoint", "127.0.0.1:3306", "--storage-user", "u",
			cmdUseStatus, "--ip", "127.0.0.1", "--port", "3306"},
		{"--storage-endpoint", "127.0.0.1:3306", "--storage-user", "u",
			cmdUseSwitchLog, "--ip", "127.0.0.1", "--port", "3306", "--limit", "5", "--all", "-o", "json"},
	} {
		ta := newIsolatedApp(t, "", t.TempDir(), false, "")
		if err := ta.run(args...); err != nil {
			t.Fatalf("storage-only %v failed: %v", args, err)
		}
	}

	// Partial summary: Linux TTY declined discovery still prints configured Admin side and unavailable Storage.
	rootDir := t.TempDir()
	writeMockAdminYAML(t, rootDir, port)
	taSum := newIsolatedApp(t, "", rootDir, true, "no\n")
	err := taSum.run("--admin-endpoint", srv.URL, cmdUseSummary)
	if err == nil || !strings.Contains(taSum.out.String(), "admin") ||
		!strings.Contains(taSum.out.String(), "unavailable, errmsg:") {
		t.Fatalf("partial summary out=%q, err=%v", taSum.out.String(), err)
	}

	// Summary with neither backend configured must fail before handler.
	taNone := newIsolatedApp(t, "", t.TempDir(), false, "")
	if err := taNone.run(cmdUseSummary); err == nil || !strings.Contains(err.Error(), "config incomplete") {
		t.Fatalf("empty summary err: %v", err)
	}
}

func TestEndToEndDiscoveryWritesInstallRootAndSecondRunLoadsIt(t *testing.T) {
	clearEnv(t)

	_, port := startMockAdmin(t)
	installRoot := t.TempDir()
	writeMockAdminYAML(t, installRoot, port)
	exePath := filepath.Join(installRoot, "bin", "dbha-cli")
	emptyWD := t.TempDir()

	// First run without -c in an empty working directory discovers from installRoot and saves 0600.
	ta1 := newIsolatedApp(t, exePath, emptyWD, true, "yes\n")
	if err := ta1.run(cmdUseServers); err != nil {
		t.Fatalf("first run failed: %v, stderr: %q", err, ta1.errOut.String())
	}

	if strings.Contains(ta1.errOut.String(), "s3cr3t") ||
		!strings.Contains(ta1.errOut.String(), "storage.password: configured") ||
		!strings.Contains(ta1.out.String(), "127.0.0.1") {
		t.Fatalf("first run stdout=%q, stderr=%q", ta1.out.String(), ta1.errOut.String())
	}

	savedCfg := filepath.Join(installRoot, config.ConfigRelPath)
	info, err := os.Stat(savedCfg)
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("saved config stat=%v, err=%v", info, err)
	}

	// Second run without -c and without TTY loads installRoot/etc/cli.yaml automatically.
	ta2 := newIsolatedApp(t, exePath, emptyWD, false, "")
	if err := ta2.run(cmdUseStatus, "--ip", "127.0.0.1", "--port", "3306"); err != nil {
		t.Fatalf("second run without -c failed: %v", err)
	}

	ta2.closeSession()
	if !ta2.closed.Load() {
		t.Fatal("closeSession must close opened store")
	}
}

func TestCommandHelpShowsTimeExamplesAndAllFieldsLike(t *testing.T) {
	t.Parallel()

	timeCmds := []string{
		cmdUseServers, cmdUseSummary, cmdUseSwitchQueue, cmdUseSwitchLog, cmdUseStatus, cmdUseProbeVersion,
	}
	for _, sub := range timeCmds {
		ta := newIsolatedApp(t, "", t.TempDir(), false, "")
		if err := ta.run(sub, "--help"); err != nil {
			t.Fatalf("%s --help failed: %v", sub, err)
		}

		flat := strings.Join(strings.Fields(ta.out.String()), " ")
		if strings.Count(flat, handler.FilterTimeExamples) < 2 {
			t.Fatalf("%s --help must show FilterTimeExamples for --start and --end: %q", sub, ta.out.String())
		}
	}

	likeSpecs := []struct {
		cmd   string
		usage string
	}{
		{cmd: cmdUseServers, usage: flagUsageServerLike},
		{cmd: cmdUseSwitchQueue, usage: flagUsageQueueLike},
		{cmd: cmdUseSwitchLog, usage: flagUsageLogLike},
		{cmd: cmdUseStatus, usage: flagUsageStatusLike},
		{cmd: cmdUseProbeVersion, usage: flagUsageProbeLike},
	}
	for _, spec := range likeSpecs {
		ta := newIsolatedApp(t, "", t.TempDir(), false, "")
		if err := ta.run(spec.cmd, "--help"); err != nil {
			t.Fatalf("%s --help failed: %v", spec.cmd, err)
		}

		flat := strings.Join(strings.Fields(ta.out.String()), " ")
		if !strings.Contains(flat, spec.usage) {
			t.Fatalf("%s --help missing %q in %q", spec.cmd, spec.usage, ta.out.String())
		}
	}
}
