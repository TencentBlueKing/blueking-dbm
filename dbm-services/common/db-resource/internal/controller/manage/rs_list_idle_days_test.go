/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package manage

import (
	"strings"
	"testing"
	"time"

	"github.com/DATA-DOG/go-sqlmock"
	"gorm.io/driver/mysql"
	"gorm.io/gorm"
)

func intPtr(v int) *int {
	return &v
}

func newDryRunDB(t *testing.T) *gorm.DB {
	t.Helper()
	sqlDB, _, err := sqlmock.New()
	if err != nil {
		t.Fatalf("failed to create sqlmock: %v", err)
	}
	t.Cleanup(func() { _ = sqlDB.Close() })

	db, err := gorm.Open(mysql.New(mysql.Config{
		Conn:                      sqlDB,
		SkipInitializeWithVersion: true,
	}), &gorm.Config{DryRun: true})
	if err != nil {
		t.Fatalf("failed to open gorm db: %v", err)
	}
	return db
}

func TestParamCheckIdleDays(t *testing.T) {
	p0 := MachineResourceGetterInputParam{}
	if err := p0.paramCheck(); err != nil {
		t.Fatalf("nil idle_days should pass: %v", err)
	}
	p30 := MachineResourceGetterInputParam{IdleDays: intPtr(30)}
	if err := p30.paramCheck(); err != nil {
		t.Fatalf("positive idle_days should pass: %v", err)
	}
	for _, invalid := range []int{0, -1, -30} {
		param := MachineResourceGetterInputParam{IdleDays: intPtr(invalid)}
		if err := param.paramCheck(); err == nil {
			t.Fatalf("idle_days=%d should fail", invalid)
		}
	}
}

func TestQueryBsIdleDays(t *testing.T) {
	t.Run("without idle_days", func(t *testing.T) {
		db := newDryRunDB(t).Table("tb_rp_detail")
		param := MachineResourceGetterInputParam{}
		if err := param.queryBs(db); err != nil {
			t.Fatalf("queryBs failed: %v", err)
		}
		stmt := db.Find(&[]struct{}{}).Statement
		sql := stmt.SQL.String()
		if strings.Contains(sql, "create_time IS NOT NULL") {
			t.Fatalf("unexpected idle_days filter in sql: %s", sql)
		}
	})

	t.Run("with idle_days and independent status", func(t *testing.T) {
		before := time.Now()
		db := newDryRunDB(t).Table("tb_rp_detail")
		param := MachineResourceGetterInputParam{
			IdleDays: intPtr(30),
		}
		if err := param.queryBs(db); err != nil {
			t.Fatalf("queryBs failed: %v", err)
		}
		after := time.Now()

		stmt := db.Find(&[]struct{}{}).Statement
		sql := stmt.SQL.String()
		if !strings.Contains(sql, "create_time IS NOT NULL AND create_time > ? AND create_time < ?") {
			t.Fatalf("missing idle_days condition in sql: %s", sql)
		}
		if strings.Contains(sql, "status") {
			t.Fatalf("idle_days should not implicitly bind status: %s", sql)
		}
		if len(stmt.Vars) != 2 {
			t.Fatalf("expected 2 vars, got %d (%v)", len(stmt.Vars), stmt.Vars)
		}
		if stmt.Vars[0] != "1970-01-02 00:00:00" {
			t.Fatalf("unexpected min time bound: %v", stmt.Vars[0])
		}
		cutoff, ok := stmt.Vars[1].(time.Time)
		if !ok {
			t.Fatalf("expected time.Time cutoff, got %T", stmt.Vars[1])
		}
		expectedMin := before.AddDate(0, 0, -30).Add(-time.Second)
		expectedMax := after.AddDate(0, 0, -30).Add(time.Second)
		if cutoff.Before(expectedMin) || cutoff.After(expectedMax) {
			t.Fatalf("cutoff %v out of expected range [%v, %v]", cutoff, expectedMin, expectedMax)
		}
	})
}
