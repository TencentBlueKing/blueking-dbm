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
	"encoding/json"
	"errors"
	"fmt"
	"strconv"
	"strings"
	"sync"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/apm"
	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/dbm"
	"dbm-services/common/dbha-v2/pkg/discovery"
	"dbm-services/common/dbha-v2/pkg/gerrors"
	"dbm-services/common/dbha-v2/pkg/haapm"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"

	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

const (
	electionName                     = "sync-dbm-metadata"
	blackWhiteListQueryMaxAttempts   = 3
	blackWhiteListQueryRetryInterval = 2 * time.Second
)

type metadataFetchResult struct {
	hashValue int
	response  *dbm.Response
	err       error
}

// Synchronizer periodically syncs DBM metadata into the local database cache.
type Synchronizer struct {
	db           *hamysql.GormDB
	cli          *dbm.Client
	wg           sync.WaitGroup
	discoveryCli *discovery.Client
	myServiceID  string
}

// Run starts the metadata synchronization loop.
func (s *Synchronizer) Run(ctx context.Context) error {
	if s.cli == nil {
		s.cli = &dbm.Client{}
	}

	if err := s.updateCache(ctx); err != nil {
		return err
	}

	return nil
}

// Close waits for all background goroutines to finish.
func (s *Synchronizer) Close() {
	s.wg.Wait()
}

// QueryMetadataFromDbm queries metadata from DBM for the given cloud and IPs.
func (s *Synchronizer) QueryMetadataFromDbm(ctx context.Context, bkCloudID int, ips []string) ([]*dbm.DbInstMetadata, error) {
	if s.cli == nil {
		return nil, errors.New("dbm client not initialized")
	}

	// Report DBM API query metadata ip count
	if err := apm.DbmApiQueryMetadataIpCount.SetWithLabels(map[string]string{
		apm.MetricLabelApiName:       apm.MetricApiNameQueryMetadata,
		haapm.MetricLabelServiceID:   s.myServiceID,
		haapm.MetricLabelServiceName: apm.MetricServerName,
	}, float64(len(ips))); err != nil {
		logger.Warn("failed to report dbm api query metadata ip count metric, errmsg: %s", err)
	}

	start := time.Now()
	code, metadatas, err := s.cli.QueryMetadataFromDbm(ctx, bkCloudID, ips)
	if err != nil {
		var gerr *gerrors.Error
		if errors.As(err, &gerr) {
			code = gerr.Code()
		}

		// Report DBM API query metadata request error
		if reportErr := apm.DbmApiQueryMetadataErrorTotal.IncWithLabels(map[string]string{
			apm.MetricLabelApiName:       apm.MetricApiNameQueryMetadata,
			haapm.MetricLabelServiceID:   s.myServiceID,
			haapm.MetricLabelServiceName: apm.MetricServerName,
			apm.MetricLabelStatusCode:    strconv.Itoa(code),
		}); reportErr != nil {
			logger.Warn("failed to report dbm api request error metric, errmsg: %s", reportErr)
		}
	}
	// Report DBM API query metadata request duration
	if reportErr := apm.DbmApiQueryMetadataTimeConsumingMs.ObserveWithLabels(map[string]string{
		apm.MetricLabelApiName:       apm.MetricApiNameQueryMetadata,
		haapm.MetricLabelServiceID:   s.myServiceID,
		haapm.MetricLabelServiceName: apm.MetricServerName,
		apm.MetricLabelStatusCode:    strconv.Itoa(code),
	}, float64(time.Since(start).Milliseconds())); reportErr != nil {
		logger.Warn("failed to report dbm api request time consuming metric, errmsg: %s", reportErr)
	}
	return metadatas, err
}

func (s *Synchronizer) saveRespond(resp *dbm.Response) error {
	start := time.Now()
	defer func() {
		// Report DBM metadata updated time consuming
		if reportErr := apm.DbmMetadataSaveTimeConsumingMs.ObserveWithLabels(map[string]string{
			haapm.MetricLabelServiceID:   s.myServiceID,
			haapm.MetricLabelServiceName: apm.MetricServerName,
		}, float64(time.Since(start).Milliseconds())); reportErr != nil {
			logger.Warn("failed to report dbm metadata save time consuming metric, errmsg: %s", reportErr)
		}
	}()

	return saveMetadata(s.db.DB(), resp.Data)
}

