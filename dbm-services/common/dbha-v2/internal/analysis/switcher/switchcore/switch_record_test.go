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
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"
	"unicode/utf8"

	"dbm-services/common/dbha-v2/internal/analysis/dbm"
	"dbm-services/common/dbha-v2/internal/analysis/switcher/switchlogger"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"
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

func newRecordStubInstance(ip string, port int, status dbm.DbmMetadataStatus) *recordStubInstance {
	ins := &recordStubInstance{
		BaseSwitchInstance: BaseSwitchInstance{
			BkCloudID:   1,
			IP:          ip,
			Port:        port,
			Status:      status,
			MachineType: haprobe.DbmMetadataMachineTypeProxy,
		},
	}
	ins.SetSwitchLogger([]switchlogger.DbSwitchLogger{&noopDbSwitchLogger{}})
	return ins
}

func newRecordStubCluster(switchInsts InstMetadataMap) *BaseSwitchCluster {
	cluster := &BaseSwitchCluster{
		BkCloudID:       1,
		Cluster:         "test.cluster.db",
		ClusterID:       10,
		SwitchInstances: switchInsts,
	}
	cluster.SetSwitchLogger([]switchlogger.DbSwitchLogger{&noopDbSwitchLogger{}})
	return cluster
}

func assertTimeOrder(t *testing.T, what, startStr, finishStr string) {
	t.Helper()

	start, err := time.Parse(time.RFC3339Nano, startStr)
	if err != nil {
		t.Fatalf("invalid %s start time %q: %v", what, startStr, err)
	}
	finish, err := time.Parse(time.RFC3339Nano, finishStr)
	if err != nil {
		t.Fatalf("invalid %s finish time %q: %v", what, finishStr, err)
	}
	if finish.Before(start) {
		t.Fatalf("%s finish time %s is before start time %s", what, finishStr, startStr)
	}
}

// assertRecordSteps checks the record result, times, step order and every step's times.
func assertRecordSteps(t *testing.T, record *SwitchRecord, wantSuccess bool, terminateStep switchStepName,
	steps ...switchStepName) {
	t.Helper()

	if record.Success != wantSuccess {
		t.Fatalf("expected success %v, got %v", wantSuccess, record.Success)
	}
	assertTimeOrder(t, "switch", record.StartTime, record.FinishedTime)
	if record.TerminateStep != string(terminateStep) {
		t.Fatalf("expected terminate step %s, got %s", terminateStep, record.TerminateStep)
	}

	gotSteps := make([]string, 0, len(record.Steps))
	for _, step := range record.Steps {
		gotSteps = append(gotSteps, step.Name)
		assertTimeOrder(t, step.Name, step.StartTime, step.FinishedTime)
	}
	wantSteps := make([]string, 0, len(steps))
	for _, step := range steps {
		wantSteps = append(wantSteps, string(step))
	}
	if !slices.Equal(gotSteps, wantSteps) {
		t.Fatalf("expected steps %v, got %v", wantSteps, gotSteps)
	}
}

func TestBeginSwitchRecord_NilSkips(t *testing.T) {
	ins := newRecordStubInstance("127.0.0.1", 3306, dbm.Running)
	recorders := []*switchRecordRecorder{
		beginInstanceSwitchRecord(nil, ins),
		beginHostSwitchRecord(nil, map[MetadataKey]SwitchableInstance{GenerateMetadataKey(1, "127.0.0.1", 3306): ins}),
		beginClusterSwitchRecord(nil, newRecordStubCluster(nil)),
	}
	success := true
	for _, rec := range recorders {
		rec.enter(StepInstCheckStatus)
		rec.fillStepExtra(StepInstCheckStatus, []int{1})
		rec.finish(&success, nil)
	}
}

