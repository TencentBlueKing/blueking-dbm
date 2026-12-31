package rewrite

import (
	"bytes"
	"context"
	"crypto/md5"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"dbm-services/common/go-pubpkg/bkrepo"
	"dbm-services/common/go-pubpkg/errno"
)

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(req *http.Request) (*http.Response, error) {
	return f(req)
}

func jsonHTTPResponse(payload interface{}) *http.Response {
	raw, _ := json.Marshal(payload)
	return &http.Response{
		StatusCode: http.StatusOK,
		Header:     make(http.Header),
		Body:       io.NopCloser(bytes.NewReader(raw)),
	}
}

// TestHelperFakeTmysqlParse acts as a deterministic fake tmysqlparse binary when invoked by writeFakeParserBin.
func TestHelperFakeTmysqlParse(t *testing.T) {
	if os.Getenv("FAKE_TMYSQLPARSE") != "1" {
		return
	}
	var args []string
	for i, a := range os.Args {
		if a == "--" {
			args = os.Args[i+1:]
			break
		}
	}
	for _, a := range args {
		if a == "--help" {
			fmt.Println("  --output-rewrite-sql  Generate <input>_rewrite.sql with shard key comments")
			os.Exit(0)
		}
	}

	var sqlFile, outPath, mysqlVersion string
	var withRewrite bool
	for _, a := range args {
		switch {
		case strings.HasPrefix(a, "--sql-file="):
			sqlFile = strings.TrimPrefix(a, "--sql-file=")
		case strings.HasPrefix(a, "--output-path="):
			outPath = strings.TrimPrefix(a, "--output-path=")
		case strings.HasPrefix(a, "--mysql-version="):
			mysqlVersion = strings.TrimPrefix(a, "--mysql-version=")
		case a == "--output-rewrite-sql":
			withRewrite = true
		}
	}

	src, err := os.ReadFile(sqlFile)
	if err != nil {
		fmt.Fprintf(os.Stderr, "read sql file: %v\n", err)
		os.Exit(1)
	}
	if strings.Contains(string(src), "utf8mb4_0900_ai_ci") && !strings.HasPrefix(mysqlVersion, "8.") {
		ndjson := `{"query_id":1,"command":"","line":1,"error_line":30,"query_string":"CREATE TABLE t2 (...) COLLATE=utf8mb4_0900_ai_ci","error_code":1273,"error_msg":"Unknown collation: 'utf8mb4_0900_ai_ci'"}` + "\n"
		_ = os.WriteFile(outPath, []byte(ndjson), 0640)
		if withRewrite {
			_ = os.WriteFile(rewriteFilePath(sqlFile), nil, 0640)
		}
		os.Exit(0)
	}
	if strings.Contains(string(src), "INVALID_SQL") {
		ndjson := `{"query_id":1,"command":"","line":1,"error_line":7,"query_string":"INVALID_SQL","error_code":1064,"error_msg":"syntax error near INVALID_SQL"}` + "\n"
		_ = os.WriteFile(outPath, []byte(ndjson), 0640)
		if withRewrite {
			_ = os.WriteFile(rewriteFilePath(sqlFile), nil, 0640)
		}
		os.Exit(0)
	}

	ndjson := strings.Join([]string{
		`{"query_id":1,"command":"create_table","line":3,"table_name":"orders","shard_key":"order_id","query_string":"CREATE TABLE orders (order_id INT PRIMARY KEY)"}`,
		`{"min_mysql_version":null,"max_mysql_version":null}`,
	}, "\n") + "\n"
	if err := os.WriteFile(outPath, []byte(ndjson), 0640); err != nil {
		fmt.Fprintf(os.Stderr, "write output: %v\n", err)
		os.Exit(1)
	}
	if withRewrite {
		rewritten := string(src) + "/* rewritten shard_key=order_id */\n"
		if err := os.WriteFile(rewriteFilePath(sqlFile), []byte(rewritten), 0640); err != nil {
			fmt.Fprintf(os.Stderr, "write rewrite sql: %v\n", err)
			os.Exit(1)
		}
	}
	os.Exit(0)
}

func writeFakeParserBin(t *testing.T) string {
	t.Helper()
	exe, err := os.Executable()
	require.NoError(t, err)
	script := filepath.Join(t.TempDir(), "fake-tmysqlparse.sh")
	body := fmt.Sprintf("#!/bin/sh\nexec env FAKE_TMYSQLPARSE=1 %q -test.run=^TestHelperFakeTmysqlParse$ -- \"$@\"\n", exe)
	require.NoError(t, os.WriteFile(script, []byte(body), 0755))
	return script
}

