package atomredis

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/redis/db-tools/dbactuator/models/myredis"
	"dbm-services/redis/db-tools/dbactuator/mylog"
	"dbm-services/redis/db-tools/dbactuator/pkg/consts"
	"dbm-services/redis/db-tools/dbactuator/pkg/jobruntime"
	"dbm-services/redis/db-tools/dbactuator/pkg/redisconf"
)

func TestRedisVersionUpdateInitClusterTypeWhitelist(t *testing.T) {
	supported := []string{
		consts.TendisTypeTwemproxyRedisInstance,
		consts.TendisTypeRedisInstance,
		consts.TendisTypeTwemproxyTendisSSDInstance,
		consts.TendisTypePredixyRedisCluster,
		consts.TendisTypeRedisCluster,
		consts.TendisTypePredixyTendisplusCluster,
		consts.TendisTypePredixyTendisplusInstance,
	}
	for _, ct := range supported {
		t.Run("supported_"+ct, func(t *testing.T) {
			raw, err := json.Marshal(map[string]any{
				"pkg":          "redis-6.2.14.tar.gz",
				"pkg_md5":      "00000000000000000000000000000000",
				"ip":           "1.1.1.1",
				"ports":        []int{30000},
				"role":         consts.MetaRoleRedisSlave,
				"cluster_type": ct,
			})
			if err != nil {
				t.Fatal(err)
			}
			job := NewRedisVersionUpdate().(*RedisVersionUpdate)
			rt := &jobruntime.JobGenericRuntime{
				Logger:         logger.New(io.Discard, false, logger.InfoLevel),
				PayloadDecoded: string(raw),
			}
			if err := job.Init(rt); err != nil {
				t.Fatalf("expected %s to be supported, got err:%v", ct, err)
			}
		})
	}
	unsupported := []string{
		consts.TendisTypeTwemproxyTendisplusInstance,
		consts.TendisTypeTendisplusInsance,
		consts.TendisTypeTendisSSDInsance,
		consts.TendisTypeTendisplusCluster,
		"UnknownType",
	}
	for _, ct := range unsupported {
		t.Run("unsupported_"+ct, func(t *testing.T) {
			raw, err := json.Marshal(map[string]any{
				"pkg":          "redis-6.2.14.tar.gz",
				"pkg_md5":      "00000000000000000000000000000000",
				"ip":           "1.1.1.1",
				"ports":        []int{30000},
				"role":         consts.MetaRoleRedisSlave,
				"cluster_type": ct,
			})
			if err != nil {
				t.Fatal(err)
			}
			job := NewRedisVersionUpdate().(*RedisVersionUpdate)
			rt := &jobruntime.JobGenericRuntime{
				Logger:         logger.New(io.Discard, false, logger.InfoLevel),
				PayloadDecoded: string(raw),
			}
			err = job.Init(rt)
			if err == nil || !strings.Contains(err.Error(), "unknown cluster_type") {
				t.Fatalf("expected unknown cluster_type error for %s, got %v", ct, err)
			}
		})
	}

	t.Run("empty_cluster_type_rejected", func(t *testing.T) {
		raw, err := json.Marshal(map[string]any{
			"pkg":     "redis-6.2.14.tar.gz",
			"pkg_md5": "00000000000000000000000000000000",
			"ip":      "1.1.1.1",
			"ports":   []int{30000},
			"role":    consts.MetaRoleRedisSlave,
		})
		if err != nil {
			t.Fatal(err)
		}
		job := NewRedisVersionUpdate().(*RedisVersionUpdate)
		rt := &jobruntime.JobGenericRuntime{
			Logger:         logger.New(io.Discard, false, logger.InfoLevel),
			PayloadDecoded: string(raw),
		}
		if err = job.Init(rt); err == nil {
			t.Fatalf("expected error for empty cluster_type, got nil")
		}
	})
}

func TestExplicitClusterTypeSkipsCacheOnlyProbes(t *testing.T) {
	testLogger := logger.New(io.Discard, false, logger.InfoLevel)
	mylog.SetDefaultLogger(testLogger)

	t.Run("waitForLoadingFinish_skips_non_cache_without_info_rpc", func(t *testing.T) {
		fake := newFakeRedis(t, "pwd")
		cli, err := myredis.NewRedisClient(fake.addr(), "pwd", 0, consts.TendisTypeTwemproxyTendisSSDInstance, 2*time.Second)
		if err != nil {
			t.Fatalf("connect fake redis: %v", err)
		}
		t.Cleanup(func() { cli.Close() })

		job := buildRegenJob("1.1.1.1", []int{30000})
		job.params.ClusterType = consts.TendisTypeTwemproxyTendisSSDInstance
		if err := job.waitForLoadingFinish(cli, time.Second); err != nil {
			t.Fatalf("waitForLoadingFinish() unexpected err: %v", err)
		}
		if fake.got("INFO") {
			t.Fatalf("non-cache waitForLoadingFinish must not call INFO, got cmds: %v", fake.commands)
		}
	})

	t.Run("backupCacheMasterBeforeStop_skips_non_cache_without_info_rpc", func(t *testing.T) {
		fake := newFakeRedis(t, "pwd")
		cli, err := myredis.NewRedisClient(fake.addr(), "pwd", 0, consts.TendisTypePredixyTendisplusInstance, 2*time.Second)
		if err != nil {
			t.Fatalf("connect fake redis: %v", err)
		}
		t.Cleanup(func() { cli.Close() })

		err = backupCacheMasterBeforeStop(consts.MetaRoleRedisMaster, consts.TendisTypePredixyTendisplusInstance, fake.addr(), cli, testLogger)
		if err != nil {
			t.Fatalf("backupCacheMasterBeforeStop() unexpected err: %v", err)
		}
		if fake.got("INFO") || fake.got("BGSAVE") {
			t.Fatalf("non-cache backupCacheMasterBeforeStop must not probe INFO or BGSAVE, got cmds: %v", fake.commands)
		}
	})
}

