/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package dtsutil

import (
	"fmt"
	"net/url"
	"strings"
	"time"
)

// FetchTaskStatus HTTP GET http://{dts_master_addr}/api/v1/tasks/{task_name}/status
func FetchTaskStatus(dtsMasterAddr, taskName string, timeoutSec int) (*TaskStatusListResponse, error) {
	var out TaskStatusListResponse
	apiPath := fmt.Sprintf("/api/v1/tasks/%s/status", url.PathEscape(taskName))
	if err := getMasterAPIJSON(dtsMasterAddr, apiPath, timeoutSec, "任务状态", &out); err != nil {
		return nil, err
	}
	return &out, nil
}

// FetchTaskStatusItems 同 FetchTaskStatus，只返回 data 列表（便于直接作为 Poll* 的 fetch）。
func FetchTaskStatusItems(dtsMasterAddr, taskName string, timeoutSec int) ([]TaskStatusItem, error) {
	resp, err := FetchTaskStatus(dtsMasterAddr, taskName, timeoutSec)
	if err != nil {
		return nil, err
	}
	return resp.Data, nil
}

// BuildLockMasterSnapshots 加锁后从 taskStatus 按 source 记录当时的 master 位点快照。
func BuildLockMasterSnapshots(items []TaskStatusItem) (map[string]BinlogCoord, error) {
	if len(items) == 0 {
		return nil, fmt.Errorf("任务状态为空，无法建立加锁位点快照")
	}
	out := make(map[string]BinlogCoord, len(items))
	for _, item := range items {
		src := StatusSourceKey(item)
		if item.SyncStatus == nil {
			return nil, fmt.Errorf("source %s 缺少 sync_status，无法建立加锁位点快照", src)
		}
		coord, ok := ParseBinlogCoord(item.SyncStatus.MasterBinlog)
		if !ok {
			return nil, fmt.Errorf("source %s master_binlog 非法，无法建立加锁位点快照: %q", src, item.SyncStatus.MasterBinlog)
		}
		out[src] = coord
	}
	return out, nil
}

// CheckSnapshotCatchup 持锁复核：所有 source 须 SBM==0、syncer>=加锁 master 快照、无 blocking_ddls。
// 数据一致性由编排侧已完成的 checksum 兜底；实时 master 前进不影响判定。
// 对称约束：本轮 status 必须覆盖 snapshots 中每一个 source，禁止子集追平假成功。
func CheckSnapshotCatchup(items []TaskStatusItem, snapshots map[string]BinlogCoord) error {
	if len(items) == 0 {
		return fmt.Errorf("任务状态为空，无法复核追平")
	}
	if len(snapshots) == 0 {
		return fmt.Errorf("加锁位点快照为空，无法复核追平")
	}
	seen := make(map[string]struct{}, len(items))
	for _, item := range items {
		src := StatusSourceKey(item)
		seen[src] = struct{}{}
		if item.SyncStatus == nil {
			return fmt.Errorf("source %s 缺少 sync_status", src)
		}
		ss := item.SyncStatus
		if len(ss.BlockingDDLs) > 0 {
			return fmt.Errorf("source %s 存在 blocking_ddls: %v", src, ss.BlockingDDLs)
		}
		snap, ok := snapshots[src]
		if !ok {
			return fmt.Errorf("source %s 缺少加锁位点快照", src)
		}
		if !IsCaughtUpToSnapshot(ss.SyncerBinlog, snap, ss.SecondsBehindMaster) {
			return fmt.Errorf(
				"source %s 未追上加锁快照(需 SBM=0 且 syncer>=lock_master): sbm=%d lock_master=(%s, %d) syncer_binlog=%q live_master=%q",
				src, ss.SecondsBehindMaster, snap.File, snap.Position, ss.SyncerBinlog, ss.MasterBinlog,
			)
		}
	}
	for src := range snapshots {
		if _, ok := seen[src]; !ok {
			return fmt.Errorf("加锁快照含 source %s，但本轮 status 未返回该源，拒绝追平假成功", src)
		}
	}
	return nil
}

// BuildPositionOutput 从 status 列表构造输出位点。
func BuildPositionOutput(taskName string, items []TaskStatusItem) CutoverPositionOutput {
	out := CutoverPositionOutput{
		TaskName:  taskName,
		StoppedAt: time.Now().UTC().Format(time.RFC3339),
		Sources:   make([]SourcePositionSnapshot, 0, len(items)),
	}
	for _, item := range items {
		snap := SourcePositionSnapshot{SourceName: item.SourceName}
		if item.SyncStatus != nil {
			snap.MasterBinlog = item.SyncStatus.MasterBinlog
			snap.MasterBinlogGtid = item.SyncStatus.MasterBinlogGtid
			snap.SyncerBinlog = item.SyncStatus.SyncerBinlog
			snap.SyncerBinlogGtid = item.SyncStatus.SyncerBinlogGtid
			snap.SecondsBehind = item.SyncStatus.SecondsBehindMaster
		}
		out.Sources = append(out.Sources, snap)
	}
	return out
}

