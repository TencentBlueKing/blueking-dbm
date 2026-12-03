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

package probe

import (
	"context"
	"encoding/json"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/probe/config"
	"dbm-services/common/dbha-v2/pkg/probeconfig"
	"dbm-services/common/dbha-v2/pkg/proto"

	"google.golang.org/grpc"
)

// noDataDefaults is a defaults-only payload: admin knows no metadata for this machine.
func noDataDefaults(gseEndpoint, mysqlUser string) probeconfig.ProbeConfigPayload {
	payload := syncPayload()
	payload.Gse.Endpoint = gseEndpoint
	payload.MySQL.User = mysqlUser
	payload.Metadata = []probeconfig.ProbeMetadataItem{}
	return payload
}

func reconcileNoData(t *testing.T, p *Probe, payload probeconfig.ProbeConfigPayload) (bool, error) {
	t.Helper()
	admin := config.AdminConfig{}
	if disk, err := config.Parse(p.configPath); err == nil {
		admin = disk.Admin
	}
	return p.reconcile(payload, admin, true)
}

func parseFile(t *testing.T, path string) config.Configuration {
	t.Helper()
	parsed, err := config.Parse(path)
	if err != nil {
		t.Fatalf("parse failed, errmsg: %s", err)
	}
	return parsed
}

func writeSidecar(t *testing.T, p *Probe, spec config.LocalMetadataSpec) {
	t.Helper()
	raw, err := config.MarshalLocalSpec(spec)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(filepath.Dir(p.configPath), "side.yaml"), raw, 0o600); err != nil {
		t.Fatal(err)
	}
}

// Without a sidecar the instances already in the file stay, and admin's new credentials and gse
// are applied.
func TestReconcileNoData_KeepsEndpointsAndAppliesDefaults(t *testing.T) {
	restoreCfg(t)
	p := syncProbe(t, "name: probe\n")
	if _, err := reconcile(t, p, syncPayload(3306)); err != nil {
		t.Fatalf("seed round failed, errmsg: %s", err)
	}

	changed, err := reconcileNoData(t, p, noDataDefaults("127.0.0.1:58625", "rotated-user"))
	if err != nil || !changed {
		t.Fatalf("defaults should be applied, changed: %v, errmsg: %v", changed, err)
	}
	parsed := parseFile(t, p.configPath)
	if parsed.Harvester.MySql == nil || len(parsed.Harvester.MySql.Endpoints) != 1 {
		t.Fatalf("instances dropped: %+v", parsed.Harvester.MySql)
	}
	if parsed.Harvester.MySql.User != "rotated-user" {
		t.Fatalf("credentials not applied: %s", parsed.Harvester.MySql.User)
	}
	if parsed.Reporter == nil || parsed.Reporter.Endpoint != "127.0.0.1:58625" {
		t.Fatalf("gse not applied: %+v", parsed.Reporter)
	}

	changed, err = reconcileNoData(t, p, noDataDefaults("127.0.0.1:58625", "rotated-user"))
	if err != nil || changed {
		t.Fatalf("an unchanged defaults payload must not rewrite, changed: %v, errmsg: %v", changed, err)
	}
}

// Local groups keep rendering from the sidecar, now with admin's current gse.
func TestReconcileNoData_SidecarGroupsApplyGSE(t *testing.T) {
	restoreCfg(t)
	p := syncProbe(t, "name: probe\nlocalMetadataFile: side.yaml\nadmin:\n  localIP: 127.0.0.1\n")
	writeSidecar(t, p, config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{{
		ClusterType: "tendbha", MachineType: "backend", AccessLayer: "storage",
		IP: "127.0.0.1", Ports: []int{3307}, User: "local-user",
	}}})

	changed, err := reconcileNoData(t, p, noDataDefaults("127.0.0.1:58625", "u"))
	if err != nil || !changed {
		t.Fatalf("defaults should be applied, changed: %v, errmsg: %v", changed, err)
	}
	text := readFile(t, p.configPath)
	if !strings.Contains(text, "3307") || !strings.Contains(text, "127.0.0.1:58625") {
		t.Fatalf("local instances or gse missing:\n%s", text)
	}
}

