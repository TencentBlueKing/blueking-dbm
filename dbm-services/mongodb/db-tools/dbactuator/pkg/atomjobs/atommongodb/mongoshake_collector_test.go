package atommongodb

import (
	"archive/tar"
	"compress/gzip"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/bson/primitive"
)

func testMongoURI(host string) string {
	return strings.Join([]string{"mongodb", "://", "xxxx", ":", "xxxx", "@", host}, "")
}

func TestMongoShakeCaughtUpUsesSourceLSN(t *testing.T) {
	lag, ok := mongoShakeCaughtUp(110, 100, 15)
	if !ok || lag != 10 {
		t.Fatalf("expected caught up lag=10, got lag=%d ok=%t", lag, ok)
	}
	if _, ok = mongoShakeCaughtUp(100, 0, 15); ok {
		t.Fatal("ack 0 must not be caught up")
	}
	if _, ok = mongoShakeCaughtUp(200, 100, 15); ok {
		t.Fatal("lag 100 must not be caught up")
	}
}

func TestShouldLogProgressOncePerMinute(t *testing.T) {
	start := time.Date(2026, 11, 23, 15, 0, 0, 0, time.UTC)
	if !shouldLogProgress(time.Time{}, start) {
		t.Fatal("first sample should log")
	}
	if shouldLogProgress(start, start.Add(59*time.Second)) {
		t.Fatal("59s later should not log")
	}
	if !shouldLogProgress(start, start.Add(time.Minute)) {
		t.Fatal("60s later should log")
	}
}

func TestValidateMongoShakeWorkDir(t *testing.T) {
	if err := validateMongoShakeWorkDir("/data/mongo-dts/mongodtsabc"); err != nil {
		t.Fatal(err)
	}
	if err := validateMongoShakeWorkDir("/tmp/mongodtsabc"); err == nil {
		t.Fatal("expected workDir outside /data/mongo-dts to fail")
	}
}

func TestShellSingleQuote(t *testing.T) {
	if got := shellSingleQuote("a'b"); got != `'a'\''b'` {
		t.Fatalf("unexpected quote: %s", got)
	}
}

func TestHoldConfirmPath(t *testing.T) {
	job := &mongoshakeCollectorJob{param: &mongoshakeCollectorParam{
		WorkDir:         "/data/mongo-dts/mongodtsabc",
		HoldConfirmFile: "/data/mongo-dts/mongodtsabc/manual_stop.confirm",
	}}
	path, err := job.holdConfirmPath()
	if err != nil || path != "/data/mongo-dts/mongodtsabc/manual_stop.confirm" {
		t.Fatalf("got %q %v", path, err)
	}
	job.param.HoldConfirmFile = "/tmp/evil"
	if _, err = job.holdConfirmPath(); err == nil {
		t.Fatal("expected holdConfirmFile outside workDir to fail")
	}
	job.param.HoldConfirmFile = ""
	path, err = job.holdConfirmPath()
	if err != nil || path != "" {
		t.Fatalf("empty hold should be ok, got %q %v", path, err)
	}
}

func TestMongoShakeCaughtUpIdleSource(t *testing.T) {
	if _, ok := mongoShakeCaughtUp(100, 100, 15); !ok {
		t.Fatal("lsn == ack on an idle source should pass the apply-side check")
	}
}

func TestPendingCheckFrom(t *testing.T) {
	work := t.TempDir()
	job := &mongoshakeCollectorJob{param: &mongoshakeCollectorParam{WorkDir: work, LagSeconds: 15}}
	start := primitive.Timestamp{T: 100, I: 2}
	if ts, ok := job.pendingCheckFrom(110, 100, true, start); !ok || ts.T != 116 {
		t.Fatalf("caught up should check from ack+lag+1, got %v %t", ts, ok)
	}
	if _, ok := job.pendingCheckFrom(200, 0, false, start); ok {
		t.Fatal("fetched but not acked must not check source")
	}
	if _, ok := job.pendingCheckFrom(0, 0, false, primitive.Timestamp{}); ok {
		t.Fatal("idle check needs a recorded start ts")
	}
	if ts, ok := job.pendingCheckFrom(0, 0, false, start); !ok || ts.T != 100 || ts.I != 3 {
		t.Fatalf("idle source should check from start ts, got %v %t", ts, ok)
	}
}

