package atomredis

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"dbm-services/redis/db-tools/dbactuator/pkg/consts"
)

type mockSwitchServer struct {
	ln            net.Listener
	addr, ip      string
	port          int
	mu            sync.Mutex
	allowedPasses map[string]bool
	adminPass     string
	info          map[string]string
	kv            map[string]string
	adminChangeFn func(authPass, from, to string) (string, error)
	configRewErr  error
	cmds          [][]string
	onCmd         func(name string, args []string)
}

func startMockSwitchServer(t *testing.T, allowedPasses []string, adminPass string) *mockSwitchServer {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen failed: %v", err)
	}
	host, portStr, _ := net.SplitHostPort(ln.Addr().String())
	port, _ := strconv.Atoi(portStr)
	allowed := make(map[string]bool, len(allowedPasses))
	for _, p := range allowedPasses {
		allowed[p] = true
	}
	s := &mockSwitchServer{
		ln: ln, addr: ln.Addr().String(), ip: host, port: port,
		allowedPasses: allowed, adminPass: adminPass,
		info: map[string]string{}, kv: map[string]string{},
	}
	go func() {
		for {
			conn, err := ln.Accept()
			if err != nil {
				return
			}
			go s.handleConn(conn)
		}
	}()
	t.Cleanup(func() { _ = ln.Close() })
	return s
}

func (s *mockSwitchServer) handleConn(conn net.Conn) {
	defer conn.Close()
	r := bufio.NewReader(conn)
	authPass, authed := "", len(s.allowedPasses) == 0
	for {
		args, err := readRESPCommand(r)
		if err != nil || len(args) == 0 {
			return
		}
		cmd := strings.ToUpper(args[0])
		s.mu.Lock()
		s.cmds = append(s.cmds, append([]string(nil), args...))
		cb := s.onCmd
		s.mu.Unlock()
		if cb != nil {
			cb(cmd, args)
		}
		if cmd == "AUTH" {
			pass := ""
			if len(args) >= 2 {
				pass = args[len(args)-1]
			}
			if s.allowedPasses[pass] {
				authPass, authed = pass, true
				_, _ = io.WriteString(conn, "+OK\r\n")
			} else {
				_, _ = io.WriteString(conn, "-ERR invalid password\r\n")
			}
			continue
		}
		if !authed {
			_, _ = io.WriteString(conn, "-NOAUTH Authentication required.\r\n")
			continue
		}
		switch cmd {
		case "PING":
			_, _ = io.WriteString(conn, "+PONG\r\n")
		case "SELECT", "SLAVEOF":
			_, _ = io.WriteString(conn, "+OK\r\n")
		case "INFO":
			sec := "default"
			if len(args) >= 2 {
				sec = strings.ToLower(args[1])
			}
			s.mu.Lock()
			body := s.info[sec]
			s.mu.Unlock()
			_, _ = io.WriteString(conn, fmt.Sprintf("$%d\r\n%s\r\n", len(body), body))
		case "GET":
			s.mu.Lock()
			val, ok := s.kv[args[1]]
			s.mu.Unlock()
			if !ok {
				_, _ = io.WriteString(conn, "$-1\r\n")
			} else {
				_, _ = io.WriteString(conn, fmt.Sprintf("$%d\r\n%s\r\n", len(val), val))
			}
		case "SET":
			s.mu.Lock()
			s.kv[args[1]] = args[2]
			s.mu.Unlock()
			_, _ = io.WriteString(conn, "+OK\r\n")
		case "CONFIG":
			if len(args) >= 2 && strings.EqualFold(args[1], "REWRITE") {
				s.mu.Lock()
				rewErr := s.configRewErr
				s.mu.Unlock()
				if rewErr != nil {
					_, _ = io.WriteString(conn, "-"+rewErr.Error()+"\r\n")
				} else {
					_, _ = io.WriteString(conn, "+OK\r\n")
				}
			} else if len(args) >= 3 && strings.EqualFold(args[1], "GET") {
				_, _ = io.WriteString(conn, "*0\r\n")
			} else {
				_, _ = io.WriteString(conn, "+OK\r\n")
			}
		case "ADMIN":
			if len(args) < 4 || !strings.EqualFold(args[1], "CHANGE") {
				_, _ = io.WriteString(conn, "-ERR unknown admin subcommand\r\n")
				continue
			}
			s.mu.Lock()
			fn, adminPass := s.adminChangeFn, s.adminPass
			s.mu.Unlock()
			if adminPass != "" && authPass != adminPass {
				_, _ = io.WriteString(conn, "-ERR no permission\r\n")
				continue
			}
			if fn != nil {
				rsp, err := fn(authPass, args[2], args[3])
				if err != nil {
					_, _ = io.WriteString(conn, "-"+err.Error()+"\r\n")
				} else {
					_, _ = io.WriteString(conn, "+"+rsp+"\r\n")
				}
			} else {
				_, _ = io.WriteString(conn, "+OK\r\n")
			}
		default:
			_, _ = io.WriteString(conn, "-ERR unknown command\r\n")
		}
	}
}

