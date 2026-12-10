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
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/dbm"
	"dbm-services/common/dbha-v2/internal/analysis/testutil"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"
)

func setupStorageTimeoutForTest(t *testing.T) {
	t.Helper()
	old := config.Cfg.Storage.Timeout
	config.Cfg.Storage.Timeout = time.Second
	t.Cleanup(func() {
		config.Cfg.Storage.Timeout = old
	})
}

// withinSnapshotTestTime tolerates the timestamp precision of the SQLite driver.
func withinSnapshotTestTime(got, want time.Time) bool {
	delta := got.Sub(want)
	return delta > -time.Second && delta < time.Second
}

type snapshotLogFixture struct {
	SwitchID  string
	Action    hamodel.SnapshotActionType
	Status    hamodel.DbSwitchingSnapshotLogStatus
	DbType    string
	EventName string
	Port      int
	StartTime *time.Time
}

func (f snapshotLogFixture) toRecord() *hamodel.DbSwitchingSnapshotLog {
	finished := time.Now()
	if f.StartTime != nil {
		finished = f.StartTime.Add(time.Second)
	}
	return &hamodel.DbSwitchingSnapshotLog{
		SwitchID:     f.SwitchID,
		DbType:       f.DbType,
		Action:       f.Action,
		Status:       f.Status,
		BkBizID:      testBkBizID,
		BkCloudID:    testBkCloudID,
		StartTime:    f.StartTime,
		FinishedTime: &finished,
		Instances: hamodel.JSON[[]*hamodel.SwitchingSnapshotInstance]{
			Valid: true,
			Data: []*hamodel.SwitchingSnapshotInstance{
				{IP: testIP, Port: f.Port, EventName: f.EventName},
			},
		},
	}
}

func writeSnapshotLog(t *testing.T, td *testutil.TestDbhaData, f snapshotLogFixture) {
	t.Helper()
	if err := td.GormDB.Create(f.toRecord()).Error; err != nil {
		t.Fatalf("failed to insert snapshot log %s: %v", f.SwitchID, err)
	}
}

func newSnapshotQueryWorkflow(t *testing.T) (*Workflow, *testutil.TestDbhaData) {
	t.Helper()
	td := testutil.NewTestDbhaData(t)
	return &Workflow{hadata: td.DbhaData}, td
}

func newSnapshotQueryGroup() *FailureGroup {
	return &FailureGroup{
		BkBizID:   testBkBizID,
		BkCloudID: testBkCloudID,
		DbType:    testMysqlDbType,
	}
}

func skippedSwitchFixture(switchID, event string, start time.Time) snapshotLogFixture {
	return snapshotLogFixture{
		SwitchID:  switchID,
		Action:    hamodel.SnapshotActionTypePreSwitch,
		Status:    hamodel.DbSwitchingSnapshotLogStatusFailed,
		DbType:    string(testMysqlDbType),
		EventName: event,
		Port:      testPort,
		StartTime: &start,
	}
}

func TestReadReportedInstancesByKind(t *testing.T) {
	setupStorageTimeoutForTest(t)
	w, td := newSnapshotQueryWorkflow(t)
	now := time.Now()
	writeSnapshotLog(t, td, skippedSwitchFixture("skip-1", string(testEventA), now))
	notify := skippedSwitchFixture("notify-1", string(testEventB), now)
	notify.Action = hamodel.SnapshotActionTypeNotify
	notify.Status = hamodel.DbSwitchingSnapshotLogStatusSuccess
	writeSnapshotLog(t, td, notify)

	group := newSnapshotQueryGroup()
	key := reportedTestKey(testPort, testMysqlDbType)

	skipped := w.readReportedInstancesFromSnapshotLogs(
		context.Background(), group, reportLogSkippedSwitch)
	if len(skipped) != 1 {
		t.Fatalf("skipped-switch query returned %+v", skipped)
	}
	record, ok := lookupReportedEvent(skipped, key, testEventA)
	if !ok || !withinSnapshotTestTime(record.StartTime, now) || record.TTL <= 0 {
		t.Fatalf("snapshot window was not carried: %+v", skipped[key])
	}

	notified := w.readReportedInstancesFromSnapshotLogs(
		context.Background(), group, reportLogNotifyOnly)
	if _, ok := lookupReportedEvent(notified, key, testEventB); !ok {
		t.Fatalf("notify-only query returned %+v", notified)
	}
}