// ValidateTaskRunning 要求能查到任务，且每个子任务 stage 为 Running。不看 blocking_ddls。
func ValidateTaskRunning(resp *TaskStatusListResponse) error {
	if resp == nil {
		return fmt.Errorf("预检任务 status 响应为空")
	}
	if len(resp.Data) == 0 {
		return fmt.Errorf("预检任务 status 无数据（task 可能不存在）")
	}
	for _, item := range resp.Data {
		stage := TaskStage(strings.TrimSpace(string(item.Stage)))
		if stage == TaskStageRunning {
			continue
		}
		src := StatusSourceKey(item)
		msg := strings.TrimSpace(item.ErrorMsg)
		if msg != "" {
			return fmt.Errorf("预检任务不在运行中: source %s stage=%s error_msg=%s", src, stage, msg)
		}
		return fmt.Errorf("预检任务不在运行中: source %s stage=%s", src, stage)
	}
	return nil
}

// TaskReportError 单元失败时 worker 把 stage 写成 Paused，并把错误放进 error_msg。
// 人工暂停也是 Paused，但 error_msg 为空，继续等追平。
// InvalidStage 是占位，正常状态不会出现，见到就退出。
func TaskReportError(items []TaskStatusItem) error {
	for _, item := range items {
		stage := TaskStage(strings.TrimSpace(string(item.Stage)))
		src := StatusSourceKey(item)
		msg := strings.TrimSpace(item.ErrorMsg)
		switch stage {
		case TaskStageInvalidStage:
			if msg != "" {
				return fmt.Errorf("source %s 任务错误: %s", src, msg)
			}
			return fmt.Errorf("source %s 任务阶段异常: stage=%s", src, stage)
		case TaskStagePaused:
			if msg == "" {
				continue
			}
			return fmt.Errorf("source %s 任务错误: %s", src, msg)
		}
	}
	return nil
}

// SourcesQuietEnoughToLock 加锁前只看延迟和 blocking_ddls，不拿实时 master 跟 syncer 比。
func SourcesQuietEnoughToLock(items []TaskStatusItem) error {
	if len(items) == 0 {
		return fmt.Errorf("任务状态为空")
	}
	for _, item := range items {
		src := StatusSourceKey(item)
		if item.SyncStatus == nil {
			return fmt.Errorf("source %s 缺少 sync_status", src)
		}
		ss := item.SyncStatus
		if len(ss.BlockingDDLs) > 0 {
			return fmt.Errorf("source %s 存在 blocking_ddls: %v", src, ss.BlockingDDLs)
		}
		if ss.SecondsBehindMaster != 0 {
			return fmt.Errorf("source %s 未追平: sbm=%d", src, ss.SecondsBehindMaster)
		}
	}
	return nil
}

// ClassifyStages 返回（全部已停止，全部 Running）；空列表两者均为 false。
// mysql-dts 正常 stop 后会把 stage 置为 Paused（且 error_msg 为空），与 Stopped / Finished 均视为已停止；
// Paused 且 error_msg 非空属于出错暂停，不计入已停止。
func ClassifyStages(items []TaskStatusItem) (allStopped, allRunning bool) {
	if len(items) == 0 {
		return false, false
	}
	stopped, running := 0, 0
	for _, item := range items {
		switch item.Stage {
		case TaskStageStopped, TaskStageFinished:
			stopped++
		case TaskStagePaused:
			if strings.TrimSpace(item.ErrorMsg) == "" {
				stopped++
			}
		case TaskStageRunning:
			running++
		}
	}
	return stopped == len(items), running == len(items)
}

// SummarizeStages 生成 "source=stage,..." 摘要，用于日志与错误文案。
func SummarizeStages(items []TaskStatusItem) string {
	parts := make([]string, 0, len(items))
	for _, item := range items {
		parts = append(parts, fmt.Sprintf("%s=%s", StatusSourceKey(item), item.Stage))
	}
	return strings.Join(parts, ",")
}

// CheckSourceSet 本轮 status 返回的 source 集合必须与 want 完全一致：缺少或多出都报错。
// 用于多 source 任务（如 TenDBCluster 每分片一个 source）防止子集追平假成功。
func CheckSourceSet(items []TaskStatusItem, want map[string]struct{}) error {
	if len(items) == 0 {
		return fmt.Errorf("任务状态为空")
	}
	seen := make(map[string]struct{}, len(items))
	for _, item := range items {
		seen[StatusSourceKey(item)] = struct{}{}
	}
	for name := range want {
		if _, ok := seen[name]; !ok {
			return fmt.Errorf("任务缺少 source %s", name)
		}
	}
	for name := range seen {
		if _, ok := want[name]; !ok {
			return fmt.Errorf("任务含预期之外的 source %s", name)
		}
	}
	return nil
}
