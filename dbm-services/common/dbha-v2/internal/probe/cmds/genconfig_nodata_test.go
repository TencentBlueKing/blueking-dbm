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
	"context"
	"encoding/json"
	"errors"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/probe/config"
	"dbm-services/common/dbha-v2/internal/probe/configsync"
	"dbm-services/common/dbha-v2/pkg/probeconfig"
	"dbm-services/common/dbha-v2/pkg/proto"

	"google.golang.org/grpc"
)

type noDataAdmin struct {
	proto.UnimplementedAdminServiceServer
	payload string
}

func (s *noDataAdmin) GetProbeConfig(
	_ context.Context, _ *proto.ProbeConfigRequest,
) (*proto.ProbeConfigResponse, error) {
	return &proto.ProbeConfigResponse{
		Code:    proto.ProbeConfigCode_PROBE_CONFIG_NO_DATA,
		Errmsg:  "no data",
		Payload: s.payload,
	}, nil
}

// startNoDataAdmin serves a NO_DATA answer carrying payload on a loopback port.
func startNoDataAdmin(t *testing.T, payload string) string {
	t.Helper()
	lis, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen failed, errmsg: %s", err)
	}
	srv := grpc.NewServer()
	proto.RegisterAdminServiceServer(srv, &noDataAdmin{payload: payload})
	go func() { _ = srv.Serve(lis) }()
	t.Cleanup(srv.Stop)
	return lis.Addr().String()
}

func defaultsJSON(t *testing.T, payload probeconfig.ProbeConfigPayload) string {
	t.Helper()
	payload.Metadata = []probeconfig.ProbeMetadataItem{}
	raw, err := json.Marshal(payload)
	if err != nil {
		t.Fatalf("marshal failed, errmsg: %s", err)
	}
	return string(raw)
}

func adminDefaults() probeconfig.ProbeConfigPayload {
	return probeconfig.ProbeConfigPayload{
		Gse: probeconfig.GseConfig{Endpoint: "127.0.0.1:58625", DataID: 9, ConnTimeout: "5s"},
		MySQL: &probeconfig.ProbeMySQLConfig{
			User: "admin-user", Password: "admin-pass", Interval: "30s", Timeout: "6s",
		},
		Redis: &probeconfig.ProbeRedisConfig{User: "r", Password: "rp", Interval: "30s", Timeout: "6s"},
	}
}

func redisGroupState() *localModeState {
	return &localModeState{
		isLocal: true,
		spec: config.LocalMetadataSpec{
			Groups: []config.LocalInstanceGroup{{
				ClusterType: "TwemproxyRedisInstance", MachineType: "redis",
				IP: "127.0.0.1", Ports: []int{16379, 16380, 16381}, User: "default",
			}},
		},
	}
}

func loadNoData(
	t *testing.T, payload string, st *localModeState, disk config.Configuration,
) (probeconfig.ProbeConfigPayload, bool, error) {
	t.Helper()
	return loadGenConfigPayload(5*time.Second, genConfigResolved{
		endpoints: []string{startNoDataAdmin(t, payload)},
		localIP:   "127.0.0.1",
	}, st, disk)
}

// Local Redis groups with --admin-endpoints and no --gse-* flags take gse from admin defaults.
func TestLoadGenConfigPayload_NoDataSuppliesGSE(t *testing.T) {
	got, noData, err := loadNoData(t, defaultsJSON(t, adminDefaults()), redisGroupState(), config.Configuration{})
	if err != nil {
		t.Fatalf("defaults-only answer should be accepted, errmsg: %s", err)
	}
	if !noData {
		t.Fatal("defaults-only answer must be flagged as no data")
	}
	if got.Gse.Endpoint != "127.0.0.1:58625" || got.Gse.DataID != 9 {
		t.Fatalf("gse not taken from admin, endpoint empty: %v, data id zero: %v",
			got.Gse.Endpoint == "", got.Gse.DataID == 0)
	}
}

