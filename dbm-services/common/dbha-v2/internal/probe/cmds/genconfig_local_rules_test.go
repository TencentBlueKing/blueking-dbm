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

package cmds

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"dbm-services/common/dbha-v2/internal/probe/config"
)

const (
	backendGroupKV = "cluster_type=tendbha,machine_type=backend,ip=127.0.0.1,port=3306,user=u"
	proxyGroupKV   = "cluster_type=tendbha,machine_type=proxy,ip=127.0.0.1,port=4000,admin_port=5000,user=u"
)

func parseOneGroup(t *testing.T, in localModeInput) config.LocalInstanceGroup {
	t.Helper()
	groups, err := parseInstanceGroups(in)
	if err != nil || len(groups) != 1 {
		t.Fatalf("parse groups: %+v, err: %v", groups, err)
	}
	return groups[0]
}

func TestParseInstanceGroups_ExplicitEmptyPasswordWins(t *testing.T) {
	t.Setenv(envProbePasswd, "from-env")

	g := parseOneGroup(t, markChanged(localModeInput{
		passwd: "from-flag", instances: []string{backendGroupKV + ",passwd="},
	}, FlagPasswd))
	if g.Password != "" {
		t.Fatal("group passwd= must stay empty despite --passwd and the environment")
	}

	g = parseOneGroup(t, markChanged(localModeInput{instances: []string{backendGroupKV}}, FlagPasswd))
	if g.Password != "" {
		t.Fatal("explicit --passwd \"\" must stay empty instead of using the environment")
	}

	g = parseOneGroup(t, localModeInput{instances: []string{backendGroupKV}})
	if g.Password != "from-env" {
		t.Fatalf("unset group and flag should use the environment, got: %q", g.Password)
	}

	shortcut := markChanged(localModeInput{
		clusterType: "tendbha", machineType: "backend", port: "3306", user: "u",
	}, FlagClusterType, FlagMachineType, FlagPort, FlagUser, FlagPasswd)
	if g = parseOneGroup(t, shortcut); g.Password != "" {
		t.Fatal("shortcut group with explicit --passwd \"\" must stay empty")
	}

	t.Setenv(envProbePasswd, "")
	if err := os.Unsetenv(envProbePasswd); err != nil {
		t.Fatal(err)
	}
	if g = parseOneGroup(t, localModeInput{instances: []string{backendGroupKV}}); g.Password != "" {
		t.Fatalf("nothing set must leave the password empty, got: %q", g.Password)
	}
}

func TestParseInstanceGroups_AdminCredentials(t *testing.T) {
	t.Setenv(envProbeAdminPasswd, "from-admin-env")
	t.Setenv("ADMIN_PWD", "from-group-admin-env")

	g := parseOneGroup(t, localModeInput{instances: []string{proxyGroupKV + ",admin_user=a,admin_passwd_env=ADMIN_PWD"}})
	if g.AdminUser != "a" || g.AdminPassword != "from-group-admin-env" {
		t.Fatalf("admin_passwd_env: %+v", g)
	}

	g = parseOneGroup(t, localModeInput{instances: []string{proxyGroupKV}})
	if g.AdminUser != "" || g.AdminPassword != "" {
		t.Fatal("ambient admin password must not reach a group without admin_user")
	}

	groups, err := parseInstanceGroups(markChanged(localModeInput{
		adminUser: "flag-admin", instances: []string{backendGroupKV, proxyGroupKV},
	}, FlagAdminUser))
	if err != nil {
		t.Fatal(err)
	}
	if groups[0].AdminUser != "" || groups[1].AdminUser != "flag-admin" || groups[1].AdminPassword != "from-admin-env" {
		t.Fatalf("--admin-user should fill only the mysql-proxy group: %+v", groups)
	}

	g = parseOneGroup(t, markChanged(localModeInput{
		adminUser: "flag-admin", instances: []string{proxyGroupKV},
	}, FlagAdminUser, FlagAdminPasswd))
	if g.AdminUser != "flag-admin" || g.AdminPassword != "" {
		t.Fatalf("explicit --admin-passwd \"\" must stay empty: %+v", g)
	}
	if err := validateInstanceGroups([]config.LocalInstanceGroup{g}); err != nil {
		t.Fatalf("admin user with empty password should pass: %v", err)
	}

	for _, kv := range []string{"admin_passwd=x,admin_passwd_env=ADMIN_PWD", "admin_passwd_env=ADMIN_PWD,admin_passwd=x"} {
		_, err := parseInstanceGroups(localModeInput{instances: []string{proxyGroupKV + ",admin_user=a," + kv}})
		if err == nil || !strings.Contains(err.Error(), "admin_passwd and admin_passwd_env are mutually exclusive") {
			t.Fatalf("admin password exclusion (%s): %v", kv, err)
		}
	}
}

