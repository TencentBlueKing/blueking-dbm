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
	"crypto/rand"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"strconv"
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"

	gormmysql "gorm.io/driver/mysql"
	"gorm.io/gorm"
	gormlogger "gorm.io/gorm/logger"
)

const (
	mysqlTestDBPrefix    = "dbhacliit"
	mysqlTestMachinePref = "dbhacli_mysql_test_"
	mysqlTestSwitchID    = "dbhacli_mysql_sw_1"
	mysqlTestCloudID     = 880042
	mysqlTestIP          = "127.0.0.1"
	mysqlTestPort1       = 43306
	mysqlTestPort2       = 43308
	mysqlTestUnixSec1    = uint64(1767225600) // 2026-01-01T08:00:00+08:00
	mysqlTestUnixSec2    = uint64(1767312000) // 2026-01-02T08:00:00+08:00
	mysqlTestDisplay1    = "2026-01-01T08:00:00+08:00"
	mysqlTestDisplay2    = "2026-01-02T08:00:00+08:00"
)

// mysqlSchemaAdmin is the narrow admin connection used to create and drop one test database.
type mysqlSchemaAdmin interface {
	Exec(query string, args ...any) error
	HasSchema(name string) (bool, error)
	Close() error
}

type sqlSchemaAdmin struct {
	*sql.DB
}

func (a sqlSchemaAdmin) Exec(query string, args ...any) error {
	_, err := a.DB.Exec(query, args...)

	return err
}

func (a sqlSchemaAdmin) HasSchema(name string) (bool, error) {
	var n int
	err := a.QueryRow(
		"SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = ?", name).Scan(&n)

	return n == 1, err
}

type fakeMySQLAdmin struct {
	stmts      []string
	createErr  error
	confirm    bool
	confirmErr error
	dropErr    error
	closeErr   error
}

func (f *fakeMySQLAdmin) Close() error {
	f.stmts = append(f.stmts, "admin close")
	return f.closeErr
}

func (f *fakeMySQLAdmin) Exec(query string, _ ...any) error {
	f.stmts = append(f.stmts, query)
	if strings.HasPrefix(query, "CREATE") && f.createErr != nil {
		return f.createErr
	}
	if strings.HasPrefix(query, "DROP") && f.dropErr != nil {
		return f.dropErr
	}

	return nil
}

func (f *fakeMySQLAdmin) HasSchema(string) (bool, error) {
	return f.confirm, f.confirmErr
}

func (f *fakeMySQLAdmin) dropped() []string {
	var out []string
	for _, stmt := range f.stmts {
		if strings.HasPrefix(stmt, "DROP") {
			out = append(out, stmt)
		}
	}

	return out
}

func TestMySQLTestDatabaseNamesStayIsolated(t *testing.T) {
	t.Setenv("DB_TEST_DB", "test_dbha_data")
	t.Setenv("DB_TEST_DSN", "unused")

	first, err := mysqlTestDatabaseName()
	if err != nil {
		t.Fatalf("name failed, errmsg: %s", err)
	}
	second, err := mysqlTestDatabaseName()
	if err != nil {
		t.Fatalf("second name failed, errmsg: %s", err)
	}
	if first == second || first == "test_dbha_data" || strings.Contains(first, "_") {
		t.Fatalf("names = %s %s", first, second)
	}

	for _, name := range []string{"test_dbha_data", "dbhacliit", "DBHACLIIT0123abcd", "dbhacliit0123_bcd"} {
		if err := validateMySQLTestDatabase(name); err == nil {
			t.Fatalf("name %s must be rejected", name)
		}
	}

	admin := &fakeMySQLAdmin{confirm: true}
	if err := createOwnedMySQLDatabase(admin, first); err != nil {
		t.Fatalf("create failed, errmsg: %s", err)
	}
	if len(admin.stmts) != 1 || strings.Contains(admin.stmts[0], "IF NOT EXISTS") ||
		!strings.Contains(admin.stmts[0], quoteMySQLIdent(first)) {
		t.Fatalf("create sql = %v", admin.stmts)
	}
}

