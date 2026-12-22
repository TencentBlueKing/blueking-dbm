/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package statistic

import (
	"encoding/json"
	"testing"
	"time"

	"github.com/DATA-DOG/go-sqlmock"
	"gorm.io/driver/mysql"
	"gorm.io/gorm"

	"dbm-services/common/db-resource/internal/model"
	"dbm-services/common/db-resource/internal/svr/dbmapi"
	"dbm-services/common/db-resource/internal/svr/meta"
)

func newMockGormDB(t *testing.T) (*gorm.DB, sqlmock.Sqlmock) {
	t.Helper()
	sqlDB, mock, err := sqlmock.New()
	if err != nil {
		t.Fatalf("create sqlmock failed: %v", err)
	}
	t.Cleanup(func() { _ = sqlDB.Close() })
	db, err := gorm.Open(mysql.New(mysql.Config{
		Conn:                      sqlDB,
		SkipInitializeWithVersion: true,
	}), &gorm.Config{})
	if err != nil {
		t.Fatalf("open gorm db failed: %v", err)
	}
	return db, mock
}

func TestStringListAndIntListUnmarshal(t *testing.T) {
	var param InventoryFilterParam
	body := `{
		"hosts": "1.1.1.1, 2.2.2.2, 1.1.1.1",
		"subzone_ids": ["sz-1", "sz-2"],
		"subzones": ["光明", "上海"],
		"bk_cloud_zone_list": ["ap-shanghai-1", "ap-shanghai-2"],
		"bk_cloud_ids": "0, 1, 0"
	}`
	if err := json.Unmarshal([]byte(body), &param); err != nil {
		t.Fatalf("unmarshal failed: %v", err)
	}
	if len(param.Hosts) != 2 || param.Hosts[0] != "1.1.1.1" || param.Hosts[1] != "2.2.2.2" {
		t.Fatalf("unexpected hosts: %v", param.Hosts)
	}
	if len(param.SubZoneIds) != 2 || len(param.SubZones) != 2 || len(param.BkCloudZoneList) != 2 {
		t.Fatalf("unexpected array fields: subzone_ids=%v subzones=%v zones=%v",
			param.SubZoneIds, param.SubZones, param.BkCloudZoneList)
	}
	if len(param.BkCloudIds) != 2 || param.BkCloudIds[0] != 0 || param.BkCloudIds[1] != 1 {
		t.Fatalf("unexpected bk_cloud_ids: %v", param.BkCloudIds)
	}

	var paramArr InventoryFilterParam
	if err := json.Unmarshal([]byte(`{"bk_cloud_ids": [0, 2]}`), &paramArr); err != nil {
		t.Fatalf("unmarshal int array failed: %v", err)
	}
	if len(paramArr.BkCloudIds) != 2 || paramArr.BkCloudIds[1] != 2 {
		t.Fatalf("unexpected int array: %v", paramArr.BkCloudIds)
	}
}

func TestParseIntRange(t *testing.T) {
	r, err := parseIntRange("8-64", memGBToMB)
	if err != nil || r == nil || r.Min != 8*1024 || r.Max != 64*1024 {
		t.Fatalf("unexpected mem range: r=%+v err=%v", r, err)
	}
	r2, err := parseIntRange("16", 1)
	if err != nil || r2 == nil || r2.Min != 16 || r2.Max != 16 {
		t.Fatalf("unexpected exact range: r=%+v err=%v", r2, err)
	}
	r3, err := parseIntRange("4-", 1)
	if err != nil || r3 == nil || r3.Min != 4 || r3.Max != 0 {
		t.Fatalf("unexpected open-max range: r=%+v err=%v", r3, err)
	}
	if _, err := parseIntRange("16-4", 1); err == nil {
		t.Fatal("expected error when min > max")
	}
	if _, err := parseIntRange("-", 1); err == nil {
		t.Fatal("expected error for empty dash range")
	}
	if _, err := parseIntRange("0", 1); err == nil {
		t.Fatal("expected error for zero exact range")
	}
	if _, err := parseIntRange("0-0", 1); err == nil {
		t.Fatal("expected error for 0-0 range")
	}
}

