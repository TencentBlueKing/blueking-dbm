package model

import (
	"encoding/json"
	"testing"

	"dbm-services/common/db-event-consumer/pkg/sinker"
)

type captureHandler struct {
	payloads [][]byte
}

func (h *captureHandler) HandleRawMessages(payloads [][]byte) error {
	h.payloads = append(h.payloads, payloads...)
	return nil
}

// redisReportEnvelope 模拟 dbmon report.writeRetryEventLog 写入 event_retry.log 的事件格式
type redisReportEnvelope struct {
	Payload              json.RawMessage `json:"payload"`
	BkBizId              int64           `json:"bk_biz_id"`
	ClusterType          string          `json:"cluster_type"`
	EventType            string          `json:"event_type"`
	EventCreateTimestamp int64           `json:"event_create_timestamp"`
	EventReportTimestamp int64           `json:"event_report_timestamp"`
	EventUuid            string          `json:"event_uuid"`
}

func routeRedisEvent(t *testing.T, envelopeJSON, eventType string) []byte {
	t.Helper()
	var envelope redisReportEnvelope
	if err := json.Unmarshal([]byte(envelopeJSON), &envelope); err != nil {
		t.Fatalf("unmarshal envelope failed: %v", err)
	}
	handler := &captureHandler{}
	old, hadOld := sinker.ModelDSWriterMap[eventType]
	sinker.ModelDSWriterMap[eventType] = sinker.ModelSinkEntry{Handler: handler}
	defer func() {
		if hadOld {
			sinker.ModelDSWriterMap[eventType] = old
		} else {
			delete(sinker.ModelDSWriterMap, eventType)
		}
	}()

	event := DbmRetryEvent{
		Payload:              envelope.Payload,
		BkBizId:              int(envelope.BkBizId),
		ClusterType:          envelope.ClusterType,
		EventType:            envelope.EventType,
		EventCreateTimestamp: envelope.EventCreateTimestamp,
		EventReportTimestamp: envelope.EventReportTimestamp,
		EventUuid:            envelope.EventUuid,
	}
	if err := event.Create([]DbmRetryEvent{event}, nil); err != nil {
		t.Fatalf("route %s failed: %v", eventType, err)
	}
	if len(handler.payloads) != 1 {
		t.Fatalf("expect 1 routed payload for %s, got %d", eventType, len(handler.payloads))
	}
	return handler.payloads[0]
}

