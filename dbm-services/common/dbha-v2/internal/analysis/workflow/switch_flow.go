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
	"errors"
	"fmt"
	"strconv"
	"strings"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/apm"
	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/dbm"
	"dbm-services/common/dbha-v2/internal/analysis/storage"
	"dbm-services/common/dbha-v2/internal/analysis/switcher"
	"dbm-services/common/dbha-v2/internal/analysis/switcher/snapshotlogger"
	"dbm-services/common/dbha-v2/internal/analysis/switcher/switchcore"
	"dbm-services/common/dbha-v2/pkg/dbtype"
	"dbm-services/common/dbha-v2/pkg/haapm"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/machine"
	"dbm-services/common/dbha-v2/pkg/monitor"
	"dbm-services/common/dbha-v2/pkg/safe"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"
)

// MatchResult is the result of one strategy-matching pass over a failure group.
type MatchResult struct {
	Groups     []*FailureGroup
	Strategies []*hamodel.DbSwitchingStrategy
}

// GroupMetadata holds the switch request and the metadata key sets for a failure group.
// QueriedAt is the time the DBM metadata query was issued.
type GroupMetadata struct {
	Request           *switcher.Request
	UnavailableKeys   map[string]struct{}
	AvailableKeys     map[string]struct{}
	AvailableHostKeys map[string]struct{}
	QueriedAt         time.Time
}

// SwitchExecutor creates switcher requests from failure groups, matches strategies, and triggers switching.
type SwitchExecutor struct {
	hadata      *storage.DbhaData
	dbmSync     *Synchronizer
	switchers   map[haprobe.DbType]switcher.Switcher
	myServiceID string
}

// NewSwitchExecutor creates a SwitchExecutor.
func NewSwitchExecutor(
	hadata *storage.DbhaData,
	dbmSync *Synchronizer,
	switchers map[haprobe.DbType]switcher.Switcher,
	serviceID string,
) *SwitchExecutor {
	return &SwitchExecutor{hadata: hadata, dbmSync: dbmSync, switchers: switchers, myServiceID: serviceID}
}

// CreateRequestWithGroup creates a switch request and the metadata key sets for a failure group.
func (e *SwitchExecutor) CreateRequestWithGroup(ctx context.Context, group *FailureGroup) *GroupMetadata {
	ips := group.IPs()
	if len(ips) == 0 {
		logger.Warn("empty IP list in failure group, cloudId: %d, dbType: %s", group.BkCloudID, group.DbType)
		return nil
	}

	// Queried by host IP, so DBM returns every instance on those hosts, not just the failed ones.
	// Host level switch relies on this to cover a whole machine.
	queriedAt := time.Now()
	metadatas, err := e.dbmSync.QueryMetadataFromDbm(ctx, group.BkCloudID, ips)
	if err != nil {
		logger.Warn("failed to query metadata from DBM, cloudId: %d, dbType: %s, ips: [%s], instances: %d, errmsg: %s",
			group.BkCloudID, group.DbType, strings.Join(ips, ", "), len(group.Instances), err)
		return nil
	}
	group.OriginMetadataSet = metadatas

	req := &switcher.Request{DbType: group.DbType}
	unavailableKeys := make(map[string]struct{})
	availableKeys := make(map[string]struct{})
	availableHostKeys := make(map[string]struct{})
	metadataInfos := make([]string, 0, len(metadatas))
	for _, meta := range metadatas {
		metadataInfos = append(metadataInfos, fmt.Sprintf(
			"%s:%d,cluster:%s(%d),clusterType:%s,status:%s,role:%s,machineType:%s,bizId:%d,cloudId:%d",
			meta.IP, meta.Port, meta.Cluster, meta.ClusterID, meta.ClusterType,
			meta.Status, meta.InstanceRole, meta.MachineType, meta.BkBizID, meta.BkCloudID))

		key := instanceKey(meta.BkCloudID, meta.IP, meta.Port)
		if meta.Status == dbm.Unavailable {
			unavailableKeys[key] = struct{}{}
			continue
		}

		availableKeys[key] = struct{}{}
		availableHostKeys[hostKey(meta.BkCloudID, meta.IP)] = struct{}{}
		req.AddDbInstMetadata(meta)
	}

	logger.Info("DBM metadata query result, requestedIps: [%s], metadatas: [%s]",
		strings.Join(ips, ", "), strings.Join(metadataInfos, " | "))

	return &GroupMetadata{
		Request:           req,
		UnavailableKeys:   unavailableKeys,
		AvailableKeys:     availableKeys,
		AvailableHostKeys: availableHostKeys,
		QueriedAt:         queriedAt,
	}
}