func TestParseStatTime(t *testing.T) {
	queryTime := time.Date(2026, 12, 22, 15, 0, 0, 0, time.Local)

	// 空串默认往前 30 天
	gotDefault, err := parseStatTime("", queryTime)
	if err != nil || !gotDefault.Equal(queryTime.AddDate(0, 0, -30)) {
		t.Fatalf("unexpected default stat_time: got=%v err=%v", gotDefault, err)
	}

	// 支持点分日期 2026.11.22
	gotDot, err := parseStatTime("2026.11.22", queryTime)
	wantDot := time.Date(2026, 11, 22, 0, 0, 0, 0, time.Local)
	if err != nil || !gotDot.Equal(wantDot) {
		t.Fatalf("unexpected dot date: got=%v want=%v err=%v", gotDot, wantDot, err)
	}

	// 支持横杠日期与 RFC3339
	if _, err := parseStatTime("2026-11-22", queryTime); err != nil {
		t.Fatalf("parse YYYY-MM-DD failed: %v", err)
	}
	if _, err := parseStatTime("2026-11-22T00:00:00+08:00", queryTime); err != nil {
		t.Fatalf("parse RFC3339 failed: %v", err)
	}
	if _, err := parseStatTime("not-a-date", queryTime); err == nil {
		t.Fatal("expected error for invalid stat_time")
	}
	if _, err := parseStatTime("2027.01.01", queryTime); err == nil {
		t.Fatal("expected error for future stat_time")
	}
}

func TestAccumulateInventoryCountBoundaries(t *testing.T) {
	queryTime := time.Date(2026, 12, 22, 15, 0, 0, 0, time.Local)
	cutoffs := newIdleCutoffs(queryTime)

	hosts := []model.TbRpDetail{
		// 1. 刚好满 30 天（不严格大于，不进 idle_gt_30）
		{Status: model.Unused, CreateTime: queryTime.AddDate(0, 0, -30)},
		// 2. 30 天 + 1 秒（仅进 idle_gt_30）
		{Status: model.Unused, CreateTime: queryTime.AddDate(0, 0, -30).Add(-time.Second)},
		// 3. 200 天（同时命中 30/60/90/180 四档）
		{Status: model.Unused, CreateTime: queryTime.AddDate(0, 0, -200)},
		// 4. 零值时间（无转入时间：只进 total 和 unused）
		{Status: model.Unused, CreateTime: time.Time{}},
		// 5. 1970 占位时间（无转入时间：只进 total 和 unused）
		{Status: model.Unused, CreateTime: time.Date(1970, 1, 1, 8, 0, 1, 0, time.Local)},
		// 6. FaultHazard（只进 total，不进 unused 与闲置）
		{Status: model.FaultHazard, CreateTime: queryTime.AddDate(0, 0, -200)},
		// 7. Dissolved（只进 total）
		{Status: model.Dissolved, CreateTime: queryTime.AddDate(0, 0, -200)},
	}

	var got InventoryCounts
	for _, h := range hosts {
		accumulateInventoryCount(&got, h, cutoffs)
	}
	if got.Total != 7 || got.Unused != 5 || got.IdleGt30 != 2 || got.IdleGt60 != 1 || got.IdleGt90 != 1 || got.IdleGt180 != 1 {
		t.Fatalf("unexpected counts: %+v", got)
	}
}