func TestParseShakeSourceConf(t *testing.T) {
	h1URI := testMongoURI("h1:27017")
	h2URI := testMongoURI("h2:27017")
	s1URI := testMongoURI("s1:27017")
	conf, err := parseShakeSourceConf("mongo_urls = " + h1URI + "\n" +
		"mongo_s_url =\nmongo_connect_mode = standalone\nfilter.namespace.white = db1;db2.c1\n")
	if err != nil {
		t.Fatal(err)
	}
	if len(conf.Sources) != 1 || conf.Sources[0].URI != h1URI ||
		!conf.Sources[0].Direct || len(conf.Whitelist) != 2 {
		t.Fatalf("unexpected conf %+v", conf)
	}
	conf, err = parseShakeSourceConf("mongo_urls =\nmongo_s_url = " + s1URI + "\n" +
		"mongo_connect_mode = standalone\n")
	if err != nil {
		t.Fatal(err)
	}
	if len(conf.Sources) != 1 || conf.Sources[0].URI != s1URI ||
		conf.Sources[0].Direct || len(conf.Whitelist) != 0 {
		t.Fatalf("unexpected mongos conf %+v", conf)
	}
	conf, err = parseShakeSourceConf("mongo_urls = " + h1URI + ";" + h2URI + "\n" +
		"mongo_s_url =\nmongo_connect_mode = standalone\n")
	if err != nil || len(conf.Sources) != 2 || !conf.Sources[1].Direct {
		t.Fatalf("unexpected multi-source conf %+v err=%v", conf, err)
	}
	if _, err = parseShakeSourceConf("mongo_urls =\n"); err == nil {
		t.Fatal("expected empty source url to fail")
	}
}

func TestOplogNamespaceCondition(t *testing.T) {
	raw, err := bson.MarshalExtJSON(oplogNamespaceCondition([]string{"db1", "db2.c1"}), false, false)
	if err != nil {
		t.Fatal(err)
	}
	text := string(raw)
	for _, expected := range []string{`^db1\\.`, `^db2\\.c1$`, `^db2\\.system\\.buckets\\.c1$`} {
		if !strings.Contains(text, expected) {
			t.Fatalf("namespace condition %s does not contain %s", text, expected)
		}
	}
	allRaw, err := bson.MarshalExtJSON(oplogNamespaceCondition(nil), false, false)
	if err != nil || !strings.Contains(string(allRaw), "admin|config|local") {
		t.Fatalf("unexpected all-user-db condition %s err=%v", allRaw, err)
	}
}

func TestReadReplLagObjectAndArray(t *testing.T) {
	for _, body := range []string{
		`{"replset":"rs0","lsn":{"unix":110,"ts":"472446402560"},"lsn_ack":{"unix":100,"ts":"429496729600"}}`,
		`[{"replset":"rs0","lsn":{"unix":110},"lsn_ack":{"unix":100}},` +
			`{"replset":"rs1","lsn":{"unix":210},"lsn_ack":{"unix":200}}]`,
	} {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			_, _ = w.Write([]byte(body))
		}))
		repls, err := readReplLags(server.Client(), mustPort(t, server.URL))
		server.Close()
		if err != nil {
			t.Fatal(err)
		}
		if len(repls) == 0 || repls[0].Replset != "rs0" {
			t.Fatalf("unexpected repl response %+v", repls)
		}
	}
}

func TestProbeFullStage(t *testing.T) {
	incrServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/repl" {
			http.NotFound(w, r)
			return
		}
		_, _ = w.Write([]byte(`{"replset":"rs0","lsn":{"unix":110},"lsn_ack":{"unix":100}}`))
	}))
	defer incrServer.Close()
	incrPort := mustPort(t, incrServer.URL)

	closedServer := httptest.NewServer(http.NotFoundHandler())
	closedPort := mustPort(t, closedServer.URL)
	closedServer.Close()

	// 1) Full sync in progress must stay in full stage even if incr port is reachable.
	fullRunning := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte(`{"progress":"50.00%","finished_collection_number":1,"total_collection_number":2}`))
	}))
	seenFull, progresses, repls, err := probeFullStage(fullRunning.Client(), mustPort(t, fullRunning.URL), incrPort)
	fullRunning.Close()
	if err != nil || seenFull || len(progresses) != 1 || len(repls) != 0 {
		t.Fatalf("running full sync: seenFull=%t progresses=%+v repls=%+v err=%v", seenFull, progresses, repls, err)
	}

	// 2) Full sync finished at 100% marks seenFull without falling back.
	fullDone := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte(`{"progress":"100.00%","finished_collection_number":2,"total_collection_number":2}`))
	}))
	seenFull, progresses, repls, err = probeFullStage(fullDone.Client(), mustPort(t, fullDone.URL), incrPort)
	fullDone.Close()
	if err != nil || !seenFull || len(progresses) != 1 || len(repls) != 0 {
		t.Fatalf("finished full sync: seenFull=%t progresses=%+v repls=%+v err=%v", seenFull, progresses, repls, err)
	}

	// 3) Checkpoint resume: full port is not listening, incr /repl is ready -> seenFull with repls.
	seenFull, progresses, repls, err = probeFullStage(incrServer.Client(), closedPort, incrPort)
	if err != nil || !seenFull || len(progresses) != 0 || len(repls) != 1 || repls[0].Replset != "rs0" {
		t.Fatalf("checkpoint resume fallback: seenFull=%t progresses=%+v repls=%+v err=%v", seenFull, progresses, repls, err)
	}

	// 4) Neither port ready yet -> stays in full stage and returns full port error.
	seenFull, progresses, repls, err = probeFullStage(incrServer.Client(), closedPort, closedPort)
	if err == nil || seenFull || len(progresses) != 0 || len(repls) != 0 {
		t.Fatalf("both ports closed: seenFull=%t progresses=%+v repls=%+v err=%v", seenFull, progresses, repls, err)
	}
}

