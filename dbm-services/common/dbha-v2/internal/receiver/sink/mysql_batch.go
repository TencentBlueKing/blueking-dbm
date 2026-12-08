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

package sink

import (
	"context"
	"database/sql"
	"encoding/json"
	"sort"
	"strconv"
	"time"

	"dbm-services/common/dbha-v2/internal/receiver/apm"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"

	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

const (
	defaultBatchChunkSize    = 200
	defaultChunkMaxBytes     = 1 << 20 // 1MB
	defaultWriteRetryTimeout = 30 * time.Second
	defaultMaxIdleConns      = 16
	defaultConnMaxLifetime   = 5 * time.Minute
	deadlockMaxRetries       = 3
	retryBackoffStart        = 100 * time.Millisecond
	retryBackoffMax          = 5 * time.Second
)

// ensure mysql implements BatchSinker
var _ BatchSinker = (*mysql)(nil)

type chunkWriter interface {
	write(ctx context.Context, db *gorm.DB, rows []*hamodel.DbhaDataStatus) error
}

type gormChunkWriter struct{}

func (gormChunkWriter) write(ctx context.Context, db *gorm.DB, rows []*hamodel.DbhaDataStatus) error {
	if db == nil {
		return sql.ErrConnDone
	}
	// A zero DeletedAt is written as 0000-00-00, which strict MySQL rejects. That failure skips
	// the updated_at refresh, so the column stays unset and stores NULL.
	return db.Session(&gorm.Session{SkipDefaultTransaction: true}).
		WithContext(ctx).
		Omit(hamodel.DbhaStatusFieldDeletedAt).
		Clauses(clause.OnConflict{UpdateAll: true}).
		Create(rows).Error
}

type preparedRow struct {
	data *hamodel.DbhaDataStatus
	size int
}

type chunkResult struct {
	attempted    []bool
	rowOK        []bool
	rowOKAt      []time.Time
	rowPermanent []bool
	err          error
	fatal        bool
}

type chunkWriteOutcome struct {
	failed int
	exit   string
	rowOK  [][]bool
	rowAt  [][]time.Time
	perm   [][]bool
}

// SaveBatch writes msgs with parse-once, dedup, chunked upsert and bounded retry.
// A panic in the writer propagates to the caller, so the handler can degrade to
// per-message writes. Metrics counted before a panic may be counted again on
// degrade; upsert is idempotent.
func (s *mysql) SaveBatch(ctx context.Context, msgs []*Message) (BatchResult, error) {
	if s.closed.Load() {
		return BatchResult{Stats: dropAll(len(msgs), ReasonSinkClosed)}, context.Canceled
	}
	if err := ctx.Err(); err != nil {
		return BatchResult{Stats: dropAll(len(msgs), ReasonCtxDone)}, err
	}
	if len(msgs) == 0 {
		return BatchResult{}, nil
	}

	topic := warnMixedTopic(msgs)
	rows, result, totalBytes := s.prepareBatch(msgs, topic)
	dedupDropped := result.Valid - len(rows)
	s.recordPrepareMetrics(topic, result.Valid, dedupDropped, totalBytes)
	if len(rows) == 0 {
		return result, nil
	}

	chunks := splitChunks(rows, s.batchChunkSize, s.chunkMaxBytes)
	if err := apm.MySqlWriteBatchSize.ObserveWithLabels(map[string]string{
		apm.MetricLabelMysql: topic,
	}, float64(len(rows))); err != nil {
		logger.Warn("update mysql write batch size metric failed, errmsg: %s", err)
	}

	outcome, err := s.writeChunks(ctx, topic, chunks)
	result.Failed = outcome.failed
	applyWriteStats(&result, rows, chunks, outcome)
	return result, err
}

func dropAll(n int, reason string) WriteStats {
	var stats WriteStats
	stats.AddDrop("", reason, n)
	return stats
}

func (s *mysql) prepareBatch(msgs []*Message, topic string) ([]preparedRow, BatchResult, int) {
	var result BatchResult
	totalBytes := 0
	byKey := make(map[string]preparedRow, len(msgs))
	order := make([]string, 0, len(msgs))

	for _, msg := range msgs {
		hd := &haprobe.HarvestData{}
		if err := json.Unmarshal(msg.Data, hd); err != nil {
			result.Invalid++
			result.Stats.AddDrop("", ReasonInvalidJSON, 1)
			if metricErr := apm.MySqlReadErrorsTotal.IncWithLabels(map[string]string{
				apm.MetricLabelMysql: topic,
			}); metricErr != nil {
				logger.Warn("update mysql read errors metric failed, errmsg: %s", metricErr)
			}
			continue
		}
		data := s.newStatusRow(hd)
		if !data.HarvestType.IsKnown() {
			result.Invalid++
			result.Stats.AddDrop(string(data.DbTypeName), ReasonUnknownType, 1)
			continue
		}
		result.Valid++
		totalBytes += len(msg.Data)
		key := rowKey(data)
		if prev, exists := byKey[key]; exists {
			result.Stats.AddDrop(string(prev.data.DbTypeName), ReasonDedup, 1)
		} else {
			order = append(order, key)
		}
		byKey[key] = preparedRow{data: data, size: len(msg.Data)}
	}

	rows := make([]preparedRow, 0, len(order))
	for _, key := range order {
		rows = append(rows, byKey[key])
	}
	sort.Slice(rows, func(i, j int) bool {
		return rowKey(rows[i].data) < rowKey(rows[j].data)
	})
	return rows, result, totalBytes
}

func warnMixedTopic(msgs []*Message) string {
	topic := msgs[0].Topic
	for _, msg := range msgs[1:] {
		if msg.Topic == topic {
			continue
		}
		logger.Warn("save batch mixed topics, topic: %s, other_topic: %s", topic, msg.Topic)
		break
	}
	return topic
}

func (s *mysql) recordPrepareMetrics(topic string, valid, dedupDropped, totalBytes int) {
	if dedupDropped > 0 {
		if err := apm.MySqlDedupDroppedTotal.AddWithLabels(map[string]string{
			apm.MetricLabelMysql: topic,
		}, float64(dedupDropped)); err != nil {
			logger.Warn("update mysql dedup dropped metric failed, errmsg: %s", err)
		}
	}
	if valid > 0 {
		if err := apm.MySqlWriteMessagesTotal.AddWithLabels(map[string]string{
			apm.MetricLabelMysql: topic,
		}, float64(valid)); err != nil {
			logger.Warn("update mysql write messages metric failed, errmsg: %s", err)
		}
		if err := apm.MySqlWriteBytesTotal.AddWithLabels(map[string]string{
			apm.MetricLabelMysql: topic,
		}, float64(totalBytes)); err != nil {
			logger.Warn("update mysql write bytes metric failed, errmsg: %s", err)
		}
	}
}

func rowKey(d *hamodel.DbhaDataStatus) string {
	return d.MachineID + "\x00" +
		strconv.Itoa(d.BkCloudID) + "\x00" +
		d.DbIp + "\x00" +
		strconv.Itoa(d.DbPort) + "\x00" +
		string(d.HarvestType)
}

func splitChunks(rows []preparedRow, chunkSize, maxBytes int) [][]*hamodel.DbhaDataStatus {
	if chunkSize <= 0 {
		chunkSize = defaultBatchChunkSize
	}
	if maxBytes <= 0 {
		maxBytes = defaultChunkMaxBytes
	}
	var chunks [][]*hamodel.DbhaDataStatus
	var cur []*hamodel.DbhaDataStatus
	curBytes := 0
	for _, row := range rows {
		size := row.size
		if size > maxBytes && len(cur) > 0 {
			chunks = append(chunks, cur)
			cur = nil
			curBytes = 0
		}
		if len(cur) > 0 && (len(cur) >= chunkSize || curBytes+size > maxBytes) {
			chunks = append(chunks, cur)
			cur = nil
			curBytes = 0
		}
		cur = append(cur, row.data)
		curBytes += size
		if size > maxBytes {
			chunks = append(chunks, cur)
			cur = nil
			curBytes = 0
		}
	}
	if len(cur) > 0 {
		chunks = append(chunks, cur)
	}
	return chunks
}

func (s *mysql) writeChunks(ctx context.Context, topic string,
	chunks [][]*hamodel.DbhaDataStatus) (chunkWriteOutcome, error) {
	rowOK, rowNeed := newRowState(chunks)
	rowAt := newRowTimes(chunks)
	perm := newPermState(chunks)
	var elapsed int64
	var ran bool
	defer func() {
		if ran {
			s.observeBatchDuration(topic, float64(elapsed))
		}
	}()

	deadline := time.Time{}
	backoff := retryBackoffStart
	for {
		if err := ctx.Err(); err != nil {
			return newChunkOutcome(rowOK, rowAt, perm, ReasonCtxDone), err
		}
		results, fatal := s.writeRound(ctx, topic, chunks, rowNeed, &elapsed, &ran)
		updateRowOutcomes(results, rowOK, rowNeed, rowAt)
		accumulatePermanent(results, perm)
		if fatal != nil {
			reason := ReasonFatal
			if ctx.Err() != nil {
				reason = ReasonCtxDone
			}
			return newChunkOutcome(rowOK, rowAt, perm, reason), fatal
		}
		pending := pendingChunkCount(rowNeed)
		if pending == 0 {
			return newChunkOutcome(rowOK, rowAt, perm, ""), nil
		}
		if deadline.IsZero() {
			deadline = time.Now().Add(s.writeRetryTimeout)
		}
		if time.Now().After(deadline) {
			logger.Error(
				"mysql batch write retry timeout, topic: %s, pending_chunks: %d, failed_rows: %d",
				topic, pending, countFailedRows(rowOK),
			)
			return newChunkOutcome(rowOK, rowAt, perm, ReasonRetryTimeout), nil
		}
		wait := backoff
		if remain := time.Until(deadline); remain < wait {
			wait = remain
		}
		if !waitCtx(ctx, wait) {
			return newChunkOutcome(rowOK, rowAt, perm, ReasonCtxDone), ctx.Err()
		}
		backoff = growBackoff(backoff)
		if err := apm.MySqlRetryTotal.AddWithLabels(map[string]string{
			apm.MetricLabelMysql: topic,
		}, float64(pending)); err != nil {
			logger.Warn("update mysql retry metric failed, errmsg: %s", err)
		}
	}
}

func newRowState(chunks [][]*hamodel.DbhaDataStatus) ([][]bool, [][]bool) {
	rowOK := make([][]bool, len(chunks))
	rowNeed := make([][]bool, len(chunks))
	for c, chunk := range chunks {
		rowOK[c] = make([]bool, len(chunk))
		rowNeed[c] = make([]bool, len(chunk))
		for j := range chunk {
			rowNeed[c][j] = true
		}
	}
	return rowOK, rowNeed
}

func (s *mysql) writeRound(ctx context.Context, topic string, chunks [][]*hamodel.DbhaDataStatus,
	rowNeed [][]bool, elapsed *int64, ran *bool) ([]chunkResult, error) {
	results := make([]chunkResult, len(chunks))
	var db *gorm.DB
	if s.db != nil {
		db = s.db.DB()
	}
	start := time.Now()
	*ran = true
	defer func() {
		*elapsed += time.Since(start).Milliseconds()
	}()

	var fatal error
	for c, chunk := range chunks {
		if !anyTrue(rowNeed[c]) {
			continue
		}
		results[c] = s.writeChunk(ctx, topic, db, chunk, rowNeed[c])
		if results[c].fatal && fatal == nil {
			fatal = results[c].err
		}
	}
	if err := ctx.Err(); err != nil {
		return results, err
	}
	return results, fatal
}

func (s *mysql) writeChunk(ctx context.Context, topic string, db *gorm.DB,
	chunk []*hamodel.DbhaDataStatus, mask []bool) chunkResult {
	indexes := maskedIndexes(mask)
	if len(indexes) == 0 {
		return chunkResult{}
	}
	if err := ctx.Err(); err != nil {
		return fatalResult(len(chunk), indexes, err)
	}
	rows := pickRows(chunk, indexes)
	return s.writeSelected(ctx, topic, db, chunk, indexes, rows)
}

func (s *mysql) writeSelected(ctx context.Context, topic string, db *gorm.DB,
	chunk []*hamodel.DbhaDataStatus, indexes []int, rows []*hamodel.DbhaDataStatus) chunkResult {
	var lastErr error
	for attempt := 0; attempt <= deadlockMaxRetries; attempt++ {
		if err := ctx.Err(); err != nil {
			return fatalResult(len(chunk), indexes, err)
		}
		err := s.writer.write(ctx, db, rows)
		if err == nil {
			return successResult(len(chunk), indexes, s.currentTime())
		}
		lastErr = err
		if ctx.Err() != nil {
			return fatalResult(len(chunk), indexes, ctx.Err())
		}
		res, done := s.classifyChunkWrite(ctx, topic, db, chunk, indexes, rows, err, attempt)
		if done {
			return res
		}
	}
	return transientResult(len(chunk), indexes, lastErr)
}

func (s *mysql) classifyChunkWrite(ctx context.Context, topic string, db *gorm.DB,
	chunk []*hamodel.DbhaDataStatus, indexes []int, rows []*hamodel.DbhaDataStatus,
	err error, attempt int) (chunkResult, bool) {
	kind := classifyMySQLError(err)
	s.incWriteErrors(topic, len(rows))
	switch kind {
	case mysqlErrFatal:
		return fatalResult(len(chunk), indexes, err), true
	case mysqlErrData:
		return s.fallbackPerRow(ctx, topic, db, chunk, indexes), true
	case mysqlErrDeadlock:
		if attempt >= deadlockMaxRetries {
			return transientResult(len(chunk), indexes, err), true
		}
		if !waitCtx(ctx, time.Duration(attempt+1)*20*time.Millisecond) {
			return fatalResult(len(chunk), indexes, ctx.Err()), true
		}
		return chunkResult{}, false
	default:
		return transientResult(len(chunk), indexes, err), true
	}
}

func (s *mysql) fallbackPerRow(ctx context.Context, topic string, db *gorm.DB,
	chunk []*hamodel.DbhaDataStatus, indexes []int) chunkResult {
	if err := apm.MySqlBatchFallbackTotal.IncWithLabels(map[string]string{
		apm.MetricLabelMysql: topic,
	}); err != nil {
		logger.Warn("update mysql batch fallback metric failed, errmsg: %s", err)
	}
	res := blankResult(len(chunk), indexes)
	for _, idx := range indexes {
		if err := ctx.Err(); err != nil {
			res.fatal = true
			res.err = err
			return res
		}
		err := s.writer.write(ctx, db, []*hamodel.DbhaDataStatus{chunk[idx]})
		if err == nil {
			res.rowOK[idx] = true
			res.rowOKAt[idx] = s.currentTime()
			continue
		}
		if ctx.Err() != nil {
			res.fatal = true
			res.err = ctx.Err()
			return res
		}
		s.incWriteErrors(topic, 1)
		kind := classifyMySQLError(err)
		if kind == mysqlErrFatal {
			res.fatal = true
			res.err = err
			return res
		}
		if kind == mysqlErrData {
			res.rowPermanent[idx] = true
			continue
		}
		res.err = err
	}
	return res
}

func (s *mysql) incWriteErrors(topic string, n int) {
	if n <= 0 {
		return
	}
	if err := apm.MySqlWriteErrorsTotal.AddWithLabels(map[string]string{
		apm.MetricLabelMysql: topic,
	}, float64(n)); err != nil {
		logger.Warn("update mysql write errors metric failed, errmsg: %s", err)
	}
}

func (s *mysql) observeBatchDuration(topic string, ms float64) {
	if s.recordDuration != nil {
		s.recordDuration(topic, ms)
		return
	}
	if err := apm.MySqlBatchWriteDurationMs.ObserveWithLabels(map[string]string{
		apm.MetricLabelMysql: topic,
	}, ms); err != nil {
		logger.Warn("update mysql batch write duration metric failed, errmsg: %s", err)
	}
}

func updateRowOutcomes(results []chunkResult, rowOK [][]bool, rowNeed [][]bool, rowAt [][]time.Time) {
	for c := range rowOK {
		r := results[c]
		for j := range rowOK[c] {
			if rowOK[c][j] {
				continue
			}
			if r.rowOK == nil || j >= len(r.rowOK) || !r.rowOK[j] {
				continue
			}
			rowOK[c][j] = true
			if r.rowOKAt != nil && j < len(r.rowOKAt) && !r.rowOKAt[j].IsZero() {
				rowAt[c][j] = r.rowOKAt[j]
			}
		}
		applyRowNeed(r, rowOK[c], rowNeed, c)
	}
}

func applyRowNeed(result chunkResult, rowOK []bool, rowNeed [][]bool, c int) {
	for j := range rowOK {
		if rowOK[j] {
			rowNeed[c][j] = false
			continue
		}
		if result.attempted == nil || !result.attempted[j] {
			continue
		}
		if result.fatal || (result.rowPermanent != nil && result.rowPermanent[j]) {
			rowNeed[c][j] = false
		}
	}
}

func pendingChunkCount(rowNeed [][]bool) int {
	n := 0
	for _, rows := range rowNeed {
		if anyTrue(rows) {
			n++
		}
	}
	return n
}

func countFailedRows(rowOK [][]bool) int {
	failed := 0
	for _, rows := range rowOK {
		for _, ok := range rows {
			if !ok {
				failed++
			}
		}
	}
	return failed
}

func maskedIndexes(mask []bool) []int {
	indexes := make([]int, 0, len(mask))
	for i, on := range mask {
		if on {
			indexes = append(indexes, i)
		}
	}
	return indexes
}

func pickRows(chunk []*hamodel.DbhaDataStatus, indexes []int) []*hamodel.DbhaDataStatus {
	rows := make([]*hamodel.DbhaDataStatus, 0, len(indexes))
	for _, idx := range indexes {
		rows = append(rows, chunk[idx])
	}
	return rows
}

func anyTrue(flags []bool) bool {
	for _, on := range flags {
		if on {
			return true
		}
	}
	return false
}

func blankResult(n int, indexes []int) chunkResult {
	res := chunkResult{
		attempted:    make([]bool, n),
		rowOK:        make([]bool, n),
		rowOKAt:      make([]time.Time, n),
		rowPermanent: make([]bool, n),
	}
	for _, idx := range indexes {
		res.attempted[idx] = true
	}
	return res
}

func successResult(n int, indexes []int, at time.Time) chunkResult {
	res := blankResult(n, indexes)
	for _, idx := range indexes {
		res.rowOK[idx] = true
		res.rowOKAt[idx] = at
	}
	return res
}

func fatalResult(n int, indexes []int, err error) chunkResult {
	res := blankResult(n, indexes)
	res.fatal = true
	res.err = err
	return res
}

func transientResult(n int, indexes []int, err error) chunkResult {
	res := blankResult(n, indexes)
	res.err = err
	return res
}

func waitCtx(ctx context.Context, d time.Duration) bool {
	if d <= 0 {
		return ctx.Err() == nil
	}
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-timer.C:
		return true
	}
}

