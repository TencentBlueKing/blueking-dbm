package logger

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

func resetLogger() {
	slogger = nil
	logFile = nil
	enabled = false
	once = sync.Once{}
}

func TestInit_NoEnv(t *testing.T) {
	resetLogger()

	os.Unsetenv(envKey)
	result := Init()
	if result {
		t.Error("Init() should return false when MCPORTER_LOG is not set")
	}
	if Enabled() {
		t.Error("Enabled() should return false when MCPORTER_LOG is not set")
	}
}

func TestInit_WithEnv(t *testing.T) {
	resetLogger()

	logPath := filepath.Join(t.TempDir(), "test.log")
	os.Setenv(envKey, logPath)
	defer os.Unsetenv(envKey)

	result := Init()
	if !result {
		t.Error("Init() should return true when MCPORTER_LOG is set")
	}
	if !Enabled() {
		t.Error("Enabled() should return true after Init with valid log file")
	}

	Close()
}

func TestLog_WritesEntry(t *testing.T) {
	resetLogger()

	logPath := filepath.Join(t.TempDir(), "test.log")
	os.Setenv(envKey, logPath)
	defer os.Unsetenv(envKey)

	Init()
	defer Close()

	Log("call", "test-server", "test-tool", map[string]interface{}{"key": "value", "num": float64(42)}, "1.5s", "success", "")

	// Close to flush
	Close()

	// Read and verify
	data, err := os.ReadFile(logPath)
	if err != nil {
		t.Fatalf("failed to read log file: %v", err)
	}

	content := strings.TrimSpace(string(data))
	var logged map[string]interface{}
	if err := json.Unmarshal([]byte(content), &logged); err != nil {
		t.Fatalf("failed to parse log entry: %v\ncontent: %s", err, content)
	}

	// slog JSON output has "time", "level", "msg" plus our attrs
	if logged["command"] != "call" {
		t.Errorf("command = %v, want %q", logged["command"], "call")
	}
	if logged["server"] != "test-server" {
		t.Errorf("server = %v, want %q", logged["server"], "test-server")
	}
	if logged["tool"] != "test-tool" {
		t.Errorf("tool = %v, want %q", logged["tool"], "test-tool")
	}
	if logged["exit_status"] != "success" {
		t.Errorf("exit_status = %v, want %q", logged["exit_status"], "success")
	}
	if logged["duration"] != "1.5s" {
		t.Errorf("duration = %v, want %q", logged["duration"], "1.5s")
	}
	if logged["time"] == nil {
		t.Error("time field should be present (slog auto-fills)")
	}
	if logged["msg"] != "mcporter" {
		t.Errorf("msg = %v, want %q", logged["msg"], "mcporter")
	}
}

func TestLog_MultipleEntries(t *testing.T) {
	resetLogger()

	logPath := filepath.Join(t.TempDir(), "test.log")
	os.Setenv(envKey, logPath)
	defer os.Unsetenv(envKey)

	Init()
	defer Close()

	Log("list", "s1", "", nil, "100ms", "success", "")
	Log("call", "s2", "t1", nil, "200ms", "error", "timeout")
	Log("desc", "s3", "t2", nil, "50ms", "success", "")

	Close()

	data, err := os.ReadFile(logPath)
	if err != nil {
		t.Fatalf("failed to read log file: %v", err)
	}

	lines := strings.Split(strings.TrimSpace(string(data)), "\n")
	if len(lines) != 3 {
		t.Fatalf("expected 3 log lines, got %d:\n%s", len(lines), string(data))
	}

	// Verify each line is valid JSON
	for i, line := range lines {
		var entry map[string]interface{}
		if err := json.Unmarshal([]byte(line), &entry); err != nil {
			t.Errorf("line %d is not valid JSON: %v", i, err)
		}
	}

	// Verify second entry has error
	var entry2 map[string]interface{}
	json.Unmarshal([]byte(lines[1]), &entry2)
	if entry2["error"] != "timeout" {
		t.Errorf("entry 2 error = %v, want %q", entry2["error"], "timeout")
	}
}

func TestLog_WhenDisabled(t *testing.T) {
	resetLogger()

	os.Unsetenv(envKey)
	Init()

	// Should not panic
	Log("call", "s", "t", nil, "1ms", "success", "")
}

func TestLog_OmitsEmptyFields(t *testing.T) {
	resetLogger()

	logPath := filepath.Join(t.TempDir(), "test.log")
	os.Setenv(envKey, logPath)
	defer os.Unsetenv(envKey)

	Init()
	defer Close()

	// Log with minimal fields
	Log("list", "", "", nil, "10ms", "success", "")

	Close()

	data, err := os.ReadFile(logPath)
	if err != nil {
		t.Fatalf("failed to read log file: %v", err)
	}

	content := strings.TrimSpace(string(data))
	// Empty server/tool/args/error should not appear in output
	if strings.Contains(content, `"server"`) {
		t.Error("empty server should not appear in log")
	}
	if strings.Contains(content, `"tool"`) {
		t.Error("empty tool should not appear in log")
	}
	if strings.Contains(content, `"args"`) {
		t.Error("nil args should not appear in log")
	}
	if strings.Contains(content, `"error"`) {
		t.Error("empty error should not appear in log")
	}
}

func TestInit_InvalidPath(t *testing.T) {
	resetLogger()

	os.Setenv(envKey, "/nonexistent/path/that/should/not/exist/log.log")
	defer os.Unsetenv(envKey)

	result := Init()
	if result {
		t.Error("Init() should return false when log file cannot be opened")
		Close()
	}
}
