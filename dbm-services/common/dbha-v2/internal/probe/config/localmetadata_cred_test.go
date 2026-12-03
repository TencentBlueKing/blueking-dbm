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

package config_test

import (
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"dbm-services/common/dbha-v2/internal/probe/config"
	"dbm-services/common/dbha-v2/pkg/probeconfig"
)

// basePayload carries the GSE block a parseable render needs.
func basePayload() probeconfig.ProbeConfigPayload {
	return probeconfig.ProbeConfigPayload{
		Gse: probeconfig.GseConfig{Endpoint: "127.0.0.1:58625", DataID: 9, ConnTimeout: "5s"},
	}
}

func proxyAdminBlock() *probeconfig.ProbeProxyAdminConfig {
	return &probeconfig.ProbeProxyAdminConfig{
		User: "block-user", Password: "block-pass", Interval: "10s", Timeout: "3s",
	}
}

func renderLocal(
	t *testing.T, payload probeconfig.ProbeConfigPayload, spec config.LocalMetadataSpec,
) config.Configuration {
	t.Helper()
	config.OverridePayloadWithLocal(&payload, spec)
	out, err := config.GenProbeYAMLWithLocal(payload, spec)
	if err != nil {
		t.Fatal(err)
	}
	parsed, err := config.ParseBytes([]byte(out))
	if err != nil {
		t.Fatalf("rendered yaml does not parse: %s, yaml: %s", err, out)
	}
	return parsed
}

func proxyGroup() config.LocalInstanceGroup {
	return config.LocalInstanceGroup{
		ClusterType: "tendbha", MachineType: "proxy", IP: "127.0.0.1",
		Ports: []int{4000}, AdminPorts: []int{5000}, User: "data-user", Password: "data-pass",
	}
}

func TestGenProbeYAMLWithLocal_ProxyAdminUsesAdminCredentials(t *testing.T) {
	g := proxyGroup()
	g.AdminUser, g.AdminPassword = "admin-user", "admin-pass"
	payload := basePayload()
	payload.ProxyAdmin = proxyAdminBlock()
	cfg := renderLocal(t, payload, config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{g}})

	admin := cfg.Harvester.MySqlProxyAdmin
	if admin == nil || len(admin.Endpoints) != 1 {
		t.Fatalf("proxy admin block: %+v", admin)
	}
	if ep := admin.Endpoints[0]; ep.User != "admin-user" || ep.Password != "admin-pass" {
		t.Fatalf("admin port must use admin credentials, got user: %s", ep.User)
	}
	if ep := cfg.Harvester.MySql.Endpoints[0]; ep.User != "data-user" || ep.Password != "data-pass" {
		t.Fatalf("data port must keep group credentials, got user: %s", ep.User)
	}
}

func TestGenProbeYAMLWithLocal_ProxyAdminFallsBackToBlock(t *testing.T) {
	payload := basePayload()
	payload.ProxyAdmin = proxyAdminBlock()
	cfg := renderLocal(t, payload, config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{proxyGroup()}})

	admin := cfg.Harvester.MySqlProxyAdmin
	if ep := admin.Endpoints[0]; ep.User != "" || ep.Password != "" {
		t.Fatalf("admin port without admin_user must carry no endpoint credentials, got user: %s", ep.User)
	}
	if admin.User != "block-user" {
		t.Fatalf("proxy admin block account: %s", admin.User)
	}
}

func TestGenProbeYAMLWithLocal_ProxyAdminEmptyPassword(t *testing.T) {
	g := proxyGroup()
	g.AdminUser = "admin-user"
	cfg := renderLocal(t, basePayload(), config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{g}})
	if ep := cfg.Harvester.MySqlProxyAdmin.Endpoints[0]; ep.User != "admin-user" || ep.Password != "" {
		t.Fatalf("explicit empty admin password must take effect, got user: %s", ep.User)
	}
}

