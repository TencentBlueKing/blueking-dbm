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

	"dbm-services/common/dbha-v2/pkg/probeconfig"
)

func TestLocalMetadataSpec_IsZero(t *testing.T) {
	if !(LocalMetadataSpec{}).IsZero() {
		t.Fatal("empty spec should be zero")
	}

	spec := LocalMetadataSpec{Groups: []LocalInstanceGroup{{IP: "127.0.0.1"}}}
	if spec.IsZero() {
		t.Fatal("spec with groups should not be zero")
	}

	spec = LocalMetadataSpec{HarvestInterval: "10s"}
	if spec.IsZero() {
		t.Fatal("spec with harvestInterval should not be zero")
	}

	spec = LocalMetadataSpec{GseEndpoint: "127.0.0.1:8080"}
	if spec.IsZero() {
		t.Fatal("spec with gseEndpoint should not be zero")
	}
}

func TestLocalInstanceGroup_LogString(t *testing.T) {
	g := LocalInstanceGroup{
		ClusterType: "mysql",
		MachineType: "backend",
		IP:          "127.0.0.1",
		Ports:       []int{3306},
		User:        "root",
		Password:    "secret",
	}
	s := g.LogString()
	if !strings.Contains(s, "cluster_type: mysql") {
		t.Errorf("log string missing cluster_type: %s", s)
	}
	if !strings.Contains(s, "password: ***") {
		t.Errorf("log string should mask password: %s", s)
	}
	if strings.Contains(s, "secret") {
		t.Errorf("log string must not contain raw password: %s", s)
	}
}

func TestResolveSidecarStorageName(t *testing.T) {
	tests := []struct {
		name    string
		sidecar string
		probe   string
		want    string
	}{
		{"same dir", "/etc/probe_meta_local.yaml", "/etc/probe.yaml", "probe_meta_local.yaml"},
		{"subdir", "/etc/sub/custom.yaml", "/etc/probe.yaml", "sub/custom.yaml"},
		{"parent dir", "/custom.yaml", "/etc/probe.yaml", "../custom.yaml"},
		{"abs path", "/abs/path/side.yaml", "/etc/probe.yaml", "../abs/path/side.yaml"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			got := ResolveSidecarStorageName(tc.sidecar, tc.probe)
			if got != tc.want {
				t.Errorf("got: %q, want: %q", got, tc.want)
			}
		})
	}
}

func TestResolveSidecarStorageName_RelativeToProbeDir(t *testing.T) {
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
	got := ResolveSidecarStorageName("etc/custom_local.yaml", "etc/probe.yaml")
	if got != "custom_local.yaml" {
		t.Fatalf("same dir relative: got: %q, want: custom_local.yaml", got)
	}
	got = ResolveSidecarStorageName("custom_local.yaml", "etc/probe.yaml")
	if got != filepath.Join("..", "custom_local.yaml") {
		t.Fatalf("parent relative: got: %q", got)
	}
}

func TestNormalizeLocalGroup_DerivesAccessLayer(t *testing.T) {
	proxy := LocalInstanceGroup{MachineType: "proxy"}
	NormalizeLocalGroup(&proxy)
	if proxy.AccessLayer != "proxy" {
		t.Fatalf("proxy access layer: %q", proxy.AccessLayer)
	}
	backend := LocalInstanceGroup{MachineType: "backend"}
	NormalizeLocalGroup(&backend)
	if backend.AccessLayer != "storage" {
		t.Fatalf("backend access layer: %q", backend.AccessLayer)
	}
	spider := LocalInstanceGroup{MachineType: "spider", SpiderRole: "spider_master"}
	if !strings.Contains(GroupEndpointKey(spider), "spider_master") {
		t.Fatalf("spider role should fill instance role, key: %s", GroupEndpointKey(spider))
	}
}

