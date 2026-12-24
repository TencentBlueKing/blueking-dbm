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

package discover

import (
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/cli/config"
)

const validAdminYAML = `web:
  listenAddress: "0.0.0.0:50060"
storage:
  endpoint: "127.0.0.1:3306"
  user: "root"
  password: "  adm1n-s3cr3t  "
`

func clearConfigEnv(t *testing.T) {
	t.Helper()

	for _, k := range []string{
		config.EnvAdminEndpoint, config.EnvAdminTimeout, config.EnvStorageEndpoint,
		config.EnvStorageUser, config.EnvStoragePassword, config.EnvStorageTimeout, config.EnvTimezone,
	} {
		t.Setenv(k, "")
	}
}

func writeAdminFile(t *testing.T, root, content string, mode os.FileMode) string {
	t.Helper()

	etcDir := filepath.Join(root, "etc")
	if err := os.MkdirAll(etcDir, 0o755); err != nil {
		t.Fatalf("mkdir etc failed: %v", err)
	}

	p := filepath.Join(etcDir, "admin.yaml")
	if err := os.WriteFile(p, []byte(content), mode); err != nil {
		t.Fatalf("write admin.yaml failed: %v", err)
	}

	if err := os.Chmod(p, mode); err != nil {
		t.Fatalf("chmod admin.yaml failed: %v", err)
	}

	return p
}

func newLinuxTTYEnv(t *testing.T, exe, wd, defRoot, input string, errBuf *bytes.Buffer) Env {
	t.Helper()

	return Env{
		GOOS:         "linux",
		Executable:   func() (string, error) { return exe, nil },
		EvalSymlinks: filepath.EvalSymlinks,
		Getwd:        func() (string, error) { return wd, nil },
		DefaultRoot:  defRoot,
		IsTerminal:   func() bool { return true },
		Stdin:        strings.NewReader(input),
		Stderr:       errBuf,
	}
}

func TestNormalizeAdminListenAddress(t *testing.T) {
	t.Parallel()

	valid := map[string]string{
		":50060":                  "http://127.0.0.1:50060",
		"0.0.0.0:50060":           "http://127.0.0.1:50060",
		"tcp://0.0.0.0:50060":     "http://127.0.0.1:50060",
		"http://127.0.0.1:50060/": "http://127.0.0.1:50060",
		"127.0.0.1:50060":         "http://127.0.0.1:50060",
		"[::]:50060":              "http://[::1]:50060",
		"https://[::1]:50060/":    "https://[::1]:50060",
		"  localhost:50060  ":     "http://localhost:50060",
	}

	for in, want := range valid {
		got, ok := NormalizeAdminListenAddress(in)
		if !ok || got != want {
			t.Errorf("NormalizeAdminListenAddress(%q) = (%q, %v), want (%q, true)", in, got, ok, want)
		}
	}

	invalid := []string{
		"", "{{ADMIN_WEB_LISTEN_ADDRESS}}", "ftp://127.0.0.1:50060", "http://127.0.0.1:50060/api",
		"http://u:p@127.0.0.1:50060", "http://127.0.0.1:50060?x=1", "127.0.0.1:0", "127.0.0.1:70000", "bad",
	}

	for _, in := range invalid {
		if got, ok := NormalizeAdminListenAddress(in); ok {
			t.Errorf("NormalizeAdminListenAddress(%q) = %q, want invalid", in, got)
		}
	}
}

func TestLoadAdminConfigPasswordAndSanitization(t *testing.T) {
	t.Parallel()

	root := t.TempDir()
	adminPath := writeAdminFile(t, root, validAdminYAML, 0o640)

	d, err := LoadAdminConfig(adminPath)
	if err != nil {
		t.Fatalf("LoadAdminConfig failed: %v", err)
	}

	if d.AdminEndpoint != "http://127.0.0.1:50060" || d.StoragePassword != "  adm1n-s3cr3t  " {
		t.Fatalf("discovered = %+v", d)
	}

	tplPath := writeAdminFile(t, t.TempDir(), `web:
  listenAddress: "{{ADMIN_WEB_LISTEN_ADDRESS}}"
storage:
  endpoint: "tcp://127.0.0.1:3306"
  user: "{{COMMON_STORAGE_USER}}"
  password: "{{COMMON_STORAGE_PASSWORD}}"
`, 0o600)

	tplDisc, err := LoadAdminConfig(tplPath)
	if err != nil {
		t.Fatalf("LoadAdminConfig template failed: %v", err)
	}

	if tplDisc.AdminEndpoint != "" || tplDisc.StorageUser != "" || tplDisc.StoragePassword != "" ||
		tplDisc.StorageEndpoint != "tcp://127.0.0.1:3306" {
		t.Fatalf("template fields must be ignored: %+v", tplDisc)
	}

	badTypePath := writeAdminFile(t, t.TempDir(), "storage: \"top-secret-pw\"\n", 0o600)
	if _, err := LoadAdminConfig(badTypePath); err == nil || strings.Contains(err.Error(), "top-secret-pw") {
		t.Fatalf("type error must fail without leaking secret: %v", err)
	}
}

