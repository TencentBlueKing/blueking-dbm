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
	"slices"
	"testing"

	"dbm-services/common/dbha-v2/internal/analysis/dbm"
	"dbm-services/common/dbha-v2/internal/analysis/switcher/switchlogger"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"
)

// traceStubInstance is a SwitchableInstance with a configurable check result and switch error.
type traceStubInstance struct {
	BaseSwitchInstance
	checkCode SwitchCheckCode
	switchErr error
}

func (s *traceStubInstance) CheckBeforeSwitch() (SwitchCheckCode, error) {
	return s.checkCode, nil
}

func (s *traceStubInstance) DoSwitch() error {
	return s.switchErr
}

// GetInstanceRole returns the role like a storage subclass, falling back to the base implementation
// when the role is unset, like a proxy.
func (s *traceStubInstance) GetInstanceRole() haprobe.DbmMetadataInstanceRole {
	if s.InstanceRole == "" {
		return s.BaseSwitchInstance.GetInstanceRole()
	}
	return s.InstanceRole
}

func newTraceStubInstance(clusterID, port int) *traceStubInstance {
	ins := &traceStubInstance{
		BaseSwitchInstance: BaseSwitchInstance{
			BkCloudID:    1,
			IP:           "127.0.0.1",
			Port:         port,
			Status:       dbm.Running,
			ClusterID:    clusterID,
			MachineType:  haprobe.DbmMetadataMachineTypeBackend,
			InstanceRole: haprobe.MySQLStorageMaster,
		},
	}
	ins.SetSwitchLogger([]switchlogger.DbSwitchLogger{&noopDbSwitchLogger{}})
	return ins
}

func traceStubInstMap(insts ...*traceStubInstance) map[MetadataKey]SwitchableInstance {
	swInstMap := make(map[MetadataKey]SwitchableInstance, len(insts))
	for _, ins := range insts {
		swInstMap[GenerateMetadataKey(ins.BkCloudID, ins.IP, ins.Port)] = ins
	}
	return swInstMap
}

// assertClusterLockDetail checks the cluster key and ordered times of a cluster lock detail.
func assertClusterLockDetail(t *testing.T, lock *switchClusterLockDetail, wantKey ClusterKey) {
	t.Helper()

	if lock == nil {
		t.Fatalf("expected the cluster lock %s to be recorded", wantKey)
	}
	if lock.ClusterKey != string(wantKey) {
		t.Fatalf("expected cluster key %s, got %s", wantKey, lock.ClusterKey)
	}
	assertTimeOrder(t, "lock_wait_start_time", lock.LockWaitStartTime, lock.LockAcquiredTime)
	assertTimeOrder(t, "lock_acquired_time", lock.LockAcquiredTime, lock.LockReleasedTime)
}

// assertGroupLock checks that the group lock is recorded with the cluster key and ordered times.
func assertGroupLock(t *testing.T, detail hostSwitchGroupDetail, wantKey ClusterKey) {
	t.Helper()

	assertClusterLockDetail(t, detail.GroupLockCluster, wantKey)
}

// assertGroupData checks the instance ports in order, and for each instance its role, its steps in
// order with their times, and that the last step is the terminate step.
func assertGroupData(t *testing.T, detail hostSwitchGroupDetail, wantSteps map[int][]string) {
	t.Helper()

	wantPorts := make([]int, 0, len(wantSteps))
	for port := range wantSteps {
		wantPorts = append(wantPorts, port)
	}
	slices.Sort(wantPorts)

	gotPorts := make([]int, 0, len(detail.GroupData))
	for _, inst := range detail.GroupData {
		gotPorts = append(gotPorts, inst.Port)

		gotNames := make([]string, 0, len(inst.InstSteps))
		for _, step := range inst.InstSteps {
			gotNames = append(gotNames, step.Name)
			assertTimeOrder(t, step.Name, step.StartTime, step.FinishedTime)
		}
		want := wantSteps[inst.Port]
		if inst.InstanceRole != string(haprobe.MySQLStorageMaster) || !slices.Equal(gotNames, want) ||
			len(want) == 0 || inst.InstTerminateStep != want[len(want)-1] {
			t.Fatalf("group %s: expected steps %v, got instance detail %+v", detail.GroupKey, want, inst)
		}
	}
	if !slices.Equal(gotPorts, wantPorts) {
		t.Fatalf("group %s: expected instance ports %v, got %v", detail.GroupKey, wantPorts, gotPorts)
	}
}

