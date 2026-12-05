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

type recordedCmd struct {
	authPass string
	args     []string
	at       time.Time
}

type mockRESPServer struct {
	t        *testing.T
	listener net.Listener
	addr     string
	ip       string
	port     int

	mu            sync.Mutex
	allowedPasses map[string]bool
	adminPass     string
	infoSections  map[string]string
	kv            map[string]string
	adminChangeFn func(authPass, from, to string) (string, error)
	configRewErr  error
	cmds          []recordedCmd
	onCmd         func(name string, args []string)
}

func startMockRESPServer(t *testing.T, allowedPasses []string, adminPass string) *mockRESPServer {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen mock RESP server failed: %v", err)
	}
	host, portStr, err := net.SplitHostPort(ln.Addr().String())
	if err != nil {
		t.Fatalf("split host port failed: %v", err)
	}
	port, _ := strconv.Atoi(portStr)
	allowed := map[string]bool{}
	for _, p := range allowedPasses {
		allowed[p] = true
	}
	s := &mockRESPServer{
		t:             t,
		listener:      ln,
		addr:          ln.Addr().String(),
		ip:            host,
		port:          port,
		allowedPasses: allowed,
		adminPass:     adminPass,
		infoSections:  map[string]string{},
		kv:            map[string]string{},
	}
	go s.serve()
	t.Cleanup(func() { _ = ln.Close() })
	return s
}

func (s *mockRESPServer) serve() {
	for {
		conn, err := s.listener.Accept()
		if err != nil {
			return
		}
		go s.handleConn(conn)
	}
}

func readRESPArray(r *bufio.Reader) ([]string, error) {
	line, err := r.ReadString('\n')
	if err != nil {
		return nil, err
	}
	line = strings.TrimRight(line, "\r\n")
	if len(line) == 0 || line[0] != '*' {
		return nil, fmt.Errorf("expected array header, got %q", line)
	}
	count, err := strconv.Atoi(line[1:])
	if err != nil {
		return nil, err
	}
	args := make([]string, 0, count)
	for i := 0; i < count; i++ {
		hdr, err := r.ReadString('\n')
		if err != nil {
			return nil, err
		}
		hdr = strings.TrimRight(hdr, "\r\n")
		if len(hdr) == 0 || hdr[0] != '$' {
			return nil, fmt.Errorf("expected bulk header, got %q", hdr)
		}
		n, err := strconv.Atoi(hdr[1:])
		if err != nil {
			return nil, err
		}
		buf := make([]byte, n+2)
		if _, err := io.ReadFull(r, buf); err != nil {
			return nil, err
		}
		args = append(args, string(buf[:n]))
	}
	return args, nil
}

func writeSimple(w *bufio.Writer, s string) {
	_, _ = w.WriteString("+" + s + "\r\n")
	_ = w.Flush()
}

func writeError(w *bufio.Writer, s string) {
	_, _ = w.WriteString("-" + s + "\r\n")
	_ = w.Flush()
}

func writeBulk(w *bufio.Writer, s string) {
	_, _ = w.WriteString(fmt.Sprintf("$%d\r\n%s\r\n", len(s), s))
	_ = w.Flush()
}

func writeNullBulk(w *bufio.Writer) {
	_, _ = w.WriteString("$-1\r\n")
	_ = w.Flush()
}