func TestSwitchRecordRecorder_FillStepExtra(t *testing.T) {
	record := &SwitchRecord{}
	rec := startSwitchRecord(record)
	rec.enter(StepHostCheckBeforeSwitch)
	rec.enter(StepHostDoSwitch)

	rec.fillStepExtra(StepHostCheckBeforeSwitch, []int{1})
	rec.fillStepExtra(StepHostDoSwitch, map[string]int{"a": 1})
	rec.fillStepExtra(StepHostDoSwitch, map[string]int{"b": 2})
	rec.fillStepExtra(StepHostCheckStatus, []int{3})
	rec.finish(nil, nil)

	if got := string(record.Steps[0].Extra); got != "[1]" {
		t.Fatalf("expected extra of a finished step to be filled, got %s", got)
	}
	if got := string(record.Steps[1].Extra); got != `{"b":2}` {
		t.Fatalf("expected the second fill to overwrite the extra, got %s", got)
	}
	if len(record.Steps) != 2 {
		t.Fatalf("expected filling a step not entered to add nothing, got %+v", record.Steps)
	}

	rec.fillStepExtra(StepHostDoSwitch, nil)
	if record.Steps[1].Extra != nil {
		t.Fatalf("expected a null value to clear the extra, got %s", record.Steps[1].Extra)
	}
}

func TestMarshalSwitchStepExtra_ErrorAndOversize(t *testing.T) {
	var got map[string]json.RawMessage
	if err := json.Unmarshal(marshalSwitchStepExtra(make(chan int)), &got); err != nil {
		t.Fatalf("expected a marshal error to be kept as json: %v", err)
	}
	if _, ok := got["error"]; !ok {
		t.Fatalf("expected the marshal error to be kept, got %v", got)
	}

	body := marshalSwitchStepExtra(strings.Repeat("x", switchStepExtraMaxSize))
	if want := fmt.Sprintf(`{"size":%d,"truncated":true}`, switchStepExtraMaxSize+2); string(body) != want {
		t.Fatalf("expected an oversized extra to be kept as its size %s, got %s", want, body)
	}
}

func TestIsRollbackStep(t *testing.T) {
	if !isRollbackStep(StepInstRollback) || !isRollbackStep(StepClusterRollback) {
		t.Fatal("expected rollback steps to be detected")
	}
	if isRollbackStep(StepInstDoSwitch) || isRollbackStep(switchStepNone) {
		t.Fatal("expected non-rollback steps not to be detected as rollback")
	}
}

func TestSwitchRecordRecorder_StepsInOrderAndTerminateStep(t *testing.T) {
	record := &SwitchRecord{}
	rec := startSwitchRecord(record)
	rec.enter(StepInstCheckStatus)
	rec.enter(StepInstSetStatus)
	rec.enter(StepInstRollback)
	success := false
	rec.finish(&success, nil)

	assertRecordSteps(t, record, false, StepInstSetStatus,
		StepInstCheckStatus, StepInstSetStatus, StepInstRollback)
	if record.Steps[0].FinishedTime != record.Steps[1].StartTime {
		t.Fatalf("expected a step to finish when the next one starts: %+v", record.Steps)
	}
}

func TestSwitchRecordRecorder_SuccessWithoutRollback(t *testing.T) {
	record := &SwitchRecord{}
	rec := startSwitchRecord(record)
	rec.enter(StepClusterDoSwitch)
	rec.enter(StepClusterDoFinal)
	success := true
	rec.finish(&success, nil)

	assertRecordSteps(t, record, true, StepClusterDoFinal, StepClusterDoSwitch, StepClusterDoFinal)
}

func TestSwitchRecordRecorder_ReadsFinalResult(t *testing.T) {
	record := &SwitchRecord{}
	finishWith := func(result bool) (switchSuccess bool) {
		rec := startSwitchRecord(record)
		defer rec.finish(&switchSuccess, nil)
		rec.enter(StepInstDoSwitch)
		return result
	}

	finishWith(true)
	assertRecordSteps(t, record, true, StepInstDoSwitch, StepInstDoSwitch)
}

func TestSwitchRecordRecorder_NoStepNilResult(t *testing.T) {
	record := &SwitchRecord{Success: true}
	startSwitchRecord(record).finish(nil, nil)

	assertRecordSteps(t, record, false, switchStepNone)
}

