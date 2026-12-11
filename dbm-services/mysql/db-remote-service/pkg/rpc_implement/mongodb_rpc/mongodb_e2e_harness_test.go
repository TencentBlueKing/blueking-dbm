//go:build e2e

package mongodb_rpc

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"dbm-services/mysql/db-remote-service/pkg/config"

	"github.com/gin-gonic/gin"
	"github.com/spf13/viper"
	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
	"go.mongodb.org/mongo-driver/mongo/readpref"
)

const (
	e2eAdminUser     = "dba"
	e2eAdminPassword = "DbaE2EPass1"
	e2eWebUser       = "_webconsoleuser"
	e2eWebPassword   = "WebconsoleE2E#Pass1"
	e2eSpecialPass   = "Sp3c!al@:/?#%Pass"
	e2eTestDB        = "e2eweb"
	e2eTestColl      = "items"
	e2eTestDocID     = "doc1"
	e2eTestDocValue  = "hello-e2e"
	e2eOAUser        = "e2euser"
)

type e2eBins struct {
	dir     string
	mongod  string
	mongos  string
	mongosh string
	mongo   string
	version string
}

type e2eProc struct {
	cmd *exec.Cmd
	log string
}

type e2eCluster struct {
	bins       e2eBins
	kind       string
	setName    string
	primary    string
	backup     string
	mongosAddr string
	procs      []*e2eProc
	version    string
}

var (
	e2eServerOnce sync.Once
	e2eServerURL  string
	e2eServerErr  error
)

func TestMain(m *testing.M) {
	gin.SetMode(gin.TestMode)
	code := m.Run()
	os.Exit(code)
}

func findExecutable(path string) bool {
	info, err := os.Stat(path)
	return err == nil && !info.IsDir() && info.Mode()&0111 != 0
}

func lookBin(name string) string {
	if p, err := exec.LookPath(name); err == nil {
		return p
	}
	return ""
}

func resolveE2EBins(t *testing.T) e2eBins {
	t.Helper()

	var mongod string
	if dir := os.Getenv("MONGO_E2E_BIN_DIR"); dir != "" {
		cand := filepath.Join(dir, "mongod")
		if findExecutable(cand) {
			mongod = cand
		}
	}
	if mongod == "" {
		mongod = lookBin("mongod")
	}
	if mongod == "" {
		for _, dir := range []string{"/usr/local/mongodb/bin", "/data2/mongodb/bin"} {
			cand := filepath.Join(dir, "mongod")
			if findExecutable(cand) {
				mongod = cand
				break
			}
		}
	}
	if mongod == "" {
		t.Skip("mongod not found; set MONGO_E2E_BIN_DIR or install MongoDB binaries")
	}

	dir := filepath.Dir(mongod)
	pick := func(name string) string {
		cand := filepath.Join(dir, name)
		if findExecutable(cand) {
			return cand
		}
		return lookBin(name)
	}
	bins := e2eBins{
		dir:     dir,
		mongod:  mongod,
		mongos:  pick("mongos"),
		mongosh: pick("mongosh"),
		mongo:   pick("mongo"),
	}
	if bins.mongosh == "" {
		// mongosh may live beside another install; keep searching common dirs.
		for _, d := range []string{"/usr/local/mongodb/bin", "/data2/mongodb/bin"} {
			cand := filepath.Join(d, "mongosh")
			if findExecutable(cand) {
				bins.mongosh = cand
				break
			}
		}
	}
	if bins.mongo == "" {
		for _, d := range []string{"/usr/local/mongodb/bin", "/data2/mongodb/bin"} {
			cand := filepath.Join(d, "mongo")
			if findExecutable(cand) {
				bins.mongo = cand
				break
			}
		}
	}
	bins.version = mongodVersion(t, bins.mongod)
	return bins
}

func mongodVersion(t *testing.T, mongod string) string {
	t.Helper()
	out, err := exec.Command(mongod, "--version").CombinedOutput()
	if err != nil {
		t.Fatalf("mongod --version: %v\n%s", err, out)
	}
	// "db version v6.0.24"
	for _, line := range strings.Split(string(out), "\n") {
		line = strings.TrimSpace(line)
		if strings.HasPrefix(line, "db version v") {
			return strings.TrimPrefix(line, "db version v")
		}
	}
	t.Fatalf("cannot parse mongod version from:\n%s", out)
	return ""
}