func TestGenProbeYAMLWithLocal_SpiderKeepsGroupCredentials(t *testing.T) {
	spider := config.LocalInstanceGroup{
		ClusterType: "tendbcluster", MachineType: "spider", SpiderRole: "spider_master", IP: "127.0.0.1",
		Ports: []int{25000}, AdminPorts: []int{26000}, User: "spider-user", Password: "spider-pass",
	}
	cfg := renderLocal(t, basePayload(), config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{spider}})
	if cfg.Harvester.MySqlProxyAdmin != nil {
		t.Fatal("spider must not be routed to the proxy admin block")
	}
	ep := cfg.Harvester.MySql.Endpoints[0]
	if ep.User != "spider-user" || ep.Password != "spider-pass" || len(ep.AdminPorts) != 1 {
		t.Fatalf("spider endpoint: user: %s, admin ports: %v", ep.User, ep.AdminPorts)
	}
}

func TestGenProbeYAMLWithLocal_StrictInstanceMetadata(t *testing.T) {
	payload := probeconfig.ProbeConfigPayload{
		Gse:   probeconfig.GseConfig{Endpoint: "127.0.0.1:58625", DataID: 9, ConnTimeout: "5s"},
		Redis: &probeconfig.ProbeRedisConfig{User: "block-user", Password: "block-pass", Interval: "20s", Timeout: "3s"},
		Metadata: []probeconfig.ProbeMetadataItem{
			{IP: "127.0.0.1", Port: 30000, ClusterType: "RedisInstance", MachineType: "tendiscache",
				AccessLayer: "storage", Password: "remote-pass"},
			{IP: "127.0.0.1", Port: 30001, ClusterType: "RedisInstance", MachineType: "tendiscache",
				AccessLayer: "storage", Password: "remote-pass"},
		},
	}
	local := config.LocalInstanceGroup{
		ClusterType: "RedisInstance", MachineType: "tendiscache", IP: "127.0.0.1", Ports: []int{30000},
	}
	cfg := renderLocal(t, payload, config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{local}})

	redis := cfg.Harvester.Redis
	if redis == nil || len(redis.Endpoints) != 1 {
		t.Fatalf("redis block: %+v", redis)
	}
	ep := redis.Endpoints[0]
	if ep.Password != "" || ep.User != "" {
		t.Fatal("local redis group without credentials must not inherit the remote password")
	}
	if !reflect.DeepEqual(ep.Ports, []string{"30000"}) {
		t.Fatalf("remote-only instance leaked into the render: %v", ep.Ports)
	}
	if cfg.Reporter.Endpoint != "127.0.0.1:58625" || cfg.Reporter.DataID != 9 || redis.Interval.String() != "20s" {
		t.Fatalf("empty local gse / interval must keep admin values, reporter: %+v, interval: %s",
			cfg.Reporter, redis.Interval)
	}
}

func TestLocalInstanceGroup_LogStringMasksEmptyAndAdmin(t *testing.T) {
	g := proxyGroup()
	g.Password = ""
	g.AdminUser, g.AdminPassword = "admin-user", "admin-secret"
	s := g.LogString()
	if !strings.Contains(s, "password: <empty>") || !strings.Contains(s, "admin_password: ***") {
		t.Fatalf("log string: %s", s)
	}
	if strings.Contains(s, "admin-secret") {
		t.Fatalf("log string leaked the admin password: %s", s)
	}
}

func TestLocalInstanceGroup_IsMySQLProxy(t *testing.T) {
	if !proxyGroup().IsMySQLProxy() {
		t.Fatal("tendbha proxy with derived access layer should be mysql-proxy")
	}
	backend := config.LocalInstanceGroup{ClusterType: "tendbha", MachineType: "backend"}
	redis := config.LocalInstanceGroup{ClusterType: "TwemproxyRedisInstance", MachineType: "twemproxy"}
	if backend.IsMySQLProxy() || redis.IsMySQLProxy() {
		t.Fatal("backend and twemproxy are not mysql-proxy")
	}
}

