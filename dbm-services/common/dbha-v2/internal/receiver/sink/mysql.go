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
	"encoding/json"
	"path/filepath"
	"strings"
	"sync/atomic"
	"time"

	"dbm-services/common/dbha-v2/internal/receiver/apm"
	"dbm-services/common/dbha-v2/internal/receiver/config"
	"dbm-services/common/dbha-v2/pkg/constant"
	"dbm-services/common/dbha-v2/pkg/gerrors"
	"dbm-services/common/dbha-v2/pkg/hanet"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"

	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

const mySQLName = "MySQL"

// Message Data message reported by probe.
type Message struct {
	Topic string
	Data  []byte
}

type mysql struct {
	db                *hamysql.GormDB
	writer            chunkWriter
	batchChunkSize    int
	chunkMaxBytes     int
	writeRetryTimeout time.Duration
	closed            atomic.Bool
	// omitData is the parsed set of db types whose data column is written as NULL.
	// Nil and an empty map both keep every type's data. The config default of mysql
	// is applied only by parseOmitDataDbTypes when the config pointer is nil.
	omitData map[haprobe.DbType]struct{}
	// recordDuration replaces the batch-duration histogram in tests.
	recordDuration func(topic string, ms float64)
	// nowFn replaces the clock used for write-delay samples. Nil means time.Now.
	nowFn func() time.Time
	// recordStats replaces RecordWriteStats in tests.
	recordStats func(topic string, stats WriteStats)
}

// openMySQLDB opens the sink connection pool. Tests replace it to capture the dialed address.
var openMySQLDB = hamysql.NewGormDB

func newMySql(cfg config.SinkConfig) (*mysql, error) {
	mode, err := normalizeBinlogMode(cfg.BinlogMode)
	if err != nil {
		return nil, err
	}
	logger.Info("mysql sink binlog mode, binlog_mode: %s", mode)

	omitData, err := parseOmitDataDbTypes(cfg.OmitDataDbTypes)
	if err != nil {
		return nil, wrapSinkConfigError(err)
	}
	if len(omitData) == 0 {
		logger.Info("mysql sink omit data disabled")
	} else {
		logger.Info("mysql sink omit data, db_types: %s", formatOmitDataTypes(omitData))
	}

	epoint, err := parseSinkEndpoint(cfg.Endpoint)
	if err != nil {
		return nil, err
	}

	gormLogger := newMySQLGormLogger()
	timeout := cfg.SaveTimeout
	if timeout <= 0 {
		timeout = constant.DefaultSaveTimeout
	}
	msql := &mysql{
		writer:            gormChunkWriter{},
		batchChunkSize:    resolvePositiveInt(cfg.BatchChunkSize, defaultBatchChunkSize),
		chunkMaxBytes:     resolvePositiveInt(cfg.ChunkMaxBytes, defaultChunkMaxBytes),
		writeRetryTimeout: resolvePositiveDuration(cfg.WriteRetryTimeout, defaultWriteRetryTimeout),
		omitData:          omitData,
	}

	sessionVars := binlogSessionVariables(mode)
	if mode != binlogModeServer {
		if err := preflightEndpoint(cfg, epoint, gormLogger, timeout, mode, sessionVars); err != nil {
			msql.Close()
			return nil, err
		}
	}

	db, err := openMySQLDB(buildMySQLOptions(cfg, epoint, gormLogger, timeout, sessionVars)...)
	if err != nil {
		msql.Close()
		return nil, err
	}
	msql.db = db
	return msql, nil
}

