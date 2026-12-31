package handler

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"dbm-services/common/go-pubpkg/errno"
	"dbm-services/mysql/db-simulation/app/tmysqlver"
)

func TestNewRewriteHTTPClientHasTimeoutsAndDefaultTransportDefaults(t *testing.T) {
	cli := newRewriteHTTPClient()
	require.NotNil(t, cli)
	assert.Equal(t, rewriteTimeout, cli.Timeout)

	tr, ok := cli.Transport.(*http.Transport)
	require.True(t, ok, "expected *http.Transport cloned from http.DefaultTransport")
	assert.Equal(t, rewriteResponseHeaderTimeout, tr.ResponseHeaderTimeout)
	assert.NotNil(t, tr.DialContext, "cloned transport should retain DefaultTransport DialContext")
	assert.Greater(t, tr.TLSHandshakeTimeout, time.Duration(0))
}

func TestRewriteSQLFileValidationReturnsErrInputParameterCode(t *testing.T) {
	gin.SetMode(gin.TestMode)
	engine := gin.New()
	engine.Use(func(c *gin.Context) {
		c.Set("request_id", "req-test-123")
		c.Next()
	})
	h := &SQLRewriteHandler{}
	h.RegisterRouter(engine)

	cases := []struct {
		name string
		body map[string]interface{}
	}{
		{
			name: "invalid sql_file traversal",
			body: map[string]interface{}{
				"bk_repo_base_path": "mysql/rewrite",
				"sql_file":          "../evil.sql",
			},
		},
		{
			name: "invalid bk_repo_base_path query injection",
			body: map[string]interface{}{
				"bk_repo_base_path": "mysql/rewrite?overwrite=false",
				"sql_file":          "schema.sql",
			},
		},
		{
			name: "invalid upload_path fragment injection",
			body: map[string]interface{}{
				"bk_repo_base_path": "mysql/rewrite",
				"sql_file":          "schema.sql",
				"upload_path":       "mysql/out#frag",
			},
		},
		{
			name: "invalid upload_file_name percent escape",
			body: map[string]interface{}{
				"bk_repo_base_path": "mysql/rewrite",
				"sql_file":          "schema.sql",
				"upload_file_name":  "out%2f.sql",
			},
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			raw, err := json.Marshal(tc.body)
			require.NoError(t, err)
			req := httptest.NewRequest(http.MethodPost, "/syntax/rewrite/file", bytes.NewReader(raw))
			req.Header.Set("Content-Type", "application/json")
			rec := httptest.NewRecorder()
			engine.ServeHTTP(rec, req)

			require.Equal(t, http.StatusOK, rec.Code)
			var resp Response
			require.NoError(t, json.Unmarshal(rec.Body.Bytes(), &resp))
			assert.Equal(t, errno.ErrInputParameter.Code, resp.Code, "expected ErrInputParameter code, got %d (%s)", resp.Code, resp.Message)
		})
	}
}

func TestRewriteSQLFileParamBindsVersion(t *testing.T) {
	var param RewriteSQLFileParam
	raw := []byte(`{"bk_repo_base_path":"mysql/dts_schema/100","sql_file":"a.sql","version":"MySQL-8.0"}`)
	require.NoError(t, json.Unmarshal(raw, &param))
	assert.Equal(t, "MySQL-8.0", param.Version)
	assert.Equal(t, []string{"8.0.18"}, tmysqlver.Rebuild([]string{param.Version}))
}