func TestRouteRedisRetryEvents(t *testing.T) {
	t.Run("redis_binlog_result", func(t *testing.T) {
		envelope := `{
			"payload": {
				"report_type": "redis_binlogbackup",
				"bk_biz_id": "00002",
				"bk_cloud_id": 0,
				"server_ip": "1.2.3.79",
				"server_port": 30009,
				"domain": "2.a.1.db",
				"db_type": "TendisSSDInstance",
				"role": "slave",
				"backup_dir": "/data/dbbak/binlog/30009",
				"backup_file": "binlog-1.2.3.79-30009-0014018-20251216171048.log.zst",
				"kvstoreidx": 0,
				"backup_file_size": 3649228,
				"time_zone": "CST",
				"backup_taskid": "31186365215",
				"backup_md5": "",
				"backup_tag": "REDIS_BINLOG",
				"shard_value": "7875-8749",
				"status": "to_backup_system_success",
				"message": "上传备份系统成功",
				"start_time": "2025-12-16T17:10:48+08:00",
				"end_time": "2025-12-16T17:31:20+08:00"
			},
			"bk_biz_id": 2,
			"cluster_type": "TendisSSDInstance",
			"event_type": "redis_binlog_result",
			"event_create_timestamp": 1765876248000000,
			"event_report_timestamp": 1765877480000000,
			"event_uuid": "uuid-binlog-1"
		}`
		payload := routeRedisEvent(t, envelope, "redis_binlog_result")
		var obj RedisBinlogFileModel
		if err := json.Unmarshal(payload, &obj); err != nil {
			t.Fatalf("unmarshal redis binlog payload failed: %v", err)
		}
		if obj.BackupHost != "1.2.3.79" || obj.BackupPort != 30009 || obj.KvStoreIdx != 0 {
			t.Fatalf("unexpected host/port/kvstore: %+v", obj)
		}
		if obj.BackupTaskID != "31186365215" || obj.BackupStatus != "to_backup_system_success" {
			t.Fatalf("unexpected task/status: %+v", obj)
		}
		if obj.BackupFileName != "binlog-1.2.3.79-30009-0014018-20251216171048.log.zst" {
			t.Fatalf("unexpected backup_file: %s", obj.BackupFileName)
		}
		if int64(obj.BkBizId) != 2 || obj.EventUuid != "uuid-binlog-1" {
			t.Fatalf("unexpected base fields: %+v", obj)
		}
		if obj.EventCreateTimestamp != 1765876248000000 || obj.EventReportTimestamp != 1765877480000000 {
			t.Fatalf("unexpected timestamps: %+v", obj)
		}
	})

	t.Run("redis_backup_result", func(t *testing.T) {
		envelope := `{
			"payload": {
				"report_type": "redis_fullbackup",
				"bk_biz_id": "00001",
				"bk_cloud_id": 0,
				"server_ip": "1.1.1.81",
				"server_port": 30000,
				"domain": "x.x.x.x",
				"db_type": "TendisplusInstance",
				"role": "slave",
				"backup_dir": "/data/dbbak",
				"backup_file": "00001-TENDISPLUS-FULL-slave-1.1.1.1-30000-20251215-050000.tar",
				"backup_file_size": 48912568320,
				"backup_taskid": "26192158766",
				"backup_md5": "",
				"backup_identify": "SCHEDULED-2025121505",
				"backup_tag": "REDIS_FULL",
				"shard_value": "0-2730",
				"time_zone": "CST",
				"status": "to_backup_system_start",
				"message": "上传备份系统中",
				"start_time": "2025-12-15T05:00:00+08:00",
				"end_time": "2025-12-15T05:01:35+08:00"
			},
			"bk_biz_id": 1,
			"cluster_type": "TendisplusInstance",
			"event_type": "redis_backup_result",
			"event_create_timestamp": 1765746000000000,
			"event_report_timestamp": 1765746095000000,
			"event_uuid": "uuid-backup-1"
		}`
		payload := routeRedisEvent(t, envelope, "redis_backup_result")
		var obj RedisBackupResultModel
		if err := json.Unmarshal(payload, &obj); err != nil {
			t.Fatalf("unmarshal redis backup result payload failed: %v", err)
		}
		if obj.BackupHost != "1.1.1.81" || obj.BackupPort != 30000 || obj.BackupIdentify != "SCHEDULED-2025121505" {
			t.Fatalf("unexpected backup result fields: %+v", obj)
		}
		if obj.BackupTaskID != "26192158766" || obj.BackupStatus != "to_backup_system_start" {
			t.Fatalf("unexpected task/status: %+v", obj)
		}
		if int64(obj.BkBizId) != 1 || obj.EventUuid != "uuid-backup-1" {
			t.Fatalf("unexpected base fields: %+v", obj)
		}
	})

	t.Run("redis_backup_progress", func(t *testing.T) {
		envelope := `{
			"payload": {
				"status": "running",
				"status_detail": "备份中",
				"backup_task_id": "26192158766",
				"backup_type": "redis_fullbackup",
				"backup_identify": "SCHEDULED-2025121505",
				"immute_domain": "x.x.x.x",
				"backup_host": "1.1.1.81",
				"backup_port": 30000,
				"redis_role": "slave",
				"shard_value": "0-2730",
				"bk_biz_id": "00001",
				"is_full_backup": true
			},
			"bk_biz_id": 1,
			"cluster_type": "TendisplusInstance",
			"event_type": "redis_backup_progress",
			"event_create_timestamp": 1765746000000000,
			"event_report_timestamp": 1765746001000000,
			"event_uuid": "uuid-progress-1"
		}`
		payload := routeRedisEvent(t, envelope, "redis_backup_progress")
		var obj RedisBackupStatusModel
		if err := json.Unmarshal(payload, &obj); err != nil {
			t.Fatalf("unmarshal redis backup progress payload failed: %v", err)
		}
		if obj.BackupId != "26192158766" || obj.Status != "running" || obj.StatusDetail != "备份中" {
			t.Fatalf("unexpected progress fields: %+v", obj)
		}
		if obj.BackupHost != "1.1.1.81" || obj.BackupPort != 30000 || obj.ImmuteDomain != "x.x.x.x" {
			t.Fatalf("unexpected host/domain: %+v", obj)
		}
		if int64(obj.BkBizId) != 1 || obj.EventUuid != "uuid-progress-1" || !obj.IsFullBackup {
			t.Fatalf("unexpected base fields: %+v", obj)
		}
	})
}
