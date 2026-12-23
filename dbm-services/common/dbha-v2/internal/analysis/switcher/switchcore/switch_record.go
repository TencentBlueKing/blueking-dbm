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
	"strings"
	"time"
)

// switchRecordKey is the key type of a switch record entry.
type switchRecordKey string

// switchStepName is the name type of a switch step.
type switchStepName string

const (
	// switchRecordKeyEmpty is the empty switch record key.
	switchRecordKeyEmpty switchRecordKey = ""
	// switchStepNone is the empty switch step name.
	switchStepNone switchStepName = ""
	// switchRecordKeySeparator joins the parts of a switch record key.
	switchRecordKeySeparator switchRecordKey = "_"
	// switchStepSeparator joins the parts of a switch step name.
	switchStepSeparator switchStepName = "_"
)

// joinSwitchRecordKey joins the non-empty parts into a switch record key.
func joinSwitchRecordKey(parts ...switchRecordKey) switchRecordKey {
	nonEmpty := make([]string, 0, len(parts))
	for _, part := range parts {
		if part == switchRecordKeyEmpty {
			continue
		}
		nonEmpty = append(nonEmpty, string(part))
	}
	return switchRecordKey(strings.Join(nonEmpty, string(switchRecordKeySeparator)))
}

// joinSwitchStepName joins the non-empty parts into a switch step name.
func joinSwitchStepName(parts ...switchStepName) switchStepName {
	nonEmpty := make([]string, 0, len(parts))
	for _, part := range parts {
		if part == switchStepNone {
			continue
		}
		nonEmpty = append(nonEmpty, string(part))
	}
	return switchStepName(strings.Join(nonEmpty, string(switchStepSeparator)))
}

// newStepRecordKey builds the record key of a step field, such as inst_check_status_start_time.
func newStepRecordKey(step switchStepName, field switchRecordKey) switchRecordKey {
	if step == switchStepNone || field == switchRecordKeyEmpty {
		return switchRecordKeyEmpty
	}
	return joinSwitchRecordKey(switchRecordKey(step), field)
}

// isRollbackStep reports whether the step is a rollback step.
func isRollbackStep(step switchStepName) bool {
	return strings.HasSuffix(string(step), string(switchRecordRollbackStepSuffix))
}

