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
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/probe/config"
	"dbm-services/common/dbha-v2/pkg/probeconfig"
)

func keptHarvester() config.HarvesterConfig {
	return config.HarvesterConfig{
		MySql: &config.RawHarvesterConfig{
			User: "old-user", Interval: 20 * time.Second, Timeout: 5 * time.Second,
			Endpoints: []config.DbEndpointConfig{{
				Proto: config.DefaultEndpointProto, Ip: "127.0.0.1", Ports: []string{"3306"},
				ClusterType: "tendbha", MachineType: "backend", AccessLayer: "storage",
			}},
		},
		MySqlProxyAdmin: &config.RawHarvesterConfig{
			User: "proxy-admin", Interval: 20 * time.Second, Timeout: 5 * time.Second,
			Endpoints: []config.DbEndpointConfig{{
				Proto: config.DefaultEndpointProto, Ip: "127.0.0.1", AdminPorts: []string{"11000"},
				ClusterType: "tendbha", MachineType: "proxy", AccessLayer: "proxy",
			}},
		},
	}
}

func renderKept(
	t *testing.T, payload probeconfig.ProbeConfigPayload, spec config.LocalMetadataSpec,
) config.Configuration {
	t.Helper()
	if payload.Gse.ConnTimeout == "" {
		payload.Gse.ConnTimeout = "5s"
	}
	out, err := config.GenProbeYAMLKeepEndpoints(payload, spec, keptHarvester())
	if err != nil {
		t.Fatalf("render failed, errmsg: %s", err)
	}
	parsed, err := config.ParseBytes([]byte(out))
	if err != nil {
		t.Fatalf("parse failed, errmsg: %s", err)
	}
	return parsed
}

// Credentials and reporter follow admin while the endpoints stay the file's.
func TestGenProbeYAMLKeepEndpoints_AdminCredsFileEndpoints(t *testing.T) {
	parsed := renderKept(t, probeconfig.ProbeConfigPayload{
		Gse:   probeconfig.GseConfig{Endpoint: "127.0.0.1:58625", DataID: 9},
		MySQL: &probeconfig.ProbeMySQLConfig{User: "admin-user", Interval: "30s", Timeout: "6s"},
	}, config.LocalMetadataSpec{})

	mysql := parsed.Harvester.MySql
	if mysql == nil || len(mysql.Endpoints) != 1 || mysql.User != "admin-user" || mysql.Interval != 30*time.Second {
		t.Fatalf("mysql block: %+v", mysql)
	}
	if parsed.Reporter == nil || parsed.Reporter.Endpoint != "127.0.0.1:58625" {
		t.Fatalf("reporter: %+v", parsed.Reporter)
	}
}

// Without payload.ProxyAdmin the block keeps its own account and is not folded into mysql.
func TestGenProbeYAMLKeepEndpoints_MissingBlockKeepsFileBlock(t *testing.T) {
	parsed := renderKept(t, probeconfig.ProbeConfigPayload{
		MySQL: &probeconfig.ProbeMySQLConfig{User: "admin-user", Interval: "30s", Timeout: "6s"},
	}, config.LocalMetadataSpec{})

	proxy := parsed.Harvester.MySqlProxyAdmin
	if proxy == nil || len(proxy.Endpoints) != 1 || proxy.User != "proxy-admin" {
		t.Fatalf("proxy admin block lost or changed: %+v", proxy)
	}
	if len(parsed.Harvester.MySql.Endpoints) != 1 {
		t.Fatalf("proxy admin endpoints folded into mysql: %+v", parsed.Harvester.MySql.Endpoints)
	}
}

func TestGenProbeYAMLKeepEndpoints_SpecIntervalOverride(t *testing.T) {
	parsed := renderKept(t, probeconfig.ProbeConfigPayload{
		MySQL: &probeconfig.ProbeMySQLConfig{User: "admin-user", Interval: "30s", Timeout: "6s"},
	}, config.LocalMetadataSpec{HarvestInterval: "45s"})

	if parsed.Harvester.MySql.Interval != 45*time.Second ||
		parsed.Harvester.MySqlProxyAdmin.Interval != 45*time.Second {
		t.Fatalf("interval override not applied, mysql: %s, proxy: %s",
			parsed.Harvester.MySql.Interval, parsed.Harvester.MySqlProxyAdmin.Interval)
	}
}
