package atomproxy

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"dbm-services/redis/db-tools/dbactuator/models/myredis"
	"dbm-services/redis/db-tools/dbactuator/pkg/consts"
)

const sampleClusterPredixyConf = `Bind 1.1.1.1:50000
ClusterServerPool {
    Password "redispass"
    Servers {
        + 1.1.1.1:30000
        + 2.2.2.2:30000
    }
}
`

const sampleStandalonePredixyConf = `Bind 1.1.1.1:50000
StandaloneServerPool {
    Password "redispass"
    Distribution modula
    Masters {
        + 1.1.1.1:30000 0-209999
        + 2.2.2.2:30000 210000-419999
    }
}
`

func writeTempPredixyConf(t *testing.T, content string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "predixy.conf")
	if err := os.WriteFile(path, []byte(content), 0644); err != nil {
		t.Fatalf("write predixy.conf: %v", err)
	}
	return path
}

func TestPredixyConfServerDiff(t *testing.T) {
	cases := []struct {
		name        string
		conf        string
		clusterType string
		servers     []*myredis.PredixyInfoServer
		wantMissing []string
		wantErr     string
	}{
		{
			name: "standalone_consistent", conf: sampleStandalonePredixyConf,
			clusterType: consts.TendisTypePredixyTendisplusInstance,
			servers: []*myredis.PredixyInfoServer{
				{Server: "1.1.1.1:30000", Slots: "0-209999"},
				{Server: "2.2.2.2:30000", Slots: "210000-419999"},
			},
		},
		{
			name: "cluster_consistent", conf: sampleClusterPredixyConf,
			clusterType: consts.TendisTypePredixyRedisCluster,
			servers:     []*myredis.PredixyInfoServer{{Server: "1.1.1.1:30000"}, {Server: "2.2.2.2:30000"}},
		},
		{
			name: "standalone_missing_masters_block", conf: sampleClusterPredixyConf,
			clusterType: consts.TendisTypePredixyTendisplusInstance,
			servers:     []*myredis.PredixyInfoServer{{Server: "1.1.1.1:30000", Slots: "0-419999"}},
			wantErr:     "expect exactly 1 'Masters {}' block,got 0",
		},
		{
			name: "standalone_duplicate_masters_block", conf: sampleStandalonePredixyConf + "\nMasters {\n + 3.3.3.3:30000 0-1\n}\n",
			clusterType: consts.TendisTypePredixyTendisplusInstance,
			servers:     []*myredis.PredixyInfoServer{{Server: "1.1.1.1:30000", Slots: "0-209999"}},
			wantErr:     "expect exactly 1 'Masters {}' block,got 2",
		},
		{
			name: "cluster_missing_servers_block", conf: sampleStandalonePredixyConf,
			clusterType: consts.TendisTypePredixyTendisplusCluster,
			servers:     []*myredis.PredixyInfoServer{{Server: "1.1.1.1:30000"}},
			wantErr:     "expect exactly 1 'Servers {}' block,got 0",
		},
		{
			name:        "port_prefix_and_comment_not_false_matched",
			conf:        "StandaloneServerPool {\nMasters {\n + 1.1.1.1:30000 0-209999\n # + 2.2.2.2:30000 210000-419999\n}\n}\n",
			clusterType: consts.TendisTypePredixyTendisplusInstance,
			servers: []*myredis.PredixyInfoServer{
				{Server: "1.1.1.1:3000", Slots: "0-209999"},
				{Server: "2.2.2.2:30000", Slots: "210000-419999"},
			},
			wantMissing: []string{"1.1.1.1:3000", "2.2.2.2:30000"},
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			missing, _, err := predixyConfServerDiff(writeTempPredixyConf(t, tc.conf), tc.clusterType, tc.servers)
			if tc.wantErr != "" {
				if err == nil || !strings.Contains(err.Error(), tc.wantErr) {
					t.Fatalf("err=%v, want %q", err, tc.wantErr)
				}
				return
			}
			if err != nil {
				t.Fatalf("unexpected err: %v", err)
			}
			if strings.Join(missing, ",") != strings.Join(tc.wantMissing, ",") {
				t.Fatalf("missing=%v, want %v", missing, tc.wantMissing)
			}
		})
	}
}

