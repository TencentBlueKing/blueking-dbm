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
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/probe/config"
	"dbm-services/common/dbha-v2/internal/probe/harvester/base"
)

func TestRenderedProbeTemplateParsesInGo(t *testing.T) {
	pythonBin, err := exec.LookPath("python3")
	if err != nil {
		t.Fatalf("python3 is required to render the probe template, errmsg: %s", err)
	}

	repoRoot := filepath.Join("..", "..", "..")
	scriptPath := filepath.Join(repoRoot, "scripts", "render_configs.py")
	templateDir := filepath.Join(repoRoot, "etc", "templates")
	exampleRC := filepath.Join(repoRoot, "etc", "dbha-v2.probe.rc.example")

	t.Run("redis enabled", func(t *testing.T) {
		outDir := t.TempDir()
		cmd := exec.Command(pythonBin, scriptPath,
			"--module", "probe",
			"--rc", exampleRC,
			"--template-dir", templateDir,
			"--out-dir", outDir,
			"--ip-detect-udp-connect-host", "127.0.0.1",
		)
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("render_configs.py failed, errmsg: %s, output: %s", err, string(out))
		}

		data, err := os.ReadFile(filepath.Join(outDir, "probe.yaml"))
		if err != nil {
			t.Fatalf("read rendered probe.yaml failed, errmsg: %s", err)
		}

		parsed, err := config.ParseBytes(data)
		if err != nil {
			t.Fatalf("ParseBytes failed on rendered probe.yaml, errmsg: %s", err)
		}

		if parsed.Collect.CollectTaskGoroutines != 8 || parsed.Collect.HostMetricInterval != 10*time.Second {
			t.Fatalf("unexpected collect config: %+v", parsed.Collect)
		}
		wantClient := config.ClientConfig{
			PingTime:              5 * time.Second,
			PingTimeout:           10 * time.Second,
			MaxReceiveMessageSize: 10485760,
			MaxSendMessageSize:    10485760,
		}
		if !reflect.DeepEqual(parsed.Client, wantClient) {
			t.Fatalf("unexpected client config: %+v, want %+v", parsed.Client, wantClient)
		}

		mysql := parsed.Harvester.MySql
		if mysql == nil {
			t.Fatal("expected harvester.mysql to be parsed")
		}
		if mysql.Interval != 20*time.Second || mysql.HeartbeatInterval != 3*time.Second ||
			mysql.ReplDelayInterval != 20*time.Second || mysql.Timeout != 10*time.Second {
			t.Fatalf("unexpected mysql timing: %+v", mysql)
		}
		if len(mysql.Endpoints) != 1 || mysql.Endpoints[0].Ip != "127.0.0.1" {
			t.Fatalf("unexpected mysql endpoints: %+v", mysql.Endpoints)
		}
		if mysql.Endpoints[0].ClusterID != 0 || mysql.Endpoints[0].User != "" || mysql.Endpoints[0].Password != "" {
			t.Fatalf("unexpected mysql endpoint identity: %+v", mysql.Endpoints[0])
		}
		proxy := parsed.Harvester.MySqlProxyAdmin
		if proxy == nil {
			t.Fatal("expected harvester.mysqlProxyAdmin to be parsed")
		}
		if proxy.Interval != 20*time.Second || proxy.HeartbeatInterval != 3*time.Second ||
			proxy.ReplDelayInterval != 20*time.Second || proxy.Timeout != 5*time.Second ||
			proxy.User != "" || proxy.Password != "" {
			t.Fatalf("unexpected mysqlProxyAdmin config: %+v", proxy)
		}
		if len(proxy.Endpoints) != 1 || proxy.Endpoints[0].Ip != "127.0.0.1" ||
			proxy.Endpoints[0].ClusterID != 0 || proxy.Endpoints[0].User != "" || proxy.Endpoints[0].Password != "" ||
			len(proxy.Endpoints[0].Ports) != 0 || len(proxy.Endpoints[0].AdminPorts) != 0 {
			t.Fatalf("unexpected mysqlProxyAdmin endpoints: %+v", proxy.Endpoints)
		}
		if !reflect.DeepEqual(mysql.Endpoints[0].Ports, []string{"1000-2000", "20003"}) {
			t.Fatalf("unexpected mysql ports: %v", mysql.Endpoints[0].Ports)
		}
		for _, item := range mysql.Endpoints[0].Ports {
			if _, err := base.ParsePorts(item); err != nil {
				t.Fatalf("mysql port entry %q failed ParsePorts, errmsg: %s", item, err)
			}
		}

		redis := parsed.Harvester.Redis
		if redis == nil {
			t.Fatal("expected harvester.redis to be parsed")
		}
		if redis.Interval != 20*time.Second || redis.Timeout != 5*time.Second || redis.Password != "" {
			t.Fatalf("unexpected redis config: %+v", redis)
		}
		if len(redis.Endpoints) != 1 || redis.Endpoints[0].Ip != "127.0.0.1" || redis.Endpoints[0].ClusterID != 0 {
			t.Fatalf("unexpected redis endpoints: %+v", redis.Endpoints)
		}
		if !reflect.DeepEqual(redis.Endpoints[0].Ports, []string{"6379", "10000-12000"}) {
			t.Fatalf("unexpected redis ports: %v", redis.Endpoints[0].Ports)
		}
		for _, item := range redis.Endpoints[0].Ports {
			if _, err := base.ParsePorts(item); err != nil {
				t.Fatalf("redis port entry %q failed ParsePorts, errmsg: %s", item, err)
			}
		}
	})

	t.Run("redis disabled", func(t *testing.T) {
		tmpDir := t.TempDir()
		rawRC, err := os.ReadFile(exampleRC)
		if err != nil {
			t.Fatalf("read example rc failed, errmsg: %s", err)
		}
		rcText := strings.Replace(string(rawRC), "PROBE_REDIS_SHARD_ENABLED=1", "PROBE_REDIS_SHARD_ENABLED=0", 1)
		rcPath := filepath.Join(tmpDir, "probe.rc")
		if err := os.WriteFile(rcPath, []byte(rcText), 0600); err != nil {
			t.Fatalf("write rc failed, errmsg: %s", err)
		}

		outDir := filepath.Join(tmpDir, "out")
		cmd := exec.Command(pythonBin, scriptPath,
			"--module", "probe",
			"--rc", rcPath,
			"--template-dir", templateDir,
			"--out-dir", outDir,
			"--ip-detect-udp-connect-host", "127.0.0.1",
		)
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("render_configs.py failed, errmsg: %s, output: %s", err, string(out))
		}

		data, err := os.ReadFile(filepath.Join(outDir, "probe.yaml"))
		if err != nil {
			t.Fatalf("read rendered probe.yaml failed, errmsg: %s", err)
		}

		parsed, err := config.ParseBytes(data)
		if err != nil {
			t.Fatalf("ParseBytes failed on rendered probe.yaml, errmsg: %s", err)
		}
		if parsed.Harvester.MySql == nil {
			t.Fatal("expected harvester.mysql when redis is disabled")
		}
		if parsed.Harvester.MySqlProxyAdmin == nil {
			t.Fatal("expected harvester.mysqlProxyAdmin when redis is disabled")
		}
		if parsed.Harvester.Redis != nil {
			t.Fatalf("expected harvester.redis to be nil when disabled, got: %+v", parsed.Harvester.Redis)
		}
	})
}