func TestPostSentinelOptions(t *testing.T) {
	var request map[string]interface{}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/sentinel/options" || r.Method != http.MethodPost {
			t.Fatalf("unexpected request %s %s", r.Method, r.URL.Path)
		}
		if err := json.NewDecoder(r.Body).Decode(&request); err != nil {
			t.Fatal(err)
		}
		_, _ = w.Write([]byte(`{"sentinel":"success"}`))
	}))
	defer server.Close()
	cut := int64(200) << 32
	if err := postSentinelOptions(server.Client(), mustPort(t, server.URL), map[string]interface{}{
		"ExitPoint": cut,
	}); err != nil {
		t.Fatal(err)
	}
	if got := int64(request["ExitPoint"].(float64)); got != cut {
		t.Fatalf("exit point lost precision: got %d want %d", got, cut)
	}
}

func TestCutAppliedAtExactAck(t *testing.T) {
	origPending := sourcePendingDML
	sourcePendingDML = func(shakeSource, primitive.Timestamp, *primitive.Timestamp) (bool, error) {
		return false, nil
	}
	defer func() { sourcePendingDML = origPending }()

	cut := primitive.Timestamp{T: 200}
	packed := strconv.FormatInt(int64(cut.T)<<32, 10)
	ok, _, err := cutApplied(
		[]shakeSource{{Replset: "rs0"}},
		[]shakeRepl{{
			Replset: "rs0",
			LsnAck:  &shakeTime{Unix: 200, TS: packed},
			LsnCkpt: &shakeTime{Unix: 200, TS: packed},
		}},
		map[string]primitive.Timestamp{"rs0": cut},
		cut,
	)
	if err != nil || !ok {
		t.Fatalf("expected exact durable ckpt & ack to pass, ok=%t err=%v", ok, err)
	}
}

func TestParseShakeCheckpointConf(t *testing.T) {
	dstURI := testMongoURI("dst1:27001,dst2:27001")
	conf, err := parseShakeCheckpointConf(
		"checkpoint.storage.url = " + dstURI + "\n" +
			"checkpoint.storage.db = mongoshake\n" +
			"checkpoint.storage.collection = ckpt_mongodts1\n",
	)
	if err != nil {
		t.Fatal(err)
	}
	if conf.URL != dstURI || conf.DB != "mongoshake" || conf.Collection != "ckpt_mongodts1" {
		t.Fatalf("unexpected checkpoint conf %+v", conf)
	}
	if _, err = parseShakeCheckpointConf("checkpoint.storage.url = " + dstURI + "\n"); err == nil {
		t.Fatal("expected missing db/collection to fail")
	}
}

