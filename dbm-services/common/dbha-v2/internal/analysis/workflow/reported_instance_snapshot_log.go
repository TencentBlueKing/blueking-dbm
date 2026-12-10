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

	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/dbm"
	"dbm-services/common/dbha-v2/internal/analysis/storage"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"
)

const defaultReportedInstanceTTL = 10 * time.Minute

// reportLogKind identifies which kind of snapshot log recorded an instance.
type reportLogKind uint8

const (
	// reportLogSkippedSwitch matches skipped-switch records (pre-switch + failed).
	reportLogSkippedSwitch reportLogKind = iota
	// reportLogNotifyOnly matches notify-only records (notify + success).
	reportLogNotifyOnly
)

// reportedSnapshotInstance describes the window of an instance recorded by a snapshot log.
type reportedSnapshotInstance struct {
	StartTime time.Time
	TTL       time.Duration
}

// reportedSnapshots holds the newest window per (instance, event) pair; the
// event key comes from one batch, and an empty one matches any event.
type reportedSnapshots map[string]map[haprobe.DbEventName]reportedSnapshotInstance

// lookupReportedEvent finds the window of an already-reported instance event.
func lookupReportedEvent(
	snapshots reportedSnapshots,
	key string,
	event haprobe.DbEventName,
) (reportedSnapshotInstance, bool) {
	byEvent, ok := snapshots[key]
	if !ok {
		return reportedSnapshotInstance{}, false
	}
	if record, ok := byEvent[event]; ok {
		return record, true
	}
	record, ok := byEvent[""]
	return record, ok
}

// reportedInstanceTTL returns the configured cache TTL, with a safe fallback.
func reportedInstanceTTL() time.Duration {
	if config.Cfg.Workflow.ReportedInstanceTTL > 0 {
		return config.Cfg.Workflow.ReportedInstanceTTL
	}
	logger.Warn("invalid reportedInstanceTTL config: %s, fallback to %s",
		config.Cfg.Workflow.ReportedInstanceTTL, defaultReportedInstanceTTL)
	return defaultReportedInstanceTTL
}

// keepSmallestHostEvent keeps the smallest non-empty event per IP within one
// notification batch. Callers pass a fresh map per batch, so normalization
// never crosses batch boundaries and order within a batch does not matter.
func keepSmallestHostEvent(
	fallback map[string]haprobe.DbEventName,
	ip string,
	event haprobe.DbEventName,
) {
	if event == "" {
		return
	}
	if cur, ok := fallback[ip]; !ok || event < cur {
		fallback[ip] = event
	}
}

// readReportedInstancesFromSnapshotLogs returns (instance, event) pairs and
// their windows from recent snapshot logs of the given kind. Each record is
// one batch whose linked instances reuse its own smallest event on the same
// IP; batches with different events stay in separate groups. Records without
// start_time are skipped, newest wins per pair, failures are fail-open.
func (w *Workflow) readReportedInstancesFromSnapshotLogs(
	ctx context.Context,
	group *FailureGroup,
	kind reportLogKind,
) reportedSnapshots {
	action := hamodel.SnapshotActionTypePreSwitch
	status := hamodel.DbSwitchingSnapshotLogStatusFailed
	if kind == reportLogNotifyOnly {
		action = hamodel.SnapshotActionTypeNotify
		status = hamodel.DbSwitchingSnapshotLogStatusSuccess
	}

	queryCtx, cancel := context.WithTimeout(ctx, config.Cfg.Storage.Timeout)
	defer cancel()

	ttl := reportedInstanceTTL()
	records, err := w.hadata.ListRecentSnapshotLogs(queryCtx, storage.RecentSnapshotLogQuery{
		BkBizID:   group.BkBizID,
		BkCloudID: group.BkCloudID,
		Action:    action,
		Status:    status,
		Since:     time.Now().Add(-ttl),
	})
	if err != nil {
		logger.Warn("failed to query recently reported snapshot logs, bizId: %d, action: %s, errmsg: %s",
			group.BkBizID, action, err)
		return reportedSnapshots{}
	}

	result := make(reportedSnapshots)
	for _, record := range records {
		if !record.Instances.Valid {
			continue
		}
		if record.StartTime == nil {
			logger.Warn("snapshot log record has no start time, skip it, bizId: %d, id: %d",
				group.BkBizID, record.ID)
			continue
		}
		dbType := haprobe.DbType(record.DbType)
		// Rebuild the fallback per record: normalization is batch-local.
		batchFallback := make(map[string]haprobe.DbEventName)
		for _, inst := range record.Instances.Data {
			if inst == nil {
				continue
			}
			keepSmallestHostEvent(batchFallback, inst.IP, haprobe.DbEventName(inst.EventName))
		}
		for _, inst := range record.Instances.Data {
			if inst == nil {
				continue
			}
			event := haprobe.DbEventName(inst.EventName)
			if event == "" {
				event = batchFallback[inst.IP]
			}
			key := reportCacheKey(group.BkBizID, group.BkCloudID, inst.IP, inst.Port, dbType)
			byEvent, ok := result[key]
			if !ok {
				byEvent = make(map[haprobe.DbEventName]reportedSnapshotInstance)
				result[key] = byEvent
			}
			// Keep the newest record so the inherited window has the longest remaining time.
			if existing, ok := byEvent[event]; ok && !record.StartTime.After(existing.StartTime) {
				continue
			}
			byEvent[event] = reportedSnapshotInstance{
				StartTime: *record.StartTime,
				TTL:       ttl,
			}
		}
	}
	return result
}