func TestBeginHostSwitchRecord_Identity(t *testing.T) {
	swInstMap := map[MetadataKey]SwitchableInstance{
		GenerateMetadataKey(1, "127.0.0.1", 3307): newRecordStubInstance("127.0.0.1", 3307, dbm.Running),
		GenerateMetadataKey(1, "127.0.0.1", 3306): newRecordStubInstance("127.0.0.1", 3306, dbm.Running),
	}
	record := &SwitchRecord{}
	beginHostSwitchRecord(record, swInstMap).finishHost(nil, nil)

	if record.BkCloudID != 1 || record.HostIP != "127.0.0.1" {
		t.Fatalf("unexpected host identity: %+v", record)
	}
	if !slices.Equal(record.HostPorts, []int{3306, 3307}) {
		t.Fatalf("expected sorted host ports, got %v", record.HostPorts)
	}
	if record.InstIP != "" || record.ClusterName != "" {
		t.Fatalf("unexpected identity of other levels: %+v", record)
	}
}

func TestBeginClusterSwitchRecord_Identity(t *testing.T) {
	cluster := newRecordStubCluster(InstMetadataMap{
		GenerateMetadataKey(1, "127.0.0.2", 3306): {IP: "127.0.0.2", Port: 3306},
		GenerateMetadataKey(1, "127.0.0.1", 3307): {IP: "127.0.0.1", Port: 3307},
		GenerateMetadataKey(1, "127.0.0.3", 3306): nil,
	})
	record := &SwitchRecord{}
	beginClusterSwitchRecord(record, cluster).finish(nil, nil)

	if record.BkCloudID != 1 || record.ClusterName != "test.cluster.db" {
		t.Fatalf("unexpected cluster identity: %+v", record)
	}
	if !slices.Equal(record.ClusterInsts, []string{"127.0.0.1:3307", "127.0.0.2:3306"}) {
		t.Fatalf("expected sorted cluster instances, got %v", record.ClusterInsts)
	}
}

func TestSwitchRecord_JSONShape(t *testing.T) {
	record := &SwitchRecord{}
	rec := beginInstanceSwitchRecord(record, newRecordStubInstance("127.0.0.1", 3306, dbm.Running))
	rec.enter(StepInstCheckStatus)
	rec.enter(StepInstSetStatus)
	success := false
	rec.finish(&success, nil)

	body, err := json.Marshal(record)
	if err != nil {
		t.Fatalf("failed to marshal record: %v", err)
	}
	var got map[string]json.RawMessage
	if err := json.Unmarshal(body, &got); err != nil {
		t.Fatalf("failed to unmarshal record: %v", err)
	}
	for _, key := range []string{"bk_cloud_id", "inst_ip", "inst_port", "instance_role", "success", "start_time",
		"finished_time", "terminate_step", "last_error", "steps"} {
		if _, ok := got[key]; !ok {
			t.Fatalf("missing key %s in %s", key, body)
		}
	}
	if string(got["success"]) != "false" {
		t.Fatalf("expected success false to be kept in %s", body)
	}
	for _, key := range []string{"host_ip", "host_ports", "cluster_name", "cluster_insts"} {
		if _, ok := got[key]; ok {
			t.Fatalf("unexpected key %s in %s", key, body)
		}
	}
}