// TestLocalInstCountIgnoresShutdownDirs blockcache 的分母只数活着的实例目录.
//
// 分母是本机实例数, 取值 = 总内存 * 0.43 / 实例数: 少数了每实例就算大, 整机可能 OOM;
// 多数了只是偏保守. 所以宁可多数, 但已经下线的实例不能算进来 —— shutdown 会把 <port>
// 改名成 shutdown_<port>_<时间戳>, "目录名必须是纯数字" 这条筛选正好把它们挡在外面.
func TestLocalInstCountIgnoresShutdownDirs(t *testing.T) {
	dataDir := t.TempDir()
	t.Setenv("REDIS_DATA_DIR", dataDir)
	redisDir := filepath.Join(dataDir, "redis")
	for _, name := range []string{
		"30000", "30001", "30002",
		"shutdown_30003_20240101120000", // RedisShutdown.BackupDir 留下的
		"shutdown_30004",                // 人工挪走的
		"dbmon",                         // 同级的其它目录
	} {
		if err := os.MkdirAll(filepath.Join(redisDir, name), 0755); err != nil {
			t.Fatal(err)
		}
	}
	// 名字是数字的普通文件也不算实例
	if err := os.WriteFile(filepath.Join(redisDir, "30005"), nil, 0644); err != nil {
		t.Fatal(err)
	}

	if got := countLocalRedisInstDirs(); got != 3 {
		t.Errorf("countLocalRedisInstDirs = %d, want 3 live instance dirs", got)
	}
	// 只升级其中一个端口时, 分母仍是本机实例数, 而不是 len(ports)
	if got := buildRegenJob("1.1.1.1", []int{30000}).localInstCount(); got != 3 {
		t.Errorf("localInstCount = %d, want 3 instead of len(ports)", got)
	}

	// 目录形态不常规、一个都数不出来时回落到端口数: 否则 instCount=0 会让 blockcache 按 1 个实例算
	t.Setenv("REDIS_DATA_DIR", t.TempDir())
	if got := buildRegenJob("1.1.1.1", []int{30000, 30001}).localInstCount(); got != 2 {
		t.Errorf("localInstCount = %d, want the port count as fallback", got)
	}
}

// TestSettleUnsettledPortsSkipsAlreadySettled 兜底循环只处理没进过重启循环的端口.
//
// 之前它对所有端口都跑一遍, 刚重启完的端口在 regenConfAndStartRedis 里已经钉过复制、
// 恢复过 failover 资格, 于是 "is slave of ... after restart" 和 "cluster-*-no-failover=no"
// 每个端口都在日志里出现两次.
func TestSettleUnsettledPortsSkipsAlreadySettled(t *testing.T) {
	// 没有真实实例: 一旦真去收尾, connectLocalRedis 会因为读不到该端口的配置文件而报错,
	// 错误里带着端口号, 正好用来判断它动了哪些端口
	t.Setenv("REDIS_DATA_DIR", t.TempDir())
	job := buildRegenJob("1.1.1.1", []int{30000, 30001})

	job.markSettled(30000)
	job.markSettled(30001)
	if err := job.settleUnsettledPorts(); err != nil {
		t.Errorf("every port already settled,expected no work,err:%v", err)
	}

	job.settledPorts = map[int]bool{30000: true}
	err := job.settleUnsettledPorts()
	if err == nil {
		t.Fatal("the unsettled port should still be settled")
	}
	if strings.Contains(err.Error(), "30000") {
		t.Errorf("already settled port was touched again,err:%v", err)
	}
	if !strings.Contains(err.Error(), "30001") {
		t.Errorf("err = %v, want it to be about port 30001", err)
	}
}

