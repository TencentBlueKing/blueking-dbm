/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package applyv2

import (
	"errors"
	"reflect"
	"testing"

	"dbm-services/common/db-resource/internal/model"
	"dbm-services/common/db-resource/internal/svr/apply"

	"github.com/DATA-DOG/go-sqlmock"
	"gorm.io/driver/mysql"
	"gorm.io/gorm"
)

func setupMockModelDB(t *testing.T) sqlmock.Sqlmock {
	t.Helper()
	sqlDB, mock, err := sqlmock.New()
	if err != nil {
		t.Fatalf("failed to create sqlmock: %v", err)
	}
	gormDB, err := gorm.Open(mysql.New(mysql.Config{
		Conn:                      sqlDB,
		SkipInitializeWithVersion: true,
	}), &gorm.Config{})
	if err != nil {
		_ = sqlDB.Close()
		t.Fatalf("failed to open gorm db: %v", err)
	}
	prevDB := model.DB
	model.DB = &model.Database{Self: gormDB, SelfSqlDB: sqlDB}
	t.Cleanup(func() {
		model.DB = prevDB
		_ = sqlDB.Close()
	})
	return mock
}

// TestPickCheckV2_DryRunSpecialHostsAllExcluded 验证 dry_run 下指定 hosts 全部已被前序分组占用时，
// 不跌落全表漏斗，也不发多余 SQL，直接在 FailStagePickCheck 返回缺失 IP。
func TestPickCheckV2_DryRunSpecialHostsAllExcluded(t *testing.T) {
	mock := setupMockModelDB(t)

	detail := ObjectDetailV2{
		GroupMark: "g2",
		Count:     2,
		Hosts: apply.Hosts{
			{BkHostId: 101, IP: "127.0.0.1"},
			{BkHostId: 102, IP: "127.0.0.2"},
		},
	}
	used := map[int]struct{}{101: {}, 102: {}}

	err := pickCheckV2(1, "mysql", detail, AffinityDimensionCloud, used)
	if err == nil {
		t.Fatal("expected ResourceInsufficientError, got nil")
	}
	var insufficient *apply.ResourceInsufficientError
	if !errors.As(err, &insufficient) {
		t.Fatalf("expected ResourceInsufficientError, got %T: %v", err, err)
	}
	if insufficient.Evidence.Stage != apply.FailStagePickCheck {
		t.Fatalf("stage = %q, want %q", insufficient.Evidence.Stage, apply.FailStagePickCheck)
	}
	wantMissing := []string{"127.0.0.1", "127.0.0.2"}
	if !reflect.DeepEqual(insufficient.Evidence.MissingIps, wantMissing) {
		t.Fatalf("missing ips = %v, want %v", insufficient.Evidence.MissingIps, wantMissing)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatalf("unexpected sql executed: %v", err)
	}
}

// TestPickCheckV2_DryRunSpecialHostsPartiallyExcluded 验证 dry_run 下指定 hosts 部分被前序分组占用时，
// 即使剩余主机在 DB 中可用，也会在 FailStagePickCheck 拦截并准确报告被占用的 IP。
func TestPickCheckV2_DryRunSpecialHostsPartiallyExcluded(t *testing.T) {
	mock := setupMockModelDB(t)
	mock.ExpectQuery("SELECT bk_host_id FROM `tb_rp_detail`").
		WillReturnRows(sqlmock.NewRows([]string{"bk_host_id"}).AddRow(102))

	detail := ObjectDetailV2{
		BkCloudId: 0,
		GroupMark: "g2",
		Count:     2,
		Hosts: apply.Hosts{
			{BkHostId: 101, IP: "127.0.0.1"},
			{BkHostId: 102, IP: "127.0.0.2"},
		},
	}
	used := map[int]struct{}{101: {}}

	err := pickCheckV2(1, "mysql", detail, AffinityDimensionCloud, used)
	if err == nil {
		t.Fatal("expected ResourceInsufficientError, got nil")
	}
	var insufficient *apply.ResourceInsufficientError
	if !errors.As(err, &insufficient) {
		t.Fatalf("expected ResourceInsufficientError, got %T: %v", err, err)
	}
	if insufficient.Evidence.Stage != apply.FailStagePickCheck {
		t.Fatalf("stage = %q, want %q", insufficient.Evidence.Stage, apply.FailStagePickCheck)
	}
	wantMissing := []string{"127.0.0.1"}
	if !reflect.DeepEqual(insufficient.Evidence.MissingIps, wantMissing) {
		t.Fatalf("missing ips = %v, want %v", insufficient.Evidence.MissingIps, wantMissing)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatalf("unmet sql expectations: %v", err)
	}
}