func TestValidateInstanceGroups_AdminCredentialRules(t *testing.T) {
	cases := []struct {
		name, kv, want string
	}{
		{"non-proxy admin user", backendGroupKV + ",admin_user=a", "only apply to mysql-proxy"},
		{"non-proxy empty admin user", backendGroupKV + ",admin_user=", ""},
		{"admin password without user", proxyGroupKV + ",admin_passwd=x", "admin_passwd requires admin_user"},
		{"mysql empty password", backendGroupKV + ",passwd=", ""},
	}
	for _, c := range cases {
		groups, err := parseInstanceGroups(localModeInput{instances: []string{c.kv}})
		if err != nil {
			t.Fatalf("%s: parse: %v", c.name, err)
		}
		err = validateInstanceGroups(groups)
		if c.want == "" && err != nil {
			t.Fatalf("%s: unexpected error: %v", c.name, err)
		}
		if c.want != "" && (err == nil || !strings.Contains(err.Error(), c.want)) {
			t.Fatalf("%s: want %q, got: %v", c.name, c.want, err)
		}
	}
}

func TestValidateLocalModeFlags_GroupFieldsNeedGroups(t *testing.T) {
	for _, flag := range []string{FlagUser, FlagInstanceRole, FlagAdminPort, FlagAccessLayer} {
		_, err := validateLocalModeFlags(markChanged(localModeInput{}, flag))
		if err == nil || !strings.Contains(err.Error(), "requires instance parameters") ||
			!strings.Contains(err.Error(), "pass all groups again") {
			t.Fatalf("--%s alone: %v", flag, err)
		}
	}
	for _, flag := range []string{FlagGseEndpoint, FlagHarvestInterval} {
		if _, err := validateLocalModeFlags(markChanged(localModeInput{}, flag)); err != nil {
			t.Fatalf("--%s alone should be allowed: %v", flag, err)
		}
	}
	if _, err := validateLocalModeFlags(localModeInput{cloudIDChanged: true}); err != nil {
		t.Fatalf("--cloud-id alone should be allowed: %v", err)
	}

	_, err := validateLocalModeFlags(markChanged(localModeInput{clearLocalMetadata: true}, FlagUser))
	if err == nil || !strings.Contains(err.Error(), FlagClearLocalMetadata) {
		t.Fatalf("clear with --user: %v", err)
	}
}

// Overlay flags would keep localMetadataFile in probe.yaml while the clear deletes the sidecar.
func TestValidateLocalModeFlags_ClearRejectsOverlayFlags(t *testing.T) {
	for _, flag := range []string{FlagGseEndpoint, FlagHarvestInterval} {
		_, err := validateLocalModeFlags(markChanged(localModeInput{clearLocalMetadata: true}, flag))
		if err == nil || !strings.Contains(err.Error(), "--"+FlagClearLocalMetadata+" cannot be combined with --"+flag) {
			t.Fatalf("clear with --%s: %v", flag, err)
		}
	}
	in := markChanged(localModeInput{clearLocalMetadata: true}, FlagLocalMetadataFile)
	if _, err := validateLocalModeFlags(in); err != nil {
		t.Fatalf("clear with --%s should be allowed: %v", FlagLocalMetadataFile, err)
	}
}

func TestValidateLocalModeFlags_ExplicitEmptyClusterType(t *testing.T) {
	in := markChanged(localModeInput{}, FlagClusterType)
	if !in.hasInstanceFlags() || !in.isLocalMode(config.Configuration{}, false) {
		t.Fatal("explicit --cluster-type \"\" must enter local mode")
	}
	groups, err := validateLocalModeFlags(in)
	if err != nil {
		t.Fatal(err)
	}
	if err := validateInstanceGroups(groups); err == nil || !strings.Contains(err.Error(), "cluster_type is required") {
		t.Fatalf("empty cluster type: %v", err)
	}
}