func TestCreateOwnedMySQLDatabaseDoesNotDrop(t *testing.T) {
	t.Parallel()

	name, err := mysqlTestDatabaseName()
	if err != nil {
		t.Fatalf("name failed, errmsg: %s", err)
	}

	denied := &fakeMySQLAdmin{createErr: fmt.Errorf("denied")}
	if err := createOwnedMySQLDatabase(denied, name); err == nil || len(denied.dropped()) != 0 {
		t.Fatalf("create err: %v, dropped: %v", err, denied.dropped())
	}

	unclear := &fakeMySQLAdmin{}
	if err := createOwnedMySQLDatabase(unclear, name); err == nil ||
		!strings.Contains(err.Error(), "not confirmed") || len(unclear.dropped()) != 0 {
		t.Fatalf("unconfirmed err: %v, stmts: %v", err, unclear.stmts)
	}

	if err := createOwnedMySQLDatabase(&fakeMySQLAdmin{}, "test_dbha_data"); err == nil {
		t.Fatal("external database name must be rejected before create")
	}
}

func TestMySQLGate(t *testing.T) {
	for _, tc := range []struct {
		enable, skip string
		want         bool
	}{{"", "", false}, {"0", "", false}, {"1", "1", false}, {"1", "", true}} {
		t.Setenv("DB_TEST_MYSQL", tc.enable)
		t.Setenv("DB_TEST_SKIP_MYSQL", tc.skip)
		if mysqlTestEnabled() != tc.want {
			t.Fatalf("unexpected gate: %+v", tc)
		}
	}
	t.Setenv("DB_TEST_IP", "localhost")
	host, _, _, _ := mysqlTestConn(t)
	if host != mysqlTestIP {
		t.Fatalf("unresolved host: %s", host)
	}
}

func TestMySQLCleanupDropsOnlyCreatedDatabase(t *testing.T) {
	t.Setenv("DB_TEST_DB", "test_dbha_data")
	for _, stage := range []string{"create", "missing", "confirm", "connect", "migrate", "assert", "cleanup", "ok"} {
		t.Run(stage, func(t *testing.T) {
			fail := func(step string) error {
				if stage == step {
					return errors.New(step)
				}
				return nil
			}
			admin := &fakeMySQLAdmin{confirm: stage != "missing", createErr: fail("create"), confirmErr: fail("confirm")}
			var cleanups []func()
			var reported []error
			hooks := mysqlTestHooks{
				register: func(fn func()) { cleanups = append(cleanups, fn) },
				report:   func(err error) { reported = append(reported, err) },
				open: func(name string) (*gorm.DB, func() error, error) {
					admin.stmts = append(admin.stmts, "connect")
					if stage == "connect" {
						return nil, nil, fail("connect")
					}
					return nil, func() error {
						admin.stmts = append(admin.stmts, "test close")
						return fail("cleanup")
					}, nil
				},
				migrate: func(*gorm.DB) error {
					admin.stmts = append(admin.stmts, "migrate")
					return fail("migrate")
				},
			}
			if stage == "cleanup" {
				admin.dropErr, admin.closeErr = errors.New("drop"), errors.New("close")
			}
			name, _, err := hooks.setup(admin)
			want := "CREATE DATABASE " + quoteMySQLIdent(name) + " CHARACTER SET utf8mb4"
			if err == nil {
				admin.stmts = append(admin.stmts, "assert")
				err = fail("assert")
			}
			if (err == nil) != (stage == "ok" || stage == "cleanup") {
				t.Fatalf("unexpected stage result: %v", err)
			}
			for i := len(cleanups) - 1; i >= 0; i-- {
				cleanups[i]()
			}
			switch stage {
			case "create", "missing", "confirm":
				if !strings.Contains(err.Error(), name) {
					t.Fatalf("missing database name: %s", err)
				}
			default:
				want += ",connect"
				if stage != "connect" {
					want += ",migrate"
					if stage != "migrate" {
						want += ",assert"
					}
					want += ",test close"
				}
				want += ",DROP DATABASE " + quoteMySQLIdent(name)
			}
			if strings.Join(admin.stmts, ",") != want+",admin close" {
				t.Fatalf("unexpected lifecycle: %v", admin.stmts)
			}
			if (stage == "cleanup" && len(reported) != 3) || (stage != "cleanup" && len(reported) != 0) {
				t.Fatalf("cleanup errors: %v", reported)
			}
		})
	}
}