func (s *mockRESPServer) handleConn(conn net.Conn) {
	defer conn.Close()
	r := bufio.NewReader(conn)
	w := bufio.NewWriter(conn)
	authPass := ""
	authed := len(s.allowedPasses) == 0

	for {
		args, err := readRESPArray(r)
		if err != nil {
			return
		}
		if len(args) == 0 {
			continue
		}
		cmd := strings.ToUpper(args[0])

		s.mu.Lock()
		s.cmds = append(s.cmds, recordedCmd{
			authPass: authPass,
			args:     append([]string(nil), args...),
			at:       time.Now(),
		})
		cb := s.onCmd
		s.mu.Unlock()
		if cb != nil {
			cb(cmd, args)
		}

		if cmd == "AUTH" {
			if len(args) < 2 {
				writeError(w, "ERR wrong number of arguments for 'auth' command")
				continue
			}
			pass := args[len(args)-1]
			if s.allowedPasses[pass] {
				authPass = pass
				authed = true
				writeSimple(w, "OK")
			} else {
				writeError(w, "ERR invalid password")
			}
			continue
		}
		if !authed {
			writeError(w, "NOAUTH Authentication required.")
			continue
		}

		switch cmd {
		case "PING":
			writeSimple(w, "PONG")
		case "SELECT":
			writeSimple(w, "OK")
		case "INFO":
			sec := "default"
			if len(args) >= 2 {
				sec = strings.ToLower(args[1])
			}
			s.mu.Lock()
			body := s.infoSections[sec]
			s.mu.Unlock()
			writeBulk(w, body)
		case "GET":
			if len(args) < 2 {
				writeError(w, "ERR wrong number of arguments")
				continue
			}
			s.mu.Lock()
			val, ok := s.kv[args[1]]
			s.mu.Unlock()
			if !ok {
				writeNullBulk(w)
			} else {
				writeBulk(w, val)
			}
		case "SET":
			if len(args) < 3 {
				writeError(w, "ERR wrong number of arguments")
				continue
			}
			s.mu.Lock()
			s.kv[args[1]] = args[2]
			s.mu.Unlock()
			writeSimple(w, "OK")
		case "CONFIG":
			if len(args) >= 2 && strings.ToUpper(args[1]) == "REWRITE" {
				s.mu.Lock()
				rewErr := s.configRewErr
				s.mu.Unlock()
				if rewErr != nil {
					writeError(w, rewErr.Error())
				} else {
					writeSimple(w, "OK")
				}
			} else {
				writeSimple(w, "OK")
			}
		case "SLAVEOF":
			writeSimple(w, "OK")
		case "ADMIN":
			if len(args) >= 4 && strings.ToUpper(args[1]) == "CHANGE" {
				s.mu.Lock()
				fn := s.adminChangeFn
				adminPass := s.adminPass
				s.mu.Unlock()
				if adminPass != "" && authPass != adminPass {
					writeError(w, "ERR no permission for admin command")
					continue
				}
				if fn != nil {
					rsp, err := fn(authPass, args[2], args[3])
					if err != nil {
						writeError(w, err.Error())
					} else {
						writeSimple(w, rsp)
					}
				} else {
					writeSimple(w, "OK")
				}
			} else {
				writeError(w, "ERR unknown admin subcommand")
			}
		default:
			writeError(w, "ERR unknown command '"+args[0]+"'")
		}
	}
}

func (s *mockRESPServer) recordedCommands() []recordedCmd {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := make([]recordedCmd, len(s.cmds))
	copy(out, s.cmds)
	return out
}