// newTestGroupTrace creates the trace of a single group with the given key and ports,
// or nil when trace is nil.
func newTestGroupTrace(trace *hostSwitchTrace, key string, ports ...int) *hostSwitchGroupTrace {
	if trace == nil {
		return nil
	}
	groupTrace := &hostSwitchGroupTrace{key: key, ports: ports}
	trace.groups = append(trace.groups, groupTrace)
	return groupTrace
}

func TestHostSwitchTrace_NilRecordsNothing(t *testing.T) {
	trace := newHostSwitchTrace(false)
	groupTrace := newTestGroupTrace(trace, "1:10", 3306)
	if groupTrace != nil {
		t.Fatal("expected a nil group trace from a nil trace")
	}
	if !groupTrace.now().IsZero() {
		t.Fatal("expected the zero time from a nil group trace")
	}
	groupTrace.recordLock("1:10", groupTrace.now(), nil)
	groupTrace.add(newTraceStubInstance(10, 3306), hostTraceStepCheckBeforeSwitch, groupTrace.now())
	if details := trace.details(); details != nil {
		t.Fatalf("expected no details from a nil trace, got %+v", details)
	}
	if details := newHostSwitchTrace(true).details(); details != nil {
		t.Fatalf("expected no details from a trace without groups, got %+v", details)
	}
}

func TestHostSwitchGroupTrace_LockFailedEmptyGroupData(t *testing.T) {
	trace := newHostSwitchTrace(true)
	groupTrace := newTestGroupTrace(trace, "1:10", 3307, 3306)
	groupTrace.recordLock("1:10", groupTrace.now(), errors.New("lock timeout"))

	details := trace.details()
	if len(details) != 1 || !slices.Equal(details[0].GroupPorts, []int{3306, 3307}) {
		t.Fatalf("expected one group with both ports, got %+v", details)
	}
	if lock := details[0].GroupLockCluster; lock == nil || lock.ClusterKey != "1:10" ||
		lock.LockWaitStartTime == "" || lock.LockWaitEndTime == "" || lock.LockAcquiredTime != "" ||
		lock.LockReleasedTime != "" || lock.Err != "lock timeout" {
		t.Fatalf("expected a failed lock with the cluster key, wait times and err, got %+v", lock)
	}
	assertTimeOrder(t, "lock_wait", details[0].GroupLockCluster.LockWaitStartTime,
		details[0].GroupLockCluster.LockWaitEndTime)
	if details[0].GroupData == nil || len(details[0].GroupData) != 0 {
		t.Fatalf("expected an empty group data, got %+v", details[0].GroupData)
	}
}

func TestHostSwitchGroupTrace_RoleFallsBackToMachineType(t *testing.T) {
	trace := newHostSwitchTrace(true)
	groupTrace := newTestGroupTrace(trace, "1:10", 3306)
	proxy := newTraceStubInstance(10, 3306)
	proxy.InstanceRole = ""
	proxy.MachineType = haprobe.DbmMetadataMachineTypeProxy
	groupTrace.add(proxy, hostTraceStepDoSwitch, groupTrace.now())

	if role := trace.details()[0].GroupData[0].InstanceRole; role != string(haprobe.DbmMetadataMachineTypeProxy) {
		t.Fatalf("expected the machine type %s as the role, got %s", haprobe.DbmMetadataMachineTypeProxy, role)
	}
}

func TestHostSwitchGroupTrace_InstStepsInOrder(t *testing.T) {
	trace := newHostSwitchTrace(true)
	groupTrace := newTestGroupTrace(trace, "1:10", 3306)
	ins := newTraceStubInstance(10, 3306)
	groupTrace.add(ins, hostTraceStepDoSwitch, groupTrace.now())
	groupTrace.add(ins, hostTraceStepUpdateMetaInfo, groupTrace.now())

	assertGroupData(t, trace.details()[0], map[int][]string{
		3306: {hostTraceStepDoSwitch, hostTraceStepUpdateMetaInfo},
	})
}

