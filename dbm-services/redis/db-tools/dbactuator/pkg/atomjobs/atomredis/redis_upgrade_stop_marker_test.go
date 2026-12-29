package atomredis

import (
	"errors"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/redis/db-tools/dbactuator/models/myredis"
	"dbm-services/redis/db-tools/dbactuator/mylog"
	"dbm-services/redis/db-tools/dbactuator/pkg/common"
	"dbm-services/redis/db-tools/dbactuator/pkg/consts"
	"dbm-services/redis/db-tools/dbactuator/pkg/jobruntime"
)

func newStopMarkerTestJob(rootID, nodeID, uid string, port int, role string) *RedisVersionUpdate {
	return &RedisVersionUpdate{
		runtime: &jobruntime.JobGenericRuntime{
			UID:    uid,
			RootID: rootID,
			NodeID: nodeID,
			Logger: logger.New(io.Discard, false, logger.InfoLevel),
		},
		params: RedisVersionUpdateParams{
			MediaPkg: common.MediaPkg{
				Pkg: "tendisplus-2.8.6-rocksdb-v8.5.3.tar.gz",
			},
			IP:          "1.1.1.1",
			Ports:       []int{port},
			Role:        role,
			ClusterType: consts.TendisTypePredixyTendisplusCluster,
		},
		replSnapshots: map[int]replSnapshot{
			port: {
				Addr:       "1.1.1.1:" + strconv.Itoa(port),
				Role:       consts.RedisSlaveRole,
				MasterHost: "2.2.2.2",
				MasterPort: strconv.Itoa(port),
				NodeID:     "07c37dfeb235213a872192d90877d0cd55635b91",
			},
		},
	}
}

func setupStopMarkerInstDir(t *testing.T, port int) string {
	t.Helper()
	dataDir := t.TempDir()
	t.Setenv("REDIS_DATA_DIR", dataDir)
	return setupStopMarkerPortInDir(t, dataDir, port, "port "+strconv.Itoa(port)+"\n")
}

func setupStopMarkerPortInDir(t *testing.T, dataDir string, port int, confContent string) string {
	t.Helper()
	instDir := filepath.Join(dataDir, "redis", strconv.Itoa(port))
	if err := os.MkdirAll(instDir, 0755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(instDir, "redis.conf"), []byte(confContent), 0644); err != nil {
		t.Fatal(err)
	}
	return instDir
}

