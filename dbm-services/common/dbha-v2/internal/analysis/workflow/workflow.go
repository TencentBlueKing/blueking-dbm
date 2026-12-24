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

// Package workflow provides the core workflow engine for DBHA.
package workflow

import (
	"context"
	"fmt"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/apm"
	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/dbm"
	"dbm-services/common/dbha-v2/internal/analysis/storage"
	"dbm-services/common/dbha-v2/internal/analysis/switcher"
	"dbm-services/common/dbha-v2/internal/analysis/switcher/snapshotlogger"
	"dbm-services/common/dbha-v2/internal/analysis/switcher/switchlogger"
	"dbm-services/common/dbha-v2/pkg/discovery"
	"dbm-services/common/dbha-v2/pkg/gerrors"
	"dbm-services/common/dbha-v2/pkg/haapm"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/safe"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"

	"github.com/google/uuid"
)

var (
	ErrCreateMutexFailure    = gerrors.Newf(gerrors.EtcdFailure, "failed to create a mutex for a business")
	ErrReadMetadataFailure   = gerrors.Newf(gerrors.MysqlFailure, "failed to read metadata")
	ErrReadDbMetricFailure   = gerrors.Newf(gerrors.MysqlFailure, "failed to read DB metrics")
	ErrReadDbEventFailure    = gerrors.Newf(gerrors.MysqlFailure, "failed to read DB event")
	ErrReadSkipDbInstFailure = gerrors.Newf(gerrors.MysqlFailure, "failed to read skip db-inst")
	ErrAcquireLockFailure    = gerrors.Newf(gerrors.EtcdFailure, "failed to acquire the lock for the business")
	ErrDetectorFailure       = gerrors.Newf(gerrors.Failure, "detector failure, switching is needed")
)

const (
	scanIntervalLimitMin = 5 * time.Second
	popIntervalLimitMin  = 5 * time.Second
	dbTableStatsInterval = 5 * time.Minute
	readBatchCount       = 1000
	popSwitchSemSize     = 10

	// readDbStatusShardSize bounds the instances in one status query so the generated
	// condition stays well below the MySQL prepared-statement placeholder limit.
	readDbStatusShardSize = 1000
	// readBusinessDbStatusMaxConcurrency bounds the concurrent status queries of one business.
	readBusinessDbStatusMaxConcurrency = 4
)

// Workflow represents the workflow engine for DBHA.
// It is composed of instance discovery, alarm, metadata, switch, detector, and checker.
// It manages two independent periodic loops: scan (detecting failures and pushing to windows)
// and pop-switch (popping matured entries from windows and triggering switching).
type Workflow struct {
	StatusParser

	hadata            *storage.DbhaData
	dbmSync           *Synchronizer
	discoveryCli      *discovery.Client
	discovery         *discovery.Discovery
	registryPrefix    string
	myServiceID       string
	switchers         map[haprobe.DbType]switcher.Switcher
	quit              chan struct{}
	wg                sync.WaitGroup
	instanceDiscovery *InstanceDiscovery
	alarm             *AlarmNotifier
	metadataReader    *MetadataReader
	switchExecutor    *SwitchExecutor
	detectorHandler   *DetectorHandler
	businessChecker   *BusinessChecker
	windowMgr         *BizWindowManager
	reportedCache     *ReportedInstanceCache
	popSwitchSem      chan struct{}
	lockTracker       *InProcessLockTracker // makes the per-biz etcd switch lock reentrant within this AM
	swSnapshotLogger  logger.Logger         // switching-snapshot-* log file; nil disables file snapshots
}

// New creates a workflow instance. discovery and registryPrefix are used to list and watch
// same-module analysis instances for business sharding; myServiceID is this instance's ID.
func New(cli *discovery.Client, db *hamysql.GormDB, disc *discovery.Discovery,
	registryPrefix string, myServiceID string, swSnapshotLogger logger.Logger) (*Workflow, error) {

	wflow := &Workflow{
		hadata: &storage.DbhaData{
			DB: db,
		},

		dbmSync: &Synchronizer{
			db:           db,
			discoveryCli: cli,
			myServiceID:  myServiceID,
		},

		switchers: switcher.Build(),

		discoveryCli:     cli,
		discovery:        disc,
		registryPrefix:   registryPrefix,
		myServiceID:      myServiceID,
		swSnapshotLogger: swSnapshotLogger,
		quit:             make(chan struct{}, 1),
	}

	wflow.alarm = NewAlarmNotifier()
	wflow.instanceDiscovery = NewInstanceDiscovery(wflow.discovery, wflow.registryPrefix,
		wflow.myServiceID, wflow.quit)

	wflow.windowMgr = NewBizWindowManager(config.Cfg.Workflow.WindowDuration, config.Cfg.Workflow.InflightTTL, myServiceID)
	wflow.reportedCache = NewReportedInstanceCache()
	wflow.metadataReader = NewMetadataReader(wflow.hadata, wflow.discoveryCli, myServiceID, wflow.alarm)
	wflow.switchExecutor = NewSwitchExecutor(wflow.hadata, wflow.dbmSync, wflow.switchers, myServiceID)
	wflow.detectorHandler = NewDetectorHandler(wflow.alarm, wflow.windowMgr, wflow.reportedCache, myServiceID)
	wflow.businessChecker = NewBusinessChecker(&wflow.StatusParser, wflow.detectorHandler)

	semSize := config.Cfg.Workflow.PopSwitchSemSize
	if semSize <= 0 {
		logger.Warn("the pop-switch semaphore size(%d) is too small, reset it to the default value(%d)",
			semSize, popSwitchSemSize)
		semSize = popSwitchSemSize
	}
	logger.Info("the pop-switch semaphore size is: %d", semSize)
	wflow.popSwitchSem = make(chan struct{}, semSize)
	wflow.lockTracker = NewInProcessLockTracker()

	return wflow, nil
}