func TestCheckOnSameHost_RecordsClusterGroups(t *testing.T) {
	required := newTraceStubInstance(10, 3306)
	notNeeded := newTraceStubInstance(10, 3307)
	notNeeded.checkCode = SwitchNotNeeded
	unpass := newTraceStubInstance(20, 3308)
	unpass.checkCode = SwitchCheckUnpass

	trace := newHostSwitchTrace(true)
	notRequired, failed := checkOnSameHost(context.Background(),
		traceStubInstMap(required, notNeeded, unpass), trace)
	if len(notRequired) != 1 || len(failed) != 1 {
		t.Fatalf("unexpected check result, notRequired: %v, failed: %v", notRequired, failed)
	}

	details := trace.details()
	if len(details) != 2 {
		t.Fatalf("expected 2 cluster groups, got %+v", details)
	}
	if details[0].GroupKey != string(GenerateClusterKey(1, 10)) ||
		details[1].GroupKey != string(GenerateClusterKey(1, 20)) {
		t.Fatalf("expected groups sorted by cluster key, got %s, %s", details[0].GroupKey, details[1].GroupKey)
	}
	if !slices.Equal(details[0].GroupPorts, []int{3306, 3307}) || !slices.Equal(details[1].GroupPorts, []int{3308}) {
		t.Fatalf("unexpected group ports: %v, %v", details[0].GroupPorts, details[1].GroupPorts)
	}

	assertGroupLock(t, details[0], GenerateClusterKey(1, 10))
	assertGroupLock(t, details[1], GenerateClusterKey(1, 20))
	checkSteps := []string{hostTraceStepCheckBeforeSwitch}
	assertGroupData(t, details[0], map[int][]string{3306: checkSteps, 3307: checkSteps})
	assertGroupData(t, details[1], map[int][]string{3308: checkSteps})
}

func TestProcessOnSameHost_RecordsSwitchGroups(t *testing.T) {
	ok := newTraceStubInstance(10, 3306)
	bad := newTraceStubInstance(10, 3307)
	bad.switchErr = errors.New("promote failed")

	swInstMap := traceStubInstMap(ok, bad)
	trace := newHostSwitchTrace(true)
	errMap := processOnSameHost(context.Background(), swInstMap, trace)
	if len(errMap) != 1 {
		t.Fatalf("expected 1 failed instance, got %v", errMap)
	}

	details := trace.details()
	if len(details) != 2 {
		t.Fatalf("expected one switch group per instance, got %+v", details)
	}
	for _, detail := range details {
		if len(detail.GroupPorts) != 1 {
			t.Fatalf("expected one port per switch group, got %+v", detail)
		}
		instKey := GenerateMetadataKey(1, "127.0.0.1", detail.GroupPorts[0])
		if wantKey := hostSwitchGroupKey(instKey, swInstMap[instKey]); detail.GroupKey != wantKey {
			t.Fatalf("expected group key %s, got %s", wantKey, detail.GroupKey)
		}
		assertGroupLock(t, detail, GenerateClusterKey(1, 10))
	}

	// the failed instance stops at do_switch, the other one runs all switch steps
	assertGroupData(t, details[0], map[int][]string{
		3306: {hostTraceStepDoSwitch, hostTraceStepUpdateMetaInfo, hostTraceStepDoFinal},
	})
	assertGroupData(t, details[1], map[int][]string{3307: {hostTraceStepDoSwitch}})
}

func TestHostSwitchGroupDetail_JSONShape(t *testing.T) {
	trace := newHostSwitchTrace(true)
	groupTrace := newTestGroupTrace(trace, "1:10", 3306)
	groupTrace.recordLock("1:10", groupTrace.now(), nil)
	groupTrace.recordUnlock()
	groupTrace.add(newTraceStubInstance(10, 3306), hostTraceStepCheckBeforeSwitch, groupTrace.now())

	body, err := json.Marshal(trace.details())
	if err != nil {
		t.Fatalf("failed to marshal details: %v", err)
	}
	var got []map[string]json.RawMessage
	if err := json.Unmarshal(body, &got); err != nil {
		t.Fatalf("failed to unmarshal details: %v", err)
	}
	for _, key := range []string{"group_key", "group_ports", "group_lock_cluster", "group_data"} {
		if _, ok := got[0][key]; !ok {
			t.Fatalf("missing key %s in %s", key, body)
		}
	}

	var lock map[string]json.RawMessage
	if err := json.Unmarshal(got[0]["group_lock_cluster"], &lock); err != nil {
		t.Fatalf("failed to unmarshal group lock cluster: %v", err)
	}
	for _, key := range []string{"cluster_key", "lock_wait_start_time", "lock_acquired_time",
		"lock_released_time"} {
		if _, ok := lock[key]; !ok {
			t.Fatalf("missing key %s in %s", key, got[0]["group_lock_cluster"])
		}
	}

	var groupData []map[string]json.RawMessage
	if err := json.Unmarshal(got[0]["group_data"], &groupData); err != nil {
		t.Fatalf("failed to unmarshal group data: %v", err)
	}
	for _, key := range []string{"port", "instance_role", "inst_terminate_step", "inst_steps"} {
		if _, ok := groupData[0][key]; !ok {
			t.Fatalf("missing key %s in %s", key, body)
		}
	}
}