func TestDecodeCheckpointTimestamp(t *testing.T) {
	// int64 encoding (current MongoShake), including struct decode path used by cursor.Decode.
	packed := int64(1796004882)<<32 | 21
	raw, err := bson.Marshal(bson.D{{Key: "name", Value: "s1"}, {Key: "ckpt", Value: packed}})
	if err != nil {
		t.Fatal(err)
	}
	var row struct {
		Name string        `bson:"name"`
		Ckpt bson.RawValue `bson:"ckpt"`
	}
	if err = bson.Unmarshal(raw, &row); err != nil {
		t.Fatalf("struct unmarshal into bson.RawValue failed: %v", err)
	}
	ts, err := decodeCheckpointTimestamp(row.Ckpt)
	if err != nil || row.Name != "s1" || ts.T != 1796004882 || ts.I != 21 {
		t.Fatalf("int64 decode got name=%q ts=%+v err=%v", row.Name, ts, err)
	}
	// BSON Timestamp encoding (legacy mgo MongoShake)
	raw, err = bson.Marshal(bson.D{{Key: "ckpt", Value: primitive.Timestamp{T: 1796004882, I: 5}}})
	if err != nil {
		t.Fatal(err)
	}
	ts, err = decodeCheckpointTimestamp(bson.Raw(raw).Lookup("ckpt"))
	if err != nil || ts.T != 1796004882 || ts.I != 5 {
		t.Fatalf("timestamp decode got %+v err=%v", ts, err)
	}
	// InitCheckpoint (1) has T == 0
	raw, err = bson.Marshal(bson.D{{Key: "ckpt", Value: int64(1)}})
	if err != nil {
		t.Fatal(err)
	}
	ts, err = decodeCheckpointTimestamp(bson.Raw(raw).Lookup("ckpt"))
	if err != nil || ts.T != 0 || ts.I != 1 {
		t.Fatalf("init ckpt decode got %+v err=%v", ts, err)
	}
	// Missing field -> zero timestamp
	ts, err = decodeCheckpointTimestamp(bson.RawValue{})
	if err != nil || ts.T != 0 || ts.I != 0 {
		t.Fatalf("missing ckpt decode got %+v err=%v", ts, err)
	}
	// Invalid BSON type
	raw, err = bson.Marshal(bson.D{{Key: "ckpt", Value: "bad"}})
	if err != nil {
		t.Fatal(err)
	}
	if _, err = decodeCheckpointTimestamp(bson.Raw(raw).Lookup("ckpt")); err == nil {
		t.Fatal("expected string ckpt to fail")
	}
}

func TestSourcesCaughtUpRejectsDurableBehindMemoryAck(t *testing.T) {
	origCkpts := durableCheckpoints
	origPending := sourcePendingDML
	defer func() {
		durableCheckpoints = origCkpts
		sourcePendingDML = origPending
	}()
	sourcePendingDML = func(shakeSource, primitive.Timestamp, *primitive.Timestamp) (bool, error) {
		return false, nil
	}

	// Reproduces ticket #99: s1 memory ACK advanced to 1796004882.21 while target durable ckpt stayed at 1796004819.1.
	s1Full := packedTimestamp(7713781961063399425) // 1796004819, 1
	s2Full := packedTimestamp(7713781965358366721) // 1796004820, 1
	s1Ack := packedTimestamp(7713782231646339093)  // 1796004882, 21
	sources := []shakeSource{{Replset: "s1"}, {Replset: "s2"}}
	repls := []shakeRepl{
		{
			Replset: "s1",
			Lsn:     &shakeTime{Unix: int64(s1Ack.T), TS: "7713782231646339093"},
			LsnAck:  &shakeTime{Unix: int64(s1Ack.T), TS: "7713782231646339093"},
			LsnCkpt: &shakeTime{Unix: 0, TS: "0"},
		},
		{
			Replset: "s2",
			Lsn:     &shakeTime{Unix: 0, TS: "0"},
			LsnAck:  &shakeTime{Unix: 0, TS: "0"},
			LsnCkpt: &shakeTime{Unix: 0, TS: "0"},
		},
	}
	job := &mongoshakeCollectorJob{param: &mongoshakeCollectorParam{LagSeconds: 15}}

	durableCheckpoints = func(shakeCheckpointConf) (map[string]primitive.Timestamp, error) {
		return map[string]primitive.Timestamp{"s1": s1Full, "s2": s2Full}, nil
	}
	caught, detail, err := job.sourcesCaughtUp(sources, shakeCheckpointConf{}, repls)
	if err != nil || caught || !strings.Contains(detail, "ckpt_behind=true") {
		t.Fatalf("memory ack ahead of durable ckpt must NOT be caught up: caught=%t detail=%q err=%v", caught, detail, err)
	}

	// Missing durable checkpoint must also fail catch-up.
	durableCheckpoints = func(shakeCheckpointConf) (map[string]primitive.Timestamp, error) {
		return map[string]primitive.Timestamp{"s1": s1Ack}, nil
	}
	caught, detail, err = job.sourcesCaughtUp(sources, shakeCheckpointConf{}, repls)
	if err != nil || caught || !strings.Contains(detail, "s2(durable_ckpt=0") {
		t.Fatalf("missing s2 durable ckpt must NOT be caught up: caught=%t detail=%q err=%v", caught, detail, err)
	}

	// Once s1 durable ckpt reaches s1Ack and s2 durable ckpt exists with no pending DML, caught up passes.
	durableCheckpoints = func(shakeCheckpointConf) (map[string]primitive.Timestamp, error) {
		return map[string]primitive.Timestamp{"s1": s1Ack, "s2": s2Full}, nil
	}
	caught, detail, err = job.sourcesCaughtUp(sources, shakeCheckpointConf{}, repls)
	if err != nil || !caught {
		t.Fatalf("expected caught up once durable ckpt matches ack: caught=%t detail=%q err=%v", caught, detail, err)
	}
}