func TestPrecheckSyncMasters(t *testing.T) {
	deliveredConf := map[string]redisconf.RenderItem{
		"30000": {ConfConfigs: map[string]string{"port": "{{port}}"}},
	}
	cases := []struct {
		name        string
		clusterType string
		syncMasters map[string]string
		confConfigs map[string]redisconf.RenderItem
		flush       bool
		wantErr     string
	}{
		{
			name:        "conf delivered",
			clusterType: consts.TendisTypeTwemproxyRedisInstance,
			syncMasters: map[string]string{"30000": "1.1.1.2:30000"},
			confConfigs: deliveredConf,
		},
		{
			// 非 cluster 架构靠重建配置里的 replicaof 建立主从关系: 没下发配置就没有落地手段,
			// 实例会作为一个孤立的 master 起来, 而上游已经不再有建同步的步骤了
			name:        "no conf delivered",
			clusterType: consts.TendisTypeTwemproxyRedisInstance,
			syncMasters: map[string]string{"30000": "1.1.1.2:30000"},
			wantErr:     "no conf delivered",
		},
		{
			// cluster 架构的主从关系在 nodes.conf 里, sync_masters 只当拉起后的校验期望
			name:        "cluster type needs no conf",
			clusterType: consts.TendisTypePredixyRedisCluster,
			syncMasters: map[string]string{"30000": "1.1.1.2:30000"},
		},
		{
			name:        "malformed addr",
			clusterType: consts.TendisTypeTwemproxyRedisInstance,
			syncMasters: map[string]string{"30000": "1.1.1.2"},
			confConfigs: deliveredConf,
			wantErr:     "not a valid addr",
		},
		{
			// 实例带着 replicaof 起来后是只读从库, flushall 既清不掉也没有要清的东西
			name:        "flush after upgrade conflicts",
			clusterType: consts.TendisTypeTwemproxyRedisInstance,
			syncMasters: map[string]string{"30000": "1.1.1.2:30000"},
			confConfigs: deliveredConf,
			flush:       true,
			wantErr:     "mutually exclusive",
		},
		{
			name:        "no sync masters",
			clusterType: consts.TendisTypeTwemproxyRedisInstance,
			flush:       true,
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			job := buildRegenJob("1.1.1.1", []int{30000})
			job.params.ClusterType = tc.clusterType
			job.params.SyncMasters = tc.syncMasters
			job.params.PortConfConfigs = tc.confConfigs
			job.params.FlushAfterUpgrade = tc.flush

			err := job.precheckSyncMasters()
			if tc.wantErr == "" {
				if err != nil {
					t.Fatalf("unexpected err:%v", err)
				}
				return
			}
			if err == nil {
				t.Fatalf("expected error containing %q, got nil", tc.wantErr)
			}
			if !strings.Contains(err.Error(), tc.wantErr) {
				t.Errorf("err = %v, want it to contain %q", err, tc.wantErr)
			}
		})
	}
}

func TestSyncWaitTimeout(t *testing.T) {
	if got := syncWaitTimeoutOrDefault(0); got != defaultSyncWaitTimeout {
		t.Errorf("syncWaitTimeoutOrDefault(0) = %v, want the default %v", got, defaultSyncWaitTimeout)
	}
	// 空载起进程后要等主库把数据整份传回来, 大实例远超默认的 30 分钟
	if got := syncWaitTimeoutOrDefault(6 * 3600); got != 6*time.Hour {
		t.Errorf("syncWaitTimeoutOrDefault(6h) = %v, want 6h", got)
	}
}

func TestWrapSyncWaitErr(t *testing.T) {
	syncErr := fmt.Errorf("cost 10 seconds, addr=1.1.1.1:30000 master(1.1.1.2:30000) master_link_status:down is not up")
	got := wrapSyncWaitErr(syncErr)
	if got == nil {
		t.Fatal("wrapSyncWaitErr returned nil")
	}
	if !strings.Contains(got.Error(), "不要直接跳过") {
		t.Errorf("wrapped err = %v, want it to contain 不要直接跳过", got)
	}
	if !strings.Contains(got.Error(), "重试本节点") {
		t.Errorf("wrapped err = %v, want it to contain 重试本节点", got)
	}
	if wrapSyncWaitErr(got) != got {
		t.Error("wrapSyncWaitErr should be idempotent once the skip hint is present")
	}

	other := fmt.Errorf("redis instance(1.1.1.1:30000) is not master")
	if wrapSyncWaitErr(other) != other {
		t.Errorf("non-sync errors should pass through unchanged, got %v", wrapSyncWaitErr(other))
	}
	if wrapSyncWaitErr(nil) != nil {
		t.Error("nil should stay nil")
	}
}

