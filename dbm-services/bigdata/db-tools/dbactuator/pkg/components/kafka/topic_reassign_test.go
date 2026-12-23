package kafka

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

// chdirTemp switches the test working directory to a temp dir and restores it after the test.
// cst.ProgressFile and cst.ThrottleFile are relative paths, so tests must isolate via cwd.
func chdirTemp(t *testing.T) string {
	t.Helper()
	oldWD, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	if err := os.Chdir(dir); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := os.Chdir(oldWD); err != nil {
			t.Errorf("restore working directory: %v", err)
		}
	})
	return dir
}

// TestReadThrottleRate_valid verifies that a valid positive integer is parsed correctly
func TestReadThrottleRate_valid(t *testing.T) {
	f := writeTempFile(t, "100000000\n")
	rate, err := readThrottleRate(f)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if rate != 100000000 {
		t.Fatalf("expected 100000000, got %d", rate)
	}
}

// TestReadThrottleRate_emptyFile verifies that an empty file returns an error
func TestReadThrottleRate_emptyFile(t *testing.T) {
	f := writeTempFile(t, "")
	if _, err := readThrottleRate(f); err == nil {
		t.Fatal("expected error for empty file, got nil")
	}
}

// TestReadThrottleRate_nonNumeric verifies that non-numeric content returns an error
func TestReadThrottleRate_nonNumeric(t *testing.T) {
	f := writeTempFile(t, "not-a-number")
	if _, err := readThrottleRate(f); err == nil {
		t.Fatal("expected error for non-numeric content, got nil")
	}
}

// TestReadThrottleRate_negative verifies that a negative value returns an error
func TestReadThrottleRate_negative(t *testing.T) {
	f := writeTempFile(t, "-1")
	if _, err := readThrottleRate(f); err == nil {
		t.Fatal("expected error for negative value, got nil")
	}
}

// TestReadThrottleRate_zero verifies that zero returns an error
func TestReadThrottleRate_zero(t *testing.T) {
	f := writeTempFile(t, "0")
	if _, err := readThrottleRate(f); err == nil {
		t.Fatal("expected error for zero value, got nil")
	}
}

// TestReadThrottleRate_largeValidValue verifies large positive values pass since web tickets have no upper limit
func TestReadThrottleRate_largeValidValue(t *testing.T) {
	f := writeTempFile(t, "10000000000") // 10 GB/s
	if _, err := readThrottleRate(f); err != nil {
		t.Fatalf("expected no error for large positive value, got: %v", err)
	}
}

// TestReadThrottleRate_semicolonInjection verifies that shell metacharacters in throttle_rate.txt are rejected
func TestReadThrottleRate_semicolonInjection(t *testing.T) {
	f := writeTempFile(t, "100;rm -rf /")
	if _, err := readThrottleRate(f); err == nil {
		t.Fatal("expected error for injection payload, got nil")
	}
}

// TestReadThrottleRate_fileNotExist verifies that a missing file returns an error
func TestReadThrottleRate_fileNotExist(t *testing.T) {
	if _, err := readThrottleRate("/nonexistent/path/throttle.txt"); err == nil {
		t.Fatal("expected error for missing file, got nil")
	}
}

// TestWriteAtomically_noBrokenRead verifies that the target file contains correct content and the .tmp file is removed
func TestWriteAtomically_noBrokenRead(t *testing.T) {
	dir := chdirTemp(t)
	path := filepath.Join(dir, "test.json")

	if err := writeAtomically(path, []byte(`{"ok":true}`)); err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("file not found after writeAtomically: %v", err)
	}
	if string(data) != `{"ok":true}` {
		t.Errorf("unexpected content: %s", data)
	}

	if _, err := os.Stat(path + ".tmp"); !os.IsNotExist(err) {
		t.Error("expected .tmp file to be gone after rename, but it still exists")
	}
}