// TestPickCheckV2_PrimaryDimensionFilterAndFastCount 验证：
// 1. SQL 包含主维非空过滤（bk_cloud_zone is not null and bk_cloud_zone != ”）；
// 2. 总数充足时只跑 1 次 COUNT(*) 即返回，不执行分步漏斗；
// 3. 总数不足时才采集完整 8 步漏斗并返回 FailStagePickCheck。
func TestPickCheckV2_PrimaryDimensionFilterAndFastCount(t *testing.T) {
	t.Run("sufficient skips funnel queries", func(t *testing.T) {
		mock := setupMockModelDB(t)
		mock.ExpectQuery("SELECT count\\(\\*\\) FROM `tb_rp_detail` WHERE .*bk_cloud_zone is not null and bk_cloud_zone != ''").
			WillReturnRows(sqlmock.NewRows([]string{"count(*)"}).AddRow(3))

		detail := ObjectDetailV2{
			GroupMark: "g1",
			Count:     2,
			Affinity:  apply.CROS_SUBZONE,
			LocationSpec: LocationSpecV2{
				BkCloudRegion: "ap-chongqing",
			},
		}
		if err := pickCheckV2(1, "mysql", detail, AffinityDimensionCloud, nil); err != nil {
			t.Fatalf("unexpected error: %v", err)
		}
		if err := mock.ExpectationsWereMet(); err != nil {
			t.Fatalf("unmet sql expectations: %v", err)
		}
	})

	t.Run("insufficient collects 8-stage funnel with non-empty sub_zone filter", func(t *testing.T) {
		mock := setupMockModelDB(t)
		// 第 1 次总计数发现只有 1 台（小于申请的 2 台），触发后续 8 步漏斗
		mock.ExpectQuery("SELECT count\\(\\*\\) FROM `tb_rp_detail` WHERE .*sub_zone is not null and sub_zone != ''").
			WillReturnRows(sqlmock.NewRows([]string{"count(*)"}).AddRow(1))
		stageCounts := []int64{10, 10, 10, 10, 10, 1, 1, 1}
		for _, c := range stageCounts {
			mock.ExpectQuery("SELECT count\\(\\*\\) FROM `tb_rp_detail`").
				WillReturnRows(sqlmock.NewRows([]string{"count(*)"}).AddRow(c))
		}

		detail := ObjectDetailV2{
			GroupMark: "g1",
			Count:     2,
			Affinity:  apply.CROS_SUBZONE,
			LocationSpec: LocationSpecV2{
				City: "chongqing",
			},
		}
		err := pickCheckV2(1, "mysql", detail, AffinityDimensionSubZone, nil)
		if err == nil {
			t.Fatal("expected ResourceInsufficientError, got nil")
		}
		var insufficient *apply.ResourceInsufficientError
		if !errors.As(err, &insufficient) {
			t.Fatalf("expected ResourceInsufficientError, got %T: %v", err, err)
		}
		if len(insufficient.Evidence.Funnel) != 8 {
			t.Fatalf("funnel len = %d, want 8", len(insufficient.Evidence.Funnel))
		}
		if insufficient.Evidence.Funnel[5].Name != "location" || insufficient.Evidence.Funnel[5].Count != 1 {
			t.Fatalf("location stage = %+v, want name=location count=1", insufficient.Evidence.Funnel[5])
		}
		if err := mock.ExpectationsWereMet(); err != nil {
			t.Fatalf("unmet sql expectations: %v", err)
		}
	})
}