func TestOverridePayloadWithLocal_GSEOnlyKeepsMetadata(t *testing.T) {
	payload := probeconfig.ProbeConfigPayload{
		Metadata: []probeconfig.ProbeMetadataItem{{IP: "127.0.0.1", Port: 3306, ClusterType: "tendbha"}},
		Gse:      probeconfig.GseConfig{Endpoint: "127.0.0.1:1", DataID: 9, ConnTimeout: "5s"},
	}
	OverridePayloadWithLocal(&payload, LocalMetadataSpec{GseEndpoint: "127.0.0.1:2"})
	if len(payload.Metadata) != 1 || payload.Metadata[0].Port != 3306 {
		t.Fatalf("gse-only override changed metadata: %+v", payload.Metadata)
	}
	if payload.Gse.DataID != 9 || payload.Gse.ConnTimeout != "5s" || payload.Gse.Endpoint != "127.0.0.1:2" {
		t.Fatalf("gse overlay: %+v", payload.Gse)
	}
}

func TestResolveSidecarAbsPath(t *testing.T) {
	got := ResolveSidecarAbsPath("probe_meta_local.yaml", "etc/probe.yaml")
	want := filepath.Join("etc", "probe_meta_local.yaml")
	if got != want {
		t.Errorf("relative: got: %q, want: %q", got, want)
	}

	got = ResolveSidecarAbsPath("/abs/side.yaml", "etc/probe.yaml")
	if got != "/abs/side.yaml" {
		t.Errorf("absolute: got: %q, want: /abs/side.yaml", got)
	}
}

func TestLoadLocalSpec_MissingFile(t *testing.T) {
	_, err := LoadLocalSpec("/nonexistent/path/file.yaml")
	if !os.IsNotExist(err) {
		t.Fatalf("missing file should return not-exist, got: %v", err)
	}
}

func TestLoadLocalSpec_RoundTrip(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "side.yaml")
	spec := LocalMetadataSpec{
		HarvestInterval: "10s",
		Groups: []LocalInstanceGroup{
			{
				ClusterType: "mysql",
				MachineType: "backend",
				IP:          "127.0.0.1",
				Ports:       []int{3306},
				User:        "root",
				Password:    "secret",
			},
		},
	}
	changed, err := WriteLocalSpecLocked(path, spec)
	if err != nil {
		t.Fatalf("write failed: %s", err)
	}
	if !changed {
		t.Fatal("first write should report changed")
	}

	loaded, err := LoadLocalSpec(path)
	if err != nil {
		t.Fatalf("load failed: %s", err)
	}
	if loaded.HarvestInterval != "10s" {
		t.Errorf("harvestInterval: got: %q, want: 10s", loaded.HarvestInterval)
	}
	if len(loaded.Groups) != 1 {
		t.Fatalf("groups: got: %d, want: 1", len(loaded.Groups))
	}
	if loaded.Groups[0].Password != "secret" {
		t.Errorf("password: got: %q, want: secret", loaded.Groups[0].Password)
	}
}

func TestOverridePayloadWithLocal_GroupsReplaceMetadata(t *testing.T) {
	payload := probeconfig.ProbeConfigPayload{
		Metadata: []probeconfig.ProbeMetadataItem{
			{IP: "127.0.0.1", Port: 3306, ClusterType: "mysql"},
		},
	}
	spec := LocalMetadataSpec{
		Groups: []LocalInstanceGroup{
			{
				ClusterType: "redis",
				MachineType: "backend",
				IP:          "127.0.0.1",
				Ports:       []int{6379},
			},
		},
	}
	OverridePayloadWithLocal(&payload, spec)
	if len(payload.Metadata) != 1 {
		t.Fatalf("metadata: got: %d, want: 1", len(payload.Metadata))
	}
	if payload.Metadata[0].ClusterType != "redis" {
		t.Errorf("clusterType: got: %q, want: redis", payload.Metadata[0].ClusterType)
	}
	if payload.Metadata[0].Port != 6379 {
		t.Errorf("port: got: %d, want: 6379", payload.Metadata[0].Port)
	}
}

func TestOverridePayloadWithLocal_HealthOverlay(t *testing.T) {
	payload := probeconfig.ProbeConfigPayload{
		Health: &probeconfig.ProbeHealthConfig{DiskWriteDirs: []string{"/old"}},
	}
	spec := LocalMetadataSpec{
		HealthDiskWriteDirs: []string{"/new1", "/new2"},
	}
	OverridePayloadWithLocal(&payload, spec)
	if payload.Health == nil {
		t.Fatal("health should be set")
	}
	if len(payload.Health.DiskWriteDirs) != 2 || payload.Health.DiskWriteDirs[0] != "/new1" {
		t.Errorf("health dirs: got: %v, want: [/new1 /new2]", payload.Health.DiskWriteDirs)
	}
}

