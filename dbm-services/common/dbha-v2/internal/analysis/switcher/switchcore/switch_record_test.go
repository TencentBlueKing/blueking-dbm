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

package switchcore

import (
	"context"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/dbm"
	"dbm-services/common/dbha-v2/internal/analysis/switcher/switchlogger"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
)

type noopDbSwitchLogger struct{}

func (n *noopDbSwitchLogger) Open() error                          { return nil }
func (n *noopDbSwitchLogger) Close()                               {}
func (n *noopDbSwitchLogger) Append(*hamodel.DbSwitchingLog) error { return nil }

var _ switchlogger.DbSwitchLogger = (*noopDbSwitchLogger)(nil)

type recordStubInstance struct {
	BaseSwitchInstance
}

func (s *recordStubInstance) DoSwitch() error { return nil }

func assertRecordTimes(t *testing.T, records map[string]string) {
	t.Helper()

	startStr, ok := records[string(SwitchRecordKeyStartTime)]
	if !ok || startStr == "" {
		t.Fatalf("missing %s in records: %v", SwitchRecordKeyStartTime, records)
	}
	finishStr, ok := records[string(SwitchRecordKeyFinishedTime)]
	if !ok || finishStr == "" {
		t.Fatalf("missing %s in records: %v", SwitchRecordKeyFinishedTime, records)
	}

	start, err := time.Parse(time.RFC3339Nano, startStr)
	if err != nil {
		t.Fatalf("invalid start time %q: %v", startStr, err)
	}
	finish, err := time.Parse(time.RFC3339Nano, finishStr)
	if err != nil {
		t.Fatalf("invalid finish time %q: %v", finishStr, err)
	}
	if finish.Before(start) {
		t.Fatalf("finish time %s is before start time %s", finishStr, startStr)
	}
}

func TestBeginSwitchRecord_NilSkips(t *testing.T) {
	rec := beginSwitchRecord(nil)
	rec.enter(StepInstCheckStatus)
	rec.finish()
}

func TestSwitchRecordTypes_JoinAndEmpty(t *testing.T) {
	if got := joinSwitchRecordKey(SwitchRecordKeyStartTime); got != SwitchRecordKeyStartTime {
		t.Fatalf("expected %s, got %s", SwitchRecordKeyStartTime, got)
	}
	if got := newStepRecordKey(StepInstCheckStatus, SwitchRecordStepStartTimeField); got != "inst_check_status_start_time" {
		t.Fatalf("unexpected step record key: %s", got)
	}
	if got := newStepRecordKey(switchStepNone, SwitchRecordStepStartTimeField); got != switchRecordKeyEmpty {
		t.Fatalf("expected empty key for empty step, got %s", got)
	}
	if got := newStepRecordKey(StepInstCheckStatus, switchRecordKeyEmpty); got != switchRecordKeyEmpty {
		t.Fatalf("expected empty key for empty field, got %s", got)
	}
	if got := joinSwitchStepName(switchStepNone, switchStepNone); got != switchStepNone {
		t.Fatalf("expected empty step name, got %s", got)
	}
	if !isRollbackStep(StepInstRollback) {
		t.Fatal("expected rollback step to be detected")
	}
	if isRollbackStep(StepInstDoSwitch) {
		t.Fatal("expected non-rollback step not to be detected as rollback")
	}
}

func TestBeginSwitchRecord_ClearsStaleKeys(t *testing.T) {
	records := map[string]string{"stale": "value", string(SwitchRecordKeyStartTime): "old"}
	rec := beginSwitchRecord(records)
	rec.finish()

	if _, ok := records["stale"]; ok {
		t.Fatalf("stale key was not cleared: %v", records)
	}
	if len(records) != 2 {
		t.Fatalf("expected start and finish time only, got: %v", records)
	}
	assertRecordTimes(t, records)
}

func TestSwitchRecordRecorder_RecordsStepsAndTerminateStep(t *testing.T) {
	records := make(map[string]string)
	rec := beginSwitchRecord(records)
	rec.enter(StepInstCheckStatus)
	rec.enter(StepInstSetStatus)
	rec.enter(StepInstRollback)
	rec.finish()

	for _, step := range []switchStepName{StepInstCheckStatus, StepInstSetStatus, StepInstRollback} {
		assertStepTimes(t, records, step)
	}
	if got := records[string(SwitchRecordKeyTerminateStep)]; got != string(StepInstSetStatus) {
		t.Fatalf("expected terminate step %s, got %s", StepInstSetStatus, got)
	}
	assertRecordTimes(t, records)
}

func TestSwitchRecordRecorder_SuccessWithoutRollback(t *testing.T) {
	records := make(map[string]string)
	rec := beginSwitchRecord(records)
	rec.enter(StepClusterDoSwitch)
	rec.enter(StepClusterDoFinal)
	rec.finish()

	assertStepTimes(t, records, StepClusterDoSwitch)
	assertStepTimes(t, records, StepClusterDoFinal)
	if got := records[string(SwitchRecordKeyTerminateStep)]; got != string(StepClusterDoFinal) {
		t.Fatalf("expected terminate step %s, got %s", StepClusterDoFinal, got)
	}
}