// TestVersionUpdateRegenGcsLayout 复现 4 升 6 的线上问题: 密码和主从关系只写在 include 进来的
// instance.conf 里. 以前重建只看 redis.conf, 写出 requirepass "" 且新从库没有 masterauth.
func TestVersionUpdateRegenGcsLayout(t *testing.T) {
	cases := []struct {
		name     string
		instConf string
		setup    func(job *RedisVersionUpdate)
		wantRepl string
	}{
		{
			// old_slave: 停机前是从库, 期望来自快照
			name:     "old slave keeps following its master",
			instConf: "requirepass xxxxpasswd\nslaveof 1.1.1.2 30000\nmasterauth xxxxpasswd\n",
			setup: func(job *RedisVersionUpdate) {
				job.params.Role = consts.MetaRoleRedisSlave
				job.replSnapshots[30000] = replSnapshot{
					Addr: "1.1.1.1:30000", Role: consts.RedisSlaveRole, MasterHost: "1.1.1.2", MasterPort: "30000",
				}
			},
			wantRepl: "1.1.1.2 30000",
		},
		{
			// old_master: 已被 switch 关掉没有快照, sync_masters 指定跟随新主.
			// 当主库时磁盘上本来就没有 masterauth, 要用 instance.conf 里的密码补上
			name:     "old master follows the new master",
			instConf: "requirepass xxxxpasswd\n",
			setup: func(job *RedisVersionUpdate) {
				job.params.Role = consts.MetaRoleRedisMaster
				job.params.ClusterType = consts.TendisTypeRedisInstance
				job.params.SyncMasters = map[string]string{"30000": "1.1.1.3:30000"}
			},
			wantRepl: "1.1.1.3 30000",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			confFile, instConf, _ := setupGcsLayout(t, 30000)
			writeTestFile(t, instConf, tc.instConf)

			job := buildRegenJob("1.1.1.1", []int{30000})
			job.params.PortConfConfigs = map[string]redisconf.RenderItem{
				"30000": targetConfItem(filepath.Dir(confFile)),
			}
			tc.setup(job)
			if err := job.precheckSyncMasters(); err != nil {
				t.Fatalf("precheckSyncMasters err:%v", err)
			}
			if err := job.precheckReplExpectation([]int{30000}); err != nil {
				t.Fatalf("precheckReplExpectation err:%v", err)
			}
			if err := job.precheckConfRegen([]int{30000}); err != nil {
				t.Fatalf("precheckConfRegen err:%v", err)
			}
			if err := job.applyOfflineChanges(30000); err != nil {
				t.Fatalf("regenConfFile err:%v", err)
			}

			got := readTestFile(t, confFile)
			directives := redisconf.ParseDirectives(got)
			if pass := redisconf.Unquote(directives.LastValue("requirepass")); pass != "xxxxpasswd" {
				t.Errorf("requirepass = %q, want the password from instance.conf:\n%s", pass, got)
			}
			if auth := redisconf.Unquote(directives.LastValue("masterauth")); auth != "xxxxpasswd" {
				t.Errorf("masterauth = %q, want the password from instance.conf:\n%s", auth, got)
			}
			if _, repl := redisconf.EffectiveReplicationOf(got); repl != tc.wantRepl {
				t.Errorf("replication = %q, want %q:\n%s", repl, tc.wantRepl, got)
			}
			if strings.Contains(got, `requirepass ""`) {
				t.Errorf("regenerated conf must not drop the password:\n%s", got)
			}
		})
	}
}

// setupLegacyNodesFileCluster 一个 cluster 实例: 旧配置用 cluster-config-file 指向 nodes-30000.conf,
// dir 下没有 nodes.conf. 返回配置文件、旧节点文件和缺省节点文件的路径
func setupLegacyNodesFileCluster(t *testing.T, nodeID string) (job *RedisVersionUpdate, confFile, legacy, canonical string) {
	t.Helper()
	confFile = setupInstanceConf(t, 30000, "placeholder\n")
	instDir := filepath.Dir(confFile)
	dataDir := filepath.Join(instDir, "data")
	legacy = filepath.Join(dataDir, "nodes-30000.conf")
	canonical = filepath.Join(dataDir, "nodes.conf")
	writeTestFile(t, confFile, strings.Join([]string{
		"bind 1.1.1.1",
		"port 30000",
		"requirepass \"xxxxpasswd\"",
		"masterauth \"xxxxpasswd\"",
		"dir " + dataDir,
		"cluster-enabled yes",
		"cluster-config-file nodes-30000.conf",
	}, "\n")+"\n")
	writeTestFile(t, legacy, nodeID+" 1.1.1.1:30000@40000 myself,master - 0 0 1 connected 0-16383\n"+
		"vars currentEpoch 1 lastVoteEpoch 0\n")

	job = buildRegenJob("1.1.1.1", []int{30000})
	job.params.ClusterType = consts.TendisTypePredixyRedisCluster
	item := targetConfItem(instDir)
	item.ConfConfigs["cluster-enabled"] = "yes"
	item.ConfConfigs["cluster-config-file"] = "nodes.conf"
	job.params.PortConfConfigs = map[string]redisconf.RenderItem{"30000": item}
	return job, confFile, legacy, canonical
}

func TestUpgradeMigratesLegacyClusterConfigFile(t *testing.T) {
	const nodeID = "e7d1eecce10fd6bb5eb35b9f99a514335d9ba9ca"
	job, confFile, legacy, canonical := setupLegacyNodesFileCluster(t, nodeID)
	job.replSnapshots[30000] = replSnapshot{Addr: "1.1.1.1:30000", Role: consts.RedisMasterRole, NodeID: nodeID}

	if err := job.precheckConfRegen([]int{30000}); err != nil {
		t.Fatalf("precheckConfRegen err:%v", err)
	}
	if err := job.applyOfflineChanges(30000); err != nil {
		t.Fatalf("applyOfflineChanges err:%v", err)
	}
	if got := readTestFile(t, confFile); strings.Contains(got, "cluster-config-file") {
		t.Errorf("regenerated conf should use the default nodes file:\n%s", got)
	}
	if got := readTestFile(t, canonical); got != readTestFile(t, legacy) {
		t.Errorf("nodes.conf should carry the legacy identity:\n%s", got)
	}

	// 起不来时撤销: 配置回到原文, 复制出来的 nodes.conf 也要去掉, 旧配置照旧读 nodes-30000.conf
	if err := job.undoOfflineChanges(30000); err != nil {
		t.Fatalf("undoOfflineChanges err:%v", err)
	}
	if got := readTestFile(t, confFile); !strings.Contains(got, "cluster-config-file nodes-30000.conf") {
		t.Errorf("conf should be restored:\n%s", got)
	}
	if _, err := os.Stat(canonical); !os.IsNotExist(err) {
		t.Errorf("copied nodes.conf should be removed by undo,stat err:%v", err)
	}
}