func TestSyncPredixyConf(t *testing.T) {
	newJob := func(clusterType string) *ProxyVersionUpgrade {
		return &ProxyVersionUpgrade{
			runtime: newProxyTestRuntime(),
			params:  ProxyVersionUpgradeParams{IP: "1.1.1.1", Port: 50000, ClusterType: clusterType},
		}
	}

	t.Run("standalone_consistent_skips_rewrite", func(t *testing.T) {
		confFile := writeTempPredixyConf(t, sampleStandalonePredixyConf)
		servers := []*myredis.PredixyInfoServer{
			{Server: "1.1.1.1:30000", Slots: "0-209999"},
			{Server: "2.2.2.2:30000", Slots: "210000-419999"},
		}
		called := false
		err := newJob(consts.TendisTypePredixyTendisplusInstance).syncPredixyConf(confFile, servers, func() error {
			called = true
			return nil
		})
		if err != nil || called {
			t.Fatalf("err=%v called=%v, want nil/false", err, called)
		}
	})

	t.Run("standalone_prefers_config_rewrite", func(t *testing.T) {
		confFile := writeTempPredixyConf(t, sampleStandalonePredixyConf)
		servers := []*myredis.PredixyInfoServer{
			{Server: "3.3.3.3:30000", Slots: "0-209999"},
			{Server: "2.2.2.2:30000", Slots: "210000-419999"},
		}
		err := newJob(consts.TendisTypePredixyTendisplusInstance).syncPredixyConf(confFile, servers, func() error {
			return os.WriteFile(confFile, []byte(strings.Replace(sampleStandalonePredixyConf, "1.1.1.1:30000", "3.3.3.3:30000", 1)), 0644)
		})
		if err != nil {
			t.Fatalf("unexpected err: %v", err)
		}
		if matches, _ := filepath.Glob(confFile + ".*.bak"); len(matches) != 0 {
			t.Fatalf("unexpected backup files: %v", matches)
		}
	})

	t.Run("standalone_fallback_regenerates_masters_with_slots", func(t *testing.T) {
		confFile := writeTempPredixyConf(t, sampleStandalonePredixyConf)
		servers := []*myredis.PredixyInfoServer{
			{Server: "1.1.1.1:30000", Slots: "0-209999", CurrentIsFail: 1},
			{Server: "3.3.3.3:30000", Slots: "0-209999"},
			{Server: "2.2.2.2:30000", Slots: "210000-419999"},
		}
		err := newJob(consts.TendisTypePredixyTendisplusInstance).syncPredixyConf(confFile, servers, func() error {
			return errors.New("ERR unknown command 'CONFIG'")
		})
		if err != nil {
			t.Fatalf("unexpected err: %v", err)
		}
		data, _ := os.ReadFile(confFile)
		s := string(data)
		if !strings.Contains(s, "+ 3.3.3.3:30000 0-209999") || strings.Contains(s, "1.1.1.1:30000") || !strings.Contains(s, "Distribution modula") {
			t.Fatalf("unexpected regenerated conf:\n%s", s)
		}
	})

	t.Run("standalone_missing_slots_refuses_overwrite", func(t *testing.T) {
		confFile := writeTempPredixyConf(t, sampleStandalonePredixyConf)
		servers := []*myredis.PredixyInfoServer{
			{Server: "3.3.3.3:30000", Slots: ""},
			{Server: "2.2.2.2:30000", Slots: "210000-419999"},
		}
		err := newJob(consts.TendisTypePredixyTendisplusInstance).syncPredixyConf(confFile, servers, func() error {
			return errors.New("ERR rewrite failed")
		})
		if err == nil || !strings.Contains(err.Error(), "missing Slots") {
			t.Fatalf("err=%v, want missing Slots", err)
		}
		if data, _ := os.ReadFile(confFile); string(data) != sampleStandalonePredixyConf {
			t.Fatalf("conf must stay untouched on refusal")
		}
	})

	t.Run("cluster_keeps_regex_path_without_config_rewrite", func(t *testing.T) {
		confFile := writeTempPredixyConf(t, sampleClusterPredixyConf)
		servers := []*myredis.PredixyInfoServer{
			{Server: "1.1.1.1:30000", CurrentIsFail: 1},
			{Server: "3.3.3.3:30000"},
			{Server: "2.2.2.2:30000"},
		}
		called := false
		err := newJob(consts.TendisTypePredixyRedisCluster).syncPredixyConf(confFile, servers, func() error {
			called = true
			return nil
		})
		if err != nil || called {
			t.Fatalf("err=%v called=%v, want nil/false", err, called)
		}
		data, _ := os.ReadFile(confFile)
		if !strings.Contains(string(data), "+ 3.3.3.3:30000") || strings.Contains(string(data), "1.1.1.1:30000") {
			t.Fatalf("unexpected cluster conf:\n%s", string(data))
		}
	})
}
