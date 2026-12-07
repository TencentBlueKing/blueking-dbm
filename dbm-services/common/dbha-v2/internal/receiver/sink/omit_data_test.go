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
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"sync/atomic"
	"testing"

	"dbm-services/common/dbha-v2/internal/analysis/parser"
	_ "dbm-services/common/dbha-v2/internal/provider/mysql/parse"
	"dbm-services/common/dbha-v2/internal/receiver/config"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"

	"gorm.io/gorm"
)

func TestParseOmitDataDbTypes(t *testing.T) {
	t.Parallel()

	got, err := parseOmitDataDbTypes(nil)
	if err != nil {
		t.Fatalf("nil config, errmsg: %s", err)
	}
	if _, ok := got[haprobe.DbTypeMySql]; !ok || len(got) != 1 {
		t.Fatalf("nil config: got %#v, want mysql only", got)
	}

	spaced := []string{" MySQL "}
	got, err = parseOmitDataDbTypes(&spaced)
	if err != nil {
		t.Fatalf("spaced mysql, errmsg: %s", err)
	}
	if _, ok := got[haprobe.DbTypeMySql]; !ok || len(got) != 1 {
		t.Fatalf("spaced mysql: got %#v", got)
	}

	empty := []string{}
	got, err = parseOmitDataDbTypes(&empty)
	if err != nil {
		t.Fatalf("empty list, errmsg: %s", err)
	}
	if len(got) != 0 {
		t.Fatalf("empty list: got %#v, want none", got)
	}

	for _, bad := range []string{"redis", "mongo", "foo", ""} {
		values := []string{bad}
		_, err = parseOmitDataDbTypes(&values)
		if !IsSinkConfigError(err) {
			t.Fatalf("value %q: got %v, want ErrSinkConfig", bad, err)
		}
	}
}

func TestNewMySqlRejectsOmitDataBeforeOpen(t *testing.T) {
	var opened atomic.Int32
	prevOpen := openMySQLDB
	openMySQLDB = func(opts ...hamysql.Option) (*hamysql.GormDB, error) {
		opened.Add(1)
		return nil, errors.New("should not open")
	}
	t.Cleanup(func() { openMySQLDB = prevOpen })

	bad := []string{"redis"}
	_, err := newMySql(config.SinkConfig{
		Endpoints:       "127.0.0.1:3306",
		BinlogMode:      binlogModeServer,
		OmitDataDbTypes: &bad,
	})
	if !IsSinkConfigError(err) {
		t.Fatalf("new mysql, got %v, want ErrSinkConfig", err)
	}
	if opened.Load() != 0 {
		t.Fatalf("open calls: got %d, want 0", opened.Load())
	}
}

func TestNewStatusRowOmitsConfiguredData(t *testing.T) {
	t.Parallel()

	mysqlRaw := []byte(`{"global_status":{"state":"ok"}}`)
	redisRaw := []byte(`{"replication_status":{"state":"ok","role":"master"}}`)
	withOmit := &mysql{omitData: map[haprobe.DbType]struct{}{haprobe.DbTypeMySql: {}}}

	mysqlRow := withOmit.newStatusRow(statusHarvest(haprobe.DbTypeMySql, mysqlRaw))
	if mysqlRow.Value.Valid {
		t.Fatal("mysql data must be omitted")
	}
	if !mysqlRow.Events.Valid || !mysqlRow.Host.Valid {
		t.Fatal("mysql events and host must stay")
	}

	redisRow := withOmit.newStatusRow(statusHarvest(haprobe.DbTypeRedis, redisRaw))
	if !redisRow.Value.Valid || !bytes.Equal(redisRow.Value.Data, redisRaw) {
		t.Fatalf("redis data: valid %t, data %s", redisRow.Value.Valid, redisRow.Value.Data)
	}

	kept := (&mysql{}).newStatusRow(statusHarvest(haprobe.DbTypeMySql, mysqlRaw))
	if !kept.Value.Valid || !bytes.Equal(kept.Value.Data, mysqlRaw) {
		t.Fatal("nil omitData must keep mysql data")
	}
}

func TestSaveBatchOmitsMySQLData(t *testing.T) {
	t.Parallel()

	mysqlMsg := statusMessage(t, haprobe.DbTypeMySql, 3306, &haprobe.MySqlStatus{
		GlobalStatus: &haprobe.MySqlGlobalStatus{State: "ok"},
	})
	redisMsg := statusMessage(t, haprobe.DbTypeRedis, 6379, &haprobe.RedisStatus{
		ReplicationStatus: &haprobe.RedisReplicationStatus{State: haprobe.RedisStateOk, Role: "master"},
	})

	rows := saveBatchWithOmit(t, nil, mysqlMsg, redisMsg)
	mysqlRow := rowByType(t, rows, haprobe.DbTypeMySql)
	redisRow := rowByType(t, rows, haprobe.DbTypeRedis)
	if mysqlRow.Value.Valid {
		t.Fatal("batch mysql data must be omitted")
	}
	if !mysqlRow.Events.Valid || !mysqlRow.Host.Valid {
		t.Fatal("batch mysql events and host must stay")
	}
	if !redisRow.Value.Valid || !bytes.Equal(redisRow.Value.Data, messageData(t, redisMsg)) {
		t.Fatalf("batch redis data: valid %t, data %s", redisRow.Value.Valid, redisRow.Value.Data)
	}

	empty := []string{}
	kept := saveBatchWithOmit(t, &empty, mysqlMsg)
	if !rowByType(t, kept, haprobe.DbTypeMySql).Value.Valid {
		t.Fatal("empty omit list must keep mysql data")
	}
}