// Run runs the workflow: starts dbm sync, instance watch, and the periodic business scan loop.
func (w *Workflow) Run(ctx context.Context) error {
	clampIntervalToMin("scan", &config.Cfg.Workflow.ScanInterval, scanIntervalLimitMin)
	clampIntervalToMin("pop", &config.Cfg.Workflow.PopInterval, popIntervalLimitMin)

	if err := w.dbmSync.Run(ctx); err != nil {
		logger.Error("failed to run dbm metadata manager, errmsg: %s", err)
		return err
	}

	w.wg.Add(1)
	go func() {
		defer w.wg.Done()
		w.instanceDiscovery.RunWatch(ctx)
	}()

	// Scan timer: periodically scan businesses, detect failures and push into sliding windows
	w.wg.Add(1)
	go func() {
		defer w.wg.Done()
		timer := time.NewTimer(config.Cfg.Workflow.ScanInterval)
		defer timer.Stop()

		for {
			select {
			case <-w.quit:
				logger.Info("the scan loop exited(quit)")
				return

			case <-ctx.Done():
				logger.Info("the scan loop exited(ctx done)")
				return

			case <-timer.C:
				timer.Reset(config.Cfg.Workflow.ScanInterval)
				logger.Debug("the workflow begins to scan the businesses, next scan after: %v", config.Cfg.Workflow.ScanInterval)
				w.ScanBusinesses(ctx)
			}
		}
	}()

	// Switch timer: periodically pop matured entries from sliding windows, match strategies and trigger switching
	w.wg.Add(1)
	go func() {
		defer w.wg.Done()
		timer := time.NewTimer(config.Cfg.Workflow.PopInterval)
		defer timer.Stop()

		for {
			select {
			case <-w.quit:
				logger.Info("the pop-switch loop exited(quit)")
				return

			case <-ctx.Done():
				logger.Info("the pop-switch loop exited(ctx done)")
				return

			case <-timer.C:
				logger.Debug("the workflow begins to pop and switch")
				w.PopAndSwitch(ctx)
				logger.Debug("the workflow will pop and switch, after: %v", config.Cfg.Workflow.PopInterval)
				timer.Reset(config.Cfg.Workflow.PopInterval)
			}
		}
	}()

	// DB table update stats timer: periodically count rows updated within dbTableStatsInterval,
	// grouped by db_type, and report as gauges.
	w.wg.Add(1)
	go w.runDbTableStatsLoop(ctx)

	w.startRetention(ctx)

	return nil
}

// runDbTableStatsLoop periodically reports statistics collected within dbTableStatsInterval as
// gauges: DbmMetadata rows by db_type, and DbhaDataStatus instances and IPs by db_type.
// It exits on quit or ctx cancellation.
func (w *Workflow) runDbTableStatsLoop(ctx context.Context) {
	defer w.wg.Done()

	// Report once first, then enter the interval loop.
	w.reportDbTableUpdatedStats(ctx)

	timer := time.NewTimer(dbTableStatsInterval)
	defer timer.Stop()

	for {
		select {
		case <-w.quit:
			logger.Info("the db table stats loop exited(quit)")
			return

		case <-ctx.Done():
			logger.Info("the db table stats loop exited(ctx done)")
			return

		case <-timer.C:
			w.reportDbTableUpdatedStats(ctx)
			timer.Reset(dbTableStatsInterval)
		}
	}
}

// clampIntervalToMin ensures the given interval is not smaller than the allowed minimum.
// If it is, a warning is emitted and the interval is reset to the minimum in place.
// name is used to label the interval in the log message (e.g. "scan", "pop").
func clampIntervalToMin(name string, current *time.Duration, min time.Duration) {
	if *current >= min {
		return
	}

	logger.Warn("%s interval(%v) is too small, reset it to the default value(%v)",
		name, *current, min)
	*current = min
}

// Close closes the workflow.
func (w *Workflow) Close() {
	if w.quit != nil {
		close(w.quit)
	}

	w.wg.Wait()
	w.quit = nil
}

// newScanSupportedDbTypes converts registered DbTypes into a lookup set.
func newScanSupportedDbTypes(types []haprobe.DbType) map[haprobe.DbType]struct{} {
	out := make(map[haprobe.DbType]struct{}, len(types))
	for _, dt := range types {
		if dt == haprobe.DbTypeNone || dt == haprobe.DbTypeUnknown {
			continue
		}
		out[dt] = struct{}{}
	}
	return out
}

// formatDbTypeSet returns a stable, comma-separated DbType list for logging.
func formatDbTypeSet(types map[haprobe.DbType]struct{}) string {
	parts := make([]string, 0, len(types))
	for dt := range types {
		parts = append(parts, dt.Normalize().String())
	}
	sort.Strings(parts)
	return strings.Join(parts, ",")
}

// filterBySupportedDbTypesForScan removes instances whose DbType has no
// registered switcher. It rebuilds MetaInsts and Conds together so the
// subsequent status query never touches unregistered types.
// An empty set is a wiring error: keep the metadata, warn, and rely on the
// startup self-check to fail fast.
func filterBySupportedDbTypesForScan(
	bizID int,
	bizMeta *BusinessMetadata,
	supported map[haprobe.DbType]struct{},
) {
	if len(supported) == 0 {
		logger.Warn("scan supported db types is empty, skip db type filtering, bizId: %d", bizID)
		return
	}

	keptMeta := make(map[string]*hamodel.DbmMetadata, len(bizMeta.MetaInsts))
	keptConds := make([]*storage.DbInstance, 0, len(bizMeta.Conds))
	skippedCount := 0
	skippedTypes := make(map[haprobe.DbType]struct{})
	skippedClusters := make(map[string]struct{})

	for key, meta := range bizMeta.MetaInsts {
		dt := meta.GetDbType()
		if _, ok := supported[dt]; !ok {
			skippedCount++
			skippedTypes[dt] = struct{}{}
			clusterKey := fmt.Sprintf("clusterName:%s,clusterType:%s,dbType:%s",
				meta.Cluster, meta.ClusterType.String(), dt.Normalize().String())
			skippedClusters[clusterKey] = struct{}{}
			continue
		}

		keptMeta[key] = meta
		keptConds = append(keptConds, &storage.DbInstance{
			BkCloudID: meta.BkCloudID,
			IP:        meta.IP,
			Port:      meta.Port,
		})
	}

	if skippedCount > 0 {
		clusterNames := make([]string, 0, len(skippedClusters))
		for name := range skippedClusters {
			clusterNames = append(clusterNames, name)
		}
		logger.Debug(
			"filtered unsupported db types for scan, bizId: %d, total: %d, kept: %d, "+
				"skipped: %d, supportedDbTypes: [%s], skippedDbTypes: [%s], skippedClusters: [%s]",
			bizID, len(bizMeta.MetaInsts), len(keptMeta), skippedCount,
			formatDbTypeSet(supported), formatDbTypeSet(skippedTypes), strings.Join(clusterNames, ", "),
		)
	}

	*bizMeta = BusinessMetadata{
		MetaInsts: keptMeta,
		Conds:     keptConds,
	}
}