func TestUpgradeRefusesNodesFileNotMatchingRunningIdentity(t *testing.T) {
	job, confFile, _, canonical := setupLegacyNodesFileCluster(t, "e7d1eecce10fd6bb5eb35b9f99a514335d9ba9ca")
	raw := readTestFile(t, confFile)
	job.replSnapshots[30000] = replSnapshot{
		Addr: "1.1.1.1:30000", Role: consts.RedisMasterRole, NodeID: "07c37dfeb235213a872192d90877d0cd55635b91",
	}

	err := job.precheckConfRegen([]int{30000})
	if err == nil || !strings.Contains(err.Error(), "refuse to migrate") {
		t.Fatalf("err = %v, want node id mismatch caught before stop", err)
	}
	if got := readTestFile(t, confFile); got != raw {
		t.Error("precheck must not touch the conf")
	}
	if _, statErr := os.Stat(canonical); !os.IsNotExist(statErr) {
		t.Error("precheck must not copy the nodes file")
	}
}

func TestUpgradeRefusesMissingLegacyNodesFile(t *testing.T) {
	job, _, legacy, _ := setupLegacyNodesFileCluster(t, "e7d1eecce10fd6bb5eb35b9f99a514335d9ba9ca")
	if err := os.Remove(legacy); err != nil {
		t.Fatal(err)
	}
	err := job.precheckConfRegen([]int{30000})
	if err == nil || !strings.Contains(err.Error(), "new cluster node") {
		t.Errorf("err = %v, want refusal when the legacy nodes file is gone", err)
	}
}

func TestPhaseErrCarriesPortAndPhase(t *testing.T) {
	job := buildRegenJob("1.1.1.1", []int{30000})
	base := fmt.Errorf("boom")
	if got := job.phaseErr(30000, base); got != base {
		t.Errorf("port without phase should return the error as is, got %v", got)
	}
	job.enterPhase(30000, phaseOffline)
	got := job.phaseErr(30000, base)
	if got == nil || got.Error() != "port(30000) offline phase: boom" {
		t.Errorf("phaseErr = %v", got)
	}
	if job.phaseErr(30000, nil) != nil {
		t.Error("nil error should stay nil")
	}
}

func TestRegenConfAndStartRedisReportsOfflinePhase(t *testing.T) {
	job, _, legacy, _ := setupLegacyNodesFileCluster(t, "e7d1eecce10fd6bb5eb35b9f99a514335d9ba9ca")
	if err := os.Remove(legacy); err != nil {
		t.Fatal(err)
	}
	err := job.phaseErr(30000, job.regenConfAndStartRedis(30000))
	if err == nil || !strings.HasPrefix(err.Error(), "port(30000) offline phase:") {
		t.Errorf("err = %v, want it tagged with the offline phase", err)
	}
}

func TestPrecheckSyncMasters_PredixyTendisplusInstance(t *testing.T) {
	t.Run("standalone_tendisplus_passes_without_port_conf_configs", func(t *testing.T) {
		job := buildRegenJob("1.1.1.1", []int{30000})
		job.params.ClusterType = consts.TendisTypePredixyTendisplusInstance
		job.params.SyncMasters = map[string]string{"30000": "1.1.1.2:30000"}
		job.params.PortConfConfigs = nil
		if err := job.precheckSyncMasters(); err != nil {
			t.Fatalf("precheckSyncMasters() unexpected err: %v", err)
		}
	})

	t.Run("standalone_tendisplus_still_rejects_bad_addr", func(t *testing.T) {
		job := buildRegenJob("1.1.1.1", []int{30000})
		job.params.ClusterType = consts.TendisTypePredixyTendisplusInstance
		job.params.SyncMasters = map[string]string{"30000": "bad-addr"}
		if err := job.precheckSyncMasters(); err == nil {
			t.Fatalf("precheckSyncMasters() = nil, want invalid addr error")
		}
	})

	t.Run("standalone_tendisplus_still_rejects_flush_after_upgrade_conflict", func(t *testing.T) {
		job := buildRegenJob("1.1.1.1", []int{30000})
		job.params.ClusterType = consts.TendisTypePredixyTendisplusInstance
		job.params.SyncMasters = map[string]string{"30000": "1.1.1.2:30000"}
		job.params.FlushAfterUpgrade = true
		if err := job.precheckSyncMasters(); err == nil || !strings.Contains(err.Error(), "mutually exclusive") {
			t.Fatalf("precheckSyncMasters() = %v, want mutually exclusive error", err)
		}
	})

	t.Run("cache_still_requires_port_conf_configs", func(t *testing.T) {
		job := buildRegenJob("1.1.1.1", []int{30000})
		job.params.ClusterType = consts.TendisTypeTwemproxyRedisInstance
		job.params.SyncMasters = map[string]string{"30000": "1.1.1.2:30000"}
		job.params.PortConfConfigs = nil
		if err := job.precheckSyncMasters(); err == nil || !strings.Contains(err.Error(), "no conf delivered") {
			t.Fatalf("precheckSyncMasters() = %v, want no conf delivered error", err)
		}
	})
}