func TestDropOwnedMySQLDatabaseReportsError(t *testing.T) {
	t.Parallel()

	name, err := mysqlTestDatabaseName()
	if err != nil {
		t.Fatalf("name failed, errmsg: %s", err)
	}
	admin := &fakeMySQLAdmin{dropErr: fmt.Errorf("busy")}
	if err := dropOwnedMySQLDatabase(admin, name); err == nil || !strings.Contains(err.Error(), "busy") {
		t.Fatalf("drop err: %v", err)
	}
	if len(admin.dropped()) != 1 || strings.Contains(admin.dropped()[0], "IF EXISTS") {
		t.Fatalf("drop sql = %v", admin.stmts)
	}
}

func TestMySQLTestHostMustBeLoopback(t *testing.T) {
	t.Parallel()

	for _, host := range []string{"127.0.0.1", "::1", "localhost"} {
		if !isMySQLTestLoopback(host) {
			t.Fatalf("%s must be accepted", host)
		}
	}
	for _, host := range []string{"", "db.example", "localhost.example"} {
		if isMySQLTestLoopback(host) {
			t.Fatalf("%s must be rejected", host)
		}
	}
}

func TestConcurrentMySQLCleanupOwnership(t *testing.T) {
	var names [2]string
	var admins [2]fakeMySQLAdmin
	for i := range admins {
		admins[i].confirm = true
	}
	setup := func(t *testing.T, i int) error {
		hooks := mysqlTestHooks{
			register: t.Cleanup,
			report:   func(err error) { t.Error(err) },
			open: func(string) (*gorm.DB, func() error, error) {
				return nil, func() error { return nil }, nil
			},
			migrate: func(*gorm.DB) error { return nil },
		}
		name, _, err := hooks.setup(&admins[i])
		names[i] = name
		return err
	}
	t.Run("overlap", func(outer *testing.T) {
		outer.Run("first", func(inner *testing.T) {
			done := make(chan error, 1)
			go func() { done <- setup(outer, 1) }()
			if err := errors.Join(setup(inner, 0), <-done); err != nil {
				inner.Fatal(err)
			}
		})
		if names[0] == names[1] || len(admins[0].dropped()) != 1 || len(admins[1].dropped()) != 0 {
			outer.Fatalf("unexpected ownership: %v", names)
		}
	})
	for i, admin := range admins {
		if drops := admin.dropped(); len(drops) != 1 || drops[0] != "DROP DATABASE "+quoteMySQLIdent(names[i]) {
			t.Fatalf("unexpected cleanup: %v", drops)
		}
	}
}

func TestQueriesAgainstMySQL(t *testing.T) {
	if !mysqlTestEnabled() {
		t.Skip("requires DB_TEST_MYSQL=1 and unset DB_TEST_SKIP_MYSQL")
	}
	host, port, user, password := mysqlTestConn(t)
	observer := mustMySQLAdmin(t, user, password, host, port)
	defer func() {
		if err := observer.Close(); err != nil {
			t.Errorf("close observer failed, errmsg: %s", err)
		}
	}()
	var first, second string
	t.Run("overlapping databases", func(t *testing.T) {
		var survivor *gorm.DB
		t.Run("first database", func(inner *testing.T) {
			a := mustMySQLAdmin(inner, user, password, host, port)
			b, openErr := openMySQLAdmin(user, password, host, port)
			if openErr != nil {
				inner.Fatalf("connect mysql failed, errmsg: %s", errors.Join(openErr, a.Close()))
			}
			done := make(chan struct{})
			var otherErr error
			go func() {
				defer close(done)
				second, survivor, otherErr = realMySQLHooks(t, host, port, user, password).setup(sqlSchemaAdmin{b})
			}()
			name, db, err := realMySQLHooks(inner, host, port, user, password).setup(sqlSchemaAdmin{a})
			first = name
			<-done
			if err != nil || otherErr != nil {
				inner.Fatalf("isolated setup failed, errmsg: %s", errors.Join(err, otherErr))
			}
			if first == second {
				inner.Fatal("duplicate database names")
			}
			seedMySQLQueryFixtures(inner, survivor)
			seedMySQLQueryFixtures(inner, db)
			checkMySQLQueries(inner, db)
		})
		if t.Failed() {
			return
		}
		assertMySQLDatabaseAbsent(t, observer, first)
		checkMySQLQueries(t, survivor)
	})
	if !t.Failed() {
		assertMySQLDatabaseAbsent(t, observer, second)
	}
}