// CheckBusinessWithBizID checks a business by its ID.
// It acquires scan lock, reads metadata and status, and runs checks via BusinessChecker.
func (w *Workflow) CheckBusinessWithBizID(ctx context.Context, bizId int) error {
	logger.Debug("scan the business: %d", bizId)

	_, unlock, err := w.metadataReader.AcquireScanLock(ctx, bizId)
	if err != nil {
		return err
	}
	defer unlock()

	bizMeta, err := w.metadataReader.ReadBusinessMetadata(bizId)
	if err != nil {
		return err
	}

	// Only DbTypes with a registered switcher may enter the scan.
	supported := newScanSupportedDbTypes(switcher.RegisteredDbTypes())
	filterBySupportedDbTypesForScan(bizId, bizMeta, supported)

	// Optional whitelist filter for scan (enableWhiteListForScan). Independent of
	// the later t_skip_dbinstance-based skip filtering in RunBusinessChecks.
	if err := w.filterByWhitelistForScan(ctx, bizId, bizMeta); err != nil {
		return err
	}

	if len(bizMeta.Conds) == 0 {
		logger.Debug("no whitelisted instances to scan, bizId: %d", bizId)
		return nil
	}

	dbStatus, err := w.readBusinessDbStatus(bizMeta, config.Cfg.Workflow.ReadDbMetricOffsetDuration)
	if err != nil {
		logger.Warn("failed to read the DB status with the conditions: %v, bizId: %d, errmsg: %s", bizMeta.Conds, bizId, err)
		return ErrReadDbMetricFailure
	}

	statusData := w.metadataReader.ExtractDbStatusData(dbStatus)

	skipInsts, err := w.metadataReader.ReadBusinessSkipInstances(bizId)
	if err != nil {
		return err
	}

	w.businessChecker.RunBusinessChecks(bizId, dbStatus, statusData, skipInsts, bizMeta.MetaInsts)

	logger.Debug("finished scanning the business: %d", bizId)
	return nil
}

// metricOffsetGroup is the scan conditions sharing one status look-back window.
type metricOffsetGroup struct {
	offset time.Duration
	conds  []*storage.DbInstance
}

// groupCondsByMetricOffset splits the scan conditions by the status look-back window of each
// instance's DB type, so instances sharing a window are read in one query. An instance without
// metadata uses the common window. Groups run from the widest window to the narrowest.
func groupCondsByMetricOffset(bizMeta *BusinessMetadata, offsets config.DbMetricOffsets) []metricOffsetGroup {
	byOffset := make(map[time.Duration][]*storage.DbInstance)
	for _, cond := range bizMeta.Conds {
		offset := offsets.Common
		if meta, ok := bizMeta.MetaInsts[instanceKey(cond.BkCloudID, cond.IP, cond.Port)]; ok && meta != nil {
			offset = offsets.For(meta.GetDbType())
		}
		byOffset[offset] = append(byOffset[offset], cond)
	}

	groups := make([]metricOffsetGroup, 0, len(byOffset))
	for offset, conds := range byOffset {
		groups = append(groups, metricOffsetGroup{offset: offset, conds: conds})
	}
	sort.Slice(groups, func(i, j int) bool { return groups[i].offset < groups[j].offset })

	return groups
}

// dbStatusReadTask is one status query: instances sharing a look-back window, split into a shard.
type dbStatusReadTask struct {
	offset time.Duration
	conds  []*storage.DbInstance
}

// splitDbStatusReadTasks splits each look-back window group into shards of at most shardSize
// instances, so one query never exceeds the placeholder limit.
func splitDbStatusReadTasks(bizMeta *BusinessMetadata,
	offsets config.DbMetricOffsets, shardSize int) []dbStatusReadTask {
	groups := groupCondsByMetricOffset(bizMeta, offsets)

	var tasks []dbStatusReadTask
	for _, g := range groups {
		for start := 0; start < len(g.conds); start += shardSize {
			end := start + shardSize
			if end > len(g.conds) {
				end = len(g.conds)
			}
			tasks = append(tasks, dbStatusReadTask{offset: g.offset, conds: g.conds[start:end]})
		}
	}

	return tasks
}

// dbStatusReadFunc reads the status rows of the given instances with the look-back window.
type dbStatusReadFunc func(conds []*storage.DbInstance, offset time.Duration) (
	[]*hamodel.DbhaDataStatus, error)

// runDbStatusReadTasks executes the status queries concurrently up to maxConcurrency and
// aggregates the rows in task order. The first error is returned and no rows are kept.
func runDbStatusReadTasks(tasks []dbStatusReadTask, read dbStatusReadFunc,
	maxConcurrency int) ([]*hamodel.DbhaDataStatus, error) {
	if len(tasks) == 0 {
		return nil, nil
	}
	if maxConcurrency <= 0 {
		maxConcurrency = 1
	}

	results := make([][]*hamodel.DbhaDataStatus, len(tasks))
	errs := make([]error, len(tasks))

	wg := sync.WaitGroup{}
	sem := make(chan struct{}, maxConcurrency)

	for i, task := range tasks {
		sem <- struct{}{}
		wg.Add(1)

		go func(idx int, t dbStatusReadTask) {
			defer wg.Done()
			defer func() { <-sem }()

			results[idx], errs[idx] = read(t.conds, t.offset)
		}(i, task)
	}
	wg.Wait()

	var dbStatus []*hamodel.DbhaDataStatus
	for i := range tasks {
		if errs[i] != nil {
			return nil, errs[i]
		}
		dbStatus = append(dbStatus, results[i]...)
	}

	return dbStatus, nil
}