func TestReadReportedInstancesKeepsEventsSeparate(t *testing.T) {
	setupStorageTimeoutForTest(t)
	w, td := newSnapshotQueryWorkflow(t)
	older := time.Now().Add(-5 * time.Minute)
	newer := time.Now().Add(-time.Minute)
	newest := time.Now().Add(-30 * time.Second)
	writeSnapshotLog(t, td, skippedSwitchFixture("older", string(testEventA), older))
	writeSnapshotLog(t, td, skippedSwitchFixture("newer", string(testEventB), newer))
	writeSnapshotLog(t, td, skippedSwitchFixture("newest-A", string(testEventA), newest))

	group := newSnapshotQueryGroup()
	got := w.readReportedInstancesFromSnapshotLogs(
		context.Background(), group, reportLogSkippedSwitch)
	key := reportedTestKey(testPort, testMysqlDbType)
	if len(got) != 1 || len(got[key]) != 2 {
		t.Fatalf("different events must stay as separate groups: %+v", got)
	}
	recordA, okA := lookupReportedEvent(got, key, testEventA)
	recordB, okB := lookupReportedEvent(got, key, testEventB)
	if !okA || !okB || !withinSnapshotTestTime(recordA.StartTime, newest) ||
		!withinSnapshotTestTime(recordB.StartTime, newer) {
		t.Fatalf("the newest record must win within each event group: %+v", got[key])
	}
}

func TestReadReportedInstancesSeparatesDbType(t *testing.T) {
	setupStorageTimeoutForTest(t)
	w, td := newSnapshotQueryWorkflow(t)
	now := time.Now()
	writeSnapshotLog(t, td, skippedSwitchFixture("snap-mysql", string(testEventA), now))
	redis := skippedSwitchFixture("snap-redis", string(testEventA), now)
	redis.DbType = string(testRedisDbType)
	writeSnapshotLog(t, td, redis)

	group := newSnapshotQueryGroup()
	got := w.readReportedInstancesFromSnapshotLogs(
		context.Background(), group, reportLogSkippedSwitch)
	if len(got) != 2 {
		t.Fatalf("different dbType records must produce separate keys, got %d: %+v", len(got), got)
	}
	for _, key := range []string{
		reportedTestKey(testPort, testMysqlDbType),
		reportedTestKey(testPort, testRedisDbType),
	} {
		if _, ok := got[key]; !ok {
			t.Fatalf("missing key %s in %+v", key, got)
		}
	}
}

func TestReadReportedInstancesIgnoresNullStartTime(t *testing.T) {
	setupStorageTimeoutForTest(t)
	w, td := newSnapshotQueryWorkflow(t)
	now := time.Now()
	nullStart := skippedSwitchFixture("null-start", string(testEventA), now)
	nullStart.StartTime = nil
	writeSnapshotLog(t, td, nullStart)

	// Gorm's autoCreateTime fills the column on insert; force it back to NULL so the
	// query's start_time condition is exercised. The reader's nil guard is defensive:
	// the SQL condition already filters NULL rows out.
	if err := td.GormDB.Model(&hamodel.DbSwitchingSnapshotLog{}).
		Where("switch_id = ?", "null-start").
		UpdateColumn("start_time", nil).Error; err != nil {
		t.Fatalf("failed to clear start_time: %v", err)
	}

	group := newSnapshotQueryGroup()
	got := w.readReportedInstancesFromSnapshotLogs(
		context.Background(), group, reportLogSkippedSwitch)
	if len(got) != 0 {
		t.Fatalf("a record without start_time must not be reported: %+v", got)
	}
}

