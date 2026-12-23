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
	"sync"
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
		if ct := r.Header.Get("Content-Type"); ct != "" {
			t.Errorf("GET request must not carry Content-Type, got %q", ct)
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
		if ct := r.Header.Get("Content-Type"); ct != "application/json" {
			t.Errorf("POST Content-Type = %q, want application/json", ct)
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

type deadlineTransport struct {
	http.RoundTripper
	t *testing.T
}

func (d deadlineTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	if deadline, ok := req.Context().Deadline(); ok {
		d.t.Errorf("zero timeout added a deadline to %s: %s", req.Method, deadline)
	}
	return d.RoundTripper.RoundTrip(req)
}

func TestZeroTimeoutAddsNoDeadline(t *testing.T) {
	// Keep this test serial: inspect the outgoing context without waiting for hanet's default timeout.
	original := http.DefaultTransport
	http.DefaultTransport = deadlineTransport{original, t}
	t.Cleanup(func() { http.DefaultTransport = original })

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, `{"data":null,"code":0}`)
	}))
	defer srv.Close()
	c := New(srv.URL, 0)
	if _, err := c.ListHaServers(context.Background()); err != nil {
		t.Fatal(err)
	}
	if _, err := c.ListSwitchLogs(context.Background(), SwitchLogRequest{}); err != nil {
		t.Fatal(err)
	}
}

func TestClientTimeout(t *testing.T) {
	t.Parallel()

	release := make(chan struct{})
	srv := httptest.NewServer(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) {
		select {
		case <-r.Context().Done():
		case <-release:
		}
	}))
	t.Cleanup(func() {
		close(release)
		srv.Close()
	})

	short := New(srv.URL, 50*time.Millisecond)
	guard, stop := context.WithTimeout(context.Background(), 3*time.Second)
	defer stop()
	start := time.Now()
	_, err := short.ListHaServers(guard)
	if err == nil || !strings.Contains(err.Error(), context.DeadlineExceeded.Error()) {
		t.Fatalf("short timeout err = %v, want call admin api failed", err)
	}
	if time.Since(start) > 2*time.Second {
		t.Fatalf("short timeout took %v, expected prompt failure", time.Since(start))
	}

	noTimeout := New(srv.URL, 0)
	ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancel()

	start = time.Now()
	if _, err := noTimeout.ListHaServers(ctx); err == nil {
		t.Fatal("zero-timeout client must still honor caller context deadline")
	}
	if time.Since(start) > 2*time.Second {
		t.Fatalf("caller deadline took %v, expected prompt failure", time.Since(start))
	}
}

func TestNilContextReturnsError(t *testing.T) {
	t.Parallel()

	c := New("127.0.0.1:50060", 50*time.Millisecond)
	var nilCtx context.Context
	if _, err := c.ListHaServers(nilCtx); err == nil || !strings.Contains(err.Error(), "nil context") {
		t.Fatalf("nil context err = %v, want nil context error", err)
	}
}

func TestTruncatedBodyReportsCallError(t *testing.T) {
	t.Parallel()

	c := newServer(t, func(w http.ResponseWriter, _ *http.Request) {
		hj, ok := w.(http.Hijacker)
		if !ok {
			t.Error("response writer does not support hijack")
			return
		}
		conn, rw, err := hj.Hijack()
		if err != nil {
			t.Errorf("hijack failed: %v", err)
			return
		}
		_, _ = rw.WriteString("HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{\"data\":")
		_ = rw.Flush()
		_ = conn.Close()
	})

	_, err := c.ListHaServers(context.Background())
	if err == nil || !strings.Contains(err.Error(), "call admin api failed") {
		t.Fatalf("truncated body err = %v, want call admin api failed", err)
	}
}

func TestConcurrentGetAndPost(t *testing.T) {
	t.Parallel()

	c := newServer(t, func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case http.MethodGet:
			if ct := r.Header.Get("Content-Type"); ct != "" {
				t.Errorf("concurrent GET carried Content-Type %q", ct)
			}
			_, _ = io.WriteString(w, `{"data":{"servers":[],"ips":[]},"code":0,"message":""}`)
		case http.MethodPost:
			if ct := r.Header.Get("Content-Type"); ct != "application/json" {
				t.Errorf("concurrent POST Content-Type = %q", ct)
			}
			_, _ = io.WriteString(w, `{"data":[],"code":0,"message":""}`)
		default:
			t.Errorf("unexpected method: %s", r.Method)
		}
	})

	var wg sync.WaitGroup
	for range 8 {
		wg.Add(2)
		go func() {
			defer wg.Done()
			if _, err := c.ListHaServers(context.Background()); err != nil {
				t.Errorf("GET failed: %v", err)
			}
		}()
		go func() {
			defer wg.Done()
			if _, err := c.ListSwitchQueue(context.Background(), SwitchLogRequest{}); err != nil {
				t.Errorf("POST failed: %v", err)
			}
		}()
	}
	wg.Wait()
}
