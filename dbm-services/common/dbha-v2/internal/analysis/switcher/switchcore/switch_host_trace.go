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
	"cmp"
	"slices"
	"sync"
	"time"
)

const (
	// The instance steps of a host switch, named after the instance level switch steps
	// (see StepInstCheckBeforeSwitch and the following ones) without the "inst_" prefix.

	// hostTraceStepCheckBeforeSwitch is the instance step of CheckBeforeSwitch.
	hostTraceStepCheckBeforeSwitch = "check_before_switch"
	// hostTraceStepDoSwitch is the instance step of DoSwitch.
	hostTraceStepDoSwitch = "do_switch"
	// hostTraceStepUpdateMetaInfo is the instance step of UpdateMetaInfo.
	hostTraceStepUpdateMetaInfo = "update_meta_info"
	// hostTraceStepDoFinal is the instance step of DoFinal.
	hostTraceStepDoFinal = "do_final"
)

// hostSwitchGroupDetail is the extra info of one group in a parallel host switch step:
// a cluster in the check step, or a switch group (see hostSwitchGroupKey) in the switch step.
// GroupLockCluster is the shared cluster lock of the group. GroupData has one entry per instance
// that has run a step, so it is empty when the lock fails.
type hostSwitchGroupDetail struct {
	GroupKey         string                   `json:"group_key"`
	GroupPorts       []int                    `json:"group_ports"`
	GroupLockCluster *switchClusterLockDetail `json:"group_lock_cluster,omitempty"`
	GroupData        []hostSwitchInstDetail   `json:"group_data"`
}

// hostSwitchInstDetail is the steps of one instance in a group, in execution order.
// InstTerminateStep is the last step of the instance, like SwitchRecord.TerminateStep.
type hostSwitchInstDetail struct {
	Port              int                  `json:"port"`
	InstanceRole      string               `json:"instance_role"`
	InstTerminateStep string               `json:"inst_terminate_step"`
	InstSteps         []hostSwitchInstStep `json:"inst_steps"`
}

// hostSwitchInstStep is one step of an instance.
type hostSwitchInstStep struct {
	Name         string `json:"name"`
	StartTime    string `json:"start_time"`
	FinishedTime string `json:"finished_time"`
}

// hostSwitchTrace collects the group details of one parallel host switch step.
// A nil trace records nothing, so it is passed as nil when the switch record is off.
// Its groups are all created up front before any group goroutine starts, so the trace itself
// needs no lock.
type hostSwitchTrace struct {
	groups []*hostSwitchGroupTrace
}

// hostSwitchGroupTrace collects the lock and the instance steps of one group; the instance steps
// may be added concurrently by the goroutines of its instances. A nil group trace records nothing.
type hostSwitchGroupTrace struct {
	mu    sync.Mutex
	key   string
	ports []int
	lock  *switchClusterLockDetail
	steps []hostSwitchGroupTraceStep
}

type hostSwitchGroupTraceStep struct {
	name   string
	port   int
	role   string
	start  time.Time
	finish time.Time
}

// newHostSwitchTrace returns a trace when enabled, otherwise nil.
func newHostSwitchTrace(enabled bool) *hostSwitchTrace {
	if !enabled {
		return nil
	}
	return &hostSwitchTrace{}
}

// details returns the group details sorted by group key and ports, with the instances of each
// group sorted by port. It returns nil when there is no group.
// It must be called after all goroutines of the groups finish.
func (t *hostSwitchTrace) details() []hostSwitchGroupDetail {
	if t == nil || len(t.groups) == 0 {
		return nil
	}

	details := make([]hostSwitchGroupDetail, 0, len(t.groups))
	for _, g := range t.groups {
		details = append(details, g.detail())
	}
	slices.SortFunc(details, func(a, b hostSwitchGroupDetail) int {
		if c := cmp.Compare(a.GroupKey, b.GroupKey); c != 0 {
			return c
		}
		return slices.Compare(a.GroupPorts, b.GroupPorts)
	})
	return details
}

// now returns the current time, or the zero time when the group records nothing.
func (g *hostSwitchGroupTrace) now() time.Time {
	if g == nil {
		return time.Time{}
	}
	return time.Now()
}

// recordLock records the cluster lock of the group that started waiting at waitStart.
// LockAcquiredTime is set only when the lock is acquired; LockReleasedTime is set by recordUnlock.
func (g *hostSwitchGroupTrace) recordLock(clusterKey ClusterKey, waitStart time.Time, lockErr error) {
	if g == nil {
		return
	}

	lock := &switchClusterLockDetail{
		ClusterKey:        string(clusterKey),
		LockWaitStartTime: waitStart.Format(time.RFC3339Nano),
	}
	if lockErr == nil {
		lock.LockAcquiredTime = switchRecordNow()
	} else {
		lock.LockWaitEndTime = switchRecordNow()
		lock.Err = summarizeSwitchRecordErr(lockErr)
	}

	g.mu.Lock()
	g.lock = lock
	g.mu.Unlock()
}

// recordUnlock records the time when the group unlocks the cluster.
func (g *hostSwitchGroupTrace) recordUnlock() {
	if g == nil {
		return
	}

	released := switchRecordNow()
	g.mu.Lock()
	if g.lock != nil {
		g.lock.LockReleasedTime = released
	}
	g.mu.Unlock()
}

// add records a step of the instance that started at start and finishes now.
func (g *hostSwitchGroupTrace) add(ins SwitchableInstance, name string, start time.Time) {
	if g == nil {
		return
	}

	step := hostSwitchGroupTraceStep{
		name:   name,
		port:   ins.GetPort(),
		role:   switchRecordInstanceRole(ins),
		start:  start,
		finish: time.Now(),
	}

	g.mu.Lock()
	g.steps = append(g.steps, step)
	g.mu.Unlock()
}

// detail groups the steps by instance. Steps of one instance are added by its own goroutine,
// so they keep the execution order and the last one is the terminate step.
func (g *hostSwitchGroupTrace) detail() hostSwitchGroupDetail {
	g.mu.Lock()
	var lock *switchClusterLockDetail
	if g.lock != nil {
		lockCopy := *g.lock
		lock = &lockCopy
	}
	steps := slices.Clone(g.steps)
	g.mu.Unlock()

	groupData := make([]hostSwitchInstDetail, 0)
	instIdx := make(map[int]int)
	for _, step := range steps {
		idx, ok := instIdx[step.port]
		if !ok {
			idx = len(groupData)
			instIdx[step.port] = idx
			groupData = append(groupData, hostSwitchInstDetail{Port: step.port, InstanceRole: step.role})
		}

		inst := &groupData[idx]
		inst.InstTerminateStep = step.name
		inst.InstSteps = append(inst.InstSteps, hostSwitchInstStep{
			Name:         step.name,
			StartTime:    step.start.Format(time.RFC3339Nano),
			FinishedTime: step.finish.Format(time.RFC3339Nano),
		})
	}
	slices.SortFunc(groupData, func(a, b hostSwitchInstDetail) int {
		return cmp.Compare(a.Port, b.Port)
	})

	ports := slices.Clone(g.ports)
	slices.Sort(ports)

	return hostSwitchGroupDetail{
		GroupKey:         g.key,
		GroupPorts:       ports,
		GroupLockCluster: lock,
		GroupData:        groupData,
	}
}