func assertMySQLDatabaseAbsent(t *testing.T, observer *sql.DB, name string) {
	t.Helper()
	present, err := (sqlSchemaAdmin{observer}).HasSchema(name)
	if err != nil {
		t.Fatalf("database cleanup not confirmed, name: %s, errmsg: %s", name, err)
	}
	if present {
		t.Fatalf("database still present, name: %s", name)
	}
}

func checkMySQLQueries(t *testing.T, gdb *gorm.DB) {
	seedMySQLQueryFixtures(t, gdb)
	store := NewWithDB(gdb, 5*time.Second, nil)
	ctx := context.Background()
	cloud := mysqlTestCloudID

	assertStatusQueriesMySQL(t, ctx, gdb, store, &cloud)
	assertProbeQueriesMySQL(t, ctx, store, &cloud)
	assertSwitchLogsQueryMySQL(t, ctx, store)
}

func assertStatusQueriesMySQL(t *testing.T, ctx context.Context, gdb *gorm.DB, store *Store, cloud *int) {
	t.Helper()

	assertMySQLLikeFixtureHasNoNine(t)
	byDisplay, err := store.StatusList(ctx, StatusFilter{BkCloudID: cloud, Like: mysqlTestDisplay1}, nil, 10)
	if err != nil || len(byDisplay) != 1 || byDisplay[0].DbPort != mysqlTestPort1 {
		t.Fatalf("status list display time = %+v, errmsg: %s", byDisplay, err)
	}
	otherDisplay, err := store.StatusList(ctx, StatusFilter{BkCloudID: cloud, Like: mysqlTestDisplay2}, nil, 10)
	if err != nil || len(otherDisplay) != 1 || otherDisplay[0].DbPort != mysqlTestPort2 {
		t.Fatalf("second display time = %+v, errmsg: %s", otherDisplay, err)
	}

	for _, hidden := range []string{"v2.4.6-rc1", strconv.FormatUint(mysqlTestUnixSec1, 10),
		strconv.FormatUint(mysqlTestUnixSec2, 10)} {
		rows, qErr := store.StatusList(ctx, StatusFilter{BkCloudID: cloud, Like: hidden}, nil, 10)
		if qErr != nil || len(rows) != 0 {
			t.Fatalf("status list must not match %q: rows=%+v, errmsg: %s", hidden, rows, qErr)
		}
	}

	nullLike, err := store.InstanceStatus(ctx, StatusFilter{
		BkCloudID: cloud, IP: mysqlTestIP, Port: mysqlTestPort1, Like: "null",
	})
	if err != nil || len(nullLike) != 0 {
		t.Fatalf("json scalar null must not match --like null: %+v, errmsg: %s", nullLike, err)
	}

	noRaw, err := store.InstanceStatus(ctx, StatusFilter{
		BkCloudID: cloud, IP: mysqlTestIP, Port: mysqlTestPort1, Like: "rawmarker",
	})
	if err != nil || len(noRaw) != 0 {
		t.Fatalf("data json must not match without --raw: %+v, errmsg: %s", noRaw, err)
	}

	withRaw, err := store.InstanceStatus(ctx, StatusFilter{
		BkCloudID: cloud, IP: mysqlTestIP, Port: mysqlTestPort1, Raw: true, Like: "RAWMARKER",
	})
	if err != nil || len(withRaw) != 1 {
		t.Fatalf("data json must match with --raw: %+v, errmsg: %s", withRaw, err)
	}

	nineEvents, err := store.InstanceStatus(ctx, StatusFilter{
		BkCloudID: cloud, IP: mysqlTestIP, Port: mysqlTestPort2, Like: "9",
	})
	if err != nil || len(nineEvents) != 1 || nineEvents[0].DbPort != mysqlTestPort2 {
		t.Fatalf("array event count 9 must match only the target port: %+v, errmsg: %s", nineEvents, err)
	}

	if err := setMySQLEventCount(gdb, mysqlTestMachinePref+"2", 8); err != nil {
		t.Fatalf("set eight events failed, errmsg: %s", err)
	}
	eightEvents, err := store.InstanceStatus(ctx, StatusFilter{
		BkCloudID: cloud, IP: mysqlTestIP, Port: mysqlTestPort2, Like: "9",
	})
	if err != nil || len(eightEvents) != 0 {
		t.Fatalf("eight events must not match --like 9: %+v, errmsg: %s", eightEvents, err)
	}
}

