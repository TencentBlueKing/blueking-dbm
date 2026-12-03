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
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/probe/config"
	"dbm-services/common/dbha-v2/pkg/probeconfig"

	"github.com/spf13/cobra"
)

// markChanged records flags as explicitly passed, as parseLocalModeInput does from cobra.
func markChanged(in localModeInput, flags ...string) localModeInput {
	if in.changed == nil {
		in.changed = make(map[string]bool)
	}
	for _, f := range flags {
		in.changed[f] = true
	}
	return in
}

func TestParseInstanceGroups_PasswordEnvAndConflict(t *testing.T) {
	t.Setenv("DBHA_PROBE_PASSWD", "from-env")
	t.Setenv("GROUP_PWD", "from-group-env")

	shortcut := markChanged(localModeInput{
		clusterType: "tendbha", machineType: "backend", port: "3306,3307", user: "shortcut-user",
	}, FlagClusterType, FlagMachineType, FlagPort, FlagUser)
	groups, err := parseInstanceGroups(shortcut)
	if err != nil {
		t.Fatal(err)
	}
	if len(groups) != 1 || groups[0].Password != "from-env" || groups[0].AccessLayer != "storage" {
		t.Fatalf("shortcut group: %+v", groups)
	}
	if err := validateInstanceGroups(groups); err != nil {
		t.Fatal(err)
	}

	in := localModeInput{instances: []string{
		"cluster_type=tendbha,machine_type=backend,ip=127.0.0.1,port=3306,user=u,passwd_env=GROUP_PWD",
		"cluster_type=tendbha,machine_type=proxy,ip=127.0.0.1,port=4000,user=proxy-user,passwd=proxy-pass",
	}}
	groups, err = parseInstanceGroups(in)
	if err != nil {
		t.Fatal(err)
	}
	if groups[0].Password != "from-group-env" || groups[1].AccessLayer != "proxy" {
		t.Fatalf("parsed groups: %+v", groups)
	}
	if err := validateInstanceGroups(groups); err == nil || !strings.Contains(err.Error(), "admin_port") {
		t.Fatalf("mysql-proxy without admin_port: %v", err)
	}

	groups[1].AdminPorts = []int{5000}
	groups = append(groups, groups[0])
	if err := validateInstanceGroups(groups); err == nil || !strings.Contains(err.Error(), "conflicts with group") {
		t.Fatalf("port conflict: %v", err)
	}
}

func TestParseInstanceGroups_RejectsUnknownAndClearMix(t *testing.T) {
	groups, err := parseInstanceGroups(localModeInput{instances: []string{
		"cluster_type=not-a-db,machine_type=backend,port=3306,user=u,passwd=p",
	}})
	if err != nil {
		t.Fatal(err)
	}
	if err := validateInstanceGroups(groups); err == nil || !strings.Contains(err.Error(), "unrecognized") {
		t.Fatalf("unknown cluster: %v", err)
	}
	t.Setenv("DBHA_PROBE_PASSWD", "")
	emptyPwd, err := parseInstanceGroups(localModeInput{instances: []string{
		"cluster_type=tendbha,machine_type=backend,ip=127.0.0.1,port=3306,user=u",
	}})
	if err != nil {
		t.Fatal(err)
	}
	if err := validateInstanceGroups(emptyPwd); err != nil {
		t.Fatalf("mysql with an empty password should pass: %v", err)
	}
	missingUser, err := parseInstanceGroups(localModeInput{instances: []string{
		"cluster_type=tendbha,machine_type=backend,ip=127.0.0.1,port=3306,passwd=p",
	}})
	if err != nil {
		t.Fatal(err)
	}
	if err := validateInstanceGroups(missingUser); err == nil || !strings.Contains(err.Error(), "user is required") {
		t.Fatalf("mysql without user: %v", err)
	}

	_, err = validateLocalModeFlags(localModeInput{
		clearLocalMetadata: true,
		instances:          []string{"cluster_type=tendbha,machine_type=backend,port=3306"},
	})
	if err == nil || !strings.Contains(err.Error(), FlagClearLocalMetadata) {
		t.Fatalf("clear mix: %v", err)
	}
}

