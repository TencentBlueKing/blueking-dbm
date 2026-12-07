package atommongodb

import (
	"archive/tar"
	"compress/gzip"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"dbm-services/mongodb/db-tools/mongo-toolkit-go/toolkit/logical"
)

func TestShouldIncludeMigrateNS(t *testing.T) {
	filter := logical.NewNsFilter([]string{"*"}, []string{"admin", "config", "local"}, []string{"*"}, nil)
	if shouldIncludeMigrateNS("admin.system.users", filter, nil) {
		t.Fatal("system db should be skipped")
	}
	if shouldIncludeMigrateNS("app.system.profile", filter, nil) {
		t.Fatal("system.* collection should be skipped")
	}
	if shouldIncludeMigrateNS("mongoshake.ckpt_mongodts123", filter, nil) {
		t.Fatal("mongoshake checkpoint collection should be skipped")
	}
	if !shouldIncludeMigrateNS("app.orders", filter, nil) {
		t.Fatal("user collection should be included")
	}
	if !shouldIncludeMigrateNS("app.orders", filter, []string{"app", "logs.events"}) {
		t.Fatal("db whitelist should match app.orders")
	}
	if shouldIncludeMigrateNS("logs.other", filter, []string{"app", "logs.events"}) {
		t.Fatal("coll whitelist should reject logs.other")
	}
}

func TestBuildAndFormatMigrateCatalogLog(t *testing.T) {
	now := time.Date(2026, 12, 3, 10, 30, 0, 0, time.UTC)
	report := buildMigrateCatalogReport(
		[]migrateCollInfo{
			{
				DB: "shop", Collection: "orders", NS: "shop.orders", Type: "collection",
				Docs: 1000, DataBytes: 204800, StorageBytes: 102400, IndexBytes: 32768, IndexCount: 3,
				Sharded: true, ShardKey: "{tenant:1}", ChunkCount: 2,
				ShardChunks: map[string]int{"s2": 1, "s1": 1},
			},
			{
				DB: "shop", Collection: "audit", NS: "shop.audit", Type: "collection",
				Docs: 200, DataBytes: 40960, StorageBytes: 20480, IndexBytes: 8192, IndexCount: 2,
			},
			{
				DB: "logs", Collection: "events", NS: "logs.events", Type: "view",
			},
		},
		true,
		map[string]string{"root_id": "abc123", "ticket_id": "136", "source_cluster": "src.db"},
		now,
	)
	if report.DBCount != 2 || report.CollCount != 3 || report.ShardedCount != 1 || report.TotalDocs != 1200 {
		t.Fatalf("unexpected report totals: %+v", report)
	}
	text := formatMigrateCatalogLog(report)
	for _, want := range []string{
		"ticket_id: 136",
		"summary: dbs=2 collections=3 sharded=1 docs=1200",
		"db=shop collections=2 sharded=1 docs=1200",
		"ns=shop.orders type=collection docs=1000",
		"key={tenant:1} chunks=2 dist={s1:1,s2:1}",
		"ns=logs.events type=view docs=0",
	} {
		if !strings.Contains(text, want) {
			t.Fatalf("catalog log missing %q:\n%s", want, text)
		}
	}
}

func TestCollectAndPackMigrateLogsExcludesConf(t *testing.T) {
	work := t.TempDir()
	if err := os.MkdirAll(filepath.Join(work, "logs"), 0755); err != nil {
		t.Fatal(err)
	}
	mustWrite := func(rel, body string) string {
		p := filepath.Join(work, rel)
		if err := os.WriteFile(p, []byte(body), 0644); err != nil {
			t.Fatal(err)
		}
		return p
	}
	mustWrite("logs/mongoshake.log", "line1\nline2\n")
	mustWrite("logs/migrate-catalog-abc123.log", "catalog in logs dir\n")
	mustWrite("collector.stdout", "stdout output\n")
	mustWrite("collector.start_ts", `{"s1":{"t":100,"i":1}}`)
	confPath := mustWrite("collector.conf", "mongo_urls = mongodb://secret:pwd@host:27001\n")
	extraPath := mustWrite("extra-note.log", "extra content\n")

	// Even if collector.conf is passed in extraFiles, it must never be packed.
	files := collectWorkDirLogFiles(work, []string{confPath, extraPath})
	archive := filepath.Join(work, "migrate-logs-test.tar.gz")
	if _, err := writeMigrateLogsTarGz(archive, files); err != nil {
		t.Fatal(err)
	}

	got := map[string]string{}
	f, err := os.Open(archive)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	gz, err := gzip.NewReader(f)
	if err != nil {
		t.Fatal(err)
	}
	defer gz.Close()
	tr := tar.NewReader(gz)
	for {
		hdr, err := tr.Next()
		if err == io.EOF {
			break
		}
		if err != nil {
			t.Fatal(err)
		}
		body, err := io.ReadAll(tr)
		if err != nil {
			t.Fatal(err)
		}
		got[hdr.Name] = string(body)
	}
	if _, leaked := got["collector.conf"]; leaked {
		t.Fatal("collector.conf with credentials must NEVER be packed into migrate logs")
	}
	for _, want := range []string{
		"logs/mongoshake.log",
		"logs/migrate-catalog-abc123.log",
		"collector.stdout",
		"collector.start_ts",
		"extra-note.log",
	} {
		if got[want] == "" {
			t.Fatalf("expected %s in archive, got keys %+v", want, got)
		}
	}
	// Empty workDir + extraFiles (used by logical data migrate) also works.
	extraOnly := collectWorkDirLogFiles("", []string{extraPath})
	if len(extraOnly) != 1 || extraOnly[0].ArchiveName != "extra-note.log" {
		t.Fatalf("expected extra-only list, got %+v", extraOnly)
	}
}

func TestMigrateLogUploadToMockBkRepo(t *testing.T) {
	var gotMethod, gotPath string
	var gotLen int
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotMethod = r.Method
		gotPath = r.URL.Path
		body, _ := io.ReadAll(r.Body)
		gotLen = len(body)
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"code":0,"message":"ok","data":{"fullPath":"` + gotPath + `"}}`))
	}))
	defer srv.Close()

	work := t.TempDir()
	logFile := filepath.Join(work, "migrate-catalog-abc123.log")
	if err := os.WriteFile(logFile, []byte("hello catalog\n"), 0644); err != nil {
		t.Fatal(err)
	}
	job := &mongoMigrateLogJob{param: &mongoMigrateLogParam{
		UploadDetail: UploadBkRepoParam{
			BkCloudId: 0,
			FileServer: FileServer{
				URL:        srv.URL,
				Project:    "blueking",
				Bucket:     "dbm",
				Username:   "u",
				Password:   "p",
				UploadPath: "mongodb-migrate-log/3/abc123",
			},
		},
	}}
	if err := job.uploadIfConfigured(logFile, "migrate catalog log"); err != nil {
		t.Fatalf("uploadIfConfigured failed: %v", err)
	}
	if gotMethod != http.MethodPut || gotLen != len("hello catalog\n") ||
		gotPath != "/generic/blueking/dbm/mongodb-migrate-log/3/abc123/migrate-catalog-abc123.log" {
		t.Fatalf("unexpected upload request: method=%s path=%s len=%d", gotMethod, gotPath, gotLen)
	}
}