// MatchStrategies loads and sorts strategies, then greedily binds each unbound instance event.
func (e *SwitchExecutor) MatchStrategies(ctx context.Context, group *FailureGroup) *MatchResult {
	if len(group.Instances) == 0 {
		return nil
	}

	qCtx, cancel := context.WithTimeout(ctx, config.Cfg.Storage.Timeout)
	defer cancel()

	strategies, err := e.hadata.ReadSwitchingStrategyWithBkBizId(qCtx, group.BkBizID)
	if err != nil {
		logger.Warn("failed to read switching strategy, bkBizId: %d, errmsg: %s", group.BkBizID, err)
		return nil
	}

	result := &MatchResult{Strategies: strategies}
	SortCandidates(strategies)

	bound := make(map[string]struct{}, len(group.Instances))
	for _, s := range strategies {
		unbound := filterUnboundInstances(group.Instances, bound)
		if len(unbound) == 0 {
			break
		}

		threshold := s.TriggerCount
		if threshold <= 0 {
			threshold = 1
		}

		var matched []FailureInstanceInfo
		if matchFunc := GetSpecialMatchFunc(s.TriggerEventName); matchFunc != nil {
			matched = matchFunc(unbound, threshold)
		} else {
			matched = FilterInstancesByEventAndCount(unbound, s.TriggerEventName, threshold)
		}
		if len(matched) == 0 {
			continue
		}

		for _, inst := range matched {
			bound[instanceEventKey(inst.BkCloudID, inst.IP, inst.Port, inst.EventName)] = struct{}{}
		}
		result.Groups = append(result.Groups, &FailureGroup{
			BkBizID:           group.BkBizID,
			BkCloudID:         group.BkCloudID,
			DbType:            group.DbType,
			Strategy:          s,
			Instances:         matched,
			OriginInstances:   group.OriginInstances,
			OriginMetadataSet: group.OriginMetadataSet,
		})
	}

	var unmatched []FailureInstanceInfo
	for _, inst := range group.Instances {
		if _, ok := bound[instanceEventKey(inst.BkCloudID, inst.IP, inst.Port, inst.EventName)]; !ok {
			unmatched = append(unmatched, inst)
		}
	}
	if len(unmatched) > 0 {
		result.Groups = append(result.Groups, &FailureGroup{
			BkBizID:           group.BkBizID,
			BkCloudID:         group.BkCloudID,
			DbType:            group.DbType,
			Instances:         unmatched,
			OriginInstances:   group.OriginInstances,
			OriginMetadataSet: group.OriginMetadataSet,
		})
	}

	return result
}

func filterUnboundInstances(instances []FailureInstanceInfo, bound map[string]struct{}) []FailureInstanceInfo {
	out := make([]FailureInstanceInfo, 0, len(instances))
	for _, inst := range instances {
		if _, ok := bound[instanceEventKey(inst.BkCloudID, inst.IP, inst.Port, inst.EventName)]; ok {
			continue
		}
		out = append(out, inst)
	}
	return out
}

// classifyFailureInstancesByMetadata classifies failure instances by the DBM metadata of their hosts
// and returns them as matchable (enter strategy matching), stale (missing from the response but on
// a host with available metadata, cleaned and synced by the caller) and deferred (host without
// available metadata, left to the next round). Instances on a host with stale metadata are left out
// of matching as well, so the host is only cleaned and synced in this round.
func classifyFailureInstancesByMetadata(
	groupInsts []FailureInstanceInfo,
	meta *GroupMetadata,
) (matchable, stale, deferred []FailureInstanceInfo) {
	matchable = make([]FailureInstanceInfo, 0, len(groupInsts))
	excludedHosts := make(map[string]struct{})
	for _, inst := range groupInsts {
		key := instanceKey(inst.BkCloudID, inst.IP, inst.Port)
		if _, ok := meta.AvailableKeys[key]; ok {
			matchable = append(matchable, inst)
			continue
		}
		if _, ok := meta.UnavailableKeys[key]; ok {
			logger.Warn("exclude failure instance from strategy matching, inst: %s, reason: metadata unavailable", key)
			continue
		}
		host := hostKey(inst.BkCloudID, inst.IP)
		if _, ok := meta.AvailableHostKeys[host]; !ok {
			logger.Warn("defer failure instance to next round: no metadata matched the instance and no available "+
				"metadata was returned for its host; keep probing and querying DBM metadata every round "+
				"so that it can still enter strategy matching once DBM metadata becomes available, "+
				"inst: %s, host: %s", key, host)
			deferred = append(deferred, inst)
			continue
		}
		logger.Warn("possibly stale failure instance, notify only and refresh metadata, inst: %s", key)
		stale = append(stale, inst)
		excludedHosts[host] = struct{}{}
	}

	if len(excludedHosts) == 0 {
		return matchable, stale, deferred
	}
	out := make([]FailureInstanceInfo, 0, len(matchable))
	for _, inst := range matchable {
		if _, ok := excludedHosts[hostKey(inst.BkCloudID, inst.IP)]; ok {
			logger.Warn("exclude failure instance from strategy matching, inst: %s, "+
				"reason: host has stale metadata, strategy matching deferred to next round",
				instanceKey(inst.BkCloudID, inst.IP, inst.Port))
			continue
		}
		out = append(out, inst)
	}
	return out, stale, deferred
}