func TestLocalSpec_AdminCredentialsRoundTrip(t *testing.T) {
	g := proxyGroup()
	g.AdminUser, g.AdminPassword = "admin-user", "admin-pass"
	spec := config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{g}}
	path := filepath.Join(t.TempDir(), "side.yaml")
	if _, err := config.WriteLocalSpecLocked(path, spec); err != nil {
		t.Fatal(err)
	}
	got, err := config.LoadLocalSpec(path)
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(got, spec) {
		t.Fatalf("round trip: %+v", got)
	}

	raw, err := config.MarshalLocalSpec(config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{proxyGroup()}})
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(raw), "adminUser") || strings.Contains(string(raw), "adminPassword") {
		t.Fatalf("empty admin credentials must be omitted: %s", raw)
	}
}

func redisLocalGroup(port int, password string, clusterID int) config.LocalInstanceGroup {
	return config.LocalInstanceGroup{
		ClusterType: "RedisInstance", MachineType: "tendiscache", AccessLayer: "storage",
		IP: "127.0.0.1", Ports: []int{port}, Password: password, ClusterID: clusterID,
	}
}

func TestGenProbeYAMLWithLocal_NoClusterIDKeepsOneEndpointPerPort(t *testing.T) {
	spec := config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{
		redisLocalGroup(30000, "p1", 0),
		redisLocalGroup(30001, "p2", 0),
		redisLocalGroup(30002, "p3", 0),
	}}
	cfg := renderLocal(t, basePayload(), spec)
	redis := cfg.Harvester.Redis
	if redis == nil || len(redis.Endpoints) != 3 {
		t.Fatalf("one endpoint per instance expected, got: %+v", redis)
	}
	want := map[string]string{"30000": "p1", "30001": "p2", "30002": "p3"}
	for _, ep := range redis.Endpoints {
		if len(ep.Ports) != 1 || ep.ClusterID != 0 {
			t.Fatalf("endpoint must carry one port and no cluster id: %+v", ep)
		}
		if got := want[ep.Ports[0]]; got != ep.Password {
			t.Fatalf("port %s password: %s, want: %s", ep.Ports[0], ep.Password, got)
		}
	}
}

func TestGenProbeYAMLWithLocal_ClusterIDMergesPorts(t *testing.T) {
	spec := config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{
		redisLocalGroup(30000, "p1", 1001),
		redisLocalGroup(30001, "p1", 1001),
		redisLocalGroup(30002, "p2", 1002),
	}}
	cfg := renderLocal(t, basePayload(), spec)
	redis := cfg.Harvester.Redis
	if redis == nil || len(redis.Endpoints) != 2 {
		t.Fatalf("one endpoint per cluster expected, got: %+v", redis)
	}
	byCluster := map[int]config.DbEndpointConfig{}
	for _, ep := range redis.Endpoints {
		byCluster[ep.ClusterID] = ep
	}
	first := byCluster[1001]
	if len(first.Ports) != 2 || first.Password != "p1" {
		t.Fatalf("cluster 1001 endpoint: %+v", first)
	}
	second := byCluster[1002]
	if len(second.Ports) != 1 || second.Ports[0] != "30002" || second.Password != "p2" {
		t.Fatalf("cluster 1002 endpoint: %+v", second)
	}
}

func TestGenProbeYAMLWithLocal_MysqlClusterIDDoesNotMerge(t *testing.T) {
	spec := config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{
		{ClusterType: "tendbha", MachineType: "backend", AccessLayer: "storage",
			IP: "127.0.0.1", Ports: []int{3306}, User: "u", Password: "p1", ClusterID: 1001},
		{ClusterType: "tendbha", MachineType: "backend", AccessLayer: "storage",
			IP: "127.0.0.1", Ports: []int{3307}, User: "u", Password: "p2", ClusterID: 1002},
	}}
	cfg := renderLocal(t, basePayload(), spec)
	mysql := cfg.Harvester.MySql
	if mysql == nil || len(mysql.Endpoints) != 2 {
		t.Fatalf("mysql groups must keep one endpoint per port: %+v", mysql)
	}
	passwords := map[string]string{}
	for _, ep := range mysql.Endpoints {
		if len(ep.Ports) != 1 || ep.ClusterID != 0 {
			t.Fatalf("mysql endpoint must not carry a cluster id: %+v", ep)
		}
		passwords[ep.Ports[0]] = ep.Password
	}
	if passwords["3306"] != "p1" || passwords["3307"] != "p2" {
		t.Fatalf("mysql credentials must stay per endpoint: %+v", passwords)
	}
}