func TestOverridePayloadWithLocal_GSEOverlay(t *testing.T) {
	payload := probeconfig.ProbeConfigPayload{
		Gse: probeconfig.GseConfig{Endpoint: "old:8080", DataID: 100},
	}
	spec := LocalMetadataSpec{GseEndpoint: "new:9090"}
	OverridePayloadWithLocal(&payload, spec)
	if payload.Gse.Endpoint != "new:9090" {
		t.Errorf("endpoint: got: %q, want: new:9090", payload.Gse.Endpoint)
	}
	if payload.Gse.DataID != 100 {
		t.Errorf("dataID should be preserved: got: %d, want: 100", payload.Gse.DataID)
	}
}

func TestOverridePayloadWithLocal_ZeroSpecNoop(t *testing.T) {
	payload := probeconfig.ProbeConfigPayload{
		Metadata: []probeconfig.ProbeMetadataItem{
			{IP: "127.0.0.1", Port: 3306},
		},
		Gse: probeconfig.GseConfig{Endpoint: "keep:8080"},
	}
	OverridePayloadWithLocal(&payload, LocalMetadataSpec{})
	if payload.Gse.Endpoint != "keep:8080" {
		t.Errorf("zero spec should not change payload")
	}
	if len(payload.Metadata) != 1 {
		t.Errorf("zero spec should not change metadata")
	}
}

func TestResolveLocalCloudID(t *testing.T) {
	zero := uint64(0)
	ten := uint64(10)

	got, err := ResolveLocalCloudID(nil, nil, 0, false)
	if err != nil || got != nil {
		t.Errorf("no groups, no flag: got: %v, err: %v", got, err)
	}

	got, err = ResolveLocalCloudID([]LocalInstanceGroup{{BkCloudID: &zero}}, nil, 0, false)
	if err != nil || got == nil || *got != 0 {
		t.Errorf("explicit 0: got: %v, err: %v", got, err)
	}

	got, err = ResolveLocalCloudID(nil, nil, ten, true)
	if err != nil || got == nil || *got != 10 {
		t.Errorf("flag fallback: got: %v, err: %v", got, err)
	}

	_, err = ResolveLocalCloudID(
		[]LocalInstanceGroup{{BkCloudID: &zero}, {BkCloudID: &ten}}, nil, 0, false)
	if err == nil {
		t.Fatal("conflicting cloud IDs should error")
	}

	groups := []LocalInstanceGroup{{}}
	got, err = ResolveLocalCloudID(groups, nil, 0, true)
	if err != nil || got == nil || *got != 0 || groups[0].BkCloudID == nil || *groups[0].BkCloudID != 0 {
		t.Fatalf("explicit flag 0 should be written back, got: %v, err: %v", groups[0].BkCloudID, err)
	}

	one := uint64(1)
	_, err = ResolveLocalCloudID([]LocalInstanceGroup{{BkCloudID: &one}}, nil, ten, true)
	if err == nil {
		t.Fatal("group cloud_id conflicting with --cloud-id should error")
	}

	inherited := []LocalInstanceGroup{{BkCloudID: &ten}}
	fresh := []LocalInstanceGroup{{}}
	got, err = ResolveLocalCloudID(fresh, inherited, 0, false)
	if err != nil || fresh[0].BkCloudID == nil || *fresh[0].BkCloudID != 10 {
		t.Fatalf("new group should inherit sidecar cloud_id, got: %v, err: %v", fresh[0].BkCloudID, err)
	}
}

func TestRemoveLocalSpecLocked(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "side.yaml")
	_, _ = WriteLocalSpecLocked(path, LocalMetadataSpec{HarvestInterval: "10s"})

	if err := RemoveLocalSpecLocked(path); err != nil {
		t.Fatalf("remove failed: %s", err)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatal("file should be gone")
	}

	// Removing a missing file is OK.
	if err := RemoveLocalSpecLocked(path); err != nil {
		t.Fatalf("remove missing should not error: %s", err)
	}
}

