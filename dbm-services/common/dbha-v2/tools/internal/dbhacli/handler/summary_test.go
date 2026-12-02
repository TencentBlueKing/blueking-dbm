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

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/adminclient"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/config"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/session"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/storage"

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

	for _, want := range []string{"== HA servers ==", `analysis\s+1`, "== Probe reports", "== Switches"} {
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
	err := Status(context.Background(), newTestSession("", dryRunStore(t), nil), &out, StatusOptions{
		IP: "127.0.0.1", Port: 3306, Output: OutputTable,
	})
	if err != nil || !strings.Contains(out.String(), "no status found") {
		t.Fatalf("Status = %q, %v", out.String(), err)
	}

	if Status(context.Background(), newTestSession("", dryRunStore(t), nil), &out, StatusOptions{}) == nil {
		t.Fatal("missing ip/port must fail")
	}
}

func TestServersWithoutAdminEndpoint(t *testing.T) {
	t.Parallel()

	err := Servers(context.Background(), newTestSession("", nil, nil), io.Discard, OutputTable)
	if err == nil || !strings.Contains(err.Error(), "admin.endpoint is required") {
		t.Fatalf("err: %v", err)
	}
}
