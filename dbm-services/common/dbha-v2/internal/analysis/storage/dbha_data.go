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

package storage

import (
	"context"
	"fmt"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/dbm"
	"dbm-services/common/dbha-v2/pkg/gerrors"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"

	"gorm.io/gorm"
)

// DbInstance represents a database instance identified by cloud ID, IP, and port.
type DbInstance struct {
	BkCloudID int
	IP        string
	Port      int
}

// DbhaData provides data access methods for DBHA analysis, backed by a GORM database connection.
type DbhaData struct {
	DB *hamysql.GormDB
}

// GetBizIDs returns all distinct business IDs from DBM metadata.
func (ha *DbhaData) GetBizIDs(ctx context.Context) ([]int, error) {
	bkBizIDs := []int{}

	err := ha.DB.DB().WithContext(ctx).Model(&hamodel.DbmMetadata{}).
		Select(hamodel.DbmMetadataFieldBkBizID).
		Group(hamodel.DbmMetadataFieldBkBizID).Find(&bkBizIDs).Error

	if err != nil {
		return bkBizIDs, gerrors.NewE(gerrors.MysqlFailure, err)
	}

	return bkBizIDs, nil
}

// ReadMetadataCacheWithBizID reads metadata cache in batches for the given bizID.
// Only running and available rows are returned, so inactive instances do not enter the scan.
func (ha *DbhaData) ReadMetadataCacheWithBizID(bizID int, batchCnt int,
	offsetDuration time.Duration) (metaData []*hamodel.DbmMetadata, err error) {

	lastUpdateTime := time.Now().Local().Add(offsetDuration)

	for {
		var batches []*hamodel.DbmMetadata

		err = ha.DB.DB().Model(&hamodel.DbmMetadata{}).
			Where(fmt.Sprintf("%s > @updatedAt", hamodel.DbmMetadataFieldUpdatedAt),
				map[string]any{"updatedAt": lastUpdateTime}).
			Where(hamodel.DbmMetadataFieldBkBizID, bizID).
			Where(fmt.Sprintf("%s IN ?", hamodel.DbmMetadataFieldStatus),
				[]string{string(dbm.Running), string(dbm.Available)}).
			Order(fmt.Sprintf("%s asc", hamodel.DbmMetadataFieldUpdatedAt)).
			Limit(batchCnt).Find(&batches).Error

		if err != nil {
			return nil, gerrors.NewE(gerrors.MysqlFailure, err)
		}

		readCnt := len(batches)
		if readCnt == 0 {
			// no date to read
			break
		}

		// Save the batches into the cache.
		metaData = append(metaData, batches...)

		// update cursor
		lastUpdateTime = batches[readCnt-1].UpdatedAt
	}

	return
}

// ReadDbStatus read db status
func (ha *DbhaData) ReadDbStatus(batchCnt int, offsetDuration time.Duration) (
	dbStatus []*hamodel.DbhaDataStatus, err error) {

	lastUpdateTime := time.Now().Local().Add(offsetDuration)

	for {
		var batches []*hamodel.DbhaDataStatus

		err = ha.DB.DB().Model(&hamodel.DbhaDataStatus{}).
			Where(fmt.Sprintf("%s > @updatedAt", hamodel.DbhaStatusFieldUpdatedAt),
				map[string]any{"updatedAt": lastUpdateTime}).
			Order(fmt.Sprintf("%s asc", hamodel.DbhaStatusFieldUpdatedAt)).
			Limit(batchCnt).Find(&batches).Error

		if err != nil {
			return nil, gerrors.NewE(gerrors.MysqlFailure, err)
		}

		readCnt := len(batches)
		if readCnt == 0 {
			// no date to read
			break
		}

		// Save the batches into the cache.
		dbStatus = append(dbStatus, batches...)

		// update cursor
		lastUpdateTime = batches[readCnt-1].UpdatedAt
	}

	return
}

