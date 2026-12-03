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

package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/adminclient"
)

type v1Envelope struct {
	Code    int             `json:"code"`
	Message string          `json:"message"`
	Data    json.RawMessage `json:"data"`
}

func decodeEnvelope(t *testing.T, rec *httptest.ResponseRecorder) v1Envelope {
	t.Helper()

	var env v1Envelope
	if err := json.Unmarshal(rec.Body.Bytes(), &env); err != nil {
		t.Fatalf("decode envelope failed, errmsg: %s, body: %s", err, rec.Body.String())
	}

	return env
}

func postQueue(t *testing.T, state *adminState, req adminclient.SwitchLogRequest) (
	*httptest.ResponseRecorder, []adminclient.SwitchQueueItem) {
	t.Helper()

	body, err := json.Marshal(req)
	if err != nil {
		t.Fatalf("marshal request failed, errmsg: %s", err)
	}

	httpReq := httptest.NewRequest(http.MethodPost, pathSwitchQueue, bytes.NewReader(body))
	rec := httptest.NewRecorder()
	state.handleSwitchQueue(rec, httpReq, state.fixtures)
	if rec.Code != http.StatusOK {
		t.Fatalf("status: %d, body: %s", rec.Code, rec.Body.String())
	}

	env := decodeEnvelope(t, rec)
	if env.Code != 0 {
		t.Fatalf("code: %d, message: %s", env.Code, env.Message)
	}

	var items []adminclient.SwitchQueueItem
	if err := json.Unmarshal(env.Data, &items); err != nil {
		t.Fatalf("decode items failed, errmsg: %s", err)
	}

	return rec, items
}

func TestFilterQueue(t *testing.T) {
	now := time.Now()
	fx := newFixtures(now)

	if got := filterQueue(fx.queue, adminclient.QueryArgs{App: fixtureApp}); len(got) != len(fx.queue) {
		t.Fatalf("app filter rows: %d, want: %d", len(got), len(fx.queue))
	}

	if got := filterQueue(fx.queue, adminclient.QueryArgs{App: "9999"}); len(got) != 0 {
		t.Fatalf("unknown app rows: %d, want: 0", len(got))
	}

	start := now.Add(-6 * time.Hour).UTC().Format(time.RFC3339)
	got := filterQueue(fx.queue, adminclient.QueryArgs{App: fixtureApp, SwitchStartTime: start})
	if len(got) != 1 || got[0].UID != fixtureSwIDThird {
		t.Fatalf("start filter: %+v, want only uid: %d", got, fixtureSwIDThird)
	}

	end := now.Add(-30 * time.Hour).UTC().Format(time.RFC3339)
	got = filterQueue(fx.queue, adminclient.QueryArgs{App: fixtureApp, SwitchFinishedTime: end})
	if len(got) != 2 {
		t.Fatalf("end filter rows: %d, want: 2 (uid pair)", len(got))
	}
	for _, row := range got {
		if row.UID != fixtureSwID {
			t.Fatalf("end filter uid: %d, want: %d", row.UID, fixtureSwID)
		}
	}
}

func TestGroupQueueByUID(t *testing.T) {
	fx := newFixtures(time.Now())
	groups := groupQueueByUID(fx.queue)

	if len(groups) != 3 {
		t.Fatalf("groups: %d, want: 3", len(groups))
	}

	var multi int
	for _, g := range groups {
		if len(g) == 2 && g[0].UID == fixtureSwID {
			multi++
		}
	}
	if multi != 1 {
		t.Fatalf("multi-instance groups for uid %d: %d, want: 1", fixtureSwID, multi)
	}

	if flat := flattenQueueGroups(groups); len(flat) != len(fx.queue) {
		t.Fatalf("flatten rows: %d, want: %d", len(flat), len(fx.queue))
	}

	if flat := flattenQueueGroups(nil); flat == nil || len(flat) != 0 {
		t.Fatalf("flatten nil must be empty slice, got: %+v", flat)
	}
}

func TestHandleSwitchQueuePagesByUID(t *testing.T) {
	state := newAdminState(newFixtures(time.Now()))

	_, items := postQueue(t, state, adminclient.SwitchLogRequest{
		QueryArgs: adminclient.QueryArgs{App: fixtureApp},
		PageArgs:  adminclient.PageArgs{Limit: 1, Offset: 0},
	})
	if len(items) != 1 || items[0].UID != fixtureSwIDThird {
		t.Fatalf("first page: %+v, want one row uid: %d", items, fixtureSwIDThird)
	}

	_, items = postQueue(t, state, adminclient.SwitchLogRequest{
		QueryArgs: adminclient.QueryArgs{App: fixtureApp},
		PageArgs:  adminclient.PageArgs{Limit: 1, Offset: 2},
	})
	if len(items) != 2 {
		t.Fatalf("third record rows: %d, want: 2 expanded instances", len(items))
	}
	for _, item := range items {
		if item.UID != fixtureSwID {
			t.Fatalf("third record uid: %d, want: %d", item.UID, fixtureSwID)
		}
	}

	_, items = postQueue(t, state, adminclient.SwitchLogRequest{
		QueryArgs: adminclient.QueryArgs{App: fixtureApp},
		PageArgs:  adminclient.PageArgs{Limit: 10, Offset: 99},
	})
	if items == nil || len(items) != 0 {
		t.Fatalf("past-end page must be empty slice, got: %+v", items)
	}
}