// readBusinessDbStatus reads the status rows of the business instances with the look-back
// window of each instance's DB type. A row older than its window is not returned, so the
// instance counts as unreported once its own DB type's tolerance has passed.
func (w *Workflow) readBusinessDbStatus(
	bizMeta *BusinessMetadata, offsets config.DbMetricOffsets,
) ([]*hamodel.DbhaDataStatus, error) {
	tasks := splitDbStatusReadTasks(bizMeta, offsets, readDbStatusShardSize)
	if len(tasks) == 0 {
		return nil, nil
	}

	start := time.Now()
	dbStatus, err := runDbStatusReadTasks(tasks,
		w.metadataReader.ReadDbStatusWithInstances, readBusinessDbStatusMaxConcurrency)
	if err != nil {
		w.metadataReader.reportDbQueryError(apm.MetricQueryTypeReadDBStatus)
		return nil, err
	}
	w.metadataReader.reportDbQueryTime(apm.MetricQueryTypeReadDBStatus, start)

	return dbStatus, nil
}

// ScanBusinesses fetches business IDs, filters by instance sharding,
// and runs CheckBusinessWithBizID for each (with concurrency limit).
func (w *Workflow) ScanBusinesses(ctx context.Context) {
	start := time.Now()

	qCtx, cancel := context.WithTimeout(ctx, config.Cfg.Storage.Timeout)
	bizIDs, err := w.hadata.GetBizIDs(qCtx)
	cancel()
	if err != nil {
		logger.Warn("failed to get business IDs, errmsg: %s", err)
		return
	}

	assigned := w.instanceDiscovery.AssignedBizIDs(bizIDs)

	// Report the business total
	if err := apm.AmBusinessTotal.SetWithLabels(map[string]string{
		haapm.MetricLabelServiceID:   w.myServiceID,
		haapm.MetricLabelServiceName: apm.MetricServerName,
	}, float64(len(assigned))); err != nil {
		logger.Warn("failed to report the business total, errmsg: %s", err)
	}

	wg := sync.WaitGroup{}
	sem := make(chan struct{}, 10)

	for _, bizID := range assigned {
		sem <- struct{}{}
		wg.Add(1)

		go func(bizId int) {
			defer wg.Done()
			defer func() { <-sem }()

			safe.Run(func() {
				err := w.CheckBusinessWithBizID(ctx, bizId)
				if err == nil {
					logger.Info("successfully complete the business check, bizId: %d", bizId)
					return
				}

				logger.Warn("failed to check the business, bizId: %d", bizId)
				w.alarm.TriggerWorkflowAlarm(bizId, err.Error())
			}, safe.WithLabel("ScanBusinesses"))
		}(bizID)
	}

	wg.Wait()

	// report the scan business time consuming
	if err := apm.ScanBusinessTimeConsumingMs.ObserveWithLabels(map[string]string{
		haapm.MetricLabelServiceID:   w.myServiceID,
		haapm.MetricLabelServiceName: apm.MetricServerName,
	}, float64(time.Since(start).Milliseconds())); err != nil {
		logger.Warn("failed to report the scan business time consuming, errmsg: %s", err)
	}

	// report the scan business total
	if err := apm.ScanBusinessTotal.AddWithLabels(map[string]string{
		haapm.MetricLabelServiceID:   w.myServiceID,
		haapm.MetricLabelServiceName: apm.MetricServerName,
	}, float64(len(assigned))); err != nil {
		logger.Warn("failed to report the scan business total, errmsg: %s", err)
	}
}

// PopAndSwitch iterates over assigned business IDs, pops matured entries from sliding windows,
// matches switching strategies, and triggers switching for matched groups.
// Each business acquires an independent SwitchLock to prevent multiple AM instances from
// switching the same business simultaneously. SwitchLock is independent of ScanLock.
func (w *Workflow) PopAndSwitch(ctx context.Context) {
	qCtx, cancel := context.WithTimeout(ctx, config.Cfg.Storage.Timeout)
	bizIDs, err := w.hadata.GetBizIDs(qCtx)
	cancel()
	if err != nil {
		logger.Warn("failed to get business IDs for pop-switch, errmsg: %s", err)
		return
	}

	assigned := w.instanceDiscovery.AssignedBizIDs(bizIDs)

	for _, bizID := range assigned {
		select {
		case w.popSwitchSem <- struct{}{}:
		default:
			logger.Debug("popSwitchSem is full, waiting for a slot, bizId: %d", bizID)
			w.popSwitchSem <- struct{}{}
		}

		go func(bizId int) {
			defer func() { <-w.popSwitchSem }()

			safe.Run(func() {
				w.popAndSwitchForBiz(ctx, bizId)
			}, safe.WithLabel("PopAndSwitch"))
		}(bizID)
	}

	// report the sliding window size
	apm.SlidingWindowSize.Clear()
	for _, bizId := range assigned {
		if err := apm.SlidingWindowSize.SetWithLabels(map[string]string{
			haapm.MetricLabelServiceID:   w.myServiceID,
			haapm.MetricLabelServiceName: apm.MetricServerName,
			apm.MetricLabelBizID:         strconv.Itoa(bizId),
		}, float64(w.windowMgr.WindowLen(bizId))); err != nil {
			logger.Warn("failed to report sliding window size, bizId: %d, errmsg: %s", bizId, err)
		}
	}

	// report the pop-switch business total
	if err := apm.PopSwitchBusinessTotal.AddWithLabels(map[string]string{
		haapm.MetricLabelServiceID:   w.myServiceID,
		haapm.MetricLabelServiceName: apm.MetricServerName,
	}, float64(len(assigned))); err != nil {
		logger.Warn("failed to report the pop-switch business total, errmsg: %s", err)
	}
}