func assertProbeQueriesMySQL(t *testing.T, ctx context.Context, store *Store, cloud *int) {
	t.Helper()

	versions, err := store.ProbeVersions(ctx, ProbeVersionFilter{
		BkCloudID: cloud, Like: "RC1", Now: time.Now(),
	})
	if err != nil || len(versions) != 1 || versions[0].Version != "v2.4.6-rc1" || versions[0].Machines != 1 {
		t.Fatalf("probe versions like = %+v, errmsg: %s", versions, err)
	}

	unknowns, err := store.ProbeVersions(ctx, ProbeVersionFilter{
		BkCloudID: cloud, Like: "(UNKNOWN)", Now: time.Now(),
	})
	if err != nil || len(unknowns) != 1 || unknowns[0].Version != unknownVersion {
		t.Fatalf("probe unknown version like = %+v, errmsg: %s", unknowns, err)
	}

	machines, err := store.ProbeMachines(ctx, ProbeVersionFilter{
		BkCloudID: cloud, Version: "v2.4.6-rc1", Like: mysqlTestIP, Now: time.Now(),
	}, "", 10)
	if err != nil || len(machines) != 1 || machines[0].MachineID != mysqlTestMachinePref+"1" {
		t.Fatalf("probe machines having = %+v, errmsg: %s", machines, err)
	}
}

func assertSwitchLogsQueryMySQL(t *testing.T, ctx context.Context, store *Store) {
	t.Helper()

	logs, err := store.SwitchLogs(ctx, SwitchLogFilter{SwitchID: mysqlTestSwitchID, Like: "!%_LITERAL"}, 0, 10)
	if err != nil || len(logs) != 1 {
		t.Fatalf("switch logs escaped like = %+v, errmsg: %s", logs, err)
	}

	miss, err := store.SwitchLogs(ctx, SwitchLogFilter{SwitchID: mysqlTestSwitchID, Like: "!%x"}, 0, 10)
	if err != nil || len(miss) != 0 {
		t.Fatalf("escaped wildcard must not match arbitrary text: %+v, errmsg: %s", miss, err)
	}
}

func mysqlTestEnabled() bool {
	return os.Getenv("DB_TEST_SKIP_MYSQL") == "" && os.Getenv("DB_TEST_MYSQL") == "1"
}

func mysqlTestConn(t *testing.T) (host, port, user, password string) {
	t.Helper()

	host = envOrDefault("DB_TEST_IP", mysqlTestIP)
	if strings.EqualFold(host, "localhost") {
		host = mysqlTestIP
	}
	if !isMySQLTestLoopback(host) {
		t.Fatal("mysql test host must be a loopback address")
	}
	port = envOrDefault("DB_TEST_PORT", "3306")
	if _, err := strconv.Atoi(port); err != nil {
		t.Fatalf("invalid DB_TEST_PORT, errmsg: %s", err)
	}
	user = envOrDefault("DB_TEST_USER", "test_user")
	password = envOrDefault("DB_TEST_PASSWD", "test_password")

	return host, port, user, password
}

func mustMySQLAdmin(t *testing.T, user, password, host, port string) *sql.DB {
	t.Helper()

	admin, err := openMySQLAdmin(user, password, host, port)
	if err != nil {
		t.Fatalf("connect mysql failed, errmsg: %s", err)
	}

	return admin
}