func TestHandleSwitchQueueBadJSON(t *testing.T) {
	state := newAdminState(newFixtures(time.Now()))
	req := httptest.NewRequest(http.MethodPost, pathSwitchQueue, strings.NewReader("{"))
	rec := httptest.NewRecorder()
	state.handleSwitchQueue(rec, req, state.fixtures)

	if rec.Code != http.StatusBadRequest {
		t.Fatalf("status: %d, want: 400", rec.Code)
	}
	if env := decodeEnvelope(t, rec); env.Code == 0 {
		t.Fatalf("bad json must carry non-zero code, got: %+v", env)
	}
}

func TestHandleSwitchLogsFilter(t *testing.T) {
	state := newAdminState(newFixtures(time.Now()))
	body, _ := json.Marshal(adminclient.SwitchLogRequest{
		QueryArgs: adminclient.QueryArgs{SwID: fixtureSwID, IP: fixtureIP, Port: fixturePort},
	})

	rec := httptest.NewRecorder()
	state.handleSwitchLogs(rec, httptest.NewRequest(http.MethodPost, pathSwitchLogs, bytes.NewReader(body)),
		state.fixtures)
	if rec.Code != http.StatusOK {
		t.Fatalf("status: %d, body: %s", rec.Code, rec.Body.String())
	}

	var items []adminclient.SwitchLogItem
	if err := json.Unmarshal(decodeEnvelope(t, rec).Data, &items); err != nil {
		t.Fatalf("decode logs failed, errmsg: %s", err)
	}
	if len(items) != 2 || items[0].Comment != "step-1" {
		t.Fatalf("logs: %+v, want two fixture steps", items)
	}
}

func TestAdminModeInjection(t *testing.T) {
	state := newAdminState(newFixtures(time.Now()))

	state.setMode(adminModeHTTP500)
	rec := httptest.NewRecorder()
	state.serveHTTP(rec, httptest.NewRequest(http.MethodGet, pathHaServers, nil))
	if rec.Code != http.StatusInternalServerError {
		t.Fatalf("http_500 status: %d, want: 500", rec.Code)
	}

	state.setMode(adminModeBizCodeFail)
	rec = httptest.NewRecorder()
	state.serveHTTP(rec, httptest.NewRequest(http.MethodGet, pathHaServers, nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("biz code status: %d, want: 200", rec.Code)
	}
	if env := decodeEnvelope(t, rec); env.Code != 1 {
		t.Fatalf("biz code: %d, want: 1", env.Code)
	}

	state.setMode(adminModeOK)
	rec = httptest.NewRecorder()
	state.serveHTTP(rec, httptest.NewRequest(http.MethodGet, pathHaServers, nil))
	env := decodeEnvelope(t, rec)
	var list adminclient.HaServerList
	if err := json.Unmarshal(env.Data, &list); err != nil {
		t.Fatalf("decode servers failed, errmsg: %s", err)
	}
	roles := map[string]bool{}
	for _, srv := range list.Servers {
		roles[srv.Role] = true
	}
	for _, role := range []string{"admin", "analysis", "receiver"} {
		if !roles[role] {
			t.Fatalf("missing role: %s in %+v", role, list.Servers)
		}
	}
}

func TestDecodeJSON(t *testing.T) {
	var req adminclient.SwitchLogRequest
	if err := decodeJSON(strings.NewReader(`{"query_args":{"app":"1001"}}`), &req); err != nil {
		t.Fatalf("valid json failed, errmsg: %s", err)
	}
	if req.QueryArgs.App != fixtureApp {
		t.Fatalf("app: %s, want: %s", req.QueryArgs.App, fixtureApp)
	}

	if err := decodeJSON(strings.NewReader("{"), &req); err == nil {
		t.Fatal("malformed json must fail")
	}

	oversized := strings.Repeat("a", maxAdminRequestBytes+1)
	if err := decodeJSON(strings.NewReader(`{"pad":"`+oversized+`"}`), &req); err == nil {
		t.Fatal("payload larger than maxAdminRequestBytes must fail")
	}
}

func TestFixturesInvariants(t *testing.T) {
	fx := newFixtures(time.Now())

	var deleted, unknown int
	for _, row := range fx.statusRows {
		if row.deletedAt != nil {
			deleted++
		}
		if row.probeJSON == "{}" {
			unknown++
		}
	}
	if deleted == 0 || unknown == 0 {
		t.Fatalf("fixtures need deleted and unknown-probe rows, deleted: %d, unknown: %d", deleted, unknown)
	}

	var notify int
	for _, snap := range fx.snapshots {
		if snap.action == "notify" {
			notify++
		}
	}
	if notify == 0 {
		t.Fatal("fixtures need a notify snapshot")
	}
	if len(fx.switchLogs) < 3 {
		t.Fatalf("switch logs: %d, want at least 3", len(fx.switchLogs))
	}
}

func TestHandleHealth(t *testing.T) {
	s := &sandbox{cfg: mockConfig{adminHTTPAddr: fixtureIP, mysqlAddr: fixtureIP, mysqlUser: defaultMySQLUser}}
	rec := httptest.NewRecorder()
	s.handleHealth(rec, httptest.NewRequest(http.MethodGet, pathHealth, nil))

	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"status":"ok"`) {
		t.Fatalf("health: %d %s", rec.Code, rec.Body.String())
	}
}