// staleSyncBatchSize is the number of instances handled by one statement when stale cache rows are
// removed and host metadata is written back.
var staleSyncBatchSize = 200

// notRefreshedSinceCond matches cache rows that were not refreshed since the given time.
const notRefreshedSinceCond = "(" + hamodel.DbmMetadataFieldUpdatedAt + " IS NULL OR " +
	hamodel.DbmMetadataFieldUpdatedAt + " < ?)"

// SyncStaleInstances removes the cache rows of stale instances and writes the latest usable metadata
// of their hosts back. The work is done in batches and every batch is committed on its own, so a
// failure or the deadline of ctx leaves only the remaining batches for the next round. A cache row
// refreshed by the periodic metadata sync after queriedAt is kept: that sync only writes instances
// returned by DBM, so the instance is back in DBM since the query and the stale judgment no longer holds.
func (s *Synchronizer) SyncStaleInstances(
	ctx context.Context,
	stale []FailureInstanceInfo,
	metadatas []*dbm.DbInstMetadata,
	queriedAt time.Time,
) error {
	for start := 0; start < len(stale); start += staleSyncBatchSize {
		end := min(start+staleSyncBatchSize, len(stale))
		removed, err := s.removeStaleRows(ctx, stale[start:end], queriedAt)
		if err != nil {
			return fmt.Errorf("failed to remove stale metadata rows %d-%d, errmsg: %w", start, end, err)
		}
		logger.Info("removed stale metadata rows, removed: %d, instances: %d", removed, end-start)
	}

	datas := buildMetadataRows(metadatas)
	for start := 0; start < len(datas); start += staleSyncBatchSize {
		end := min(start+staleSyncBatchSize, len(datas))
		if err := createMetadata(s.db.DB().WithContext(ctx), datas[start:end]); err != nil {
			return fmt.Errorf("failed to save metadata rows %d-%d, errmsg: %w", start, end, err)
		}
	}
	return nil
}

// removeStaleRows removes the cache rows of one batch of stale instances with one statement and
// returns the number of removed rows. Nothing is executed for an empty batch. Rows that are already
// absent or that were refreshed after queriedAt are left alone.
func (s *Synchronizer) removeStaleRows(
	ctx context.Context,
	batch []FailureInstanceInfo,
	queriedAt time.Time,
) (int64, error) {
	if len(batch) == 0 {
		return 0, nil
	}

	cond, args := metadataKeyCondition(batch)
	res := s.db.DB().WithContext(ctx).Where(cond, args...).Where(notRefreshedSinceCond, queriedAt).
		Delete(&hamodel.DbmMetadata{})
	return res.RowsAffected, res.Error
}

// metadataKeyCondition builds the condition that matches the given instances by primary key.
// The keys are compared one by one and joined with OR, because row values are not supported by
// every database engine.
func metadataKeyCondition(insts []FailureInstanceInfo) (string, []interface{}) {
	key := strings.Join([]string{
		hamodel.DbmMetadataFieldBkCloudID + " = ?",
		hamodel.DbmMetadataFieldListenIP + " = ?",
		hamodel.DbmMetadataFieldListenPort + " = ?",
	}, " AND ")

	var cond strings.Builder
	cond.WriteString("(")
	args := make([]interface{}, 0, len(insts)*3)
	for i, inst := range insts {
		if i > 0 {
			cond.WriteString(" OR ")
		}
		cond.WriteString("(" + key + ")")
		args = append(args, inst.BkCloudID, inst.IP, inst.Port)
	}
	cond.WriteString(")")
	return cond.String(), args
}

// saveMetadata writes DBM metadata into the local cache using the given handle.
func saveMetadata(handle *gorm.DB, metadatas []*dbm.DbInstMetadata) error {
	return createMetadata(handle, buildMetadataRows(metadatas))
}

