// precheck_input_test.go
package mongodb_rpc

import (
	"bytes"
	"dbm-services/mysql/db-remote-service/pkg/rpc_implement/mongodb_rpc/session"
	"io"
	"log/slog"
	"os"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/pkg/errors"
)

func TestPrecheckInput(t *testing.T) {
	endMarker := ";\nprint('" + EndOfOutput + "');\n"
	tests := []struct {
		name     string
		shellBin string
		input    []byte
		want     []byte
		wantErr  bool
	}{
		{
			name:     "Empty input mongo",
			shellBin: "mongo",
			input:    []byte(""),
			want:     []byte("\n" + endMarker),
			wantErr:  false,
		},
		{
			name:     "Input without newline mongo",
			shellBin: "mongo",
			input:    []byte("show"),
			want:     []byte("show\n" + endMarker),
			wantErr:  false,
		},
		{
			name:     "Input with newline mongo",
			shellBin: "mongo",
			input:    []byte("show\n"),
			want:     []byte("show\n" + endMarker),
			wantErr:  false,
		},
		{
			name:     "Non-show input mongo",
			shellBin: "mongo",
			input:    []byte("db.stats()"),
			want:     []byte("db.stats()\n" + endMarker),
			wantErr:  false,
		},
		{
			name:     "mongosh adds end marker",
			shellBin: "mongosh",
			input:    []byte("sh.status()"),
			want:     []byte("sh.status()\n" + endMarker),
			wantErr:  false,
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := precheckInput(tt.shellBin, tt.input)
			if (err != nil) != tt.wantErr {
				t.Errorf("precheckInput() error = %v, wantErr %v", err, tt.wantErr)
				return
			}
			if !reflect.DeepEqual(got, tt.want) {
				t.Errorf("precheckInput() = %q, want %q", string(got), string(tt.want))
			}
		})
	}
}

func TestMongoShellMissingHint(t *testing.T) {
	mongoHint := mongoShellMissingHint("mongo", "4.2.19")
	if !strings.Contains(mongoHint, "mongo") || !strings.Contains(mongoHint, "4.2.19") {
		t.Fatalf("unexpected mongo hint: %q", mongoHint)
	}
	mongoshHint := mongoShellMissingHint("mongosh", "5.0.14")
	if !strings.Contains(mongoshHint, "mongosh") || !strings.Contains(mongoshHint, "5.0.14") {
		t.Fatalf("unexpected mongosh hint: %q", mongoshHint)
	}
}

func TestResolveMongoShellBinMissing(t *testing.T) {
	_, err := resolveMongoShellBin("mongo-shell-not-exists-xyz", "4.4.25")
	if err == nil {
		t.Fatal("expected error for missing shell binary")
	}
	if !strings.Contains(err.Error(), "未找到 MongoDB shell 命令") {
		t.Fatalf("unexpected error: %v", err)
	}
}

func TestStartMongoShellProcessExecFormatError(t *testing.T) {
	badShell := t.TempDir() + "/mongosh"
	if err := os.WriteFile(badShell, []byte("not an executable format"), 0o755); err != nil {
		t.Fatal(err)
	}

	proc, err := startMongoShellProcess([]string{badShell}, []*os.File{os.Stdin, os.Stdout, os.Stderr})
	if err == nil {
		if proc != nil {
			_ = proc.Kill()
			_, _ = proc.Wait()
		}
		t.Fatal("expected exec format error")
	}
	if proc != nil {
		t.Fatalf("expected nil process on start failure, got pid %d", proc.Pid)
	}
	if !strings.Contains(err.Error(), "start MongoDB shell") {
		t.Fatalf("unexpected error: %v", err)
	}
}

func TestIsResponseEnd(t *testing.T) {
	if !isResponseEnd([]byte("ok\n" + EndOfOutput + "\n")) {
		t.Fatal("expected response end marker to be detected")
	}
	if isResponseEnd([]byte("partial output")) {
		t.Fatal("unexpected response end without marker")
	}
}