// buildReportEventsForInstances builds cache events keyed by failure instance.
func buildReportEventsForInstances(
	bkBizID int,
	dbType haprobe.DbType,
	instances []FailureInstanceInfo,
) map[string]haprobe.DbEventName {
	events := make(map[string]haprobe.DbEventName, len(instances))
	for i := range instances {
		inst := &instances[i]
		key := reportCacheKey(bkBizID, inst.BkCloudID, inst.IP, inst.Port, dbType)
		events[key] = inst.EventName
	}
	return events
}

// buildReportEventsForMetas builds cache events for metadata instances. Matched
// failures keep their event; others reuse the smallest event on the same IP in
// the current failure group, so only this batch's notified instances share it.
func buildReportEventsForMetas(
	bkBizID int,
	dbType haprobe.DbType,
	group *FailureGroup,
	metas []*dbm.DbInstMetadata,
) map[string]haprobe.DbEventName {
	groupFallback := make(map[string]haprobe.DbEventName)
	for i := range group.Instances {
		inst := &group.Instances[i]
		keepSmallestHostEvent(groupFallback, inst.IP, inst.EventName)
	}

	failureEvents := buildReportEventsForInstances(bkBizID, dbType, group.Instances)
	events := make(map[string]haprobe.DbEventName, len(metas))
	for _, meta := range metas {
		key := reportCacheKey(bkBizID, meta.BkCloudID, meta.IP, meta.Port, dbType)
		if event, ok := failureEvents[key]; ok && event != "" {
			events[key] = event
			continue
		}
		events[key] = groupFallback[meta.IP]
	}
	return events
}

// buildReportEntries prepares cache entries for every instance in this round. Only
// instances whose snapshot log event matches the current event inherit that log's window;
// the others start a new window from now. An event-less record also inherits its window,
// so a degraded record cannot keep renewing the cache TTL.
func buildReportEntries(
	reportEvents map[string]haprobe.DbEventName,
	reported reportedSnapshots,
	now time.Time,
) map[string]ReportCacheEntry {
	ttl := reportedInstanceTTL()
	entries := make(map[string]ReportCacheEntry, len(reportEvents))
	for key, event := range reportEvents {
		entry := ReportCacheEntry{EventName: event, SetAt: now, ExpireAt: now.Add(ttl)}
		if record, ok := lookupReportedEvent(reported, key, event); ok {
			entry.SetAt = record.StartTime
			entry.ExpireAt = record.StartTime.Add(record.TTL)
		}
		entries[key] = entry
	}
	return entries
}

// logReportedCacheMark writes a per-instance log for every entry written by MarkReported.
// All time fields come from the entry, so the log matches the cache exactly.
func logReportedCacheMark(
	group *FailureGroup,
	reported reportedSnapshots,
	entries map[string]ReportCacheEntry,
	now time.Time,
) {
	for key, entry := range entries {
		info := ReportCheckInfo{
			Inst:      key,
			Event:     entry.EventName,
			SetAt:     entry.SetAt,
			ExpireAt:  entry.ExpireAt,
			TTL:       entry.ExpireAt.Sub(entry.SetAt),
			Remaining: entry.ExpireAt.Sub(now).Round(time.Second),
			Reason:    reportReasonNoKey,
			Source:    reportSourceCache,
		}
		if _, ok := lookupReportedEvent(reported, key, entry.EventName); ok {
			info.CachedEvent = entry.EventName
			info.Reason = reportReasonHit
			info.Source = reportSourceDB
			logReported("restore reported instance cache from snapshot logs", info,
				group.BkBizID, group.DbType)
			continue
		}
		logReported("record newly reported instance cache", info, group.BkBizID, group.DbType)
	}
}

// excludeAlreadyReportedForInstances removes instances whose snapshot log event matches
// the current event. A changed event must be reported again when the record carries an
// event; an event-less record only proves the instance was reported, so it stays silent.
func excludeAlreadyReportedForInstances(
	bkBizID int,
	dbType haprobe.DbType,
	instances []FailureInstanceInfo,
	reported reportedSnapshots,
	reportEvents map[string]haprobe.DbEventName,
) []FailureInstanceInfo {
	filtered := make([]FailureInstanceInfo, 0, len(instances))
	for i := range instances {
		inst := &instances[i]
		key := reportCacheKey(bkBizID, inst.BkCloudID, inst.IP, inst.Port, dbType)
		if _, ok := lookupReportedEvent(reported, key, reportEvents[key]); ok {
			continue
		}
		filtered = append(filtered, *inst)
	}
	return filtered
}

// excludeAlreadyReportedForMetas removes metadata instances whose snapshot log event
// matches the current event. A changed event must be reported again when the record
// carries an event; an event-less record only proves the instance was reported, so it
// stays silent.
func excludeAlreadyReportedForMetas(
	bkBizID int,
	dbType haprobe.DbType,
	metas []*dbm.DbInstMetadata,
	reported reportedSnapshots,
	reportEvents map[string]haprobe.DbEventName,
) []*dbm.DbInstMetadata {
	filtered := make([]*dbm.DbInstMetadata, 0, len(metas))
	for _, meta := range metas {
		key := reportCacheKey(bkBizID, meta.BkCloudID, meta.IP, meta.Port, dbType)
		if _, ok := lookupReportedEvent(reported, key, reportEvents[key]); ok {
			continue
		}
		filtered = append(filtered, meta)
	}
	return filtered
}

// notifyGroupWithInstances creates a shallow copy of the group with replaced instances.
func notifyGroupWithInstances(group *FailureGroup, instances []FailureInstanceInfo) *FailureGroup {
	copied := *group
	copied.Instances = instances
	return &copied
}