func TestCandidateRootsSymlinkRootSlashAndLocking(t *testing.T) {
	clearConfigEnv(t)

	installRoot := t.TempDir()
	adminPath := writeAdminFile(t, installRoot, "web:\n  listenAddress: [broken\n", 0o600)

	binDir := filepath.Join(installRoot, "bin")
	if err := os.MkdirAll(binDir, 0o755); err != nil {
		t.Fatalf("mkdir bin failed: %v", err)
	}

	realBin := filepath.Join(binDir, "dbha-cli")
	if err := os.WriteFile(realBin, []byte("x"), 0o755); err != nil {
		t.Fatalf("write binary failed: %v", err)
	}

	linkDir := filepath.Join(t.TempDir(), "usr", "local", "bin")
	if err := os.MkdirAll(linkDir, 0o755); err != nil {
		t.Fatalf("mkdir linkDir failed: %v", err)
	}

	linkBin := filepath.Join(linkDir, "dbha-cli")
	if err := os.Symlink(realBin, linkBin); err != nil {
		t.Fatalf("symlink failed: %v", err)
	}

	fallbackRoot := t.TempDir()
	writeAdminFile(t, fallbackRoot, validAdminYAML, 0o600)

	var errBuf bytes.Buffer
	env := newLinuxTTYEnv(t, linkBin, "/", fallbackRoot, "yes\n", &errBuf)
	roots := CandidateRoots(env)
	for _, r := range roots {
		if r == "/" {
			t.Fatalf("root slash must never be a candidate: %v", roots)
		}
	}

	_, err := PrepareConfig(context.Background(), Request{Requirement: NeedAdmin}, env)
	if err == nil || !strings.Contains(err.Error(), adminPath) {
		t.Fatalf("must lock first matched broken admin.yaml without falling back: %v", err)
	}
}