func TestCheckConfReplExpectation_PredixyTendisplusInstance(t *testing.T) {
	t.Run("rejects_stray_slaveof_when_no_regen_conf_even_with_sync_masters", func(t *testing.T) {
		job := buildRegenJob("1.1.1.1", []int{30000})
		job.params.ClusterType = consts.TendisTypePredixyTendisplusInstance
		job.params.Role = consts.MetaRoleRedisMaster
		job.params.SyncMasters = map[string]string{"30000": "1.1.1.2:30000"}
		job.params.PortConfConfigs = nil
		err := job.checkConfReplExpectation(30000, "port 30000\nslaveof 1.1.1.2 30000\n")
		if err == nil || !strings.Contains(err.Error(), "tendisplus conf must not declare") {
			t.Fatalf("checkConfReplExpectation() = %v, want tendisplus rejection", err)
		}
	})

	t.Run("accepts_clean_conf_without_slaveof", func(t *testing.T) {
		job := buildRegenJob("1.1.1.1", []int{30000})
		job.params.ClusterType = consts.TendisTypePredixyTendisplusInstance
		job.params.Role = consts.MetaRoleRedisSlave
		job.params.PortConfConfigs = nil
		if err := job.checkConfReplExpectation(30000, "port 30000\nmasterauth xxx\n"); err != nil {
			t.Fatalf("checkConfReplExpectation() unexpected err: %v", err)
		}
	})

	t.Run("skips_old_conf_when_regen_conf_delivered", func(t *testing.T) {
		job := buildRegenJob("1.1.1.1", []int{30000})
		job.params.ClusterType = consts.TendisTypePredixyTendisplusInstance
		job.params.Role = consts.MetaRoleRedisSlave
		job.params.PortConfConfigs = map[string]RedisConfRenderItem{
			"30000": {ConfConfigs: map[string]string{"port": "30000"}},
		}
		if err := job.checkConfReplExpectation(30000, "port 30000\nslaveof 1.1.1.2 30000\n"); err != nil {
			t.Fatalf("checkConfReplExpectation() unexpected err when regen conf present: %v", err)
		}
	})
}

func TestAttachTendisplusSyncMaster(t *testing.T) {
	oldPause := tendisplusAttachRetryPause
	tendisplusAttachRetryPause = 10 * time.Millisecond
	t.Cleanup(func() { tendisplusAttachRetryPause = oldPause })

	testLogger := logger.New(io.Discard, false, logger.InfoLevel)
	mylog.SetDefaultLogger(testLogger)

	newJob := func() *RedisVersionUpdate {
		job := buildRegenJob("1.1.1.1", []int{30000})
		job.params.ClusterType = consts.TendisTypePredixyTendisplusInstance
		job.params.Role = consts.MetaRoleRedisMaster
		job.params.SyncMasters = map[string]string{"30000": "2.2.2.2:30000"}
		return job
	}

	expect := newJob().replExpectation(30000)

	t.Run("normal_sets_masterauth_cleanall_and_slaveof", func(t *testing.T) {
		fake := newFakeRedis(t, "secretpwd")
		fake.info = "role:master\r\nconnected_slaves:0\r\n"
		fake.setConfig("requirepass", "secretpwd")
		fake.setConfig("masterauth", "")
		cli, err := myredis.NewRedisClient(fake.addr(), "secretpwd", 0, consts.TendisTypePredixyTendisplusInstance, 2*time.Second)
		if err != nil {
			t.Fatalf("connect fake redis: %v", err)
		}
		t.Cleanup(func() { cli.Close() })

		job := newJob()
		if err := job.attachTendisplusSyncMasterIfNeeded(cli, 30000, expect); err != nil {
			t.Fatalf("attachTendisplusSyncMasterIfNeeded() unexpected err: %v", err)
		}
		if !fake.got("CONFIG SET masterauth secretpwd") {
			t.Fatalf("expected CONFIG SET masterauth, got cmds: %v", fake.commands)
		}
		if !fake.got("CONFIG REWRITE") {
			t.Fatalf("expected CONFIG REWRITE, got cmds: %v", fake.commands)
		}
		if !fake.got(consts.TendisPlusFlushAllRename) {
			t.Fatalf("expected %s, got cmds: %v", consts.TendisPlusFlushAllRename, fake.commands)
		}
		if !fake.got("SLAVEOF 2.2.2.2 30000") {
			t.Fatalf("expected SLAVEOF 2.2.2.2 30000, got cmds: %v", fake.commands)
		}
	})

	t.Run("refuses_when_connected_slaves_nonzero", func(t *testing.T) {
		fake := newFakeRedis(t, "secretpwd")
		fake.info = "role:master\r\nconnected_slaves:1\r\n"
		cli, err := myredis.NewRedisClient(fake.addr(), "secretpwd", 0, consts.TendisTypePredixyTendisplusInstance, 2*time.Second)
		if err != nil {
			t.Fatalf("connect fake redis: %v", err)
		}
		t.Cleanup(func() { cli.Close() })

		job := newJob()
		err = job.attachTendisplusSyncMasterIfNeeded(cli, 30000, expect)
		if err == nil || !strings.Contains(err.Error(), "connected replicas") {
			t.Fatalf("err = %v, want connected replicas refusal", err)
		}
		if fake.got(consts.TendisPlusFlushAllRename) || fake.got("SLAVEOF") {
			t.Fatalf("must not flush or slaveof when safety check fails: %v", fake.commands)
		}
	})

	t.Run("idempotent_when_already_slave_of_expected_master", func(t *testing.T) {
		fake := newFakeRedis(t, "secretpwd")
		fake.info = "role:slave\r\nmaster_host:2.2.2.2\r\nmaster_port:30000\r\nmaster_link_status:up\r\n"
		cli, err := myredis.NewRedisClient(fake.addr(), "secretpwd", 0, consts.TendisTypePredixyTendisplusInstance, 2*time.Second)
		if err != nil {
			t.Fatalf("connect fake redis: %v", err)
		}
		t.Cleanup(func() { cli.Close() })

		job := newJob()
		if err := job.attachTendisplusSyncMasterIfNeeded(cli, 30000, expect); err != nil {
			t.Fatalf("unexpected err: %v", err)
		}
		if fake.got(consts.TendisPlusFlushAllRename) || fake.got("SLAVEOF") {
			t.Fatalf("must skip cleanall/slaveof when already attached to expected master: %v", fake.commands)
		}
	})

	t.Run("refuses_when_already_slave_of_different_master", func(t *testing.T) {
		fake := newFakeRedis(t, "secretpwd")
		fake.info = "role:slave\r\nmaster_host:3.3.3.3\r\nmaster_port:30000\r\nmaster_link_status:up\r\n"
		cli, err := myredis.NewRedisClient(fake.addr(), "secretpwd", 0, consts.TendisTypePredixyTendisplusInstance, 2*time.Second)
		if err != nil {
			t.Fatalf("connect fake redis: %v", err)
		}
		t.Cleanup(func() { cli.Close() })

		job := newJob()
		err = job.attachTendisplusSyncMasterIfNeeded(cli, 30000, expect)
		if err == nil || !strings.Contains(err.Error(), "refuse to re-attach") {
			t.Fatalf("err = %v, want wrong-master refusal", err)
		}
	})

	t.Run("retries_cleanall_and_slaveof_on_store_not_empty", func(t *testing.T) {
		var slaveofAttempts int32
		fake := newFakeRedis(t, "secretpwd")
		fake.info = "role:master\r\nconnected_slaves:0\r\n"
		fake.setConfig("requirepass", "secretpwd")
		fake.setConfig("masterauth", "secretpwd")
		fake.onCmd = func(args []string) (string, bool) {
			if strings.EqualFold(args[0], "SLAVEOF") {
				if atomic.AddInt32(&slaveofAttempts, 1) == 1 {
					return "-ERR store not empty\r\n", true
				}
				return "+OK\r\n", true
			}
			return "", false
		}
		cli, err := myredis.NewRedisClient(fake.addr(), "secretpwd", 0, consts.TendisTypePredixyTendisplusInstance, 2*time.Second)
		if err != nil {
			t.Fatalf("connect fake redis: %v", err)
		}
		t.Cleanup(func() { cli.Close() })

		job := newJob()
		if err := job.attachTendisplusSyncMasterIfNeeded(cli, 30000, expect); err != nil {
			t.Fatalf("unexpected err after retry: %v", err)
		}
		if got := atomic.LoadInt32(&slaveofAttempts); got != 2 {
			t.Fatalf("SLAVEOF attempts = %d, want 2", got)
		}
	})
}