func prependPATH(t *testing.T, bins e2eBins) {
	t.Helper()
	dirs := []string{bins.dir}
	if bins.mongosh != "" {
		dirs = append(dirs, filepath.Dir(bins.mongosh))
	}
	if bins.mongo != "" {
		dirs = append(dirs, filepath.Dir(bins.mongo))
	}
	t.Setenv("PATH", strings.Join(dirs, string(os.PathListSeparator))+string(os.PathListSeparator)+os.Getenv("PATH"))
}

func ensureE2EServer(t *testing.T) string {
	t.Helper()
	e2eServerOnce.Do(func() {
		logDir, err := os.MkdirTemp("", "mongo-webconsole-e2e-log-*")
		if err != nil {
			e2eServerErr = err
			return
		}
		viper.Set("log_console", false)
		viper.Set("log_json", true)
		viper.Set("log_debug", true)
		viper.Set("log_source", true)
		viper.Set("log_file_dir", logDir)
		config.InitConfig()

		r := gin.New()
		r.POST("/mongodb/rpc", NewMongoRPCEmbed().DoCommand)
		srv := httptest.NewServer(r)
		e2eServerURL = srv.URL
	})
	if e2eServerErr != nil {
		t.Fatalf("start e2e http server: %v", e2eServerErr)
	}
	return e2eServerURL
}

func freePort(t *testing.T) int {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("allocate port: %v", err)
	}
	port := ln.Addr().(*net.TCPAddr).Port
	_ = ln.Close()
	return port
}

