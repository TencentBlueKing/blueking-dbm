// Package report TODO
package report

import (
	"dbm-services/common/go-pubpkg/reportlog"
	reapi "dbm-services/common/reverseapi/apis/common"
	reversecommon "dbm-services/common/reverseapi/define/common"
	recore "dbm-services/common/reverseapi/pkg/core"
	"dbm-services/redis/db-tools/dbactuator/pkg/common"
	"dbm-services/redis/db-tools/dbmon/pkg/models"
	"encoding/json"
	"errors"
	"fmt"
	"path/filepath"
	"time"

	"github.com/google/uuid"
)

const retryEventReportDir = "/home/mysql/dbareport/event_retry"
const retryEventReportFile = "event_retry.log"

type RedisBinlogReportSch struct {
	models.RedisBinlogHistorySchema
	StartTime string `json:"start_time"`
	EndTime   string `json:"end_time"`
}

// retryEventEnvelope 上报失败后落入 event_retry.log 的事件格式,由 bklog dbm_retry_event 采集后补偿消费
type retryEventEnvelope struct {
	Payload              interface{} `json:"payload"`
	BkBizId              int64       `json:"bk_biz_id"`
	ClusterType          string      `json:"cluster_type"`
	EventType            string      `json:"event_type"`
	EventCreateTimestamp int64       `json:"event_create_timestamp"`
	EventReportTimestamp int64       `json:"event_report_timestamp"`
	EventUuid            string      `json:"event_uuid"`
}

// writeRetryEventLog 将上报失败的事件写入本地补偿日志,由日志平台采集后经 dbm_retry_event 通道补报
func writeRetryEventLog(ev reversecommon.ISyncReportEvent) error {
	reporter, err := reportlog.NewReporter(retryEventReportDir, retryEventReportFile, &reportlog.LoggerOption{
		MaxSize:    50,
		MaxBackups: 7,
		MaxAge:     7,
		Compress:   false,
	})
	if err != nil {
		return err
	}
	reporter.Println(retryEventEnvelope{
		Payload:              ev,
		BkBizId:              ev.EventBkBizId(),
		ClusterType:          ev.ClusterType(),
		EventType:            ev.EventType(),
		EventCreateTimestamp: ev.EventCreateTime().UTC().UnixMicro(),
		EventReportTimestamp: time.Now().UTC().UnixMicro(),
		EventUuid:            uuid.New().String(),
	})
	return nil
}

// syncReportEvent 通过 reverse api 2.0 通道上报事件;
// 上报失败时走 SyncReportWithDelegateRetry 落入本地 event_retry.log 补偿,
// NewCore 失败(如反向地址文件暂不可用)同样写入补偿日志,避免事件直接丢失
func syncReportEvent[T reversecommon.ISyncReportEvent](ev T, bkCloudID int64, desc string) error {
	reverseConfig := common.GetResrveAPIConfig()
	reportCore, err := recore.NewCoreWithAddrsFile(bkCloudID, reverseConfig)
	if err != nil {
		coreErr := fmt.Errorf("report NewCore failed: %s", err.Error())
		if retryErr := writeRetryEventLog(ev); retryErr != nil {
			return fmt.Errorf("%v; write retry log failed:%v", coreErr, retryErr)
		}
		return coreErr
	}
	if resp, err := reapi.SyncReportWithDelegateRetry(reportCore, ev); err != nil {
		return fmt.Errorf("report %s failed:%s, resp=%s", desc, err.Error(), string(resp))
	}
	return nil
}

func addLocalReport(reporter Reporter, reportRow interface{}) error {
	tmpBytes, err := json.Marshal(reportRow)
	if err != nil {
		return fmt.Errorf("marshal report row fail,err:%v", err)
	}
	if err := reporter.AddRecord(string(tmpBytes)+"\n", true); err != nil {
		return fmt.Errorf("add local report record fail,err:%v", err)
	}
	return nil
}

// BackupRecordReport 备份记录上报
func RedisBinlogReport(r *models.RedisBinlogHistorySchema, reporter Reporter) error {
	if reporter == nil {
		return fmt.Errorf("report is Nil, will not report fullback")
	}
	// 上报时去掉绝对路径, 只保留 binlog 文件名;
	// 本地 sqlite 记录与本地文件操作(删除过期备份等)仍使用完整路径
	reportData := *r
	if reportData.BackupFile != "" {
		reportData.BackupFile = filepath.Base(reportData.BackupFile)
	}
	reportRow := RedisBinlogReportSch{
		RedisBinlogHistorySchema: reportData,
		StartTime:                reportData.StartTime.Local().Format(time.RFC3339),
		EndTime:                  reportData.EndTime.Local().Format(time.RFC3339),
	}
	var errs []error
	if err := addLocalReport(reporter, reportRow); err != nil {
		errs = append(errs, err)
	}

	// 备份上报2.0 通道
	ev := RedisBinlogResultEvent(reportData)
	if err := syncReportEvent(&ev, reportData.BkCloudID, "binlog status"); err != nil {
		errs = append(errs, err)
	}
	return errors.Join(errs...)
}

type RedisFullBackupReportSch struct {
	models.RedisFullbackupHistorySchema
	StartTime string `json:"start_time"`
	EndTime   string `json:"end_time"`
}

// BackupRecordReport 备份记录上报
func RedisFullBackupReport(r *models.RedisFullbackupHistorySchema, reporter Reporter) error {
	if reporter == nil {
		return fmt.Errorf("report is Nil, will not report fullback")
	}
	reportRow := RedisFullBackupReportSch{
		RedisFullbackupHistorySchema: *r,
		StartTime:                    r.StartTime.Local().Format(time.RFC3339),
		EndTime:                      r.EndTime.Local().Format(time.RFC3339),
	}
	var errs []error
	if err := addLocalReport(reporter, reportRow); err != nil {
		errs = append(errs, err)
	}

	// 备份上报2.0 通道
	ev := RedisFullBackupResultEvent(*r)
	if err := syncReportEvent(&ev, r.BkCloudID, "fullbackup status"); err != nil {
		errs = append(errs, err)
	}
	return errors.Join(errs...)
}

// RedisBackupProgressReport 上报全备进度到 reverse api 2.0 通道.
// reporter 非空时同时写一份本地 report 文件, 作为 Kafka 不可达时的兜底.
func RedisBackupProgressReport(r *models.RedisFullbackupHistorySchema, reporter Reporter) error {
	var errs []error
	if reporter != nil {
		reportRow := RedisFullBackupReportSch{
			RedisFullbackupHistorySchema: *r,
			StartTime:                    r.StartTime.Local().Format(time.RFC3339),
			EndTime:                      r.EndTime.Local().Format(time.RFC3339),
		}
		if err := addLocalReport(reporter, reportRow); err != nil {
			errs = append(errs, err)
		}
	}

	ev := RedisBackupProgressEvent(*r)
	if err := syncReportEvent(&ev, r.BkCloudID, "fullbackup progress"); err != nil {
		errs = append(errs, err)
	}
	return errors.Join(errs...)
}