type mysqlTestHooks struct {
	register func(func())
	report   func(error)
	open     func(string) (*gorm.DB, func() error, error)
	migrate  func(*gorm.DB) error
}

func realMySQLHooks(t *testing.T, host, port, user, password string) mysqlTestHooks {
	return mysqlTestHooks{
		register: t.Cleanup,
		report:   func(err error) { t.Errorf("mysql cleanup failed, errmsg: %s", err) },
		open: func(name string) (*gorm.DB, func() error, error) {
			db, conn, err := openMySQLDatabase(user, password, host, port, name)
			if err != nil {
				return nil, nil, err
			}
			return db, conn.Close, nil
		},
		migrate: prepareMySQLTestSchema,
	}
}

func (h mysqlTestHooks) cleanup(step string, fn func() error) {
	h.register(func() {
		if err := fn(); err != nil {
			h.report(fmt.Errorf("%s: %w", step, err))
		}
	})
}

func (h mysqlTestHooks) setup(admin mysqlSchemaAdmin) (string, *gorm.DB, error) {
	h.cleanup("close admin", admin.Close)
	name, err := mysqlTestDatabaseName()
	if err != nil {
		return "", nil, err
	}
	if err := createOwnedMySQLDatabase(admin, name); err != nil {
		return name, nil, fmt.Errorf("verify database manually, name: %s, errmsg: %w", name, err)
	}
	h.cleanup("drop "+name, func() error { return dropOwnedMySQLDatabase(admin, name) })
	db, closeDB, err := h.open(name)
	if err != nil {
		return name, nil, err
	}
	h.cleanup("close "+name, closeDB)
	return name, db, h.migrate(db)
}

func prepareMySQLTestSchema(gdb *gorm.DB) error {
	sqlModeStmt := "SET SESSION sql_mode = CONCAT_WS(',', @@SESSION.sql_mode, 'ONLY_FULL_GROUP_BY')"
	if err := gdb.Exec(sqlModeStmt).Error; err != nil {
		return fmt.Errorf("enable ONLY_FULL_GROUP_BY failed, errmsg: %s", err)
	}
	if err := gdb.AutoMigrate(&hamodel.DbhaDataStatus{}, &hamodel.DbSwitchingLog{}); err != nil {
		return fmt.Errorf("auto migrate failed, errmsg: %s", err)
	}

	return nil
}

func seedMySQLQueryFixtures(t *testing.T, gdb *gorm.DB) {
	t.Helper()

	fixedUpdated := time.Date(2026, 1, 2, 10, 20, 30, 0, time.Local)
	row1 := mysqlStatusFixture(mysqlTestMachinePref+"1", mysqlTestPort1, haprobe.HarvestTypeDefault, "master",
		mysqlTestUnixSec1, fixedUpdated)
	row1.Probe = hamodel.JSON[*haprobe.ProbeMetric]{Data: &haprobe.ProbeMetric{Version: "v2.4.6-rc1"}, Valid: true}
	row1.Value = hamodel.JSON[json.RawMessage]{Data: json.RawMessage(`{"k":"rawmarker"}`), Valid: true}

	row2 := mysqlStatusFixture(mysqlTestMachinePref+"2", mysqlTestPort2, haprobe.HarvestTypeHeartbeat, "slave",
		mysqlTestUnixSec2, fixedUpdated)
	row2.Events = hamodel.JSON[[]*haprobe.DbEvent]{Data: mysqlEvents(9), Valid: true}
	row2.Probe = hamodel.JSON[*haprobe.ProbeMetric]{Data: &haprobe.ProbeMetric{}, Valid: true}

	for _, r := range []*hamodel.DbhaDataStatus{row1, row2} {
		if err := gdb.Omit(hamodel.DbhaStatusFieldDeletedAt).Create(r).Error; err != nil {
			t.Fatalf("insert status fixture failed, errmsg: %s", err)
		}
	}
	if err := setMySQLScalarNullEvent(gdb, row1.MachineID, fixedUpdated); err != nil {
		t.Fatalf("set scalar null event failed, errmsg: %s", err)
	}
	if err := setMySQLUpdatedAt(gdb, row2.MachineID, fixedUpdated); err != nil {
		t.Fatalf("set row2 updated_at failed, errmsg: %s", err)
	}
	if err := gdb.Create(mysqlSwitchLogFixture()).Error; err != nil {
		t.Fatalf("insert switch log fixture failed, errmsg: %s", err)
	}
}

