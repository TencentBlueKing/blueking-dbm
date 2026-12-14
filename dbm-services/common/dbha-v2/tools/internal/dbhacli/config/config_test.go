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
		EnvStoragePassword, EnvStorageTimeout} {
		t.Setenv(k, "")
	}
}

func writeConfig(t *testing.T, mode os.FileMode) string {
	t.Helper()

	path := filepath.Join(t.TempDir(), "dbhacli.yaml")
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

func TestLoadMissingFileUsesDefaults(t *testing.T) {
	clearEnv(t)

	cfg, _, err := Load(filepath.Join(t.TempDir(), "absent.yaml"), Overrides{})
	if err != nil {
		t.Fatalf("Load failed: %v", err)
	}

	if cfg.Admin.Timeout != DefaultAdminTimeout || cfg.Storage.Timeout != DefaultStorageTimeout {
		t.Fatalf("defaults not applied: %+v", cfg)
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
