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
	assertContains(t, sql, "t_dbha_status", "deleted_at IS NULL", "ORDER BY updated_at DESC, machine_id DESC",
		",updated_at FROM")
	assertNotContains(t, sql, ",host", ",data", "deleted_at,")

	raw, _ := render(t, InstanceStatusQuery(db, StatusFilter{IP: "127.0.0.1", Port: 3306, Raw: true,
		HarvestType: "heartbeat"}))
	assertContains(t, raw, ",updated_at,host,data FROM", "harvest_type = ?")
	assertNotContains(t, sql, "bk_cloud_id =")

	cloud := 0
	withCloud, _ := render(t, InstanceStatusQuery(db, StatusFilter{IP: "127.0.0.1", Port: 3306, BkCloudID: &cloud}))
	assertContains(t, withCloud, "bk_cloud_id = ?")

	start := time.Date(2026, 1, 2, 0, 0, 0, 0, time.UTC)
	end := start.Add(time.Hour)
	ranged, vars := render(t, InstanceStatusQuery(db, StatusFilter{
		IP: "127.0.0.1", Port: 3306, Start: &start, End: &end, Like: "MySQL_1!%",
	}))
	assertContains(t, ranged, "report_timestamp >= ?", "report_timestamp < ?",
		"DATE_FORMAT(updated_at, '%Y-%m-%dT%H:%i:%s')", "CAST(report_timestamp AS CHAR)",
		"JSON_TYPE(event) = 'ARRAY'", "NULLIF(CAST(probe AS CHAR), 'null')",
		"(LOWER(CAST(bk_cloud_id AS CHAR)) LIKE ? ESCAPE '!'")
	assertNotContains(t, ranged, "DATE_FORMAT(updated_at, '%Y-%m-%dT%H:%i:%s+08:00')",
		"NULLIF(CAST(host AS CHAR), 'null')", "NULLIF(CAST(data AS CHAR), 'null')")
	rawLike, _ := render(t, InstanceStatusQuery(db, StatusFilter{
		IP: "127.0.0.1", Port: 3306, Raw: true, Like: "payload",
	}))
	assertContains(t, rawLike, "NULLIF(CAST(host AS CHAR), 'null')", "NULLIF(CAST(data AS CHAR), 'null')")
	if strings.Count(ranged, "db_ip = ?") != 1 || strings.Count(ranged, "db_port = ?") != 1 {
		t.Fatalf("precise status duplicated ip/port predicates: %s", ranged)
	}
	if got := vars[len(vars)-1]; got != "%mysql!_1!!!%%" {
		t.Fatalf("escaped like = %v, want %%mysql!_1!!!%%%%", got)
	}
}

func TestSwitchLogsQueryOptionalFilters(t *testing.T) {
	t.Parallel()

	db := dryRunDB(t)
	sql, _ := render(t, SwitchLogsQuery(db, SwitchLogFilter{}, 0, 10))
	assertContains(t, sql, "ORDER BY id DESC", "LIMIT ?")
	assertNotContains(t, sql, "db_ip =", "db_port =", "bk_cloud_id =", "bk_biz_id =", "switch_id =",
		"cluster_name =", "cluster_id =", "level =", "action_scope =", "created_time >=", "created_time <")

	ipOnly, _ := render(t, SwitchLogsQuery(db, SwitchLogFilter{IP: "127.0.0.1"}, 0, 10))
	assertContains(t, ipOnly, "db_ip = ?")
	assertNotContains(t, ipOnly, "db_port =", "bk_cloud_id =")

	cloud := 0
	scoped, _ := render(t, SwitchLogsQuery(db, SwitchLogFilter{BkCloudID: &cloud, SwitchID: "sw-1"}, 9, 10))
	assertContains(t, scoped, "bk_cloud_id = ?", "switch_id = ?", "id < ?")
}

func TestSwitchLogsQueryDimensions(t *testing.T) {
	t.Parallel()

	start := time.Date(2026, 1, 2, 0, 0, 0, 0, time.UTC)
	end := start.Add(24 * time.Hour)
	sql, vars := render(t, SwitchLogsQuery(dryRunDB(t), SwitchLogFilter{
		ClusterName: "demo", ClusterID: 9, Level: "error", ActionScope: "host", Start: &start, End: &end,
		Like: `Err!%_1\x`,
	}, 0, 10))
	assertContains(t, sql, "cluster_name = ?", "cluster_id = ?", "level = ?", "action_scope = ?",
		"created_time >= ?", "created_time < ?", "LOWER(CAST(id AS CHAR)) LIKE ? ESCAPE '!'",
		"LOWER(content) LIKE ? ESCAPE '!'", "LOWER(db_type_name) LIKE ? ESCAPE '!'",
		"DATE_FORMAT(created_time, '%Y-%m-%dT%H:%i:%s')")
	assertNotContains(t, sql, "+08:00")
	assertNotContains(t, sql, "switch_id =", "db_ip =")
	if got := vars[len(vars)-2]; got != `%err!!!%!_1\x%` {
		t.Fatalf("like bind var = %v, want %%err!!!%%!_1\\x%%", got)
	}
}