// ReadDbStatusWithDbInstances read db status with db instances
func (ha *DbhaData) ReadDbStatusWithDbInstances(dbInstances []*DbInstance,
	offsetDuration time.Duration) (dbStatus []*hamodel.DbhaDataStatus, err error) {

	if len(dbInstances) == 0 {
		return nil, gerrors.New(gerrors.InvalidParameter, "no db instances")
	}

	conditions := [][]any{}
	for _, inst := range dbInstances {
		conditions = append(conditions, []any{inst.BkCloudID, inst.IP, inst.Port})
	}

	lastUpdateTime := time.Now().Local().Add(offsetDuration)

	err = ha.DB.DB().Model(hamodel.DbhaDataStatus{}).
		Where(fmt.Sprintf("(%s, %s, %s) in ?", hamodel.DbhaStatusFieldBkCloudID,
			hamodel.DbhaStatusFieldDbIp, hamodel.DbhaStatusFieldDbPort), conditions).
		Where(fmt.Sprintf("%s > @updatedAt", hamodel.DbhaStatusFieldUpdatedAt),
			map[string]any{"updatedAt": lastUpdateTime}).
		Order(fmt.Sprintf("%s asc", hamodel.DbhaStatusFieldUpdatedAt)).
		Find(&dbStatus).Error

	return
}

// SaveSwitchingLog save switching log into database.
// SkipDefaultTransaction is set because a switch log write is a single-row insert that does not
// need atomicity across statements; skipping it removes a BEGIN/COMMIT round trip per call.
func (ha *DbhaData) SaveSwitchingLog(ctx context.Context, records ...*hamodel.DbSwitchingLog) error {
	err := ha.DB.DB().
		Session(&gorm.Session{SkipDefaultTransaction: true}).
		WithContext(ctx).
		Model(&hamodel.DbSwitchingLog{}).
		CreateInBatches(records, 100).Error
	if err != nil {
		return gerrors.NewE(gerrors.MysqlFailure, err)
	}

	return err
}

// ReadSwitchingStrategyWithBkBizId returns switching strategies for the given business ID.
func (ha *DbhaData) ReadSwitchingStrategyWithBkBizId(
	ctx context.Context, bkBizId int,
) ([]*hamodel.DbSwitchingStrategy, error) {
	var strategies []*hamodel.DbSwitchingStrategy

	cond := fmt.Sprintf("(%s = ? or %s = 0) and %s = ?",
		hamodel.DbSwitchingStrategyFieldBkBizID,
		hamodel.DbSwitchingStrategyFieldBkBizID,
		hamodel.DbSwitchingStrategyFieldStatus)

	query := ha.DB.DB().WithContext(ctx).Model(&hamodel.DbSwitchingStrategy{})
	err := query.Where(cond, bkBizId, hamodel.StatusTypeEnabled).
		Order(hamodel.DbSwitchingStrategyFieldID).
		Find(&strategies).Error
	if err != nil {
		return nil, gerrors.NewE(gerrors.MysqlFailure, err)
	}

	return strategies, nil
}

// ReadSkipDbInstancesWithBkBizId returns skip db instances for the given business ID.
func (ha *DbhaData) ReadSkipDbInstancesWithBkBizId(bkBizId int) ([]*hamodel.SkipDbInstance, error) {
	var skipDbInstances []*hamodel.SkipDbInstance

	cond := fmt.Sprintf("%s = ? ", hamodel.SkipDbInstanceFieldBkBizID)

	query := ha.DB.DB().Model(&hamodel.SkipDbInstance{})
	if err := query.Where(cond, bkBizId).Find(&skipDbInstances).Error; err != nil {
		return nil, gerrors.NewE(gerrors.MysqlFailure, err)
	}

	return skipDbInstances, nil
}

// ReadBlackWhiteList returns black-white list records for the given business ID and cloud ID.
func (ha *DbhaData) ReadBlackWhiteList(
	ctx context.Context, bkBizId int, bkCloudId int,
) ([]*hamodel.DbBlackWhiteList, error) {
	var blackWhiteList []*hamodel.DbBlackWhiteList

	cond := fmt.Sprintf("%s = ? and %s = ? and %s = ? and %s = ?",
		hamodel.DbBlackWhiteListFieldBkBizID,
		hamodel.DbBlackWhiteListFieldBkCloudID,
		hamodel.DbBlackWhiteListFieldStatus,
		hamodel.DbBlackWhiteListFieldSwitchVersion)

	query := ha.DB.DB().WithContext(ctx).Model(&hamodel.DbBlackWhiteList{})
	if e := query.Where(cond, bkBizId, bkCloudId, hamodel.StatusTypeEnabled,
		hamodel.SwitchVersionV2).Find(&blackWhiteList).Error; e != nil {
		return nil, gerrors.NewE(gerrors.MysqlFailure, e)
	}

	return blackWhiteList, nil
}

