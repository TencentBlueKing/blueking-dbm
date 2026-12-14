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

package workflow

import (
	"context"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/apm"
	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/dbm"
	"dbm-services/common/dbha-v2/internal/analysis/switcher/switchcore"
	"dbm-services/common/dbha-v2/pkg/gerrors"
	"dbm-services/common/dbha-v2/pkg/haapm"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"

	"gorm.io/gorm"
)

// Cache update scopes, used as the "stage" metric label.
const (
	cacheUpdateScopeInst  = "inst"
	cacheUpdateScopeInsts = "multi-inst"
	cacheUpdateScopeIP    = "whole-machine"
)

const defaultCacheStatusSyncTimeout = 5 * time.Second

// dbMetadataStatusUpdater writes switch-time status back into the local
// t_dbm_metadata cache so the next scan skips the switched instance instead of
// repeatedly triggering liveness double-check alarms.
type dbMetadataStatusUpdater struct {
	db          *hamysql.GormDB
	myServiceID string
	enabled     bool
	timeout     time.Duration
}

func newDBMetadataStatusUpdater(db *hamysql.GormDB, serviceID string) *dbMetadataStatusUpdater {
	cfg := config.Cfg.Workflow.SwitchFlow.Common
	timeout := cfg.CacheStatusSyncTimeout
	if timeout <= 0 {
		timeout = defaultCacheStatusSyncTimeout
	}
	return &dbMetadataStatusUpdater{
		db: db, myServiceID: serviceID, enabled: cfg.EnableCacheStatusSync, timeout: timeout,
	}
}

// InstallDBMetadataStatusUpdater wires the metadata cache status updater into switchcore.
// Call it once during service initialization, after the storage DB is ready.
func InstallDBMetadataStatusUpdater(db *hamysql.GormDB, serviceID string) error {
	if db == nil {
		return gerrors.New(gerrors.InvalidParameter, "nil db for metadata status updater")
	}

	switchcore.SetMetadataStatusUpdater(newDBMetadataStatusUpdater(db, serviceID))
	return nil
}

// UninstallDBMetadataStatusUpdater resets the updater to noop, dropping its
// reference to the storage DB. Call it during service shutdown.
func UninstallDBMetadataStatusUpdater() {
	switchcore.SetMetadataStatusUpdater(nil)
}

func (u *dbMetadataStatusUpdater) Enabled() bool {
	return u.enabled
}

func (u *dbMetadataStatusUpdater) UpdateInstStatus(bkCloudID int, ip string, port int, status dbm.DbmMetadataStatus) error {
	return u.updateStatusInCache(cacheUpdateScopeInst, status, u.db.DB().Model(&hamodel.DbmMetadata{}).
		Where(hamodel.DbmMetadataFieldBkCloudID+" = ?", bkCloudID).
		Where(hamodel.DbmMetadataFieldListenIP+" = ?", ip).
		Where(hamodel.DbmMetadataFieldListenPort+" = ?", port))
}

func (u *dbMetadataStatusUpdater) UpdateBatchInstsStatus(insts []switchcore.CacheInst, status dbm.DbmMetadataStatus) error {
	query := u.db.DB().Model(&hamodel.DbmMetadata{})
	for i, inst := range insts {
		cond := u.db.DB().
			Where(hamodel.DbmMetadataFieldBkCloudID+" = ?", inst.BkCloudID).
			Where(hamodel.DbmMetadataFieldListenIP+" = ?", inst.IP).
			Where(hamodel.DbmMetadataFieldListenPort+" = ?", inst.Port)
		if i == 0 {
			query = query.Where(cond)
		} else {
			query = query.Or(cond)
		}
	}
	return u.updateStatusInCache(cacheUpdateScopeInsts, status, query)
}

func (u *dbMetadataStatusUpdater) UpdateMachineStatus(bkCloudID int, ip string, status dbm.DbmMetadataStatus) error {
	return u.updateStatusInCache(cacheUpdateScopeIP, status, u.db.DB().Model(&hamodel.DbmMetadata{}).
		Where(hamodel.DbmMetadataFieldBkCloudID+" = ?", bkCloudID).
		Where(hamodel.DbmMetadataFieldListenIP+" = ?", ip))
}

// updateStatusInCache runs one best-effort UPDATE of status and updated_at only.
func (u *dbMetadataStatusUpdater) updateStatusInCache(scope string, status dbm.DbmMetadataStatus, query *gorm.DB) error {
	start := time.Now()
	ctx, cancel := context.WithTimeout(context.Background(), u.timeout)
	defer cancel()
	err := query.WithContext(ctx).UpdateColumns(map[string]any{
		hamodel.DbmMetadataFieldStatus:    string(status),
		hamodel.DbmMetadataFieldUpdatedAt: time.Now(),
	}).Error
	labels := map[string]string{
		haapm.MetricLabelServiceID:   u.myServiceID,
		haapm.MetricLabelServiceName: apm.MetricServerName,
		apm.MetricLabelStage:         scope,
	}
	_ = apm.DbmCacheStatusUpdateTimeConsumingMs.ObserveWithLabels(
		labels, float64(time.Since(start).Milliseconds()))
	if err != nil {
		_ = apm.DbmCacheStatusUpdateErrorTotal.IncWithLabels(labels)
		logger.Warn("failed to update status in metadata cache, scope: %s, status: %s, errmsg: %s",
			scope, status, err.Error())
		return err
	}
	logger.Info("updated status in metadata cache, scope: %s, status: %s", scope, status)
	return nil
}
