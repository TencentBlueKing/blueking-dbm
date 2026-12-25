/**
 * MIT License
 *
 * Copyright (c) 2023 腾讯蓝鲸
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
	"fmt"
	"sync"
	"sync/atomic"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/storage"
	"dbm-services/common/dbha-v2/pkg/gerrors"
	"dbm-services/common/dbha-v2/pkg/hanet"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"

	"gorm.io/gorm"
)

const (
	// TCP dial deadline in DSN (go-sql-driver "timeout"; does not cap handshake/read alone).
	SwitchLogDefaultDbConnectTimeout = 3 * time.Second
	// Bound for schema/table checks executed during Open (information_schema + USE + HasTable).
	SwitchLogDefaultDbOpenCheckTimeout = 10 * time.Second
	SwitchLogDefaultDbWriteTimeout     = 1 * time.Second

	// switchLogDefaultBatchSize is the buffer length that immediately triggers a flush.
	switchLogDefaultBatchSize = 64
	// switchLogDefaultFlushInterval bounds how long a record stays buffered when the buffer
	// never reaches switchLogDefaultBatchSize.
	switchLogDefaultFlushInterval = 200 * time.Millisecond
	// switchLogDefaultQueueSize caps the buffer. Records beyond it are dropped instead of
	// blocking the switching flow. A record is roughly a few hundred bytes (the struct itself
	// plus its content string), so the cap costs about 32MB in the worst case.
	switchLogDefaultQueueSize = 64000
	// switchLogDefaultCloseTimeout caps how long Close waits for the flusher to drain.
	// Per-batch write timeouts can add up to minutes with a full buffer, so a global bound
	// keeps switch completion and shutdown from hanging on a slow database: at the deadline
	// Close cancels in-flight writes and returns without waiting for writeMu.
	switchLogDefaultCloseTimeout = 60 * time.Second
)

// LogToDbHandler writes switch log to database.
//
// Records are not written synchronously: Append only buffers the record in memory, and a single
// flusher goroutine writes them to database in batches, either when the buffer reaches batchSize
// or when flushInterval elapses. So Append reports whether the record was accepted, not whether
// it is already persisted; close and Flush drain the buffer.
type LogToDbHandler struct {
	// the connection information of the switch log database

	Proto  string
	Ip     string
	Port   int
	User   string
	Passwd string

	// the mysql instance for writing switch log
	logDb *storage.DbhaData

	// mu guards buf, closed and the two signal channels below. It is only held for in-memory
	// operations, never across a database write.
	mu     sync.Mutex
	buf    []*hamodel.DbSwitchingLog
	closed bool

	// writeSem serializes database writes between the flusher goroutine and Flush.
	// A channel instead of a mutex lets an acquiring write stop on context cancellation.
	writeSem chan struct{}
	// flusherWg waits for the flusher goroutine to exit on close.
	flusherWg sync.WaitGroup
	// notifyC wakes the flusher up when the buffer reaches batchSize. It carries a signal only,
	// never the records, so a full channel simply means "already scheduled".
	notifyC chan struct{}
	// closeC stops the flusher after it drains the buffer.
	closeC chan struct{}
	// writeCtx is the parent of every database write; Close cancels it when the drain
	// finishes or its deadline hits so the flusher and any concurrent Flush stop together.
	writeCtx    context.Context
	writeCancel context.CancelFunc

	// droppedCnt counts the records rejected because the buffer was full.
	droppedCnt atomic.Int64

	// the timeout for writing switch log to database
	writeTimeout time.Duration
	// the timeout for connecting to the switch log database
	connectTimeout time.Duration
	// the timeout for checking if the switch log table exists
	openCheckTimeout time.Duration
	// closeTimeout bounds how long Close waits for buffered records to be drained;
	// at the deadline Close cancels in-flight writes and returns immediately
	closeTimeout time.Duration

	// batchSize triggers a flush as soon as the buffer reaches it
	batchSize int
	// flushInterval triggers a flush when batchSize is not reached in time
	flushInterval time.Duration
	// queueSize is the upper bound of the buffer
	queueSize int
}

// NewLogToDbHandler creates a LogToDbHandler by the connection information
func NewLogToDbHandler(
	proto string,
	ip string,
	port int,
	user string,
	passwd string,
	writeTimeout time.Duration,
	connectTimeout time.Duration,
	openCheckTimeout time.Duration,
) *LogToDbHandler {
	return &LogToDbHandler{
		Proto:            proto,
		Ip:               ip,
		Port:             port,
		User:             user,
		Passwd:           passwd,
		writeTimeout:     writeTimeout,
		connectTimeout:   connectTimeout,
		openCheckTimeout: openCheckTimeout,
		closeTimeout:     switchLogDefaultCloseTimeout,
		batchSize:        switchLogDefaultBatchSize,
		flushInterval:    switchLogDefaultFlushInterval,
		queueSize:        switchLogDefaultQueueSize,
	}
}

// positiveInt returns fallback when value is not positive.
func positiveInt(value, fallback int) int {
	if value <= 0 {
		return fallback
	}
	return value
}

// positiveDuration returns fallback when value is not positive.
func positiveDuration(value, fallback time.Duration) time.Duration {
	if value <= 0 {
		return fallback
	}
	return value
}

// NewLogToDbHandlerFromConfig creates a LogToDbHandler from config
func NewLogToDbHandlerFromConfig() (*LogToDbHandler, error) {
	epoint, err := hanet.NewEndpoint(config.Cfg.Storage.Endpoint)
	if err != nil {
		return nil, gerrors.Newf(gerrors.InvalidConfiguration, "invalid storage configuration, %v", err)
	}

	hdl := &LogToDbHandler{
		Proto:  epoint.Proto,
		Ip:     epoint.Host,
		Port:   epoint.Port,
		User:   config.Cfg.Storage.User,
		Passwd: config.Cfg.Storage.Password,
	}

	commonCfg := config.Cfg.Workflow.SwitchFlow.Common
	hdl.writeTimeout = positiveDuration(commonCfg.SwitchLogWriteTimeout, SwitchLogDefaultDbWriteTimeout)
	hdl.connectTimeout = positiveDuration(commonCfg.DbConnectTimeout, SwitchLogDefaultDbConnectTimeout)
	hdl.openCheckTimeout = positiveDuration(commonCfg.SwitchLogOpenCheckTimeout, SwitchLogDefaultDbOpenCheckTimeout)
	hdl.batchSize = positiveInt(commonCfg.SwitchLogBatchSize, switchLogDefaultBatchSize)
	hdl.flushInterval = positiveDuration(commonCfg.SwitchLogFlushInterval, switchLogDefaultFlushInterval)
	hdl.queueSize = positiveInt(commonCfg.SwitchLogQueueSize, switchLogDefaultQueueSize)
	hdl.closeTimeout = positiveDuration(commonCfg.SwitchLogCloseTimeout, switchLogDefaultCloseTimeout)

	return hdl, nil
}

// CheckSwitchLogTableExists checks if the switch log table exists (ctx bounds SQL execution).
func (hdl *LogToDbHandler) CheckSwitchLogTableExists(ctx context.Context) error {
	if hdl.logDb == nil {
		return gerrors.Newf(gerrors.MysqlFailure, "mysql instance for writing switch log is nil")
	}

	dbClient := hdl.logDb.DB.DB()

	// Check if database exists
	var dbExists int
	dbCheckSQL := "SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = ?"
	if err := dbClient.WithContext(ctx).Raw(dbCheckSQL, hamodel.DatabaseName).Scan(&dbExists).Error; err != nil {
		return gerrors.Newf(gerrors.MysqlFailure, "failed to check database(%s) existence on mysql(%s:%d), %s",
			hamodel.DatabaseName, hdl.Ip, hdl.Port, err.Error())
	}

	if dbExists == 0 {
		return gerrors.Newf(gerrors.MysqlFailure, "database %s does not exist on mysql(%s:%d)",
			hamodel.DatabaseName, hdl.Ip, hdl.Port)
	}

	// Use the database
	dbhaDB := dbClient.WithContext(ctx).Session(&gorm.Session{}).Exec("USE `" + hamodel.DatabaseName + "`")
	if dbhaDB.Error != nil {
		return gerrors.Newf(gerrors.MysqlFailure,
			"failed to use database %s on mysql(%s:%d), %s", hamodel.DatabaseName, hdl.Ip, hdl.Port, dbhaDB.Error.Error())
	}

	// Check if table exists
	migrator := dbhaDB.WithContext(ctx).Migrator()
	if !migrator.HasTable(&hamodel.DbSwitchingLog{}) {
		return gerrors.Newf(gerrors.MysqlFailure, "table %s does not exist in database %s on mysql(%s:%d)",
			hamodel.DbSwitchingLogTableName, hamodel.DatabaseName, hdl.Ip, hdl.Port)
	}
	return nil
}

// Open opens the connection to database
func (hdl *LogToDbHandler) Open() error {
	if hdl.logDb != nil {
		return nil
	}

	db, err := hamysql.NewGormDB(
		hamysql.OptionProto(hdl.Proto),
		hamysql.OptionIP(hdl.Ip),
		hamysql.OptionPort(hdl.Port),
		hamysql.OptionUser(hdl.User),
		hamysql.OptionPassword(hdl.Passwd),
		hamysql.OptionTimeout(hdl.connectTimeout),
		hamysql.OptionInterpolateParams(true),
	)
	if err != nil {
		errMsg := fmt.Sprintf("failed to connect mysql(%s:%d), %s", hdl.Ip, hdl.Port, err.Error())
		logger.Warn("%s", errMsg)
		return gerrors.New(gerrors.MysqlFailure, errMsg)
	}

	hdl.logDb = &storage.DbhaData{
		DB: db,
	}

	checkCtx, cancelCheck := context.WithTimeout(context.Background(), hdl.openCheckTimeout)
	defer cancelCheck()

	if err := hdl.CheckSwitchLogTableExists(checkCtx); err != nil {
		// close the connection if table does not exist
		hdl.Close()

		errMsg := fmt.Sprintf("when checking switch log table, %s", err.Error())
		logger.Warn("%s", errMsg)
		return gerrors.New(gerrors.MysqlFailure, errMsg)
	}

	hdl.startFlusher()
	return nil
}

// startFlusher resets the buffer state and starts the batch flusher goroutine
func (hdl *LogToDbHandler) startFlusher() {
	hdl.mu.Lock()
	// guard against handlers built without NewLogToDbHandler, a non-positive flushInterval
	// would panic in time.NewTicker and a non-positive queueSize would drop every record
	if hdl.batchSize <= 0 {
		hdl.batchSize = switchLogDefaultBatchSize
	}
	if hdl.flushInterval <= 0 {
		hdl.flushInterval = switchLogDefaultFlushInterval
	}
	if hdl.queueSize <= 0 {
		hdl.queueSize = switchLogDefaultQueueSize
	}
	if hdl.closeTimeout <= 0 {
		hdl.closeTimeout = switchLogDefaultCloseTimeout
	}

	hdl.buf = nil
	hdl.closed = false
	hdl.notifyC = make(chan struct{}, 1)
	hdl.closeC = make(chan struct{})
	hdl.writeSem = make(chan struct{}, 1)
	hdl.writeCtx, hdl.writeCancel = context.WithCancel(context.Background())
	flushInterval := hdl.flushInterval
	hdl.mu.Unlock()

	hdl.flusherWg.Add(1)
	go hdl.flushLoop(flushInterval)
}

// Close drains the buffered records and closes the connection to database.
// It waits at most closeTimeout for the flusher to drain, then cancels every in-flight
// write (including Flush) and returns without waiting for the write slot; the database
// is closed in background once that write stops, or after a bounded wait.
func (hdl *LogToDbHandler) Close() {
	hdl.mu.Lock()
	if hdl.closed {
		hdl.mu.Unlock()
		return
	}
	hdl.closed = true
	closeC := hdl.closeC
	closeTimeout := hdl.closeTimeout
	writeCancel := hdl.writeCancel
	hdl.mu.Unlock()

	// stop the flusher only after it has written the remaining records, but bound the
	// drain wait so a hung database cannot block switch completion or shutdown forever
	if closeC != nil {
		close(closeC)
		if closeTimeout <= 0 {
			closeTimeout = switchLogDefaultCloseTimeout
		}
		flusherDone := make(chan struct{})
		go func() {
			hdl.flusherWg.Wait()
			close(flusherDone)
		}()
		timer := time.NewTimer(closeTimeout)
		select {
		case <-flusherDone:
		case <-timer.C:
			logger.Warn("switch log flusher drain timed out, mysql: %s:%d, timeout: %s, buffered records may be lost",
				hdl.Ip, hdl.Port, closeTimeout)
		}
		timer.Stop()
	}

	// cancel the flusher's and any concurrent Flush's write at this deadline, then close
	// the database in background so Close itself never waits on a hung write
	if writeCancel != nil {
		writeCancel()
	}
	go hdl.closeDb()
}

// closeDb closes the connection to database. sql.DB.Close is safe to call while a write
// is in flight: it closes idle connections and marks the pool closed, so the connection
// held by an in-flight write is closed when that write returns. It must not wait for the
// write slot, otherwise a hung write could leak the pool forever.
func (hdl *LogToDbHandler) closeDb() {
	hdl.mu.Lock()
	db := hdl.logDb
	hdl.logDb = nil
	hdl.mu.Unlock()
	if db != nil && db.DB != nil {
		db.DB.Close()
	}
}

// Flush writes all records buffered so far to database synchronously.
// It is meant for tests and graceful shutdown, switching itself never needs it.
func (hdl *LogToDbHandler) Flush(ctx context.Context) error {
	if ctx == nil {
		ctx = context.Background()
	}
	// a caller without a deadline must not be able to block here forever on a hung database
	if _, ok := ctx.Deadline(); !ok {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, hdl.writeTimeout)
		defer cancel()
	}
	// Close cancels writeCtx at its deadline, a Flush already in progress stops with it
	if parent := hdl.currentWriteCtx(); parent != nil {
		var cancel context.CancelFunc
		ctx, cancel = context.WithCancel(ctx)
		defer cancel()
		stop := context.AfterFunc(parent, cancel)
		defer stop()
	}

	batch := hdl.takeBuffer()
	if len(batch) == 0 {
		// nothing buffered, still wait for a possible in-flight write to finish
		release, err := hdl.acquireWrite(ctx)
		if err != nil {
			return err
		}
		release()
		return nil
	}

	return hdl.writeBatch(ctx, batch)
}

// Append appends a switch log record to the buffer, it never blocks on the database
func (hdl *LogToDbHandler) Append(record *hamodel.DbSwitchingLog) error {
	if record == nil {
		return gerrors.New(gerrors.InvalidParameter, "switch log record for db is nil")
	}

	hdl.mu.Lock()
	if hdl.closed || hdl.logDb == nil {
		hdl.mu.Unlock()
		return gerrors.New(gerrors.Failure, "mysql instance for writing switch log is nil")
	}
	if len(hdl.buf) >= hdl.queueSize {
		hdl.mu.Unlock()
		dropped := hdl.droppedCnt.Add(1)
		return gerrors.Newf(gerrors.Failure,
			"switch log buffer is full, record dropped, buffer size: %d, dropped total: %d",
			hdl.queueSize, dropped)
	}
	hdl.buf = append(hdl.buf, record)
	reachBatchSize := len(hdl.buf) >= hdl.batchSize
	hdl.mu.Unlock()

	if reachBatchSize {
		// non-blocking: a pending signal is enough, the flusher takes the whole buffer anyway
		select {
		case hdl.notifyC <- struct{}{}:
		default:
		}
	}

	return nil
}

// flushLoop writes the buffer to database in batches until Close is called
func (hdl *LogToDbHandler) flushLoop(flushInterval time.Duration) {
	defer hdl.flusherWg.Done()

	ticker := time.NewTicker(flushInterval)
	defer ticker.Stop()

	for {
		select {
		case <-hdl.notifyC:
		case <-ticker.C:
		case <-hdl.closeC:
			// drain the records left in the buffer before exiting
			hdl.flushPending()
			return
		}

		hdl.flushPending()
	}
}

// flushPending writes all buffered records chunk by chunk, each chunk with its own write timeout.
// Every chunk derives from writeCtx, so once Close cancels it the remaining chunks fail fast.
func (hdl *LogToDbHandler) flushPending() {
	batch := hdl.takeBuffer()
	total := len(batch)

	parent := hdl.currentWriteCtx()
	if parent == nil {
		parent = context.Background()
	}

	var failedCnt int
	var lastErr error
	for len(batch) > 0 {
		n := min(len(batch), hdl.batchSize)

		ctx, cancel := context.WithTimeout(parent, hdl.writeTimeout)
		if err := hdl.writeBatch(ctx, batch[:n]); err != nil {
			failedCnt += n
			lastErr = err
		}
		cancel()

		batch = batch[n:]
	}

	if failedCnt > 0 {
		logger.Warn("failed to flush switch log records, mysql: %s:%d, failed: %d, total: %d, errmsg: %s",
			hdl.Ip, hdl.Port, failedCnt, total, lastErr)
	}
}

// takeBuffer swaps the buffer out, callers get everything buffered so far
func (hdl *LogToDbHandler) takeBuffer() []*hamodel.DbSwitchingLog {
	hdl.mu.Lock()
	batch := hdl.buf
	hdl.buf = nil
	hdl.mu.Unlock()
	return batch
}

// acquireWrite takes the single writer slot, or returns ctx.Err() if cancelled first.
func (hdl *LogToDbHandler) acquireWrite(ctx context.Context) (func(), error) {
	if hdl.writeSem == nil {
		return func() {}, nil
	}

	select {
	case hdl.writeSem <- struct{}{}:
		return func() { <-hdl.writeSem }, nil
	default:
	}

	select {
	case hdl.writeSem <- struct{}{}:
		return func() { <-hdl.writeSem }, nil
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

// currentWriteCtx returns the parent context of database writes, nil before the flusher starts
func (hdl *LogToDbHandler) currentWriteCtx() context.Context {
	hdl.mu.Lock()
	defer hdl.mu.Unlock()
	return hdl.writeCtx
}

// writeBatch writes one batch to database, only one writer runs at a time
func (hdl *LogToDbHandler) writeBatch(ctx context.Context, batch []*hamodel.DbSwitchingLog) error {
	release, err := hdl.acquireWrite(ctx)
	if err != nil {
		return err
	}
	defer release()

	hdl.mu.Lock()
	db := hdl.logDb
	hdl.mu.Unlock()
	if db == nil {
		return gerrors.New(gerrors.Failure, "mysql instance for writing switch log is nil")
	}

	err = db.SaveSwitchingLog(ctx, batch...)
	if ctx.Err() == context.DeadlineExceeded {
		return gerrors.Newf(gerrors.Failure, "switch log write timeout after %s", hdl.writeTimeout)
	}
	return err
}