func TestStatusListQuery(t *testing.T) {
	t.Parallel()

	db := dryRunDB(t)
	start := time.Date(2026, 1, 2, 0, 0, 0, 0, time.UTC)
	end := start.Add(time.Hour)
	sql, _ := render(t, StatusListQuery(db, StatusFilter{
		IP: "127.0.0.1", Start: &start, End: &end, Like: "Master",
	}, nil, 10))
	assertContains(t, sql, "t_dbha_status", "deleted_at IS NULL", "db_ip = ?", "report_timestamp >= ?",
		"report_timestamp < ?",
		"DATE_FORMAT(DATE_ADD('1970-01-01 08:00:00', INTERVAL report_timestamp SECOND)",
		"DATE_FORMAT(updated_at, '%Y-%m-%dT%H:%i:%s')", "ORDER BY updated_at DESC, machine_id DESC")
	assertNotContains(t, sql, "db_port =", "bk_cloud_id =", "probe", "event", "`host`", "`data`",
		"CAST(report_timestamp AS CHAR)")

	cloud := 0
	key := &StatusListKey{MachineID: "m-1", IP: "127.0.0.1", Port: 3306, HarvestType: "default"}
	paged, _ := render(t, StatusListQuery(db, StatusFilter{BkCloudID: &cloud}, key, 10))
	assertContains(t, paged, "bk_cloud_id = ?",
		"(updated_at, machine_id, bk_cloud_id, db_ip, db_port, harvest_type) < (?, ?, ?, ?, ?, ?)")
	assertNotContains(t, paged, "probe", "event", "`host`", "`data`")
}

func TestSnapshotsQuery(t *testing.T) {
	t.Parallel()

	start := time.Date(2026, 1, 2, 0, 0, 0, 0, time.UTC)
	sql, _ := render(t, SnapshotsQuery(dryRunDB(t), SnapshotListFilter{Start: &start}, 40, 10))
	assertContains(t, sql, "t_db_switching_snapshot_log", "(action IS NULL OR action != ?)", "start_time > ?",
		"id < ?", "ORDER BY id DESC")
	assertNotContains(t, sql, "strategies", "origin_instances", "OFFSET", "COUNT(")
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

	sameTime := time.Date(2026, 1, 2, 10, 20, 30, 0, time.UTC)
	across := latestPerHarvestType([]StatusRow{
		{BkCloudID: 1, HarvestType: "default", MachineID: "m-a", DbIp: "127.0.0.1", DbPort: 3306, UpdatedAt: sameTime},
		{BkCloudID: 2, HarvestType: "default", MachineID: "m-b", DbIp: "127.0.0.1", DbPort: 3306, UpdatedAt: sameTime},
		{BkCloudID: 1, HarvestType: "default", MachineID: "m-c", DbIp: "127.0.0.1", DbPort: 3306, UpdatedAt: sameTime},
		{BkCloudID: 0, HarvestType: "default", MachineID: "m-d", DbIp: "127.0.0.1", DbPort: 3306,
			UpdatedAt: sameTime.Add(-time.Second)},
		{BkCloudID: 0, HarvestType: "default", MachineID: "m-e", DbIp: "127.0.0.1", DbPort: 3306, UpdatedAt: sameTime},
	})
	if len(across) != 3 || across[0].MachineID != "m-e" || across[1].MachineID != "m-c" || across[2].MachineID != "m-b" {
		t.Fatalf("cloud rows = %+v", across)
	}
}