func TestReadReportedInstancesFailOpenOnCancelledContext(t *testing.T) {
	setupStorageTimeoutForTest(t)
	w, td := newSnapshotQueryWorkflow(t)
	writeSnapshotLog(t, td, skippedSwitchFixture("cancel", string(testEventA), time.Now()))

	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	got := w.readReportedInstancesFromSnapshotLogs(ctx, newSnapshotQueryGroup(), reportLogSkippedSwitch)
	if len(got) != 0 {
		t.Fatalf("a failed query must fail-open with an empty result, got %+v", got)
	}
}

func TestReadReportedInstancesFallsBackToHostEvent(t *testing.T) {
	setupStorageTimeoutForTest(t)
	w, td := newSnapshotQueryWorkflow(t)
	rec := skippedSwitchFixture("host-fallback", string(testEventA), time.Now()).toRecord()
	// Snapshot order differs from the cache-side failure order: B appears before A.
	rec.Instances.Data = []*hamodel.SwitchingSnapshotInstance{
		{IP: testIP, Port: testPort + 2},
		{IP: testIP, Port: testPort + 1, EventName: string(testEventB)},
		{IP: testIP, Port: testPort, EventName: string(testEventA)},
	}
	if err := td.GormDB.Create(rec).Error; err != nil {
		t.Fatalf("failed to insert snapshot log: %v", err)
	}

	got := w.readReportedInstancesFromSnapshotLogs(
		context.Background(), newSnapshotQueryGroup(), reportLogSkippedSwitch)
	if len(got) != 3 {
		t.Fatalf("expected 3 instance keys, got %d: %+v", len(got), got)
	}
	_, okA := lookupReportedEvent(got, reportedTestKey(testPort, testMysqlDbType), testEventA)
	_, okB := lookupReportedEvent(got, reportedTestKey(testPort+1, testMysqlDbType), testEventB)
	if !okA || !okB {
		t.Fatalf("snapshot events must keep their own values: %+v", got)
	}
	if _, ok := lookupReportedEvent(got, reportedTestKey(testPort+2, testMysqlDbType), testEventA); !ok {
		t.Fatalf("linked instance must reuse the smallest event of this snapshot record: %+v", got)
	}
}

func TestHostFallbackConsistencyAcrossCacheAndSnapshot(t *testing.T) {
	setupStorageTimeoutForTest(t)
	w, td := newSnapshotQueryWorkflow(t)

	failures := []FailureInstanceInfo{
		newReportedTestInstance(testEventA, testPort),
		newReportedTestInstance(testEventB, testPort+1),
	}
	group := &FailureGroup{
		BkBizID:   testBkBizID,
		BkCloudID: testBkCloudID,
		DbType:    testMysqlDbType,
		Instances: failures,
	}
	metas := []*dbm.DbInstMetadata{
		{BkBizID: testBkBizID, BkCloudID: testBkCloudID, IP: testIP, Port: testPort},
		{BkBizID: testBkBizID, BkCloudID: testBkCloudID, IP: testIP, Port: testPort + 1},
		{BkBizID: testBkBizID, BkCloudID: testBkCloudID, IP: testIP, Port: testPort + 2},
	}
	reportEvents := buildReportEventsForMetas(testBkBizID, testMysqlDbType, group, metas)

	// Snapshot writing uses the real helper with a different metadata order.
	checkTimeByInst := make(map[string]*FailureInstanceInfo, len(failures))
	for i := range failures {
		inst := &failures[i]
		checkTimeByInst[instanceKey(inst.BkCloudID, inst.IP, inst.Port)] = inst
	}
	reversed := []*dbm.DbInstMetadata{metas[2], metas[1], metas[0]}
	rec := skippedSwitchFixture("joint-fallback", string(testEventA), time.Now()).toRecord()
	rec.Instances.Data = buildInstancesListFromMetadata(reversed, checkTimeByInst, 0)
	if err := td.GormDB.Create(rec).Error; err != nil {
		t.Fatalf("failed to insert snapshot log: %v", err)
	}

	reported := w.readReportedInstancesFromSnapshotLogs(
		context.Background(), group, reportLogSkippedSwitch)
	if len(reported) != len(reportEvents) {
		t.Fatalf("cache events %v disagree with DB records %+v", reportEvents, reported)
	}
	for key, event := range reportEvents {
		if _, ok := lookupReportedEvent(reported, key, event); !ok {
			t.Fatalf("key %s: cache event %q disagrees with DB records %+v", key, event, reported[key])
		}
	}
	toReport := excludeAlreadyReportedForMetas(
		testBkBizID, testMysqlDbType, metas, reported, reportEvents)
	if len(toReport) != 0 {
		t.Fatalf("deterministic fallback must not produce repeated reports: %v", toReport)
	}
}

