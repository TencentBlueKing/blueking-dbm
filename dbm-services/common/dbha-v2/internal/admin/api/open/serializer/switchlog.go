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

package serializer

import (
	"time"

	"dbm-services/common/dbha-v2/pkg/haapi"
	"dbm-services/common/dbha-v2/pkg/haapi/snapshot"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
)

const (
	RespOK  = 0
	RespErr = 1

	// SwitchVersionV2 Used to distinguish v2 switch log api.
	SwitchVersionV2 = string(hamodel.SwitchVersionV2)

	TimeFormat = haapi.TimeFormat
)

// SwitchLogRequest switch log request
type SwitchLogRequest = haapi.SwitchLogRequest

// QueryFixAutoArgs query args of switch log autofix request
type QueryFixAutoArgs struct {
	UID int `json:"uid"`
}

// SwitchLogAutoFixRequest switch log auto fix request
type SwitchLogAutoFixRequest struct {
	QueryArgs QueryFixAutoArgs `json:"query_args"` // query args from request.body
	PageArgs  haapi.QueryPage  `json:"page_args"`  // query limit
}

// SwitchLogListResponse switch log list response
type SwitchLogListResponse []SwitchLogListOutputInfo

// SwitchLogListOutputInfo switch log list output info
type SwitchLogListOutputInfo = haapi.SwitchQueueItem

// SwitchLogInfoListResponse switch log info list response
type SwitchLogInfoListResponse []SwitchLogOutputInfo

// SwitchLogOutputInfo switch log output info
type SwitchLogOutputInfo = haapi.SwitchLogItem

// SwitchLogInfoListOutput converts switch snapshot logs into the switch log list output.
// The status is taken from the instance and falls back to the snapshot status when the
// instance status is empty.
func SwitchLogInfoListOutput(switchSnapshotLogs []*hamodel.DbSwitchingSnapshotLog) SwitchLogListResponse {
	res := make(SwitchLogListResponse, 0)
	loc, _ := time.LoadLocation("Asia/Shanghai")

	checkTimes := make(snapshot.CheckTimes)
	for _, switchLog := range switchSnapshotLogs {
		if !switchLog.Instances.Valid {
			continue
		}

		var switchStartTime string
		var switchFinishTime string

		if switchLog.StartTime != nil {
			switchStartTime = switchLog.StartTime.In(loc).Format(TimeFormat)
		} else {
			switchStartTime = time.Now().In(loc).Format(TimeFormat)
		}

		if switchLog.FinishedTime != nil {
			switchFinishTime = switchLog.FinishedTime.In(loc).Format(TimeFormat)
		} else {
			switchFinishTime = time.Now().In(loc).Format(TimeFormat)
		}

		fields := snapshot.Fields{
			ID: switchLog.ID, BkBizID: switchLog.BkBizID, BkCloudID: switchLog.BkCloudID,
			Status: switchLog.Status, Reason: switchLog.Reason, Result: switchLog.Result,
			StartTime: switchStartTime, FinishedTime: switchFinishTime,
		}
		for _, instance := range switchLog.Instances.Data {
			var checkStartTime string
			if instance.CheckStartTime != nil {
				checkStartTime = instance.CheckStartTime.In(loc).Format(TimeFormat)
				checkTimes.Record(switchLog.ID, instance.IP, checkStartTime)
			}
			res = append(res, fields.Item(instance, checkStartTime))
		}
	}

	checkTimes.Backfill(res)
	return res
}