// parseSinkEndpoint keeps the first address that parses. Blank segments are
// ignored. A later or earlier unusable segment is counted, not connected.
// It returns InvalidUrl when no segment parses. The error text does not include
// the raw config.
func parseSinkEndpoint(raw string) (*hanet.Endpoint, error) {
	var selected *hanet.Endpoint
	ignored := 0
	for _, part := range strings.Split(raw, constant.Delimiter) {
		part = strings.TrimSpace(part)
		if part == "" {
			continue
		}
		ep, err := hanet.NewEndpoint(part)
		if err != nil {
			ignored++
			continue
		}
		if selected == nil {
			selected = ep
			continue
		}
		ignored++
	}
	if selected == nil {
		return nil, gerrors.New(gerrors.InvalidUrl, "sink endpoint has no usable address")
	}
	if ignored > 0 {
		logger.Warn(
			"mysql sink keeps the first valid endpoint, ip: %s, port: %d, ignored: %d",
			selected.Host, selected.Port, ignored,
		)
	}
	return selected, nil
}

func newMySQLGormLogger() logger.Logger {
	logBasename := filepath.Base(config.Cfg.Log.Path)
	logDir := filepath.Dir(config.Cfg.Log.Path)
	return logger.NewZapLogger(logger.Config{
		FileName:   filepath.Join(logDir, "gorm-"+logBasename),
		LogLevel:   logger.Level(config.Cfg.Log.Level),
		MaxSizeMB:  config.Cfg.Log.FileSize,
		MaxBackups: config.Cfg.Log.FileCount,
	})
}

func buildMySQLOptions(cfg config.SinkConfig, epoint *hanet.Endpoint, gormLogger logger.Logger,
	timeout time.Duration, sessionVars map[string]string) []hamysql.Option {
	maxIdleConns := resolvePositiveInt(cfg.MaxIdleConns, defaultMaxIdleConns)
	connMaxLifetime := resolvePositiveDuration(cfg.ConnMaxLifetime, defaultConnMaxLifetime)
	opts := []hamysql.Option{
		hamysql.OptionIP(epoint.Host),
		hamysql.OptionPort(epoint.Port),
		hamysql.OptionProto(epoint.Proto),
		hamysql.OptionDBName(hamodel.DatabaseName),
		hamysql.OptionUser(cfg.User),
		hamysql.OptionPassword(cfg.Password),
		hamysql.OptionLogger(gormLogger),
		hamysql.OptionReadTimeout(timeout),
		hamysql.OptionWriteTimeout(timeout),
		hamysql.OptionMaxIdleConns(maxIdleConns),
		hamysql.OptionConnMaxLifetime(connMaxLifetime),
	}
	if cfg.MaxOpenConns != 0 {
		opts = append(opts, hamysql.OptionMaxOpenConns(cfg.MaxOpenConns))
	}
	interpolate := true
	if cfg.InterpolateParams != nil {
		interpolate = *cfg.InterpolateParams
	}
	if interpolate {
		opts = append(opts,
			hamysql.OptionInterpolateParams(true),
			hamysql.OptionAutoMaxAllowedPacket(true),
		)
	}
	if len(sessionVars) > 0 {
		opts = append(opts, hamysql.OptionSessionVariables(sessionVars))
	}
	return opts
}

func resolvePositiveInt(v, def int) int {
	if v <= 0 {
		return def
	}
	return v
}

func resolvePositiveDuration(v, def time.Duration) time.Duration {
	if v <= 0 {
		return def
	}
	return v
}

func (s *mysql) currentTime() time.Time {
	if s.nowFn != nil {
		return s.nowFn()
	}
	return time.Now()
}

func (s *mysql) emitStats(topic string, stats WriteStats) {
	if s.recordStats != nil {
		s.recordStats(topic, stats)
		return
	}
	RecordWriteStats(topic, stats)
}

func (s *mysql) Save(msg *Message) error {
	startTime := time.Now()
	defer func() {
		err := apm.MySqlWriteDurationMs.ObserveWithLabels(map[string]string{
			apm.MetricLabelMysql: msg.Topic,
		}, float64(time.Since(startTime).Milliseconds()))
		if err != nil {
			logger.Warn("update mysql write duration metric failed, errmsg: %s", err)
		}
	}()

	err, stats := s.saveOne(msg)
	s.emitStats(msg.Topic, stats)
	return err
}