func TestRunIsolatesInternalMetaFilesFromUserFilenames(t *testing.T) {
	parserBin := writeFakeParserBin(t)
	sourceSQL := []byte("CREATE TABLE orders (order_id INT PRIMARY KEY);\n")
	sum := md5.Sum(sourceSQL)
	sourceMD5 := hex.EncodeToString(sum[:])

	var uploadedBytes []byte
	var uploadedSHA256 string
	client := &bkrepo.BkRepoClient{
		BkRepoEndpoint:  "https://bkrepo.example.com",
		BkRepoProject:   "proj",
		BkRepoPubBucket: "bucket",
		BkRepoUser:      "u",
		BkRepoPwd:       "p",
		Client: &http.Client{
			Transport: roundTripFunc(func(req *http.Request) (*http.Response, error) {
				switch {
				case req.Method == http.MethodGet && req.URL.Query().Get("download") == "true":
					return &http.Response{
						StatusCode: http.StatusOK,
						Header:     make(http.Header),
						Body:       io.NopCloser(bytes.NewReader(sourceSQL)),
					}, nil
				case req.Method == http.MethodGet && strings.HasSuffix(req.URL.Path, "/dump.json"):
					return jsonHTTPResponse(map[string]interface{}{
						"code":    0,
						"message": "ok",
						"data": map[string]interface{}{
							"name":   "dump.json",
							"md5":    sourceMD5,
							"sha256": sha256Hex(sourceSQL),
							"size":   len(sourceSQL),
						},
					}), nil
				case req.Method == http.MethodGet && strings.HasSuffix(req.URL.Path, "/verify.json"):
					if uploadedSHA256 == "" {
						return jsonHTTPResponse(map[string]interface{}{
							"code":    250107,
							"message": "node not found",
						}), nil
					}
					return jsonHTTPResponse(map[string]interface{}{
						"code":    0,
						"message": "ok",
						"data": map[string]interface{}{
							"name":   "verify.json",
							"sha256": uploadedSHA256,
							"size":   len(uploadedBytes),
						},
					}), nil
				case req.Method == http.MethodPut:
					var err error
					uploadedBytes, err = io.ReadAll(req.Body)
					require.NoError(t, err)
					uploadedSHA256 = sha256Hex(uploadedBytes)
					return jsonHTTPResponse(map[string]interface{}{
						"code":    0,
						"message": "ok",
						"data":    map[string]interface{}{"sha256": uploadedSHA256},
					}), nil
				default:
					return nil, fmt.Errorf("unexpected request: %s %s", req.Method, req.URL.String())
				}
			}),
		},
	}

	// Both collision names triggered together: SQLFile="dump.json", UploadFileName="verify.json".
	res, err := Run(context.Background(), Spec{
		BasePath:       "mysql/in",
		SQLFile:        "dump.json",
		UploadPath:     "mysql/out",
		UploadFileName: "verify.json",
		Workdir:        t.TempDir(),
		ParserBin:      parserBin,
		DryRun:         false,
		Client:         client,
	})
	require.NoError(t, err)
	assert.Equal(t, UploadSuccess, res.Upload.Status)
	wantRewritten := string(sourceSQL) + "/* rewritten shard_key=order_id */\n"
	assert.Equal(t, wantRewritten, string(uploadedBytes), "uploaded content must be rewritten SQL, not NDJSON")
	assert.Equal(t, sha256Hex([]byte(wantRewritten)), res.RewrittenSHA256)
}

func TestRunPropagatesContextCancellationToBkRepo(t *testing.T) {
	parserBin := writeFakeParserBin(t)
	ctx, cancel := context.WithCancel(context.Background())

	client := &bkrepo.BkRepoClient{
		BkRepoEndpoint:  "https://bkrepo.example.com",
		BkRepoProject:   "proj",
		BkRepoPubBucket: "bucket",
		Client: &http.Client{
			Transport: roundTripFunc(func(req *http.Request) (*http.Response, error) {
				cancel()
				return nil, req.Context().Err()
			}),
		},
	}

	_, err := Run(ctx, Spec{
		BasePath:       "mysql/in",
		SQLFile:        "schema.sql",
		UploadPath:     "mysql/out",
		UploadFileName: "schema_rewritten.sql",
		Workdir:        t.TempDir(),
		ParserBin:      parserBin,
		DryRun:         false,
		Client:         client,
	})
	require.Error(t, err)
	assert.True(t, errors.Is(err, context.Canceled), "expected context.Canceled, got: %v", err)
}

func TestSyntaxFailuresPrefersErrorLineAndFallsBackToLine(t *testing.T) {
	lines := []parsedLine{
		{Line: 0, ErrorLine: 42, ErrorCode: 1064, ErrorMsg: "err1", QueryString: "BAD 1"},
		{Line: 10, ErrorLine: 15, ErrorCode: 1064, ErrorMsg: "err2", QueryString: "BAD 2"},
		{Line: 8, ErrorLine: 0, ErrorCode: 1064, ErrorMsg: "err3", QueryString: "BAD 3"},
		{Line: 20, ErrorLine: 0, ErrorCode: 0, Command: "create_table"},
	}
	failures := syntaxFailures(lines)
	require.Len(t, failures, 3)
	assert.Equal(t, int64(42), failures[0].Line)
	assert.Equal(t, int64(15), failures[1].Line)
	assert.Equal(t, int64(8), failures[2].Line)
}

