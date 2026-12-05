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
WorkerThreads 4
ClusterServerPool {
    Password "redispass"
    Servers {
        + 1.1.1.1:30000
        + 2.2.2.2:30000
    }
}
`

const sampleStandalonePredixyConf = `Bind 1.1.1.1:50000
WorkerThreads 4
StandaloneServerPool {
    Password "redispass"
    Databases 2
    Hash fnv1a_64
    HashTag "{}"
    Distribution modula
    RefreshMethod manual
    Masters {
        + 1.1.1.1:30000 0-209999
        + 2.2.2.2:30000 210000-419999
    }
}
`

func writeTempPredixyConf(t *testing.T, content string) string {
	t.Helper()
	dir := t.TempDir()
	path := filepath.Join(dir, "predixy.conf")
	if err := os.WriteFile(path, []byte(content), 0644); err != nil {
		t.Fatalf("write temp predixy.conf failed: %v", err)
	}
	return path
}

func TestPredixyConfServerDiff(t *testing.T) {
	t.Run("standalone Masters block consistent", func(t *testing.T) {
		confFile := writeTempPredixyConf(t, sampleStandalonePredixyConf)
		servers := []*myredis.PredixyInfoServer{
			{Server: "1.1.1.1:30000", Slots: "0-209999", CurrentIsFail: 0},
			{Server: "2.2.2.2:30000", Slots: "210000-419999", CurrentIsFail: 0},
		}
		missing, failedPresent, err := predixyConfServerDiff(confFile, consts.TendisTypePredixyTendisplusInstance, servers)
		if err != nil {
			t.Fatalf("unexpected err: %v", err)
		}
		if len(missing) != 0 || len(failedPresent) != 0 {
			t.Fatalf("expected consistent, got missing=%v failedPresent=%v", missing, failedPresent)
		}
	})

	t.Run("cluster Servers block consistent", func(t *testing.T) {
		confFile := writeTempPredixyConf(t, sampleClusterPredixyConf)
		servers := []*myredis.PredixyInfoServer{
			{Server: "1.1.1.1:30000", CurrentIsFail: 0},
			{Server: "2.2.2.2:30000", CurrentIsFail: 0},
		}
		missing, failedPresent, err := predixyConfServerDiff(confFile, consts.TendisTypePredixyRedisCluster, servers)
		if err != nil {
			t.Fatalf("unexpected err: %v", err)
		}
		if len(missing) != 0 || len(failedPresent) != 0 {
			t.Fatalf("expected consistent, got missing=%v failedPresent=%v", missing, failedPresent)
		}
	})

	t.Run("standalone missing Masters block returns error", func(t *testing.T) {
		confFile := writeTempPredixyConf(t, sampleClusterPredixyConf)
		servers := []*myredis.PredixyInfoServer{{Server: "1.1.1.1:30000", Slots: "0-419999"}}
		_, _, err := predixyConfServerDiff(confFile, consts.TendisTypePredixyTendisplusInstance, servers)
		if err == nil || !strings.Contains(err.Error(), "expect exactly 1 'Masters {}' block,got 0") {
			t.Fatalf("expected missing Masters block error, got: %v", err)
		}
	})

	t.Run("standalone duplicate Masters blocks returns error", func(t *testing.T) {
		dup := sampleStandalonePredixyConf + "\nMasters {\n    + 3.3.3.3:30000 0-1\n}\n"
		confFile := writeTempPredixyConf(t, dup)
		servers := []*myredis.PredixyInfoServer{{Server: "1.1.1.1:30000", Slots: "0-209999"}}
		_, _, err := predixyConfServerDiff(confFile, consts.TendisTypePredixyTendisplusInstance, servers)
		if err == nil || !strings.Contains(err.Error(), "expect exactly 1 'Masters {}' block,got 2") {
			t.Fatalf("expected duplicate Masters block error, got: %v", err)
		}
	})

	t.Run("cluster missing Servers block returns error", func(t *testing.T) {
		confFile := writeTempPredixyConf(t, sampleStandalonePredixyConf)
		servers := []*myredis.PredixyInfoServer{{Server: "1.1.1.1:30000"}}
		_, _, err := predixyConfServerDiff(confFile, consts.TendisTypePredixyTendisplusCluster, servers)
		if err == nil || !strings.Contains(err.Error(), "expect exactly 1 'Servers {}' block,got 0") {
			t.Fatalf("expected missing Servers block error, got: %v", err)
		}
	})

	t.Run("port prefix does not false-match and comment lines are ignored", func(t *testing.T) {
		conf := `StandaloneServerPool {
    Masters {
        + 1.1.1.1:30000 0-209999
        # + 2.2.2.2:30000 210000-419999
    }
}
`
		confFile := writeTempPredixyConf(t, conf)
		servers := []*myredis.PredixyInfoServer{
			{Server: "1.1.1.1:3000", Slots: "0-209999", CurrentIsFail: 0},
			{Server: "2.2.2.2:30000", Slots: "210000-419999", CurrentIsFail: 0},
		}
		missing, failedPresent, err := predixyConfServerDiff(confFile, consts.TendisTypePredixyTendisplusInstance, servers)
		if err != nil {
			t.Fatalf("unexpected err: %v", err)
		}
		if len(missing) != 2 || missing[0] != "1.1.1.1:3000" || missing[1] != "2.2.2.2:30000" {
			t.Fatalf("expected both servers missing, got missing=%v failedPresent=%v", missing, failedPresent)
		}
	})
}

func TestSyncPredixyConfStandalone(t *testing.T) {
	t.Run("consistent Masters skips rewrite and leaves file untouched", func(t *testing.T) {
		confFile := writeTempPredixyConf(t, sampleStandalonePredixyConf)
		job := &ProxyVersionUpgrade{
			runtime: newProxyTestRuntime(),
			params: ProxyVersionUpgradeParams{
				IP:          "1.1.1.1",
				Port:        50000,
				ClusterType: consts.TendisTypePredixyTendisplusInstance,
			},
		}
		servers := []*myredis.PredixyInfoServer{
			{Server: "1.1.1.1:30000", Slots: "0-209999", CurrentIsFail: 0},
			{Server: "2.2.2.2:30000", Slots: "210000-419999", CurrentIsFail: 0},
		}
		rewriteCalled := false
		err := job.syncPredixyConf(confFile, servers, func() error {
			rewriteCalled = true
			return nil
		})
		if err != nil {
			t.Fatalf("unexpected err: %v", err)
		}
		if rewriteCalled {
			t.Fatalf("rewriteFn must not be called when conf is already consistent")
		}
	})

	t.Run("stale Masters synced via CONFIG REWRITE without regex backup", func(t *testing.T) {
		confFile := writeTempPredixyConf(t, sampleStandalonePredixyConf)
		job := &ProxyVersionUpgrade{
			runtime: newProxyTestRuntime(),
			params: ProxyVersionUpgradeParams{
				IP:          "1.1.1.1",
				Port:        50000,
				ClusterType: consts.TendisTypePredixyTendisplusInstance,
			},
		}
		servers := []*myredis.PredixyInfoServer{
			{Server: "3.3.3.3:30000", Slots: "0-209999", CurrentIsFail: 0},
			{Server: "2.2.2.2:30000", Slots: "210000-419999", CurrentIsFail: 0},
		}
		err := job.syncPredixyConf(confFile, servers, func() error {
			updated := strings.Replace(sampleStandalonePredixyConf, "1.1.1.1:30000", "3.3.3.3:30000", 1)
			return os.WriteFile(confFile, []byte(updated), 0644)
		})
		if err != nil {
			t.Fatalf("unexpected err: %v", err)
		}
		matches, _ := filepath.Glob(confFile + ".*.bak")
		if len(matches) != 0 {
			t.Fatalf("expected no regex backup when CONFIG REWRITE succeeded, got %v", matches)
		}
		data, _ := os.ReadFile(confFile)
		if !strings.Contains(string(data), "+ 3.3.3.3:30000 0-209999") {
			t.Fatalf("expected rewritten server in conf, got:\n%s", string(data))
		}
	})

	t.Run("fallback regenerates Masters with slots and drops failed server", func(t *testing.T) {
		confFile := writeTempPredixyConf(t, sampleStandalonePredixyConf)
		job := &ProxyVersionUpgrade{
			runtime: newProxyTestRuntime(),
			params: ProxyVersionUpgradeParams{
				IP:          "1.1.1.1",
				Port:        50000,
				ClusterType: consts.TendisTypePredixyTendisplusInstance,
			},
		}
		servers := []*myredis.PredixyInfoServer{
			{Server: "1.1.1.1:30000", Slots: "0-209999", CurrentIsFail: 1},
			{Server: "3.3.3.3:30000", Slots: "0-209999", CurrentIsFail: 0},
			{Server: "2.2.2.2:30000", Slots: "210000-419999", CurrentIsFail: 0},
		}
		err := job.syncPredixyConf(confFile, servers, func() error {
			return errors.New("ERR unknown command 'CONFIG'")
		})
		if err != nil {
			t.Fatalf("unexpected err: %v", err)
		}
		matches, _ := filepath.Glob(confFile + ".*.bak")
		if len(matches) != 1 {
			t.Fatalf("expected 1 backup file, got %v", matches)
		}
		dataBytes, _ := os.ReadFile(confFile)
		data := string(dataBytes)
		if !strings.Contains(data, "Masters {") ||
			!strings.Contains(data, "+ 3.3.3.3:30000 0-209999") ||
			!strings.Contains(data, "+ 2.2.2.2:30000 210000-419999") {
			t.Fatalf("regenerated Masters block missing expected entries:\n%s", data)
		}
		if strings.Contains(data, "1.1.1.1:30000") {
			t.Fatalf("failed server must be removed from Masters block:\n%s", data)
		}
		if !strings.Contains(data, "Distribution modula") {
			t.Fatalf("surrounding StandaloneServerPool directives must be preserved:\n%s", data)
		}
	})

	t.Run("missing Slots refuses overwrite and preserves original conf", func(t *testing.T) {
		confFile := writeTempPredixyConf(t, sampleStandalonePredixyConf)
		job := &ProxyVersionUpgrade{
			runtime: newProxyTestRuntime(),
			params: ProxyVersionUpgradeParams{
				IP:          "1.1.1.1",
				Port:        50000,
				ClusterType: consts.TendisTypePredixyTendisplusInstance,
			},
		}
		servers := []*myredis.PredixyInfoServer{
			{Server: "3.3.3.3:30000", Slots: "", CurrentIsFail: 0},
			{Server: "2.2.2.2:30000", Slots: "210000-419999", CurrentIsFail: 0},
		}
		err := job.syncPredixyConf(confFile, servers, func() error {
			return errors.New("ERR config rewrite failed")
		})
		if err == nil || !strings.Contains(err.Error(), "missing Slots") {
			t.Fatalf("expected missing Slots refusal error, got: %v", err)
		}
		matches, _ := filepath.Glob(confFile + ".*.bak")
		if len(matches) != 0 {
			t.Fatalf("must not create backup or overwrite when Slots missing, got %v", matches)
		}
		dataBytes, _ := os.ReadFile(confFile)
		if string(dataBytes) != sampleStandalonePredixyConf {
			t.Fatalf("predixy.conf must remain unmodified when rewrite is refused")
		}
	})
}

func TestSyncPredixyConfCluster(t *testing.T) {
	confFile := writeTempPredixyConf(t, sampleClusterPredixyConf)
	job := &ProxyVersionUpgrade{
		runtime: newProxyTestRuntime(),
		params: ProxyVersionUpgradeParams{
			IP:          "1.1.1.1",
			Port:        50000,
			ClusterType: consts.TendisTypePredixyRedisCluster,
		},
	}
	servers := []*myredis.PredixyInfoServer{
		{Server: "1.1.1.1:30000", CurrentIsFail: 1},
		{Server: "3.3.3.3:30000", CurrentIsFail: 0},
		{Server: "2.2.2.2:30000", CurrentIsFail: 0},
	}
	rewriteCalled := false
	err := job.syncPredixyConf(confFile, servers, func() error {
		rewriteCalled = true
		return nil
	})
	if err != nil {
		t.Fatalf("unexpected err: %v", err)
	}
	if rewriteCalled {
		t.Fatalf("cluster mode should keep existing regex regeneration path without calling rewriteFn")
	}
	dataBytes, _ := os.ReadFile(confFile)
	data := string(dataBytes)
	if !strings.Contains(data, "Servers {") ||
		!strings.Contains(data, "+ 3.3.3.3:30000") ||
		!strings.Contains(data, "+ 2.2.2.2:30000") ||
		strings.Contains(data, "1.1.1.1:30000") {
		t.Fatalf("unexpected regenerated cluster Servers block:\n%s", data)
	}
}