func TestSourcesCaughtUpIdleShardWithPendingDML(t *testing.T) {
	origCkpts := durableCheckpoints
	origPending := sourcePendingDML
	defer func() {
		durableCheckpoints = origCkpts
		sourcePendingDML = origPending
	}()
	durableCheckpoints = func(shakeCheckpointConf) (map[string]primitive.Timestamp, error) {
		return map[string]primitive.Timestamp{"rs0": {T: 1000, I: 1}}, nil
	}
	var checkedSince primitive.Timestamp
	sourcePendingDML = func(_ shakeSource, since primitive.Timestamp, through *primitive.Timestamp) (bool, error) {
		checkedSince = since
		if through != nil {
			t.Fatalf("expected open-ended check, got through=%+v", through)
		}
		return true, nil
	}
	job := &mongoshakeCollectorJob{param: &mongoshakeCollectorParam{LagSeconds: 15}}
	caught, _, err := job.sourcesCaughtUp(
		[]shakeSource{{Replset: "rs0"}},
		shakeCheckpointConf{},
		[]shakeRepl{{Replset: "rs0", Lsn: &shakeTime{}, LsnAck: &shakeTime{}}},
	)
	if err != nil || caught || checkedSince.T != 1000 || checkedSince.I != 2 {
		t.Fatalf("expected pending DML after durable ckpt to block catch-up: caught=%t since=%+v err=%v", caught, checkedSince, err)
	}
}

func TestCutAppliedVerifiesDurableCheckpoint(t *testing.T) {
	origPending := sourcePendingDML
	defer func() { sourcePendingDML = origPending }()

	cut := primitive.Timestamp{T: 500}
	ack := primitive.Timestamp{T: 480, I: 5}
	ackStr := strconv.FormatInt(int64(ack.T)<<32|int64(ack.I), 10)
	sources := []shakeSource{{Replset: "s1"}, {Replset: "s2"}}
	repls := []shakeRepl{
		{Replset: "s1", LsnAck: &shakeTime{Unix: 480, TS: ackStr}, LsnCkpt: &shakeTime{Unix: 480, TS: ackStr}},
		{Replset: "s2", LsnAck: &shakeTime{Unix: 0, TS: "0"}, LsnCkpt: &shakeTime{Unix: 0, TS: "0"}},
	}

	// 1) Target durable ckpt behind memory ACK must reject even if /repl lsn_ckpt claims caught up.
	sourcePendingDML = func(shakeSource, primitive.Timestamp, *primitive.Timestamp) (bool, error) {
		return false, nil
	}
	ok, summary, err := cutApplied(
		sources,
		repls,
		map[string]primitive.Timestamp{"s1": {T: 400, I: 1}, "s2": {T: 400, I: 1}},
		cut,
	)
	if err != nil || ok || !strings.Contains(summary, "durable_ckpt=400.1<ack=480.5") {
		t.Fatalf("expected durable < ack to block cutApplied: ok=%t summary=%q err=%v", ok, summary, err)
	}

	// 2) Pending DML between durable ckpt and cutTs must reject.
	sourcePendingDML = func(src shakeSource, since primitive.Timestamp, through *primitive.Timestamp) (bool, error) {
		return src.Replset == "s2" && since.T == 400 && through != nil && through.T == 500, nil
	}
	ok, summary, err = cutApplied(
		sources,
		repls,
		map[string]primitive.Timestamp{"s1": ack, "s2": {T: 400, I: 1}},
		cut,
	)
	if err != nil || ok || !strings.Contains(summary, "s2(durable_ckpt=400.1,pending=true)") {
		t.Fatalf("expected pending DML after durable ckpt to block cutApplied: ok=%t summary=%q err=%v", ok, summary, err)
	}

	// 3) Durable ckpt >= ack on s1, durable ckpt > 0 on s2, no pending DML through cutTs -> pass.
	sourcePendingDML = func(shakeSource, primitive.Timestamp, *primitive.Timestamp) (bool, error) {
		return false, nil
	}
	ok, _, err = cutApplied(
		sources,
		repls,
		map[string]primitive.Timestamp{"s1": ack, "s2": {T: 400, I: 1}},
		cut,
	)
	if err != nil || !ok {
		t.Fatalf("expected cutApplied to pass when durable ckpt covers cutTs: ok=%t err=%v", ok, err)
	}

	// 4) durableCutApplied after collector self-exit also rejects missing durable ckpt.
	ok, _, err = durableCutApplied(sources, map[string]primitive.Timestamp{"s1": ack}, cut)
	if err != nil || ok {
		t.Fatalf("expected durableCutApplied to reject missing s2 durable ckpt: ok=%t err=%v", ok, err)
	}
	ok, _, err = durableCutApplied(sources, map[string]primitive.Timestamp{"s1": ack, "s2": {T: 400, I: 1}}, cut)
	if err != nil || !ok {
		t.Fatalf("expected durableCutApplied to pass when all sources covered: ok=%t err=%v", ok, err)
	}
}