// DbTypeUpdatedCount represents a count grouped by db_type. Depending on the query the
// count is either a row count or a de-duplicated IP count.
type DbTypeUpdatedCount struct {
	DbType haprobe.DbType `gorm:"column:db_type"`
	Count  int64          `gorm:"column:cnt"`
}

// DbTypeHarvestStatusCount holds the instance count and the IP count of one
// (db_type, harvest_type) group, both produced by a single scan.
type DbTypeHarvestStatusCount struct {
	DbType        haprobe.DbType      `gorm:"column:db_type"`
	HarvestType   haprobe.HarvestType `gorm:"column:harvest_type"`
	InstanceCount int64               `gorm:"column:instance_cnt"`
	IPCount       int64               `gorm:"column:ip_cnt"`
}

// CountDbmMetadataUpdatedWithin counts the DbmMetadata rows updated within the given duration.
func (ha *DbhaData) CountDbmMetadataUpdatedWithin(ctx context.Context,
	offsetDuration time.Duration) ([]*DbTypeUpdatedCount, error) {

	lastUpdateTime := time.Now().Local().Add(-offsetDuration)

	type row struct {
		ClusterType haprobe.DbmMetadataClusterType `gorm:"column:cluster_type"`
		Count       int64                          `gorm:"column:cnt"`
	}

	var rows []row
	err := ha.DB.DB().WithContext(ctx).Model(&hamodel.DbmMetadata{}).
		Select(fmt.Sprintf("%s AS cluster_type, COUNT(*) AS cnt",
			hamodel.DbmMetadataFieldClusterType,
		)).
		Where(fmt.Sprintf("%s > ?", hamodel.DbmMetadataFieldUpdatedAt), lastUpdateTime).
		Group(hamodel.DbmMetadataFieldClusterType).
		Scan(&rows).Error
	if err != nil {
		return nil, gerrors.NewE(gerrors.MysqlFailure, err)
	}

	counters := make(map[haprobe.DbType]int64, len(rows))
	for _, r := range rows {
		dbType := hamodel.DbmMetadata{ClusterType: r.ClusterType}.GetDbType()
		counters[dbType] += r.Count
	}

	result := make([]*DbTypeUpdatedCount, 0, len(counters))
	for k, cnt := range counters {
		result = append(result, &DbTypeUpdatedCount{
			DbType: k,
			Count:  cnt,
		})
	}

	return result, nil
}

// CountDbhaDataStatusUpdatedWithin counts the DbhaDataStatus instances and IPs updated within
// the given duration, grouped by db_type and harvest_type, in a single scan. Instances are
// de-duplicated by (bk_cloud_id, db_ip, db_port) and IPs by (bk_cloud_id, db_ip).
func (ha *DbhaData) CountDbhaDataStatusUpdatedWithin(ctx context.Context,
	offsetDuration time.Duration) ([]*DbTypeHarvestStatusCount, error) {

	lastUpdateTime := time.Now().Local().Add(-offsetDuration)

	var result []*DbTypeHarvestStatusCount

	err := ha.DB.DB().WithContext(ctx).Model(&hamodel.DbhaDataStatus{}).
		Select(fmt.Sprintf("%s AS db_type, %s AS harvest_type, "+
			"COUNT(DISTINCT %s, %s, %s) AS instance_cnt, COUNT(DISTINCT %s, %s) AS ip_cnt",
			hamodel.DbhaStatusFieldDbTypeName, hamodel.DbhaStatusFieldHarvestType,
			hamodel.DbhaStatusFieldBkCloudID, hamodel.DbhaStatusFieldDbIp, hamodel.DbhaStatusFieldDbPort,
			hamodel.DbhaStatusFieldBkCloudID, hamodel.DbhaStatusFieldDbIp,
		)).
		Where(fmt.Sprintf("%s > ?", hamodel.DbhaStatusFieldUpdatedAt), lastUpdateTime).
		Group(fmt.Sprintf("%s, %s", hamodel.DbhaStatusFieldDbTypeName, hamodel.DbhaStatusFieldHarvestType)).
		Scan(&result).Error
	if err != nil {
		return nil, gerrors.NewE(gerrors.MysqlFailure, err)
	}

	return result, nil
}