func TestResolveLocalSpec_KeepsUntouchedFields(t *testing.T) {
	existing := config.LocalMetadataSpec{
		GseEndpoint: "127.0.0.1:58625", HarvestInterval: "20s",
		HealthDiskWriteDirs: []string{"/data/dbha"},
	}
	in := localModeInput{changed: map[string]bool{}}
	groups := []config.LocalInstanceGroup{{
		ClusterType: "tendbha", MachineType: "backend", IP: "127.0.0.1", Ports: []int{3306},
	}}
	got := resolveLocalSpec(existing, in, groups)
	if got.GseEndpoint != existing.GseEndpoint || got.HarvestInterval != "20s" || len(got.Groups) != 1 {
		t.Fatalf("merge dropped sidecar fields: %+v", got)
	}
}

func TestOfflinePayload_RequiresGSE(t *testing.T) {
	_, err := offlinePayload(config.Configuration{}, config.LocalMetadataSpec{})
	if err == nil || !strings.Contains(err.Error(), "gse endpoint and data id are required") {
		t.Fatalf("missing gse: %v", err)
	}
	payload, err := offlinePayload(config.Configuration{}, config.LocalMetadataSpec{
		GseEndpoint: "127.0.0.1:58625", GseDataID: 7,
		Groups: []config.LocalInstanceGroup{{
			ClusterType: "tendbha", MachineType: "backend", IP: "127.0.0.1", Ports: []int{3306}, User: "u",
		}},
	})
	if err != nil {
		t.Fatal(err)
	}
	if payload.Gse.ConnTimeout != "5s" {
		t.Fatalf("default conn timeout: %q", payload.Gse.ConnTimeout)
	}
}

// An offline render without local groups would write an empty harvester and stop all collection.
func TestOfflinePayload_RequiresGroups(t *testing.T) {
	_, err := offlinePayload(config.Configuration{}, config.LocalMetadataSpec{
		GseEndpoint: "127.0.0.1:58625", GseDataID: 7,
	})
	if err == nil || !strings.Contains(err.Error(), "offline gen-config has no local instance groups") {
		t.Fatalf("offline without groups: %v", err)
	}
}

func TestResolveSidecarPath_PreviewAndInherit(t *testing.T) {
	dir := t.TempDir()
	old, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Chdir(dir); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chdir(old) })
	if err := os.Mkdir("etc", 0o755); err != nil {
		t.Fatal(err)
	}
	output := filepath.Join(dir, "etc", "probe.yaml")
	_, stored := resolveSidecarPath(localModeInput{}, config.Configuration{}, output)
	if stored != "probe_meta_local.yaml" {
		t.Fatalf("default stored name: %q", stored)
	}
	in := localModeInput{
		localMetadataFile: "etc/custom_local.yaml",
		changed:           map[string]bool{FlagLocalMetadataFile: true},
	}
	_, stored = resolveSidecarPath(in, config.Configuration{}, output)
	if stored != "custom_local.yaml" {
		t.Fatalf("custom stored name: %q", stored)
	}
	disk := config.Configuration{LocalMetadataFile: "probe_meta_local.yaml"}
	abs, stored := resolveSidecarPath(localModeInput{}, disk, output)
	if stored != "probe_meta_local.yaml" || !strings.HasSuffix(abs, filepath.Join("etc", "probe_meta_local.yaml")) {
		t.Fatalf("inherited path: abs: %s, stored: %s", abs, stored)
	}
}

func TestLoadExistingSidecar_MissingAndParse(t *testing.T) {
	dir := t.TempDir()
	missing := filepath.Join(dir, "missing.yaml")
	_, _, err := loadExistingSidecar(missing, true, false)
	if err == nil || !strings.Contains(err.Error(), "local metadata file missing") {
		t.Fatalf("recorded missing: %v", err)
	}
	if _, exists, err := loadExistingSidecar(missing, false, false); err != nil || exists {
		t.Fatalf("unrecorded missing: exists: %v, err: %v", exists, err)
	}
	broken := filepath.Join(dir, "broken.yaml")
	if err := os.WriteFile(broken, []byte("groups: [\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if _, _, err := loadExistingSidecar(broken, true, true); err == nil || !strings.Contains(err.Error(), "parse failed") {
		t.Fatalf("parse: %v", err)
	}
}

func TestEnsureSidecarUnchanged_DetectsConcurrentEdit(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "side.yaml")
	spec := config.LocalMetadataSpec{GseEndpoint: "127.0.0.1:1", GseDataID: 1}
	if _, err := config.WriteLocalSpecLocked(path, spec); err != nil {
		t.Fatal(err)
	}
	loaded, err := config.LoadLocalSpec(path)
	if err != nil {
		t.Fatal(err)
	}
	st := localModeState{isLocal: true, sidecarAbs: path, diskSpec: cloneLocalSpec(loaded), diskSpecExists: true}
	if err := ensureSidecarUnchanged(st); err != nil {
		t.Fatal(err)
	}
	edited := config.LocalMetadataSpec{GseEndpoint: "127.0.0.1:2", GseDataID: 2}
	if _, err := config.WriteLocalSpecLocked(path, edited); err != nil {
		t.Fatal(err)
	}
	if err := ensureSidecarUnchanged(st); err == nil || !strings.Contains(err.Error(), "config file changed") {
		t.Fatalf("concurrent edit: %v", err)
	}
}

