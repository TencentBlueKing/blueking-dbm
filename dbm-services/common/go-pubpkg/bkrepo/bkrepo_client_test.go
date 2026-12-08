package bkrepo_test

import (
	"bytes"
	"context"
	"crypto/md5"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"testing"

	"dbm-services/common/go-pubpkg/bkrepo"
)

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(req *http.Request) (*http.Response, error) {
	return f(req)
}

func jsonResponse(status int, payload interface{}) *http.Response {
	raw, _ := json.Marshal(payload)
	return &http.Response{
		StatusCode: status,
		Header:     make(http.Header),
		Body:       io.NopCloser(bytes.NewReader(raw)),
	}
}

func TestBkRepoClientUploadUsesClientAndContext(t *testing.T) {
	dir := t.TempDir()
	srcFile := filepath.Join(dir, "rewritten.sql")
	content := []byte("CREATE TABLE t1 (id INT PRIMARY KEY);\n")
	if err := os.WriteFile(srcFile, content, 0640); err != nil {
		t.Fatalf("write temp file: %v", err)
	}

	var called bool
	var gotURL string
	var gotBody []byte
	client := &bkrepo.BkRepoClient{
		BkRepoEndpoint:  "https://bkrepo.example.com/bkrepo",
		BkRepoProject:   "blueking",
		BkRepoPubBucket: "generic-local",
		BkRepoUser:      "tester",
		BkRepoPwd:       "secret",
		Client: &http.Client{
			Transport: roundTripFunc(func(req *http.Request) (*http.Response, error) {
				called = true
				gotURL = req.URL.String()
				var err error
				gotBody, err = io.ReadAll(req.Body)
				if err != nil {
					return nil, err
				}
				return jsonResponse(http.StatusOK, map[string]interface{}{
					"code":    0,
					"message": "ok",
					"data":    map[string]interface{}{"sha256": "abc"},
				}), nil
			}),
		},
	}

	resp, err := client.UploadWithContext(context.Background(), srcFile, "out.sql", "/mysql/rewrite/")
	if err != nil {
		t.Fatalf("UploadWithContext failed: %v", err)
	}
	if !called {
		t.Fatalf("expected custom http.Client transport to be used for UploadWithContext")
	}
	if resp == nil || resp.Code != 0 {
		t.Fatalf("unexpected upload response: %+v", resp)
	}
	wantURL := "https://bkrepo.example.com/bkrepo/generic/blueking/generic-local/mysql/rewrite/out.sql"
	if gotURL != wantURL {
		t.Fatalf("unexpected upload URL: got %q, want %q", gotURL, wantURL)
	}
	if !bytes.Equal(gotBody, content) {
		t.Fatalf("unexpected uploaded body: got %q, want %q", string(gotBody), string(content))
	}

	// Canceled context must abort via request context.
	cancelCtx, cancel := context.WithCancel(context.Background())
	cancel()
	client.Client = &http.Client{
		Transport: roundTripFunc(func(req *http.Request) (*http.Response, error) {
			return nil, req.Context().Err()
		}),
	}
	if _, err := client.UploadWithContext(cancelCtx, srcFile, "out.sql", "/mysql/rewrite/"); err == nil {
		t.Fatalf("expected UploadWithContext with canceled context to fail")
	}
}

func TestBkRepoClientDownloadAndQueryURLConsistency(t *testing.T) {
	dir := t.TempDir()
	payload := []byte("SELECT 1;\n")
	sum := md5.Sum(payload)
	md5Hex := hex.EncodeToString(sum[:])

	var urls []string
	client := &bkrepo.BkRepoClient{
		BkRepoEndpoint:  "https://bkrepo.example.com",
		BkRepoProject:   "proj",
		BkRepoPubBucket: "bucket",
		BkRepoUser:      "u",
		BkRepoPwd:       "p",
		Client: &http.Client{
			Transport: roundTripFunc(func(req *http.Request) (*http.Response, error) {
				if err := req.Context().Err(); err != nil {
					return nil, err
				}
				urls = append(urls, req.URL.String())
				if req.URL.Query().Get("download") == "true" {
					return &http.Response{
						StatusCode: http.StatusOK,
						Header:     make(http.Header),
						Body:       io.NopCloser(bytes.NewReader(payload)),
					}, nil
				}
				return jsonResponse(http.StatusOK, map[string]interface{}{
					"code":    0,
					"message": "ok",
					"data": map[string]interface{}{
						"name":   "test.sql",
						"md5":    md5Hex,
						"sha256": "deadbeef",
						"size":   len(payload),
					},
				}), nil
			}),
		},
	}

	if err := client.DownloadWithContext(context.Background(), "mysql/dir", "test.sql", dir); err != nil {
		t.Fatalf("DownloadWithContext failed: %v", err)
	}
	if len(urls) != 2 {
		t.Fatalf("expected 2 requests (download + node detail), got %d: %v", len(urls), urls)
	}
	if urls[0] != "https://bkrepo.example.com/generic/proj/bucket/mysql/dir/test.sql?download=true" {
		t.Fatalf("unexpected download URL: %s", urls[0])
	}
	if urls[1] != "https://bkrepo.example.com/repository/api/node/detail/proj/bucket/mysql/dir/test.sql" {
		t.Fatalf("unexpected node detail URL: %s", urls[1])
	}
	gotBytes, err := os.ReadFile(filepath.Join(dir, "test.sql"))
	if err != nil {
		t.Fatalf("read downloaded file: %v", err)
	}
	if !bytes.Equal(gotBytes, payload) {
		t.Fatalf("downloaded content mismatch: got %q, want %q", string(gotBytes), string(payload))
	}
}