func TestRunSyntaxErrorReportsErrorLineAndErrno(t *testing.T) {
	parserBin := writeFakeParserBin(t)
	workdir := t.TempDir()
	require.NoError(t, os.WriteFile(filepath.Join(workdir, "bad.sql"), []byte("INVALID_SQL;\n"), 0640))

	res, err := Run(context.Background(), Spec{
		BasePath:       "mysql/in",
		SQLFile:        "bad.sql",
		UploadPath:     "mysql/out",
		UploadFileName: "bad_rewritten.sql",
		Workdir:        workdir,
		ParserBin:      parserBin,
		DryRun:         true,
	})
	require.Error(t, err)
	code, _ := errno.DecodeErr(err)
	assert.Equal(t, errno.ErrInputParameter.Code, code)
	require.Len(t, res.Syntax.Failures, 1)
	assert.Equal(t, int64(7), res.Syntax.Failures[0].Line)
}

func TestReadParseLinesHandlesOversizedLineWithoutTrailingNewline(t *testing.T) {
	// Verify lines larger than 64 MiB (previous bufio.Scanner ceiling) and without trailing '\n' succeed.
	dir := t.TempDir()
	ndjsonPath := filepath.Join(dir, "huge.ndjson")
	f, err := os.Create(ndjsonPath)
	require.NoError(t, err)

	const payloadLen = 65 * 1024 * 1024
	_, err = f.WriteString(`{"command":"create_table","line":1,"table_name":"big","query_string":"`)
	require.NoError(t, err)
	chunk := bytes.Repeat([]byte("A"), 1024*1024)
	for written := 0; written < payloadLen; written += len(chunk) {
		_, err = f.Write(chunk)
		require.NoError(t, err)
	}
	_, err = f.WriteString(`"}`) // intentionally no trailing newline
	require.NoError(t, err)
	require.NoError(t, f.Close())

	lines, err := readParseLines(ndjsonPath)
	require.NoError(t, err)
	require.Len(t, lines, 1)
	assert.Equal(t, "big", lines[0].TableName)
	assert.Len(t, lines[0].QueryString, payloadLen)
}

func TestRunRejectsSpecialURLCharactersWithErrInputParameter(t *testing.T) {
	_, err := Run(context.Background(), Spec{
		BasePath:       "mysql/in?inject=1",
		SQLFile:        "a.sql",
		UploadPath:     "mysql/out",
		UploadFileName: "a_rewritten.sql",
		Workdir:        t.TempDir(),
		DryRun:         true,
	})
	require.Error(t, err)
	code, _ := errno.DecodeErr(err)
	assert.Equal(t, errno.ErrInputParameter.Code, code)
}

func TestParserArgsIncludesMySQLVersionWhenSet(t *testing.T) {
	withVer := parserArgs("/tmp/a.sql", "/tmp/out.json", "8.0.18", 1024, true)
	assert.Contains(t, withVer, "--mysql-version=8.0.18")
	assert.Contains(t, withVer, "--output-rewrite-sql")

	withoutVer := parserArgs("/tmp/a.sql", "/tmp/out.json", "", 1024, false)
	for _, arg := range withoutVer {
		assert.False(t, strings.HasPrefix(arg, "--mysql-version="), "unexpected version arg: %s", arg)
	}
}

func TestRunPassesVersionToParserAndVerify(t *testing.T) {
	parserBin := writeFakeParserBin(t)
	sqlContent := []byte("CREATE TABLE t2 (id BIGINT PRIMARY KEY) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;\n")

	t.Run("with 8.0 version passes source parse and rewrite verify", func(t *testing.T) {
		dir := t.TempDir()
		require.NoError(t, os.WriteFile(filepath.Join(dir, "v8.sql"), sqlContent, 0640))

		res, err := Run(context.Background(), Spec{
			BasePath:       "mysql/in",
			SQLFile:        "v8.sql",
			UploadPath:     "mysql/out",
			UploadFileName: "v8_rewritten.sql",
			Version:        "8.0.18",
			Workdir:        dir,
			ParserBin:      parserBin,
			DryRun:         true,
		})
		require.NoError(t, err)
		assert.True(t, res.Syntax.Passed)
		assert.Equal(t, UploadSkipped, res.Upload.Status)
	})

	t.Run("without version fails on 8.0 collation", func(t *testing.T) {
		dir := t.TempDir()
		require.NoError(t, os.WriteFile(filepath.Join(dir, "v8.sql"), sqlContent, 0640))

		res, err := Run(context.Background(), Spec{
			BasePath:       "mysql/in",
			SQLFile:        "v8.sql",
			UploadPath:     "mysql/out",
			UploadFileName: "v8_rewritten.sql",
			Workdir:        dir,
			ParserBin:      parserBin,
			DryRun:         true,
		})
		require.Error(t, err)
		assert.False(t, res.Syntax.Passed)
		require.Len(t, res.Syntax.Failures, 1)
		assert.Equal(t, 1273, res.Syntax.Failures[0].ErrorCode)
	})
}