func (s *mockSwitchServer) hasCmd(parts ...string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, c := range s.cmds {
		if len(c) < len(parts) {
			continue
		}
		match := true
		for i, p := range parts {
			if !strings.EqualFold(c[i], p) {
				match = false
				break
			}
		}
		if match {
			return true
		}
	}
	return false
}

func fastSwitchTimers(t *testing.T) {
	t.Helper()
	oldWait, oldRetry := slaveOfNoOneWaitDuration, predixyAdminChangeRetryInterval
	slaveOfNoOneWaitDuration, predixyAdminChangeRetryInterval = 0, 5*time.Millisecond
	t.Cleanup(func() {
		slaveOfNoOneWaitDuration, predixyAdminChangeRetryInterval = oldWait, oldRetry
	})
}

func TestRedisSwitchPreCheck_PredixyTendisplusInstance(t *testing.T) {
	const proxyPass, adminPass, storagePass = "proxy-pwd", "admin-pwd", "storage-pwd"

	newFixture := func(t *testing.T) (p1, p2, oldM, newM *mockSwitchServer, param SwitchParam) {
		oldM = startMockSwitchServer(t, []string{storagePass}, "")
		newM = startMockSwitchServer(t, []string{storagePass}, "")
		// TendisPlus dbmon 仅写 <oldMaster>:time，不写 0:dbsize
		newM.kv[fmt.Sprintf("%s:time", oldM.addr)] = strconv.FormatInt(time.Now().Unix(), 10)
		newM.info["replication"] = fmt.Sprintf(
			"role:slave\r\nmaster_host:%s\r\nmaster_port:%d\r\nmaster_link_status:up\r\nmaster_sync_in_progress:0\r\nmaster_last_io_seconds_ago:1\r\nmaster_last_binlog_seconds_ago:1\r\nrocksdb0_master:ip=%s,port=%d,state=online,lag=0\r\nrocksdb1_master:ip=%s,port=%d,state=online,lag=0\r\n",
			oldM.ip, oldM.port, oldM.ip, oldM.port, oldM.ip, oldM.port,
		)
		serversInfo := fmt.Sprintf("Server:%s\nCurrentIsFail:0\nSlots:0-209999\n\nServer:2.2.2.2:30001\nCurrentIsFail:0\nSlots:210000-419999\n", oldM.addr)
		p1 = startMockSwitchServer(t, []string{proxyPass, adminPass}, adminPass)
		p2 = startMockSwitchServer(t, []string{proxyPass, adminPass}, adminPass)
		p1.info["servers"], p2.info["servers"] = serversInfo, serversInfo
		param = SwitchParam{
			ClusterMeta: ClusterInfo{
				BkBizID: 100, ImmuteDomain: "predixy-tp.test.db",
				ClusterType: consts.TendisTypePredixyTendisplusInstance, MajorVersion: "Tendisplus-3.1",
				ProxyStatusSet: map[string]string{p1.addr: "running", p2.addr: "running"},
				RedisMasterSet: []string{oldM.addr + " 0-209999"},
				ProxyPassword:  proxyPass, ProxyAdminPassword: adminPass, StoragePassword: storagePass,
			},
			SwitchRelation: []InstanceSwitchParam{{
				MasterInfo: InstanceParam{IP: oldM.ip, Port: oldM.port},
				SlaveInfo:  InstanceParam{IP: newM.ip, Port: newM.port},
			}},
			SyncCondition: SwitchSyncCheckParam{
				IsCheckSync: true, MaxSlaveMasterDiffTime: 61, MaxSlaveLastIOSecondsAgo: 100,
				CanWriteBeforeSwitch: true, InstanceSyncType: "ms",
			},
		}
		return
	}

	run := func(t *testing.T, p SwitchParam) error {
		raw, _ := json.Marshal(p)
		rt := newAtomredisTestRuntime()
		rt.PayloadDecoded = string(raw)
		job := NewRedisSwitchPreCheck().(*RedisSwitchPreCheck)
		if err := job.Init(rt); err != nil {
			t.Fatalf("Init failed: %v", err)
		}
		return job.Run()
	}

	t.Run("healthy_passes_without_cluster_or_dbsize", func(t *testing.T) {
		_, _, oldM, newM, param := newFixture(t)
		if err := run(t, param); err != nil {
			t.Fatalf("unexpected err: %v", err)
		}
		if oldM.hasCmd("CLUSTER") || newM.hasCmd("CLUSTER") {
			t.Fatalf("CLUSTER commands must not run for PredixyTendisplusInstance")
		}
		if newM.hasCmd("GET", fmt.Sprintf("%s:0:dbsize", oldM.addr)) {
			t.Fatalf("0:dbsize must be skipped for TendisPlus")
		}
	})

	cases := []struct {
		name       string
		mutate     func(p2, oldM, newM *mockSwitchServer, p *SwitchParam)
		wantSubstr string
	}{
		{
			name:       "empty_admin_pass",
			mutate:     func(_, _, _ *mockSwitchServer, p *SwitchParam) { p.ClusterMeta.ProxyAdminPassword = "" },
			wantSubstr: "proxy_admin_pass is empty",
		},
		{
			name:       "bad_admin_pass",
			mutate:     func(_, _, _ *mockSwitchServer, p *SwitchParam) { p.ClusterMeta.ProxyAdminPassword = "wrong" },
			wantSubstr: "predixy admin login failed",
		},
		{
			name: "divergent_proxy_md5",
			mutate: func(p2, _, _ *mockSwitchServer, _ *SwitchParam) {
				p2.info["servers"] = "Server:3.3.3.3:30000\nCurrentIsFail:0\nSlots:0-209999\n"
			},
			wantSubstr: "predixy(running) backends md5",
		},
		{
			name: "non_running_proxy_tolerated",
			mutate: func(p2, _, _ *mockSwitchServer, p *SwitchParam) {
				p2.allowedPasses = map[string]bool{"other": true}
				p.ClusterMeta.ProxyStatusSet[p2.addr] = "unavailable"
			},
		},
		{
			name: "store_send_bulk_rejected",
			mutate: func(_, oldM, newM *mockSwitchServer, _ *SwitchParam) {
				newM.info["replication"] = fmt.Sprintf(
					"role:slave\r\nmaster_host:%s\r\nmaster_port:%d\r\nmaster_link_status:up\r\nmaster_sync_in_progress:0\r\nmaster_last_io_seconds_ago:1\r\nmaster_last_binlog_seconds_ago:0\r\nrocksdb0_master:ip=%s,port=%d,state=online,lag=0\r\nrocksdb1_master:ip=%s,port=%d,state=send_bulk,lag=0\r\n",
					oldM.ip, oldM.port, oldM.ip, oldM.port, oldM.ip, oldM.port,
				)
			},
			wantSubstr: "rocksdb1_master state=send_bulk",
		},
		{
			name: "per_store_lag_rejected",
			mutate: func(_, oldM, newM *mockSwitchServer, _ *SwitchParam) {
				newM.info["replication"] = fmt.Sprintf(
					"role:slave\r\nmaster_host:%s\r\nmaster_port:%d\r\nmaster_link_status:up\r\nmaster_sync_in_progress:0\r\nmaster_last_io_seconds_ago:1\r\nmaster_last_binlog_seconds_ago:0\r\nrocksdb0_master:ip=%s,port=%d,state=online,lag=120\r\n",
					oldM.ip, oldM.port, oldM.ip, oldM.port,
				)
			},
			wantSubstr: "rocksdb0_master lag=120",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			_, p2, oldM, newM, param := newFixture(t)
			tc.mutate(p2, oldM, newM, &param)
			err := run(t, param)
			if tc.wantSubstr == "" {
				if err != nil {
					t.Fatalf("unexpected err: %v", err)
				}
			} else if err == nil || !strings.Contains(err.Error(), tc.wantSubstr) {
				t.Fatalf("err=%v, want substr %q", err, tc.wantSubstr)
			}
		})
	}
}