func TestStartWaitStopReusesRunningCollector(t *testing.T) {
	work := t.TempDir()
	pkg := filepath.Join(t.TempDir(), "mongo-dts.tar.gz")
	writeFakeCollectorTar(t, pkg)
	sourceOpTimes = func(string) (map[string]primitive.Timestamp, error) {
		return map[string]primitive.Timestamp{"rs0": {T: 100, I: 2}}, nil
	}
	defer func() { sourceOpTimes = sourceOperationTimes }()

	job := &mongoshakeCollectorJob{param: &mongoshakeCollectorParam{
		Op:      mongoshakeOpStartWaitStop,
		WorkDir: work,
		PkgPath: pkg,
		Conf:    "id = test\n",
	}}
	if err := job.start(); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = job.stop() }()
	_, pid1 := collectorPidAlive(work)
	// Retry of start_wait_stop while collector is alive must reuse pid without wiping pkg/.
	if err := job.start(); err != nil {
		t.Fatalf("start_wait_stop retry should reuse running collector: %v", err)
	}
	_, pid2 := collectorPidAlive(work)
	if pid1 != pid2 {
		t.Fatalf("expected same pid %d, got %d", pid1, pid2)
	}
	// Plain op=start must still fail if collector is already running.
	job.param.Op = mongoshakeOpStart
	if err := job.start(); err == nil {
		t.Fatal("expected op=start to reject already running collector")
	}
}

func TestStartAndStopCollector(t *testing.T) {
	work := t.TempDir()
	pkg := filepath.Join(t.TempDir(), "mongo-dts.tar.gz")
	writeFakeCollectorTar(t, pkg)
	job := &mongoshakeCollectorJob{param: &mongoshakeCollectorParam{
		WorkDir: work,
		PkgPath: pkg,
		Conf:    "id = test\n",
	}}
	sourceOpTimes = func(string) (map[string]primitive.Timestamp, error) {
		return map[string]primitive.Timestamp{"rs0": {T: 100, I: 2}}, nil
	}
	defer func() { sourceOpTimes = sourceOperationTimes }()
	// start() does not check the production workDir regex; Init does.
	if err := job.start(); err != nil {
		t.Fatal(err)
	}
	if timestamps, err := readStartTsMap(work); err != nil ||
		timestamps["rs0"].T != 100 || timestamps["rs0"].I != 2 {
		t.Fatalf("start timestamps not recorded: %v %v", timestamps, err)
	}
	alive, pid := collectorPidAlive(work)
	if !alive || pid <= 0 {
		t.Fatal("collector pid not alive")
	}
	job.param.RemoveConf = true
	if err := job.stop(); err != nil {
		t.Fatal(err)
	}
	if alive, _ = collectorPidAlive(work); alive {
		t.Fatal("collector still alive")
	}
	if _, err := os.Stat(filepath.Join(work, "collector.conf")); !os.IsNotExist(err) {
		t.Fatal("collector.conf should be removed")
	}
}

func TestStartPreservesExistingStartTsOnRetry(t *testing.T) {
	work := t.TempDir()
	pkg := filepath.Join(t.TempDir(), "mongo-dts.tar.gz")
	writeFakeCollectorTar(t, pkg)
	if err := writeStartTsMap(work, map[string]primitive.Timestamp{"rs0": {T: 100, I: 2}}); err != nil {
		t.Fatal(err)
	}
	job := &mongoshakeCollectorJob{param: &mongoshakeCollectorParam{
		WorkDir: work,
		PkgPath: pkg,
		Conf:    "id = test\n",
	}}
	sourceOpTimes = func(string) (map[string]primitive.Timestamp, error) {
		return map[string]primitive.Timestamp{"rs0": {T: 999, I: 9}}, nil
	}
	defer func() { sourceOpTimes = sourceOperationTimes }()
	if err := job.start(); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = job.stop() }()
	got, err := readStartTsMap(work)
	if err != nil || got["rs0"].T != 100 || got["rs0"].I != 2 {
		t.Fatalf("retry should keep initial start_ts (100,2), got %+v err=%v", got, err)
	}
}