func (s *mockRESPServer) hasCmdPrefix(parts ...string) bool {
	for _, c := range s.recordedCommands() {
		if len(c.args) < len(parts) {
			continue
		}
		match := true
		for i, p := range parts {
			if !strings.EqualFold(c.args[i], p) {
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
	oldWait := slaveOfNoOneWaitDuration
	oldRetry := predixyAdminChangeRetryInterval
	slaveOfNoOneWaitDuration = 0
	predixyAdminChangeRetryInterval = 5 * time.Millisecond
	t.Cleanup(func() {
		slaveOfNoOneWaitDuration = oldWait
		predixyAdminChangeRetryInterval = oldRetry
	})
}

func makePredixyInfoServers(entries ...string) string {
	var b strings.Builder
	for _, e := range entries {
		b.WriteString(e)
		b.WriteString("\n\n")
	}
	return b.String()
}

func TestRedisSwitchInitSupportsPredixyTendisplusInstance(t *testing.T) {
	payload := SwitchParam{
		ClusterMeta: ClusterInfo{
			BkBizID:            100,
			ImmuteDomain:       "predixy-tp-inst.test.db",
			ClusterType:        consts.TendisTypePredixyTendisplusInstance,
			MajorVersion:       "Tendisplus-3.1",
			ProxyStatusSet:     map[string]string{"1.1.1.1:50000": "running"},
			RedisMasterSet:     []string{"1.1.1.1:30000 0-209999"},
			ProxyPassword:      "proxy-pass",
			ProxyAdminPassword: "proxy-admin-pass",
			StoragePassword:    "storage-pass",
		},
		SwitchRelation: []InstanceSwitchParam{
			{
				MasterInfo: InstanceParam{IP: "1.1.1.1", Port: 30000},
				SlaveInfo:  InstanceParam{IP: "2.2.2.2", Port: 30000},
			},
		},
		SyncCondition: SwitchSyncCheckParam{
			IsCheckSync:              true,
			MaxSlaveMasterDiffTime:   61,
			MaxSlaveLastIOSecondsAgo: 100,
			CanWriteBeforeSwitch:     true,
			InstanceSyncType:         "ms",
		},
	}
	raw, err := json.Marshal(payload)
	if err != nil {
		t.Fatalf("marshal payload failed: %v", err)
	}

	rtPre := newAtomredisTestRuntime()
	rtPre.PayloadDecoded = string(raw)
	precheck := NewRedisSwitchPreCheck().(*RedisSwitchPreCheck)
	if err := precheck.Init(rtPre); err != nil {
		t.Fatalf("RedisSwitchPreCheck.Init should support PredixyTendisplusInstance, got: %v", err)
	}
	if precheck.params.ClusterMeta.ProxyAdminPassword != "proxy-admin-pass" {
		t.Fatalf("expected ProxyAdminPassword decoded, got %q", precheck.params.ClusterMeta.ProxyAdminPassword)
	}

	rtSw := newAtomredisTestRuntime()
	rtSw.PayloadDecoded = string(raw)
	rtSw.UID = filepath.Join(t.TempDir(), "uid")
	rtSw.RootID = "root"
	sw := NewRedisSwitch().(*RedisSwitch)
	if err := sw.Init(rtSw); err != nil {
		t.Fatalf("RedisSwitch.Init should support PredixyTendisplusInstance, got: %v", err)
	}
	if sw.params.ClusterMeta.ProxyAdminPassword != "proxy-admin-pass" {
		t.Fatalf("expected ProxyAdminPassword decoded, got %q", sw.params.ClusterMeta.ProxyAdminPassword)
	}
}

func TestRedisSwitchPreCheckPredixyTendisplusInstance(t *testing.T) {
	const (
		proxyPass      = "proxy-user-pwd"
		proxyAdminPass = "proxy-admin-pwd"
		storagePass    = "storage-pwd"
	)

	newBaseFixture := func(t *testing.T) (proxy1, proxy2, oldMaster, newMaster *mockRESPServer, param SwitchParam) {
		oldMaster = startMockRESPServer(t, []string{storagePass}, "")
		newMaster = startMockRESPServer(t, []string{storagePass}, "")
		// TendisPlus dbmon 不写 0:dbsize，仅写 <oldMaster>:time
		newMaster.kv[fmt.Sprintf("%s:time", oldMaster.addr)] = strconv.FormatInt(time.Now().Unix(), 10)
		newMaster.infoSections["replication"] = fmt.Sprintf(
			"role:slave\r\nmaster_host:%s\r\nmaster_port:%d\r\nmaster_link_status:up\r\nmaster_last_io_seconds_ago:1\r\n",
			oldMaster.ip, oldMaster.port,
		)

		serversInfo := makePredixyInfoServers(
			fmt.Sprintf("Server:%s\nRole:unknown\nCurrentIsFail:0\nSlots:0-209999", oldMaster.addr),
			"Server:2.2.2.2:30001\nRole:unknown\nCurrentIsFail:0\nSlots:210000-419999",
		)
		proxy1 = startMockRESPServer(t, []string{proxyPass, proxyAdminPass}, proxyAdminPass)
		proxy1.infoSections["servers"] = serversInfo
		proxy2 = startMockRESPServer(t, []string{proxyPass, proxyAdminPass}, proxyAdminPass)
		proxy2.infoSections["servers"] = serversInfo

		param = SwitchParam{
			ClusterMeta: ClusterInfo{
				BkBizID:      100,
				ImmuteDomain: "predixy-tp-inst.test.db",
				ClusterType:  consts.TendisTypePredixyTendisplusInstance,
				MajorVersion: "Tendisplus-3.1",
				ProxyStatusSet: map[string]string{
					proxy1.addr: "running",
					proxy2.addr: "running",
				},
				RedisMasterSet:     []string{oldMaster.addr + " 0-209999"},
				ProxyPassword:      proxyPass,
				ProxyAdminPassword: proxyAdminPass,
				StoragePassword:    storagePass,
			},
			SwitchRelation: []InstanceSwitchParam{
				{
					MasterInfo: InstanceParam{IP: oldMaster.ip, Port: oldMaster.port},
					SlaveInfo:  InstanceParam{IP: newMaster.ip, Port: newMaster.port},
				},
			},
			SyncCondition: SwitchSyncCheckParam{
				IsCheckSync:              true,
				MaxSlaveMasterDiffTime:   61,
				MaxSlaveLastIOSecondsAgo: 100,
				CanWriteBeforeSwitch:     true,
				InstanceSyncType:         "ms",
			},
		}
		return
	}

	runPrecheck := func(t *testing.T, p SwitchParam) error {
		raw, _ := json.Marshal(p)
		rt := newAtomredisTestRuntime()
		rt.PayloadDecoded = string(raw)
		job := NewRedisSwitchPreCheck().(*RedisSwitchPreCheck)
		if err := job.Init(rt); err != nil {
			t.Fatalf("Init failed: %v", err)
		}
		return job.Run()
	}

	t.Run("consistent running proxies and healthy slave pass without 0:dbsize or CLUSTER NODES", func(t *testing.T) {
		_, _, oldMaster, newMaster, param := newBaseFixture(t)
		if err := runPrecheck(t, param); err != nil {
			t.Fatalf("expected precheck to succeed, got: %v", err)
		}
		if oldMaster.hasCmdPrefix("CLUSTER") || newMaster.hasCmdPrefix("CLUSTER") {
			t.Fatalf("CLUSTER commands must not be executed for PredixyTendisplusInstance")
		}
		if newMaster.hasCmdPrefix("GET", fmt.Sprintf("%s:0:dbsize", oldMaster.addr)) {
			t.Fatalf("0:dbsize must be skipped for PredixyTendisplusInstance")
		}
	})

	t.Run("missing proxy_admin_pass fails precheck", func(t *testing.T) {
		_, _, _, _, param := newBaseFixture(t)
		param.ClusterMeta.ProxyAdminPassword = ""
		err := runPrecheck(t, param)
		if err == nil || !strings.Contains(err.Error(), "proxy_admin_pass is empty") {
			t.Fatalf("expected empty proxy_admin_pass error, got: %v", err)
		}
	})

	t.Run("invalid proxy_admin_pass rejected by running proxy fails precheck", func(t *testing.T) {
		_, _, _, _, param := newBaseFixture(t)
		param.ClusterMeta.ProxyAdminPassword = "wrong-admin-password"
		err := runPrecheck(t, param)
		if err == nil || !strings.Contains(err.Error(), "predixy admin login failed") {
			t.Fatalf("expected predixy admin login failure, got: %v", err)
		}
	})

	t.Run("divergent running proxies fail consistency check", func(t *testing.T) {
		_, proxy2, _, _, param := newBaseFixture(t)
		proxy2.infoSections["servers"] = makePredixyInfoServers(
			"Server:3.3.3.3:30000\nRole:unknown\nCurrentIsFail:0\nSlots:0-209999",
			"Server:2.2.2.2:30001\nRole:unknown\nCurrentIsFail:0\nSlots:210000-419999",
		)
		err := runPrecheck(t, param)
		if err == nil || !strings.Contains(err.Error(), "predixy(running) backends md5") {
			t.Fatalf("expected divergent predixy md5 error, got: %v", err)
		}
	})

	t.Run("non-running proxy login failure is tolerated", func(t *testing.T) {
		_, proxy2, _, _, param := newBaseFixture(t)
		proxy2.allowedPasses = map[string]bool{"other-pass": true}
		param.ClusterMeta.ProxyStatusSet[proxy2.addr] = "unavailable"
		if err := runPrecheck(t, param); err != nil {
			t.Fatalf("expected non-running proxy failure to be tolerated, got: %v", err)
		}
	})
}

func TestRedisSwitchPredixyTendisplusInstanceRun(t *testing.T) {
	fastSwitchTimers(t)
	const (
		proxyPass      = "proxy-user-pwd"
		proxyAdminPass = "proxy-admin-pwd"
		storagePass    = "storage-pwd"
	)

	newSwitchJob := func(t *testing.T, p SwitchParam) *RedisSwitch {
		raw, _ := json.Marshal(p)
		rt := newAtomredisTestRuntime()
		rt.PayloadDecoded = string(raw)
		rt.UID = filepath.Join(t.TempDir(), "switch")
		rt.RootID = "root"
		job := NewRedisSwitch().(*RedisSwitch)
		if err := job.Init(rt); err != nil {
			t.Fatalf("RedisSwitch.Init failed: %v", err)
		}
		return job
	}

	t.Run("ADMIN CHANGE with admin pass then CONFIG REWRITE then SLAVEOF NO ONE", func(t *testing.T) {
		oldMaster := startMockRESPServer(t, []string{storagePass}, "")
		newMaster := startMockRESPServer(t, []string{storagePass}, "")

		var eventMu sync.Mutex
		var events []string
		recordEvent := func(ev string) {
			eventMu.Lock()
			events = append(events, ev)
			eventMu.Unlock()
		}

		newMaster.onCmd = func(name string, args []string) {
			if name == "CONFIG" && len(args) >= 3 && strings.EqualFold(args[1], "SET") && strings.EqualFold(args[2], "slave-read-only") {
				recordEvent("slave:enable-write")
			}
			if name == "SLAVEOF" {
				recordEvent("slave:slaveof-no-one")
			}
		}

		makeProxy := func(label string) *mockRESPServer {
			p := startMockRESPServer(t, []string{proxyPass, proxyAdminPass}, proxyAdminPass)
			p.infoSections["servers"] = makePredixyInfoServers(
				fmt.Sprintf("Server:%s\nCurrentIsFail:0\nSlots:0-209999", oldMaster.addr),
			)
			p.adminChangeFn = func(authPass, from, to string) (string, error) {
				if authPass != proxyAdminPass {
					return "", fmt.Errorf("ERR wrong auth pass")
				}
				if from != oldMaster.addr || to != newMaster.addr {
					return "", fmt.Errorf("ERR unexpected from=%s to=%s", from, to)
				}
				recordEvent(label + ":admin-change")
				return "OK", nil
			}
			p.onCmd = func(name string, args []string) {
				if name == "CONFIG" && len(args) >= 2 && strings.EqualFold(args[1], "REWRITE") {
					recordEvent(label + ":config-rewrite")
				}
			}
			return p
		}
		proxy1 := makeProxy("p1")
		proxy2 := makeProxy("p2")

		param := SwitchParam{
			ClusterMeta: ClusterInfo{
				BkBizID:            100,
				ImmuteDomain:       "predixy-tp-inst.test.db",
				ClusterType:        consts.TendisTypePredixyTendisplusInstance,
				ProxyStatusSet:     map[string]string{proxy1.addr: "running", proxy2.addr: "running"},
				RedisMasterSet:     []string{oldMaster.addr + " 0-209999"},
				ProxyPassword:      proxyPass,
				ProxyAdminPassword: proxyAdminPass,
				StoragePassword:    storagePass,
			},
			SwitchRelation: []InstanceSwitchParam{
				{
					MasterInfo: InstanceParam{IP: oldMaster.ip, Port: oldMaster.port},
					SlaveInfo:  InstanceParam{IP: newMaster.ip, Port: newMaster.port},
				},
			},
			SyncCondition: SwitchSyncCheckParam{CanWriteBeforeSwitch: true},
		}

		job := newSwitchJob(t, param)
		if err := job.Run(); err != nil {
			t.Fatalf("expected switch to succeed, got: %v", err)
		}

		if !proxy1.hasCmdPrefix("ADMIN", "CHANGE", oldMaster.addr, newMaster.addr) ||
			!proxy2.hasCmdPrefix("ADMIN", "CHANGE", oldMaster.addr, newMaster.addr) {
			t.Fatalf("both running proxies must execute ADMIN CHANGE")
		}
		if !proxy1.hasCmdPrefix("CONFIG", "REWRITE") || !proxy2.hasCmdPrefix("CONFIG", "REWRITE") {
			t.Fatalf("both running proxies must attempt CONFIG REWRITE")
		}
		if !newMaster.hasCmdPrefix("CONFIG", "SET", "slave-read-only", "no") {
			t.Fatalf("target slave must enable write before switch")
		}
		if !newMaster.hasCmdPrefix("SLAVEOF", "No", "oNE") || !newMaster.hasCmdPrefix("CONFIG", "REWRITE") {
			t.Fatalf("target slave must execute SLAVEOF NO ONE and CONFIG REWRITE")
		}

		idxEnable, idxP1Change, idxP2Change, idxSlaveOf := -1, -1, -1, -1
		for i, ev := range events {
			switch ev {
			case "slave:enable-write":
				idxEnable = i
			case "p1:admin-change":
				idxP1Change = i
			case "p2:admin-change":
				idxP2Change = i
			case "slave:slaveof-no-one":
				idxSlaveOf = i
			}
		}
		if idxEnable < 0 || idxP1Change < 0 || idxP2Change < 0 || idxSlaveOf < 0 {
			t.Fatalf("missing expected lifecycle events: %v", events)
		}
		if !(idxEnable < idxP1Change && idxEnable < idxP2Change && idxP1Change < idxSlaveOf && idxP2Change < idxSlaveOf) {
			t.Fatalf("unexpected switch ordering: %v", events)
		}
		if !job.SwitchFeild[oldMaster.addr].Target.IsSwitched {
			t.Fatalf("expected SwitchFeild[%s].Target.IsSwitched == true", oldMaster.addr)
		}
	})

	t.Run("running proxy failure aborts SLAVEOF NO ONE", func(t *testing.T) {
		oldMaster := startMockRESPServer(t, []string{storagePass}, "")
		newMaster := startMockRESPServer(t, []string{storagePass}, "")

		proxy1 := startMockRESPServer(t, []string{proxyPass, proxyAdminPass}, proxyAdminPass)
		proxy1.infoSections["servers"] = makePredixyInfoServers(
			fmt.Sprintf("Server:%s\nCurrentIsFail:0\nSlots:0-209999", oldMaster.addr),
		)

		proxy2 := startMockRESPServer(t, []string{proxyPass, proxyAdminPass}, proxyAdminPass)
		proxy2.infoSections["servers"] = makePredixyInfoServers(
			fmt.Sprintf("Server:%s\nCurrentIsFail:0\nSlots:0-209999", oldMaster.addr),
		)
		proxy2.adminChangeFn = func(authPass, from, to string) (string, error) {
			return "", fmt.Errorf("ERR target server unreachable")
		}

		param := SwitchParam{
			ClusterMeta: ClusterInfo{
				BkBizID:            100,
				ImmuteDomain:       "predixy-tp-inst.test.db",
				ClusterType:        consts.TendisTypePredixyTendisplusInstance,
				ProxyStatusSet:     map[string]string{proxy1.addr: "running", proxy2.addr: "running"},
				RedisMasterSet:     []string{oldMaster.addr + " 0-209999"},
				ProxyPassword:      proxyPass,
				ProxyAdminPassword: proxyAdminPass,
				StoragePassword:    storagePass,
			},
			SwitchRelation: []InstanceSwitchParam{
				{
					MasterInfo: InstanceParam{IP: oldMaster.ip, Port: oldMaster.port},
					SlaveInfo:  InstanceParam{IP: newMaster.ip, Port: newMaster.port},
				},
			},
		}

		job := newSwitchJob(t, param)
		err := job.Run()
		if err == nil {
			t.Fatalf("expected switch to fail when a running proxy fails ADMIN CHANGE")
		}
		if newMaster.hasCmdPrefix("SLAVEOF") {
			t.Fatalf("SLAVEOF NO ONE must NOT be executed when a running proxy fails")
		}
		if job.SwitchFeild[oldMaster.addr].Target.IsSwitched {
			t.Fatalf("expected IsSwitched == false after failed switch")
		}
	})

	t.Run("non-running proxy failure is tolerated and promotion completes", func(t *testing.T) {
		oldMaster := startMockRESPServer(t, []string{storagePass}, "")
		newMaster := startMockRESPServer(t, []string{storagePass}, "")

		proxyRunning := startMockRESPServer(t, []string{proxyPass, proxyAdminPass}, proxyAdminPass)
		proxyRunning.infoSections["servers"] = makePredixyInfoServers(
			fmt.Sprintf("Server:%s\nCurrentIsFail:0\nSlots:0-209999", oldMaster.addr),
		)

		proxyUnavailable := startMockRESPServer(t, []string{proxyPass, proxyAdminPass}, proxyAdminPass)
		proxyUnavailable.infoSections["servers"] = makePredixyInfoServers(
			fmt.Sprintf("Server:%s\nCurrentIsFail:0\nSlots:0-209999", oldMaster.addr),
		)
		proxyUnavailable.adminChangeFn = func(authPass, from, to string) (string, error) {
			return "", fmt.Errorf("ERR proxy unavailable")
		}

		param := SwitchParam{
			ClusterMeta: ClusterInfo{
				BkBizID:            100,
				ImmuteDomain:       "predixy-tp-inst.test.db",
				ClusterType:        consts.TendisTypePredixyTendisplusInstance,
				ProxyStatusSet:     map[string]string{proxyRunning.addr: "running", proxyUnavailable.addr: "unavailable"},
				RedisMasterSet:     []string{oldMaster.addr + " 0-209999"},
				ProxyPassword:      proxyPass,
				ProxyAdminPassword: proxyAdminPass,
				StoragePassword:    storagePass,
			},
			SwitchRelation: []InstanceSwitchParam{
				{
					MasterInfo: InstanceParam{IP: oldMaster.ip, Port: oldMaster.port},
					SlaveInfo:  InstanceParam{IP: newMaster.ip, Port: newMaster.port},
				},
			},
		}

		job := newSwitchJob(t, param)
		if err := job.Run(); err != nil {
			t.Fatalf("expected unavailable proxy failure to be tolerated, got: %v", err)
		}
		if !newMaster.hasCmdPrefix("SLAVEOF", "No", "oNE") {
			t.Fatalf("target slave must be promoted when all running proxies succeed")
		}
	})

	t.Run("retry idempotent when INFO Servers already reflects new master and CONFIG REWRITE error is ignored", func(t *testing.T) {
		oldMaster := startMockRESPServer(t, []string{storagePass}, "")
		newMaster := startMockRESPServer(t, []string{storagePass}, "")

		proxyAlreadySwitched := startMockRESPServer(t, []string{proxyPass, proxyAdminPass}, proxyAdminPass)
		proxyAlreadySwitched.infoSections["servers"] = makePredixyInfoServers(
			fmt.Sprintf("Server:%s\nCurrentIsFail:0\nSlots:0-209999", newMaster.addr),
		)
		proxyAlreadySwitched.adminChangeFn = func(authPass, from, to string) (string, error) {
			return "", fmt.Errorf("ERR old server %s not found", from)
		}
		proxyAlreadySwitched.configRewErr = fmt.Errorf("ERR config rewrite disabled")

		param := SwitchParam{
			ClusterMeta: ClusterInfo{
				BkBizID:            100,
				ImmuteDomain:       "predixy-tp-inst.test.db",
				ClusterType:        consts.TendisTypePredixyTendisplusInstance,
				ProxyStatusSet:     map[string]string{proxyAlreadySwitched.addr: "running"},
				RedisMasterSet:     []string{oldMaster.addr + " 0-209999"},
				ProxyPassword:      proxyPass,
				ProxyAdminPassword: proxyAdminPass,
				StoragePassword:    storagePass,
			},
			SwitchRelation: []InstanceSwitchParam{
				{
					MasterInfo: InstanceParam{IP: oldMaster.ip, Port: oldMaster.port},
					SlaveInfo:  InstanceParam{IP: newMaster.ip, Port: newMaster.port},
				},
			},
		}

		job := newSwitchJob(t, param)
		if err := job.Run(); err != nil {
			t.Fatalf("expected idempotent retry success, got: %v", err)
		}
		if !proxyAlreadySwitched.hasCmdPrefix("CONFIG", "REWRITE") {
			t.Fatalf("expected best-effort CONFIG REWRITE attempt even on idempotent hit")
		}
		if !newMaster.hasCmdPrefix("SLAVEOF", "No", "oNE") {
			t.Fatalf("target slave must execute SLAVEOF NO ONE after idempotent proxy switch")
		}
	})
}