// A sidecar with overlays only must not empty the instance list.
func TestReconcileNoData_OverlayOnlySidecarKeepsEndpoints(t *testing.T) {
	restoreCfg(t)
	p := syncProbe(t, "name: probe\n")
	if _, err := reconcile(t, p, syncPayload(3306)); err != nil {
		t.Fatalf("seed round failed, errmsg: %s", err)
	}
	seeded := readFile(t, p.configPath)
	if err := os.WriteFile(p.configPath, []byte(seeded+"localMetadataFile: side.yaml\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	writeSidecar(t, p, config.LocalMetadataSpec{HarvestInterval: "45s"})

	changed, err := reconcileNoData(t, p, noDataDefaults("127.0.0.1:1234", "u"))
	if err != nil || !changed {
		t.Fatalf("overlay should be applied, changed: %v, errmsg: %v", changed, err)
	}
	parsed := parseFile(t, p.configPath)
	if parsed.Harvester.MySql == nil || len(parsed.Harvester.MySql.Endpoints) != 1 {
		t.Fatalf("overlay-only sidecar emptied instances: %+v", parsed.Harvester.MySql)
	}
	if parsed.Harvester.MySql.Interval != 45*time.Second {
		t.Fatalf("sidecar interval not applied: %s", parsed.Harvester.MySql.Interval)
	}
}

type noDataStub struct {
	proto.UnimplementedAdminServiceServer
	payload string
}

func (s *noDataStub) GetProbeConfig(
	_ context.Context, _ *proto.ProbeConfigRequest,
) (*proto.ProbeConfigResponse, error) {
	return &proto.ProbeConfigResponse{
		Code: proto.ProbeConfigCode_PROBE_CONFIG_NO_DATA, Errmsg: "no data", Payload: s.payload,
	}, nil
}

// syncOnceAgainst seeds a synced file pointing at a NO_DATA admin and runs one sync round.
func syncOnceAgainst(t *testing.T, payload string) (*Probe, string) {
	t.Helper()
	lis, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen failed, errmsg: %s", err)
	}
	srv := grpc.NewServer()
	proto.RegisterAdminServiceServer(srv, &noDataStub{payload: payload})
	go func() { _ = srv.Serve(lis) }()
	t.Cleanup(srv.Stop)

	p := syncProbe(t, "name: probe\nadmin:\n  endpoints: [\""+lis.Addr().String()+"\"]\n"+
		"  localIP: 127.0.0.1\n  syncInterval: 30s\n")
	if _, err := reconcile(t, p, syncPayload(3306)); err != nil {
		t.Fatalf("seed round failed, errmsg: %s", err)
	}
	before := readFile(t, p.configPath)
	p.syncOnce(parseFile(t, p.configPath).Admin)
	return p, before
}

// An older admin sends NO_DATA without a payload: the round keeps the file exactly as it was.
func TestSyncOnce_EmptyNoDataKeepsFile(t *testing.T) {
	restoreCfg(t)
	p, before := syncOnceAgainst(t, "")
	if readFile(t, p.configPath) != before {
		t.Fatal("an empty NO_DATA answer rewrote the config")
	}
}

func TestSyncOnce_NoDataDefaultsUpdateFile(t *testing.T) {
	restoreCfg(t)
	raw, err := json.Marshal(noDataDefaults("127.0.0.1:58625", "rotated-user"))
	if err != nil {
		t.Fatal(err)
	}
	p, _ := syncOnceAgainst(t, string(raw))
	parsed := parseFile(t, p.configPath)
	if parsed.Harvester.MySql == nil || len(parsed.Harvester.MySql.Endpoints) != 1 ||
		parsed.Harvester.MySql.User != "rotated-user" {
		t.Fatalf("defaults not applied or instances dropped: %+v", parsed.Harvester.MySql)
	}
	select {
	case <-p.reloadC:
	default:
		t.Fatal("a changed file must request a reload")
	}
}

// A file that does not parse cannot have its instances kept, so a defaults-only round skips it.
func TestReconcileNoData_UnparsableFileSkipsWrite(t *testing.T) {
	restoreCfg(t)
	p := syncProbe(t, "name: [\n")
	before := readFile(t, p.configPath)

	changed, err := p.reconcile(noDataDefaults("127.0.0.1:58625", "u"), config.AdminConfig{}, true)
	if err != nil || changed || readFile(t, p.configPath) != before {
		t.Fatalf("unparsable file rewritten, changed: %v, errmsg: %v", changed, err)
	}
}

// Local groups without a cluster id keep one endpoint per instance through periodic sync too.
func TestReconcile_LocalGroupsWithoutClusterIDKeepPerInstanceCredentials(t *testing.T) {
	restoreCfg(t)
	p := syncProbe(t, "name: probe\nlocalMetadataFile: side.yaml\n")
	writeSidecar(t, p, config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{
		{ClusterType: "RedisInstance", MachineType: "tendiscache", AccessLayer: "storage",
			IP: "127.0.0.1", Ports: []int{30000}, Password: "p1"},
		{ClusterType: "RedisInstance", MachineType: "tendiscache", AccessLayer: "storage",
			IP: "127.0.0.1", Ports: []int{30001}, Password: "p2"},
	}})
	if _, err := reconcile(t, p, syncPayload()); err != nil {
		t.Fatalf("reconcile failed, errmsg: %s", err)
	}
	cfg := parseFile(t, p.configPath)
	redis := cfg.Harvester.Redis
	if redis == nil || len(redis.Endpoints) != 2 {
		t.Fatalf("periodic sync must keep one endpoint per instance: %+v", redis)
	}
	passwords := map[string]string{}
	for _, ep := range redis.Endpoints {
		if len(ep.Ports) != 1 {
			t.Fatalf("endpoint must carry one port: %+v", ep)
		}
		passwords[ep.Ports[0]] = ep.Password
	}
	if passwords["30000"] != "p1" || passwords["30001"] != "p2" {
		t.Fatalf("instance credentials mixed: %+v", passwords)
	}
}

