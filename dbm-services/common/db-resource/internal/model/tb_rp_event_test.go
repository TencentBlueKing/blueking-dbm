/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package model

import (
	"encoding/json"
	"testing"
	"time"
)

func TestBuildTbRpEvents(t *testing.T) {
	now := time.Date(2026, 12, 22, 15, 0, 0, 0, time.Local)
	details := []TbRpDetail{
		{
			BkHostID:            101,
			IP:                  "1.1.1.1",
			BkCloudID:           0,
			DedicatedBiz:        100,
			RsType:              "",
			City:                "上海",
			SubZone:             "光明",
			BkCloudRegion:       "ap-shanghai",
			BkCloudZone:         "ap-shanghai-1",
			DeviceClass:         "S5.2XLARGE16",
			OsType:              "Linux",
			OsName:              "TencentOS",
			CPUNum:              8,
			DramCap:             16384,
			TotalDataStorageCap: 500,
			Labels:              json.RawMessage(`["12","15"]`),
		},
		{
			BkHostID:      102,
			IP:            "2.2.2.2",
			RsType:        RESOURCE_TYPE_TENDBCLUSTER,
			City:          "北京",
			SubZone:       "兆维",
			BkCloudRegion: "ap-beijing",
			BkCloudZone:   "ap-beijing-2",
			DeviceClass:   "S5.4XLARGE32",
			OsType:        "Linux",
			OsName:        "tlinux-3.2",
		},
	}

	// 空 event 或空白 event 跳过
	if got := BuildTbRpEvents(details, "", "bill-1", now); got != nil {
		t.Fatalf("expected nil for empty event, got %d items", len(got))
	}
	if got := BuildTbRpEvents(details, "   ", "bill-1", now); got != nil {
		t.Fatalf("expected nil for blank event, got %d items", len(got))
	}

	events := BuildTbRpEvents(details, EventHcmReplenish, "bill-123", now)
	if len(events) != 2 {
		t.Fatalf("expected 2 events, got %d", len(events))
	}

	ev0 := events[0]
	if ev0.BkHostID != 101 || ev0.IP != "1.1.1.1" || ev0.Event != EventHcmReplenish || ev0.BillID != "bill-123" {
		t.Fatalf("unexpected ev0 basic fields: %+v", ev0)
	}
	if ev0.RsType == nil || *ev0.RsType != RESOURCE_TYPE_PUBLIC {
		t.Fatalf("expected empty rs_type normalized to PUBLIC, got %v", ev0.RsType)
	}
	if ev0.BkCloudRegion == nil || *ev0.BkCloudRegion != "ap-shanghai" || ev0.BkCloudZone == nil || *ev0.BkCloudZone != "ap-shanghai-1" {
		t.Fatalf("unexpected cloud fields: region=%v zone=%v", ev0.BkCloudRegion, ev0.BkCloudZone)
	}
	if ev0.OsType == nil || *ev0.OsType != "Linux" || ev0.OsName == nil || *ev0.OsName != "TencentOS" {
		t.Fatalf("unexpected os fields: os_type=%v os_name=%v", ev0.OsType, ev0.OsName)
	}

	var snap TbRpEventHostSnapshot
	if err := json.Unmarshal(ev0.HostSnapshot, &snap); err != nil {
		t.Fatalf("unmarshal host_snapshot failed: %v", err)
	}
	if snap.DedicatedBiz != 100 || snap.CPUNum != 8 || snap.DramCap != 16384 || snap.TotalDataStorageCap != 500 {
		t.Fatalf("unexpected host_snapshot: %+v", snap)
	}

	ev1 := events[1]
	if ev1.RsType == nil || *ev1.RsType != RESOURCE_TYPE_MYSQL {
		t.Fatalf("expected tendbcluster normalized to mysql, got %v", ev1.RsType)
	}
}

func TestFlattenApplyData(t *testing.T) {
	data := []BatchGetTbDetailResult{
		{Item: "master", Data: []TbRpDetail{{BkHostID: 1, IP: "1.1.1.1"}}},
		{Item: "slave", Data: []TbRpDetail{{BkHostID: 2, IP: "2.2.2.2"}, {BkHostID: 3, IP: "3.3.3.3"}}},
	}
	got := FlattenApplyData(data)
	if len(got) != 3 {
		t.Fatalf("expected 3 hosts, got %d", len(got))
	}
}