// filterRequestByHosts builds a request containing metadata for the requested hosts only.
func filterRequestByHosts(req *switcher.Request, instances []FailureInstanceInfo) *switcher.Request {
	if req == nil || len(instances) == 0 {
		return nil
	}

	hostSet := make(map[string]struct{}, len(instances))
	for _, inst := range instances {
		hostSet[hostKey(inst.BkCloudID, inst.IP)] = struct{}{}
	}

	groupReq := &switcher.Request{DbType: req.DbType}
	for _, meta := range req.InstData {
		if _, ok := hostSet[hostKey(meta.BkCloudID, meta.IP)]; ok {
			groupReq.AddDbInstMetadata(meta)
		}
	}
	return groupReq
}

// TriggerSwitching runs the switcher for the given db type and posts success/failure alarms.
// The caller owns and closes snapshotLoggers.
func (e *SwitchExecutor) TriggerSwitching(
	dbType haprobe.DbType,
	req *switcher.Request,
	snapshotLoggers []snapshotlogger.SnapshotLogger,
	snapshotData *snapshotlogger.SwitchingSnapshotData,
) {

	if !config.Cfg.Workflow.EnableSwitching {
		logger.Warn("switching operation is disabled")
		return
	}

	sw, exists := e.switchers[dbType]
	if !exists {
		logger.Warn("unknown database type: %s", dbType)
		return
	}

	start := time.Now()
	switchingSnapshotLogger := NewSwitchingSnapshotReport(snapshotLoggers, snapshotData, start)

	// Report before switching snapshot
	switchingSnapshotLogger.ReportBeforeSwitchingSnapshot()

	var rsp *switcher.Response
	safe.Run(func() {
		switchTimeout := config.Cfg.Workflow.SwitchTimeout
		if switchTimeout <= 0 {
			switchTimeout = 10 * time.Minute
		}

		switchCtx, cancel := context.WithTimeout(context.Background(), switchTimeout)
		defer cancel()

		rsp = sw.Switch(switchCtx, req)

		if errors.Is(switchCtx.Err(), context.DeadlineExceeded) {
			logger.Warn("switching timeout, switchTimeout: %s, dbType: %s, switchID: %s", switchTimeout, dbType, req.SwitchID)
		}
	})

	if rsp == nil {
		logger.Error("switch response is nil, possibly due to panic in safe.Run, dbType: %s, switchID: %s",
			dbType, req.SwitchID)
		return
	}

	if rsp.Err == nil {
		logger.Info("switching success for the database type: %s", dbType)
	}

	// Report after switching snapshot
	switchingSnapshotLogger.ReportAfterSwitchingSnapshot(rsp)

	e.reportSwitchingMetrics(start, req, rsp, dbType)
	e.postSuccessAlarms(req, rsp, dbType)
	e.postFailureAlarms(req, rsp, dbType)
}

func (e *SwitchExecutor) reportSwitchingMetrics(start time.Time, req *switcher.Request,
	rsp *switcher.Response, dbType haprobe.DbType) {

	labels := map[string]string{
		apm.MetricLabelDbType:        dbType.Normalize().String(),
		apm.MetricLabelActionScope:   req.ActionScope.Normalize().String(),
		haapm.MetricLabelServiceID:   e.myServiceID,
		haapm.MetricLabelServiceName: apm.MetricServerName,
	}

	// Report the switching time consuming
	if err := apm.SwitchingTimeConsumingMs.ObserveWithLabels(labels,
		float64(time.Since(start).Milliseconds())); err != nil {
		logger.Warn("failed to update switching time consuming metric, errmsg: %s", err)
	}

	// Report the switching instance success total and error total
	successCount := float64(len(req.InstData) - rsp.FailureInstCount())
	if err := apm.SwitchingInstanceSuccessTotal.AddWithLabels(labels, successCount); err != nil {
		logger.Error("failed to update switching instance success total metric, errmsg: %s", err)
	}

	// Report the switching instance error total
	if err := apm.SwitchingInstanceErrorTotal.AddWithLabels(labels,
		float64(rsp.FailureInstCount())); err != nil {
		logger.Error("failed to update switching instance error total metric, errmsg: %s", err)
	}
}