// buildMetadataRows converts DBM metadata into cache rows.
func buildMetadataRows(metadatas []*dbm.DbInstMetadata) []*hamodel.DbmMetadata {
	datas := []*hamodel.DbmMetadata{}
	for _, rsp := range metadatas {
		meta := &hamodel.DbmMetadata{
			BkIdcCityID:     rsp.BkIdcCityID,
			BkBizID:         rsp.BkBizID,
			BkCloudID:       rsp.BkCloudID,
			LogicalCityID:   rsp.LogicalCityID,
			LogicalCityName: rsp.LogicalCityName,
			Port:            rsp.Port,
			AdminPort:       rsp.AdminPort,
			IP:              rsp.IP,
			Cluster:         rsp.Cluster,
			ClusterID:       rsp.ClusterID,
			ClusterType:     rsp.ClusterType,
			MachineType:     rsp.MachineType,
			AccessLayer:     rsp.AccessLayer,
			Status:          string(rsp.Status),
			InstanceRole:    rsp.InstanceRole,
		}

		if rsp.Receiver != nil {
			if data, err := json.Marshal(rsp.Receiver); err != nil {
				logger.Warn("failed to marshal the receiver, errmsg: %s", err)
			} else {
				meta.Receiver = string(data)
			}
		}

		if data, err := json.Marshal(rsp.BindEntry); err != nil {
			logger.Warn("failed to marshal the bind entry, errmsg: %s", err)
		} else {
			meta.BindEntry = string(data)
		}

		if rsp.ProxyInstanceSet != nil {
			if data, err := json.Marshal(rsp.ProxyInstanceSet); err != nil {
				logger.Warn("failed to marshal the proxy insts, errmsg: %s", err)
			} else {
				meta.ProxyInstanceSet = string(data)
			}
		}

		if rsp.BinlogDumpers != nil {
			if data, err := json.Marshal(rsp.BinlogDumpers); err != nil {
				logger.Warn("failed to marshal the binlog dumpers, errmsg: %s", err)
			} else {
				meta.BinlogDumperSet = string(data)
			}
		}

		datas = append(datas, meta)
	}

	return datas
}

// createMetadata inserts the cache rows, or updates the existing rows with the same primary key.
func createMetadata(handle *gorm.DB, datas []*hamodel.DbmMetadata) error {
	if len(datas) == 0 {
		return nil
	}

	// A zero DeletedAt is written as 0000-00-00, which strict MySQL rejects. That failure would
	// skip the updated_at refresh retention relies on, so the column stays unset and stores NULL.
	return handle.Session(&gorm.Session{FullSaveAssociations: true}).
		Omit(hamodel.DbmMetadataFieldDeletedAt).
		Clauses(clause.OnConflict{UpdateAll: true}).
		Create(datas).Error
}

// fetchMetadataResults starts concurrent workers for all hash buckets.
// The returned channel is closed after all workers finish.
func (s *Synchronizer) fetchMetadataResults(
	ctx context.Context,
	baseReq dbm.Request,
	hashCnt int,
) <-chan metadataFetchResult {
	concurrency := config.DbmApiMetadataConcurrency()
	if concurrency > hashCnt {
		concurrency = hashCnt
	}

	jobs := make(chan int)
	results := make(chan metadataFetchResult, concurrency)

	var workers sync.WaitGroup
	workers.Add(concurrency)
	for range concurrency {
		go func() {
			defer workers.Done()
			for hashValue := range jobs {
				req := baseReq
				req.HashValue = hashValue
				_, metaRsp, err := s.cli.RequestMetadata(ctx, &req)
				result := metadataFetchResult{
					hashValue: hashValue,
					response:  metaRsp,
					err:       err,
				}
				select {
				case results <- result:
				case <-ctx.Done():
					return
				}
			}
		}()
	}

	go func() {
		defer close(jobs)
		for idx := 0; idx < hashCnt; idx++ {
			select {
			case jobs <- idx:
			case <-ctx.Done():
				return
			}
		}
	}()

	go func() {
		workers.Wait()
		close(results)
	}()

	return results
}

