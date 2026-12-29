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
	"bytes"
	"encoding/json"
	"net"
	"slices"
	"strconv"
	"strings"
	"time"
)

// switchStepExtraMaxSize bounds the marshaled size of the extra info of one switch step.
const switchStepExtraMaxSize = 16 << 10

// switchRecordErrMaxLen bounds the length of one error message in the last error of a switch record.
const switchRecordErrMaxLen = 512

// switchStepName is the name type of a switch step.
type switchStepName string

const (
	// switchStepNone is the empty switch step name.
	switchStepNone switchStepName = ""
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

// SwitchStepRecord records the start and finish time of one switch step.
// Extra holds the extra info filled by the switch flow of the step, and its shape is up to that flow.
type SwitchStepRecord struct {
	Name         string          `json:"name"`
	StartTime    string          `json:"start_time"`
	FinishedTime string          `json:"finished_time,omitempty"`
	Extra        json.RawMessage `json:"extra,omitempty"`
}

// SwitchRecord records one switch call: a single instance, the instances on one host,
// or the instances of one cluster. Only the identity fields of that switch level are set,
// and Steps are kept in execution order.
// LastError is always set once the switch finishes: the final switch error as a string for an
// instance or cluster switch ("" on success), or an object of instance key to its switch error
// for a host switch ({} on success).
type SwitchRecord struct {
	BkCloudID int `json:"bk_cloud_id"`

	InstIP       string `json:"inst_ip,omitempty"`
	InstPort     int    `json:"inst_port,omitempty"`
	InstanceRole string `json:"instance_role,omitempty"`

	HostIP    string `json:"host_ip,omitempty"`
	HostPorts []int  `json:"host_ports,omitempty"`

	ClusterName  string   `json:"cluster_name,omitempty"`
	ClusterInsts []string `json:"cluster_insts,omitempty"`

	Success       bool               `json:"success"`
	StartTime     string             `json:"start_time"`
	FinishedTime  string             `json:"finished_time"`
	TerminateStep string             `json:"terminate_step,omitempty"`
	LastError     json.RawMessage    `json:"last_error"`
	Steps         []SwitchStepRecord `json:"steps,omitempty"`
}

// Clone returns a copy of the record that shares no slice with it.
func (r *SwitchRecord) Clone() SwitchRecord {
	if r == nil {
		return SwitchRecord{}
	}

	cloned := *r
	cloned.HostPorts = slices.Clone(r.HostPorts)
	cloned.ClusterInsts = slices.Clone(r.ClusterInsts)
	cloned.LastError = bytes.Clone(r.LastError)
	cloned.Steps = slices.Clone(r.Steps)
	for i := range cloned.Steps {
		cloned.Steps[i].Extra = bytes.Clone(r.Steps[i].Extra)
	}
	return cloned
}

// formatSwitchInstAddr formats an instance address as ip:port.
func formatSwitchInstAddr(ip string, port int) string {
	return net.JoinHostPort(ip, strconv.Itoa(port))
}

// switchRecordNow returns the current time in the switch record time format.
func switchRecordNow() string {
	return time.Now().Format(time.RFC3339Nano)
}

// switchRecordInstanceRole returns the role of the instance, or its machine type when the instance
// has no role (the base implementation returns InstanceRoleNotAvailable), such as a proxy.
func switchRecordInstanceRole(ins SwitchableInstance) string {
	role := string(ins.GetInstanceRole())
	if role == InstanceRoleNotAvailable {
		return string(ins.GetMachineType())
	}
	return role
}

// isRollbackStep reports whether the step is a rollback step.
func isRollbackStep(step switchStepName) bool {
	return strings.HasSuffix(string(step), string(switchRecordRollbackStepSuffix))
}

// switchRecordRecorder records the start and finish time of each switch step in order.
// All its methods are no-ops when record is nil.
type switchRecordRecorder struct {
	record       *SwitchRecord
	lastMainStep switchStepName
}

// beginInstanceSwitchRecord resets record with the instance identity and starts recording.
func beginInstanceSwitchRecord(record *SwitchRecord, ins SwitchableInstance) *switchRecordRecorder {
	if record == nil {
		return &switchRecordRecorder{}
	}

	*record = SwitchRecord{
		BkCloudID:    ins.GetBkCloudID(),
		InstIP:       ins.GetIP(),
		InstPort:     ins.GetPort(),
		InstanceRole: switchRecordInstanceRole(ins),
	}
	return startSwitchRecord(record)
}

// beginHostSwitchRecord resets record with the host identity and starts recording.
// Host ports are sorted ascending.
func beginHostSwitchRecord(record *SwitchRecord, swInstMap map[MetadataKey]SwitchableInstance) *switchRecordRecorder {
	if record == nil {
		return &switchRecordRecorder{}
	}

	*record = SwitchRecord{HostPorts: make([]int, 0, len(swInstMap))}
	for _, ins := range swInstMap {
		record.BkCloudID = ins.GetBkCloudID()
		record.HostIP = ins.GetIP()
		record.HostPorts = append(record.HostPorts, ins.GetPort())
	}
	slices.Sort(record.HostPorts)
	return startSwitchRecord(record)
}

// beginClusterSwitchRecord resets record with the cluster identity and starts recording.
// Cluster instances are the instances to switch, formatted as ip:port and sorted ascending.
func beginClusterSwitchRecord(record *SwitchRecord, swCluster SwitchableCluster) *switchRecordRecorder {
	if record == nil {
		return &switchRecordRecorder{}
	}

	switchInsts := swCluster.GetSwitchInstances()
	*record = SwitchRecord{
		BkCloudID:    swCluster.GetBkCloudID(),
		ClusterName:  swCluster.GetCluster(),
		ClusterInsts: make([]string, 0, len(switchInsts)),
	}
	for _, inst := range switchInsts {
		if inst == nil {
			continue
		}
		record.ClusterInsts = append(record.ClusterInsts, formatSwitchInstAddr(inst.IP, inst.Port))
	}
	slices.Sort(record.ClusterInsts)
	return startSwitchRecord(record)
}

// startSwitchRecord records the switch start time and returns a step recorder.
// The recorder's finish method records the last step finish time, the terminate step,
// the switch result and the switch finish time; it must be deferred right after the record
// begins so that early returns are recorded too.
func startSwitchRecord(record *SwitchRecord) *switchRecordRecorder {
	record.StartTime = switchRecordNow()
	return &switchRecordRecorder{record: record}
}

// finishCurrentStep sets the finish time of the running step, if any.
func (r *switchRecordRecorder) finishCurrentStep(now string) {
	if len(r.record.Steps) == 0 {
		return
	}
	r.record.Steps[len(r.record.Steps)-1].FinishedTime = now
}

// enter finishes the current step and starts the given step.
func (r *switchRecordRecorder) enter(step switchStepName) {
	if r == nil || r.record == nil {
		return
	}

	now := switchRecordNow()
	r.finishCurrentStep(now)
	r.record.Steps = append(r.record.Steps, SwitchStepRecord{Name: string(step), StartTime: now})
	if !isRollbackStep(step) {
		r.lastMainStep = step
	}
}

// finish finishes the current step and records the terminate step, the switch result, the last
// error and the switch finish time of an instance or cluster switch. success and err point to the
// named switch results so that a deferred call reads their final values; a nil success records a
// failure, and a nil err records an empty last error.
func (r *switchRecordRecorder) finish(success *bool, err *error) {
	if r == nil || r.record == nil {
		return
	}

	lastErr := ""
	if err != nil && *err != nil {
		lastErr = summarizeSwitchRecordErr(*err)
	}
	r.finishWithLastError(success, lastErr)
}

// finishHost is finish for a host switch, recording the errors of errMap as the last error,
// keyed by instance. errMap points to the named error map result; nil records an empty object.
func (r *switchRecordRecorder) finishHost(success *bool, errMap *map[MetadataKey]error) {
	if r == nil || r.record == nil {
		return
	}

	lastErr := make(map[string]string)
	if errMap != nil {
		for instKey, err := range *errMap {
			if err != nil {
				lastErr[string(instKey)] = summarizeSwitchRecordErr(err)
			}
		}
	}
	r.finishWithLastError(success, lastErr)
}

// finishWithLastError finishes the record with the given last error.
func (r *switchRecordRecorder) finishWithLastError(success *bool, lastErr any) {
	r.record.LastError, _ = json.Marshal(lastErr)

	now := switchRecordNow()
	r.finishCurrentStep(now)
	if r.lastMainStep != switchStepNone {
		r.record.TerminateStep = string(r.lastMainStep)
	}
	r.record.Success = (success != nil && *success)
	r.record.FinishedTime = now
}

// fillStepExtra sets the extra info of the latest step with the given name, and does nothing
// when no such step has been entered. The value is marshaled right away, so later changes to it
// are not recorded. Filling the same step again overwrites its extra info.
func (r *switchRecordRecorder) fillStepExtra(step switchStepName, value any) {
	if r == nil || r.record == nil {
		return
	}

	for i := len(r.record.Steps) - 1; i >= 0; i-- {
		if r.record.Steps[i].Name == string(step) {
			r.record.Steps[i].Extra = marshalSwitchStepExtra(value)
			return
		}
	}
}

// switchClusterLockDetail is the extra info of a cluster lock step, and of the group_lock_cluster
// of a host switch group. LockWaitStartTime is when the caller started waiting for the lock;
// LockAcquiredTime and LockReleasedTime are set once the lock is acquired and released. On a failed
// acquisition, LockWaitEndTime is when waiting stopped and Err is the error.
type switchClusterLockDetail struct {
	ClusterKey        string `json:"cluster_key"`
	LockWaitStartTime string `json:"lock_wait_start_time"`
	LockWaitEndTime   string `json:"lock_wait_end_time,omitempty"`
	LockAcquiredTime  string `json:"lock_acquired_time,omitempty"`
	LockReleasedTime  string `json:"lock_released_time,omitempty"`
	Err               string `json:"err,omitempty"`
}

// recordClusterLock records the cluster lock detail on the latest lock step of the record.
// waitStart is the time when the caller started waiting for the lock; lockErr decides whether
// LockAcquiredTime is filled. The returned deferred function must be called right after unlock()
// to fill LockReleasedTime. All operations are no-ops when record is nil.
func (r *switchRecordRecorder) recordClusterLock(step switchStepName, clusterKey ClusterKey,
	waitStart string, lockErr error) func() {
	if r == nil || r.record == nil {
		return func() {}
	}

	detail := &switchClusterLockDetail{
		ClusterKey:        string(clusterKey),
		LockWaitStartTime: waitStart,
	}
	if lockErr == nil {
		detail.LockAcquiredTime = switchRecordNow()
	} else {
		detail.LockWaitEndTime = switchRecordNow()
		detail.Err = summarizeSwitchRecordErr(lockErr)
	}
	r.fillStepExtra(step, detail)

	return func() {
		detail.LockReleasedTime = switchRecordNow()
		r.fillStepExtra(step, detail)
	}
}

// summarizeSwitchRecordErr returns the error message cut to switchRecordErrMaxLen bytes, dropping
// the rune broken by the cut. The full message stays in the switch log.
func summarizeSwitchRecordErr(err error) string {
	msg := err.Error()
	if len(msg) <= switchRecordErrMaxLen {
		return msg
	}
	return strings.ToValidUTF8(msg[:switchRecordErrMaxLen], "") + "..."
}

// marshalSwitchStepExtra marshals the extra info of a switch step. A null value is dropped,
// a value that fails to marshal is kept as its error, and an oversized value as its size.
func marshalSwitchStepExtra(value any) json.RawMessage {
	body, err := json.Marshal(value)
	if err != nil {
		body, _ = json.Marshal(map[string]string{"error": err.Error()})
		return body
	}
	if bytes.Equal(body, []byte("null")) {
		return nil
	}
	if len(body) > switchStepExtraMaxSize {
		body, _ = json.Marshal(map[string]any{"truncated": true, "size": len(body)})
	}
	return body
}