func TestUpgradeStopMarker(t *testing.T) {
	t.Run("write, load matching marker with repl snapshot, and remove", func(t *testing.T) {
		instDir := setupStopMarkerInstDir(t, 30000)
		job := newStopMarkerTestJob("root-1", "node-1", "uid-1", 30000, consts.MetaRoleRedisSlave)

		if err := job.writeStopMarker(30000); err != nil {
			t.Fatalf("writeStopMarker failed: %v", err)
		}
		markerPath := filepath.Join(instDir, upgradeStopMarkerFileName)
		if _, err := os.Stat(markerPath); err != nil {
			t.Fatalf("expected marker file at %s, err: %v", markerPath, err)
		}

		// Ensure no leftover temp files remain in instDir
		entries, err := os.ReadDir(instDir)
		if err != nil {
			t.Fatal(err)
		}
		for _, e := range entries {
			if filepath.Ext(e.Name()) == ".tmp" {
				t.Fatalf("unexpected leftover temp file: %s", e.Name())
			}
		}

		loaded, ok, err := job.loadMatchingStopMarker(30000)
		if err != nil || !ok || loaded == nil {
			t.Fatalf("expected matching marker, got loaded=%v ok=%v err=%v", loaded, ok, err)
		}
		if loaded.RootID != "root-1" || loaded.NodeID != "node-1" || loaded.UID != "uid-1" || loaded.Port != 30000 {
			t.Fatalf("unexpected marker identity: %+v", loaded)
		}
		if loaded.TargetPkg != "tendisplus-2.8.6-rocksdb-v8.5.3" {
			t.Fatalf("unexpected target_pkg: %q", loaded.TargetPkg)
		}
		if loaded.ReplSnapshot != job.replSnapshots[30000] {
			t.Fatalf("repl snapshot mismatch: got %+v, want %+v", loaded.ReplSnapshot, job.replSnapshots[30000])
		}

		job.removeStopMarker(30000)
		if _, err := os.Stat(markerPath); !os.IsNotExist(err) {
			t.Fatalf("expected marker removed, stat err: %v", err)
		}
		// Calling remove again when absent must be a safe no-op
		job.removeStopMarker(30000)
	})

	t.Run("mismatch on root_id or node_id is rejected", func(t *testing.T) {
		setupStopMarkerInstDir(t, 30000)
		writer := newStopMarkerTestJob("root-A", "node-A", "uid-1", 30000, consts.MetaRoleRedisSlave)
		if err := writer.writeStopMarker(30000); err != nil {
			t.Fatalf("writeStopMarker failed: %v", err)
		}

		diffRoot := newStopMarkerTestJob("root-B", "node-A", "uid-2", 30000, consts.MetaRoleRedisSlave)
		if marker, ok, err := diffRoot.loadMatchingStopMarker(30000); err != nil || ok || marker != nil {
			t.Fatalf("expected mismatch on root_id, got marker=%v ok=%v err=%v", marker, ok, err)
		}

		diffNode := newStopMarkerTestJob("root-A", "node-B", "uid-1", 30000, consts.MetaRoleRedisSlave)
		if marker, ok, err := diffNode.loadMatchingStopMarker(30000); err != nil || ok || marker != nil {
			t.Fatalf("expected mismatch on node_id, got marker=%v ok=%v err=%v", marker, ok, err)
		}
	})

	t.Run("empty runtime root_id or node_id never writes or matches", func(t *testing.T) {
		instDir := setupStopMarkerInstDir(t, 30000)
		emptyRoot := newStopMarkerTestJob("", "node-1", "uid-1", 30000, consts.MetaRoleRedisSlave)
		if err := emptyRoot.writeStopMarker(30000); err != nil {
			t.Fatalf("expected empty root_id write to skip without error, got: %v", err)
		}
		markerPath := filepath.Join(instDir, upgradeStopMarkerFileName)
		if _, err := os.Stat(markerPath); !os.IsNotExist(err) {
			t.Fatalf("expected no marker file when root_id is empty")
		}

		// Even if a marker with empty root_id were manually planted on disk, empty runtime IDs must never match
		raw := `{"root_id":"","node_id":"node-1","port":30000}`
		if err := os.WriteFile(markerPath, []byte(raw), 0644); err != nil {
			t.Fatal(err)
		}
		if marker, ok, err := emptyRoot.loadMatchingStopMarker(30000); err != nil || ok || marker != nil {
			t.Fatalf("expected empty root_id never to match, got marker=%v ok=%v err=%v", marker, ok, err)
		}

		emptyNode := newStopMarkerTestJob("root-1", "", "uid-1", 30000, consts.MetaRoleRedisSlave)
		if marker, ok, err := emptyNode.loadMatchingStopMarker(30000); err != nil || ok || marker != nil {
			t.Fatalf("expected empty node_id never to match, got marker=%v ok=%v err=%v", marker, ok, err)
		}
	})

	t.Run("corrupt marker JSON returns error instead of matching", func(t *testing.T) {
		instDir := setupStopMarkerInstDir(t, 30000)
		if err := os.WriteFile(filepath.Join(instDir, upgradeStopMarkerFileName), []byte("{corrupt"), 0644); err != nil {
			t.Fatal(err)
		}
		job := newStopMarkerTestJob("root-1", "node-1", "uid-1", 30000, consts.MetaRoleRedisSlave)
		marker, ok, err := job.loadMatchingStopMarker(30000)
		if err == nil || ok || marker != nil {
			t.Fatalf("expected error on corrupt marker JSON, got marker=%v ok=%v err=%v", marker, ok, err)
		}
	})

	t.Run("missing marker returns not-matched without error", func(t *testing.T) {
		setupStopMarkerInstDir(t, 30000)
		job := newStopMarkerTestJob("root-1", "node-1", "uid-1", 30000, consts.MetaRoleRedisSlave)
		marker, ok, err := job.loadMatchingStopMarker(30000)
		if err != nil || ok || marker != nil {
			t.Fatalf("expected (nil, false, nil) for missing marker, got (%v, %v, %v)", marker, ok, err)
		}
	})
}