func TestRuntimeMatchesTargetPkg(t *testing.T) {
	cases := []struct {
		name    string
		info    map[string]string
		pkg     string
		want    bool
		wantErr bool
	}{
		{
			name: "valkey reports compatibility redis_version",
			info: map[string]string{"server_name": "valkey", "valkey_version": "9.0.8", "redis_version": "7.2.4"},
			pkg:  "valkey-9.0.8",
			want: true,
		},
		{
			name: "redis 7.2.4 is not valkey 7.2.4",
			info: map[string]string{"redis_version": "7.2.4"},
			pkg:  "valkey-7.2.4",
			want: false,
		},
		{
			name: "valkey patch must match",
			info: map[string]string{"server_name": "valkey", "valkey_version": "8.0.1", "redis_version": "7.2.4"},
			pkg:  "valkey-9.0.8",
			want: false,
		},
		{
			name: "same redis version matches",
			info: map[string]string{"redis_version": "6.2.14"},
			pkg:  "redis-6.2.14",
			want: true,
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got, err := runtimeMatchesTargetPkg(tc.info, tc.pkg)
			if tc.wantErr {
				if err == nil {
					t.Fatal("expected error")
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			if got != tc.want {
				t.Fatalf("runtimeMatchesTargetPkg() = %v, want %v", got, tc.want)
			}
		})
	}
}

func TestIsRDBIncompatibleLog(t *testing.T) {
	if !isRDBIncompatibleLog("Can't handle RDB format version 12") {
		t.Fatal("expected REDIS RDB version mismatch to match")
	}
	if !isRDBIncompatibleLog("Wrong signature trying to load DB from file: VALKEY080") {
		t.Fatal("expected VALKEY magic rejection to match")
	}
	if isRDBIncompatibleLog("MASTER <-> REPLICA sync: Finished with success") {
		t.Fatal("unrelated log must not match")
	}
}

func TestPortNeedsSyncMasterAttach(t *testing.T) {
	cases := []struct {
		name        string
		clusterType string
		syncMasters map[string]string
		snap        replSnapshot
		want        bool
	}{
		{
			name:        "twemproxy old master on target version still master must restart",
			clusterType: consts.TendisTypeTwemproxyRedisInstance,
			syncMasters: map[string]string{"30000": "2.2.2.2:30000"},
			snap:        replSnapshot{Addr: "1.1.1.1:30000", Role: consts.RedisMasterRole},
			want:        true,
		},
		{
			name:        "twemproxy already replicating from target master skips restart on retry",
			clusterType: consts.TendisTypeTwemproxyRedisInstance,
			syncMasters: map[string]string{"30000": "2.2.2.2:30000"},
			snap: replSnapshot{
				Addr: "1.1.1.1:30000", Role: consts.RedisSlaveRole,
				MasterHost: "2.2.2.2", MasterPort: "30000",
			},
			want: false,
		},
		{
			name:        "twemproxy replicating from different master needs restart",
			clusterType: consts.TendisTypeTwemproxyRedisInstance,
			syncMasters: map[string]string{"30000": "2.2.2.2:30000"},
			snap: replSnapshot{
				Addr: "1.1.1.1:30000", Role: consts.RedisSlaveRole,
				MasterHost: "3.3.3.3", MasterPort: "30000",
			},
			want: true,
		},
		{
			name:        "redis instance old master on target version must restart",
			clusterType: consts.TendisTypeRedisInstance,
			syncMasters: map[string]string{"30000": "2.2.2.2:30000"},
			snap:        replSnapshot{Addr: "1.1.1.1:30000", Role: consts.RedisMasterRole},
			want:        true,
		},
		{
			name:        "no sync_masters needs no restart",
			clusterType: consts.TendisTypeTwemproxyRedisInstance,
			snap:        replSnapshot{Addr: "1.1.1.1:30000", Role: consts.RedisMasterRole},
			want:        false,
		},
		{
			name:        "cluster type does not store replication in conf",
			clusterType: consts.TendisTypePredixyRedisCluster,
			syncMasters: map[string]string{"30000": "2.2.2.2:30000"},
			snap:        replSnapshot{Addr: "1.1.1.1:30000", Role: consts.RedisMasterRole},
			want:        false,
		},
		{
			name:        "tendisplus standalone attaches via runtime SLAVEOF in settle",
			clusterType: consts.TendisTypePredixyTendisplusInstance,
			syncMasters: map[string]string{"30000": "2.2.2.2:30000"},
			snap:        replSnapshot{Addr: "1.1.1.1:30000", Role: consts.RedisMasterRole},
			want:        false,
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			job := buildRegenJob("1.1.1.1", []int{30000})
			job.params.ClusterType = tc.clusterType
			job.params.SyncMasters = tc.syncMasters
			if got := job.portNeedsSyncMasterAttach(30000, tc.snap); got != tc.want {
				t.Fatalf("portNeedsSyncMasterAttach() = %v, want %v", got, tc.want)
			}
		})
	}
}