func TestGenProbeYAMLWithLocal_NoClusterIDSingleGroupMultiplePorts(t *testing.T) {
	g := redisLocalGroup(30000, "p1", 0)
	g.Ports = []int{30000, 30001}
	cfg := renderLocal(t, basePayload(), config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{g}})
	if cfg.Harvester.Redis == nil || len(cfg.Harvester.Redis.Endpoints) != 2 {
		t.Fatalf("multiple ports of one group must not merge: %+v", cfg.Harvester.Redis)
	}
}

func TestGenProbeYAMLWithLocal_MysqlProxyAdminPortRenderedOnce(t *testing.T) {
	g := proxyGroup()
	g.Ports = []int{4000, 4001}
	g.AdminUser, g.AdminPassword = "admin-user", "admin-pass"
	payload := basePayload()
	payload.ProxyAdmin = proxyAdminBlock()
	cfg := renderLocal(t, payload, config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{g}})
	if cfg.Harvester.MySql == nil || len(cfg.Harvester.MySql.Endpoints) != 2 {
		t.Fatalf("mysql data endpoints: %+v", cfg.Harvester.MySql)
	}
	admin := cfg.Harvester.MySqlProxyAdmin
	if admin == nil || len(admin.Endpoints) != 1 {
		t.Fatalf("proxy admin endpoints: %+v", admin)
	}
	ep := admin.Endpoints[0]
	if ep.User != "admin-user" || ep.Password != "admin-pass" || len(ep.AdminPorts) != 1 {
		t.Fatalf("admin endpoint credentials: %+v", ep)
	}
}

func renderLocalYAML(t *testing.T, spec config.LocalMetadataSpec) string {
	t.Helper()
	payload := basePayload()
	config.OverridePayloadWithLocal(&payload, spec)
	out, err := config.GenProbeYAMLWithLocal(payload, spec)
	if err != nil {
		t.Fatal(err)
	}
	return out
}

func TestGenProbeYAMLWithLocal_DeterministicWithoutClusterID(t *testing.T) {
	spec := config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{
		redisLocalGroup(30000, "p1", 0),
		redisLocalGroup(30001, "p2", 0),
		redisLocalGroup(30002, "p3", 0),
	}}
	first := renderLocalYAML(t, spec)
	for i := 0; i < 10; i++ {
		if out := renderLocalYAML(t, spec); out != first {
			t.Fatalf("render is not deterministic on iter %d", i)
		}
	}
}

func TestGenProbeYAMLWithLocal_GroupOrderDoesNotChangeOutput(t *testing.T) {
	groups := []config.LocalInstanceGroup{
		redisLocalGroup(30000, "p1", 0),
		redisLocalGroup(30001, "p2", 0),
		redisLocalGroup(30002, "p3", 0),
	}
	first := renderLocalYAML(t, config.LocalMetadataSpec{Groups: groups})
	reordered := config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{
		groups[2], groups[0], groups[1],
	}}
	if out := renderLocalYAML(t, reordered); out != first {
		t.Fatal("rendered yaml must not depend on the order of local groups")
	}
}

func TestGenProbeYAMLWithLocal_AdminOnlyMysqlProxyGroup(t *testing.T) {
	g := config.LocalInstanceGroup{
		ClusterType: "tendbha", MachineType: "proxy", IP: "127.0.0.1",
		AdminPorts: []int{5000}, AdminUser: "admin-user", AdminPassword: "admin-pass",
	}
	cfg := renderLocal(t, basePayload(), config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{g}})
	admin := cfg.Harvester.MySqlProxyAdmin
	if admin == nil || len(admin.Endpoints) != 1 {
		t.Fatalf("admin-only group must produce one admin endpoint: %+v", admin)
	}
	ep := admin.Endpoints[0]
	if len(ep.AdminPorts) != 1 || ep.AdminPorts[0] != "5000" {
		t.Fatalf("admin endpoint ports: %+v", ep)
	}
	if ep.User != "admin-user" || ep.Password != "admin-pass" {
		t.Fatalf("admin endpoint credentials: %+v", ep)
	}
	if cfg.Harvester.MySql != nil && len(cfg.Harvester.MySql.Endpoints) != 0 {
		t.Fatalf("admin-only group must not produce mysql data endpoints: %+v", cfg.Harvester.MySql)
	}
}