func mysqlStatusFixture(machine string, port int, harvest haprobe.HarvestType, role haprobe.DbmMetadataInstanceRole,
	unixSec uint64, updated time.Time) *hamodel.DbhaDataStatus {
	return &hamodel.DbhaDataStatus{
		MachineID: machine, BkCloudID: mysqlTestCloudID, DbIp: mysqlTestIP, DbPort: port, HarvestType: harvest,
		DbTypeName: "mysql", InstanceRole: role, ReportTimestamp: unixSec, UpdatedAt: updated,
		IPs: hamodel.JSON[[]string]{Data: []string{mysqlTestIP}, Valid: true},
	}
}

func mysqlSwitchLogFixture() *hamodel.DbSwitchingLog {
	return &hamodel.DbSwitchingLog{
		SwitchID: mysqlTestSwitchID, BkBizID: 100, BkCloudID: mysqlTestCloudID, DbIP: mysqlTestIP,
		DbPort: mysqlTestPort1, ClusterID: 77, ClusterName: "demo", DbTypeName: "mysql", Level: "error",
		ActionScope: "host", Content: "err!%_literal",
	}
}

func mysqlEvents(n int) []*haprobe.DbEvent {
	events := make([]*haprobe.DbEvent, n)
	for i := range events {
		events[i] = &haprobe.DbEvent{Message: "evt"}
	}

	return events
}

func setMySQLScalarNullEvent(gdb *gorm.DB, machine string, updated time.Time) error {
	stmt := fmt.Sprintf("UPDATE %s SET event = CAST('null' AS JSON), updated_at = ? WHERE %s = ?",
		hamodel.DbhaDataStatusTableName, hamodel.DbhaStatusFieldMachineID)

	return gdb.Exec(stmt, updated, machine).Error
}

func setMySQLUpdatedAt(gdb *gorm.DB, machine string, updated time.Time) error {
	stmt := fmt.Sprintf("UPDATE %s SET updated_at = ? WHERE %s = ?",
		hamodel.DbhaDataStatusTableName, hamodel.DbhaStatusFieldMachineID)

	return gdb.Exec(stmt, updated, machine).Error
}

func setMySQLEventCount(gdb *gorm.DB, machine string, n int) error {
	updated := time.Date(2026, 1, 2, 10, 20, 30, 0, time.Local)
	stmt := fmt.Sprintf("UPDATE %s SET event = CAST(? AS JSON), updated_at = ? WHERE %s = ?",
		hamodel.DbhaDataStatusTableName, hamodel.DbhaStatusFieldMachineID)

	return gdb.Exec(stmt, mysqlEventJSON(n), updated, machine).Error
}

func mysqlEventJSON(n int) string {
	parts := make([]string, n)
	for i := range parts {
		parts[i] = `{"message":"evt"}`
	}

	return "[" + strings.Join(parts, ",") + "]"
}

func assertMySQLLikeFixtureHasNoNine(t *testing.T) {
	t.Helper()

	fields := []string{
		mysqlTestIP, mysqlTestMachinePref + "1", mysqlTestMachinePref + "2", "mysql", "master", "slave",
		string(haprobe.HarvestTypeDefault), string(haprobe.HarvestTypeHeartbeat), "evt", "v2.4.6-rc1", "rawmarker",
		strconv.Itoa(mysqlTestCloudID), strconv.Itoa(mysqlTestPort1), strconv.Itoa(mysqlTestPort2),
		strconv.FormatUint(mysqlTestUnixSec1, 10), strconv.FormatUint(mysqlTestUnixSec2, 10),
		mysqlTestDisplay1, mysqlTestDisplay2, "2026-01-02T10:20:30", "2026-01-02 10:20:30",
	}
	probe, err := json.Marshal(&haprobe.ProbeMetric{})
	if err != nil {
		t.Fatalf("marshal probe failed, errmsg: %s", err)
	}
	fields = append(fields, string(probe), mysqlEventJSON(9))
	for _, field := range fields {
		if strings.Contains(field, "9") {
			t.Fatalf("fixture field %q contains 9 and would hide the event-count match", field)
		}
	}
}