// TestWriteProgress_inProgress verifies that in-progress status is written with correct fields and percentage
func TestWriteProgress_inProgress(t *testing.T) {
	dir := chdirTemp(t)

	writeProgress(3, 10, "my-topic", "in_progress")

	data, err := os.ReadFile(filepath.Join(dir, "progress.json"))
	if err != nil {
		t.Fatalf("progress.json not written: %v", err)
	}

	var p struct {
		Current      int     `json:"current"`
		Total        int     `json:"total"`
		Percent      float64 `json:"percent"`
		CurrentTopic string  `json:"current_topic"`
		Status       string  `json:"status"`
	}
	if err := json.Unmarshal(data, &p); err != nil {
		t.Fatalf("invalid JSON: %v", err)
	}

	if p.Current != 3 {
		t.Errorf("expected current=3, got %d", p.Current)
	}
	if p.Total != 10 {
		t.Errorf("expected total=10, got %d", p.Total)
	}
	if p.Status != "in_progress" {
		t.Errorf("expected status=in_progress, got %s", p.Status)
	}
	if p.CurrentTopic != "my-topic" {
		t.Errorf("expected current_topic=my-topic, got %s", p.CurrentTopic)
	}
	// percent = 3/10 * 100 = 30.0
	if p.Percent != 30.0 {
		t.Errorf("expected percent=30.0, got %f", p.Percent)
	}
}

// TestWriteProgress_completed verifies that completed status is written with 100% percentage
func TestWriteProgress_completed(t *testing.T) {
	dir := chdirTemp(t)

	writeProgress(5, 5, "", "completed")

	data, _ := os.ReadFile(filepath.Join(dir, "progress.json"))
	var p struct {
		Percent float64 `json:"percent"`
		Status  string  `json:"status"`
	}
	_ = json.Unmarshal(data, &p)

	if p.Percent != 100.0 {
		t.Errorf("expected percent=100.0, got %f", p.Percent)
	}
	if p.Status != "completed" {
		t.Errorf("expected status=completed, got %s", p.Status)
	}
}

// TestWriteProgress_zeroTotal verifies that total=0 does not panic (divide-by-zero guard)
func TestWriteProgress_zeroTotal(t *testing.T) {
	dir := chdirTemp(t)

	writeProgress(0, 0, "", "failed")

	data, _ := os.ReadFile(filepath.Join(dir, "progress.json"))
	var p struct {
		Percent float64 `json:"percent"`
	}
	_ = json.Unmarshal(data, &p)
	if p.Percent != 0.0 {
		t.Errorf("expected percent=0.0 when total=0, got %f", p.Percent)
	}
}

// TestCleanFiles_removesProgressFile verifies that progress.json is removed to prevent stale state being read
func TestCleanFiles_removesProgressFile(t *testing.T) {
	dir := chdirTemp(t)

	progressPath := filepath.Join(dir, "progress.json")
	if err := os.WriteFile(progressPath, []byte(`{"status":"completed"}`), 0644); err != nil {
		t.Fatal(err)
	}
	_ = os.WriteFile(filepath.Join(dir, "throttle_rate.txt"), []byte("100"), 0644)

	cleanFiles()

	if _, err := os.Stat(progressPath); !os.IsNotExist(err) {
		t.Error("expected progress.json to be removed by cleanFiles(), but it still exists")
	}
}

// TestBuildUpdateThrottleCmd_bootstrapIncludesAdditional verifies --bootstrap-server mode adds --additional
func TestBuildUpdateThrottleCmd_bootstrapIncludesAdditional(t *testing.T) {
	cmd := buildUpdateThrottleCmd(
		"/data/kafkaenv/kafka/bin/kafka-reassign-partitions.sh",
		"reassign-demo.json",
		450000000,
		"--bootstrap-server",
		"127.0.0.1:9092 --command-config /data/kafkaenv/kafka/client.properties ",
	)
	expected := "/data/kafkaenv/kafka/bin/kafka-reassign-partitions.sh --execute --additional " +
		"--reassignment-json-file reassign-demo.json --throttle 450000000 " +
		"--bootstrap-server 127.0.0.1:9092 --command-config /data/kafkaenv/kafka/client.properties "
	if cmd != expected {
		t.Fatalf("unexpected bootstrap throttle cmd:\ngot:  %s\nwant: %s", cmd, expected)
	}
}

// TestBuildUpdateThrottleCmd_zkOmitsAdditional verifies legacy --zookeeper mode does not pass --additional
func TestBuildUpdateThrottleCmd_zkOmitsAdditional(t *testing.T) {
	cmd := buildUpdateThrottleCmd(
		"/data/kafkaenv/kafka/bin/kafka-reassign-partitions.sh",
		"reassign-demo.json",
		100000000,
		"--zookeeper",
		"127.0.0.1:2181/",
	)
	expected := "/data/kafkaenv/kafka/bin/kafka-reassign-partitions.sh --execute " +
		"--reassignment-json-file reassign-demo.json --throttle 100000000 --zookeeper 127.0.0.1:2181/"
	if cmd != expected {
		t.Fatalf("unexpected zk throttle cmd:\ngot:  %s\nwant: %s", cmd, expected)
	}
}