func TestPortsNeedRestart_SameVersionWithSyncMasters(t *testing.T) {
	testLogger := logger.New(io.Discard, false, logger.InfoLevel)
	mylog.SetDefaultLogger(testLogger)

	fake30000 := newFakeRedis(t, "secretpwd")
	fake30000.info = "server_name:valkey\r\nvalkey_version:9.0.4\r\nredis_version:7.2.4\r\n"
	cli30000, err := myredis.NewRedisClient(fake30000.addr(), "secretpwd", 0, consts.TendisTypeTwemproxyRedisInstance, 2*time.Second)
	if err != nil {
		t.Fatalf("connect fake30000: %v", err)
	}
	t.Cleanup(func() { cli30000.Close() })

	fake30001 := newFakeRedis(t, "secretpwd")
	fake30001.info = "server_name:valkey\r\nvalkey_version:9.0.4\r\nredis_version:7.2.4\r\n"
	cli30001, err := myredis.NewRedisClient(fake30001.addr(), "secretpwd", 0, consts.TendisTypeTwemproxyRedisInstance, 2*time.Second)
	if err != nil {
		t.Fatalf("connect fake30001: %v", err)
	}
	t.Cleanup(func() { cli30001.Close() })

	job := buildRegenJob("1.1.1.1", []int{30000, 30001})
	job.params.Pkg = "valkey-9.0.4.tar.gz"
	job.localPkgBaseName = "valkey-9.0.4"
	job.params.ClusterType = consts.TendisTypeTwemproxyRedisInstance
	job.params.Role = consts.MetaRoleRedisMaster
	job.params.SyncMasters = map[string]string{
		"30000": "2.2.2.2:30000",
		"30001": "2.2.2.2:30001",
	}
	job.AddrMapCli = map[string]*myredis.RedisClient{
		"1.1.1.1:30000": cli30000,
		"1.1.1.1:30001": cli30001,
	}
	job.replSnapshots = map[int]replSnapshot{
		// 30000 虽已是目标版本，但仍为 master，未挂载新主库 -> 必须重启重建配置
		30000: {Addr: "1.1.1.1:30000", Role: consts.RedisMasterRole},
		// 30001 已挂载为目标主库的从库(重试场景) -> 跳过重启，交由 settle 等待同步
		30001: {Addr: "1.1.1.1:30001", Role: consts.RedisSlaveRole, MasterHost: "2.2.2.2", MasterPort: "30001"},
	}

	got, err := job.portsNeedRestart()
	if err != nil {
		t.Fatalf("portsNeedRestart() unexpected err: %v", err)
	}
	if len(got) != 1 || got[0] != 30000 {
		t.Fatalf("portsNeedRestart() = %v, want [30000]", got)
	}
}