// popAndSwitchForBiz runs one switching pass for a single business:
// acquires the switch lock via lockTracker (reentrant within this AM, mutually
// exclusive across AMs), pops matured entries, marks instances as inflight,
// groups by (BkCloudID, DbType), and dispatches each group for switching.
func (w *Workflow) popAndSwitchForBiz(ctx context.Context, bizId int) {
	start := time.Now()
	defer func() {
		// report the pop-switch business time consuming
		if err := apm.PopSwitchTimeConsumingMs.ObserveWithLabels(map[string]string{
			haapm.MetricLabelServiceID:   w.myServiceID,
			haapm.MetricLabelServiceName: apm.MetricServerName,
		}, float64(time.Since(start).Milliseconds())); err != nil {
			logger.Warn("failed to report the pop-switch time consuming, errmsg: %s", err)
		}
	}()

	unlock, err := w.lockTracker.Acquire(ctx, w.metadataReader, bizId)
	if err != nil {
		logger.Debug("skip pop-switch for biz %d, unable to acquire switch lock, errmsg: %s", bizId, err)
		return
	}
	defer unlock()

	entries := w.windowMgr.PopAndMarkStart(bizId, time.Now())
	if len(entries) == 0 {
		return
	}

	logger.Info("popped %d matured entries for biz %d", len(entries), bizId)
	groups := groupEntriesByCloudAndDbType(bizId, entries)

	var failureGroupFns []func()
	for _, group := range groups {
		failureGroupFns = append(failureGroupFns, func() {
			w.handleFailureGroup(ctx, group)
		})
	}

	wait := safe.GoWaits(failureGroupFns,
		safe.WithLabel("popAndSwitchForBiz"), safe.WithOnPanic(func(pi safe.PanicInfo) {
			logger.Error("panic in pop and switch for biz, biz_id: %d, errmsg: %s", bizId, pi.Reason)
		}))

	wait()
}

func (w *Workflow) handleFailureGroup(ctx context.Context, group *FailureGroup) {
	group.OriginInstances = group.Instances

	releaseKeys := collectGroupInflightKeys(group.Instances)
	defer func() { w.markDoneAll(releaseKeys) }()

	groupMeta := w.switchExecutor.CreateRequestWithGroup(ctx, group)
	if groupMeta == nil || groupMeta.Request == nil {
		return
	}
	req := groupMeta.Request

	matchable, stale := classifyFailureInstancesByMetadata(group.Instances, groupMeta)
	if len(stale) > 0 {
		// Stale instances are cleaned and synced in the background, so strategy matching and
		// switching are not delayed. Their inflight keys are released once that is done and
		// dropped from the final cleanup.
		staleKeys := collectGroupInflightKeys(stale)
		releaseKeys = filterOutReleasedKeys(releaseKeys, staleKeys)
		safe.Go(func() {
			w.handleStaleInstances(ctx, group, stale, groupMeta, staleKeys)
		}, safe.WithLabel("stale-instances"), safe.WithOnPanic(func(pi safe.PanicInfo) {
			logger.Error("panic in stale instance handling, biz_id: %d, errmsg: %s", group.BkBizID, pi.Reason)
		}))
	}
	if len(matchable) == 0 {
		logger.Info("no instances for strategy matching after metadata classification and host exclusion, "+
			"dbType: %s, cloudId: %d, instances: %d",
			group.DbType, group.BkCloudID, len(group.Instances))
		return
	}

	matchResult := w.switchExecutor.MatchStrategies(ctx, &FailureGroup{
		BkBizID:           group.BkBizID,
		BkCloudID:         group.BkCloudID,
		DbType:            group.DbType,
		Instances:         matchable,
		OriginInstances:   group.OriginInstances,
		OriginMetadataSet: group.OriginMetadataSet,
	})
	if matchResult == nil {
		return
	}

	tasks := w.buildGroupTasks(req, matchResult.Groups)
	snapshotLoggers := NewSwitchSnapshotLoggers(w.swSnapshotLogger)
	defer func() {
		for _, snapshotLogger := range snapshotLoggers {
			snapshotLogger.Close()
		}
	}()

	fns := make([]func(), 0, len(tasks))
	for _, task := range tasks {
		fns = append(fns, func() {
			w.executeSwitchAndNotifyTask(ctx, snapshotLoggers, task, matchResult.Strategies)
		})
	}

	wait := safe.GoWaits(fns, safe.WithLabel("failure-group-tasks"), safe.WithOnPanic(func(pi safe.PanicInfo) {
		logger.Error("panic in failure group handling, biz_id: %d, errmsg: %s", group.BkBizID, pi.Reason)
	}))
	wait()
}