func TestRedisSwitchRun_PredixyTendisplusInstance(t *testing.T) {
	fastSwitchTimers(t)
	const proxyPass, adminPass, storagePass = "proxy-pwd", "admin-pwd", "storage-pwd"

	newJob := func(t *testing.T, proxies map[string]string, oldM, newM *mockSwitchServer, canWrite bool) *RedisSwitch {
		param := SwitchParam{
			ClusterMeta: ClusterInfo{
				BkBizID: 100, ImmuteDomain: "predixy-tp.test.db",
				ClusterType: consts.TendisTypePredixyTendisplusInstance, ProxyStatusSet: proxies,
				RedisMasterSet: []string{oldM.addr + " 0-209999"},
				ProxyPassword:  proxyPass, ProxyAdminPassword: adminPass, StoragePassword: storagePass,
			},
			SwitchRelation: []InstanceSwitchParam{{
				MasterInfo: InstanceParam{IP: oldM.ip, Port: oldM.port},
				SlaveInfo:  InstanceParam{IP: newM.ip, Port: newM.port},
			}},
			SyncCondition: SwitchSyncCheckParam{CanWriteBeforeSwitch: canWrite},
		}
		raw, _ := json.Marshal(param)
		rt := newAtomredisTestRuntime()
		rt.PayloadDecoded, rt.UID, rt.RootID = string(raw), filepath.Join(t.TempDir(), "sw"), "root"
		job := NewRedisSwitch().(*RedisSwitch)
		if err := job.Init(rt); err != nil {
			t.Fatalf("Init failed: %v", err)
		}
		return job
	}

	t.Run("orders_enable_write_admin_change_rewrite_and_slaveof_no_one", func(t *testing.T) {
		oldM := startMockSwitchServer(t, []string{storagePass}, "")
		newM := startMockSwitchServer(t, []string{storagePass}, "")
		var mu sync.Mutex
		var events []string
		rec := func(e string) { mu.Lock(); events = append(events, e); mu.Unlock() }

		newM.onCmd = func(name string, args []string) {
			if name == "CONFIG" && len(args) >= 3 && strings.EqualFold(args[2], "slave-read-only") {
				rec("enable-write")
			} else if name == "SLAVEOF" {
				rec("slaveof-no-one")
			}
		}
		p1 := startMockSwitchServer(t, []string{proxyPass, adminPass}, adminPass)
		p1.adminChangeFn = func(auth, from, to string) (string, error) {
			if auth != adminPass || from != oldM.addr || to != newM.addr {
				return "", fmt.Errorf("ERR bad admin change")
			}
			rec("admin-change")
			return "OK", nil
		}
		p2 := startMockSwitchServer(t, []string{proxyPass, adminPass}, adminPass)
		p2.adminChangeFn = func(_, _, _ string) (string, error) { return "", fmt.Errorf("ERR unavailable") }

		job := newJob(t, map[string]string{p1.addr: "running", p2.addr: "unavailable"}, oldM, newM, true)
		if err := job.Run(); err != nil {
			t.Fatalf("unexpected err: %v", err)
		}
		if !p1.hasCmd("CONFIG", "REWRITE") || !newM.hasCmd("SLAVEOF", "No", "oNE") || !newM.hasCmd("CONFIG", "REWRITE") {
			t.Fatalf("missing expected post-switch commands")
		}
		if got := strings.Join(events, ">"); got != "enable-write>admin-change>slaveof-no-one" {
			t.Fatalf("unexpected ordering: %s", got)
		}
		if !job.SwitchFeild[oldM.addr].Target.IsSwitched {
			t.Fatalf("expected IsSwitched == true")
		}
	})

	t.Run("running_proxy_failure_aborts_slaveof_no_one", func(t *testing.T) {
		oldM := startMockSwitchServer(t, []string{storagePass}, "")
		newM := startMockSwitchServer(t, []string{storagePass}, "")
		p1 := startMockSwitchServer(t, []string{proxyPass, adminPass}, adminPass)
		p1.info["servers"] = fmt.Sprintf("Server:%s\nCurrentIsFail:0\nSlots:0-209999\n", oldM.addr)
		p1.adminChangeFn = func(_, _, _ string) (string, error) { return "", fmt.Errorf("ERR unreachable") }

		job := newJob(t, map[string]string{p1.addr: "running"}, oldM, newM, false)
		if err := job.Run(); err == nil {
			t.Fatalf("expected switch failure")
		}
		if newM.hasCmd("SLAVEOF") || job.SwitchFeild[oldM.addr].Target.IsSwitched {
			t.Fatalf("must abort SLAVEOF NO ONE on running proxy failure")
		}
	})

	t.Run("idempotent_retry_and_ignore_config_rewrite_err", func(t *testing.T) {
		oldM := startMockSwitchServer(t, []string{storagePass}, "")
		newM := startMockSwitchServer(t, []string{storagePass}, "")
		p1 := startMockSwitchServer(t, []string{proxyPass, adminPass}, adminPass)
		p1.info["servers"] = fmt.Sprintf("Server:%s\nCurrentIsFail:0\nSlots:0-209999\n", newM.addr)
		p1.adminChangeFn = func(_, from, _ string) (string, error) { return "", fmt.Errorf("ERR %s not found", from) }
		p1.configRewErr = fmt.Errorf("ERR rewrite disabled")

		job := newJob(t, map[string]string{p1.addr: "running"}, oldM, newM, false)
		if err := job.Run(); err != nil {
			t.Fatalf("expected idempotent success, got: %v", err)
		}
		if !p1.hasCmd("CONFIG", "REWRITE") || !newM.hasCmd("SLAVEOF", "No", "oNE") {
			t.Fatalf("expected best-effort rewrite and SLAVEOF NO ONE")
		}
	})
}