func TestGenProbeYAMLWithLocal_AdminOnlyMatchesClusterBranch(t *testing.T) {
	adminOnly := func(clusterID int) config.LocalInstanceGroup {
		return config.LocalInstanceGroup{
			ClusterType: "RedisInstance", MachineType: "tendiscache", IP: "127.0.0.1",
			AdminPorts: []int{5000}, Password: "p1", ClusterID: clusterID,
		}
	}
	without := renderLocal(t, basePayload(), config.LocalMetadataSpec{
		Groups: []config.LocalInstanceGroup{adminOnly(0)},
	})
	with := renderLocal(t, basePayload(), config.LocalMetadataSpec{
		Groups: []config.LocalInstanceGroup{adminOnly(1001)},
	})
	if without.Harvester.Redis == nil || with.Harvester.Redis == nil {
		t.Fatalf("both branches must render a redis block: %+v / %+v",
			without.Harvester.Redis, with.Harvester.Redis)
	}
	if len(without.Harvester.Redis.Endpoints) != 1 || len(with.Harvester.Redis.Endpoints) != 1 {
		t.Fatalf("both branches must produce one endpoint: %+v / %+v",
			without.Harvester.Redis.Endpoints, with.Harvester.Redis.Endpoints)
	}
	a, b := without.Harvester.Redis.Endpoints[0], with.Harvester.Redis.Endpoints[0]
	if !reflect.DeepEqual(a.AdminPorts, b.AdminPorts) || a.Password != b.Password {
		t.Fatalf("branches disagree on admin ports or credentials: %+v / %+v", a, b)
	}
	if a.ClusterID != 0 || b.ClusterID != 1001 {
		t.Fatalf("unexpected cluster ids: %d / %d", a.ClusterID, b.ClusterID)
	}
}

func TestGenProbeYAMLWithLocal_EmptyGroupProducesNoEndpoints(t *testing.T) {
	g := config.LocalInstanceGroup{
		ClusterType: "RedisInstance", MachineType: "tendiscache", IP: "127.0.0.1",
	}
	cfg := renderLocal(t, basePayload(), config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{g}})
	if cfg.Harvester.AnyEndpoints() {
		t.Fatalf("group without ports must not render endpoints: %+v", cfg.Harvester)
	}
}

func TestGenProbeYAMLWithLocal_ConflictingClusterCredentialsNotMerged(t *testing.T) {
	spec := config.LocalMetadataSpec{Groups: []config.LocalInstanceGroup{
		redisLocalGroup(30000, "p1", 1001),
		redisLocalGroup(30001, "p2", 1001),
		redisLocalGroup(30002, "p1", 1001),
	}}
	cfg := renderLocal(t, basePayload(), spec)
	redis := cfg.Harvester.Redis
	if redis == nil || len(redis.Endpoints) != 2 {
		t.Fatalf("conflicting credentials must not merge: %+v", redis)
	}
	byPassword := map[string]config.DbEndpointConfig{}
	for _, ep := range redis.Endpoints {
		if ep.ClusterID != 1001 {
			t.Fatalf("endpoint must keep its cluster id: %+v", ep)
		}
		byPassword[ep.Password] = ep
	}
	if len(byPassword) != 2 {
		t.Fatalf("expected two credential groups: %+v", byPassword)
	}
	if got := byPassword["p1"].Ports; !reflect.DeepEqual(got, []string{"30000", "30002"}) {
		t.Fatalf("matching groups must still merge: %+v", got)
	}
	if got := byPassword["p2"].Ports; !reflect.DeepEqual(got, []string{"30001"}) {
		t.Fatalf("conflicting group must keep its own endpoint: %+v", got)
	}
}