func TestStripMongoShellPrompt(t *testing.T) {
	tests := []struct {
		name  string
		input string
		want  string
	}{
		{
			name:  "mongosh getName",
			input: "connect to server, default db is test\n[direct: mongos] test> test\n[direct: mongos] test> \n[direct: mongos] test> \n",
			want:  "connect to server, default db is test\ntest\n",
		},
		{
			name:  "mongosh use admin",
			input: "connect to server, default db is test\n[direct: mongos] test> switched to db admin\n[direct: mongos] admin> \n",
			want:  "connect to server, default db is test\nswitched to db admin\n",
		},
		{
			name:  "mongosh array result",
			input: "\n[direct: mongos] admin> [ 'admin', 'config' ]\n[direct: mongos] admin> \n",
			want:  "\n[ 'admin', 'config' ]\n",
		},
		{
			name:  "replica set primary direct",
			input: "connect to server, default db is test\nutRs44Prompt [direct: primary] test> test\nutRs44Prompt [direct: primary] test> \n",
			want:  "connect to server, default db is test\ntest\n",
		},
		{
			name:  "replica set secondary direct",
			input: "utRs44Prompt [direct: secondary] test> test\nutRs44Prompt [direct: secondary] test> \n",
			want:  "test\n",
		},
		{
			name: "replica set direct other show dbs",
			input: "dba-smoke0909rs70 [direct: other] test> admin   280.00 KiB\n" +
				"config  164.00 KiB\n" +
				"local   420.00 KiB\n" +
				"dba-smoke0909rs70 [direct: other] test> \n" +
				"dba-smoke0909rs70 [direct: other] test> \n",
			want: "admin   280.00 KiB\nconfig  164.00 KiB\nlocal   420.00 KiB\n",
		},
		{
			name:  "replica set topology primary tag",
			input: "utRs44Prompt [primary] test> ok\nutRs44Prompt [primary] test> \n",
			want:  "ok\n",
		},
		{
			name:  "legacy mongo quiet output unchanged",
			input: "connect to server, default db is test\ntest\n\n",
			want:  "connect to server, default db is test\ntest\n",
		},
		{
			name:  "PRIMARY prompt",
			input: "PRIMARY> ok\nPRIMARY> \n",
			want:  "ok\n",
		},
		{
			name:  "do not strip comparison-like lines",
			input: "score> 10\ncount>0\nn> 5\nx> 1\na>b\nfilter> docs\n",
			want:  "score> 10\ncount>0\nn> 5\nx> 1\na>b\nfilter> docs\n",
		},
		{
			name:  "do not strip array or object lines",
			input: "[ 'admin', 'config' ]\n{ a: 1 }\n",
			want:  "[ 'admin', 'config' ]\n{ a: 1 }\n",
		},
		{
			name:  "do not strip direct with zero or multi spaces",
			input: "[direct:mongos] test> bad\n[direct:  mongos] test> bad\n",
			want:  "[direct:mongos] test> bad\n[direct:  mongos] test> bad\n",
		},
		{
			name:  "strip direct with exactly one space",
			input: "[direct: mongos] test> ok\n",
			want:  "ok\n",
		},
		{
			name:  "strip only first prompt group on a line",
			input: "[direct: mongos] test> [direct: mongos] test> keep\n",
			want:  "[direct: mongos] test> keep\n",
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got := string(stripMongoShellPrompt([]byte(tt.input)))
			if got != tt.want {
				t.Fatalf("got %q, want %q", got, tt.want)
			}
		})
	}
}

func TestIsValidInput(t *testing.T) {
	tests := []struct {
		name  string
		input []byte
		want  bool
	}{
		{name: "Valid input", input: []byte("db.stats()"), want: true},
		{name: "Invalid input", input: []byte("db.stats()\n"), want: true},
		{name: "Valid input with quote", input: []byte("db.stats('{a:1}')"), want: true},
		{name: "Invalid input with quote", input: []byte("db.stats('{a:1}'"), want: false},
		{name: "Valid input with quote", input: []byte("db.stats('{a:1}', 'b')"), want: true},
		{name: "Invalid input with quote", input: []byte("db.stats('{a:1}', 'b'"), want: false},
		{name: "Valid input with quote", input: []byte("db.stats('{a:1}', 'b')"), want: true},
		{name: "valid input no quote", input: []byte("abc;"), want: true},
		{name: "valid input no quote", input: []byte(`'"'`), want: true},
		{name: "valid input no quote", input: []byte(`'x'`), want: true},
		{name: "valid input no quote", input: []byte(`'''`), want: false},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, _ := isValidInput(tt.input)

			if got != tt.want {
				t.Errorf("isValidInput() = %v, want %v", got, tt.want)
			}
		})
	}
}