func TestRedisVersionUpdateStopRetry(t *testing.T) {
	testLogger := logger.New(io.Discard, false, logger.InfoLevel)
	mylog.SetDefaultLogger(testLogger)

	restoreHooks := func(t *testing.T) {
		t.Helper()
		origPortFn := checkPortInUseFn
		origProcFn := checkRedisProcAliveFn
		origConnFn := connectLocalRedisFn
		t.Cleanup(func() {
			checkPortInUseFn = origPortFn
			checkRedisProcAliveFn = origProcFn
			connectLocalRedisFn = origConnFn
		})
	}

	t.Run("retry resumes stopped slave with matching marker and cleans marker on settle", func(t *testing.T) {
		restoreHooks(t)
		instDir := setupStopMarkerInstDir(t, 30000)

		// First attempt writes stop marker before stopping
		firstAttempt := newStopMarkerTestJob("root-retry-1", "node-retry-1", "uid-1", 30000, consts.MetaRoleRedisSlave)
		if err := firstAttempt.writeStopMarker(30000); err != nil {
			t.Fatalf("writeStopMarker failed: %v", err)
		}

		// Retry attempt with same root_id/node_id: port closed & process exited
		connectCalls := 0
		checkPortInUseFn = func(string, int) (bool, error) { return false, nil }
		checkRedisProcAliveFn = func(string, int) (bool, error) { return false, nil }
		connectLocalRedisFn = func(string, int, time.Duration) (*myredis.RedisClient, error) {
			connectCalls++
			return nil, errors.New("connect should not be called for resumed stopped port")
		}

		retryJob := newStopMarkerTestJob("root-retry-1", "node-retry-1", "uid-1", 30000, consts.MetaRoleRedisSlave)
		retryJob.replSnapshots = map[int]replSnapshot{}
		// Simulate symlink already switched to target package on retry
		retryJob.localPkgBaseName = retryJob.params.GePkgBaseName()

		if err := retryJob.allInstsAbleToConnect(); err != nil {
			t.Fatalf("allInstsAbleToConnect failed: %v", err)
		}
		if connectCalls != 0 {
			t.Fatalf("expected 0 connect calls, got %d", connectCalls)
		}
		if !retryJob.resumedStoppedPorts[30000] {
			t.Fatalf("expected port 30000 in resumedStoppedPorts")
		}
		if err := retryJob.captureAllReplSnapshots(); err != nil {
			t.Fatalf("captureAllReplSnapshots failed: %v", err)
		}

		// Old slave without sync_masters still has full restored snapshot for settlement
		expect := retryJob.replExpectation(30000)
		if !expect.Captured() || !expect.IsSlave() || expect.MasterAddr() != "2.2.2.2:30000" ||
			expect.NodeID != "07c37dfeb235213a872192d90877d0cd55635b91" {
			t.Fatalf("unexpected restored expectation: %+v", expect)
		}

		// Even with symlink already pointing at target pkg, resumed stopped port MUST stay in restartPorts
		restartPorts, err := retryJob.portsNeedRestart()
		if err != nil {
			t.Fatalf("portsNeedRestart failed: %v", err)
		}
		if len(restartPorts) != 1 || restartPorts[0] != 30000 {
			t.Fatalf("portsNeedRestart() = %v, want [30000]", restartPorts)
		}

		// Live role precheck skips resumed stopped port cleanly
		if err := retryJob.precheckInstanceRoles(restartPorts); err != nil {
			t.Fatalf("precheckInstanceRoles failed: %v", err)
		}

		// Settling removes the stop marker
		retryJob.markSettled(30000)
		if _, err := os.Stat(filepath.Join(instDir, upgradeStopMarkerFileName)); !os.IsNotExist(err) {
			t.Fatalf("expected marker removed after markSettled, stat err: %v", err)
		}
	})

	t.Run("old_slave restored snapshot enforces conf replication precheck without sync_masters", func(t *testing.T) {
		restoreHooks(t)
		dataDir := t.TempDir()
		t.Setenv("REDIS_DATA_DIR", dataDir)
		// Stale conf pointing to wrong master 3.3.3.3:30000
		setupStopMarkerPortInDir(t, dataDir, 30000, "port 30000\nreplicaof 3.3.3.3 30000\n")

		writer := newStopMarkerTestJob("root-oldslave", "node-oldslave", "uid-1", 30000, consts.MetaRoleRedisSlave)
		writer.params.ClusterType = consts.TendisTypeTwemproxyRedisInstance
		if err := writer.writeStopMarker(30000); err != nil {
			t.Fatalf("writeStopMarker failed: %v", err)
		}

		checkPortInUseFn = func(string, int) (bool, error) { return false, nil }
		checkRedisProcAliveFn = func(string, int) (bool, error) { return false, nil }

		retryJob := newStopMarkerTestJob("root-oldslave", "node-oldslave", "uid-1", 30000, consts.MetaRoleRedisSlave)
		retryJob.params.ClusterType = consts.TendisTypeTwemproxyRedisInstance
		retryJob.replSnapshots = map[int]replSnapshot{}

		if err := retryJob.allInstsAbleToConnect(); err != nil {
			t.Fatalf("allInstsAbleToConnect failed: %v", err)
		}
		if err := retryJob.precheckReplExpectation([]int{30000}); err == nil {
			t.Fatal("expected precheckReplExpectation to reject stale replicaof 3.3.3.3 30000 using restored snapshot")
		}

		// Fix conf to match restored master 2.2.2.2:30000 -> precheck passes
		setupStopMarkerPortInDir(t, dataDir, 30000, "port 30000\nreplicaof 2.2.2.2 30000\n")
		if err := retryJob.precheckReplExpectation([]int{30000}); err != nil {
			t.Fatalf("expected precheckReplExpectation to pass with matching replicaof, got: %v", err)
		}
	})

	t.Run("mixed multi-port host resumes stopped port and validates live port", func(t *testing.T) {
		restoreHooks(t)
		dataDir := t.TempDir()
		t.Setenv("REDIS_DATA_DIR", dataDir)
		setupStopMarkerPortInDir(t, dataDir, 30000, "port 30000\n")
		setupStopMarkerPortInDir(t, dataDir, 30001, "port 30001\n")

		// Port 30000 already stopped by first attempt -> has matching marker
		writer := newStopMarkerTestJob("root-mix", "node-mix", "uid-1", 30000, consts.MetaRoleRedisSlave)
		if err := writer.writeStopMarker(30000); err != nil {
			t.Fatalf("writeStopMarker failed: %v", err)
		}

		// Port 30001 is still running on old version 2.7.6 as healthy slave
		fake30001 := newFakeRedis(t, "secretpwd")
		replLinkStatus := "up"
		fake30001.onInfo = func(section string) string {
			switch strings.ToLower(section) {
			case "server":
				return "redis_version:2.7.6-rocksdb-v6.23.3\r\n"
			case "replication":
				return "role:slave\r\nmaster_host:2.2.2.2\r\nmaster_port:30001\r\n" +
					"master_link_status:" + replLinkStatus + "\r\nmaster_last_io_seconds_ago:1\r\n"
			default:
				return ""
			}
		}

		checkPortInUseFn = func(_ string, port int) (bool, error) {
			return port == 30001, nil
		}
		checkRedisProcAliveFn = func(_ string, port int) (bool, error) {
			return port == 30001, nil
		}
		var connectedPorts []int
		connectLocalRedisFn = func(_ string, port int, timeout time.Duration) (*myredis.RedisClient, error) {
			connectedPorts = append(connectedPorts, port)
			if port != 30001 {
				return nil, errors.New("unexpected connect for stopped port")
			}
			return myredis.NewRedisClient(fake30001.addr(), "secretpwd", 0, consts.TendisTypeRedisInstance, timeout)
		}

		retryJob := newStopMarkerTestJob("root-mix", "node-mix", "uid-1", 30000, consts.MetaRoleRedisSlave)
		retryJob.params.Ports = []int{30000, 30001}
		retryJob.replSnapshots = map[int]replSnapshot{}
		retryJob.localPkgBaseName = retryJob.params.GePkgBaseName()

		if err := retryJob.allInstsAbleToConnect(); err != nil {
			t.Fatalf("allInstsAbleToConnect failed: %v", err)
		}
		defer retryJob.allInstDisconnect()

		if len(connectedPorts) != 1 || connectedPorts[0] != 30001 {
			t.Fatalf("expected only port 30001 connected, got %v", connectedPorts)
		}
		if !retryJob.resumedStoppedPorts[30000] || retryJob.resumedStoppedPorts[30001] {
			t.Fatalf("unexpected resumedStoppedPorts: %+v", retryJob.resumedStoppedPorts)
		}
		if err := retryJob.captureAllReplSnapshots(); err != nil {
			t.Fatalf("captureAllReplSnapshots failed: %v", err)
		}
		if retryJob.replSnapshots[30000].MasterAddr() != "2.2.2.2:30000" {
			t.Fatalf("port 30000 snapshot not restored: %+v", retryJob.replSnapshots[30000])
		}
		if retryJob.replSnapshots[30001].MasterAddr() != "2.2.2.2:30001" {
			t.Fatalf("port 30001 live snapshot not captured: %+v", retryJob.replSnapshots[30001])
		}

		restartPorts, err := retryJob.portsNeedRestart()
		if err != nil {
			t.Fatalf("portsNeedRestart failed: %v", err)
		}
		if len(restartPorts) != 2 || restartPorts[0] != 30000 || restartPorts[1] != 30001 {
			t.Fatalf("portsNeedRestart() = %v, want [30000 30001]", restartPorts)
		}

		if err := retryJob.precheckInstanceRoles(restartPorts); err != nil {
			t.Fatalf("precheckInstanceRoles should pass for healthy live 30001 + resumed 30000, got: %v", err)
		}

		// Live port 30001 becoming unhealthy must still be rejected by precheckInstanceRoles
		replLinkStatus = "down"
		if err := retryJob.precheckInstanceRoles(restartPorts); err == nil {
			t.Fatal("expected precheckInstanceRoles to reject unhealthy live port 30001")
		}
	})

	t.Run("pre-existing stopped slave without marker fails fast without connect retry", func(t *testing.T) {
		restoreHooks(t)
		setupStopMarkerInstDir(t, 30000)

		connectCalls := 0
		checkPortInUseFn = func(string, int) (bool, error) { return false, nil }
		checkRedisProcAliveFn = func(string, int) (bool, error) { return false, nil }
		connectLocalRedisFn = func(string, int, time.Duration) (*myredis.RedisClient, error) {
			connectCalls++
			return nil, errors.New("should not connect")
		}

		job := newStopMarkerTestJob("root-first", "node-first", "uid-1", 30000, consts.MetaRoleRedisSlave)
		err := job.allInstsAbleToConnect()
		if err == nil || !strings.Contains(err.Error(), "no matching stop marker") {
			t.Fatalf("expected fail-fast no-matching-stop-marker error, got: %v", err)
		}
		if connectCalls != 0 {
			t.Fatalf("expected 0 connect calls, got %d", connectCalls)
		}
	})

	t.Run("stale marker from different root_id or node_id is rejected fast", func(t *testing.T) {
		restoreHooks(t)
		setupStopMarkerInstDir(t, 30000)

		writer := newStopMarkerTestJob("root-old", "node-old", "uid-1", 30000, consts.MetaRoleRedisSlave)
		if err := writer.writeStopMarker(30000); err != nil {
			t.Fatalf("writeStopMarker failed: %v", err)
		}

		connectCalls := 0
		checkPortInUseFn = func(string, int) (bool, error) { return false, nil }
		checkRedisProcAliveFn = func(string, int) (bool, error) { return false, nil }
		connectLocalRedisFn = func(string, int, time.Duration) (*myredis.RedisClient, error) {
			connectCalls++
			return nil, errors.New("should not connect")
		}

		diffRoot := newStopMarkerTestJob("root-new", "node-old", "uid-2", 30000, consts.MetaRoleRedisSlave)
		if err := diffRoot.allInstsAbleToConnect(); err == nil || !strings.Contains(err.Error(), "no matching stop marker") {
			t.Fatalf("expected rejection for different root_id, got: %v", err)
		}

		diffNode := newStopMarkerTestJob("root-old", "node-new", "uid-1", 30000, consts.MetaRoleRedisSlave)
		if err := diffNode.allInstsAbleToConnect(); err == nil || !strings.Contains(err.Error(), "no matching stop marker") {
			t.Fatalf("expected rejection for different node_id, got: %v", err)
		}
		if connectCalls != 0 {
			t.Fatalf("expected 0 connect calls, got %d", connectCalls)
		}
	})

	t.Run("stopped master outside RedisInstance path is rejected even with matching marker", func(t *testing.T) {
		restoreHooks(t)
		setupStopMarkerInstDir(t, 30000)

		writer := newStopMarkerTestJob("root-m", "node-m", "uid-1", 30000, consts.MetaRoleRedisMaster)
		if err := writer.writeStopMarker(30000); err != nil {
			t.Fatalf("writeStopMarker failed: %v", err)
		}

		connectCalls := 0
		checkPortInUseFn = func(string, int) (bool, error) { return false, nil }
		checkRedisProcAliveFn = func(string, int) (bool, error) { return false, nil }
		connectLocalRedisFn = func(string, int, time.Duration) (*myredis.RedisClient, error) {
			connectCalls++
			return nil, errors.New("should not connect")
		}

		job := newStopMarkerTestJob("root-m", "node-m", "uid-1", 30000, consts.MetaRoleRedisMaster)
		err := job.allInstsAbleToConnect()
		if err == nil || !strings.Contains(err.Error(), "does not allow resuming") {
			t.Fatalf("expected rejection for stopped redis_master, got: %v", err)
		}
		if connectCalls != 0 {
			t.Fatalf("expected 0 connect calls, got %d", connectCalls)
		}
	})

	t.Run("closed port with live process still running fails fast even with matching marker", func(t *testing.T) {
		restoreHooks(t)
		setupStopMarkerInstDir(t, 30000)

		writer := newStopMarkerTestJob("root-alive", "node-alive", "uid-1", 30000, consts.MetaRoleRedisSlave)
		if err := writer.writeStopMarker(30000); err != nil {
			t.Fatalf("writeStopMarker failed: %v", err)
		}

		connectCalls := 0
		checkPortInUseFn = func(string, int) (bool, error) { return false, nil }
		checkRedisProcAliveFn = func(string, int) (bool, error) { return true, nil }
		connectLocalRedisFn = func(string, int, time.Duration) (*myredis.RedisClient, error) {
			connectCalls++
			return nil, errors.New("should not connect")
		}

		job := newStopMarkerTestJob("root-alive", "node-alive", "uid-1", 30000, consts.MetaRoleRedisSlave)
		err := job.allInstsAbleToConnect()
		if err == nil || !strings.Contains(err.Error(), "process is still running") {
			t.Fatalf("expected process-still-running error, got: %v", err)
		}
		if connectCalls != 0 {
			t.Fatalf("expected 0 connect calls, got %d", connectCalls)
		}
	})

	t.Run("process probe error propagates conservatively", func(t *testing.T) {
		restoreHooks(t)
		setupStopMarkerInstDir(t, 30000)
		probeErr := errors.New("procfs unavailable")

		checkPortInUseFn = func(string, int) (bool, error) { return false, nil }
		checkRedisProcAliveFn = func(string, int) (bool, error) { return false, probeErr }

		job := newStopMarkerTestJob("root-err", "node-err", "uid-1", 30000, consts.MetaRoleRedisSlave)
		err := job.allInstsAbleToConnect()
		if !errors.Is(err, probeErr) {
			t.Fatalf("expected probeErr, got: %v", err)
		}
	})
}