func (s *mysql) saveOne(msg *Message) (error, WriteStats) {
	var stats WriteStats
	dbStatus := &haprobe.HarvestData{}
	if err := json.Unmarshal(msg.Data, dbStatus); err != nil {
		s.countReadError(msg.Topic)
		stats.AddDrop("", ReasonInvalidJSON, 1)
		return gerrors.Newf(
			gerrors.InvalidJson,
			"unmarshal a mysql metric message failed, topic(%s), %v",
			msg.Topic, err,
		), stats
	}

	logger.Debug("outputter(mysql) save msg: %s, raw: %s", msg.Data, dbStatus.RawValue)

	data := s.newStatusRow(dbStatus)
	if !data.HarvestType.IsKnown() {
		stats.AddDrop(string(data.DbTypeName), ReasonUnknownType, 1)
		return gerrors.Newf(gerrors.InvalidParameter,
			"unknown harvest_type, topic: %s, db: %s:%d, harvest_type: %s",
			msg.Topic, data.DbIp, data.DbPort, data.HarvestType), stats
	}

	s.writeSaveEndpoint(msg, data, &stats)
	s.countSaveVolume(msg)
	return nil, stats
}

func (s *mysql) writeSaveEndpoint(msg *Message, data *hamodel.DbhaDataStatus, stats *WriteStats) {
	dbType := string(data.DbTypeName)
	if s.db == nil {
		stats.AddDrop(dbType, ReasonWriteError, 1)
		return
	}
	// A zero DeletedAt is written as 0000-00-00, which strict MySQL rejects. That failure skips
	// the updated_at refresh, so the column stays unset and stores NULL.
	err := s.db.DB().Session(&gorm.Session{FullSaveAssociations: true}).
		Omit(hamodel.DbhaStatusFieldDeletedAt).
		Clauses(clause.OnConflict{UpdateAll: true}).
		Create(data).Error
	if err != nil {
		s.noteSaveError(msg.Topic, err)
		reason := ReasonWriteError
		if classifyMySQLError(err) == mysqlErrData {
			reason = ReasonDataError
		}
		stats.AddDrop(dbType, reason, 1)
		return
	}
	stats.Written = 1
	if ms, ok := DelayMillis(s.currentTime(), data.ReportTimestamp); ok {
		stats.Samples = append(stats.Samples, DelaySample{DbType: dbType, Ms: ms})
	}
}

func (s *mysql) noteSaveError(topic string, err error) {
	logger.Warn("save the mysql metric failed, errmsg: %s", err)
	if metricErr := apm.MySqlWriteErrorsTotal.IncWithLabels(map[string]string{
		apm.MetricLabelMysql: topic,
	}); metricErr != nil {
		logger.Warn("update mysql write errors metric failed, errmsg: %s", metricErr)
	}
}

func (s *mysql) countReadError(topic string) {
	if metricErr := apm.MySqlReadErrorsTotal.IncWithLabels(map[string]string{
		apm.MetricLabelMysql: topic,
	}); metricErr != nil {
		logger.Warn("update mysql read errors metric failed, errmsg: %s", metricErr)
	}
}

func (s *mysql) countSaveVolume(msg *Message) {
	if err := apm.MySqlWriteMessagesTotal.IncWithLabels(map[string]string{
		apm.MetricLabelMysql: msg.Topic,
	}); err != nil {
		logger.Warn("update mysql write messages metric failed, errmsg: %s", err)
	}
	if err := apm.MySqlWriteBytesTotal.AddWithLabels(map[string]string{
		apm.MetricLabelMysql: msg.Topic,
	}, float64(len(msg.Data))); err != nil {
		logger.Warn("update mysql write bytes metric failed, errmsg: %s", err)
	}
}

func (s *mysql) Close() {
	s.closed.Store(true)
	if s.db != nil {
		s.db.Close()
	}
}