func TestPrecheckInputPreservesCheckInputError(t *testing.T) {
	_, err := precheckInput("mongosh", []byte("db.foo.find({"))
	if err == nil {
		t.Fatal("expected invalid input error")
	}
	if !errors.Is(err, CheckInputError) {
		t.Fatalf("errors.Is CheckInputError = false, err=%v", err)
	}
}

func TestMongoHostWithoutSecrets(t *testing.T) {
	h := MongoHost{Host: "127.0.0.1:27017", Password: "secret", AdminPassword: "admin-secret"}
	safe := h.withoutSecrets()
	if safe.Password != "" || safe.AdminPassword != "" {
		t.Fatalf("secrets leaked: %+v", safe)
	}
	if h.Password != "secret" {
		t.Fatal("withoutSecrets must not mutate original")
	}
}

func TestMongoShellStopZeroPid(t *testing.T) {
	r := &MongoShell{
		StopChan: make(chan struct{}, 1),
		logger:   slog.Default(),
	}
	r.Stop()
	r.Stop()
}

// ReceiveMsg must detect EndOfOutput on the accumulated buffer: when the marker is
// split over two reads, neither chunk matches on its own.
func TestReceiveMsgEndMarkerSplitAcrossChunks(t *testing.T) {
	first := "admin  0.000GB\n" + EndOfOutput[:len(EndOfOutput)/2]
	second := EndOfOutput[len(EndOfOutput)/2:] + "\n"
	if isResponseEnd([]byte(first)) || isResponseEnd([]byte(second)) {
		t.Fatal("split marker must not match a single chunk")
	}

	r := &MongoShell{
		BufChan: make(chan []byte, 2),
		logger:  slog.New(slog.NewTextHandler(io.Discard, nil)),
	}
	r.BufChan <- []byte(first)

	type received struct {
		out []byte
		err error
	}
	done := make(chan received, 1)
	go func() {
		out, err := r.ReceiveMsg(10)
		done <- received{out, err}
	}()

	select {
	case got := <-done:
		t.Fatalf("ReceiveMsg returned on a partial marker: out=%q err=%v", got.out, got.err)
	case <-time.After(100 * time.Millisecond):
	}

	r.BufChan <- []byte(second)

	select {
	case got := <-done:
		if got.err != nil {
			t.Fatalf("ReceiveMsg: %v", got.err)
		}
		if want := []byte("admin  0.000GB\n"); !bytes.Equal(got.out, want) {
			t.Fatalf("out = %q, want %q", got.out, want)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("ReceiveMsg did not return after the marker was completed")
	}
}

func TestGetUniqSessionToken(t *testing.T) {
	p := &QueryParams{ClusterDomain: "m1.a.db", OaUser: "u1", Token: "t1"}
	if p.GetUniqSessionToken() != "m1.a.db_u1_t1" {
		t.Fatalf("got %q", p.GetUniqSessionToken())
	}
}

type funcJob struct {
	shell *MongoShell
	argv  []string
}

func (j *funcJob) Run(startWg *sync.WaitGroup, logger *slog.Logger) error {
	j.shell.logger = logger
	return j.shell.runProcess(j.argv, startWg)
}

func (j *funcJob) Stop()                                    { j.shell.Stop() }
func (j *funcJob) SendMsg(in []byte) (int, error)           { return j.shell.SendMsg(in) }
func (j *funcJob) ReceiveMsg(timeout int64) ([]byte, error) { return j.shell.ReceiveMsg(timeout) }

func TestRunProcessStartupExitCapturesStderr(t *testing.T) {
	var logBuf bytes.Buffer
	r := &MongoShell{
		logger:      slog.New(slog.NewTextHandler(&logBuf, nil)),
		BufChan:     make(chan []byte, 2),
		StopChan:    make(chan struct{}, 1),
		ShellBin:    "mongosh",
		startupWait: 2 * time.Second,
	}

	var startWg sync.WaitGroup
	startWg.Add(1)
	started := make(chan struct{})
	go func() {
		startWg.Wait()
		close(started)
	}()

	t0 := time.Now()
	err := r.runProcess([]string{"/bin/sh", "-c", `echo "MongoServerError: Authentication failed." >&2; exit 1`}, &startWg)
	elapsed := time.Since(t0)

	if err == nil {
		t.Fatal("expected startup error, got nil")
	}
	if !strings.Contains(err.Error(), "mongosh exited (exit status 1)") {
		t.Fatalf("expected exit status in error, got: %v", err)
	}
	if !strings.Contains(err.Error(), "MongoServerError: Authentication failed.") {
		t.Fatalf("expected stderr detail in error, got: %v", err)
	}
	if elapsed >= time.Second {
		t.Fatalf("early exit waited too long (%v); should fail fast without sleeping full startupWait", elapsed)
	}
	select {
	case <-started:
		t.Fatal("startWg.Done() must not be called when process exits during startup")
	default:
	}
	select {
	case msg := <-r.BufChan:
		t.Fatalf("unexpected BufChan message on startup failure: %q", string(msg))
	default:
	}
	if !strings.Contains(logBuf.String(), "MongoServerError: Authentication failed.") {
		t.Fatalf("expected stderr to be logged, got logs: %s", logBuf.String())
	}
}

func TestRunProcessStartupExitRedactsPassword(t *testing.T) {
	var logBuf bytes.Buffer
	rawPwd := "s3cr@tPwd99"
	encPwd := EncodeURIComponent(rawPwd)
	r := &MongoShell{
		logger:      slog.New(slog.NewTextHandler(&logBuf, nil)),
		BufChan:     make(chan []byte, 2),
		StopChan:    make(chan struct{}, 1),
		ShellBin:    "mongosh",
		MongoHost:   MongoHost{Password: rawPwd},
		startupWait: 2 * time.Second,
	}

	var startWg sync.WaitGroup
	startWg.Add(1)
	script := `echo "MongoParseError: mongodb://_webconsoleuser:` + encPwd + `@127.0.0.1:27001/test raw=` + rawPwd + `" >&2; exit 1`
	err := r.runProcess([]string{"/bin/sh", "-c", script}, &startWg)
	if err == nil {
		t.Fatal("expected startup error, got nil")
	}
	if strings.Contains(err.Error(), rawPwd) || strings.Contains(err.Error(), encPwd) {
		t.Fatalf("password leaked in error: %v", err)
	}
	if strings.Contains(logBuf.String(), rawPwd) || strings.Contains(logBuf.String(), encPwd) {
		t.Fatalf("password leaked in logs: %s", logBuf.String())
	}
	if !strings.Contains(err.Error(), "MongoParseError") {
		t.Fatalf("expected error context to remain intact, got: %v", err)
	}
}

func TestRunProcessStartupExitEmptyOutput(t *testing.T) {
	r := &MongoShell{
		logger:      slog.New(slog.NewTextHandler(io.Discard, nil)),
		BufChan:     make(chan []byte, 2),
		StopChan:    make(chan struct{}, 1),
		ShellBin:    "mongosh",
		startupWait: 2 * time.Second,
	}
	var startWg sync.WaitGroup
	startWg.Add(1)
	err := r.runProcess([]string{"/bin/sh", "-c", "exit 1"}, &startWg)
	if err == nil {
		t.Fatal("expected error, got nil")
	}
	if err.Error() != "mongosh exited (exit status 1)" {
		t.Fatalf("unexpected error string: %q", err.Error())
	}
}

func TestRunProcessExitAfterStartupDrainsStderr(t *testing.T) {
	r := &MongoShell{
		logger:      slog.New(slog.NewTextHandler(io.Discard, nil)),
		BufChan:     make(chan []byte, 2),
		StopChan:    make(chan struct{}, 1),
		ShellBin:    "mongosh",
		startupWait: 50 * time.Millisecond,
	}

	var startWg sync.WaitGroup
	startWg.Add(1)
	runDone := make(chan error, 1)
	go func() {
		runDone <- r.runProcess([]string{"/bin/sh", "-c", `read line; echo "MongoNetworkError: connection closed" >&2; exit 1`}, &startWg)
	}()

	startWg.Wait()
	if _, err := r.SendMsg([]byte("db.stats()")); err != nil {
		t.Fatalf("SendMsg: %v", err)
	}
	out, err := r.ReceiveMsg(5)
	if err == nil {
		t.Fatalf("expected process-exit error, got out=%q err=nil", string(out))
	}
	if !strings.Contains(err.Error(), "mongosh exited (exit status 1)") {
		t.Fatalf("expected mongosh exit status, got out=%q err=%v", string(out), err)
	}
	if !strings.Contains(err.Error(), "MongoNetworkError: connection closed") {
		t.Fatalf("expected stderr in error, got out=%q err=%v", string(out), err)
	}
	if strings.Contains(err.Error(), "chan closed") {
		t.Fatalf("late exit should not fall back to chan closed: %v", err)
	}
	if !strings.Contains(string(out), "MongoNetworkError: connection closed") {
		t.Fatalf("stderr lost on mid-session exit, got out=%q", string(out))
	}
	if runErr := <-runDone; runErr != nil {
		t.Fatalf("runProcess returned error after startWg.Done(): %v", runErr)
	}
}

func TestRunProcessLateAuthFailureRedactsPassword(t *testing.T) {
	var logBuf bytes.Buffer
	rawPwd := "LateFail@Pwd1"
	encPwd := EncodeURIComponent(rawPwd)
	r := &MongoShell{
		logger:      slog.New(slog.NewTextHandler(&logBuf, nil)),
		BufChan:     make(chan []byte, 2),
		StopChan:    make(chan struct{}, 1),
		ShellBin:    "mongosh",
		MongoHost:   MongoHost{Password: rawPwd},
		startupWait: 40 * time.Millisecond,
	}

	script := `sleep 0.08; echo "MongoServerError: Authentication failed uri=mongodb://u:` + encPwd + `@127.0.0.1:27017 raw=` + rawPwd + `" >&2; exit 1`
	var startWg sync.WaitGroup
	startWg.Add(1)
	runDone := make(chan error, 1)
	go func() {
		runDone <- r.runProcess([]string{"/bin/sh", "-c", script}, &startWg)
	}()

	startWg.Wait()
	out, err := r.ReceiveMsg(5)
	if err == nil {
		t.Fatal("expected late auth failure error")
	}
	combined := string(out) + "\n" + err.Error()
	if !strings.Contains(err.Error(), "Authentication failed") {
		t.Fatalf("expected Authentication failed in error, got out=%q err=%v", string(out), err)
	}
	if !strings.Contains(err.Error(), "mongosh exited (exit status 1)") {
		t.Fatalf("expected mongosh exit status, got err=%v", err)
	}
	if strings.Contains(err.Error(), "chan closed") {
		t.Fatalf("late auth failure fell back to chan closed: %v", err)
	}
	if strings.Contains(combined, rawPwd) || strings.Contains(combined, encPwd) {
		t.Fatalf("password leaked to caller: %q", combined)
	}
	if strings.Contains(logBuf.String(), rawPwd) || strings.Contains(logBuf.String(), encPwd) {
		t.Fatalf("password leaked in logs: %s", logBuf.String())
	}
	if runErr := <-runDone; runErr != nil {
		t.Fatalf("runProcess returned error after startWg.Done(): %v", runErr)
	}
}

func TestRedactMongoSecretShortPassword(t *testing.T) {
	raw := "ab@1"
	enc := EncodeURIComponent(raw)
	in := "auth failed uri=mongodb://u:" + enc + "@h/test raw=" + raw
	out := redactMongoSecret(in, raw)
	if strings.Contains(out, raw) || strings.Contains(out, enc) {
		t.Fatalf("short password not redacted: %q", out)
	}
	if !strings.Contains(out, "****") {
		t.Fatalf("expected mask placeholder, got %q", out)
	}
}

func TestReplacePasswordShortPassword(t *testing.T) {
	raw := "x@y"
	enc := EncodeURIComponent(raw)
	argv := []string{"mongosh", "mongodb://u:" + enc + "@127.0.0.1:27017"}
	got := replacePassword(argv, raw, "")
	joined := strings.Join(got, " ")
	if strings.Contains(joined, raw) || strings.Contains(joined, enc) {
		t.Fatalf("short password left in argv: %v", got)
	}
}

func TestRedactMongoSecretAcrossChunkBoundaryInLogs(t *testing.T) {
	var logBuf bytes.Buffer
	rawPwd := "SplitSecret99"
	encPwd := EncodeURIComponent(rawPwd)
	r := &MongoShell{
		logger:      slog.New(slog.NewTextHandler(&logBuf, nil)),
		BufChan:     make(chan []byte, 2),
		StopChan:    make(chan struct{}, 1),
		ShellBin:    "mongosh",
		MongoHost:   MongoHost{Password: rawPwd},
		startupWait: 2 * time.Second,
	}

	// Emit encoded password across two writes with a sleep so outr.Read returns
	// twice; the log carry buffer must still redact the full secret.
	half := len(encPwd) / 2
	script := "printf '%s' '" + encPwd[:half] + "'; sleep 0.05; printf '%s\\n' '" + encPwd[half:] + "'; exit 1"
	var startWg sync.WaitGroup
	startWg.Add(1)
	err := r.runProcess([]string{"/bin/sh", "-c", script}, &startWg)
	if err == nil {
		t.Fatal("expected startup error")
	}
	if strings.Contains(err.Error(), encPwd) || strings.Contains(err.Error(), rawPwd) {
		t.Fatalf("password leaked in startup error: %v", err)
	}
	logs := logBuf.String()
	if strings.Contains(logs, encPwd) || strings.Contains(logs, rawPwd) {
		t.Fatalf("password leaked across chunk boundary in logs: %s", logs)
	}
}

func TestRunProcessInteractiveSessionAndStop(t *testing.T) {
	r := &MongoShell{
		logger:      slog.New(slog.NewTextHandler(io.Discard, nil)),
		BufChan:     make(chan []byte, 2),
		StopChan:    make(chan struct{}, 1),
		ShellBin:    "mongosh",
		startupWait: 60 * time.Millisecond,
	}

	script := `printf '[direct: secondary] test> '; while IFS= read -r line; do case "$line" in *` + EndOfOutput + `*) printf '%s\n[direct: secondary] test> ' '` + EndOfOutput + `' ;; ';'*) ;; *) printf 'echo:%s\n' "$line" ;; esac; done`
	var startWg sync.WaitGroup
	startWg.Add(1)
	runDone := make(chan error, 1)
	go func() {
		runDone <- r.runProcess([]string{"/bin/sh", "-c", script}, &startWg)
	}()

	startWg.Wait()

	if _, err := r.SendMsg([]byte("first")); err != nil {
		t.Fatalf("SendMsg 1: %v", err)
	}
	out1, err := r.ReceiveMsg(5)
	if err != nil {
		t.Fatalf("ReceiveMsg 1: %v", err)
	}
	if !strings.HasPrefix(string(out1), ConnectToServerMsg) {
		t.Fatalf("expected ConnectToServerMsg prefix, got %q", string(out1))
	}
	if !strings.Contains(string(out1), "echo:first\n") {
		t.Fatalf("expected command output in out1, got %q", string(out1))
	}

	if _, err := r.SendMsg([]byte("second")); err != nil {
		t.Fatalf("SendMsg 2: %v", err)
	}
	out2, err := r.ReceiveMsg(5)
	if err != nil {
		t.Fatalf("ReceiveMsg 2: %v", err)
	}
	if string(out2) != "echo:second\n" {
		t.Fatalf("out2 = %q, want %q", string(out2), "echo:second\n")
	}

	r.Stop()
	select {
	case runErr := <-runDone:
		if runErr != nil {
			t.Fatalf("runProcess returned error after Stop: %v", runErr)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("runProcess did not exit after Stop")
	}
}

func TestRunProcessStopWhenBufChanFullNoLeak(t *testing.T) {
	r := &MongoShell{
		logger:      slog.New(slog.NewTextHandler(io.Discard, nil)),
		BufChan:     make(chan []byte, 2),
		StopChan:    make(chan struct{}, 1),
		ShellBin:    "mongosh",
		startupWait: 40 * time.Millisecond,
	}

	var startWg sync.WaitGroup
	startWg.Add(1)
	runDone := make(chan error, 1)
	go func() {
		// Emit output continuously after startup with no ReceiveMsg consumer.
		runDone <- r.runProcess([]string{"/bin/sh", "-c", `sleep 0.1; i=0; while [ $i -lt 50 ]; do echo "line-$i"; i=$((i+1)); done; sleep 10`}, &startWg)
	}()

	startWg.Wait()
	time.Sleep(150 * time.Millisecond)
	r.Stop()

	select {
	case runErr := <-runDone:
		if runErr != nil {
			t.Fatalf("runProcess returned error: %v", runErr)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("runProcess hung when Stop called with full BufChan")
	}
}

func TestRunProcessGrandchildHoldingStdoutDoesNotHang(t *testing.T) {
	r := &MongoShell{
		logger:         slog.New(slog.NewTextHandler(io.Discard, nil)),
		BufChan:        make(chan []byte, 2),
		StopChan:       make(chan struct{}, 1),
		ShellBin:       "mongosh",
		startupWait:    2 * time.Second,
		drainAfterExit: 80 * time.Millisecond,
	}

	var startWg sync.WaitGroup
	startWg.Add(1)
	t0 := time.Now()
	err := r.runProcess([]string{"/bin/sh", "-c", `echo "fatal startup err" >&2; sleep 3 & exit 1`}, &startWg)
	elapsed := time.Since(t0)

	if err == nil {
		t.Fatal("expected startup error, got nil")
	}
	if !strings.Contains(err.Error(), "fatal startup err") {
		t.Fatalf("expected stderr captured despite leaked grandchild fd, got: %v", err)
	}
	if elapsed >= 1500*time.Millisecond {
		t.Fatalf("runProcess hung waiting on grandchild fd (%v)", elapsed)
	}
}

func TestRunProcessWithMySessionEarlyExit(t *testing.T) {
	pool := session.NewPool(slog.New(slog.NewTextHandler(io.Discard, nil)))
	s := pool.Add("rs_test_early_exit")

	badShell := &MongoShell{
		BufChan:     make(chan []byte, 2),
		StopChan:    make(chan struct{}, 1),
		ShellBin:    "mongosh",
		startupWait: 2 * time.Second,
	}
	err := s.Run(&funcJob{
		shell: badShell,
		argv:  []string{"/bin/sh", "-c", `echo "MongoServerError: Authentication failed." >&2; exit 1`},
	})
	if err == nil {
		t.Fatal("expected session.Run to return startup error")
	}
	if !strings.Contains(err.Error(), "MongoServerError: Authentication failed.") {
		t.Fatalf("unexpected error: %v", err)
	}
	if !s.IsStopped() {
		t.Fatal("session must be marked stopped immediately after startup failure")
	}

	// Subsequent Run on the same session token must start a fresh process cleanly.
	goodShell := &MongoShell{
		BufChan:     make(chan []byte, 2),
		StopChan:    make(chan struct{}, 1),
		ShellBin:    "mongosh",
		startupWait: 40 * time.Millisecond,
	}
	if err := s.Run(&funcJob{
		shell: goodShell,
		argv:  []string{"/bin/sh", "-c", `sleep 10`},
	}); err != nil {
		t.Fatalf("second session.Run failed: %v", err)
	}
	if s.IsStopped() {
		t.Fatal("session should be running after second Run succeeds")
	}
	s.Stop()
}