// CountDbhaDataStatusActiveIPWithin counts the IPs reporting DbhaDataStatus within the given
// duration, grouped by db_type only, de-duplicated by (bk_cloud_id, db_ip).
func (ha *DbhaData) CountDbhaDataStatusActiveIPWithin(ctx context.Context,
	offsetDuration time.Duration) ([]*DbTypeUpdatedCount, error) {

	lastUpdateTime := time.Now().Local().Add(-offsetDuration)

	var result []*DbTypeUpdatedCount

	err := ha.DB.DB().WithContext(ctx).Model(&hamodel.DbhaDataStatus{}).
		Select(fmt.Sprintf("%s AS db_type, COUNT(DISTINCT %s, %s) AS cnt",
			hamodel.DbhaStatusFieldDbTypeName,
			hamodel.DbhaStatusFieldBkCloudID, hamodel.DbhaStatusFieldDbIp,
		)).
		Where(fmt.Sprintf("%s > ?", hamodel.DbhaStatusFieldUpdatedAt), lastUpdateTime).
		Group(hamodel.DbhaStatusFieldDbTypeName).
		Scan(&result).Error
	if err != nil {
		return nil, gerrors.NewE(gerrors.MysqlFailure, err)
	}

	return result, nil
}

// SaveSwitchingSnapshotLog saves switching snapshot log records into the database.
func (ha *DbhaData) SaveSwitchingSnapshotLog(ctx context.Context, records ...*hamodel.DbSwitchingSnapshotLog) error {
	err := ha.DB.DB().WithContext(ctx).Model(&hamodel.DbSwitchingSnapshotLog{}).CreateInBatches(records, 100).Error
	if err != nil {
		return gerrors.NewE(gerrors.MysqlFailure, err)
	}

	return nil
}

// RecentSnapshotLogQuery describes a window query for final snapshot logs.
type RecentSnapshotLogQuery struct {
	BkBizID   int
	BkCloudID int
	Action    hamodel.SnapshotActionType
	Status    hamodel.DbSwitchingSnapshotLogStatus
	Since     time.Time
}

// ListRecentSnapshotLogs returns final snapshot logs created after Since.
// Instances of the returned records are used to deduplicate repeated reports.
func (ha *DbhaData) ListRecentSnapshotLogs(
	ctx context.Context,
	q RecentSnapshotLogQuery,
) ([]*hamodel.DbSwitchingSnapshotLog, error) {
	var records []*hamodel.DbSwitchingSnapshotLog
	err := ha.DB.DB().WithContext(ctx).Model(&hamodel.DbSwitchingSnapshotLog{}).
		Select(
			hamodel.DbSwitchingSnapshotLogFieldID,
			hamodel.DbSwitchingSnapshotLogFieldDbType,
			hamodel.DbSwitchingSnapshotLogFieldInstances,
			hamodel.DbSwitchingSnapshotLogFieldStartTime,
		).
		Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingSnapshotLogFieldBkBizID), q.BkBizID).
		Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingSnapshotLogFieldBkCloudID), q.BkCloudID).
		Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingSnapshotLogFieldAction), q.Action).
		Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingSnapshotLogFieldStatus), q.Status).
		Where(fmt.Sprintf("%s > ?", hamodel.DbSwitchingSnapshotLogFieldStartTime), q.Since).
		Where(fmt.Sprintf("%s IS NOT NULL", hamodel.DbSwitchingSnapshotLogFieldFinishedTime)).
		Find(&records).Error
	if err != nil {
		return nil, gerrors.NewE(gerrors.MysqlFailure, err)
	}

	return records, nil
}

// UpdateSwitchingSnapshotLog updates an existing switching snapshot log record in the database.
func (ha *DbhaData) UpdateSwitchingSnapshotLog(ctx context.Context, record *hamodel.DbSwitchingSnapshotLog) error {
	err := ha.DB.DB().WithContext(ctx).Model(&hamodel.DbSwitchingSnapshotLog{}).
		Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingSnapshotLogFieldID), record.ID).
		Updates(map[string]any{
			hamodel.DbSwitchingSnapshotLogFieldAction:       record.Action,
			hamodel.DbSwitchingSnapshotLogFieldStatus:       record.Status,
			hamodel.DbSwitchingSnapshotLogFieldInstances:    record.Instances,
			hamodel.DbSwitchingSnapshotLogFieldResult:       record.Result,
			hamodel.DbSwitchingSnapshotLogFieldFinishedTime: record.FinishedTime,
			hamodel.DbSwitchingSnapshotLogFieldSwitchDetail: record.SwitchDetail,
		}).Error
	if err != nil {
		return gerrors.NewE(gerrors.MysqlFailure, err)
	}

	return nil
}
