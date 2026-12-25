/**
 * MIT License
 *
 * Copyright (c) 2023 Tencent BlueKing
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

package switchlogger

import (
	"context"
	"errors"
	"fmt"
	"math/rand/v2"
	"os"
	"slices"
	"strconv"
	"sync"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/storage"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
)

// database connection configuration with environment variable support
var testConfig = struct {
	IP     string
	Port   int
	User   string
	Passwd string
}{
	IP:     getEnvWithDefault("DB_TEST_IP", "127.0.0.1"),
	Port:   getEnvAsIntWithDefault("DB_TEST_PORT", 3306),
	User:   getEnvWithDefault("DB_TEST_USER", "test_user"),
	Passwd: getEnvWithDefault("DB_TEST_PASSWD", "test_password"),
}

// stressResult collects the result of one switch task or one switch goroutine inside a task
type stressResult struct {
	openCost      time.Duration
	closeCost     time.Duration
	openErr       error
	appendCosts   []time.Duration
	appendErrs    []error
	appendSuccCnt int
	appendFailCnt int
}

// merge accumulates another result into r, callers must guard it with a mutex
func (r *stressResult) merge(other *stressResult) {
	r.appendCosts = append(r.appendCosts, other.appendCosts...)
	r.appendErrs = append(r.appendErrs, other.appendErrs...)
	r.appendSuccCnt += other.appendSuccCnt
	r.appendFailCnt += other.appendFailCnt
}

// Helper function to get environment variable with default value
func getEnvWithDefault(key, defaultValue string) string {
	if value := os.Getenv(key); value != "" {
		return value
	}
	return defaultValue
}

// Helper function to get environment variable as integer with default value
func getEnvAsIntWithDefault(key string, defaultValue int) int {
	if value := os.Getenv(key); value != "" {
		if intValue, err := strconv.Atoi(value); err == nil {
			return intValue
		}
	}
	return defaultValue
}

// summarizeDurations returns avg/p50/p99/max of the durations
func summarizeDurations(costs []time.Duration) string {
	if len(costs) == 0 {
		return "no samples"
	}

	sorted := slices.Clone(costs)
	slices.Sort(sorted)

	var sum time.Duration
	for _, c := range sorted {
		sum += c
	}
	percentile := func(p float64) time.Duration {
		idx := int(float64(len(sorted)-1) * p)
		return sorted[idx]
	}
	return fmt.Sprintf("avg=%s, p50=%s, p99=%s, max=%s",
		sum/time.Duration(len(sorted)), percentile(0.50), percentile(0.99), sorted[len(sorted)-1])
}

// TestLogToDbHandler tests complete open-close cycle
func TestLogToDbHandler(t *testing.T) {
	for i := 1; i <= 3; i++ {
		t.Run(fmt.Sprintf("Cycle test iteration %d", i), func(t *testing.T) {
			handler := NewLogToDbHandler("tcp",
				testConfig.IP,
				testConfig.Port,
				testConfig.User,
				testConfig.Passwd,
				SwitchLogDefaultDbWriteTimeout,
				SwitchLogDefaultDbConnectTimeout,
				SwitchLogDefaultDbOpenCheckTimeout)

			// Open connection
			err := handler.Open()
			if err != nil {
				t.Fatalf("Open failed on iteration %d: %v", i, err)
			}
			t.Logf("Open succeeded on iteration %d", i)

			// Write test record
			record := &hamodel.DbSwitchingLog{
				BkBizID:     123,
				BkCloudID:   0,
				DbIP:        "127.0.0.1",
				DbPort:      3306,
				ClusterName: "test-cluster",
				DbTypeName:  "mysql",
				Level:       "info",
				Content:     fmt.Sprintf("test record %d", i),
				CreatedTime: time.Now(),
			}

			err = handler.Append(record)
			if err != nil {
				t.Fatalf("Append failed on iteration %d: %v", i, err)
			}
			t.Logf("Append succeeded on iteration %d", i)

			// Close drains the buffered record to database
			handler.Close()
		})
	}

	t.Log("Complete open-close cycle test finished, please check if there are 3 test records in the database")
}

// TestLogToStdHandler tests the default switch logger
func TestLogToStdHandler(t *testing.T) {
	for i := 1; i <= 3; i++ {
		t.Run(fmt.Sprintf("Cycle test iteration %d", i), func(t *testing.T) {
			handler := NewLogToStdHandler()

			// Write test record
			record := &hamodel.DbSwitchingLog{
				BkBizID:     123,
				BkCloudID:   0,
				DbIP:        "127.0.0.1",
				DbPort:      3306,
				ClusterName: "test-cluster",
				DbTypeName:  "mysql",
				Level:       "info",
				Content:     fmt.Sprintf("test record %d", i),
				CreatedTime: time.Now(),
			}

			err := handler.Append(record)
			if err != nil {
				t.Fatalf("Append failed on iteration %d: %v", i, err)
			}
			t.Logf("Append succeeded on iteration %d", i)
		})
	}

	t.Log("test finished, please check if there are 3 test records in the console")
}

// TestLogToDbHandlerConcurrentStress simulates concurrent switch tasks. A switch task owns exactly
// one switch logger, just like a real switch request; the goroutines inside a task share it and
// each of them keeps writing records with a random interval in between.
func TestLogToDbHandlerConcurrentStress(t *testing.T) {
	// stress test configuration
	const (
		switchTaskNum             = 2
		switchGoroutineNumPerTask = 3000
		recordsPerGoroutine       = 40
		maxAppendInterval         = 500 * time.Millisecond
		maxReportedErrorsNum      = 20
	)

	if testing.Short() {
		t.Skip("skip stress test in short mode")
	}

	runID := time.Now().UnixNano()
	taskResults := make([]stressResult, switchTaskNum)

	startC := make(chan struct{})
	var wg sync.WaitGroup
	for taskIdx := 0; taskIdx < switchTaskNum; taskIdx++ {
		wg.Add(1)
		go func(taskIdx int) {
			defer wg.Done()
			taskRes := &taskResults[taskIdx]

			// one switch task owns one handler, opened once and shared by its goroutines
			handler := NewLogToDbHandler("tcp",
				testConfig.IP,
				testConfig.Port,
				testConfig.User,
				testConfig.Passwd,
				SwitchLogDefaultDbWriteTimeout,
				SwitchLogDefaultDbConnectTimeout,
				SwitchLogDefaultDbOpenCheckTimeout)

			// all tasks start at the same time
			<-startC

			openStart := time.Now()
			taskRes.openErr = handler.Open()
			taskRes.openCost = time.Since(openStart)
			if taskRes.openErr != nil {
				return
			}
			defer func() {
				closeStart := time.Now()
				handler.Close()
				taskRes.closeCost = time.Since(closeStart)
			}()

			var taskWg sync.WaitGroup
			var mu sync.Mutex
			for g := 0; g < switchGoroutineNumPerTask; g++ {
				taskWg.Add(1)
				go func(g int) {
					defer taskWg.Done()

					local := stressResult{}
					for seq := 1; seq <= recordsPerGoroutine; seq++ {
						if seq > 1 {
							time.Sleep(rand.N(maxAppendInterval))
						}

						record := &hamodel.DbSwitchingLog{
							BkBizID:     123,
							BkCloudID:   0,
							DbIP:        "127.0.0.1",
							DbPort:      20000 + taskIdx*switchGoroutineNumPerTask + g,
							ClusterName: "stress-test-cluster",
							DbTypeName:  "mysql",
							Level:       "info",
							Content: fmt.Sprintf("stress run %d task %d goroutine %d record %d",
								runID, taskIdx, g, seq),
							CreatedTime: time.Now(),
						}

						appendStart := time.Now()
						err := handler.Append(record)
						local.appendCosts = append(local.appendCosts, time.Since(appendStart))
						if err != nil {
							local.appendFailCnt++
							local.appendErrs = append(local.appendErrs,
								fmt.Errorf("task %d goroutine %d record %d: %w", taskIdx, g, seq, err))
							continue
						}
						local.appendSuccCnt++
					}

					mu.Lock()
					taskRes.merge(&local)
					mu.Unlock()
				}(g)
			}
			taskWg.Wait()
		}(taskIdx)
	}

	begin := time.Now()
	close(startC)
	wg.Wait()
	totalCost := time.Since(begin)

	var (
		openFailCnt   int
		appendSuccCnt int
		appendFailCnt int
		openCosts     []time.Duration
		closeCosts    []time.Duration
		appendCosts   []time.Duration
		errs          []error
	)
	for i := range taskResults {
		res := &taskResults[i]
		if res.openErr != nil {
			openFailCnt++
			errs = append(errs, fmt.Errorf("task %d open: %w", i, res.openErr))
			continue
		}
		openCosts = append(openCosts, res.openCost)
		closeCosts = append(closeCosts, res.closeCost)
		appendSuccCnt += res.appendSuccCnt
		appendFailCnt += res.appendFailCnt
		appendCosts = append(appendCosts, res.appendCosts...)
		errs = append(errs, res.appendErrs...)
	}

	t.Logf("stress run id: %d, switch tasks: %d, goroutines per task: %d, records per goroutine: %d, "+
		"total records: %d, total cost: %s",
		runID, switchTaskNum, switchGoroutineNumPerTask, recordsPerGoroutine,
		appendSuccCnt+appendFailCnt, totalCost)
	t.Logf("open:   total=%d, fail=%d, %s",
		switchTaskNum, openFailCnt, summarizeDurations(openCosts))
	t.Logf("close:  total=%d, %s",
		len(closeCosts), summarizeDurations(closeCosts))
	t.Logf("append: total=%d, success=%d, fail=%d, %s",
		appendSuccCnt+appendFailCnt, appendSuccCnt, appendFailCnt, summarizeDurations(appendCosts))

	for i, err := range errs {
		if i >= maxReportedErrorsNum {
			t.Logf("... %d more errors omitted", len(errs)-maxReportedErrorsNum)
			break
		}
		t.Logf("error: %v", err)
	}

	expected := switchTaskNum * switchGoroutineNumPerTask * recordsPerGoroutine
	if openFailCnt > 0 || appendSuccCnt != expected {
		t.Fatalf("stress test failed, open failures: %d, append success: %d/%d", openFailCnt, appendSuccCnt, expected)
	}
	t.Logf("stress test finished, please check if there are %d records whose content contains 'stress run %d'",
		expected, runID)
}

// TestNewLogToDbHandlerFromConfig checks that every switch-log tuning knob is read from
// analysis config, and that invalid values fall back to the built-in defaults.
func TestNewLogToDbHandlerFromConfig(t *testing.T) {
	oldCfg := config.Cfg
	defer func() { config.Cfg = oldCfg }()

	config.Cfg.Storage.Endpoint = "tcp://127.0.0.1:3306"
	common := &config.Cfg.Workflow.SwitchFlow.Common
	common.SwitchLogWriteTimeout = 2 * time.Second
	common.DbConnectTimeout = 4 * time.Second
	common.SwitchLogOpenCheckTimeout = 6 * time.Second
	common.SwitchLogBatchSize = 128
	common.SwitchLogFlushInterval = 500 * time.Millisecond
	common.SwitchLogQueueSize = 8192
	common.SwitchLogCloseTimeout = 30 * time.Second

	hdl, err := NewLogToDbHandlerFromConfig()
	if err != nil {
		t.Fatalf("NewLogToDbHandlerFromConfig failed: %v", err)
	}
	if hdl.writeTimeout != 2*time.Second || hdl.connectTimeout != 4*time.Second ||
		hdl.openCheckTimeout != 6*time.Second || hdl.batchSize != 128 ||
		hdl.flushInterval != 500*time.Millisecond || hdl.queueSize != 8192 ||
		hdl.closeTimeout != 30*time.Second {
		t.Fatalf("config values not applied: %+v", hdl)
	}

	common.SwitchLogWriteTimeout = 0
	common.DbConnectTimeout = 0
	common.SwitchLogOpenCheckTimeout = 0
	common.SwitchLogBatchSize = 0
	common.SwitchLogFlushInterval = 0
	common.SwitchLogQueueSize = 0
	common.SwitchLogCloseTimeout = 0

	hdl, err = NewLogToDbHandlerFromConfig()
	if err != nil {
		t.Fatalf("NewLogToDbHandlerFromConfig with defaults failed: %v", err)
	}
	if hdl.writeTimeout != SwitchLogDefaultDbWriteTimeout ||
		hdl.connectTimeout != SwitchLogDefaultDbConnectTimeout ||
		hdl.openCheckTimeout != SwitchLogDefaultDbOpenCheckTimeout ||
		hdl.batchSize != switchLogDefaultBatchSize ||
		hdl.flushInterval != switchLogDefaultFlushInterval ||
		hdl.queueSize != switchLogDefaultQueueSize ||
		hdl.closeTimeout != switchLogDefaultCloseTimeout {
		t.Fatalf("default values not applied: %+v", hdl)
	}
}

// TestLogToDbHandlerCloseStopsAtDeadlineWithBlockedWrite checks that Close returns at
// closeTimeout even when a write never releases the write slot, and that a concurrent
// Flush is cancelled by the same deadline.
func TestLogToDbHandlerCloseStopsAtDeadlineWithBlockedWrite(t *testing.T) {
	hdl := NewLogToDbHandler("tcp", "127.0.0.1", 3306, "", "", 10*time.Second, time.Second, time.Second)
	hdl.closeTimeout = 200 * time.Millisecond
	hdl.flushInterval = 10 * time.Millisecond
	hdl.logDb = &storage.DbhaData{}
	hdl.startFlusher()

	// hold the write slot so both the flusher and Flush block acquiring it
	hdl.writeSem <- struct{}{}
	defer func() { <-hdl.writeSem }()

	if err := hdl.Append(&hamodel.DbSwitchingLog{}); err != nil {
		t.Fatalf("Append failed: %v", err)
	}
	waitUntil := time.Now().Add(time.Second)
	for {
		hdl.mu.Lock()
		empty := len(hdl.buf) == 0
		hdl.mu.Unlock()
		if empty {
			break
		}
		if time.Now().After(waitUntil) {
			t.Fatal("flusher did not take the buffered record")
		}
		time.Sleep(time.Millisecond)
	}

	flushCtx, cancelFlush := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancelFlush()
	flushErr := make(chan error, 1)
	go func() { flushErr <- hdl.Flush(flushCtx) }()

	begin := time.Now()
	hdl.Close()
	elapsed := time.Since(begin)

	if elapsed < hdl.closeTimeout || elapsed > hdl.closeTimeout+500*time.Millisecond {
		t.Fatalf("Close took %s, want around %s", elapsed, hdl.closeTimeout)
	}
	select {
	case err := <-flushErr:
		if !errors.Is(err, context.Canceled) {
			t.Fatalf("Flush got %v, want context.Canceled", err)
		}
	case <-time.After(time.Second):
		t.Fatal("Flush was not cancelled by Close")
	}

	// the pool must be closed even while the write slot is still held
	waitUntil = time.Now().Add(time.Second)
	for {
		hdl.mu.Lock()
		closed := hdl.logDb == nil
		hdl.mu.Unlock()
		if closed {
			break
		}
		if time.Now().After(waitUntil) {
			t.Fatal("database pool was not closed while the write slot was still held")
		}
		time.Sleep(time.Millisecond)
	}
}