func TestPayloadFromConfiguration(t *testing.T) {
	cfg := Configuration{
		Reporter: &ReporterConfig{
			Endpoint: "127.0.0.1:8080",
			DataID:   200,
		},
		Harvester: HarvesterConfig{
			MySql: &RawHarvesterConfig{
				User:     "root",
				Password: "secret",
			},
		},
		Health: HealthConfig{DiskWriteDirs: []string{"/data"}},
	}
	payload, gseOK := PayloadFromConfiguration(cfg)
	if !gseOK {
		t.Fatal("gseOK should be true with endpoint and dataID")
	}
	if payload.Gse.Endpoint != "127.0.0.1:8080" {
		t.Errorf("gse endpoint: got: %q", payload.Gse.Endpoint)
	}
	if payload.MySQL == nil || payload.MySQL.User != "root" {
		t.Errorf("mysql user: got: %v", payload.MySQL)
	}
	if payload.Health == nil || len(payload.Health.DiskWriteDirs) != 1 {
		t.Errorf("health: got: %v", payload.Health)
	}

	// Missing reporter → gseOK false.
	cfg.Reporter = nil
	_, gseOK = PayloadFromConfiguration(cfg)
	if gseOK {
		t.Fatal("gseOK should be false without reporter")
	}
}

func TestLocalGroupMergedByCluster(t *testing.T) {
	cases := []struct {
		name  string
		group LocalInstanceGroup
		want  bool
	}{
		{"redis with cluster id", LocalInstanceGroup{ClusterType: "RedisInstance", ClusterID: 1001}, true},
		{"redis without cluster id", LocalInstanceGroup{ClusterType: "RedisInstance"}, false},
		{"mysql with cluster id", LocalInstanceGroup{ClusterType: "tendbha", ClusterID: 1001}, false},
		{"unknown cluster type", LocalInstanceGroup{ClusterType: "unknown", ClusterID: 1001}, false},
	}
	for _, c := range cases {
		if got := LocalGroupMergedByCluster(c.group); got != c.want {
			t.Fatalf("%s: got: %v, want: %v", c.name, got, c.want)
		}
	}
}

func TestValidateLocalGroupCredentials(t *testing.T) {
	group := func(port int, password, adminUser string, clusterID int) LocalInstanceGroup {
		return LocalInstanceGroup{
			ClusterType: "RedisInstance", MachineType: "tendiscache", IP: "127.0.0.1",
			Ports: []int{port}, Password: password, AdminUser: adminUser, ClusterID: clusterID,
		}
	}
	cases := []struct {
		name    string
		groups  []LocalInstanceGroup
		wantErr bool
	}{
		{"same credentials", []LocalInstanceGroup{
			group(30000, "p1", "", 1001), group(30001, "p1", "", 1001),
		}, false},
		{"different password", []LocalInstanceGroup{
			group(30000, "p1", "", 1001), group(30001, "p2", "", 1001),
		}, true},
		{"different admin user", []LocalInstanceGroup{
			group(30000, "p1", "a", 1001), group(30001, "p1", "b", 1001),
		}, true},
		{"different cluster id", []LocalInstanceGroup{
			group(30000, "p1", "", 1001), group(30001, "p2", "", 1002),
		}, false},
		{"no cluster id", []LocalInstanceGroup{
			group(30000, "p1", "", 0), group(30001, "p2", "", 0),
		}, false},
		{"mysql with cluster id", []LocalInstanceGroup{
			{ClusterType: "tendbha", MachineType: "backend", IP: "127.0.0.1",
				Ports: []int{3306}, User: "u", Password: "p1", ClusterID: 1001},
			{ClusterType: "tendbha", MachineType: "backend", IP: "127.0.0.1",
				Ports: []int{3307}, User: "u", Password: "p2", ClusterID: 1001},
		}, false},
	}
	for _, c := range cases {
		err := ValidateLocalGroupCredentials(c.groups)
		if (err != nil) != c.wantErr {
			t.Fatalf("%s: got: %v, wantErr: %v", c.name, err, c.wantErr)
		}
		if c.wantErr && !strings.Contains(err.Error(), "endpoint key credentials differ") {
			t.Fatalf("%s: unexpected error: %v", c.name, err)
		}
	}
}