func TestValidateLocalModeFlags_InstanceRejectsSingleGroupFlags(t *testing.T) {
	for _, flag := range []string{FlagAccessLayer, FlagClusterID} {
		_, err := validateLocalModeFlags(markChanged(localModeInput{instances: []string{backendGroupKV}}, flag))
		if err == nil || !strings.Contains(err.Error(), "access_layer=") || !strings.Contains(err.Error(), flag) {
			t.Fatalf("--instance with --%s: %v", flag, err)
		}
	}
}

func TestValidateLocalModeFlags_AdminFlagsMustApply(t *testing.T) {
	_, err := validateLocalModeFlags(markChanged(localModeInput{
		adminUser: "a", instances: []string{backendGroupKV},
	}, FlagAdminUser))
	if err == nil || !strings.Contains(err.Error(), "only apply to mysql-proxy groups") {
		t.Fatalf("--admin-user without proxy groups: %v", err)
	}

	_, err = validateLocalModeFlags(markChanged(localModeInput{
		adminPasswd: "x", instances: []string{proxyGroupKV},
	}, FlagAdminPasswd))
	if err == nil || !strings.Contains(err.Error(), "requires --admin-user") {
		t.Fatalf("--admin-passwd without admin user: %v", err)
	}

	t.Setenv(envProbeAdminPasswd, "ambient")
	if _, err := validateLocalModeFlags(localModeInput{instances: []string{proxyGroupKV}}); err != nil {
		t.Fatalf("ambient admin password without admin user must not error: %v", err)
	}
}

func TestWriteConfigAndSidecar_ClearWritesProbeFirst(t *testing.T) {
	dir := t.TempDir()
	probe := filepath.Join(dir, "probe.yaml")
	if err := os.WriteFile(probe, []byte("name: probe\nlocalMetadataFile: side\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	stuck := filepath.Join(dir, "side")
	if err := os.MkdirAll(filepath.Join(stuck, "keep"), 0o755); err != nil {
		t.Fatal(err)
	}

	st := localModeState{isClear: true, sidecarAbs: stuck}
	if err := writeConfigAndSidecar(probe, "name: probe\n", st); err != nil {
		t.Fatalf("a failed sidecar delete must not fail the command: %v", err)
	}
	got, err := os.ReadFile(probe)
	if err != nil || strings.Contains(string(got), "localMetadataFile") {
		t.Fatalf("probe.yaml must drop the sidecar reference first: %s, err: %v", got, err)
	}
	if _, err := os.Stat(stuck); err != nil {
		t.Fatalf("undeletable sidecar should remain: %v", err)
	}

	side := filepath.Join(dir, "side.yaml")
	if err := os.WriteFile(side, []byte("groups: []\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := writeConfigAndSidecar(probe, "name: probe\n", localModeState{isClear: true, sidecarAbs: side}); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(side); !os.IsNotExist(err) {
		t.Fatalf("sidecar should be removed after a clear: %v", err)
	}
}

func TestWriteConfigAndSidecar_WritesSidecar(t *testing.T) {
	dir := t.TempDir()
	probe := filepath.Join(dir, "probe.yaml")
	side := filepath.Join(dir, "side.yaml")
	spec := config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{{
		ClusterType: "tendbha", MachineType: "backend", IP: "127.0.0.1", Ports: []int{3306}, User: "u",
	}}}
	st := localModeState{isLocal: true, spec: spec, sidecarAbs: side}
	if err := writeConfigAndSidecar(probe, "name: probe\nlocalMetadataFile: side.yaml\n", st); err != nil {
		t.Fatal(err)
	}
	got, err := config.LoadLocalSpec(side)
	if err != nil || len(got.Groups) != 1 {
		t.Fatalf("sidecar: %+v, err: %v", got, err)
	}
	if raw, err := os.ReadFile(probe); err != nil || !strings.Contains(string(raw), "localMetadataFile") {
		t.Fatalf("probe.yaml: %s, err: %v", raw, err)
	}
}