// TestWaitForNewKraftBrokersUnfenced verifies polling waits until new broker transitions from fenced to unfenced
func TestWaitForNewKraftBrokersUnfenced(t *testing.T) {
	t.Run("waits until new broker becomes unfenced and ignores historical fenced ID", func(t *testing.T) {
		attempt := 0
		out, ids, err := waitForNewKraftBrokersUnfenced(func() (string, error) {
			attempt++
			if attempt < 3 {
				return `ID         HOST          PORT       RACK   STATE      ENDPOINT_TYPE
2          127.0.0.4     9092       100    fenced     broker
4          127.0.0.1     9092       100    unfenced   broker
`, nil
			}
			return `ID         HOST          PORT       RACK   STATE      ENDPOINT_TYPE
2          127.0.0.4     9092       100    fenced     broker
4          127.0.0.1     9092       100    unfenced   broker
8          127.0.0.4     9092       100    unfenced   broker
`, nil
		}, []string{"127.0.0.4"}, 5, time.Millisecond)
		if err != nil {
			t.Fatalf("unexpected error: %v", err)
		}
		if attempt != 3 || out == "" {
			t.Fatalf("expected success on attempt 3, got attempt=%d", attempt)
		}
		if !reflect.DeepEqual(ids, []int{8}) {
			t.Fatalf("ids = %v, want [8]", ids)
		}
	})

	t.Run("times out with explicit error if new broker stays fenced", func(t *testing.T) {
		_, _, err := waitForNewKraftBrokersUnfenced(func() (string, error) {
			return `ID         HOST          PORT       RACK   STATE      ENDPOINT_TYPE
4          127.0.0.1     9092       100    unfenced   broker
8          127.0.0.4     9092       100    fenced     broker
`, nil
		}, []string{"127.0.0.4"}, 2, time.Millisecond)
		if err == nil || !strings.Contains(err.Error(), "fenced") {
			t.Fatalf("expected explicit fenced timeout error, got: %v", err)
		}
	})
}