// Admin without gse falls back to the existing probe.yaml, as the offline path did.
func TestLoadGenConfigPayload_NoDataFallsBackToFileGSE(t *testing.T) {
	defaults := adminDefaults()
	defaults.Gse = probeconfig.GseConfig{}
	disk := config.Configuration{Reporter: &config.ReporterConfig{Endpoint: "127.0.0.1:58626", DataID: 7}}

	got, _, err := loadNoData(t, defaultsJSON(t, defaults), redisGroupState(), disk)
	if err != nil {
		t.Fatalf("file gse should fill the gap, errmsg: %s", err)
	}
	if got.Gse.Endpoint != "127.0.0.1:58626" || got.Gse.DataID != 7 {
		t.Fatalf("gse not taken from file, endpoint: %s, data id: %d", got.Gse.Endpoint, got.Gse.DataID)
	}
}

func TestLoadGenConfigPayload_NoDataWithoutAnyGSEFails(t *testing.T) {
	defaults := adminDefaults()
	defaults.Gse = probeconfig.GseConfig{}

	_, _, err := loadNoData(t, defaultsJSON(t, defaults), redisGroupState(), config.Configuration{})
	if err == nil || err.Error() != errMsgGSERequired {
		t.Fatalf("missing gse everywhere must keep the original error, got: %v", err)
	}
}

// An older admin sends NO_DATA with an empty payload: local mode stays offline, admin mode fails.
func TestLoadGenConfigPayload_EmptyNoDataKeepsOldBehaviour(t *testing.T) {
	_, _, err := loadNoData(t, "", redisGroupState(), config.Configuration{})
	if err == nil || err.Error() != errMsgGSERequired {
		t.Fatalf("local mode should fall back offline, got: %v", err)
	}
	_, _, err = loadNoData(t, "", nil, config.Configuration{})
	if !errors.Is(err, configsync.ErrNoData) {
		t.Fatalf("admin mode should report no data, got: %v", err)
	}
}

func TestLoadGenConfigPayload_AdminModeAcceptsDefaults(t *testing.T) {
	got, noData, err := loadNoData(t, defaultsJSON(t, adminDefaults()), nil, config.Configuration{})
	if err != nil || !noData {
		t.Fatalf("admin mode defaults-only answer, noData: %v, errmsg: %v", noData, err)
	}
	if len(got.Metadata) != 0 || got.Redis == nil {
		t.Fatalf("unexpected payload: %+v", got)
	}
}

// seedFile writes a probe.yaml rendered from a payload with metadata, so it carries endpoints.
func seedFile(t *testing.T) genConfigFile {
	t.Helper()
	path := filepath.Join(t.TempDir(), "probe.yaml")
	resolved := genConfigResolved{endpoints: []string{"127.0.0.1:19001"}, localIP: "127.0.0.1"}
	doc, err := renderNewProbeYAML(resolveTestPayload(), resolved)
	if err != nil {
		t.Fatalf("seed render failed, errmsg: %s", err)
	}
	if err := os.WriteFile(path, []byte(doc), 0o600); err != nil {
		t.Fatalf("seed write failed, errmsg: %s", err)
	}
	src, err := readGenConfigFile(path)
	if err != nil || !src.baseline.usable {
		t.Fatalf("seed read failed, usable: %v, errmsg: %v", src.baseline.usable, err)
	}
	return src
}

func noDataResolved() genConfigResolved {
	return genConfigResolved{endpoints: []string{"127.0.0.1:19001"}, localIP: "127.0.0.1"}
}

func TestRenderLockedProbeYAML_NoDataNewFileHasNoInstances(t *testing.T) {
	_, parsed, err := renderLockedProbeYAML(
		adminDefaults(), noDataResolved(), false, genConfigFile{}, localModeState{}, true)
	if err != nil {
		t.Fatalf("render failed, errmsg: %s", err)
	}
	if parsed.Harvester.AnyEndpoints() {
		t.Fatalf("new file must not invent instances: %+v", parsed.Harvester)
	}
	if parsed.Reporter == nil || parsed.Reporter.Endpoint != "127.0.0.1:58625" || parsed.Reporter.DataID != 9 {
		t.Fatalf("admin gse not written: %+v", parsed.Reporter)
	}
}