func newChunkOutcome(rowOK [][]bool, rowAt [][]time.Time, perm [][]bool, exit string) chunkWriteOutcome {
	return chunkWriteOutcome{
		failed: countFailedRows(rowOK),
		exit:   exit,
		rowOK:  rowOK,
		rowAt:  rowAt,
		perm:   perm,
	}
}

func growBackoff(backoff time.Duration) time.Duration {
	if backoff < retryBackoffMax {
		backoff *= 2
		if backoff > retryBackoffMax {
			return retryBackoffMax
		}
	}
	return backoff
}

func newRowTimes(chunks [][]*hamodel.DbhaDataStatus) [][]time.Time {
	rowAt := make([][]time.Time, len(chunks))
	for c, chunk := range chunks {
		rowAt[c] = make([]time.Time, len(chunk))
	}
	return rowAt
}

func newPermState(chunks [][]*hamodel.DbhaDataStatus) [][]bool {
	perm := make([][]bool, len(chunks))
	for c, chunk := range chunks {
		perm[c] = make([]bool, len(chunk))
	}
	return perm
}

func accumulatePermanent(results []chunkResult, perm [][]bool) {
	for c, r := range results {
		if r.rowPermanent == nil {
			continue
		}
		for j, on := range r.rowPermanent {
			if on {
				perm[c][j] = true
			}
		}
	}
}

func applyWriteStats(result *BatchResult, rows []preparedRow,
	chunks [][]*hamodel.DbhaDataStatus, outcome chunkWriteOutcome) {
	idx := 0
	for c, chunk := range chunks {
		for j := range chunk {
			if idx >= len(rows) {
				return
			}
			noteRowStat(&result.Stats, rows[idx], outcome, c, j)
			idx++
		}
	}
}

func noteRowStat(stats *WriteStats, row preparedRow, outcome chunkWriteOutcome, c, j int) {
	dbType := string(row.data.DbTypeName)
	if outcome.rowOK[c][j] {
		stats.Written++
		if ms, ok := DelayMillis(outcome.rowAt[c][j], row.data.ReportTimestamp); ok {
			stats.Samples = append(stats.Samples, DelaySample{DbType: dbType, Ms: ms})
		}
		return
	}
	stats.AddDrop(dbType, rowFailReason(outcome, c, j), 1)
}

func rowFailReason(outcome chunkWriteOutcome, c, j int) string {
	permanent := c < len(outcome.perm) && j < len(outcome.perm[c]) && outcome.perm[c][j]
	if permanent || outcome.exit == "" {
		return ReasonDataError
	}
	return outcome.exit
}