func TestResolveReassignTool(t *testing.T) {
	rollback := writeTempFile(t, `{"version":1,"partitions":[{"topic":"demo","partition":0,"replicas":[1,2]}]}`)
	for _, tc := range []struct {
		name, version, patch string
		zk, patched          bool
		wantErr              string
	}{
		{name: "legacy ZK ignores patch", version: "2.4.0", zk: true, patch: "exit 1"},
		{name: "3.8 stock bootstrap", version: "3.8.0"},
		{name: "4.1.2 missing patch", version: "4.1.2"},
		{name: "4.1.2 patched", version: "4.1.2", patch: "echo 4.1.2", patched: true},
		{name: "matching 3.8 wrapper", version: "3.8.0", patch: "echo 3.8.0", patched: true},
		{name: "mismatch", version: "4.1.1", patch: "echo 4.1.2", wantErr: "does not match"},
		{name: "invalid output", version: "4.1.2", patch: "echo invalid", wantErr: "does not match"},
		{name: "broken patch", version: "4.1.2", patch: "echo 'bad jar' >&2; exit 1", wantErr: "bad jar"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			stock := filepath.Join(dir, "stock.sh")
			patch := filepath.Join(dir, "dbm.sh")
			wantFlag := "--bootstrap-server"
			if tc.zk {
				wantFlag = "--zookeeper"
			}
			if err := os.WriteFile(stock, []byte("#!/bin/sh\necho '"+wantFlag+"' >&2\nexit 1\n"), 0755); err != nil {
				t.Fatal(err)
			}
			if tc.patch != "" {
				script := "#!/bin/sh\n[ \"$1\" = --version ] || exit 2\n" + tc.patch + "\n"
				if err := os.WriteFile(patch, []byte(script), 0755); err != nil {
					t.Fatal(err)
				}
			}
			tool, err := resolveReassignTool(tc.version, stock, patch)
			if tc.wantErr != "" {
				if err == nil || !strings.Contains(err.Error(), tc.wantErr) {
					t.Fatalf("expected error containing %q, got %v", tc.wantErr, err)
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			wantBin := stock
			if tc.patched {
				wantBin = patch
			}
			if tool.bin != wantBin || tool.flag != wantFlag || tool.checkOfflineSources != (!tc.zk && !tc.patched) {
				t.Fatalf("unexpected tool selection: %+v", tool)
			}
			if !tool.shouldThrottle(rollback, map[string]bool{"1": true, "2": true}) || !tool.shouldThrottle(rollback, nil) {
				t.Fatal("online or unknown sources should retain throttling")
			}
			throttle := tool.shouldThrottle(rollback, map[string]bool{"1": true, "3": true})
			if throttle != (tc.zk || tc.patched) {
				t.Fatalf("unexpected throttle decision for offline broker 2: %v", throttle)
			}
			execute := buildExecuteReassignCmd(tool.bin, "plan.json", 10000, tool.flag, "endpoint", throttle)
			verify := buildVerifyReassignCmd(tool.bin, "plan.json", tool.flag, "endpoint", !throttle)
			if strings.Contains(execute, "--throttle 10000") != throttle || strings.Contains(verify, "--preserve-throttles") == throttle {
				t.Fatalf("inconsistent throttle flags: %s; %s", execute, verify)
			}
			if tc.patched {
				update := buildUpdateThrottleCmd(tool.bin, "plan.json", 20000, tool.flag, "endpoint")
				if !strings.HasPrefix(update, patch+" --execute --additional ") || !strings.Contains(update, "--throttle 20000") {
					t.Fatalf("unexpected patched update: %s", update)
				}
			}
		})
	}
}

// TestPlanReferencesOfflineBrokerAndCmdBuilders verifies offline source broker detection omits --throttle and preserves throttles on verify
func TestPlanReferencesOfflineBrokerAndCmdBuilders(t *testing.T) {
	dir := t.TempDir()
	rollbackFile := filepath.Join(dir, "rollback-demo.json")
	content := `{"version":1,"partitions":[{"topic":"demo","partition":0,"replicas":[4,5]}]}`
	if err := os.WriteFile(rollbackFile, []byte(content), 0644); err != nil {
		t.Fatal(err)
	}

	// Broker 5 is offline/fenced -> detected
	hasOffline, offlineIDs := planReferencesOfflineBroker(rollbackFile, map[string]bool{"4": true, "6": true})
	if !hasOffline || !reflect.DeepEqual(offlineIDs, []int{5}) {
		t.Fatalf("expected offline broker [5], got (%v, %v)", hasOffline, offlineIDs)
	}

	// All brokers live -> false
	hasOffline, offlineIDs = planReferencesOfflineBroker(rollbackFile, map[string]bool{"4": true, "5": true, "6": true})
	if hasOffline || len(offlineIDs) != 0 {
		t.Fatalf("expected no offline brokers, got (%v, %v)", hasOffline, offlineIDs)
	}

	execNoThrottle := buildExecuteReassignCmd(
		"/data/kafkaenv/kafka/bin/kafka-reassign-partitions.sh",
		"reassign-demo.json",
		100000000,
		"--bootstrap-server",
		"'127.0.0.1:9092'",
		false,
	)
	if strings.Contains(execNoThrottle, "--throttle") {
		t.Fatalf("expected no --throttle when source broker offline, got: %s", execNoThrottle)
	}

	verifyPreserve := buildVerifyReassignCmd(
		"/data/kafkaenv/kafka/bin/kafka-reassign-partitions.sh",
		"reassign-demo.json",
		"--bootstrap-server",
		"'127.0.0.1:9092'",
		true,
	)
	if !strings.Contains(verifyPreserve, "--preserve-throttles") {
		t.Fatalf("expected --preserve-throttles on verify when throttle omitted, got: %s", verifyPreserve)
	}
}

// writeTempFile creates a temp file with the given content and returns its path
func writeTempFile(t *testing.T, content string) string {
	t.Helper()
	f, err := os.CreateTemp(t.TempDir(), "throttle-*.txt")
	if err != nil {
		t.Fatal(err)
	}
	if _, err := f.WriteString(content); err != nil {
		t.Fatal(err)
	}
	_ = f.Close()
	return f.Name()
}