func TestHoldUntilConfirmReleasesWhenFilePreExists(t *testing.T) {
	work := t.TempDir()
	confirmFile := filepath.Join(work, "manual_stop.confirm")
	if err := os.WriteFile(confirmFile, nil, 0644); err != nil {
		t.Fatal(err)
	}
	job := &mongoshakeCollectorJob{param: &mongoshakeCollectorParam{
		WorkDir:         work,
		HoldConfirmFile: confirmFile,
		PollSeconds:     1,
	}}
	if err := job.holdUntilConfirm(os.Getpid(), time.Now().Add(5*time.Second)); err != nil {
		t.Fatalf("expected immediate release when confirm file already exists, got %v", err)
	}
	if _, err := os.Stat(confirmFile); err != nil {
		t.Fatalf("confirm file should remain intact, got %v", err)
	}
}

func TestAutoResumeFromDurableCheckpointAfterSIGKILL(t *testing.T) {
	origCkpts := durableCheckpoints
	origOpTimes := sourceOpTimes
	origBackoff := autoRestartBackoff
	defer func() {
		durableCheckpoints = origCkpts
		sourceOpTimes = origOpTimes
		autoRestartBackoff = origBackoff
	}()
	autoRestartBackoff = 10 * time.Millisecond
	sourceOpTimes = func(string) (map[string]primitive.Timestamp, error) {
		return map[string]primitive.Timestamp{"s1": {T: 100, I: 1}, "s2": {T: 100, I: 1}}, nil
	}

	work := t.TempDir()
	pkg := filepath.Join(t.TempDir(), "mongo-dts.tar.gz")
	writeFakeCollectorTar(t, pkg)
	job := &mongoshakeCollectorJob{param: &mongoshakeCollectorParam{
		Op:      mongoshakeOpStartWaitStop,
		WorkDir: work,
		PkgPath: pkg,
		Conf:    "id = test\n",
	}}
	if job.maxAutoRestarts() != defaultMaxAutoRestarts {
		t.Fatalf("start_wait_stop default maxAutoRestarts=%d want %d", job.maxAutoRestarts(), defaultMaxAutoRestarts)
	}
	if err := job.start(); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = job.stop() }()

	alive, pid1 := collectorPidAlive(work)
	if !alive || pid1 <= 0 {
		t.Fatalf("expected started collector, alive=%t pid=%d", alive, pid1)
	}
	// Inject real SIGKILL like #135.
	_ = syscall.Kill(pid1, syscall.SIGKILL)
	for i := 0; i < 20 && pidRunning(pid1); i++ {
		time.Sleep(50 * time.Millisecond)
	}
	if pidRunning(pid1) {
		t.Fatalf("pid %d still running after SIGKILL", pid1)
	}

	sources := []shakeSource{{Replset: "s1"}, {Replset: "s2"}}
	restarts := 0

	// 1) Incomplete durable checkpoint -> must NOT auto-resume.
	durableCheckpoints = func(shakeCheckpointConf) (map[string]primitive.Timestamp, error) {
		return map[string]primitive.Timestamp{"s1": {T: 200, I: 1}}, nil
	}
	if _, resumed, err := job.tryAutoResumeFromDurable(
		"catch-up", pid1, sources, shakeCheckpointConf{}, &restarts, 2,
	); err != nil || resumed || restarts != 0 {
		t.Fatalf("incomplete durable ckpt must not resume: resumed=%t restarts=%d err=%v", resumed, restarts, err)
	}

	// 2) All sources have durable checkpoint -> auto-resumes with a new running PID.
	durableCheckpoints = func(shakeCheckpointConf) (map[string]primitive.Timestamp, error) {
		return map[string]primitive.Timestamp{"s1": {T: 200, I: 1}, "s2": {T: 200, I: 1}}, nil
	}
	pid2, resumed, err := job.tryAutoResumeFromDurable(
		"catch-up", pid1, sources, shakeCheckpointConf{}, &restarts, 1,
	)
	if err != nil || !resumed || pid2 <= 0 || pid2 == pid1 || restarts != 1 {
		t.Fatalf("expected auto-resume with new pid: pid1=%d pid2=%d resumed=%t restarts=%d err=%v",
			pid1, pid2, resumed, restarts, err)
	}
	if alive2, gotPID := collectorPidAlive(work); !alive2 || gotPID != pid2 {
		t.Fatalf("resumed collector not alive: alive=%t pid=%d want %d", alive2, gotPID, pid2)
	}

	// 3) Budget exhausted (restarts == maxRestarts == 1) -> refuses further auto-resume.
	if _, resumed, err = job.tryAutoResumeFromDurable(
		"catch-up", pid2, sources, shakeCheckpointConf{}, &restarts, 1,
	); err != nil || resumed {
		t.Fatalf("budget exhausted must not resume: resumed=%t err=%v", resumed, err)
	}
}

