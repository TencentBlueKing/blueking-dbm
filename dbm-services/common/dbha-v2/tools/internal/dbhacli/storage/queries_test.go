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

package storage

import (
	"context"
	"errors"
	"strings"
	"testing"
	"time"

	"gorm.io/driver/mysql"
	"gorm.io/gorm"
	gormlogger "gorm.io/gorm/logger"
)

// dryRunDB renders MySQL-dialect SQL without connecting to a server.
func dryRunDB(t *testing.T) *gorm.DB {
	t.Helper()

	db, err := gorm.Open(mysql.New(mysql.Config{
		DSN:                       "user:pass@tcp(127.0.0.1:3306)/dbha_data",
		SkipInitializeWithVersion: true,
	}), &gorm.Config{
		DryRun:               true,
		DisableAutomaticPing: true,
		Logger:               gormlogger.Default.LogMode(gormlogger.Silent),
	})
	if err != nil {
		t.Fatalf("open dry run db failed: %v", err)
	}

	return db
}

func render(t *testing.T, q *gorm.DB) (string, []any) {
	t.Helper()

	var rows []map[string]any
	stmt := q.Find(&rows).Statement

	return stmt.SQL.String(), stmt.Vars
}

func assertContains(t *testing.T, sql string, parts ...string) {
	t.Helper()

	for _, p := range parts {
		if !strings.Contains(sql, p) {
			t.Errorf("sql %q missing %q", sql, p)
		}
	}
}

func assertNotContains(t *testing.T, sql string, parts ...string) {
	t.Helper()

	for _, p := range parts {
		if strings.Contains(strings.ToUpper(sql), strings.ToUpper(p)) {
			t.Errorf("sql %q must not contain %q", sql, p)
		}
	}
}

func TestSwitchLogsQueryKeyset(t *testing.T) {
	t.Parallel()

	db := dryRunDB(t)
	cloud := 0

	sql, vars := render(t, SwitchLogsQuery(db, SwitchLogFilter{
		IP: "127.0.0.1", Port: 3306, BkBizID: 100, BkCloudID: &cloud,
	}, 500, 50))

	assertContains(t, sql, "db_ip = ? AND db_port = ?", "bk_biz_id = ?", "bk_cloud_id = ?", "id < ?",
		"ORDER BY id DESC", "LIMIT ?")
	assertNotContains(t, sql, "OFFSET", "COUNT(")

	if last := vars[len(vars)-1]; last != 51 {
		t.Errorf("limit var = %v, want limit+1 = 51", last)
	}
}

func TestSwitchLogsQueryFirstPage(t *testing.T) {
	t.Parallel()

	sql, _ := render(t, SwitchLogsQuery(dryRunDB(t), SwitchLogFilter{IP: "127.0.0.1", Port: 3306}, 0, 10))
	assertNotContains(t, sql, "id <", "bk_biz_id", "bk_cloud_id")
}

func TestInstanceStatusQuery(t *testing.T) {
	t.Parallel()

	db := dryRunDB(t)

	sql, _ := render(t, InstanceStatusQuery(db, StatusFilter{IP: "127.0.0.1", Port: 3306}))
	assertContains(t, sql, "t_dbha_status", "deleted_at IS NULL", "ORDER BY updated_at DESC",
		",updated_at FROM")
	assertNotContains(t, sql, ",host", ",data", "deleted_at,")

	raw, _ := render(t, InstanceStatusQuery(db, StatusFilter{IP: "127.0.0.1", Port: 3306, Raw: true,
		HarvestType: "heartbeat"}))
	assertContains(t, raw, ",updated_at,host,data FROM", "harvest_type = ?")
}

func TestLatestPerHarvestType(t *testing.T) {
	t.Parallel()

	now := time.Now()
	rows := []StatusRow{
		{HarvestType: "default", MachineID: "new", UpdatedAt: now},
		{HarvestType: "heartbeat", MachineID: "hb", UpdatedAt: now.Add(-time.Second)},
		{HarvestType: "default", MachineID: "old", UpdatedAt: now.Add(-time.Hour)},
	}

	got := latestPerHarvestType(rows)
	if len(got) != 2 || got[0].MachineID != "new" || got[1].MachineID != "hb" {
		t.Fatalf("latestPerHarvestType = %+v", got)
	}
}