// TestEventlessSnapshotSuppressesByInstance fixes the accepted trade-off: when every
// event_name on an IP is empty, the record has no comparison data, so its instances
// stay silent by existence for about one ReportedInstanceTTL, even if the current
// event has changed. A new event is reported by the failure instance carrying an event.
func TestEventlessSnapshotSuppressesByInstance(t *testing.T) {
	setupStorageTimeoutForTest(t)
	w, td := newSnapshotQueryWorkflow(t)

	// Linked instances reported alone: every event_name on this IP is empty.
	rec := skippedSwitchFixture("eventless", "", time.Now()).toRecord()
	rec.Instances.Data = []*hamodel.SwitchingSnapshotInstance{
		{IP: testIP, Port: testPort},
		{IP: testIP, Port: testPort + 1},
	}
	if err := td.GormDB.Create(rec).Error; err != nil {
		t.Fatalf("failed to insert snapshot log: %v", err)
	}

	reported := w.readReportedInstancesFromSnapshotLogs(
		context.Background(), newSnapshotQueryGroup(), reportLogSkippedSwitch)
	if len(reported) != 2 {
		t.Fatalf("expected 2 instance keys, got %d: %+v", len(reported), reported)
	}
	for _, port := range []int{testPort, testPort + 1} {
		byEvent := reported[reportedTestKey(port, testMysqlDbType)]
		if len(byEvent) != 1 {
			t.Fatalf("eventless record must have one group, got %+v", byEvent)
		}
		if _, ok := byEvent[""]; !ok {
			t.Fatalf("eventless record must be stored under the empty event key: %+v", byEvent)
		}
	}

	// Simulated restart: the memory cache is empty, only DB records decide.
	failures := []FailureInstanceInfo{newReportedTestInstance(testEventA, testPort)}
	group := &FailureGroup{
		BkBizID:   testBkBizID,
		BkCloudID: testBkCloudID,
		DbType:    testMysqlDbType,
		Instances: failures,
	}
	metas := []*dbm.DbInstMetadata{
		{BkBizID: testBkBizID, BkCloudID: testBkCloudID, IP: testIP, Port: testPort},
		{BkBizID: testBkBizID, BkCloudID: testBkCloudID, IP: testIP, Port: testPort + 1},
		{BkBizID: testBkBizID, BkCloudID: testBkCloudID, IP: testIP, Port: testPort + 2},
	}
	reportEvents := buildReportEventsForMetas(testBkBizID, testMysqlDbType, group, metas)
	// The two recorded instances are silent even though the current event is non-empty.
	toReport := excludeAlreadyReportedForMetas(
		testBkBizID, testMysqlDbType, metas, reported, reportEvents)
	if len(toReport) != 1 || toReport[0].Port != testPort+2 {
		t.Fatalf("only instances absent from the record should be reported, got %v", toReport)
	}

	entries := buildReportEntries(reportEvents, reported, time.Now())
	for _, port := range []int{testPort, testPort + 1} {
		if !entries[reportedTestKey(port, testMysqlDbType)].SetAt.Equal(*rec.StartTime) {
			t.Fatalf("eventless record must inherit the DB window for port %d", port)
		}
	}
}