func assertStepTimes(t *testing.T, records map[string]string, step switchStepName) {
	t.Helper()

	startStr := records[string(newStepRecordKey(step, SwitchRecordStepStartTimeField))]
	finishStr := records[string(newStepRecordKey(step, SwitchRecordStepFinishedTimeField))]
	if startStr == "" || finishStr == "" {
		t.Fatalf("missing start/finish time for step %s: %v", step, records)
	}
	start, err := time.Parse(time.RFC3339Nano, startStr)
	if err != nil {
		t.Fatalf("invalid start time for step %s: %v", step, err)
	}
	finish, err := time.Parse(time.RFC3339Nano, finishStr)
	if err != nil {
		t.Fatalf("invalid finish time for step %s: %v", step, err)
	}
	if finish.Before(start) {
		t.Fatalf("step %s finish time is before start time", step)
	}
}

func TestSwitchSingleInstance_FillsRecordOnFailure(t *testing.T) {
	ins := &recordStubInstance{
		BaseSwitchInstance: BaseSwitchInstance{
			BkCloudID: 1,
			IP:        "127.0.0.1",
			Port:      3306,
			Status:    dbm.Unavailable,
		},
	}
	ins.SetSwitchLogger([]switchlogger.DbSwitchLogger{&noopDbSwitchLogger{}})

	records := map[string]string{"stale": "value"}
	success, err := SwitchSingleInstance(context.Background(), ins, records)
	if success {
		t.Fatal("expected switch to fail for unavailable instance")
	}
	if err == nil {
		t.Fatal("expected an error for unavailable instance")
	}
	if _, ok := records["stale"]; ok {
		t.Fatalf("stale key was not cleared: %v", records)
	}
	assertRecordTimes(t, records)
	assertStepTimes(t, records, StepInstCheckStatus)
	assertStepTimes(t, records, StepInstRollback)
	if got := records[string(SwitchRecordKeyTerminateStep)]; got != string(StepInstCheckStatus) {
		t.Fatalf("expected terminate step %s, got %s", StepInstCheckStatus, got)
	}
}

func TestSwitchSameHostInstances_FillsRecordOnFailure(t *testing.T) {
	ins := &recordStubInstance{
		BaseSwitchInstance: BaseSwitchInstance{
			BkCloudID: 1,
			IP:        "127.0.0.1",
			Port:      3306,
			Status:    dbm.Unavailable,
		},
	}
	ins.SetSwitchLogger([]switchlogger.DbSwitchLogger{&noopDbSwitchLogger{}})

	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	records := make(map[string]string)
	success, errMap := SwitchSameHostInstances(ctx, map[MetadataKey]SwitchableInstance{
		GenerateMetadataKey(1, "127.0.0.1", 3306): ins,
	}, records)
	if success {
		t.Fatal("expected host switch to fail with cancelled context")
	}
	if len(errMap) == 0 {
		t.Fatal("expected errors for instances on host")
	}
	assertRecordTimes(t, records)
	assertStepTimes(t, records, StepHostCheckStatus)
	if got := records[string(SwitchRecordKeyTerminateStep)]; got != string(StepHostCheckStatus) {
		t.Fatalf("expected terminate step %s, got %s", StepHostCheckStatus, got)
	}
}

func TestSwitchSameClusterInstances_FillsRecordOnFailure(t *testing.T) {
	cluster := &BaseSwitchCluster{
		BkCloudID: 1,
		ClusterID: 10,
	}
	cluster.SetSwitchLogger([]switchlogger.DbSwitchLogger{&noopDbSwitchLogger{}})

	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	records := map[string]string{"stale": "value"}
	success, err := SwitchSameClusterInstances(ctx, cluster, records)
	if success {
		t.Fatal("expected cluster switch to fail with cancelled context")
	}
	if err == nil {
		t.Fatal("expected an error for cancelled context")
	}
	if _, ok := records["stale"]; ok {
		t.Fatalf("stale key was not cleared: %v", records)
	}
	assertRecordTimes(t, records)
	assertStepTimes(t, records, StepClusterCheckStatus)
	assertStepTimes(t, records, StepClusterRollback)
	if got := records[string(SwitchRecordKeyTerminateStep)]; got != string(StepClusterCheckStatus) {
		t.Fatalf("expected terminate step %s, got %s", StepClusterCheckStatus, got)
	}
}

func TestSwitchFunctions_NilRecordsDoesNotPanic(t *testing.T) {
	cluster := &BaseSwitchCluster{
		BkCloudID: 1,
		ClusterID: 10,
	}
	cluster.SetSwitchLogger([]switchlogger.DbSwitchLogger{&noopDbSwitchLogger{}})

	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	if success, _ := SwitchSameClusterInstances(ctx, cluster, nil); success {
		t.Fatal("expected cluster switch to fail with cancelled context")
	}
}