func TestQueryInventoryOverviewWithSpecIntersection(t *testing.T) {
	db, mock := newMockGormDB(t)
	queryTime := time.Date(2026, 12, 22, 15, 0, 0, 0, time.Local)

	origSpecFn := queryDbmSpecByID
	t.Cleanup(func() { queryDbmSpecByID = origSpecFn })

	// 场景 1：spec_id 不存在时直接返回全 0（不查库）
	queryDbmSpecByID = func(specID int) ([]dbmapi.DbmSpec, error) {
		return nil, nil
	}
	specID := 999
	filter := &parsedInventoryFilter{raw: InventoryFilterParam{SpecId: &specID}}
	gotEmpty, err := queryInventoryOverview(db, filter, queryTime)
	if err != nil || gotEmpty.Total != 0 {
		t.Fatalf("expected all zero for missing spec_id, got=%+v err=%v", gotEmpty, err)
	}

	// 场景 2：spec_id 与 device_class 取交集，单机只计一次
	queryDbmSpecByID = func(specID int) ([]dbmapi.DbmSpec, error) {
		return []dbmapi.DbmSpec{{
			SpecId:      specID,
			SpecName:    "test-spec",
			DeviceClass: []string{"S5.2XLARGE16"},
			Cpu:         meta.MeasureRange{Min: 8, Max: 16},
			Mem:         meta.FloatMeasureRange{Min: 16, Max: 32},
		}}, nil
	}
	rows := sqlmock.NewRows([]string{"ip", "status", "create_time", "device_class", "cpu_num", "dram_cap", "storage_device"}).
		AddRow("1.1.1.1", model.Unused, queryTime.AddDate(0, 0, -40), "S5.2XLARGE16", 8, 16384, []byte(`{}`)).
		AddRow("2.2.2.2", model.Unused, queryTime.AddDate(0, 0, -40), "OTHER_CLASS", 8, 16384, []byte(`{}`))
	mock.ExpectQuery("SELECT ip, status, create_time, device_class, cpu_num, dram_cap, storage_device FROM `tb_rp_detail`").
		WillReturnRows(rows)

	specID2 := 100
	filter2 := &parsedInventoryFilter{
		raw: InventoryFilterParam{
			SpecId:      &specID2,
			DeviceClass: StringList{"S5.2XLARGE16"},
		},
	}
	got, err := queryInventoryOverview(db, filter2, queryTime)
	if err != nil {
		t.Fatalf("queryInventoryOverview failed: %v", err)
	}
	if got.Total != 1 || got.Unused != 1 || got.IdleGt30 != 1 || got.IdleGt60 != 0 {
		t.Fatalf("unexpected overview counts: %+v", got)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatalf("sqlmock expectations failed: %v", err)
	}
}

func TestMergeInventoryAndEventGroupsNullAndUnion(t *testing.T) {
	inv := map[string]InventoryCounts{
		"mysql":  {Total: 10, Unused: 6, IdleGt30: 2},
		"PUBLIC": {Total: 5, Unused: 5},
	}
	events := map[string]map[string]int{
		"mysql": {model.EventHcmReplenish: 3, model.EventApplyResource: 2},
		// redis 当前无库存，但窗口内有进出记录，必须保留在并集中
		"redis": {model.EventToFault: 4},
	}
	// 假设 import_resource 在窗口内存在缺失属性的记录 -> 该事件列应返回 null
	nullEvents := map[string]bool{
		model.EventImportResource: true,
	}

	items := mergeInventoryAndEventGroups(inv, events, nullEvents)
	if len(items) != 3 {
		t.Fatalf("expected 3 merged groups, got %d", len(items))
	}
	// 按 total 降序：mysql(10) > PUBLIC(5) > redis(0)
	if items[0].GroupValue != "mysql" || items[1].GroupValue != "PUBLIC" || items[2].GroupValue != "redis" {
		t.Fatalf("unexpected group ordering: %+v", items)
	}
	if items[0].HcmReplenish == nil || *items[0].HcmReplenish != 3 {
		t.Fatalf("expected mysql hcm_replenish=3, got %v", items[0].HcmReplenish)
	}
	if items[0].ImportResource != nil {
		t.Fatalf("expected import_resource=nil when nullEvents marked, got %d", *items[0].ImportResource)
	}
	if items[0].UndoImport == nil || *items[0].UndoImport != 0 {
		t.Fatalf("expected undo_import=0, got %v", items[0].UndoImport)
	}
	if items[2].ToFault == nil || *items[2].ToFault != 4 || items[2].Total != 0 {
		t.Fatalf("unexpected redis group: %+v", items[2])
	}

	// 验证 JSON 序列化：null 输出为 null，0 输出为 0
	raw, err := json.Marshal(items[0])
	if err != nil {
		t.Fatalf("marshal failed: %v", err)
	}
	var m map[string]interface{}
	if err := json.Unmarshal(raw, &m); err != nil {
		t.Fatalf("unmarshal failed: %v", err)
	}
	if v, exists := m["import_resource"]; !exists || v != nil {
		t.Fatalf("expected json import_resource=null, got exists=%v val=%v", exists, v)
	}
	if v, ok := m["undo_import"].(float64); !ok || v != 0 {
		t.Fatalf("expected json undo_import=0, got %v", m["undo_import"])
	}
}

