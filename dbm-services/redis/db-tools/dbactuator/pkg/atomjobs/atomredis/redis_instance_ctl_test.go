package atomredis

import (
	"bytes"
	"errors"
	"strings"
	"testing"
	"time"

	"dbm-services/common/go-pubpkg/logger"
)

func TestWaitRedisStopped(t *testing.T) {
	restore := func() {
		origPoll := stopWaitPollInterval
		origLog := stopWaitLogInterval
		origPortFn := checkPortInUseFn
		origProcFn := checkRedisProcAliveFn
		t.Cleanup(func() {
			stopWaitPollInterval = origPoll
			stopWaitLogInterval = origLog
			checkPortInUseFn = origPortFn
			checkRedisProcAliveFn = origProcFn
		})
	}

	t.Run("slow shutdown succeeds after many polls and emits periodic progress logs", func(t *testing.T) {
		restore()
		stopWaitPollInterval = 5 * time.Millisecond
		stopWaitLogInterval = 15 * time.Millisecond

		polls := 0
		checkPortInUseFn = func(ip string, port int) (bool, error) {
			polls++
			// Stay in use for 8 polls (simulating >6 polls / >12s slow shutdown)
			return polls <= 8, nil
		}
		checkRedisProcAliveFn = func(ip string, port int) (bool, error) {
			return polls <= 8, nil
		}

		var logBuf bytes.Buffer
		log := logger.New(&logBuf, false, logger.InfoLevel)
		if err := waitRedisStopped("1.1.1.1", 30000, 500*time.Millisecond, log); err != nil {
			t.Fatalf("expected slow shutdown to succeed, got err: %v", err)
		}
		if polls != 9 {
			t.Fatalf("expected 9 polls before stop completed, got %d", polls)
		}
		logs := logBuf.String()
		if !strings.Contains(logs, "waiting for redis instance(1.1.1.1:30000) to stop") {
			t.Fatalf("expected periodic progress log, got: %s", logs)
		}
		if !strings.Contains(logs, "stop redis instance(1.1.1.1:30000) success") {
			t.Fatalf("expected success log, got: %s", logs)
		}
	})

	t.Run("port closes before process exits (TendisPlus RocksDB teardown)", func(t *testing.T) {
		restore()
		stopWaitPollInterval = 5 * time.Millisecond
		stopWaitLogInterval = 10 * time.Millisecond

		polls := 0
		checkPortInUseFn = func(ip string, port int) (bool, error) {
			polls++
			return polls <= 1, nil
		}
		checkRedisProcAliveFn = func(ip string, port int) (bool, error) {
			// Process stays alive 4 polls longer after TCP port closes
			return polls <= 5, nil
		}

		var logBuf bytes.Buffer
		log := logger.New(&logBuf, false, logger.InfoLevel)
		if err := waitRedisStopped("1.1.1.1", 30000, 500*time.Millisecond, log); err != nil {
			t.Fatalf("expected wait to succeed once process exits, got err: %v", err)
		}
		if polls != 6 {
			t.Fatalf("expected wait to continue until process exited on poll 6, got %d", polls)
		}
		if !strings.Contains(logBuf.String(), "port_in_use=false process_alive=true") {
			t.Fatalf("expected progress log showing port_in_use=false process_alive=true, got: %s", logBuf.String())
		}
	})

	t.Run("timeout reports both port in use and process running", func(t *testing.T) {
		restore()
		stopWaitPollInterval = 5 * time.Millisecond
		stopWaitLogInterval = 100 * time.Millisecond
		checkPortInUseFn = func(string, int) (bool, error) { return true, nil }
		checkRedisProcAliveFn = func(string, int) (bool, error) { return true, nil }

		var logBuf bytes.Buffer
		log := logger.New(&logBuf, false, logger.InfoLevel)
		err := waitRedisStopped("1.1.1.1", 30000, 20*time.Millisecond, log)
		if err == nil {
			t.Fatal("expected timeout error")
		}
		if !strings.Contains(err.Error(), "port:30000 still in use and process still running") {
			t.Fatalf("unexpected error message: %v", err)
		}
	})

	t.Run("timeout reports port closed but process still running", func(t *testing.T) {
		restore()
		stopWaitPollInterval = 5 * time.Millisecond
		stopWaitLogInterval = 100 * time.Millisecond
		checkPortInUseFn = func(string, int) (bool, error) { return false, nil }
		checkRedisProcAliveFn = func(string, int) (bool, error) { return true, nil }

		var logBuf bytes.Buffer
		log := logger.New(&logBuf, false, logger.InfoLevel)
		err := waitRedisStopped("1.1.1.1", 30000, 20*time.Millisecond, log)
		if err == nil {
			t.Fatal("expected timeout error")
		}
		if !strings.Contains(err.Error(), "port:30000 closed but instance process still running") {
			t.Fatalf("unexpected error message: %v", err)
		}
	})

	t.Run("timeout reports port in use without matching local redis process", func(t *testing.T) {
		restore()
		stopWaitPollInterval = 5 * time.Millisecond
		stopWaitLogInterval = 100 * time.Millisecond
		checkPortInUseFn = func(string, int) (bool, error) { return true, nil }
		checkRedisProcAliveFn = func(string, int) (bool, error) { return false, nil }

		var logBuf bytes.Buffer
		log := logger.New(&logBuf, false, logger.InfoLevel)
		err := waitRedisStopped("1.1.1.1", 30000, 20*time.Millisecond, log)
		if err == nil {
			t.Fatal("expected timeout error")
		}
		if !strings.Contains(err.Error(), "port:30000 still in use (no matching local redis process)") {
			t.Fatalf("unexpected error message: %v", err)
		}
	})

	t.Run("probe errors are propagated immediately", func(t *testing.T) {
		restore()
		stopWaitPollInterval = 5 * time.Millisecond
		procErr := errors.New("proc unreadable")
		checkPortInUseFn = func(string, int) (bool, error) { return false, nil }
		checkRedisProcAliveFn = func(string, int) (bool, error) { return false, procErr }

		var logBuf bytes.Buffer
		log := logger.New(&logBuf, false, logger.InfoLevel)
		err := waitRedisStopped("1.1.1.1", 30000, 100*time.Millisecond, log)
		if !errors.Is(err, procErr) {
			t.Fatalf("expected procErr, got: %v", err)
		}
	})
}