func TestSnapshotWithEventStillComparesEvents(t *testing.T) {
	setupStorageTimeoutForTest(t)
	w, td := newSnapshotQueryWorkflow(t)
	rec := skippedSwitchFixture("with-event", string(testEventA), time.Now()).toRecord()
	rec.Instances.Data = []*hamodel.SwitchingSnapshotInstance{
		{IP: testIP, Port: testPort, EventName: string(testEventA)},
		{IP: testIP, Port: testPort + 1},
	}
	if err := td.GormDB.Create(rec).Error; err != nil {
		t.Fatalf("failed to insert snapshot log: %v", err)
	}

	reported := w.readReportedInstancesFromSnapshotLogs(
		context.Background(), newSnapshotQueryGroup(), reportLogSkippedSwitch)
	key := reportedTestKey(testPort+1, testMysqlDbType)
	if _, ok := lookupReportedEvent(reported, key, testEventA); !ok {
		t.Fatalf("linked instance must be normalized to the host event: %+v", reported[key])
	}
	if _, ok := lookupReportedEvent(reported, key, testEventB); ok {
		t.Fatal("a changed event must still be reported for records carrying an event")
	}
}

// TestAlternatingHostEventsStaySilentWithMultiGroupSnapshots verifies that alternating
// failure events on one host stay silent once both events are recorded in the DB:
// round 0 and 1 report the whole host, later rounds stay silent (2 alarms total).
func TestAlternatingHostEventsStaySilentWithMultiGroupSnapshots(t *testing.T) {
	setupStorageTimeoutForTest(t)
	w, td := newSnapshotQueryWorkflow(t)

	metas := []*dbm.DbInstMetadata{
		{BkBizID: testBkBizID, BkCloudID: testBkCloudID, IP: testIP, Port: testPort},
		{BkBizID: testBkBizID, BkCloudID: testBkCloudID, IP: testIP, Port: testPort + 1},
		{BkBizID: testBkBizID, BkCloudID: testBkCloudID, IP: testIP, Port: testPort + 2},
	}
	tasks := []struct {
		inst     FailureInstanceInfo
		switchID string
	}{
		{newReportedTestInstance(testEventA, testPort), "m2-r0"},
		{newReportedTestInstance(testEventB, testPort+2), "m2-r1"},
		{newReportedTestInstance(testEventA, testPort), "m2-r2"},
		{newReportedTestInstance(testEventB, testPort+2), "m2-r3"},
	}
	cache := NewReportedInstanceCache()
	base := time.Now()
	alarms := 0

	for i, task := range tasks {
		now := base.Add(time.Duration(i) * time.Second)
		inst := task.inst
		skip, _ := cache.CheckRecentReport(&inst)
		if skip {
			continue
		}

		group := &FailureGroup{
			BkBizID:   testBkBizID,
			BkCloudID: testBkCloudID,
			DbType:    testMysqlDbType,
			Instances: []FailureInstanceInfo{inst},
		}
		reportEvents := buildReportEventsForMetas(testBkBizID, testMysqlDbType, group, metas)
		reported := w.readReportedInstancesFromSnapshotLogs(
			context.Background(), group, reportLogSkippedSwitch)
		toReport := excludeAlreadyReportedForMetas(
			testBkBizID, testMysqlDbType, metas, reported, reportEvents)
		cache.MarkReported(buildReportEntries(reportEvents, reported, now), now)

		if len(toReport) == 0 {
			continue
		}
		alarms++
		if i > 1 {
			t.Fatalf("round %d: unexpected report after both events were recorded", i)
		}
		if len(toReport) != len(metas) {
			t.Fatalf("round %d: expected the whole host to be reported, got %v", i, toReport)
		}
		checkTimeByInst := map[string]*FailureInstanceInfo{
			instanceKey(inst.BkCloudID, inst.IP, inst.Port): &inst,
		}
		rec := skippedSwitchFixture(task.switchID, "", now).toRecord()
		rec.Instances.Data = buildInstancesListFromMetadata(toReport, checkTimeByInst, 0)
		if err := td.GormDB.Create(rec).Error; err != nil {
			t.Fatalf("round %d: failed to insert snapshot log: %v", i, err)
		}
	}

	if alarms != 2 {
		t.Fatalf("expected 2 alarms after both events were recorded, got %d", alarms)
	}
}