func waitTCP(t *testing.T, addr string, timeout time.Duration, proc *e2eProc) {
	t.Helper()
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		if proc != nil && proc.cmd.ProcessState != nil {
			t.Fatalf("%s exited before listening on %s\n%s", proc.cmd.Path, addr, readLog(proc.log))
		}
		conn, err := net.DialTimeout("tcp", addr, 200*time.Millisecond)
		if err == nil {
			_ = conn.Close()
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
	logText := ""
	if proc != nil {
		logText = readLog(proc.log)
	}
	t.Fatalf("timeout waiting for %s\n%s", addr, logText)
}

func readLog(path string) string {
	b, err := os.ReadFile(path)
	if err != nil {
		return err.Error()
	}
	if len(b) > 8000 {
		return string(b[len(b)-8000:])
	}
	return string(b)
}

func writeKeyFile(t *testing.T, dir string) string {
	t.Helper()
	path := filepath.Join(dir, "keyfile")
	if err := os.WriteFile(path, []byte("mongoWebconsoleE2EKeyFile0123456789\n"), 0600); err != nil {
		t.Fatalf("write keyFile: %v", err)
	}
	return path
}

func startMongoProc(t *testing.T, bin string, args []string, logPath string) *e2eProc {
	t.Helper()
	cmd := exec.Command(bin, args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err := cmd.Start(); err != nil {
		t.Fatalf("start %s: %v", bin, err)
	}
	proc := &e2eProc{cmd: cmd, log: logPath}
	t.Cleanup(func() { stopMongoProc(proc) })
	return proc
}

func stopMongoProc(proc *e2eProc) {
	if proc == nil || proc.cmd == nil || proc.cmd.Process == nil {
		return
	}
	pid := proc.cmd.Process.Pid
	_ = syscall.Kill(-pid, syscall.SIGTERM)
	done := make(chan struct{})
	go func() {
		_ = proc.cmd.Wait()
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(8 * time.Second):
		_ = syscall.Kill(-pid, syscall.SIGKILL)
		select {
		case <-done:
		case <-time.After(3 * time.Second):
		}
	}
}

func startMongod(t *testing.T, bins e2eBins, dir, name string, port int, extra ...string) (string, *e2eProc) {
	t.Helper()
	dbpath := filepath.Join(dir, name)
	if err := os.MkdirAll(dbpath, 0755); err != nil {
		t.Fatalf("mkdir dbpath: %v", err)
	}
	logPath := filepath.Join(dbpath, "mongod.log")
	args := []string{
		"--port", fmt.Sprintf("%d", port),
		"--dbpath", dbpath,
		"--bind_ip", "127.0.0.1",
		"--logpath", logPath,
		"--wiredTigerCacheSizeGB", "0.25",
	}
	args = append(args, extra...)
	proc := startMongoProc(t, bins.mongod, args, logPath)
	addr := fmt.Sprintf("127.0.0.1:%d", port)
	waitTCP(t, addr, 30*time.Second, proc)
	return addr, proc
}

func mongoClient(t *testing.T, uri string) *mongo.Client {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	cli, err := mongo.Connect(ctx, options.Client().ApplyURI(uri))
	if err != nil {
		t.Fatalf("mongo connect %s: %v", uri, err)
	}
	t.Cleanup(func() {
		cctx, ccancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer ccancel()
		_ = cli.Disconnect(cctx)
	})
	if err := cli.Ping(ctx, readpref.Primary()); err != nil {
		// Secondary ping may need a different preference; caller can ignore by using admin commands.
		if err2 := cli.Ping(ctx, readpref.Nearest()); err2 != nil {
			t.Fatalf("mongo ping %s: %v / %v", uri, err, err2)
		}
	}
	return cli
}

func localhostURI(addr string) string {
	return fmt.Sprintf("mongodb://%s/?directConnection=true", addr)
}

func authURI(user, password, addr, authDB string) string {
	return fmt.Sprintf("mongodb://%s:%s@%s/%s?authSource=admin&directConnection=true",
		user, EncodeURIComponent(password), addr, authDB)
}

func waitPrimary(t *testing.T, addr string, timeout time.Duration) {
	t.Helper()
	deadline := time.Now().Add(timeout)
	var last error
	for time.Now().Before(deadline) {
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		cli, err := mongo.Connect(ctx, options.Client().ApplyURI(localhostURI(addr)).SetDirect(true))
		if err != nil {
			cancel()
			last = err
			time.Sleep(200 * time.Millisecond)
			continue
		}
		var hello bson.M
		err = cli.Database("admin").RunCommand(ctx, bson.D{{Key: "hello", Value: 1}}).Decode(&hello)
		if err != nil {
			err = cli.Database("admin").RunCommand(ctx, bson.D{{Key: "isMaster", Value: 1}}).Decode(&hello)
		}
		_ = cli.Disconnect(ctx)
		cancel()
		if err == nil {
			if writable, ok := hello["isWritablePrimary"].(bool); ok && writable {
				return
			}
			if ismaster, ok := hello["ismaster"].(bool); ok && ismaster {
				return
			}
			last = fmt.Errorf("not primary yet: %v", hello)
		} else {
			last = err
		}
		time.Sleep(250 * time.Millisecond)
	}
	t.Fatalf("timeout waiting for primary on %s: %v", addr, last)
}

func waitAnyPrimary(t *testing.T, addrs []string, timeout time.Duration) string {
	t.Helper()
	deadline := time.Now().Add(timeout)
	var last error
	for time.Now().Before(deadline) {
		for _, addr := range addrs {
			ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
			cli, err := mongo.Connect(ctx, options.Client().ApplyURI(localhostURI(addr)).SetDirect(true))
			if err != nil {
				cancel()
				last = err
				continue
			}
			var hello bson.M
			err = cli.Database("admin").RunCommand(ctx, bson.D{{Key: "hello", Value: 1}}).Decode(&hello)
			if err != nil {
				err = cli.Database("admin").RunCommand(ctx, bson.D{{Key: "isMaster", Value: 1}}).Decode(&hello)
			}
			_ = cli.Disconnect(ctx)
			cancel()
			if err != nil {
				last = err
				continue
			}
			if writable, ok := hello["isWritablePrimary"].(bool); ok && writable {
				return addr
			}
			if ismaster, ok := hello["ismaster"].(bool); ok && ismaster {
				return addr
			}
		}
		time.Sleep(250 * time.Millisecond)
	}
	t.Fatalf("timeout waiting for primary among %v: %v", addrs, last)
	return ""
}

func runAdmin(t *testing.T, cli *mongo.Client, dbName string, cmd bson.D) bson.M {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	var out bson.M
	if err := cli.Database(dbName).RunCommand(ctx, cmd).Decode(&out); err != nil {
		t.Fatalf("command %v on %s: %v", cmd, dbName, err)
	}
	return out
}

func createDBA(t *testing.T, addr string) {
	t.Helper()
	cli := mongoClient(t, localhostURI(addr))
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	err := cli.Database("admin").RunCommand(ctx, bson.D{
		{Key: "createUser", Value: e2eAdminUser},
		{Key: "pwd", Value: e2eAdminPassword},
		{Key: "roles", Value: bson.A{"root"}},
	}).Err()
	if err != nil {
		t.Fatalf("create dba on %s: %v", addr, err)
	}
}

func seedTestData(t *testing.T, addr, password string) {
	t.Helper()
	cli := mongoClient(t, authURI(e2eAdminUser, e2eAdminPassword, addr, "admin"))
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	_, err := cli.Database(e2eTestDB).Collection(e2eTestColl).InsertOne(ctx, bson.M{
		"_id": e2eTestDocID,
		"v":   e2eTestDocValue,
		"pwd": password,
	})
	if err != nil {
		t.Fatalf("seed test data: %v", err)
	}
}

func waitReplicated(t *testing.T, addr string) {
	t.Helper()
	deadline := time.Now().Add(20 * time.Second)
	var last error
	for time.Now().Before(deadline) {
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		cli, err := mongo.Connect(ctx, options.Client().
			ApplyURI(authURI(e2eAdminUser, e2eAdminPassword, addr, "admin")).
			SetDirect(true).
			SetReadPreference(readpref.SecondaryPreferred()))
		if err != nil {
			cancel()
			last = err
			time.Sleep(200 * time.Millisecond)
			continue
		}
		n, err := cli.Database(e2eTestDB).Collection(e2eTestColl).CountDocuments(ctx, bson.M{"_id": e2eTestDocID})
		_ = cli.Disconnect(ctx)
		cancel()
		if err == nil && n == 1 {
			return
		}
		last = err
		time.Sleep(250 * time.Millisecond)
	}
	t.Fatalf("timeout waiting for replication to %s: %v", addr, last)
}

func startReplicaSet(t *testing.T, bins e2eBins) *e2eCluster {
	t.Helper()
	dir := t.TempDir()
	key := writeKeyFile(t, dir)
	setName := fmt.Sprintf("e2ers%d", time.Now().UnixNano()%1000000)

	var lastErr string
	for attempt := 0; attempt < 5; attempt++ {
		p1, p2 := freePort(t), freePort(t)
		a1, proc1 := startMongod(t, bins, dir, fmt.Sprintf("rs1-%d", attempt), p1,
			"--replSet", setName, "--keyFile", key)
		a2, proc2 := startMongod(t, bins, dir, fmt.Sprintf("rs2-%d", attempt), p2,
			"--replSet", setName, "--keyFile", key)

		cli := mongoClient(t, localhostURI(a1))
		ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		err := cli.Database("admin").RunCommand(ctx, bson.D{{Key: "replSetInitiate", Value: bson.D{
			{Key: "_id", Value: setName},
			{Key: "members", Value: bson.A{
				bson.D{{Key: "_id", Value: 0}, {Key: "host", Value: a1}, {Key: "priority", Value: 2}},
				bson.D{{Key: "_id", Value: 1}, {Key: "host", Value: a2}, {Key: "priority", Value: 0}, {Key: "hidden", Value: true}},
			}},
		}}}).Err()
		cancel()
		if err != nil {
			lastErr = err.Error()
			stopMongoProc(proc1)
			stopMongoProc(proc2)
			continue
		}
		primary := waitAnyPrimary(t, []string{a1, a2}, 30*time.Second)
		backup := a1
		if primary == a1 {
			backup = a2
		}
		createDBA(t, primary)
		seedTestData(t, primary, e2eWebPassword)
		waitReplicated(t, backup)
		return &e2eCluster{
			bins:    bins,
			kind:    ClusterTypeReplicaSet,
			setName: setName,
			primary: primary,
			backup:  backup,
			procs:   []*e2eProc{proc1, proc2},
			version: bins.version,
		}
	}
	t.Fatalf("failed to initiate replica set: %s", lastErr)
	return nil
}

func startShardedCluster(t *testing.T, bins e2eBins) *e2eCluster {
	t.Helper()
	if bins.mongos == "" {
		t.Skip("mongos not found")
	}
	dir := t.TempDir()
	key := writeKeyFile(t, dir)
	cfgName := fmt.Sprintf("e2ecfg%d", time.Now().UnixNano()%1000000)
	shardName := fmt.Sprintf("e2eshard%d", time.Now().UnixNano()%1000000)

	cfgPort1, cfgPort2 := freePort(t), freePort(t)
	cfgAddr, cfgProc := startMongod(t, bins, dir, "cfg1", cfgPort1,
		"--configsvr", "--replSet", cfgName, "--keyFile", key)
	cfgAddr2, cfgProc2 := startMongod(t, bins, dir, "cfg2", cfgPort2,
		"--configsvr", "--replSet", cfgName, "--keyFile", key)
	cli := mongoClient(t, localhostURI(cfgAddr))
	runAdmin(t, cli, "admin", bson.D{{Key: "replSetInitiate", Value: bson.D{
		{Key: "_id", Value: cfgName},
		{Key: "configsvr", Value: true},
		{Key: "members", Value: bson.A{
			bson.D{{Key: "_id", Value: 0}, {Key: "host", Value: cfgAddr}, {Key: "priority", Value: 2}},
			bson.D{{Key: "_id", Value: 1}, {Key: "host", Value: cfgAddr2}, {Key: "priority", Value: 1}},
		}},
	}}})
	cfgPrimary := waitAnyPrimary(t, []string{cfgAddr, cfgAddr2}, 30*time.Second)

	shardPort1, shardPort2 := freePort(t), freePort(t)
	shardAddr, shardProc := startMongod(t, bins, dir, "shard1", shardPort1,
		"--shardsvr", "--replSet", shardName, "--keyFile", key)
	shardAddr2, shardProc2 := startMongod(t, bins, dir, "shard2", shardPort2,
		"--shardsvr", "--replSet", shardName, "--keyFile", key)
	shardCli := mongoClient(t, localhostURI(shardAddr))
	runAdmin(t, shardCli, "admin", bson.D{{Key: "replSetInitiate", Value: bson.D{
		{Key: "_id", Value: shardName},
		{Key: "members", Value: bson.A{
			bson.D{{Key: "_id", Value: 0}, {Key: "host", Value: shardAddr}, {Key: "priority", Value: 2}},
			bson.D{{Key: "_id", Value: 1}, {Key: "host", Value: shardAddr2}, {Key: "priority", Value: 1}},
		}},
	}}})
	shardPrimary := waitAnyPrimary(t, []string{shardAddr, shardAddr2}, 30*time.Second)
	_ = cfgPrimary
	_ = shardPrimary

	mongosPort := freePort(t)
	mongosLog := filepath.Join(dir, "mongos.log")
	mongosProc := startMongoProc(t, bins.mongos, []string{
		"--configdb", cfgName + "/" + cfgAddr + "," + cfgAddr2,
		"--port", fmt.Sprintf("%d", mongosPort),
		"--bind_ip", "127.0.0.1",
		"--keyFile", key,
		"--logpath", mongosLog,
	}, mongosLog)
	mongosAddr := fmt.Sprintf("127.0.0.1:%d", mongosPort)
	waitTCP(t, mongosAddr, 30*time.Second, mongosProc)

	// Wait until mongos accepts commands, then add the shard before creating users.
	deadline := time.Now().Add(30 * time.Second)
	var last error
	added := false
	for time.Now().Before(deadline) {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		mcli, err := mongo.Connect(ctx, options.Client().ApplyURI(localhostURI(mongosAddr)))
		if err != nil {
			cancel()
			last = err
			time.Sleep(300 * time.Millisecond)
			continue
		}
		err = mcli.Database("admin").RunCommand(ctx, bson.D{
			{Key: "addShard", Value: shardName + "/" + shardAddr + "," + shardAddr2},
		}).Err()
		_ = mcli.Disconnect(ctx)
		cancel()
		if err == nil || strings.Contains(strings.ToLower(err.Error()), "already") {
			added = true
			break
		}
		last = err
		time.Sleep(400 * time.Millisecond)
	}
	if !added {
		t.Fatalf("addShard failed: %v\n%s", last, readLog(mongosLog))
	}

	createDBA(t, mongosAddr)
	seedTestData(t, mongosAddr, e2eWebPassword)
	return &e2eCluster{
		bins:       bins,
		kind:       ClusterTypeShardedCluster,
		setName:    "",
		primary:    mongosAddr,
		mongosAddr: mongosAddr,
		procs:      []*e2eProc{cfgProc, cfgProc2, shardProc, shardProc2, mongosProc},
		version:    bins.version,
	}
}

func (c *e2eCluster) connectAddr() string {
	if c.kind == ClusterTypeShardedCluster {
		return c.mongosAddr
	}
	return c.backup
}

type e2eReq struct {
	Address        string
	ClusterType    string
	SetName        string
	Domain         string
	Token          string
	Command        string
	UserName       string
	Password       string
	Version        string
	ReadPreference string
	OneOff         int
	Timeout        int
	OAUser         string
}

func (c *e2eCluster) baseReq(token, command string) e2eReq {
	return e2eReq{
		Address:        c.connectAddr(),
		ClusterType:    c.kind,
		SetName:        c.setName,
		Domain:         "e2e." + strings.ReplaceAll(token, ":", ".") + ".db",
		Token:          token,
		Command:        command,
		UserName:       e2eWebUser,
		Password:       e2eWebPassword,
		Version:        c.version,
		ReadPreference: "secondary",
		Timeout:        20,
		OAUser:         e2eOAUser,
	}
}

func postMongoRPC(t *testing.T, req e2eReq) (QueryResp, time.Duration) {
	t.Helper()
	payload := map[string]any{
		"addresses":       []string{req.Address},
		"set_name":        req.SetName,
		"cluster_id":      1,
		"cluster_domain":  req.Domain,
		"cluster_type":    req.ClusterType,
		"command":         req.Command,
		"username":        req.UserName,
		"password":        req.Password,
		"admin_username":  e2eAdminUser,
		"admin_password":  e2eAdminPassword,
		"timeout":         req.Timeout,
		"session":         req.Token,
		"version":         req.Version,
		"read_preference": req.ReadPreference,
		"one_off":         req.OneOff,
		"oa_user":         req.OAUser,
	}
	body, err := json.Marshal(payload)
	if err != nil {
		t.Fatalf("marshal rpc payload: %v", err)
	}
	httpReq, err := http.NewRequest(http.MethodPost, ensureE2EServer(t)+"/mongodb/rpc", bytes.NewReader(body))
	if err != nil {
		t.Fatalf("new request: %v", err)
	}
	httpReq.Header.Set("Content-Type", "application/json")
	httpReq.Header.Set("X-Request-ID", fmt.Sprintf("e2e-%d", time.Now().UnixNano()))
	client := &http.Client{Timeout: 45 * time.Second}
	start := time.Now()
	resp, err := client.Do(httpReq)
	elapsed := time.Since(start)
	if err != nil {
		t.Fatalf("POST /mongodb/rpc: %v", err)
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(resp.Body)
	if err != nil {
		t.Fatalf("read rpc response: %v", err)
	}
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("rpc status %d: %s", resp.StatusCode, raw)
	}
	var out QueryResp
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatalf("unmarshal rpc response %s: %v", raw, err)
	}
	return out, elapsed
}

func mustOK(t *testing.T, resp QueryResp) {
	t.Helper()
	if resp.Code != 0 || resp.ErrorMsg != "" || strings.HasPrefix(resp.Data, "disconnect. error:") {
		t.Fatalf("expected success, got code=%d error_msg=%q data=%q", resp.Code, resp.ErrorMsg, resp.Data)
	}
}

func uniqueToken(prefix string) string {
	return fmt.Sprintf("%s-%d", prefix, time.Now().UnixNano())
}
