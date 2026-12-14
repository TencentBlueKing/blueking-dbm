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

package handler

import (
	"context"
	"time"

	"dbm-services/common/dbha-v2/pkg/gerrors"
	"dbm-services/common/dbha-v2/pkg/hanet"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"
	"dbm-services/common/dbha-v2/tools/internal/cluster/config"
	"dbm-services/common/dbha-v2/tools/internal/cluster/dbm"
)

const cacheStatusUpdateTimeout = 5 * time.Second

// syncCacheStatus mirrors the reset status change into the analysis service's
// local metadata cache (t_dbm_metadata). It is a no-op when analysisStorage is
// not configured; otherwise any failure is returned so the reset flow fails.
func syncCacheStatus(bkCloudID int, instances []config.InstanceAddress, status dbm.DbmMetadataStatus) error {
	if config.ClusterConfig == nil || len(instances) == 0 {
		return nil
	}
	storage := config.ClusterConfig.AnalysisStorage
	if storage.Endpoint == "" {
		return nil
	}

	epoint, err := hanet.Parse(storage.Endpoint, "tcp")
	if err != nil {
		return gerrors.Newf(gerrors.Failure, "invalid analysis storage endpoint, errmsg: %s", err.Error())
	}
	gdb, err := newToolGormDB(
		hamysql.OptionProto(epoint.Proto),
		hamysql.OptionIP(epoint.Host),
		hamysql.OptionPort(epoint.Port),
		hamysql.OptionDBName(hamodel.DatabaseName),
		hamysql.OptionUser(storage.User),
		hamysql.OptionPassword(storage.Password),
	)
	if err != nil {
		return gerrors.Newf(gerrors.Failure, "failed to connect analysis storage, errmsg: %s", err.Error())
	}
	defer gdb.Close()

	ctx, cancel := context.WithTimeout(context.Background(), cacheStatusUpdateTimeout)
	defer cancel()
	for _, inst := range instances {
		err := gdb.DB().WithContext(ctx).Model(&hamodel.DbmMetadata{}).
			Where(hamodel.DbmMetadataFieldBkCloudID+" = ?", bkCloudID).
			Where(hamodel.DbmMetadataFieldListenIP+" = ?", inst.Host).
			Where(hamodel.DbmMetadataFieldListenPort+" = ?", inst.Port).
			UpdateColumns(map[string]any{
				hamodel.DbmMetadataFieldStatus:    string(status),
				hamodel.DbmMetadataFieldUpdatedAt: time.Now(),
			}).Error
		if err != nil {
			return gerrors.Newf(gerrors.Failure,
				"failed to update metadata cache status, ip: %s, port: %d, status: %s, errmsg: %s",
				inst.Host, inst.Port, status, err.Error())
		}
	}
	return nil
}