func TestQueryGroupedEventsNullDetection(t *testing.T) {
	db, mock := newMockGormDB(t)
	start := time.Date(2026, 11, 22, 0, 0, 0, 0, time.Local)
	end := time.Date(2026, 12, 22, 15, 0, 0, 0, time.Local)

	rows := sqlmock.NewRows([]string{"group_key", "event", "cnt"}).
		AddRow("tendbcluster", model.EventHcmReplenish, 5).
		AddRow("", model.EventImportResource, 2).
		AddRow(nil, model.EventToFault, 1)
	mock.ExpectQuery("SELECT rs_type AS group_key, event, COUNT\\(\\*\\) AS cnt FROM `tb_rp_event`").
		WillReturnRows(rows)

	counts, nullEvs, err := queryGroupedEvents(db, inventoryGroupBySpecs["resource_type"], &parsedInventoryFilter{}, start, end)
	if err != nil {
		t.Fatalf("queryGroupedEvents failed: %v", err)
	}
	if counts["mysql"][model.EventHcmReplenish] != 5 {
		t.Fatalf("expected tendbcluster normalized to mysql=5, got %+v", counts)
	}
	if counts["PUBLIC"][model.EventImportResource] != 2 {
		t.Fatalf("expected empty rs_type normalized to PUBLIC=2, got %+v", counts)
	}
	if !nullEvs[model.EventToFault] {
		t.Fatalf("expected to_fault marked as null event, got %+v", nullEvs)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatalf("sqlmock expectations failed: %v", err)
	}
}

func TestQueryInventoryOverviewSQLColumnMapping(t *testing.T) {
	db, mock := newMockGormDB(t)
	queryTime := time.Date(2026, 12, 22, 15, 0, 0, 0, time.Local)

	rows := sqlmock.NewRows([]string{"total", "unused", "idle_gt_30", "idle_gt_60", "idle_gt_90", "idle_gt_180"}).
		AddRow(120, 80, 40, 25, 10, 3)
	mock.ExpectQuery("SELECT COUNT\\(\\*\\) AS total").WillReturnRows(rows)

	got, err := queryInventoryOverview(db, &parsedInventoryFilter{}, queryTime)
	if err != nil {
		t.Fatalf("queryInventoryOverview SQL path failed: %v", err)
	}
	if got.Total != 120 || got.Unused != 80 || got.IdleGt30 != 40 || got.IdleGt60 != 25 || got.IdleGt90 != 10 || got.IdleGt180 != 3 {
		t.Fatalf("gorm column mapping mismatch: got %+v", got)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatalf("sqlmock expectations failed: %v", err)
	}
}

func TestQueryGroupedEventsPreservesNullOnSameDimensionFilter(t *testing.T) {
	db, mock := newMockGormDB(t)
	start := time.Date(2026, 11, 22, 0, 0, 0, 0, time.Local)
	end := time.Date(2026, 12, 22, 15, 0, 0, 0, time.Local)

	rows := sqlmock.NewRows([]string{"group_key", "event", "cnt"}).
		AddRow("上海", model.EventHcmRemove, 1).
		AddRow(nil, model.EventHcmRemove, 1)
	mock.ExpectQuery("SELECT city AS group_key, event, COUNT\\(\\*\\) AS cnt FROM `tb_rp_event` WHERE .*\\(city IN \\(\\?\\) OR city IS NULL\\)").
		WillReturnRows(rows)

	filter := &parsedInventoryFilter{
		raw:        InventoryFilterParam{City: StringList{"上海"}},
		realCities: []string{"上海"},
	}
	_, nullEvs, err := queryGroupedEvents(db, inventoryGroupBySpecs["city"], filter, start, end)
	if err != nil {
		t.Fatalf("queryGroupedEvents failed: %v", err)
	}
	if !nullEvs[model.EventHcmRemove] {
		t.Fatalf("expected hcm_remove marked null when city filter matches group_by=city, got %+v", nullEvs)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatalf("sqlmock expectations failed: %v", err)
	}
}
