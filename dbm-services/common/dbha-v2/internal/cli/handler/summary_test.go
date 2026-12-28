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

package handler

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"regexp"
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/cli/adminclient"
	"dbm-services/common/dbha-v2/internal/cli/config"
	"dbm-services/common/dbha-v2/internal/cli/session"
	"dbm-services/common/dbha-v2/internal/cli/storage"

	"gorm.io/driver/mysql"
	"gorm.io/gorm"
	gormlogger "gorm.io/gorm/logger"
)

func dryRunStore(t *testing.T) *storage.Store {
	t.Helper()

	db, err := gorm.Open(mysql.New(mysql.Config{
		DSN:                       "user:pass@tcp(127.0.0.1:3306)/dbha_data",
		SkipInitializeWithVersion: true,
	}), &gorm.Config{DryRun: true, DisableAutomaticPing: true, Logger: gormlogger.Default.LogMode(gormlogger.Silent)})
	if err != nil {
		t.Fatalf("open dry run db failed: %v", err)
	}

	store := storage.NewWithDB(db, time.Second, nil)
	store.SetTxRunner(func(ctx context.Context, fn func(tx *gorm.DB) error) error {
		return fn(db.WithContext(ctx))
	})

	return store
}

func newTestSession(adminEndpoint string, store *storage.Store, storeErr error) *session.Session {
	sess := session.New(&config.Config{
		Admin:   config.AdminConfig{Endpoint: adminEndpoint, Timeout: 5 * time.Second},
		Storage: config.StorageConfig{Endpoint: "127.0.0.1:3306", User: "u", Timeout: time.Second},
	})
	sess.SetStoreOpener(func(context.Context, config.StorageConfig) (*storage.Store, error) {
		return store, storeErr
	})

	return sess
}

func adminServer(t *testing.T, status int, body string) string {
	t.Helper()

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(status)
		_, _ = io.WriteString(w, body)
	}))
	t.Cleanup(srv.Close)

	return srv.URL
}

func TestSummaryAllSectionsOK(t *testing.T) {
	t.Parallel()

	endpoint := adminServer(t, http.StatusOK, `{"data":{"servers":[{"role":"analysis","id":"n1",`+
		`"ips":["127.0.0.1"]}],"ips":["127.0.0.1"]},"code":0,"message":""}`)

	var out bytes.Buffer
	err := Summary(context.Background(), newTestSession(endpoint, dryRunStore(t), nil), &out, SummaryOptions{
		ActiveWithin: time.Minute, SwitchWithin: time.Hour, Output: OutputTable,
	})
	if err != nil {
		t.Fatalf("Summary failed: %v", err)
	}

	for _, want := range []string{"== HA Servers ==", `analysis\s+1`, "== Probe Reports",
		"== Switches \\(Within "} {
		if !regexp.MustCompile(want).MatchString(out.String()) {
			t.Errorf("output missing %q: %q", want, out.String())
		}
	}
}

func TestSummaryAdminDownStorageStillShown(t *testing.T) {
	t.Parallel()

	endpoint := adminServer(t, http.StatusServiceUnavailable, "")

	var out bytes.Buffer
	err := Summary(context.Background(), newTestSession(endpoint, dryRunStore(t), nil), &out, SummaryOptions{
		ActiveWithin: time.Minute, SwitchWithin: time.Hour, Output: OutputJSON,
	})
	if err == nil || !strings.Contains(err.Error(), "503") {
		t.Fatalf("err: %v, want admin failure reported", err)
	}

	var view SummaryView
	if jsonErr := json.Unmarshal(out.Bytes(), &view); jsonErr != nil {
		t.Fatalf("output is not JSON: %v", jsonErr)
	}

	if view.ServersError == "" || view.StorageError != "" {
		t.Fatalf("view = %+v, want only the servers section failed", view)
	}

	if !strings.Contains(out.String(), `"reports": []`) || !strings.Contains(out.String(), `"switches": []`) {
		t.Fatalf("empty storage sections must render as []: %q", out.String())
	}
}

func TestSummaryStorageDownServersStillShown(t *testing.T) {
	t.Parallel()

	endpoint := adminServer(t, http.StatusOK, `{"data":{"servers":[],"ips":[]},"code":0,"message":""}`)

	var out bytes.Buffer
	err := Summary(context.Background(), newTestSession(endpoint, nil, errors.New("storage down")), &out,
		SummaryOptions{ActiveWithin: time.Minute, SwitchWithin: time.Hour, Output: OutputTable})
	if err == nil || !strings.Contains(err.Error(), "storage down") {
		t.Fatalf("err: %v, want storage failure reported", err)
	}

	if !regexp.MustCompile(`admin\s+0`).MatchString(out.String()) ||
		!strings.Contains(out.String(), "unavailable, errmsg") {
		t.Fatalf("output = %q", out.String())
	}
}