// TestMultiGroupSnapshotSilencesRestartedCache covers two snapshot records on one IP
// carrying different events while the memory cache is empty after a restart;
// each record forms its own event group.
func TestMultiGroupSnapshotSilencesRestartedCache(t *testing.T) {
	setupStorageTimeoutForTest(t)
	w, td := newSnapshotQueryWorkflow(t)
	now := time.Now()

	r0 := skippedSwitchFixture("groups-r0", string(testEventA), now.Add(-2*time.Minute)).toRecord()
	r0.Instances.Data = []*hamodel.SwitchingSnapshotInstance{
		{IP: testIP, Port: testPort, EventName: string(testEventA)},
		{IP: testIP, Port: testPort + 1},
		{IP: testIP, Port: testPort + 2},
	}
	if err := td.GormDB.Create(r0).Error; err != nil {
		t.Fatalf("failed to insert first snapshot log: %v", err)
	}
	r1 := skippedSwitchFixture("groups-r1", string(testEventB), now.Add(-time.Minute)).toRecord()
	r1.Instances.Data = []*hamodel.SwitchingSnapshotInstance{
		{IP: testIP, Port: testPort},
		{IP: testIP, Port: testPort + 1, EventName: string(testEventB)},
		{IP: testIP, Port: testPort + 2},
	}
	if err := td.GormDB.Create(r1).Error; err != nil {
		t.Fatalf("failed to insert second snapshot log: %v", err)
	}

	group := &FailureGroup{
		BkBizID:   testBkBizID,
		BkCloudID: testBkCloudID,
		DbType:    testMysqlDbType,
		Instances: []FailureInstanceInfo{newReportedTestInstance(testEventA, testPort)},
	}
	metas := []*dbm.DbInstMetadata{
		{BkBizID: testBkBizID, BkCloudID: testBkCloudID, IP: testIP, Port: testPort},
		{BkBizID: testBkBizID, BkCloudID: testBkCloudID, IP: testIP, Port: testPort + 1},
		{BkBizID: testBkBizID, BkCloudID: testBkCloudID, IP: testIP, Port: testPort + 2},
	}
	reported := w.readReportedInstancesFromSnapshotLogs(
		context.Background(), group, reportLogSkippedSwitch)
	if len(reported) != len(metas) {
		t.Fatalf("expected 3 instance keys, got %+v", reported)
	}
	for _, event := range []haprobe.DbEventName{testEventA, testEventB} {
		for _, port := range []int{testPort, testPort + 1, testPort + 2} {
			if _, ok := lookupReportedEvent(
				reported, reportedTestKey(port, testMysqlDbType), event); !ok {
				t.Fatalf("event group %q must cover port %d: %+v", event, port, reported)
			}
		}
	}

	reportEvents := buildReportEventsForMetas(testBkBizID, testMysqlDbType, group, metas)
	toReport := excludeAlreadyReportedForMetas(
		testBkBizID, testMysqlDbType, metas, reported, reportEvents)
	if len(toReport) != 0 {
		t.Fatalf("an already-recorded event must not be reported again: %v", toReport)
	}

	newEvent := haprobe.DbEventName("dbha_test_new_event")
	reportEvents[reportedTestKey(testPort+2, testMysqlDbType)] = newEvent
	toReport = excludeAlreadyReportedForMetas(
		testBkBizID, testMysqlDbType, metas, reported, reportEvents)
	if len(toReport) != 1 || toReport[0].Port != testPort+2 {
		t.Fatalf("a new event must still be reported: %v", toReport)
	}
}