func TestParseInstanceGroups_PasswordPriorityAndPorts(t *testing.T) {
	t.Setenv("GROUP_PWD", "from-group-env")
	t.Setenv("DBHA_PROBE_PASSWD", "from-global")

	for _, kv := range []string{"passwd=from-group,passwd_env=GROUP_PWD", "passwd_env=GROUP_PWD,passwd=from-group"} {
		_, err := parseInstanceGroups(markChanged(localModeInput{
			passwd: "from-flag",
			instances: []string{
				"cluster_type=tendbha,machine_type=backend,ip=127.0.0.1,port=3306,user=u," + kv,
			},
		}, FlagPasswd))
		if err == nil || !strings.Contains(err.Error(), "passwd and passwd_env are mutually exclusive") {
			t.Fatalf("passwd with passwd_env (%s): %v", kv, err)
		}
	}

	envPasswd, err := parseInstanceGroups(markChanged(localModeInput{
		passwd: "from-flag",
		instances: []string{
			"cluster_type=tendbha,machine_type=backend,ip=127.0.0.1,port=3306,user=u,passwd_env=GROUP_PWD",
		},
	}, FlagPasswd))
	if err != nil || envPasswd[0].Password != "from-group-env" {
		t.Fatalf("passwd_env should beat --passwd, got: %+v, err: %v", envPasswd, err)
	}

	flagPasswd, err := parseInstanceGroups(markChanged(localModeInput{
		passwd: "from-flag", bizID: 100, user: "default-user",
		instances: []string{"cluster_type=tendbha,machine_type=backend,ip=127.0.0.1,port=3306"},
	}, FlagPasswd, FlagBizID, FlagUser))
	if err != nil {
		t.Fatal(err)
	}
	if flagPasswd[0].Password != "from-flag" || flagPasswd[0].User != "default-user" || flagPasswd[0].BkBizID != 100 {
		t.Fatalf("top-level defaults: %+v", flagPasswd[0])
	}

	_, err = parseInstanceGroups(localModeInput{instances: []string{
		"cluster_type=tendbha,machine_type=backend,ip=127.0.0.1,port=3306,3307,user=u,passwd=p",
	}})
	if err == nil || !strings.Contains(err.Error(), "invalid key=value") {
		t.Fatalf("instance port comma: %v", err)
	}

	shortcut, err := parseInstanceGroups(markChanged(localModeInput{
		clusterType: "tendbha", machineType: "backend", port: "3306,3307", user: "u", passwd: "p",
	}, FlagClusterType, FlagMachineType, FlagPort, FlagUser, FlagPasswd))
	if err != nil || len(shortcut) != 1 || len(shortcut[0].Ports) != 2 {
		t.Fatalf("shortcut comma ports: %+v, err: %v", shortcut, err)
	}
}