func TestRoleStatsKeepsRoleOrder(t *testing.T) {
	t.Parallel()

	stats := RoleStats(&adminclient.HaServerList{Servers: []adminclient.HaServer{
		{Role: "receiver", IPs: []string{"127.0.0.1"}},
		{Role: "admin", IPs: []string{"127.0.0.1"}},
		{Role: "admin", IPs: []string{"::1"}},
	}})

	if len(stats) != 3 || stats[0].Role != "admin" || stats[0].Count != 2 || stats[1].Count != 0 ||
		stats[2].Role != "receiver" {
		t.Fatalf("stats = %+v", stats)
	}
}

func TestStatusNoRows(t *testing.T) {
	t.Parallel()

	var out bytes.Buffer
	err := Status(context.Background(), newTestSession("", dryRunStore(t), nil), &out, io.Discard, StatusOptions{
		IP: "127.0.0.1\x1b[31m", Port: 3306, Page: PageOptions{Output: OutputTable},
	})
	if err != nil || !strings.Contains(out.String(), "no status found") || strings.Contains(out.String(), "\x1b") {
		t.Fatalf("Status = %q, %v", out.String(), err)
	}

	if err := Status(context.Background(), newTestSession("", dryRunStore(t), nil), &out, io.Discard,
		StatusOptions{Page: PageOptions{Output: OutputTable, Limit: 10}}); err != nil {
		t.Fatalf("status without filters must list recent rows, err: %v", err)
	}

	raw := StatusOptions{Raw: true, Page: PageOptions{Limit: 10}}
	if raw.Validate() == nil {
		t.Fatal("--raw without ip and port must fail")
	}

	if (StatusOptions{Port: -1}).Validate() == nil {
		t.Fatal("negative port must fail")
	}

	negCloud := -1
	if (StatusOptions{BkCloudID: &negCloud}).Validate() == nil {
		t.Fatal("negative bk-cloud-id must fail")
	}

	precise := StatusOptions{IP: "127.0.0.1", Port: 3306, Page: PageOptions{All: true}}
	if precise.Validate() == nil {
		t.Fatal("precise status must reject --all")
	}

	if (StatusOptions{Start: "2026-01-03T00:00:00Z", End: "2026-01-02T00:00:00Z"}).Validate() == nil {
		t.Fatal("status must reject start >= end")
	}

	if (StatusOptions{Like: "bad\x1b"}).Validate() == nil {
		t.Fatal("status must reject control characters in --like")
	}

	if (StatusOptions{HarvestType: "bogus"}).Validate() == nil {
		t.Fatal("status must reject unknown harvest type")
	}
	if (StatusOptions{HarvestType: "de\x1bfault"}).Validate() == nil {
		t.Fatal("status must reject control characters in harvest type")
	}

	for _, known := range []string{"default", "heartbeat", "repldelay"} {
		if (StatusOptions{HarvestType: known}).Validate() != nil {
			t.Fatalf("status must accept known harvest type: %s", known)
		}
	}
}

func TestPrintedOutputOmitsMachineID(t *testing.T) {
	t.Parallel()

	list := StatusListView{IP: "127.0.0.1", Port: 3306, HarvestType: "default", DbType: "mysql", Role: "master"}
	precise := NewStatusView(storage.StatusRow{
		MachineID: "m-1", HarvestType: "default", DbTypeName: "mysql", InstanceRole: "master", DbIp: "127.0.0.1",
		DbPort: 3306,
	})
	probe := storage.ProbeMachine{
		MachineID: "m-1", BkCloudIDs: "0", ProbeIPs: "127.0.0.1", Version: "1.2.3", DbTypes: "mysql,redis",
		IPs: "127.0.0.1", Instances: 2, Uptime: "2 days 1 hour",
	}

	for _, v := range []any{list, precise, probe} {
		data, err := json.Marshal(v)
		if err != nil || strings.Contains(string(data), "machine_id") {
			t.Fatalf("json = %s, err: %v", data, err)
		}
	}

	var buf bytes.Buffer
	if err := WriteTable(&buf, statusListTable, []StatusListView{list}, true); err != nil {
		t.Fatal(err)
	}
	if err := WriteTable(&buf, statusTable, []StatusView{precise}, true); err != nil {
		t.Fatal(err)
	}
	if err := WriteTable(&buf, probeMachineTable, []storage.ProbeMachine{probe}, true); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(buf.String(), "MACHINE_ID") || strings.Contains(buf.String(), "m-1") {
		t.Fatalf("table leaked machine id: %s", buf.String())
	}
}

