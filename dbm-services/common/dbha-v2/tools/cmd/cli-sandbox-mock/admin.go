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
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"sync"
	"time"

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/adminclient"
)

const (
	pathHaServers   = "/api/admin/meta/ha-servers"
	pathSwitchQueue = "/api/admin/switchqueue/"
	pathSwitchLogs  = "/api/admin/switchlogs/"

	adminModeOK          = "ok"
	adminModeHTTP500     = "http_500"
	adminModeBizCodeFail = "biz_code_fail"

	maxAdminRequestBytes = 1 << 20
)

type adminState struct {
	mu       sync.RWMutex
	mode     string
	fixtures *fixtureBundle
}

func newAdminState(fx *fixtureBundle) *adminState {
	return &adminState{mode: adminModeOK, fixtures: fx}
}

func (a *adminState) setMode(mode string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.mode = mode
}

func (a *adminState) reset(fx *fixtureBundle) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.mode = adminModeOK
	a.fixtures = fx
}

func (a *adminState) snapshot() (string, *fixtureBundle) {
	a.mu.RLock()
	defer a.mu.RUnlock()
	return a.mode, a.fixtures
}

func (a *adminState) serveHTTP(w http.ResponseWriter, r *http.Request) {
	mode, fx := a.snapshot()
	if mode == adminModeHTTP500 {
		http.Error(w, "injected failure", http.StatusInternalServerError)
		return
	}
	if mode == adminModeBizCodeFail {
		writeV1(w, http.StatusOK, 1, "injected business failure", json.RawMessage(`""`))
		return
	}

	switch {
	case r.Method == http.MethodGet && r.URL.Path == pathHaServers:
		a.handleHaServers(w, fx)
	case r.Method == http.MethodPost && r.URL.Path == pathSwitchQueue:
		a.handleSwitchQueue(w, r, fx)
	case r.Method == http.MethodPost && r.URL.Path == pathSwitchLogs:
		a.handleSwitchLogs(w, r, fx)
	default:
		http.NotFound(w, r)
	}
}

func (a *adminState) handleHaServers(w http.ResponseWriter, fx *fixtureBundle) {
	writeV1JSON(w, fx.servers)
}

func (a *adminState) handleSwitchQueue(w http.ResponseWriter, r *http.Request, fx *fixtureBundle) {
	var req adminclient.SwitchLogRequest
	if err := decodeJSON(r.Body, &req); err != nil {
		writeV1(w, http.StatusBadRequest, 1, err.Error(), json.RawMessage(`""`))
		return
	}

	rows := filterQueue(fx.queue, req.QueryArgs)
	groups := groupQueueByUID(rows)
	offset := req.PageArgs.Offset
	limit := req.PageArgs.Limit
	if limit <= 0 {
		limit = len(groups)
	}
	if offset < 0 {
		offset = 0
	}
	if offset > len(groups) {
		offset = len(groups)
	}
	end := offset + limit
	if end > len(groups) {
		end = len(groups)
	}
	writeV1JSON(w, flattenQueueGroups(groups[offset:end]))
}

func (a *adminState) handleSwitchLogs(w http.ResponseWriter, r *http.Request, fx *fixtureBundle) {
	var req adminclient.SwitchLogRequest
	if err := decodeJSON(r.Body, &req); err != nil {
		writeV1(w, http.StatusBadRequest, 1, err.Error(), json.RawMessage(`""`))
		return
	}

	var out []adminclient.SwitchLogItem
	for _, item := range fx.logs {
		if req.QueryArgs.SwID != 0 && item.SwID != req.QueryArgs.SwID {
			continue
		}
		if req.QueryArgs.IP != "" && item.IP != req.QueryArgs.IP {
			continue
		}
		if req.QueryArgs.Port != 0 && item.Port != req.QueryArgs.Port {
			continue
		}
		out = append(out, item)
	}
	if out == nil {
		out = []adminclient.SwitchLogItem{}
	}
	writeV1JSON(w, out)
}

func filterQueue(rows []adminclient.SwitchQueueItem, q adminclient.QueryArgs) []adminclient.SwitchQueueItem {
	var out []adminclient.SwitchQueueItem
	for _, row := range rows {
		if q.App != "" && row.App != q.App {
			continue
		}
		if q.SwitchStartTime != "" {
			if !timeAtOrAfter(row.SwitchStartTime, q.SwitchStartTime) {
				continue
			}
		}
		if q.SwitchFinishedTime != "" {
			if !timeAtOrBefore(row.SwitchFinishedTime, q.SwitchFinishedTime) {
				continue
			}
		}
		out = append(out, row)
	}
	return out
}

func groupQueueByUID(rows []adminclient.SwitchQueueItem) [][]adminclient.SwitchQueueItem {
	var groups [][]adminclient.SwitchQueueItem
	for _, r := range rows {
		last := len(groups) - 1
		if last >= 0 && groups[last][0].UID == r.UID {
			groups[last] = append(groups[last], r)
			continue
		}
		groups = append(groups, []adminclient.SwitchQueueItem{r})
	}
	return groups
}

func flattenQueueGroups(groups [][]adminclient.SwitchQueueItem) []adminclient.SwitchQueueItem {
	var out []adminclient.SwitchQueueItem
	for _, g := range groups {
		out = append(out, g...)
	}
	if out == nil {
		out = []adminclient.SwitchQueueItem{}
	}
	return out
}

func timeAtOrAfter(value, bound string) bool {
	vt, err1 := time.Parse(time.RFC3339, value)
	bt, err2 := time.Parse(time.RFC3339, bound)
	if err1 != nil || err2 != nil {
		return strings.Compare(value, bound) >= 0
	}
	return !vt.Before(bt)
}

func timeAtOrBefore(value, bound string) bool {
	vt, err1 := time.Parse(time.RFC3339, value)
	bt, err2 := time.Parse(time.RFC3339, bound)
	if err1 != nil || err2 != nil {
		return strings.Compare(value, bound) <= 0
	}
	return !vt.After(bt)
}

func decodeJSON(r io.Reader, v any) error {
	return json.NewDecoder(io.LimitReader(r, maxAdminRequestBytes)).Decode(v)
}

func writeV1JSON(w http.ResponseWriter, data any) {
	raw, err := json.Marshal(data)
	if err != nil {
		writeV1(w, http.StatusInternalServerError, 1, err.Error(), json.RawMessage(`""`))
		return
	}
	writeV1(w, http.StatusOK, 0, "", raw)
}

func writeV1(w http.ResponseWriter, httpStatus, code int, message string, data json.RawMessage) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(httpStatus)
	_ = json.NewEncoder(w).Encode(map[string]any{
		"code":    code,
		"message": message,
		"data":    data,
	})
}