func TestValidateInstanceGroups_CredentialKey(t *testing.T) {
	mysql := []config.LocalInstanceGroup{
		{
			ClusterType: "tendbha", MachineType: "backend", AccessLayer: "storage",
			IP: "127.0.0.1", Ports: []int{3306}, User: "a", Password: "p1", ClusterID: 1,
		},
		{
			ClusterType: "tendbha", MachineType: "backend", AccessLayer: "storage",
			IP: "127.0.0.1", Ports: []int{3307}, User: "a", Password: "p2", ClusterID: 2,
		},
	}
	if err := validateInstanceGroups(mysql); err != nil {
		t.Fatalf("mysql groups are never merged by cluster id: %v", err)
	}

	redis := []config.LocalInstanceGroup{
		{
			ClusterType: "TwemproxyRedisInstance", MachineType: "tendiscache", AccessLayer: "storage",
			IP: "127.0.0.1", Ports: []int{16380}, Password: "p1", ClusterID: 1,
		},
		{
			ClusterType: "TwemproxyRedisInstance", MachineType: "tendiscache", AccessLayer: "storage",
			IP: "127.0.0.1", Ports: []int{16381}, Password: "p2", ClusterID: 2,
		},
	}
	if err := validateInstanceGroups(redis); err != nil {
		t.Fatalf("redis cluster_id should split the key: %v", err)
	}

	noID := []config.LocalInstanceGroup{
		{
			ClusterType: "RedisInstance", MachineType: "tendiscache", AccessLayer: "storage",
			IP: "127.0.0.1", Ports: []int{16380}, Password: "p1",
		},
		{
			ClusterType: "RedisInstance", MachineType: "tendiscache", AccessLayer: "storage",
			IP: "127.0.0.1", Ports: []int{16381}, Password: "p2",
		},
	}
	if err := validateInstanceGroups(noID); err != nil {
		t.Fatalf("groups without a cluster id keep one endpoint each: %v", err)
	}

	sameID := []config.LocalInstanceGroup{
		{
			ClusterType: "TwemproxyRedisInstance", MachineType: "tendiscache", AccessLayer: "storage",
			IP: "127.0.0.1", Ports: []int{16380}, Password: "p1", ClusterID: 1,
		},
		{
			ClusterType: "TwemproxyRedisInstance", MachineType: "tendiscache", AccessLayer: "storage",
			IP: "127.0.0.1", Ports: []int{16381}, Password: "p2", ClusterID: 1,
		},
	}
	err := validateInstanceGroups(sameID)
	if err == nil || !strings.Contains(err.Error(), "endpoint key credentials differ") {
		t.Fatalf("groups merged by cluster id must keep identical credentials: %v", err)
	}
}

func TestRenderNewProbeYAMLLocal_WritesCloudID(t *testing.T) {
	resolved := genConfigResolved{
		bkCloudID: 7, localIP: "127.0.0.1", endpoints: []string{"127.0.0.1:19001"},
	}
	st := localModeState{isLocal: true, sidecarName: "probe_meta_local.yaml"}
	out, err := renderNewProbeYAMLLocal(probeconfig.ProbeConfigPayload{
		Gse: probeconfig.GseConfig{Endpoint: "127.0.0.1:58625", DataID: 9, ConnTimeout: "5s"},
	}, resolved, st, true, false)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Count(out, "bkCloudID: 7") != 2 || strings.Contains(out, "syncInterval") {
		t.Fatalf("cloud id or sync interval: %s", out)
	}
	if !strings.Contains(out, "localMetadataFile: probe_meta_local.yaml") {
		t.Fatalf("sidecar name missing: %s", out)
	}
	if probeConfigRequest(resolved).BkCloudId != 7 {
		t.Fatal("fetch request cloud id diverges from the rendered value")
	}
}