func TestSwitchRecordRecorder_RecordClusterLock(t *testing.T) {
	record := &SwitchRecord{}
	rec := startSwitchRecord(record)
	rec.enter(StepInstLockCluster)
	recordUnlock := rec.recordClusterLock(StepInstLockCluster, GenerateClusterKey(1, 10),
		switchRecordNow(), nil)
	recordUnlock()

	var lock switchClusterLockDetail
	if err := json.Unmarshal(record.Steps[0].Extra, &lock); err != nil {
		t.Fatalf("failed to unmarshal lock extra: %v", err)
	}
	assertClusterLockDetail(t, &lock, GenerateClusterKey(1, 10))

	// a failed lock has no acquired or release time
	rec.enter(StepInstLockCluster)
	rec.recordClusterLock(StepInstLockCluster, GenerateClusterKey(1, 20),
		switchRecordNow(), errors.New("lock timeout"))
	var failedLock switchClusterLockDetail
	if err := json.Unmarshal(record.Steps[1].Extra, &failedLock); err != nil {
		t.Fatalf("failed to unmarshal lock extra: %v", err)
	}
	if failedLock.ClusterKey != string(GenerateClusterKey(1, 20)) || failedLock.LockWaitStartTime == "" ||
		failedLock.LockWaitEndTime == "" || failedLock.LockAcquiredTime != "" ||
		failedLock.LockReleasedTime != "" || failedLock.Err != "lock timeout" {
		t.Fatalf("expected a failed lock with the cluster key, wait times and err, got %+v", failedLock)
	}
	assertTimeOrder(t, "lock_wait", failedLock.LockWaitStartTime, failedLock.LockWaitEndTime)
}

func TestSwitchRecordRecorder_LastError(t *testing.T) {
	record := &SwitchRecord{}
	success := true
	startSwitchRecord(record).finish(&success, nil)
	if string(record.LastError) != `""` {
		t.Fatalf("expected an empty string last error on success, got %s", record.LastError)
	}

	success = false
	switchErr := errors.New("promote failed")
	startSwitchRecord(record).finish(&success, &switchErr)
	if string(record.LastError) != `"promote failed"` {
		t.Fatalf("expected the switch error as the last error, got %s", record.LastError)
	}

	startSwitchRecord(record).finishHost(nil, nil)
	if string(record.LastError) != `{}` {
		t.Fatalf("expected an empty object last error without errMap, got %s", record.LastError)
	}

	errMap := map[MetadataKey]error{
		GenerateMetadataKey(1, "127.0.0.1", 3306): errors.New("lock timeout"),
		GenerateMetadataKey(1, "127.0.0.1", 3307): nil,
	}
	startSwitchRecord(record).finishHost(&success, &errMap)
	if string(record.LastError) != `{"1:127.0.0.1:3306":"lock timeout"}` {
		t.Fatalf("expected the errors of errMap as the last error, got %s", record.LastError)
	}
}

func TestSummarizeSwitchRecordErr(t *testing.T) {
	if got := summarizeSwitchRecordErr(errors.New("short")); got != "short" {
		t.Fatalf("expected a short error to be kept, got %q", got)
	}

	got := summarizeSwitchRecordErr(errors.New(strings.Repeat("切换", switchRecordErrMaxLen)))
	if !strings.HasSuffix(got, "...") || len(got) > switchRecordErrMaxLen+len("...") || !utf8.ValidString(got) {
		t.Fatalf("expected a valid cut summary, got %d bytes: %q", len(got), got)
	}
}

func TestSwitchRecord_CloneIsIndependent(t *testing.T) {
	record := &SwitchRecord{
		HostPorts:    []int{3306},
		ClusterInsts: []string{"127.0.0.1:3306"},
		LastError:    json.RawMessage(`"a"`),
		Steps:        []SwitchStepRecord{{Name: string(StepHostDoSwitch), Extra: json.RawMessage("[1]")}},
	}
	cloned := record.Clone()
	record.HostPorts[0] = 0
	record.ClusterInsts[0] = ""
	record.LastError[1] = 'b'
	record.Steps[0].Name = ""
	record.Steps[0].Extra[1] = '2'

	if cloned.HostPorts[0] != 3306 || cloned.ClusterInsts[0] != "127.0.0.1:3306" || string(cloned.LastError) != `"a"` ||
		cloned.Steps[0].Name != string(StepHostDoSwitch) || string(cloned.Steps[0].Extra) != "[1]" {
		t.Fatalf("clone shares slices with the source: %+v", cloned)
	}
}