// syncMetadataFromDbm syncs metadata from dbm.
func (s *Synchronizer) syncMetadataFromDbm(ctx context.Context) error {
	start := time.Now()
	hashCnt := config.Cfg.Workflow.DbmApiMetadataHashCnt
	req := dbm.DefaultRequest
	req.HashCnt = hashCnt
	req.DbCloudToken = config.Cfg.Workflow.DbmApiMetadata.Token
	req.Statuses = []string{string(dbm.Running), string(dbm.Available)}

	// hashCnt is clamped when the config is loaded, so a non-positive value means a broken config
	// and nothing is synced in this round.
	if hashCnt <= 0 {
		s.reportSyncedMetadata(start, true)
		return gerrors.Newf(gerrors.InvalidConfiguration, "invalid dbm api metadata hash count: %d", hashCnt)
	}

	var hasError bool

	resultCh := s.fetchMetadataResults(ctx, req, hashCnt)
	for result := range resultCh {
		if result.err != nil {
			if errors.Is(result.err, dbm.ErrNoResponse) {
				continue
			}
			if ctx.Err() != nil {
				continue
			}

			logger.Warn(
				"failed to request metadata from dbm, api: %s, hash_value: %d, errmsg: %s",
				config.Cfg.Workflow.DbmApiMetadata.Api,
				result.hashValue,
				result.err,
			)

			hasError = true
			continue
		}

		if ctx.Err() != nil {
			continue
		}

		if err := s.saveRespond(result.response); err != nil {
			logger.Warn("failed to save metadata, rows: %d, errmsg: %s",
				len(result.response.Data), err)
		}
	}

	s.reportSyncedMetadata(start, hasError)

	return nil
}

func (s *Synchronizer) updateCache(ctx context.Context) error {
	election, err := s.discoveryCli.CreateElection(electionName)
	if err != nil {
		return err
	}

	s.wg.Add(1)
	go func() {
		defer s.wg.Done()

		if err := election.Campaign(ctx); err != nil {
			election.Close()
			logger.Warn("election failure, errmsg: %s", err)
			election = nil
		}

		timer := time.NewTimer(config.Cfg.Workflow.UpdateDbmCacheInterval)

		for {
			if election == nil {
				election, err = s.discoveryCli.CreateElection(electionName)
				if err != nil {
					logger.Warn("election failure, errmsg: %s", err)
					time.Sleep(100 * time.Millisecond)
					continue
				}

				if err := election.Campaign(ctx); err != nil {
					election.Close()
					logger.Warn("election failure, errmsg: %s", err)
					election = nil
					time.Sleep(100 * time.Millisecond)
					continue
				}
			}

			select {
			case <-election.Done():
				election.Close()
				logger.Warn("network anomaly requires a re-election")
				election = nil

			case <-ctx.Done():
				election.Close()
				logger.Info("exit dbm metadata manager")
				return

			case <-timer.C:
				if err := s.syncMetadataFromDbm(ctx); err != nil {
					logger.Warn("failed to query metadata from dbm, errmsg: %s", err)
				}

				timer.Reset(config.Cfg.Workflow.UpdateDbmCacheInterval)
			}
		}
	}()

	return nil
}

func (s *Synchronizer) reportSyncedMetadata(start time.Time, hasError bool) {
	// Report DBM API sync metadata total
	if reportErr := apm.DbmApiSyncMetadataTotal.IncWithLabels(map[string]string{
		apm.MetricLabelApiName:       apm.MetricApiNameSyncMetadata,
		haapm.MetricLabelServiceID:   s.myServiceID,
		haapm.MetricLabelServiceName: apm.MetricServerName,
	}); reportErr != nil {
		logger.Warn("failed to report dbm api sync metadata total metric, errmsg: %s", reportErr)
	}

	// Report DBM API sync metadata request duration
	if reportErr := apm.DbmApiSyncMetadataTimeConsumingMs.ObserveWithLabels(map[string]string{
		apm.MetricLabelApiName:       apm.MetricApiNameSyncMetadata,
		haapm.MetricLabelServiceID:   s.myServiceID,
		haapm.MetricLabelServiceName: apm.MetricServerName,
	}, float64(time.Since(start).Milliseconds())); reportErr != nil {
		logger.Warn("failed to report dbm api request time consuming metric, errmsg: %s", reportErr)
	}

	// Report DBM API request error if any error occurred
	if hasError {
		if reportErr := apm.DbmApiSyncMetadataErrorTotal.IncWithLabels(map[string]string{
			apm.MetricLabelApiName:       apm.MetricApiNameSyncMetadata,
			haapm.MetricLabelServiceID:   s.myServiceID,
			haapm.MetricLabelServiceName: apm.MetricServerName,
		}); reportErr != nil {
			logger.Warn("failed to report dbm api request error metric, errmsg: %s", reportErr)
		}
	}
}