func TestRenderLockedProbeYAML_NoDataKeepsFileInstances(t *testing.T) {
	src := seedFile(t)
	_, parsed, err := renderLockedProbeYAML(adminDefaults(), noDataResolved(), false, src, localModeState{}, true)
	if err != nil {
		t.Fatalf("render failed, errmsg: %s", err)
	}
	mysql := parsed.Harvester.MySql
	if mysql == nil || len(mysql.Endpoints) != 1 || mysql.Endpoints[0].Ip != "127.0.0.1" {
		t.Fatalf("file instances dropped: %+v", parsed.Harvester.MySql)
	}
	if mysql.User != "admin-user" || mysql.Interval != 30*time.Second {
		t.Fatalf("admin credentials not applied, user: %s, interval: %s", mysql.User, mysql.Interval)
	}
	if parsed.Reporter == nil || parsed.Reporter.Endpoint != "127.0.0.1:58625" {
		t.Fatalf("admin gse not applied: %+v", parsed.Reporter)
	}
}

// Clearing local metadata must not keep the endpoints those local groups produced.
func TestRenderLockedProbeYAML_NoDataClearDropsInstances(t *testing.T) {
	src := seedFile(t)
	_, parsed, err := renderLockedProbeYAML(
		adminDefaults(), noDataResolved(), false, src, localModeState{isClear: true}, true)
	if err != nil {
		t.Fatalf("render failed, errmsg: %s", err)
	}
	if parsed.Harvester.AnyEndpoints() {
		t.Fatalf("clear kept local instances: %+v", parsed.Harvester)
	}
}

// A sidecar with overlays but no groups keeps the file's instances and still applies overlays.
func TestRenderLockedProbeYAML_NoDataOverlayOnlyKeepsInstances(t *testing.T) {
	src := seedFile(t)
	st := localModeState{
		isLocal: true, sidecarName: "probe_meta_local.yaml",
		spec: config.LocalMetadataSpec{HarvestInterval: "45s", GseEndpoint: "127.0.0.1:58627"},
	}
	_, parsed, err := renderLockedProbeYAML(adminDefaults(), noDataResolved(), false, src, st, true)
	if err != nil {
		t.Fatalf("render failed, errmsg: %s", err)
	}
	mysql := parsed.Harvester.MySql
	if mysql == nil || len(mysql.Endpoints) != 1 {
		t.Fatalf("overlay-only run dropped instances: %+v", parsed.Harvester.MySql)
	}
	if mysql.Interval != 45*time.Second {
		t.Fatalf("sidecar interval not applied: %s", mysql.Interval)
	}
	if parsed.Reporter == nil || parsed.Reporter.Endpoint != "127.0.0.1:58627" {
		t.Fatalf("sidecar gse not applied: %+v", parsed.Reporter)
	}
	if parsed.LocalMetadataFile != "probe_meta_local.yaml" {
		t.Fatalf("sidecar reference lost: %q", parsed.LocalMetadataFile)
	}
}

// The preview and the write must render the same document for a defaults-only answer.
func TestRenderGenConfigPreview_NoDataMatchesWrite(t *testing.T) {
	src := seedFile(t)
	preview, err := renderGenConfigPreview(adminDefaults(), noDataResolved(), src, localModeState{}, false, true)
	if err != nil {
		t.Fatalf("preview failed, errmsg: %s", err)
	}
	written, _, err := renderLockedProbeYAML(adminDefaults(), noDataResolved(), false, src, localModeState{}, true)
	if err != nil {
		t.Fatalf("render failed, errmsg: %s", err)
	}
	if preview != written {
		t.Fatalf("preview differs from write:\n%s\n---\n%s", preview, written)
	}
	if !strings.Contains(preview, "3306") {
		t.Fatalf("preview dropped instances: %s", preview)
	}
}