func TestCLIConfigPathPriority(t *testing.T) {
	root, wd := t.TempDir(), t.TempDir()
	for _, dir := range []string{root, wd} {
		if err := os.Mkdir(filepath.Join(dir, "etc"), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, "etc", "cli.yaml"), nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	env := newLinuxTTYEnv(t, filepath.Join(root, "bin", "dbha-cli"), wd, "", "", new(bytes.Buffer))
	if got := ResolveConfigPath(false, "", env); got != filepath.Join(root, config.ConfigRelPath) {
		t.Fatalf("expected installation config, got: %s", got)
	}
	explicit := filepath.Join(wd, "custom.yaml")
	if ResolveConfigPath(true, explicit, env) != explicit {
		t.Fatal("explicit path must take priority even before creation")
	}
	env.Executable = func() (string, error) { return filepath.Join(root, "toolkits", "dbha-cli"), nil }
	if got := ResolveConfigPath(false, "", env); got != filepath.Join(wd, config.ConfigRelPath) {
		t.Fatalf("expected working directory config, got: %s", got)
	}
}

func TestCompleteOverridesSkipDiscovery(t *testing.T) {
	clearConfigEnv(t)
	root := t.TempDir()
	writeAdminFile(t, root, validAdminYAML, 0o600)
	var stderr bytes.Buffer
	env := newLinuxTTYEnv(t, "", root, "", "yes\n", &stderr)
	t.Setenv(config.EnvAdminEndpoint, "http://127.0.0.1:50060")
	for _, req := range []Request{
		{Requirement: NeedAdmin},
		{Requirement: NeedStorage, Overrides: config.Overrides{StorageEndpoint: "127.0.0.1:3306", StorageUser: "reader"}},
	} {
		if _, err := PrepareConfig(context.Background(), req, env); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := os.Stat(filepath.Join(root, config.ConfigRelPath)); !os.IsNotExist(err) || stderr.Len() != 0 {
		t.Fatal("complete overrides must not prompt or persist")
	}
}

func TestPrepareConfigDefaultInstallRootRoundTrip(t *testing.T) {
	clearConfigEnv(t)

	installRoot := t.TempDir()
	adminPath := writeAdminFile(t, installRoot, validAdminYAML, 0o640)
	realBin := filepath.Join(installRoot, "bin", "dbha-cli")
	emptyWD := t.TempDir()

	var errBuf bytes.Buffer
	env := newLinuxTTYEnv(t, realBin, emptyWD, "", "YES\n", &errBuf)

	cfg, err := PrepareConfig(context.Background(), Request{Requirement: NeedAdmin}, env)
	if err != nil {
		t.Fatalf("PrepareConfig failed: %v", err)
	}

	if strings.Contains(errBuf.String(), "adm1n-s3cr3t") ||
		!strings.Contains(errBuf.String(), "storage.password: configured") {
		t.Fatalf("preview leaked or missed password status: %q", errBuf.String())
	}

	savedPath := filepath.Join(installRoot, config.ConfigRelPath)
	info, err := os.Stat(savedPath)
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("saved file stat = %v, err = %v", info, err)
	}

	adminInfo, err := os.Stat(adminPath)
	if err != nil || adminInfo.Mode().Perm() != 0o640 {
		t.Fatalf("admin.yaml mode changed: %v, %v", adminInfo, err)
	}

	if cfg.Storage.Password != "  adm1n-s3cr3t  " || cfg.Admin.Endpoint != "http://127.0.0.1:50060" {
		t.Fatalf("effective cfg = %+v", cfg)
	}

	// Second run from the same empty working directory without TTY must load the saved file directly.
	env.IsTerminal = func() bool { return false }
	env.Stdin = strings.NewReader("")
	errBuf.Reset()

	cfg2, err := PrepareConfig(context.Background(), Request{Requirement: NeedStorage}, env)
	if err != nil || cfg2.Storage.User != "root" || errBuf.Len() != 0 {
		t.Fatalf("second run cfg = %+v, err = %v, stderr = %q", cfg2, err, errBuf.String())
	}
}

func TestPrepareConfigEnvIsolationAndAccountRules(t *testing.T) {
	clearConfigEnv(t)
	t.Setenv(config.EnvStoragePassword, "env-only-pw")

	installRoot := t.TempDir()
	writeAdminFile(t, installRoot, validAdminYAML, 0o600)
	cfgPath := filepath.Join(t.TempDir(), "cli.yaml")

	var errBuf bytes.Buffer
	env := newLinuxTTYEnv(t, "", installRoot, "", "yes\n", &errBuf)

	cfg, err := PrepareConfig(context.Background(), Request{
		Requirement:    NeedStorage,
		ConfigFile:     cfgPath,
		ConfigExplicit: true,
		Overrides:      config.Overrides{AdminTimeout: "3s"},
	}, env)
	if err != nil {
		t.Fatalf("PrepareConfig failed: %v", err)
	}

	if cfg.Storage.Password != "env-only-pw" || cfg.Admin.Timeout != 3*time.Second {
		t.Fatalf("effective cfg = %+v", cfg)
	}

	raw, _ := os.ReadFile(cfgPath)
	if strings.Contains(string(raw), "env-only-pw") || strings.Contains(string(raw), "adm1n-s3cr3t") ||
		strings.Contains(string(raw), "3s") {
		t.Fatalf("saved YAML leaked env/discovered password or flag timeout: %q", string(raw))
	}

	// Different storage.user in file must not receive admin.yaml's password.
	clearConfigEnv(t)
	roPath := filepath.Join(t.TempDir(), "ro.yaml")
	_ = os.WriteFile(roPath, []byte("storage:\n  user: dbha_ro\n"), 0o600)
	env.Stdin = strings.NewReader("yes\n")

	roCfg, err := PrepareConfig(context.Background(), Request{
		Requirement: NeedStorage, ConfigFile: roPath, ConfigExplicit: true,
	}, env)
	if err != nil || roCfg.Storage.User != "dbha_ro" || roCfg.Storage.Password != "" {
		t.Fatalf("mismatched user must not get admin password: %+v, err: %v", roCfg, err)
	}
}

func TestPrepareConfigDropsIncompleteOptionalSideAndTempUserFlag(t *testing.T) {
	clearConfigEnv(t)

	installRoot := t.TempDir()
	writeAdminFile(t, installRoot, `web:
  listenAddress: "127.0.0.1:50060"
storage:
  endpoint: "127.0.0.1:3306"
  user: "{{COMMON_STORAGE_USER}}"
  password: "pw"
`, 0o600)

	cfgPath := filepath.Join(t.TempDir(), "cli.yaml")
	var errBuf bytes.Buffer
	env := newLinuxTTYEnv(t, "", installRoot, "", "yes\n", &errBuf)

	if _, err := PrepareConfig(context.Background(), Request{
		Requirement: NeedAdmin, ConfigFile: cfgPath, ConfigExplicit: true,
	}, env); err != nil {
		t.Fatalf("NeedAdmin failed: %v", err)
	}

	raw, _ := os.ReadFile(cfgPath)
	if strings.Contains(string(raw), "storage") {
		t.Fatalf("incomplete optional storage block must be omitted: %q", string(raw))
	}

	// Temporary --storage-user matching admin.yaml while fileCfg has no user must not write orphan password.
	fullRoot := t.TempDir()
	writeAdminFile(t, fullRoot, validAdminYAML, 0o600)
	flagUserPath := filepath.Join(t.TempDir(), "flaguser.yaml")
	env = newLinuxTTYEnv(t, "", fullRoot, "", "yes\n", &errBuf)

	if _, err := PrepareConfig(context.Background(), Request{
		Requirement:    NeedStorage,
		ConfigFile:     flagUserPath,
		ConfigExplicit: true,
		Overrides:      config.Overrides{StorageUser: "root"},
	}, env); err != nil {
		t.Fatalf("flag user PrepareConfig failed: %v", err)
	}

	flagRaw, _ := os.ReadFile(flagUserPath)
	if strings.Contains(string(flagRaw), "password") || strings.Contains(string(flagRaw), "adm1n-s3cr3t") {
		t.Fatalf("must not write password without user in fileCfg: %q", string(flagRaw))
	}
}

func TestPrepareConfigGatesDeclineAndSignalCancel(t *testing.T) {
	clearConfigEnv(t)

	// Non-Linux must not read admin.yaml even if wd has one.
	root := t.TempDir()
	writeAdminFile(t, root, "web:\n  listenAddress: [broken\n", 0o600)
	var errBuf bytes.Buffer
	nonLinux := newLinuxTTYEnv(t, "", root, "", "yes\n", &errBuf)
	nonLinux.GOOS = "darwin"

	err := func() error {
		_, e := PrepareConfig(context.Background(), Request{Requirement: NeedAdmin}, nonLinux)
		return e
	}()
	if err == nil || !strings.Contains(err.Error(), "only supported on linux") ||
		!strings.Contains(err.Error(), "admin.endpoint") {
		t.Fatalf("non-linux err: %v", err)
	}

	// Non-TTY gate.
	nonTTY := newLinuxTTYEnv(t, "", root, "", "yes\n", &errBuf)
	nonTTY.IsTerminal = func() bool { return false }
	if _, err := PrepareConfig(context.Background(), Request{Requirement: NeedStorage}, nonTTY); err == nil ||
		!strings.Contains(err.Error(), "needs a terminal") {
		t.Fatalf("non-tty err: %v", err)
	}

	// Explicit empty path and missing parent directory gates.
	validRoot := t.TempDir()
	writeAdminFile(t, validRoot, validAdminYAML, 0o600)
	errBuf.Reset()
	ttyEnv := newLinuxTTYEnv(t, "", validRoot, "", "yes\n", &errBuf)

	if _, err := PrepareConfig(context.Background(), Request{
		Requirement: NeedAdmin, ConfigFile: "", ConfigExplicit: true,
	}, ttyEnv); err == nil || errBuf.Len() != 0 {
		t.Fatalf("empty -c must fail before prompting: err=%v, stderr=%q", err, errBuf.String())
	}

	missingDirCfg := filepath.Join(t.TempDir(), "absent-dir", "cli.yaml")
	if _, err := PrepareConfig(context.Background(), Request{
		Requirement: NeedAdmin, ConfigFile: missingDirCfg, ConfigExplicit: true,
	}, ttyEnv); err == nil || errBuf.Len() != 0 {
		t.Fatalf("missing parent dir must fail before prompting: err=%v, stderr=%q", err, errBuf.String())
	}

	// Decline ("no", "y", empty, EOF) and context cancellation while blocked on stdin.
	cfgPath := filepath.Join(t.TempDir(), "declined.yaml")
	for _, ans := range []string{"no\n", "y\n", "\n", ""} {
		ttyEnv.Stdin = strings.NewReader(ans)
		if _, err := PrepareConfig(context.Background(), Request{
			Requirement: NeedAdmin, ConfigFile: cfgPath, ConfigExplicit: true,
		}, ttyEnv); err == nil || !strings.Contains(err.Error(), "discovery declined") {
			t.Fatalf("answer %q must decline: %v", ans, err)
		}
	}

	if _, statErr := os.Stat(cfgPath); !os.IsNotExist(statErr) {
		t.Fatalf("declined discovery must not create config file: %v", statErr)
	}

	pr, pw := io.Pipe()
	defer pw.Close()
	ctx, cancel := context.WithCancel(context.Background())
	ttyEnv.Stdin = pr
	go func() {
		time.Sleep(20 * time.Millisecond)
		cancel()
	}()

	if _, err := PrepareConfig(ctx, Request{
		Requirement: NeedAdmin, ConfigFile: cfgPath, ConfigExplicit: true,
	}, ttyEnv); !errors.Is(err, context.Canceled) {
		t.Fatalf("cancel err = %v, want context.Canceled", err)
	}
}

func TestPrepareConfigPartialSummaryDegradesAndRespectsCancelOrWriteError(t *testing.T) {
	clearConfigEnv(t)

	// Wide-permission file with only admin configured: non-TTY summary degrades and still prints warning.
	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "cli.yaml")
	_ = os.WriteFile(cfgPath, []byte("admin:\n  endpoint: http://127.0.0.1:50060\n"), 0o644)
	_ = os.Chmod(cfgPath, 0o644)

	var errBuf bytes.Buffer
	nonTTY := newLinuxTTYEnv(t, "", t.TempDir(), "", "", &errBuf)
	nonTTY.IsTerminal = func() bool { return false }

	storageOnly, err := PrepareConfig(context.Background(), Request{
		Requirement: NeedSummary,
		Overrides:   config.Overrides{StorageEndpoint: "127.0.0.1:3306", StorageUser: "reader"},
	}, nonTTY)
	if err != nil || storageOnly.ValidateStorage() != nil || storageOnly.ValidateAdmin() == nil || errBuf.Len() != 0 {
		t.Fatal("non-interactive summary must allow storage alone without prompting")
	}

	cfg, err := PrepareConfig(context.Background(), Request{
		Requirement: NeedSummary, ConfigFile: cfgPath, ConfigExplicit: true,
	}, nonTTY)
	if err != nil || cfg.Admin.Endpoint == "" || !strings.Contains(errBuf.String(), "0644") {
		t.Fatalf("partial non-tty summary: cfg=%+v, err=%v, stderr=%q", cfg, err, errBuf.String())
	}

	// Linux TTY with broken admin.yaml or declined prompt still lets partial summary proceed without writing.
	brokenRoot := t.TempDir()
	writeAdminFile(t, brokenRoot, "web: [broken\n", 0o600)
	errBuf.Reset()
	ttyBroken := newLinuxTTYEnv(t, "", brokenRoot, "", "no\n", &errBuf)

	if _, err := PrepareConfig(context.Background(), Request{
		Requirement: NeedSummary, Overrides: config.Overrides{AdminEndpoint: "http://127.0.0.1:50060"},
	}, ttyBroken); err != nil {
		t.Fatalf("partial summary with broken admin.yaml must degrade: %v", err)
	}

	goodRoot := t.TempDir()
	writeAdminFile(t, goodRoot, validAdminYAML, 0o600)
	ttyDecline := newLinuxTTYEnv(t, "", goodRoot, "", "no\n", &errBuf)

	if _, err := PrepareConfig(context.Background(), Request{
		Requirement: NeedSummary, Overrides: config.Overrides{AdminEndpoint: "http://127.0.0.1:50060"},
	}, ttyDecline); err != nil {
		t.Fatalf("partial summary declined must still proceed: %v", err)
	}

	// Write failure after "yes" and context cancel must fail even for partial summary.
	blockDir := filepath.Join(t.TempDir(), "as-dir.yaml")
	_ = os.Mkdir(blockDir, 0o755)
	ttyYes := newLinuxTTYEnv(t, "", goodRoot, "", "yes\n", &errBuf)

	if _, err := PrepareConfig(context.Background(), Request{
		Requirement:    NeedSummary,
		ConfigFile:     blockDir,
		ConfigExplicit: true,
		Overrides:      config.Overrides{AdminEndpoint: "http://127.0.0.1:50060"},
	}, ttyYes); err == nil {
		t.Fatal("write failure after yes must fail partial summary")
	}

	canceledCtx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := PrepareConfig(canceledCtx, Request{
		Requirement: NeedSummary, Overrides: config.Overrides{AdminEndpoint: "http://127.0.0.1:50060"},
	}, ttyYes); !errors.Is(err, context.Canceled) {
		t.Fatalf("canceled partial summary must fail: %v", err)
	}
}