func (e *SwitchExecutor) postSuccessAlarms(req *switcher.Request, rsp *switcher.Response,
	dbType haprobe.DbType) {
	failureInsts := rsp.GetFailureInsts()
	successEvent := dbtype.SwitchSuccessEventName(dbType)
	for _, inst := range req.GetDbInstMetadata() {
		instKey := switchcore.GenerateMetadataKey(inst.BkCloudID, inst.IP, inst.Port)
		if _, exists := failureInsts[instKey]; exists {
			continue
		}

		monitorEvent := &monitor.EventData{
			Name:      string(successEvent),
			Target:    string(instKey),
			Timestamp: uint64(time.Now().UnixMilli()),
		}

		monitorEvent.Content.Content = "switching success"
		monitorEvent.Dimension.BkCloudId = inst.BkCloudID
		monitorEvent.Dimension.BkBizId = inst.BkBizID
		monitorEvent.Dimension.SwitchId = req.SwitchID
		monitorEvent.Dimension.IP = inst.IP
		monitorEvent.Dimension.Port = inst.Port
		monitorEvent.Dimension.DbTypeName = dbType
		monitorEvent.Dimension.DbEventName = successEvent
		fillSwitchV1Dimensions(monitorEvent, inst, req.SwitchID)

		if newMaster, ok := rsp.GetNewMasterInfo(instKey); ok {
			monitorEvent.Dimension.SwitchInfoNewMasterHost = newMaster.Host
			monitorEvent.Dimension.SwitchInfoNewMasterPort = newMaster.Port
			monitorEvent.Dimension.SwitchInfoNewMasterBinlogFile = newMaster.BinlogFile
			monitorEvent.Dimension.SwitchInfoNewMasterBinlogPos = newMaster.BinlogPos
		}

		if err := monitor.PostBKMonitor(config.Cfg.Monitor.Timeout, monitorEvent); err != nil {
			logger.Warn(
				"switching success, failed to post the alarm, inst: %s, errmsg: %s",
				instKey,
				err,
			)
		}
	}
}

func (e *SwitchExecutor) postFailureAlarms(req *switcher.Request, rsp *switcher.Response, dbType haprobe.DbType) {
	failureEvent := dbtype.SwitchFailureEventName(dbType)
	for instKey, inst := range rsp.GetFailureInsts() {
		monitorEvent := &monitor.EventData{
			Name:      string(failureEvent),
			Target:    string(instKey),
			Timestamp: uint64(time.Now().UnixMilli()),
		}

		monitorEvent.Content.Content = rsp.Err.Error()
		monitorEvent.Dimension.BkCloudId = inst.BkCloudID
		monitorEvent.Dimension.BkBizId = inst.BkBizID
		monitorEvent.Dimension.SwitchId = req.SwitchID
		monitorEvent.Dimension.IP = inst.IP
		monitorEvent.Dimension.Port = inst.Port
		monitorEvent.Dimension.DbTypeName = dbType
		monitorEvent.Dimension.DbEventName = failureEvent
		fillSwitchV1Dimensions(monitorEvent, inst, req.SwitchID)

		if err := monitor.PostBKMonitor(config.Cfg.Monitor.Timeout, monitorEvent); err != nil {
			logger.Warn("switching failure, failed to post the alarm, inst: %s, errmsg: %s", instKey, err)
		}
	}
}

// fillSwitchV1Dimensions writes the v1 switch dimensions shared by success and failure alarms.
// inst must be non-nil. switchID is the current switch request id and may be empty.
// new_master_* stays unset; the success path adds those keys only when a new master exists.
func fillSwitchV1Dimensions(event *monitor.EventData, inst *dbm.DbInstMetadata, switchID string) {
	event.Dimension.SwitchInfoServerIpV1 = inst.IP
	event.Dimension.SwitchInfoServerPortV1 = inst.Port
	event.Dimension.SwitchInfoInstanceRoleV1 = string(inst.InstanceRole)
	event.Dimension.SwitchInfoBkBizIdV1 = strconv.Itoa(inst.BkBizID)
	event.Dimension.SwitchInfoClusterDomainV1 = inst.Cluster
	event.Dimension.SwitchInfoMachineTypeV1 = string(inst.MachineType)
	event.Dimension.SwitchInfoIdcV1 = strconv.Itoa(inst.BkIdcCityID)
	event.Dimension.SwitchInfoStatusV1 = string(inst.Status)
	event.Dimension.SwitchInfoCheckIdV1 = generateDoubleCheckID(switchID, inst.BkCloudID, inst.IP)
}

// generateDoubleCheckID derives a stable, machine-scoped ID from the switch context.
func generateDoubleCheckID(switchID string, bkCloudID int, ip string) int64 {
	key := fmt.Sprintf("%s|%d|%s", switchID, bkCloudID, ip)
	id := int64(machine.Hash(key, 63))
	if id == 0 {
		id = 1
	}
	return id
}