func TestPreciseStatusTableShowsCloudWhenUnset(t *testing.T) {
	t.Parallel()

	unset := statusInstanceTable(false)
	if len(unset.Header) == 0 || unset.Header[0] != "BK_CLOUD_ID" {
		t.Fatalf("header = %v", unset.Header)
	}

	cloud := 0
	set := statusInstanceTable(true)
	for _, column := range set.Header {
		if column == "BK_CLOUD_ID" {
			t.Fatalf("explicit cloud header = %v", set.Header)
		}
	}

	var buf bytes.Buffer
	view := NewStatusView(storage.StatusRow{
		BkCloudID: cloud, HarvestType: "default", DbTypeName: "mysql", InstanceRole: "master", DbIp: "127.0.0.1",
		DbPort: 3306,
	})
	if err := WriteTable(&buf, unset, []StatusView{view}, true); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(buf.String(), "BK_CLOUD_ID") || !strings.Contains(buf.String(), "0") {
		t.Fatalf("cloud table = %q", buf.String())
	}
	data, err := json.Marshal(view)
	if err != nil || strings.Contains(string(data), "machine_id") || !strings.Contains(string(data), `"bk_cloud_id":0`) {
		t.Fatalf("json = %s, err: %v", data, err)
	}
}

func TestServersWithoutAdminEndpoint(t *testing.T) {
	t.Parallel()

	err := Servers(context.Background(), newTestSession("", nil, nil), io.Discard,
		ServersOptions{Output: OutputTable})
	if err == nil || !strings.Contains(err.Error(), "admin.endpoint is required") {
		t.Fatalf("err: %v", err)
	}
}

func TestSummaryTimeRangeAndMutualExclusion(t *testing.T) {
	t.Parallel()

	endpoint := adminServer(t, http.StatusOK, `{"data":{"servers":[{"role":"admin","id":"a1",`+
		`"ips":["127.0.0.1"]}],"ips":["127.0.0.1"]},"code":0,"message":""}`)
	sess := newTestSession(endpoint, dryRunStore(t), nil)

	var tableOut bytes.Buffer
	err := Summary(context.Background(), sess, &tableOut, SummaryOptions{
		Start: "2026-01-02T00:00:00+08:00", End: "2026-01-03T00:00:00+08:00", Output: OutputTable,
	})
	if err != nil {
		t.Fatalf("Summary with range failed: %v", err)
	}

	gotTable := tableOut.String()
	for _, want := range []string{
		"== HA Servers ==",
		"== Probe Reports (Active From 2026-01-02T00:00:00+08:00 To 2026-01-03T00:00:00+08:00) ==",
		"== Switches (From 2026-01-02T00:00:00+08:00 To 2026-01-03T00:00:00+08:00, Notify Excluded) ==",
	} {
		if !strings.Contains(gotTable, want) || strings.Contains(gotTable, "Within") {
			t.Fatalf("table = %q, missing %q or leaked Within", gotTable, want)
		}
	}

	var sinceJSON bytes.Buffer
	if err := Summary(context.Background(), sess, &sinceJSON, SummaryOptions{
		Start: "2026-01-02T00:00:00+08:00", Output: OutputJSON,
	}); err != nil {
		t.Fatalf("Summary since JSON failed: %v", err)
	}
	if !strings.Contains(sinceJSON.String(), `"start": "2026-01-02T00:00:00+08:00"`) ||
		strings.Contains(sinceJSON.String(), `"end"`) ||
		strings.Contains(sinceJSON.String(), "active_within") ||
		strings.Contains(sinceJSON.String(), "switch_within") {
		t.Fatalf("since JSON = %q", sinceJSON.String())
	}

	var beforeTable bytes.Buffer
	if err := Summary(context.Background(), sess, &beforeTable, SummaryOptions{
		End: "2026-01-03T00:00:00+08:00", Output: OutputTable,
	}); err != nil {
		t.Fatalf("Summary before table failed: %v", err)
	}
	if !strings.Contains(beforeTable.String(), "== Probe Reports (Active Before 2026-01-03T00:00:00+08:00) ==") ||
		!strings.Contains(beforeTable.String(),
			"== Switches (Before 2026-01-03T00:00:00+08:00, Notify Excluded) ==") {
		t.Fatalf("before table = %q", beforeTable.String())
	}

	assertSummaryValidation(t)
}

