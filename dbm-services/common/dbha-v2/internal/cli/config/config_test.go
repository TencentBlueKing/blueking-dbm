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

package config

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const testYAML = `admin:
  endpoint: "http://127.0.0.1:50060"
  timeout: 5s
storage:
  endpoint: "127.0.0.1:3306"
  user: "file-user"
  password: "file-password"
  timeout: 3s
`

func clearEnv(t *testing.T) {
	t.Helper()

	for _, k := range []string{EnvAdminEndpoint, EnvAdminTimeout, EnvStorageEndpoint, EnvStorageUser,
		EnvStoragePassword, EnvStorageTimeout, EnvTimezone} {
		t.Setenv(k, "")
	}
}

func writeConfig(t *testing.T, mode os.FileMode) string {
	t.Helper()

	path := filepath.Join(t.TempDir(), "cli.yaml")
	if err := os.WriteFile(path, []byte(testYAML), mode); err != nil {
		t.Fatalf("write config failed: %v", err)
	}

	if err := os.Chmod(path, mode); err != nil {
		t.Fatalf("chmod config failed: %v", err)
	}

	return path
}

func TestLoadPriority(t *testing.T) {
	clearEnv(t)
	path := writeConfig(t, 0o600)

	t.Setenv(EnvStorageUser, "env-user")
	t.Setenv(EnvStoragePassword, "env-password")
	t.Setenv(EnvAdminEndpoint, "http://127.0.0.1:1")

	cfg, warnings, err := Load(path, Overrides{AdminEndpoint: "http://127.0.0.1:2", StorageTimeout: "7s"})
	if err != nil {
		t.Fatalf("Load failed: %v", err)
	}

	if len(warnings) != 0 {
		t.Errorf("unexpected warnings: %v", warnings)
	}

	if cfg.Admin.Endpoint != "http://127.0.0.1:2" {
		t.Errorf("flag must win, admin.endpoint: %s", cfg.Admin.Endpoint)
	}

	if cfg.Storage.User != "env-user" || cfg.Storage.Password != "env-password" {
		t.Errorf("env must override file, storage: %+v", cfg.Storage)
	}

	if cfg.Storage.Endpoint != "127.0.0.1:3306" || cfg.Admin.Timeout != 5*time.Second {
		t.Errorf("file values lost: %+v", cfg)
	}

	if cfg.Storage.Timeout != 7*time.Second {
		t.Errorf("storage.timeout: %s, want 7s", cfg.Storage.Timeout)
	}
}

func TestTimezonePriority(t *testing.T) {
	clearEnv(t)
	path := filepath.Join(t.TempDir(), "cli.yaml")
	if err := os.WriteFile(path, []byte("timezone: Asia/Shanghai\n"), 0o600); err != nil {
		t.Fatalf("write config failed: %v", err)
	}

	t.Setenv(EnvTimezone, "UTC")
	cfg, _, err := Load(path, Overrides{})
	if err != nil {
		t.Fatalf("Load failed: %v", err)
	}
	if cfg.Timezone != "Asia/Shanghai" || cfg.Storage.Timezone != "Asia/Shanghai" {
		t.Fatalf("file must win over env for timezone, cfg: %+v", cfg)
	}

	cfg, _, err = Load(path, Overrides{Timezone: "America/New_York"})
	if err != nil {
		t.Fatalf("Load with override failed: %v", err)
	}
	if cfg.Timezone != "America/New_York" || cfg.Storage.Timezone != "America/New_York" {
		t.Fatalf("flag must win for timezone, cfg: %+v", cfg)
	}

	cfg, _, err = Load("", Overrides{})
	if err != nil {
		t.Fatalf("Load from env failed: %v", err)
	}
	if cfg.Timezone != "UTC" || cfg.Storage.Timezone != "UTC" {
		t.Fatalf("env timezone not applied: %+v", cfg)
	}
}

func TestTimezoneValidation(t *testing.T) {
	clearEnv(t)
	if _, _, err := Load("", Overrides{Timezone: "Mars/Phobos"}); err == nil ||
		!strings.Contains(err.Error(), "invalid timezone") {
		t.Fatalf("invalid timezone must fail, err: %v", err)
	}
}

func TestLoadMissingFileUsesDefaults(t *testing.T) {
	clearEnv(t)

	cfg, _, err := Load(filepath.Join(t.TempDir(), "absent.yaml"), Overrides{})
	if err != nil {
		t.Fatalf("Load failed: %v", err)
	}

	if cfg.Admin.Timeout != DefaultAdminTimeout || cfg.Storage.Timeout != DefaultStorageTimeout {
		t.Fatalf("defaults not applied: %+v", cfg)
	}
	if cfg.Storage.Timezone != DefaultStorageTimezone {
		t.Fatalf("default storage timezone = %s, want %s", cfg.Storage.Timezone, DefaultStorageTimezone)
	}

	if cfg.ValidateAdmin() == nil || cfg.ValidateStorage() == nil {
		t.Fatal("empty config must fail validation")
	}
}

func TestLoadWarnsOnWidePermission(t *testing.T) {
	clearEnv(t)
	path := writeConfig(t, 0o644)

	_, warnings, err := Load(path, Overrides{})
	if err != nil {
		t.Fatalf("Load failed: %v", err)
	}

	if len(warnings) != 1 || !strings.Contains(warnings[0], "0644") {
		t.Fatalf("warnings: %v, want one permission warning", warnings)
	}

	if strings.Contains(warnings[0], "file-password") {
		t.Fatal("warning must not contain the password")
	}
}