func TestSwitchSingleInstance_FillsRecordOnFailure(t *testing.T) {
	ins := newRecordStubInstance("127.0.0.1", 3306, dbm.Unavailable)

	record := &SwitchRecord{Success: true, TerminateStep: "stale", Steps: []SwitchStepRecord{{Name: "stale"}}}
	success, err := SwitchSingleInstance(context.Background(), ins, record)
	if success {
		t.Fatal("expected switch to fail for unavailable instance")
	}
	if err == nil {
		t.Fatal("expected an error for unavailable instance")
	}
	if record.BkCloudID != 1 || record.InstIP != "127.0.0.1" || record.InstPort != 3306 {
		t.Fatalf("unexpected instance identity: %+v", record)
	}
	// the stub has no role, so the machine type is recorded instead
	if record.InstanceRole != string(haprobe.DbmMetadataMachineTypeProxy) {
		t.Fatalf("expected the machine type as the instance role, got %+v", record)
	}
	if wantErr, _ := json.Marshal(err.Error()); string(record.LastError) != string(wantErr) {
		t.Fatalf("expected the final switch error %s as the last error, got %s", wantErr, record.LastError)
	}
	assertRecordSteps(t, record, false, StepInstCheckStatus, StepInstCheckStatus, StepInstRollback)
}

func TestSwitchSameHostInstances_FillsRecordOnFailure(t *testing.T) {
	ins := newRecordStubInstance("127.0.0.1", 3306, dbm.Unavailable)

	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	record := &SwitchRecord{}
	success, errMap := SwitchSameHostInstances(ctx, map[MetadataKey]SwitchableInstance{
		GenerateMetadataKey(1, "127.0.0.1", 3306): ins,
	}, record)
	if success {
		t.Fatal("expected host switch to fail with cancelled context")
	}
	if len(errMap) == 0 {
		t.Fatal("expected errors for instances on host")
	}
	if record.HostIP != "127.0.0.1" || !slices.Equal(record.HostPorts, []int{3306}) {
		t.Fatalf("unexpected host identity: %+v", record)
	}
	var lastErr map[string]string
	if err := json.Unmarshal(record.LastError, &lastErr); err != nil {
		t.Fatalf("expected an object last error, got %s: %v", record.LastError, err)
	}
	instKey := GenerateMetadataKey(1, "127.0.0.1", 3306)
	if len(lastErr) != 1 || lastErr[string(instKey)] != errMap[instKey].Error() {
		t.Fatalf("expected the errors of errMap as the last error, got %s", record.LastError)
	}
	assertRecordSteps(t, record, false, StepHostCheckStatus, StepHostCheckStatus)
}

func TestSwitchSameClusterInstances_FillsRecordOnFailure(t *testing.T) {
	cluster := newRecordStubCluster(InstMetadataMap{
		GenerateMetadataKey(1, "127.0.0.1", 3306): {IP: "127.0.0.1", Port: 3306},
	})

	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	record := &SwitchRecord{}
	success, err := SwitchSameClusterInstances(ctx, cluster, record)
	if success {
		t.Fatal("expected cluster switch to fail with cancelled context")
	}
	if err == nil {
		t.Fatal("expected an error for cancelled context")
	}
	if record.ClusterName != "test.cluster.db" || !slices.Equal(record.ClusterInsts, []string{"127.0.0.1:3306"}) {
		t.Fatalf("unexpected cluster identity: %+v", record)
	}
	if wantErr, _ := json.Marshal(err.Error()); string(record.LastError) != string(wantErr) {
		t.Fatalf("expected the final switch error %s as the last error, got %s", wantErr, record.LastError)
	}
	assertRecordSteps(t, record, false, StepClusterCheckStatus, StepClusterCheckStatus, StepClusterRollback)
}

func TestSwitchFunctions_NilRecordDoesNotPanic(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	if success, _ := SwitchSameClusterInstances(ctx, newRecordStubCluster(nil), nil); success {
		t.Fatal("expected cluster switch to fail with cancelled context")
	}
}
