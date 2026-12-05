package logical

import (
	"os"
	"path/filepath"
	"testing"
)

func TestCountDuplicateKeyErrors(t *testing.T) {
	logFile := filepath.Join(t.TempDir(), "restore.log")
	body := "2026-01-01T00:00:00.000+0800\tcontinuing through error: E11000 duplicate key error collection: db.c index: _id_ dup key: { _id: 1 }\n" +
		"2026-01-01T00:00:01.000+0800\tcontinuing through error: E11000 duplicate key error collection: db.c index: _id_ dup key: { _id: 2 }\n" +
		"2026-01-01T00:00:02.000+0800\tfinished restoring db.c (10 documents, 2 failures)\n"
	if err := os.WriteFile(logFile, []byte(body), 0644); err != nil {
		t.Fatal(err)
	}
	count, err := CountDuplicateKeyErrors(logFile)
	if err != nil {
		t.Fatal(err)
	}
	if count != 2 {
		t.Fatalf("expected 2 duplicate key errors, got %d", count)
	}
	if _, err := CountDuplicateKeyErrors(filepath.Join(t.TempDir(), "missing.log")); err == nil {
		t.Fatal("missing log file must return error")
	}
}