// Conflicting credentials in a sidecar must never be merged by periodic sync, and a previously
// written merged endpoint must be corrected on the next round.
func TestReconcile_ConflictingClusterCredentialsSelfHeal(t *testing.T) {
	restoreCfg(t)
	p := syncProbe(t, "name: probe\nlocalMetadataFile: side.yaml\n")
	redisGroup := func(port int, password string) config.LocalInstanceGroup {
		return config.LocalInstanceGroup{
			ClusterType: "RedisInstance", MachineType: "tendiscache", AccessLayer: "storage",
			IP: "127.0.0.1", Ports: []int{port}, Password: password, ClusterID: 1001,
		}
	}

	writeSidecar(t, p, config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{
		redisGroup(30000, "p1"), redisGroup(30001, "p1"), redisGroup(30002, "p1"),
	}})
	if _, err := reconcile(t, p, syncPayload()); err != nil {
		t.Fatalf("first reconcile failed, errmsg: %s", err)
	}
	before := parseFile(t, p.configPath)
	if before.Harvester.Redis == nil || len(before.Harvester.Redis.Endpoints) != 1 {
		t.Fatalf("expected one merged endpoint before the conflict: %+v", before.Harvester.Redis)
	}

	writeSidecar(t, p, config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{
		redisGroup(30000, "p1"), redisGroup(30001, "p2"), redisGroup(30002, "p1"),
	}})
	if _, err := reconcile(t, p, syncPayload()); err != nil {
		t.Fatalf("second reconcile failed, errmsg: %s", err)
	}
	cfg := parseFile(t, p.configPath)
	redis := cfg.Harvester.Redis
	if redis == nil || len(redis.Endpoints) != 2 {
		t.Fatalf("conflicting credentials must not be merged: %+v", redis)
	}
	passwords := map[string]string{}
	for _, ep := range redis.Endpoints {
		if len(ep.Ports) == 0 {
			t.Fatalf("endpoint without ports: %+v", ep)
		}
		for _, port := range ep.Ports {
			passwords[port] = ep.Password
		}
	}
	if passwords["30000"] != "p1" || passwords["30001"] != "p2" || passwords["30002"] != "p1" {
		t.Fatalf("each instance must use its own password: %+v", passwords)
	}

	changed, err := reconcile(t, p, syncPayload())
	if err != nil || changed {
		t.Fatalf("render must be deterministic after self-heal, changed: %v, errmsg: %v", changed, err)
	}
}