func TestSaveOmitsMySQLDataStillWrites(t *testing.T) {
	t.Parallel()

	s := newTestMysql(t, 1, &fakeChunkWriter{})
	s.omitData = map[haprobe.DbType]struct{}{haprobe.DbTypeMySql: {}}
	var stats WriteStats
	s.recordStats = func(_ string, got WriteStats) { stats = got }

	msg := statusMessage(t, haprobe.DbTypeMySql, 3306, &haprobe.MySqlStatus{
		GlobalStatus: &haprobe.MySqlGlobalStatus{State: "ok"},
	})
	if err := s.Save(msg); err != nil {
		t.Fatalf("save, errmsg: %s", err)
	}
	if stats.Written != 1 {
		t.Fatalf("written: got %d, want 1", stats.Written)
	}
}

func TestOmitDataWhitelistParsersEmitNoEvent(t *testing.T) {
	t.Parallel()

	if len(omitDataAllowedDbTypes) == 0 {
		t.Fatal("omit data allow list is empty")
	}
	for dbType := range omitDataAllowedDbTypes {
		processer, ok := parser.Lookup(dbType)
		if !ok {
			t.Fatalf("allowed type %s has no parser", dbType)
		}
		event, err := processer.Process(failedStatusPayload(t, dbType))
		if err != nil {
			t.Fatalf("parser %s, errmsg: %s", dbType, err)
		}
		if event != nil {
			t.Fatalf("parser %s returned an event; remove it from omitDataAllowedDbTypes", dbType)
		}
	}
}

func saveBatchWithOmit(t *testing.T, raw *[]string, msgs ...*Message) []*hamodel.DbhaDataStatus {
	t.Helper()
	var rows []*hamodel.DbhaDataStatus
	w := &fakeChunkWriter{fn: func(_ context.Context, _ *gorm.DB, got []*hamodel.DbhaDataStatus) error {
		rows = append(rows, got...)
		return nil
	}}
	s := newTestMysql(t, 1, w)
	parsed, err := parseOmitDataDbTypes(raw)
	if err != nil {
		t.Fatalf("parse omit data, errmsg: %s", err)
	}
	s.omitData = parsed
	if _, err = s.SaveBatch(context.Background(), msgs); err != nil {
		t.Fatalf("save batch, errmsg: %s", err)
	}
	return rows
}

func rowByType(t *testing.T, rows []*hamodel.DbhaDataStatus, dbType haprobe.DbType) *hamodel.DbhaDataStatus {
	t.Helper()
	for _, row := range rows {
		if row.DbTypeName == dbType {
			return row
		}
	}
	t.Fatalf("missing row, db_type: %s", dbType)
	return nil
}

func statusHarvest(dbType haprobe.DbType, raw []byte) *haprobe.HarvestData {
	return &haprobe.HarvestData{
		HarvestBaseData: haprobe.HarvestBaseData{
			DbTypeName:  dbType,
			HarvestType: haprobe.HarvestTypeDefault,
			DbIp:        "127.0.0.1",
			DbPort:      3306,
			Events:      []*haprobe.DbEvent{{Name: haprobe.DbEventNameDetectFailure}},
			Host:        &haprobe.HostMetric{},
		},
		RawValue: raw,
	}
}

func statusMessage(t *testing.T, dbType haprobe.DbType, port int, value haprobe.DBTyper) *Message {
	t.Helper()
	hd := &haprobe.HarvestData{
		HarvestBaseData: haprobe.HarvestBaseData{
			MachineID:   "m1",
			DbTypeName:  dbType,
			HarvestType: haprobe.HarvestTypeDefault,
			DbIp:        "127.0.0.1",
			DbPort:      port,
			Events:      []*haprobe.DbEvent{{Name: haprobe.DbEventNameDetectFailure, Message: "probe"}},
			Host:        &haprobe.HostMetric{},
		},
		Value: value,
	}
	body, err := json.Marshal(hd)
	if err != nil {
		t.Fatalf("marshal harvest, errmsg: %s", err)
	}
	return &Message{Topic: "t", Data: body}
}

func messageData(t *testing.T, msg *Message) []byte {
	t.Helper()
	var envelope struct {
		Data json.RawMessage `json:"data"`
	}
	if err := json.Unmarshal(msg.Data, &envelope); err != nil {
		t.Fatalf("unmarshal message, errmsg: %s", err)
	}
	return envelope.Data
}

func failedStatusPayload(t *testing.T, dbType haprobe.DbType) json.RawMessage {
	t.Helper()
	switch dbType {
	case haprobe.DbTypeMySql:
		status := haprobe.MySqlStatus{
			SpiderCtlStatus: &haprobe.MySqlSpiderCtlStatus{State: "failed", FailureReason: "spider"},
			ProxyStatus:     &haprobe.MySqlProxyStatus{State: "failed", FailureReason: "proxy"},
			ProxyServicePortStatus: &haprobe.MySqlProxyServicePortStatus{
				State:         haprobe.MySqlProxyServicePortStateFailed,
				FailureReason: "port",
			},
			GlobalStatus:    &haprobe.MySqlGlobalStatus{State: "failed", FailureReason: "global"},
			HeartbeatStatus: &haprobe.MySqlHeartbeatStatus{WriteFailureReason: "heartbeat"},
			MasterStatus:    &haprobe.MySqlHeartbeatStatus{WriteFailureReason: "master"},
			SlaveStatus:     &haprobe.MySqlSlaveStatus{State: "failed", FailureReason: "slave"},
			InnoDB:          &haprobe.InnoDBStatus{},
		}
		body, err := json.Marshal(status)
		if err != nil {
			t.Fatalf("marshal failed mysql status, errmsg: %s", err)
		}
		return body
	default:
		t.Fatalf("omit data allow list has %s but this test has no failed payload for it", dbType)
		return nil
	}
}
