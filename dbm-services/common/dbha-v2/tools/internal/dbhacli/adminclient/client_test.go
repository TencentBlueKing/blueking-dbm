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

package adminclient

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func newServer(t *testing.T, handler http.HandlerFunc) *Client {
	t.Helper()

	srv := httptest.NewServer(handler)
	t.Cleanup(srv.Close)

	return New(strings.TrimPrefix(srv.URL, "http://"), 5*time.Second)
}

func TestNormalizeEndpoint(t *testing.T) {
	t.Parallel()

	for in, want := range map[string]string{
		"127.0.0.1:50060":         "http://127.0.0.1:50060",
		"http://127.0.0.1:50060/": "http://127.0.0.1:50060",
		" https://localhost:1 ":   "https://localhost:1",
	} {
		if got := NormalizeEndpoint(in); got != want {
			t.Errorf("NormalizeEndpoint(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestListHaServersSuccess(t *testing.T) {
	t.Parallel()

	c := newServer(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || r.URL.Path != pathHaServers {
			t.Errorf("unexpected request: %s %s", r.Method, r.URL.Path)
		}
		_, _ = io.WriteString(w, `{"data":{"servers":[{"role":"admin","id":"a1","ips":["127.0.0.1"]}],`+
			`"ips":["127.0.0.1"]},"code":0,"message":""}`)
	})

	list, err := c.ListHaServers(context.Background())
	if err != nil {
		t.Fatalf("ListHaServers failed: %v", err)
	}

	if len(list.Servers) != 1 || list.Servers[0].Role != "admin" || list.IPs[0] != "127.0.0.1" {
		t.Fatalf("unexpected list: %+v", list)
	}
}

func TestAdminErrors(t *testing.T) {
	t.Parallel()

	for _, tc := range []struct {
		name   string
		status int
		body   string
		want   string
	}{
		{"business code", http.StatusOK, `{"data":"","code":1,"message":"boom"}`, "code: 1, message: boom"},
		{"400 v1 body", http.StatusBadRequest, `{"data":"","code":1,"message":"app is not valid"}`,
			"http_status: 400, message: app is not valid"},
		{"503 empty body", http.StatusServiceUnavailable, "", "http_status: 503, message: Service Unavailable"},
		{"404 text body", http.StatusNotFound, "404 page not found", "message: 404 page not found"},
		{"bad json", http.StatusOK, "not-json", "decode admin response failed"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()

			c := newServer(t, func(w http.ResponseWriter, _ *http.Request) {
				w.WriteHeader(tc.status)
				_, _ = io.WriteString(w, tc.body)
			})

			_, err := c.ListHaServers(context.Background())
			if err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("err: %v, want contains %q", err, tc.want)
			}
		})
	}
}

func TestListSwitchQueueRequestBody(t *testing.T) {
	t.Parallel()

	c := newServer(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || r.URL.Path != pathSwitchQueue {
			t.Errorf("unexpected request: %s %s", r.Method, r.URL.Path)
		}

		var req SwitchLogRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			t.Errorf("decode body failed: %v", err)
		}

		if req.QueryArgs.App != "100" || req.PageArgs.Limit != 10 || req.PageArgs.Offset != 20 {
			t.Errorf("unexpected body: %+v", req)
		}

		_, _ = io.WriteString(w, `{"data":[{"uid":3,"ip":"127.0.0.1","port":3306}],"code":0,"message":""}`)
	})

	items, err := c.ListSwitchQueue(context.Background(), SwitchLogRequest{
		QueryArgs: QueryArgs{App: "100"}, PageArgs: PageArgs{Limit: 10, Offset: 20},
	})
	if err != nil || len(items) != 1 || items[0].UID != 3 {
		t.Fatalf("ListSwitchQueue = %+v, %v", items, err)
	}
}

func TestContextCancelAbortsRequest(t *testing.T) {
	t.Parallel()

	release := make(chan struct{})
	c := newServer(t, func(w http.ResponseWriter, r *http.Request) {
		select {
		case <-r.Context().Done():
		case <-release:
		}
	})
	defer close(release)

	ctx, cancel := context.WithCancel(context.Background())
	go func() {
		time.Sleep(50 * time.Millisecond)
		cancel()
	}()

	start := time.Now()
	if _, err := c.ListSwitchLogs(ctx, SwitchLogRequest{}); err == nil {
		t.Fatal("canceled request must fail")
	}

	if time.Since(start) > 3*time.Second {
		t.Fatal("request was not aborted by context cancel")
	}
}