func mysqlTestDatabaseName() (string, error) {
	var buf [4]byte
	if _, err := rand.Read(buf[:]); err != nil {
		return "", err
	}
	name := mysqlTestDBPrefix + hex.EncodeToString(buf[:])
	if err := validateMySQLTestDatabase(name); err != nil {
		return "", err
	}

	return name, nil
}

func validateMySQLTestDatabase(name string) error {
	if len(name) < len(mysqlTestDBPrefix)+8 || len(name) > 64 || !strings.HasPrefix(name, mysqlTestDBPrefix) {
		return fmt.Errorf("mysql test database name is invalid")
	}
	for _, r := range name[len(mysqlTestDBPrefix):] {
		if (r < 'a' || r > 'f') && (r < '0' || r > '9') {
			return fmt.Errorf("mysql test database name is invalid")
		}
	}

	return nil
}

func createOwnedMySQLDatabase(admin mysqlSchemaAdmin, name string) error {
	if err := validateMySQLTestDatabase(name); err != nil {
		return err
	}
	stmt := "CREATE DATABASE " + quoteMySQLIdent(name) + " CHARACTER SET utf8mb4"
	if err := admin.Exec(stmt); err != nil {
		return fmt.Errorf("create mysql test database failed, errmsg: %s", err)
	}
	ok, err := admin.HasSchema(name)
	if err != nil {
		return fmt.Errorf("confirm mysql test database failed, errmsg: %s", err)
	}
	if !ok {
		return fmt.Errorf("mysql test database was not confirmed")
	}

	return nil
}

func dropOwnedMySQLDatabase(admin mysqlSchemaAdmin, name string) error {
	if err := validateMySQLTestDatabase(name); err != nil {
		return err
	}
	if err := admin.Exec("DROP DATABASE " + quoteMySQLIdent(name)); err != nil {
		return fmt.Errorf("drop mysql test database failed, errmsg: %s", err)
	}

	return nil
}

func quoteMySQLIdent(name string) string {
	return "`" + strings.ReplaceAll(name, "`", "``") + "`"
}

func isMySQLTestLoopback(host string) bool {
	if strings.EqualFold(host, "localhost") {
		return true
	}
	ip := net.ParseIP(host)

	return ip != nil && ip.IsLoopback()
}

func openMySQLAdmin(user, password, host, port string) (*sql.DB, error) {
	db, err := sql.Open("mysql", mysqlTestDSN(user, password, host, port, ""))
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	if err := db.Ping(); err != nil {
		return nil, errors.Join(err, db.Close())
	}

	return db, nil
}

func openMySQLDatabase(user, password, host, port, name string) (*gorm.DB, *sql.DB, error) {
	gdb, err := gorm.Open(gormmysql.Open(mysqlTestDSN(user, password, host, port, name)), &gorm.Config{
		Logger: gormlogger.Default.LogMode(gormlogger.Silent),
	})
	if err != nil {
		return nil, nil, err
	}
	sqlDB, err := gdb.DB()
	if err != nil {
		return nil, nil, err
	}
	sqlDB.SetMaxOpenConns(1)
	if err := gdb.Exec("SELECT 1").Error; err != nil {
		return nil, nil, errors.Join(err, sqlDB.Close())
	}

	return gdb, sqlDB, nil
}

func mysqlTestDSN(user, password, host, port, name string) string {
	return fmt.Sprintf("%s:%s@tcp(%s)/%s?charset=utf8mb4&parseTime=true&loc=Local&timeout=5s&multiStatements=false",
		user, password, net.JoinHostPort(host, port), name)
}

func envOrDefault(key, fallback string) string {
	if value := os.Getenv(key); value != "" {
		return value
	}

	return fallback
}