func assertSummaryValidation(t *testing.T) {
	t.Helper()

	if err := (SummaryOptions{
		ActiveWithin: 0, ActiveWithinSet: true, SwitchWithin: 24 * time.Hour, Start: "2026-01-02T00:00:00Z",
	}).Validate(); err == nil {
		t.Fatal("active-within with explicit range must be rejected even when set to zero")
	}

	if err := (SummaryOptions{
		ActiveWithin: -time.Second, ActiveWithinSet: true, SwitchWithin: 24 * time.Hour,
	}).Validate(); err == nil || !strings.Contains(err.Error(), "must not be negative") {
		t.Fatalf("negative active-within must fail, got: %v", err)
	}

	for _, bad := range []SummaryOptions{
		{ActiveWithin: 5 * time.Minute, ActiveWithinSet: true, SwitchWithin: 24 * time.Hour,
			Start: "2026-01-02T00:00:00Z"},
		{ActiveWithin: 5 * time.Minute, SwitchWithin: 24 * time.Hour, SwitchWithinSet: true,
			End: "2026-01-03T00:00:00Z"},
		{Start: "2026-01-03T00:00:00Z", End: "2026-01-03T00:00:00Z"},
	} {
		if bad.Validate() == nil {
			t.Errorf("options %+v must fail validation", bad)
		}
	}
}

func TestServersFilterStartTimeAndLike(t *testing.T) {
	t.Parallel()

	body := `{"data":{"servers":[` +
		`{"role":"admin","id":"a1","ips":["::1","127.0.0.1"],` +
		`"start_time":"2026-01-02T00:00:00+08:00","updated_at":"2026-01-05T00:00:00+08:00"},` +
		`{"role":"analysis","id":"n1","ips":["::1"],` +
		`"start_time":"2026-01-03T00:00:00+08:00","updated_at":"2026-01-05T00:00:00+08:00"},` +
		`{"role":"receiver","id":"r1","ips":["localhost"],"start_time":"","updated_at":"2026-01-05T00:00:00+08:00"}` +
		`],"ips":["127.0.0.1","::1","localhost"]},"code":0,"message":""}`
	sess := newTestSession(adminServer(t, http.StatusOK, body), nil, nil)

	var ranged bytes.Buffer
	if err := Servers(context.Background(), sess, &ranged, ServersOptions{
		Start: "2026-01-02T00:00:00+08:00", End: "2026-01-03T00:00:00+08:00", Output: OutputJSON,
	}); err != nil {
		t.Fatalf("Servers range failed: %v", err)
	}

	var list adminclient.HaServerList
	if err := json.Unmarshal(ranged.Bytes(), &list); err != nil {
		t.Fatalf("decode JSON failed: %v", err)
	}
	if len(list.Servers) != 1 || list.Servers[0].ID != "a1" ||
		strings.Join(list.IPs, ",") != "127.0.0.1,::1" {
		t.Fatalf("filtered list = %+v", list)
	}

	var likeOnly bytes.Buffer
	if err := Servers(context.Background(), sess, &likeOnly, ServersOptions{
		Like: "RECEIVER", Output: OutputJSON,
	}); err != nil {
		t.Fatalf("Servers --like failed: %v", err)
	}
	if !strings.Contains(likeOnly.String(), `"id": "r1"`) {
		t.Fatalf("empty start_time must still match --like without time range: %q", likeOnly.String())
	}

	var started bytes.Buffer
	if err := Servers(context.Background(), sess, &started, ServersOptions{
		Like: "2026-01-02T00:00:00+08:00", Output: OutputJSON,
	}); err != nil || !strings.Contains(started.String(), `"id": "a1"`) ||
		strings.Contains(started.String(), `"id": "n1"`) {
		t.Fatalf("start time like = %q, err: %v", started.String(), err)
	}

	var emptyOut bytes.Buffer
	if err := Servers(context.Background(), sess, &emptyOut, ServersOptions{
		Like: "no-match", Output: OutputJSON,
	}); err != nil || !strings.Contains(emptyOut.String(), `"servers": []`) ||
		!strings.Contains(emptyOut.String(), `"ips": []`) {
		t.Fatalf("empty result must encode non-null slices: %q, err: %v", emptyOut.String(), err)
	}

	if (ServersOptions{Start: "2026-01-03T00:00:00Z", End: "2026-01-02T00:00:00Z"}).Validate() == nil {
		t.Fatal("servers must reject start >= end")
	}
}