func TestLoadInvalidTimeout(t *testing.T) {
	clearEnv(t)

	if _, _, err := Load("", Overrides{AdminTimeout: "abc"}); err == nil {
		t.Fatal("invalid admin timeout must fail")
	}

	t.Setenv(EnvStorageTimeout, "xyz")
	if _, _, err := Load("", Overrides{}); err == nil {
		t.Fatal("invalid storage timeout from env must fail")
	}
}

func TestValidateIsPerBackend(t *testing.T) {
	t.Parallel()

	adminOnly := &Config{Admin: AdminConfig{Endpoint: "127.0.0.1:50060"}}
	if adminOnly.ValidateAdmin() != nil || adminOnly.ValidateStorage() == nil {
		t.Fatal("admin-only config must pass admin and fail storage validation")
	}

	storageOnly := &Config{Storage: StorageConfig{Endpoint: "127.0.0.1:3306", User: "u"}}
	if storageOnly.ValidateStorage() != nil || storageOnly.ValidateAdmin() == nil {
		t.Fatal("storage-only config must pass storage and fail admin validation")
	}
}

func TestSaveAtomicOmitsEmptyBlocksAndKeeps0600(t *testing.T) {
	clearEnv(t)
	t.Setenv(EnvStoragePassword, "env-secret-pw")

	dir := t.TempDir()
	path := filepath.Join(dir, "cli.yaml")

	fileCfg := &Config{Admin: AdminConfig{Endpoint: "http://127.0.0.1:50060"}}
	if err := SaveAtomic(path, fileCfg); err != nil {
		t.Fatalf("SaveAtomic failed: %v", err)
	}

	info, err := os.Stat(path)
	if err != nil {
		t.Fatalf("stat saved config failed: %v", err)
	}

	if info.Mode().Perm() != 0o600 {
		t.Fatalf("mode = %04o, want 0600", info.Mode().Perm())
	}

	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("read saved config failed: %v", err)
	}

	text := string(raw)
	if strings.Contains(text, "storage") || strings.Contains(text, "timeout") ||
		strings.Contains(text, "env-secret-pw") {
		t.Fatalf("saved YAML must omit empty storage, zero timeouts and env secrets: %q", text)
	}

	resolved, err := Resolve(fileCfg, Overrides{AdminTimeout: "3s"})
	if err != nil {
		t.Fatalf("Resolve failed: %v", err)
	}

	if resolved.Storage.Password != "env-secret-pw" || resolved.Admin.Timeout != 3*time.Second {
		t.Fatalf("resolved = %+v", resolved)
	}

	if fileCfg.Storage.Password != "" || fileCfg.Admin.Timeout != 0 {
		t.Fatalf("Resolve mutated fileCfg: %+v", fileCfg)
	}
}

func TestShippedTemplateLeavesConnectionFieldsEmpty(t *testing.T) {
	clearEnv(t)

	path := filepath.Join("..", "..", "..", ConfigRelPath)
	info, err := os.Stat(path)
	if err != nil {
		t.Fatalf("stat template failed, errmsg: %s", err)
	}
	if !info.Mode().IsRegular() {
		t.Fatal("template must be a regular file")
	}
	cfg, _, err := LoadFile(path)
	if err != nil {
		t.Fatalf("read template failed, errmsg: %s", err)
	}

	if cfg.Admin.Endpoint != "" || cfg.Storage.Endpoint != "" || cfg.Storage.User != "" || cfg.Storage.Password != "" {
		t.Fatal("template must leave connection fields empty")
	}

	if cfg.Admin.Timeout != 30*time.Second || cfg.Storage.Timeout != 10*time.Second {
		t.Fatalf("template timeouts, admin: %s, storage: %s", cfg.Admin.Timeout, cfg.Storage.Timeout)
	}

	if cfg.ValidateAdmin() == nil || cfg.ValidateStorage() == nil {
		t.Fatal("unfilled template must fail validation")
	}
}

func TestSaveAtomicRejectsMissingDirAndPreservesExistingOnFailure(t *testing.T) {
	t.Parallel()

	if err := SaveAtomic("", &Config{}); err == nil || !strings.Contains(err.Error(), "empty") {
		t.Fatalf("empty path err: %v", err)
	}

	missingParent := filepath.Join(t.TempDir(), "no-such-dir", "cli.yaml")
	err := SaveAtomic(missingParent, &Config{Storage: StorageConfig{Password: "s3cr3t"}})
	if err == nil || !strings.Contains(err.Error(), "config directory does not exist") {
		t.Fatalf("missing parent err: %v", err)
	}

	if strings.Contains(err.Error(), "s3cr3t") {
		t.Fatalf("error leaked password: %v", err)
	}

	if _, statErr := os.Stat(filepath.Dir(missingParent)); !os.IsNotExist(statErr) {
		t.Fatalf("SaveAtomic must not create parent directory: %v", statErr)
	}

	// Replace a directory at target path fails on Rename while keeping directory entries clean.
	dir := t.TempDir()
	blockingTarget := filepath.Join(dir, "cli.yaml")
	if err := os.Mkdir(blockingTarget, 0o755); err != nil {
		t.Fatalf("mkdir blocking target failed: %v", err)
	}

	err = SaveAtomic(blockingTarget, &Config{Storage: StorageConfig{Password: "s3cr3t"}})
	if err == nil || strings.Contains(err.Error(), "s3cr3t") {
		t.Fatalf("rename over dir err: %v", err)
	}

	entries, _ := os.ReadDir(dir)
	if len(entries) != 1 || entries[0].Name() != "cli.yaml" {
		t.Fatalf("temp file leaked in %s: %v", dir, entries)
	}
}
