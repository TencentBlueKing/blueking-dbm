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

// Package snapshot maps switch snapshots to Admin queue rows.
package snapshot

import (
	"strconv"

	"dbm-services/common/dbha-v2/pkg/haapi"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
)

// SuccessResult replaces the snapshot error only for successful instances.
const SuccessResult = "switching completed successfully"

// Fields holds the common values for a snapshot, with times formatted by the caller.
type Fields struct {
	ID           uint
	BkBizID      int
	BkCloudID    int
	Status       hamodel.DbSwitchingSnapshotLogStatus
	Reason       string
	Result       string
	StartTime    string
	FinishedTime string
}

// Item expands one instance without changing the snapshot's fallback status or result.
func (s Fields) Item(inst *hamodel.SwitchingSnapshotInstance, checkTime string) haapi.SwitchQueueItem {
	status := s.Status
	if inst.Status != "" {
		status = inst.Status
	}
	result := s.Result
	if status == hamodel.DbSwitchingSnapshotLogStatusSuccess {
		result = SuccessResult
	}
	return haapi.SwitchQueueItem{
		UID:                s.ID,
		IP:                 inst.IP,
		Port:               inst.Port,
		ConfirmCheckTime:   checkTime,
		DbRole:             inst.InstanceRole,
		Status:             status.String(),
		SlaveIP:            inst.NewMasterIP,
		SlavePort:          inst.NewMasterPort,
		ConfirmResult:      s.Reason,
		SwitchResult:       result,
		App:                strconv.Itoa(s.BkBizID),
		DbType:             inst.MachineType,
		IdcID:              inst.BkIdcID,
		CloudID:            s.BkCloudID,
		Cluster:            inst.ClusterName,
		SwitchStartTime:    s.StartTime,
		SwitchFinishedTime: s.FinishedTime,
		SwitchVersion:      string(hamodel.SwitchVersionV2),
	}
}

type hostKey struct {
	id uint
	ip string
}

// CheckTimes tracks the last check per snapshot and host, across ports.
type CheckTimes map[hostKey]string

// Record stores a formatted time in the caller's traversal order.
func (times CheckTimes) Record(id uint, ip, value string) {
	times[hostKey{id, ip}] = value
}

// Backfill preserves each instance's own time before trying its host and then the snapshot start.
func (times CheckTimes) Backfill(items []haapi.SwitchQueueItem) {
	for i := range items {
		item := &items[i]
		if item.ConfirmCheckTime != "" {
			continue
		}
		value, ok := times[hostKey{item.UID, item.IP}]
		if !ok {
			value = item.SwitchStartTime
		}
		item.ConfirmCheckTime = value
	}
}