func TestProbeVersionsQuery(t *testing.T) {
	t.Parallel()

	cloud := 1
	sql, _ := render(t, ProbeVersionsQuery(dryRunDB(t), ProbeVersionFilter{
		BkCloudID: &cloud, ActiveWithin: time.Hour, Version: "1.2.3", Now: time.Now(),
	}))

	assertContains(t, sql, "JSON_EXTRACT(probe, '$.version')", "probe IS NOT NULL AND deleted_at IS NULL",
		"bk_cloud_id = ?", "report_timestamp >= ?", "GROUP BY `version`", "COUNT(DISTINCT machine_id)")
	assertNotContains(t, sql, "db_ip =")

	all, _ := render(t, ProbeVersionsQuery(dryRunDB(t), ProbeVersionFilter{Now: time.Now()}))
	assertNotContains(t, all, "report_timestamp >=", "bk_cloud_id =", "db_ip =")

	byIP, _ := render(t, ProbeVersionsQuery(dryRunDB(t), ProbeVersionFilter{IP: "127.0.0.1", Now: time.Now()}))
	assertContains(t, byIP, "db_ip = ?")

	start := time.Date(2026, 1, 2, 0, 0, 0, 0, time.UTC)
	end := start.Add(2 * time.Hour)
	now := start.Add(48 * time.Hour)
	ranged, vars := render(t, ProbeVersionsQuery(dryRunDB(t), ProbeVersionFilter{
		ActiveWithin: time.Hour, Start: &start, End: &end, Like: "UNKNOWN", Now: now,
	}))
	where, having := sqlClauses(ranged)
	assertContains(t, where, "report_timestamp >= ?", "report_timestamp < ?")
	assertNotContains(t, where, "LIKE")
	assertContains(t, having, "LOWER(version) LIKE ? ESCAPE '!'", "CAST(COUNT(DISTINCT machine_id) AS CHAR)",
		"MAX(report_timestamp)")
	assertNotContains(t, having, "ips", "JSON_EXTRACT", "LOWER(db_ip)")
	if strings.Count(ranged, "report_timestamp >= ?") != 1 || vars[0] != start.Unix() || vars[1] != end.Unix() {
		t.Fatalf("range must replace ActiveWithin, sql: %s, vars: %v", ranged, vars)
	}

	kept, _ := render(t, ProbeVersionsQuery(dryRunDB(t), ProbeVersionFilter{
		ActiveWithin: time.Hour, Like: "1.2", Now: now,
	}))
	assertContains(t, kept, "report_timestamp >= ?")

	bothSQL, _ := render(t, ProbeVersionsQuery(dryRunDB(t), ProbeVersionFilter{
		Version: "1.2.3", Like: "1.2", Now: now,
	}))
	bothWhere, bothHaving := sqlClauses(bothSQL)
	assertContains(t, bothWhere, versionExpr+" = ?")
	assertContains(t, bothHaving, "LOWER(version) LIKE ? ESCAPE '!'")
	assertNotContains(t, bothHaving, "JSON_EXTRACT", versionExpr)
}

func TestProbeMachinesQueryKeyset(t *testing.T) {
	t.Parallel()

	sql, vars := render(t, ProbeMachinesQuery(dryRunDB(t), ProbeVersionFilter{Version: "1.2.3", Now: time.Now()},
		"m-100", 20))

	assertContains(t, sql, "machine_id > ?", "GROUP BY `machine_id`", "HAVING version = ?",
		"ORDER BY machine_id", "LIMIT ?")
	assertNotContains(t, sql, "OFFSET", "COUNT(*)", "db_ip =", "LIKE")

	listed, _ := render(t, ProbeMachinesQuery(dryRunDB(t), ProbeVersionFilter{
		Version: "1.2.3", Like: "127.0.0.1", Now: time.Now(),
	}, "", 10))
	listWhere, listHaving := sqlClauses(listed)
	assertContains(t, listHaving, "version = ? AND (", "MAX("+versionExpr+")", "GROUP_CONCAT(DISTINCT db_ip",
		"GROUP_CONCAT(DISTINCT bk_cloud_id", "db_type_name", "$.uptime")
	assertNotContains(t, listHaving, "LOWER(version)", " ips")
	assertNotContains(t, listWhere, "LIKE")

	byIP, _ := render(t, ProbeMachinesQuery(dryRunDB(t), ProbeVersionFilter{IP: "127.0.0.1", Now: time.Now()},
		"", 10))
	assertContains(t, byIP, "db_ip = ?", "GROUP_CONCAT(DISTINCT db_ip")

	if last := vars[len(vars)-1]; last != 21 {
		t.Errorf("limit var = %v, want 21", last)
	}
}

func TestFormatProbeIPs(t *testing.T) {
	t.Parallel()

	for _, tc := range []struct {
		raw, want string
	}{
		{raw: "", want: ""},
		{raw: "null", want: ""},
		{raw: `[]`, want: ""},
		{raw: `["127.0.0.1"]`, want: "127.0.0.1"},
		{raw: `["::1", "127.0.0.1", "127.0.0.1", ""]`, want: "127.0.0.1,::1"},
		{raw: "127.0.0.1", want: "127.0.0.1"},
	} {
		if got := formatProbeIPs(tc.raw); got != tc.want {
			t.Errorf("formatProbeIPs(%q) = %q, want %q", tc.raw, got, tc.want)
		}
	}
}