// handleStaleInstances removes the cache rows of stale instances, writes the usable metadata of
// their hosts back and alarms on them. It runs in the background and is bounded by
// StaleMetadataSyncTimeout. keys are the inflight keys of stale and are released once this function returns.
func (w *Workflow) handleStaleInstances(
	ctx context.Context,
	group *FailureGroup,
	stale []FailureInstanceInfo,
	meta *GroupMetadata,
	keys []string,
) {
	start := time.Now()
	logger.Info("stale instance cleanup started, bizId: %d, cloudId: %d, instances: %d, startTime: %s",
		group.BkBizID, group.BkCloudID, len(stale), start)
	defer func() {
		w.markDoneAll(keys)

		logger.Info("stale instance cleanup finished, bizId: %d, cloudId: %d, instances: %d, "+
			"startTime: %s, cost: %s",
			group.BkBizID, group.BkCloudID, len(stale), start, time.Since(start).Round(time.Millisecond))
	}()

	timeout := config.Cfg.Workflow.StaleMetadataSyncTimeout
	if timeout <= 0 {
		timeout = config.DefaultStaleMetadataSyncTimeout
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	// Only the usable metadata of the stale hosts is written back; nothing is written when there is none.
	var metadatas []*dbm.DbInstMetadata
	if hostReq := filterRequestByHosts(meta.Request, stale); hostReq != nil {
		metadatas = hostReq.InstData
	}

	summary := FormatInstanceNotifySummary(stale)
	err := w.dbmSync.SyncStaleInstances(ctx, stale, metadatas, meta.QueriedAt)
	if err != nil {
		logger.Warn("failed to sync stale instances, bizId: %d, cloudId: %d, errmsg: %s",
			group.BkBizID, group.BkCloudID, err)
		w.alarm.TriggerWorkflowAlarm(group.BkBizID, fmt.Sprintf(
			"failed to clean up stale failure instances: an error occurred while removing their stale "+
				"cache rows and syncing host metadata, errmsg: %s; notify only; part of the work may be "+
				"done, the rest is completed by the next round or the periodic metadata sync, "+
				"instances: [%s]", err, summary))
		return
	}
	w.alarm.TriggerWorkflowAlarm(group.BkBizID, fmt.Sprintf(
		"stale failure instances missing from DBM metadata, notify only; their cache rows are removed "+
			"and the usable metadata of their hosts is written back; other failure instances on the "+
			"same hosts go to strategy matching in the next round, instances: [%s]", summary))
}

type groupTask struct {
	action hamodel.ActionType
	group  *FailureGroup
	req    *switcher.Request
}

func (w *Workflow) buildGroupTasks(req *switcher.Request, groups []*FailureGroup) []*groupTask {
	occupiedHosts := make(map[string]struct{})
	var tasks []*groupTask

	for _, group := range groups {
		if group.Strategy == nil || group.Strategy.Action != hamodel.ActionTypeSwitch {
			tasks = append(tasks, &groupTask{action: hamodel.ActionTypeNotify, group: group})
			continue
		}

		remaining := filterHostsNotOccupied(group.Instances, occupiedHosts)
		if len(remaining) == 0 {
			logger.Info("skip switch group, all hosts already covered, strategyId: %d", group.Strategy.ID)
			continue
		}

		groupReq := filterRequestByHosts(req, remaining)
		if groupReq == nil || !groupReq.HasDbInstMetadata() {
			logger.Warn("no db inst metadata for switch group, strategyId: %d", group.Strategy.ID)
			continue
		}

		for _, meta := range groupReq.InstData {
			occupiedHosts[hostKey(meta.BkCloudID, meta.IP)] = struct{}{}
		}
		tasks = append(tasks, &groupTask{
			action: hamodel.ActionTypeSwitch,
			group: &FailureGroup{
				BkBizID:           group.BkBizID,
				BkCloudID:         group.BkCloudID,
				DbType:            group.DbType,
				Strategy:          group.Strategy,
				Instances:         remaining,
				OriginInstances:   group.OriginInstances,
				OriginMetadataSet: group.OriginMetadataSet,
			},
			req: groupReq,
		})
	}

	return tasks
}

func (w *Workflow) executeSwitchAndNotifyTask(
	ctx context.Context,
	snapshotLoggers []snapshotlogger.SnapshotLogger,
	task *groupTask,
	strategies []*hamodel.DbSwitchingStrategy,
) {
	switch task.action {
	case hamodel.ActionTypeSwitch:
		w.handleStrategySwitch(ctx, snapshotLoggers, task.group, task.req, strategies)
	case hamodel.ActionTypeNotify:
		w.handleNotifyGroup(ctx, snapshotLoggers, task.group, strategies)
	}
}

func hostKey(bkCloudID int, ip string) string {
	return fmt.Sprintf("%d:%s", bkCloudID, ip)
}

func filterHostsNotOccupied(
	instances []FailureInstanceInfo,
	occupied map[string]struct{},
) []FailureInstanceInfo {
	out := make([]FailureInstanceInfo, 0, len(instances))
	for _, inst := range instances {
		if _, ok := occupied[hostKey(inst.BkCloudID, inst.IP)]; ok {
			logger.Info("skip instance, host already switched, cloudId: %d, ip: %s, port: %d",
				inst.BkCloudID, inst.IP, inst.Port)
			continue
		}
		out = append(out, inst)
	}
	return out
}

// collectGroupInflightKeys returns the deduplicated inflight keys of the given instances.
func collectGroupInflightKeys(insts []FailureInstanceInfo) []string {
	seen := make(map[string]struct{}, len(insts))
	keys := make([]string, 0, len(insts))
	for i := range insts {
		key := inflightKeyOf(&insts[i])
		if _, ok := seen[key]; ok {
			continue
		}
		seen[key] = struct{}{}
		keys = append(keys, key)
	}
	return keys
}

// filterOutReleasedKeys returns the keys that are not in released.
// Keys released before handleFailureGroup returns must be dropped from its final cleanup,
// because a later pop round may have marked the same key again in the meantime.
func filterOutReleasedKeys(keys, released []string) []string {
	if len(released) == 0 {
		return keys
	}
	set := make(map[string]struct{}, len(released))
	for _, key := range released {
		set[key] = struct{}{}
	}
	out := make([]string, 0, len(keys))
	for _, key := range keys {
		if _, ok := set[key]; ok {
			continue
		}
		out = append(out, key)
	}
	return out
}

func (w *Workflow) reportNotifySnapshot(
	snapshotLoggers []snapshotlogger.SnapshotLogger,
	strategy *hamodel.DbSwitchingStrategy,
	strategies []*hamodel.DbSwitchingStrategy,
	group *FailureGroup,
) {
	snapshotData := NewSwitchingSnapshotData(
		strategy,
		strategies,
		group,
		nil,
		hamodel.SnapshotActionTypeNotify,
		w.swSnapshotLogger,
	)
	NewSwitchingSnapshotReport(snapshotLoggers, snapshotData, time.Now()).ReportNotifySnapshot()
}

// reportWhitelistSkippedSwitch writes a skipped-switch snapshot and its detail logs.
func (w *Workflow) reportWhitelistSkippedSwitch(
	snapshotLoggers []snapshotlogger.SnapshotLogger,
	group *FailureGroup,
	metas []*dbm.DbInstMetadata,
	req *switcher.Request,
	strategies []*hamodel.DbSwitchingStrategy,
) {
	if w.swSnapshotLogger == nil {
		return
	}

	// req.InstData holds only whitelisted instances after filtering. An empty request
	// means no real switch snapshot will use req.SwitchID, so reuse it here.
	switchID := req.SwitchID
	if req.HasDbInstMetadata() {
		switchID = generateSwitchID()
	}

	snapshotData := NewSwitchingSnapshotData(
		group.Strategy,
		strategies,
		group,
		&switcher.Request{
			SwitchID:    switchID,
			ActionScope: req.ActionScope,
			DbType:      group.DbType,
			InstData:    metas,
		},
		hamodel.SnapshotActionTypePreSwitch,
		w.swSnapshotLogger,
	)
	if snapshotData == nil {
		return
	}
	report := NewSwitchingSnapshotReport(snapshotLoggers, snapshotData, time.Now())

	loggers, release, err := switchlogger.NewSwitchLoggers()
	if err != nil {
		logger.Error("failed to create switch logger for whitelist skipped switch, errmsg: %s", err)
	}
	defer release()

	message := "cluster not in dbha-v2 whitelist, handed over to dbha-v1 for switching, skip switch"

	switcher.ReportSwitchLogsForInstances(loggers, metas, switcher.SwitchLogContext{
		SwitchID:    switchID,
		ActionScope: req.ActionScope,
		Level:       switchlogger.SwitchFail,
		// req.SwitchID correlates this record with the whitelisted switch of the same request.
		Message: fmt.Sprintf("[BlackWhiteList] %s; switch_id: %s", message, req.SwitchID),
	})

	report.ReportSkippedSwitchSnapshot(message)
}

func (w *Workflow) handleNotifyGroup(
	ctx context.Context,
	snapshotLoggers []snapshotlogger.SnapshotLogger,
	group *FailureGroup,
	strategies []*hamodel.DbSwitchingStrategy,
) {
	strategy := group.Strategy
	if strategy != nil && strategy.Action != hamodel.ActionTypeNotify {
		return
	}

	now := time.Now()

	// Collect the current event of every instance in this notify group.
	reportEvents := buildReportEventsForInstances(group.BkBizID, group.DbType, group.Instances)

	// Read instances already reported in recent notify snapshots (DB fallback).
	reported := w.readReportedInstancesFromSnapshotLogs(ctx, group, reportLogNotifyOnly)

	// Keep only changed events or instances never reported.
	toReport := excludeAlreadyReportedForInstances(group.BkBizID, group.DbType, group.Instances, reported, reportEvents)

	// Matching events inherit the DB window; the rest start a fresh window from now.
	reportEntries := buildReportEntries(reportEvents, reported, now)

	// Write the cache first so a later log/alarm failure cannot repeat the report.
	w.reportedCache.MarkReported(reportEntries, now)

	logReportedCacheMark(group, reported, reportEntries, now)

	if len(toReport) > 0 {
		group = notifyGroupWithInstances(group, toReport)
		w.reportNotifySnapshot(snapshotLoggers, strategy, strategies, group)

		var log string
		if strategy == nil {
			log = fmt.Sprintf(
				"no matching strategy, execute notification only, cloudId: %d, dbType: %s, instances: [%s]",
				group.BkCloudID, group.DbType, FormatInstanceNotifySummary(group.Instances))
		} else {
			log = fmt.Sprintf(
				"strategy action is %s, execute notification, strategyId: %d, cloudId: %d, dbType: %s, instances: [%s]",
				strategy.Action, strategy.ID, group.BkCloudID, group.DbType,
				FormatInstanceNotifySummary(group.Instances))
		}
		logger.Info("%s", log)
		w.alarm.TriggerWorkflowAlarm(group.BkBizID, log)
	}
}

func (w *Workflow) handleStrategySwitch(
	ctx context.Context,
	snapshotLoggers []snapshotlogger.SnapshotLogger,
	group *FailureGroup,
	req *switcher.Request,
	strategies []*hamodel.DbSwitchingStrategy,
) {
	strategy := group.Strategy
	if strategy == nil || strategy.Action != hamodel.ActionTypeSwitch {
		logger.Warn("invalid switch task action")
		return
	}

	req.ActionScope = strategy.Scope
	req.SwitchID = generateSwitchID()

	if err := w.filterByWhitelistForSwitch(ctx, snapshotLoggers, group, req, strategies); err != nil {
		logger.Warn("skip switch because whitelist filter failed, strategyId: %d, errmsg: %s", strategy.ID, err)
		return
	}
	if !req.HasDbInstMetadata() {
		logger.Info("no whitelisted instances remain, notify only, strategyId: %d", strategy.ID)
		return
	}

	logger.Info("trigger switching by strategyId: %d, switchId: %s, dbType: %s, cloudId: %d, instances: %d",
		strategy.ID, req.SwitchID, group.DbType, group.BkCloudID, len(group.Instances))

	// Report the number of instances requested for switching, before the switch executes.
	if err := apm.SwitchingRequestedInstanceTotal.AddWithLabels(map[string]string{
		apm.MetricLabelDbType:        req.DbType.Normalize().String(),
		apm.MetricLabelActionScope:   req.ActionScope.Normalize().String(),
		haapm.MetricLabelServiceID:   w.myServiceID,
		haapm.MetricLabelServiceName: apm.MetricServerName,
	}, float64(len(req.InstData))); err != nil {
		logger.Warn("failed to update switching requested instance total metric, errmsg: %s", err)
	}

	// Build the switching snapshot data
	snapshotData := NewSwitchingSnapshotData(
		strategy,
		strategies,
		group,
		req,
		hamodel.SnapshotActionTypePreSwitch,
		w.swSnapshotLogger,
	)
	if snapshotData == nil {
		logger.Warn("failed to create switching snapshot data, switchId: %s", req.SwitchID)
	}

	w.switchExecutor.TriggerSwitching(group.DbType, req, snapshotLoggers, snapshotData)
}

// generateSwitchID generates a unique switch ID.
func generateSwitchID() string {
	return fmt.Sprintf("%s-%s", config.SwitchIDVersion, strings.ReplaceAll(uuid.New().String(), "-", ""))
}

// markDoneAll releases inflight marks for all the given inflight keys.
func (w *Workflow) markDoneAll(keys []string) {
	w.windowMgr.MarkDone(keys...)
}

// groupEntriesByCloudAndDbType groups window entries by (BkCloudID, DbType) into FailureGroups
// for batch strategy matching and switching.
func groupEntriesByCloudAndDbType(bizID int, entries []*FailureWindowEntry) []*FailureGroup {
	groupMap := make(map[string]*FailureGroup)
	var keys []string

	for _, entry := range entries {
		key := fmt.Sprintf("%d:%s", entry.BkCloudID, entry.DbType)
		if g, ok := groupMap[key]; ok {
			g.Instances = append(g.Instances, entry.FailureInstanceInfo)
		} else {
			groupMap[key] = &FailureGroup{
				BkBizID:   bizID,
				BkCloudID: entry.BkCloudID,
				DbType:    entry.DbType,
				Instances: []FailureInstanceInfo{entry.FailureInstanceInfo},
			}
			keys = append(keys, key)
		}
	}

	// Maintain deterministic order
	sort.Strings(keys)
	groups := make([]*FailureGroup, 0, len(keys))
	for _, k := range keys {
		groups = append(groups, groupMap[k])
	}

	return groups
}

// instanceKey builds a unique instance identifier from cloud id, IP and port.
func instanceKey[T any](bkCloudId int, ip string, port T) string {
	return fmt.Sprintf("%d:%s:%v", bkCloudId, ip, port)
}

func instanceEventKey(bkCloudID int, ip string, port int, eventName haprobe.DbEventName) string {
	return fmt.Sprintf("%d:%s:%d:%s", bkCloudID, ip, port, eventName)
}

// reportDbTableUpdatedStats queries the DbmMetadata and DbhaDataStatus tables for rows
// updated within the last dbTableStatsInterval and reports each group's count to the
// corresponding gauge metric.
func (w *Workflow) reportDbTableUpdatedStats(ctx context.Context) {
	w.reportMetadataUpdatedStats(ctx)
	w.reportStatusUpdatedStats(ctx)
	w.reportStatusIPActiveStats(ctx)
}

// reportMetadataUpdatedStats reports DbmMetadata rows updated within the latest window, by db_type.
func (w *Workflow) reportMetadataUpdatedStats(ctx context.Context) {
	qCtx, cancel := context.WithTimeout(ctx, config.Cfg.Storage.Timeout)
	defer cancel()

	metaCounts, err := w.hadata.CountDbmMetadataUpdatedWithin(qCtx, dbTableStatsInterval)
	if err != nil {
		logger.Warn("failed to count DbmMetadata updated rows, errmsg: %s", err)
		return
	}
	// Clear previous window's series so that instances that stopped updating won't keep their stale values.
	apm.DbmMetadataUpdatedCount.Clear()
	for _, item := range metaCounts {
		if e := apm.DbmMetadataUpdatedCount.SetWithLabels(map[string]string{
			haapm.MetricLabelServiceID:   w.myServiceID,
			haapm.MetricLabelServiceName: apm.MetricServerName,
			apm.MetricLabelDbType:        item.DbType.Normalize().String(),
		}, float64(item.Count)); e != nil {
			logger.Warn("failed to report dbm_metadata_updated_count, dbType: %s, errmsg: %s", item.DbType, e)
		}
	}
}

// reportStatusUpdatedStats reports distinct DbhaDataStatus instances and IPs updated within
// the latest window, by db_type and harvest_type. Both counts come from a single scan.
func (w *Workflow) reportStatusUpdatedStats(ctx context.Context) {
	qCtx, cancel := context.WithTimeout(ctx, config.Cfg.Storage.Timeout)
	defer cancel()

	counts, err := w.hadata.CountDbhaDataStatusUpdatedWithin(qCtx, dbTableStatsInterval)
	if err != nil {
		logger.Warn("failed to count DbhaDataStatus updated instances and ips, errmsg: %s", err)
		return
	}
	// Clear previous window's series so that instances that stopped updating won't keep their stale values.
	apm.DbhaDataStatusUpdatedCount.Clear()
	apm.DbhaDataStatusUpdatedIPCount.Clear()
	for _, item := range counts {
		// Both gauges share the same label set, so one map serves both.
		labels := map[string]string{
			haapm.MetricLabelServiceID:   w.myServiceID,
			haapm.MetricLabelServiceName: apm.MetricServerName,
			apm.MetricLabelDbType:        item.DbType.Normalize().String(),
			apm.MetricLabelHarvestType:   string(normalizeHarvestType(item.HarvestType)),
		}
		if e := apm.DbhaDataStatusUpdatedCount.SetWithLabels(labels,
			float64(item.InstanceCount)); e != nil {
			logger.Warn("failed to report dbha_data_status_updated_count, dbType: %s, harvestType: %s, errmsg: %s",
				item.DbType, item.HarvestType, e)
		}
		if e := apm.DbhaDataStatusUpdatedIPCount.SetWithLabels(labels,
			float64(item.IPCount)); e != nil {
			logger.Warn("failed to report dbha_data_status_updated_ip_count, dbType: %s, harvestType: %s, errmsg: %s",
				item.DbType, item.HarvestType, e)
		}
	}
}

// reportStatusIPActiveStats reports distinct IPs that reported DbhaDataStatus within the
// latest window, by db_type: an active count, not an installed inventory count.
func (w *Workflow) reportStatusIPActiveStats(ctx context.Context) {
	qCtx, cancel := context.WithTimeout(ctx, config.Cfg.Storage.Timeout)
	defer cancel()

	ipCounts, err := w.hadata.CountDbhaDataStatusActiveIPWithin(qCtx, dbTableStatsInterval)
	if err != nil {
		logger.Warn("failed to count DbhaDataStatus active ips, errmsg: %s", err)
		return
	}
	// Clear previous window's series so that instances that stopped updating won't keep their stale values.
	apm.DbhaDataStatusActiveIPCount.Clear()
	for _, item := range ipCounts {
		if e := apm.DbhaDataStatusActiveIPCount.SetWithLabels(map[string]string{
			haapm.MetricLabelServiceID:   w.myServiceID,
			haapm.MetricLabelServiceName: apm.MetricServerName,
			apm.MetricLabelDbType:        item.DbType.Normalize().String(),
		}, float64(item.Count)); e != nil {
			logger.Warn("failed to report dbha_data_status_active_ip_count, dbType: %s, errmsg: %s", item.DbType, e)
		}
	}
}

// normalizeHarvestType maps a missing harvest_type to the default collection group, matching
// how legacy reports that carry no harvest_type are stored.
func normalizeHarvestType(harvestType haprobe.HarvestType) haprobe.HarvestType {
	if harvestType == "" {
		return haprobe.HarvestTypeDefault
	}
	return harvestType
}