const (
	// SwitchRecordKeyStartTime is the record key of the switch start time.
	SwitchRecordKeyStartTime switchRecordKey = "start_time"
	// SwitchRecordKeyFinishedTime is the record key of the switch finish time.
	SwitchRecordKeyFinishedTime switchRecordKey = "finished_time"
	// SwitchRecordKeyTerminateStep is the record key of the switch terminate step.
	SwitchRecordKeyTerminateStep switchRecordKey = "terminate_step"

	// SwitchRecordStepStartTimeField is the record field of a step start time.
	SwitchRecordStepStartTimeField switchRecordKey = "start_time"
	// SwitchRecordStepFinishedTimeField is the record field of a step finish time.
	SwitchRecordStepFinishedTimeField switchRecordKey = "finished_time"
	// switchRecordRollbackStepSuffix identifies rollback steps that must not become the terminate step.
	switchRecordRollbackStepSuffix switchStepName = "_rollback"

	// StepInstCheckStatus is the step name of checking instance status.
	StepInstCheckStatus switchStepName = "inst_check_status"
	// StepInstSetStatus is the step name of setting instance unavailable.
	StepInstSetStatus switchStepName = "inst_set_status"
	// StepInstLockCluster is the step name of locking the instance cluster.
	StepInstLockCluster switchStepName = "inst_lock_cluster"
	// StepInstCheckBeforeSwitch is the step name of checking before instance switch.
	StepInstCheckBeforeSwitch switchStepName = "inst_check_before_switch"
	// StepInstDoSwitch is the step name of doing instance switch.
	StepInstDoSwitch switchStepName = "inst_do_switch"
	// StepInstUpdateMetaInfo is the step name of updating instance meta info.
	StepInstUpdateMetaInfo switchStepName = "inst_update_meta_info"
	// StepInstDoFinal is the step name of doing instance final operations.
	StepInstDoFinal switchStepName = "inst_do_final"
	// StepInstRollback is the step name of rolling back instance switch.
	StepInstRollback switchStepName = "inst_rollback"

	// StepHostCheckStatus is the step name of checking host instance status.
	StepHostCheckStatus switchStepName = "host_check_status"
	// StepHostSetUnavailable is the step name of setting the host unavailable.
	StepHostSetUnavailable switchStepName = "host_set_machine_unavailable"
	// StepHostCheckBeforeSwitch is the step name of checking before host switch.
	StepHostCheckBeforeSwitch switchStepName = "host_check_before_switch"
	// StepHostDoSwitch is the step name of doing host switch.
	StepHostDoSwitch switchStepName = "host_do_switch"

	// StepClusterCheckStatus is the step name of checking cluster status.
	StepClusterCheckStatus switchStepName = "cluster_check_status"
	// StepClusterSetStatus is the step name of setting cluster instances unavailable.
	StepClusterSetStatus switchStepName = "cluster_set_status"
	// StepClusterLockCluster is the step name of locking the cluster.
	StepClusterLockCluster switchStepName = "cluster_lock_cluster"
	// StepClusterCheckBeforeSwitch is the step name of checking before cluster switch.
	StepClusterCheckBeforeSwitch switchStepName = "cluster_check_before_switch"
	// StepClusterDoSwitch is the step name of doing cluster switch.
	StepClusterDoSwitch switchStepName = "cluster_do_switch"
	// StepClusterUpdateMetaInfo is the step name of updating cluster meta info.
	StepClusterUpdateMetaInfo switchStepName = "cluster_update_meta_info"
	// StepClusterDoFinal is the step name of doing cluster final operations.
	StepClusterDoFinal switchStepName = "cluster_do_final"
	// StepClusterRollback is the step name of rolling back cluster switch.
	StepClusterRollback switchStepName = "cluster_rollback"
)

// switchRecordRecorder records the start and finish time of each switch step.
type switchRecordRecorder struct {
	records      map[string]string
	current      switchStepName
	lastMainStep switchStepName
}

// setRecord writes a record entry; it is a no-op for an empty key or nil records.
func (r *switchRecordRecorder) setRecord(key switchRecordKey, value string) {
	if r == nil || r.records == nil || key == switchRecordKeyEmpty {
		return
	}
	r.records[string(key)] = value
}

// beginSwitchRecord clears records, records the switch start time, and returns a step recorder.
// The returned recorder's finish method records the last step finish time, the terminate step,
// and the switch finish time; it must be deferred right after the start time is written so that
// early returns are recorded too. All methods are no-ops when records is nil.
func beginSwitchRecord(records map[string]string) *switchRecordRecorder {
	rec := &switchRecordRecorder{records: records}
	if records == nil {
		return rec
	}

	for key := range records {
		delete(records, key)
	}
	records[string(SwitchRecordKeyStartTime)] = time.Now().Format(time.RFC3339Nano)
	return rec
}

// enter finishes the current step and starts the given step.
func (r *switchRecordRecorder) enter(step switchStepName) {
	if r == nil || r.records == nil {
		return
	}

	now := time.Now().Format(time.RFC3339Nano)
	if r.current != switchStepNone {
		r.setRecord(newStepRecordKey(r.current, SwitchRecordStepFinishedTimeField), now)
	}

	r.current = step
	if !isRollbackStep(step) {
		r.lastMainStep = step
	}
	r.setRecord(newStepRecordKey(step, SwitchRecordStepStartTimeField), now)
}

// finish finishes the current step and records the terminate step and the switch finish time.
func (r *switchRecordRecorder) finish() {
	if r == nil || r.records == nil {
		return
	}

	now := time.Now().Format(time.RFC3339Nano)
	if r.current != switchStepNone {
		r.setRecord(newStepRecordKey(r.current, SwitchRecordStepFinishedTimeField), now)
	}
	if r.lastMainStep != switchStepNone {
		r.setRecord(SwitchRecordKeyTerminateStep, string(r.lastMainStep))
	}
	r.setRecord(SwitchRecordKeyFinishedTime, now)
}