func TestPortOwnedByPid(t *testing.T) {
	server := httptest.NewServer(http.NotFoundHandler())
	defer server.Close()
	port := mustPort(t, server.URL)

	listening, owned := portOwnedByPid(port, os.Getpid())
	if !listening || !owned {
		t.Fatalf("own test server should be listening and owned: listening=%t owned=%t", listening, owned)
	}
	if err := verifyCollectorHTTPPort(port, os.Getpid()); err != nil {
		t.Fatalf("own port must pass verify: %v", err)
	}
	// 监听者不是该 pid 时必须拒绝信任其 HTTP 接口。
	if err := verifyCollectorHTTPPort(port, 1); err == nil {
		t.Fatal("foreign-owned port must fail verify")
	}
	closed := httptest.NewServer(http.NotFoundHandler())
	closedPort := mustPort(t, closed.URL)
	closed.Close()
	if listening, _ := portOwnedByPid(closedPort, os.Getpid()); listening {
		t.Fatal("closed port must not be listening")
	}
	if err := verifyCollectorHTTPPort(closedPort, 1); err != nil {
		t.Fatalf("not-yet-listening port must not fail verify: %v", err)
	}
	job := &mongoshakeCollectorJob{param: &mongoshakeCollectorParam{FullHTTPPort: port}}
	if err := job.checkHTTPPortsFree(); err == nil {
		t.Fatal("start must refuse an already-listening http port")
	}
}

func TestUntarGzSkipsDotEntry(t *testing.T) {
	pkg := filepath.Join(t.TempDir(), "mongo-dts.tar.gz")
	file, err := os.Create(pkg)
	if err != nil {
		t.Fatal(err)
	}
	gz := gzip.NewWriter(file)
	tw := tar.NewWriter(gz)
	if err = tw.WriteHeader(&tar.Header{Name: "./", Typeflag: tar.TypeDir, Mode: 0755}); err != nil {
		t.Fatal(err)
	}
	body := []byte("#!/bin/sh\nexec sleep 300\n")
	if err = tw.WriteHeader(&tar.Header{Name: "./mongo-dts/collector.linux", Mode: 0755, Size: int64(len(body))}); err != nil {
		t.Fatal(err)
	}
	if _, err = tw.Write(body); err != nil {
		t.Fatal(err)
	}
	if err = tw.Close(); err != nil {
		t.Fatal(err)
	}
	if err = gz.Close(); err != nil {
		t.Fatal(err)
	}
	if err = file.Close(); err != nil {
		t.Fatal(err)
	}
	dst := t.TempDir()
	if err := untarGz(pkg, dst); err != nil {
		t.Fatalf("tar with ./ entry should unpack: %v", err)
	}
	if _, err := os.Stat(filepath.Join(dst, "mongo-dts", "collector.linux")); err != nil {
		t.Fatalf("collector.linux missing after unpack: %v", err)
	}
}

func writeFakeCollectorTar(t *testing.T, pkg string) {
	t.Helper()
	file, err := os.Create(pkg)
	if err != nil {
		t.Fatal(err)
	}
	defer file.Close()
	gz := gzip.NewWriter(file)
	tw := tar.NewWriter(gz)
	body := []byte("#!/bin/sh\nexec sleep 300\n")
	hdr := &tar.Header{Name: "mongo-dts/collector.linux", Mode: 0755, Size: int64(len(body))}
	if err = tw.WriteHeader(hdr); err != nil {
		t.Fatal(err)
	}
	if _, err = tw.Write(body); err != nil {
		t.Fatal(err)
	}
	if err = tw.Close(); err != nil {
		t.Fatal(err)
	}
	if err = gz.Close(); err != nil {
		t.Fatal(err)
	}
}

func mustPort(t *testing.T, rawURL string) int {
	t.Helper()
	// httptest URL is http://127.0.0.1:port
	i := len(rawURL) - 1
	for i >= 0 && rawURL[i] != ':' {
		i--
	}
	port, err := strconv.Atoi(rawURL[i+1:])
	if err != nil {
		t.Fatal(err)
	}
	return port
}