// TestAdaptCandidatesToV1Format_EmptyDimensionConsistent 验证空维度默认按 bk_cloud_zone 处理，非法非空维度仍报错
func TestAdaptCandidatesToV1Format_EmptyDimensionConsistent(t *testing.T) {
	raw := []model.TbRpDetail{
		{BkHostID: 1, BkCloudZone: "ap-gz-1", SubZone: "old-sz", SubZoneID: "old-id"},
		{BkHostID: 2, BkCloudZone: "   ", SubZone: "old-sz", SubZoneID: "old-id"},
	}
	filtered := filterEmptyDimensionCandidates(raw, "")
	if len(filtered) != 1 || filtered[0].BkHostID != 1 {
		t.Fatalf("filterEmptyDimensionCandidates with empty dimension got %+v", filtered)
	}
	adapted, err := adaptCandidatesToV1Format(filtered, "")
	if err != nil {
		t.Fatalf("adaptCandidatesToV1Format with empty dimension unexpected error: %v", err)
	}
	if adapted[0].SubZone != "ap-gz-1" || adapted[0].SubZoneID != "ap-gz-1" {
		t.Fatalf("adapted fields = (%q, %q), want ap-gz-1", adapted[0].SubZone, adapted[0].SubZoneID)
	}
	if _, err := adaptCandidatesToV1Format(filtered, "rack_id"); err == nil {
		t.Fatal("expected error for unsupported dimension rack_id, got nil")
	}
}

// TestApplyGroupsInSameLocationV2_DryRunFailureSkipsRollback 验证 dry_run=true 同位置尝试失败时
// 不会执行数据库 UPDATE 回滚（避免无锁状态下误回滚并发请求的 Preselected 主机）。
func TestApplyGroupsInSameLocationV2_DryRunFailureSkipsRollback(t *testing.T) {
	mock := setupMockModelDB(t)

	// 第 1 组（指定主机 101）：pickCheck + queryCandidates 均成功
	mock.ExpectQuery("SELECT bk_host_id FROM `tb_rp_detail`").
		WillReturnRows(sqlmock.NewRows([]string{"bk_host_id"}).AddRow(101))
	mock.ExpectQuery("SELECT \\* FROM `tb_rp_detail`").
		WillReturnRows(sqlmock.NewRows([]string{"bk_host_id", "ip", "bk_cloud_zone", "rack_id"}).
			AddRow(101, "127.0.0.1", "ap-gz-1", "r1"))
	// 第 2 组（同样指定 101）：被 dryRunUsedHosts 拦截，直接失败且不发 UPDATE 回滚 SQL

	param := RequestInputParamV2{
		DryRun:               true,
		ForbizId:             1,
		ResourceType:         "mysql",
		GroupsInSameLocation: true,
		AffinityDimension:    AffinityDimensionCloud,
		Details: []ObjectDetailV2{
			{
				GroupMark: "g1",
				Count:     1,
				Affinity:  apply.SAME_SUBZONE,
				Hosts:     apply.Hosts{{BkHostId: 101, IP: "127.0.0.1"}},
				LocationSpec: LocationSpecV2{
					BkCloudRegion:   "ap-gz",
					BkCloudZoneList: []string{"ap-gz-1"},
				},
			},
			{
				GroupMark: "g2",
				Count:     1,
				Affinity:  apply.SAME_SUBZONE,
				Hosts:     apply.Hosts{{BkHostId: 101, IP: "127.0.0.1"}},
				LocationSpec: LocationSpecV2{
					BkCloudRegion:   "ap-gz",
					BkCloudZoneList: []string{"ap-gz-1"},
				},
			},
		},
	}

	_, err := applyGroupsInSameLocationV2(param)
	if err == nil {
		t.Fatal("expected error when second group fails in dry_run, got nil")
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatalf("unexpected sql executed (e.g. rollback UPDATE in dry_run): %v", err)
	}
}