func TestProbeVersionsQuery(t *testing.T) {
	t.Parallel()

	cloud := 1
	sql, _ := render(t, ProbeVersionsQuery(dryRunDB(t), ProbeVersionFilter{
		BkCloudID: &cloud, ActiveWithin: time.Hour, Version: "1.2.3", Now: time.Now(),
	}))

	assertContains(t, sql, "JSON_EXTRACT(probe, '$.version')", "probe IS NOT NULL AND deleted_at IS NULL",
		"bk_cloud_id = ?", "updated_at >= ?", "GROUP BY `version`", "COUNT(DISTINCT machine_id)")

	all, _ := render(t, ProbeVersionsQuery(dryRunDB(t), ProbeVersionFilter{Now: time.Now()}))
	assertNotContains(t, all, "updated_at >=", "bk_cloud_id =")
}

func TestProbeMachinesQueryKeyset(t *testing.T) {
	t.Parallel()

	sql, vars := render(t, ProbeMachinesQuery(dryRunDB(t), ProbeVersionFilter{Version: "1.2.3", Now: time.Now()},
		"m-100", 20))

	assertContains(t, sql, "machine_id > ?", "GROUP BY `machine_id`", "HAVING version = ?",
		"ORDER BY machine_id", "LIMIT ?")
	assertNotContains(t, sql, "OFFSET", "COUNT(*)")

	if last := vars[len(vars)-1]; last != 21 {
		t.Errorf("limit var = %v, want 21", last)
	}
}

func TestSummaryQueries(t *testing.T) {
	t.Parallel()

	f := SummaryFilter{ActiveWithin: 5 * time.Minute, SwitchWithin: 24 * time.Hour, Now: time.Now()}

	report, _ := render(t, ReportStatsQuery(dryRunDB(t), f))
	assertContains(t, report, "deleted_at IS NULL", "GROUP BY `db_type_name`", "updated_at >= ?")

	switches, vars := render(t, SwitchStatsQuery(dryRunDB(t), f))
	assertContains(t, switches, "t_db_switching_snapshot_log", "start_time >= ?",
		"(action IS NULL OR action != ?)", "GROUP BY `status`")

	if vars[len(vars)-1] != "notify" {
		t.Errorf("notify must be excluded, vars: %v", vars)
	}
}

func TestQueriesRunInTxRunner(t *testing.T) {
	t.Parallel()

	db := dryRunDB(t)
	store := NewWithDB(db, time.Second, nil)

	calls := 0
	store.SetTxRunner(func(ctx context.Context, fn func(tx *gorm.DB) error) error {
		calls++
		if _, ok := ctx.Deadline(); !ok {
			t.Error("query context must carry the storage timeout")
		}
		return fn(db.WithContext(ctx))
	})

	ctx := context.Background()
	if _, err := store.SwitchLogs(ctx, SwitchLogFilter{IP: "127.0.0.1", Port: 3306}, 0, 10); err != nil {
		t.Fatalf("SwitchLogs failed: %v", err)
	}
	if _, err := store.InstanceStatus(ctx, StatusFilter{IP: "127.0.0.1", Port: 3306}); err != nil {
		t.Fatalf("InstanceStatus failed: %v", err)
	}
	if _, err := store.ProbeVersions(ctx, ProbeVersionFilter{Now: time.Now()}); err != nil {
		t.Fatalf("ProbeVersions failed: %v", err)
	}
	if _, err := store.ProbeMachines(ctx, ProbeVersionFilter{Now: time.Now()}, "", 10); err != nil {
		t.Fatalf("ProbeMachines failed: %v", err)
	}
	if _, err := store.Summary(ctx, SummaryFilter{ActiveWithin: time.Minute, SwitchWithin: time.Hour,
		Now: time.Now()}); err != nil {
		t.Fatalf("Summary failed: %v", err)
	}

	if calls != 5 {
		t.Fatalf("tx runner calls = %d, want 5 (one read-only transaction per query)", calls)
	}
}

func TestQueryErrorIsSanitized(t *testing.T) {
	t.Parallel()

	store := NewWithDB(dryRunDB(t), time.Second, nil)
	store.SetTxRunner(func(context.Context, func(tx *gorm.DB) error) error {
		return errors.New("dial user:secret@tcp(127.0.0.1:3306)/dbha_data failed")
	})

	_, err := store.SwitchLogs(context.Background(), SwitchLogFilter{IP: "127.0.0.1", Port: 3306}, 0, 1)
	if err == nil || strings.Contains(err.Error(), "secret") {
		t.Fatalf("err: %v, want failure without credentials", err)
	}
}