func TestClearLocalMetadata_RestoresFileCloudID(t *testing.T) {
	dir := t.TempDir()
	probe := filepath.Join(dir, "probe.yaml")
	side := filepath.Join(dir, "side.yaml")
	if err := os.WriteFile(side, []byte("groups: [\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	doc := "name: probe\nlocalMetadataFile: side.yaml\nadmin:\n  bkCloudID: 5\n  localIP: 127.0.0.1\n"
	if err := os.WriteFile(probe, []byte(doc), 0o644); err != nil {
		t.Fatal(err)
	}
	disk, err := config.Parse(probe)
	if err != nil {
		t.Fatal(err)
	}
	st, err := buildLocalModeState(localModeInput{clearLocalMetadata: true}, disk, true, probe)
	if err != nil || !st.isClear || st.cloudID != nil {
		t.Fatalf("clear should ignore the sidecar, cloud: %v, err: %v", st.cloudID, err)
	}
	resolved, err := resolveGenConfigParams(genConfigFlags{}, disk, true)
	if err != nil || resolved.bkCloudID != 5 {
		t.Fatalf("clear should keep the file cloud id, got: %d, err: %v", resolved.bkCloudID, err)
	}
}

func TestCommitGenConfigFile_SidecarParseFailureWritesNothing(t *testing.T) {
	dir := t.TempDir()
	probe := filepath.Join(dir, "probe.yaml")
	side := filepath.Join(dir, "side.yaml")
	raw, err := config.MarshalLocalSpec(config.LocalMetadataSpec{GseEndpoint: "127.0.0.1:1", GseDataID: 1})
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(side, raw, 0o644); err != nil {
		t.Fatal(err)
	}
	doc := "name: probe\nlocalMetadataFile: side.yaml\nadmin:\n  localIP: 127.0.0.1\n"
	if err := os.WriteFile(probe, []byte(doc), 0o644); err != nil {
		t.Fatal(err)
	}
	disk, err := config.Parse(probe)
	if err != nil {
		t.Fatal(err)
	}
	st, err := buildLocalModeState(localModeInput{}, disk, true, probe)
	if err != nil {
		t.Fatal(err)
	}
	stage1, err := readGenConfigFile(probe)
	if err != nil {
		t.Fatal(err)
	}
	beforeProbe, err := os.ReadFile(probe)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(side, []byte("groups: [\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	beforeSide, err := os.ReadFile(side)
	if err != nil {
		t.Fatal(err)
	}
	_, err = commitGenConfigFile(&cobra.Command{}, genConfigCommit{
		outputPath:  probe,
		lockTimeout: time.Second,
		stage1:      stage1,
		resolved:    genConfigResolved{localIP: "127.0.0.1"},
		localSt:     st,
	})
	if err == nil || !strings.Contains(err.Error(), "parse failed") {
		t.Fatalf("parse failure: %v", err)
	}
	afterProbe, err := os.ReadFile(probe)
	if err != nil {
		t.Fatal(err)
	}
	afterSide, err := os.ReadFile(side)
	if err != nil {
		t.Fatal(err)
	}
	if string(afterProbe) != string(beforeProbe) || string(afterSide) != string(beforeSide) {
		t.Fatal("parse failure rewrote probe.yaml or the sidecar")
	}
}

func TestRunGenConfigStdout_ReadsExistingProbeYAML(t *testing.T) {
	dir := t.TempDir()
	old, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Chdir(dir); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chdir(old) })

	err = runGenConfigStdout(&cobra.Command{}, genConfigFlags{}, time.Second)
	if err == nil || !strings.Contains(err.Error(), "admin-endpoints is required") {
		t.Fatalf("empty preview: %v", err)
	}

	side := "groups:\n" +
		"  - clusterType: tendbha\n" +
		"    machineType: backend\n" +
		"    accessLayer: storage\n" +
		"    ip: 127.0.0.1\n" +
		"    ports: [3307]\n" +
		"    user: local-user\n" +
		"    password: local-pass\n"
	if err := os.WriteFile("side.yaml", []byte(side), 0o644); err != nil {
		t.Fatal(err)
	}
	doc := "name: probe\nlocalMetadataFile: side.yaml\npidFile: ./pids/probe.pid\n" +
		"admin:\n  endpoints: [\"127.0.0.1:19001\"]\n  bkCloudID: 7\n  localIP: 127.0.0.1\n" +
		"  syncInterval: 30s\n" +
		"reporter:\n  name: gse\n  endpoint: 127.0.0.1:58625\n  dataID: 9\n  connTimeout: 5s\n"
	if err := os.WriteFile("probe.yaml", []byte(doc), 0o644); err != nil {
		t.Fatal(err)
	}
	cmd := &cobra.Command{}
	var buf bytes.Buffer
	cmd.SetOut(&buf)
	if err := runGenConfigStdout(cmd, genConfigFlags{}, time.Second); err != nil {
		t.Fatal(err)
	}
	out := buf.String()
	if !strings.Contains(out, "3307") || !strings.Contains(out, "localMetadataFile: side.yaml") {
		t.Fatalf("preview did not inherit the sidecar, yaml: %s", out)
	}
	if !strings.Contains(out, "syncInterval: 30s") || !strings.Contains(out, "bkCloudID: 7") {
		t.Fatalf("preview dropped inherited fields, yaml: %s", out)
	}
	got, err := os.ReadFile("probe.yaml")
	if err != nil || string(got) != doc {
		t.Fatal("preview rewrote probe.yaml")
	}
}

func TestMergedOfflineGSE_PrefersSpec(t *testing.T) {
	endpoint, dataID := mergedOfflineGSE(probeconfig.ProbeConfigPayload{
		Gse: probeconfig.GseConfig{Endpoint: "127.0.0.1:1", DataID: 1},
	}, config.LocalMetadataSpec{GseEndpoint: "127.0.0.1:2"})
	if endpoint != "127.0.0.1:2" || dataID != 1 {
		t.Fatalf("merged gse: %s %d", endpoint, dataID)
	}
}