func TestLegacyPreMergeProbeRCParsesInGo(t *testing.T) {
	pythonBin, err := exec.LookPath("python3")
	if err != nil {
		t.Fatalf("python3 is required to render the probe template, errmsg: %s", err)
	}

	repoRoot := filepath.Join("..", "..", "..")
	scriptPath := filepath.Join(repoRoot, "scripts", "render_configs.py")
	templateDir := filepath.Join(repoRoot, "etc", "templates")
	tmpDir := t.TempDir()
	legacyRC := strings.Join([]string{
		"COMMON_VERSION=v2.0.0",
		"COMMON_LOG_LEVEL=debug",
		"COMMON_LOG_FILE_COUNT=10",
		"COMMON_LOG_FILE_SIZE=100",
		"PROBE_NAME=probe",
		`PROBE_SERVICE_ID=""`,
		"PROBE_PID_FILE=./pids/probe.pid",
		"PROBE_REPORTER_NAME=gse",
		`PROBE_REPORTER_ENDPOINT=""`,
		"PROBE_REPORTER_DATA_ID=0",
		"PROBE_REPORTER_CONN_TIMEOUT=5s",
		"PROBE_REPORTER_BKCLOUD_ID=0",
		"PROBE_REPORTER_LOCAL_SOCKET_PORT=0",
		"PROBE_CLIENT_PING_TIME=5s",
		"PROBE_CLIENT_PING_TIMEOUT=10s",
		"PROBE_CLIENT_MAX_RECEIVE_MESSAGE_SIZE=10485760",
		"PROBE_CLIENT_MAX_SEND_MESSAGE_SIZE=10485760",
		"PROBE_CLIENT_RECEIVER_RECONNECT_INTERVAL=5s",
		"PROBE_CLIENT_RECEIVER_MAX_RECONNECT_ATTEMPTS=10",
		`PROBE_ADMIN_ENDPOINTS=""`,
		"PROBE_ADMIN_BK_CLOUD_ID=0",
		`PROBE_ADMIN_LOCAL_IP=""`,
		"PROBE_ADMIN_SYNC_INTERVAL=0s",
		"PROBE_MYSQL_USER=root",
		"PROBE_MYSQL_PASSWORD=root",
		"PROBE_MYSQL_INTERVAL=20s",
		"PROBE_MYSQL_EP_PROTO=tcp",
		`PROBE_MYSQL_EP_CLUSTER_TYPE=""`,
		`PROBE_MYSQL_EP_MACHINE_TYPE=""`,
		`PROBE_MYSQL_EP_INSTANCE_ROLE=""`,
		`PROBE_MYSQL_EP_ACCESS_LAYER=""`,
		"PROBE_MYSQL_EP_IP=127.0.0.1",
		"PROBE_MYSQL_EP_PORTS=[1000-2000,20003]",
		"PROBE_MYSQL_EP_ADMIN_PORTS=[]",
		"PROBE_REDIS_SHARD_ENABLED=1",
		`PROBE_REDIS_PASSWORD="legacy-unused-block-pwd"`,
		"PROBE_REDIS_INTERVAL=20s",
		"PROBE_REDIS_TIMEOUT=5s",
		"PROBE_REDIS_EP_PROTO=tcp",
		`PROBE_REDIS_EP_CLUSTER_TYPE=""`,
		`PROBE_REDIS_EP_MACHINE_TYPE=""`,
		`PROBE_REDIS_EP_ACCESS_LAYER=""`,
		"PROBE_REDIS_EP_IP=127.0.0.1",
		"PROBE_REDIS_EP_PORTS=[3306,10000-12000]",
		"PROBE_REDIS_EP_ADMIN_PORTS=[]",
		"PROBE_HEALTH_DISK_WRITE_DIRS=[]",
		"PROBE_LOG_PATH=./logs/probe.log",
		"",
	}, "\n")
	rcPath := filepath.Join(tmpDir, "probe.rc")
	if err := os.WriteFile(rcPath, []byte(legacyRC), 0600); err != nil {
		t.Fatalf("write legacy rc failed, errmsg: %s", err)
	}

	outDir := filepath.Join(tmpDir, "out")
	cmd := exec.Command(pythonBin, scriptPath,
		"--module", "probe",
		"--rc", rcPath,
		"--template-dir", templateDir,
		"--out-dir", outDir,
		"--ip-detect-udp-connect-host", "127.0.0.1",
	)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("render_configs.py failed on legacy rc, errmsg: %s, output: %s", err, string(out))
	}

	data, err := os.ReadFile(filepath.Join(outDir, "probe.yaml"))
	if err != nil {
		t.Fatalf("read rendered probe.yaml failed, errmsg: %s", err)
	}

	parsed, err := config.ParseBytes(data)
	if err != nil {
		t.Fatalf("ParseBytes failed on legacy rendered probe.yaml, errmsg: %s", err)
	}
	if parsed.Collect.CollectTaskGoroutines != 8 || parsed.Collect.HostMetricInterval != 10*time.Second {
		t.Fatalf("unexpected default collect config: %+v", parsed.Collect)
	}
	if parsed.Harvester.MySql == nil || parsed.Harvester.MySql.HeartbeatInterval != 3*time.Second ||
		parsed.Harvester.MySql.Timeout != 10*time.Second {
		t.Fatalf("unexpected default mysql config: %+v", parsed.Harvester.MySql)
	}
	if parsed.Harvester.Redis == nil || len(parsed.Harvester.Redis.Endpoints) != 1 ||
		parsed.Harvester.Redis.Password != "" || parsed.Harvester.Redis.Endpoints[0].Password != "" ||
		parsed.Harvester.Redis.Endpoints[0].User != "" || parsed.Harvester.Redis.Endpoints[0].InstanceRole != "" {
		t.Fatalf("unexpected default redis config: %+v", parsed.Harvester.Redis)
	}
}