func TestSummaryQueries(t *testing.T) {
	t.Parallel()

	f := SummaryFilter{ActiveWithin: 5 * time.Minute, SwitchWithin: 24 * time.Hour, Now: time.Now()}

	report, _ := render(t, ReportStatsQuery(dryRunDB(t), f))
	assertContains(t, report, "deleted_at IS NULL", "GROUP BY `db_type_name`", "report_timestamp >= ?")

	switches, vars := render(t, SwitchStatsQuery(dryRunDB(t), f))
	assertContains(t, switches, "t_db_switching_snapshot_log", "start_time >= ?",
		"(action IS NULL OR action != ?)", "GROUP BY `status`")

	if vars[len(vars)-1] != "notify" {
		t.Errorf("notify must be excluded, vars: %v", vars)
	}

	start := time.Date(2026, 1, 2, 0, 0, 0, 0, time.UTC)
	end := start.Add(6 * time.Hour)
	ranged := SummaryFilter{
		ActiveWithin: 5 * time.Minute, SwitchWithin: 24 * time.Hour,
		Start: &start, End: &end, Now: start.Add(72 * time.Hour),
	}
	repRange, repVars := render(t, ReportStatsQuery(dryRunDB(t), ranged))
	assertContains(t, repRange, "CASE WHEN report_timestamp >= ? AND report_timestamp < ? THEN")
	if len(repVars) != 2 || repVars[0] != start.Unix() || repVars[1] != end.Unix() {
		t.Fatalf("report range vars = %v, want [%v %v]", repVars, start, end)
	}

	endOnly, endVars := render(t, ReportStatsQuery(dryRunDB(t), SummaryFilter{
		ActiveWithin: 5 * time.Minute, End: &end, Now: start,
	}))
	assertContains(t, endOnly, "CASE WHEN report_timestamp < ? THEN")
	assertNotContains(t, endOnly, "report_timestamp >=")
	if len(endVars) != 1 || endVars[0] != end.Unix() {
		t.Fatalf("end-only report vars = %v", endVars)
	}

	swRange, swVars := render(t, SwitchStatsQuery(dryRunDB(t), ranged))
	assertContains(t, swRange, "start_time >= ?", "start_time < ?")
	assertNotContains(t, swRange, "finished_time")
	if len(swVars) != 3 || swVars[0] != start || swVars[1] != end || swVars[2] != "notify" {
		t.Fatalf("switch range vars = %v", swVars)
	}
}

func TestFilterTimesPreserveLocation(t *testing.T) {
	t.Parallel()

	loc := time.FixedZone("CST", 8*60*60)
	startLocal := time.Date(2026, 1, 2, 21, 0, 0, 0, loc)
	endLocal := startLocal.Add(2 * time.Hour)

	_, statusVars := render(t, StatusListQuery(dryRunDB(t), StatusFilter{
		Start: &startLocal, End: &endLocal,
	}, nil, 10))
	if got := statusVars[0].(int64); got != startLocal.Unix() {
		t.Fatalf("status start var = %v, want %v", got, startLocal.Unix())
	}
	if got := statusVars[1].(int64); got != endLocal.Unix() {
		t.Fatalf("status end var = %v, want %v", got, endLocal.Unix())
	}

	_, switchVars := render(t, SwitchLogsQuery(dryRunDB(t), SwitchLogFilter{
		Start: &startLocal, End: &endLocal,
	}, 0, 10))
	if got := switchVars[0].(time.Time); !got.Equal(startLocal) || got.Location().String() != loc.String() {
		t.Fatalf("switch start var = %v, want %v in %s", got, startLocal, loc)
	}
	if got := switchVars[1].(time.Time); !got.Equal(endLocal) || got.Location().String() != loc.String() {
		t.Fatalf("switch end var = %v, want %v in %s", got, endLocal, loc)
	}
}

func TestApplyLikeRejectsNonWhitelistedExpression(t *testing.T) {
	t.Parallel()

	db := dryRunDB(t).Table("t_dbha_status")
	rejected := []struct {
		name string
		q    *gorm.DB
	}{
		{name: "where unknown", q: applyLike(db, "mysql", "db_ip; DROP TABLE t_dbha_status")},
		{name: "where aggregate", q: applyLike(db, "mysql", machineCountExpr)},
		{name: "where version alias", q: applyLike(db, "mysql", "version")},
		{name: "list having version alias", q: applyLikeHaving(db, listHavingLike, "mysql", "version")},
	}
	for _, tc := range rejected {
		if tc.q.Error == nil || !strings.Contains(tc.q.Error.Error(), "unsupported like expression") {
			t.Errorf("%s: q.Error = %v, want whitelist rejection", tc.name, tc.q.Error)
		}
	}
}

func sqlClauses(sql string) (string, string) {
	return clauseBetween(sql, " WHERE ", " GROUP BY "), clauseBetween(sql, " HAVING ", " ORDER BY ")
}

func clauseBetween(sql, start, end string) string {
	idx := strings.Index(sql, start)
	if idx < 0 {
		return ""
	}

	rest := sql[idx+len(start):]
	if j := strings.LastIndex(rest, end); j >= 0 {
		return rest[:j]
	}

	return rest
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
