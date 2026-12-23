package config

import (
	"encoding/json"
	"os"
	"testing"
)

func TestExtractServerName(t *testing.T) {
	tests := []struct {
		url  string
		want string
	}{
		{
			url:  "https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-dbmeta-query/mcp/",
			want: "bkdbm-mcp-prod-dbmeta-query",
		},
		{
			url:  "https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-mysql-query/mcp/",
			want: "bkdbm-mcp-prod-mysql-query",
		},
		{
			url:  "https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/application/mcp/",
			want: "test-mcp-prod-mysql-query",
		},
		{
			url:  "https://example.com/mcp-servers/my-server",
			want: "my-server",
		},
		{
			url:  "https://example.com/some/other/path/",
			want: "path",
		},
		{
			// Non-standard URL: last segment is generic "mcp" suffix,
			// so it should fall back to the host's first label.
			url:  "https://bkmemory.bkapigw.example.com/prod/mcp/",
			want: "bkmemory",
		},
		{
			// Generic "sse" suffix also falls back to host first label.
			url:  "https://bkmemory.bkapigw.example.com/prod/sse",
			want: "bkmemory",
		},
	}

	for _, tt := range tests {
		got := extractServerName(tt.url)
		if got != tt.want {
			t.Errorf("extractServerName(%q) = %q, want %q", tt.url, got, tt.want)
		}
	}
}

func TestParseDBMMCPs(t *testing.T) {
	// Set BK_API_URL_TMPL so server name expansion works in tests
	os.Setenv("BK_API_URL_TMPL", "https://bkapigw.example.com")
	defer os.Unsetenv("BK_API_URL_TMPL")

	tests := []struct {
		name  string
		input string
		want  int
	}{
		{
			name:  "comma separated",
			input: "https://a.com/mcp/,https://b.com/mcp/",
			want:  2,
		},
		{
			name:  "newline separated",
			input: "https://a.com/mcp/\nhttps://b.com/mcp/",
			want:  2,
		},
		{
			name:  "space separated",
			input: "https://a.com/mcp/ https://b.com/mcp/",
			want:  2,
		},
		{
			name:  "mixed separators",
			input: "https://a.com/mcp/, https://b.com/mcp/\nhttps://c.com/mcp/",
			want:  3,
		},
		{
			name:  "empty",
			input: "",
			want:  0,
		},
		{
			name:  "non-url entries expanded as server names",
			input: "https://a.com/mcp/,my-server,https://b.com/mcp/",
			want:  3,
		},
		{
			name:  "bash array style with parentheses",
			input: "(https://a.com/mcp/ https://b.com/mcp/ https://c.com/mcp/)",
			want:  3,
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := ParseDBMMCPs(tt.input)
			if err != nil {
				t.Fatalf("ParseDBMMCPs(%q) unexpected error: %v", tt.input, err)
			}
			if len(got) != tt.want {
				t.Errorf("parseDBMMCPs(%q) returned %d URLs, want %d", tt.input, len(got), tt.want)
			}
		})
	}
}

func TestInjectDBMServers(t *testing.T) {
	// Set environment variables
	os.Setenv("DBM_MCPS", "https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-dbmeta-query/mcp/,https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-mysql-query/mcp/")
	os.Setenv("ACCESS_TOKEN", "test-token-123")
	defer os.Unsetenv("DBM_MCPS")
	defer os.Unsetenv("ACCESS_TOKEN")

	cfg := &McporterConfig{
		McpServers: make(map[string]*ServerConfig),
	}

	if err := InjectDBMServers(cfg); err != nil {
		t.Fatalf("InjectDBMServers() error: %v", err)
	}

	// Should have 2 servers injected
	if len(cfg.McpServers) != 2 {
		t.Fatalf("expected 2 servers, got %d", len(cfg.McpServers))
	}

	// Check first server
	sc, ok := cfg.McpServers["bkdbm-mcp-prod-dbmeta-query"]
	if !ok {
		t.Fatal("expected server bkdbm-mcp-prod-dbmeta-query not found")
	}
	if sc.BaseURL != "https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-dbmeta-query/mcp/" {
		t.Errorf("unexpected BaseURL: %s", sc.BaseURL)
	}
	authHeader := sc.Headers["X-Bkapi-Authorization"]
	if authHeader == "" {
		t.Fatal("expected X-Bkapi-Authorization header to be set")
	}
	if !contains(authHeader, "test-token-123") {
		t.Errorf("expected auth header to contain token, got: %s", authHeader)
	}
	if !contains(authHeader, "access_token") {
		t.Errorf("expected auth header to contain access_token key, got: %s", authHeader)
	}
}

func TestInjectDBMServers_OverrideExisting(t *testing.T) {
	os.Setenv("DBM_MCPS", "https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-dbmeta-query/mcp/")
	os.Setenv("ACCESS_TOKEN", "test-token")
	defer os.Unsetenv("DBM_MCPS")
	defer os.Unsetenv("ACCESS_TOKEN")

	cfg := &McporterConfig{
		McpServers: map[string]*ServerConfig{
			"bkdbm-mcp-prod-dbmeta-query": {
				BaseURL: "https://custom.example.com/mcp/",
			},
		},
	}

	if err := InjectDBMServers(cfg); err != nil {
		t.Fatalf("InjectDBMServers() error: %v", err)
	}

	// Environment variable should override existing server
	sc := cfg.McpServers["bkdbm-mcp-prod-dbmeta-query"]
	if sc.BaseURL != "https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-dbmeta-query/mcp/" {
		t.Errorf("existing server was NOT overridden by env var: got BaseURL %s", sc.BaseURL)
	}
}

func TestInjectDBMServers_MissingEnv(t *testing.T) {
	os.Unsetenv("DBM_MCPS")
	os.Unsetenv("ACCESS_TOKEN")
	// Point DBM_MCPS_FILE to a non-existent file to avoid reading real ~/.bkdbm_mcp_servers
	os.Setenv("DBM_MCPS_FILE", "/tmp/non_existent_bkdbm_mcp_servers_test")
	defer os.Unsetenv("DBM_MCPS_FILE")

	cfg := &McporterConfig{
		McpServers: make(map[string]*ServerConfig),
	}

	if err := InjectDBMServers(cfg); err != nil {
		t.Fatalf("InjectDBMServers() unexpected error: %v", err)
	}

	if len(cfg.McpServers) != 0 {
		t.Errorf("expected no servers injected when env vars are missing, got %d", len(cfg.McpServers))
	}
}

func TestParseDBMMCPs_ServerNames(t *testing.T) {
	// Test expanding server names with BK_API_URL_TMPL
	os.Setenv("BK_API_URL_TMPL", "https://bkapigw.example.com")
	os.Setenv("BKPAAS_ENVIRONMENT", "prod")
	defer os.Unsetenv("BK_API_URL_TMPL")
	defer os.Unsetenv("BKPAAS_ENVIRONMENT")

	got, err := ParseDBMMCPs("bkdbm-mcp-prod-mysql-query bkdbm-mcp-prod-mysql-slowlog")
	if err != nil {
		t.Fatalf("ParseDBMMCPs() error: %v", err)
	}
	if len(got) != 2 {
		t.Fatalf("expected 2 URLs, got %d: %v", len(got), got)
	}
	expected0 := "https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-mysql-query/mcp/"
	expected1 := "https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-mysql-slowlog/mcp/"
	if got[0] != expected0 {
		t.Errorf("got[0] = %q, want %q", got[0], expected0)
	}
	if got[1] != expected1 {
		t.Errorf("got[1] = %q, want %q", got[1], expected1)
	}
}

func TestParseDBMMCPs_ServerNames_DefaultEnv(t *testing.T) {
	// Test default BKPAAS_ENVIRONMENT = prod
	os.Setenv("BK_API_URL_TMPL", "https://bkapigw.example.com")
	os.Unsetenv("BKPAAS_ENVIRONMENT")
	defer os.Unsetenv("BK_API_URL_TMPL")

	got, err := ParseDBMMCPs("bkdbm-mcp-prod-mysql-query")
	if err != nil {
		t.Fatalf("ParseDBMMCPs() error: %v", err)
	}
	if len(got) != 1 {
		t.Fatalf("expected 1 URL, got %d", len(got))
	}
	expected := "https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-mysql-query/mcp/"
	if got[0] != expected {
		t.Errorf("got = %q, want %q", got[0], expected)
	}
}

func TestParseDBMMCPs_ServerNames_MissingURLTmpl(t *testing.T) {
	// Test error when BK_API_URL_TMPL is missing
	os.Unsetenv("BK_API_URL_TMPL")

	_, err := ParseDBMMCPs("bkdbm-mcp-prod-mysql-query")
	if err == nil {
		t.Fatal("expected error when BK_API_URL_TMPL is missing, got nil")
	}
	if !contains(err.Error(), "BK_API_URL_TMPL") {
		t.Errorf("error should mention BK_API_URL_TMPL, got: %v", err)
	}
}

func TestParseDBMMCPs_MixedURLsAndNames(t *testing.T) {
	// Test mixing full URLs and server names
	os.Setenv("BK_API_URL_TMPL", "https://bkapigw.example.com")
	os.Setenv("BKPAAS_ENVIRONMENT", "prod")
	defer os.Unsetenv("BK_API_URL_TMPL")
	defer os.Unsetenv("BKPAAS_ENVIRONMENT")

	input := "https://custom.example.com/mcp-servers/my-server/mcp/,bkdbm-mcp-prod-mysql-query"
	got, err := ParseDBMMCPs(input)
	if err != nil {
		t.Fatalf("ParseDBMMCPs() error: %v", err)
	}
	if len(got) != 2 {
		t.Fatalf("expected 2 URLs, got %d: %v", len(got), got)
	}
	if got[0] != "https://custom.example.com/mcp-servers/my-server/mcp/" {
		t.Errorf("got[0] = %q, unexpected", got[0])
	}
	if got[1] != "https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-mysql-query/mcp/" {
		t.Errorf("got[1] = %q, unexpected", got[1])
	}
}

func contains(s, substr string) bool {
	return len(s) >= len(substr) && (s == substr || len(s) > 0 && containsHelper(s, substr))
}

func containsHelper(s, substr string) bool {
	for i := 0; i <= len(s)-len(substr); i++ {
		if s[i:i+len(substr)] == substr {
			return true
		}
	}
	return false
}

func TestToApplicationMCPURL(t *testing.T) {
	tests := []struct {
		in   string
		want string
	}{
		{
			in:   "https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/mcp/",
			want: "https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/application/mcp/",
		},
		{
			in:   "https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/mcp",
			want: "https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/application/mcp/",
		},
		{
			in:   "https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/sse/",
			want: "https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/application/sse/",
		},
		{
			// Already application-mode: idempotent
			in:   "https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/application/mcp/",
			want: "https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/application/mcp/",
		},
		{
			// Non-standard URL without mcp-servers/ should remain unchanged
			in:   "https://bkmemory.example.com/prod/mcp/",
			want: "https://bkmemory.example.com/prod/mcp/",
		},
		{
			// Missing protocol suffix should remain unchanged
			in:   "https://example.com/mcp-servers/my-server",
			want: "https://example.com/mcp-servers/my-server",
		},
	}

	for _, tt := range tests {
		if got := toApplicationMCPURL(tt.in); got != tt.want {
			t.Errorf("toApplicationMCPURL(%q) = %q, want %q", tt.in, got, tt.want)
		}
	}
}

func TestInjectDBMServers_AppAuthMode(t *testing.T) {
	t.Setenv("ACCESS_TOKEN", "")
	t.Setenv("ACCESS_TOKEN_FILE", "/tmp/non_existent_access_token_test")
	t.Setenv("BK_APP_CODE", "test-app")
	t.Setenv("BK_APP_SECRET", "app-secret-xyz")
	t.Setenv("BKAI_USERNAME", "test_user")
	t.Setenv("TENANT_ID", "")
	t.Setenv(
		"DBM_MCPS",
		"https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/mcp/,https://bkmemory.example.com/prod/mcp/",
	)

	cfg := &McporterConfig{McpServers: make(map[string]*ServerConfig)}
	if err := InjectDBMServers(cfg); err != nil {
		t.Fatalf("InjectDBMServers() error: %v", err)
	}

	sc, ok := cfg.McpServers["test-mcp-prod-mysql-query"]
	if !ok {
		t.Fatal("expected server test-mcp-prod-mysql-query not found")
	}
	wantURL := "https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/application/mcp/"
	if sc.BaseURL != wantURL {
		t.Errorf("BaseURL = %q, want %q", sc.BaseURL, wantURL)
	}

	var auth map[string]string
	if err := json.Unmarshal([]byte(sc.Headers["X-Bkapi-Authorization"]), &auth); err != nil {
		t.Fatalf("invalid X-Bkapi-Authorization JSON: %v", err)
	}
	if auth["bk_app_code"] != "test-app" || auth["bk_app_secret"] != "app-secret-xyz" || auth["bk_username"] != "test_user" {
		t.Errorf("unexpected auth payload: %+v", auth)
	}
	if _, hasToken := auth["access_token"]; hasToken {
		t.Errorf("app-auth mode should not include access_token: %+v", auth)
	}
	if sc.Headers["X-Bk-Username"] != "test_user" {
		t.Errorf("X-Bk-Username = %q, want %q", sc.Headers["X-Bk-Username"], "test_user")
	}
	if sc.Headers["X-Bkapi-Allowed-Headers"] != "X-Bk-Username" {
		t.Errorf("X-Bkapi-Allowed-Headers = %q, want %q", sc.Headers["X-Bkapi-Allowed-Headers"], "X-Bk-Username")
	}
	if _, ok := sc.Headers["X-Bk-Tenant-Id"]; ok {
		t.Errorf("expected no X-Bk-Tenant-Id when TENANT_ID is empty")
	}

	// Non-standard URL keeps original BaseURL
	memSC, ok := cfg.McpServers["bkmemory"]
	if !ok {
		t.Fatal("expected server bkmemory not found")
	}
	if memSC.BaseURL != "https://bkmemory.example.com/prod/mcp/" {
		t.Errorf("bkmemory BaseURL should not be rewritten, got %q", memSC.BaseURL)
	}
}

func TestInjectDBMServers_AppAuthMode_MultiTenantAndUsernameFallback(t *testing.T) {
	t.Setenv("ACCESS_TOKEN", "")
	t.Setenv("ACCESS_TOKEN_FILE", "/tmp/non_existent_access_token_test")
	t.Setenv("BK_APP_CODE", "test-app")
	t.Setenv("BK_APP_SECRET", "app-secret-xyz")
	t.Setenv("BKAI_USERNAME", "")
	t.Setenv("BK_USERNAME", "fallback_user")
	t.Setenv("TENANT_ID", "system")
	t.Setenv("DBM_MCPS", "https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/mcp/")

	cfg := &McporterConfig{McpServers: make(map[string]*ServerConfig)}
	if err := InjectDBMServers(cfg); err != nil {
		t.Fatalf("InjectDBMServers() error: %v", err)
	}

	sc := cfg.McpServers["test-mcp-prod-mysql-query"]
	if sc.Headers["X-Bk-Username"] != "fallback_user" {
		t.Errorf("X-Bk-Username = %q, want %q", sc.Headers["X-Bk-Username"], "fallback_user")
	}
	if sc.Headers["X-Bk-Tenant-Id"] != "system" {
		t.Errorf("X-Bk-Tenant-Id = %q, want %q", sc.Headers["X-Bk-Tenant-Id"], "system")
	}
	if sc.Headers["X-Bkapi-Allowed-Headers"] != "X-Bk-Username,X-Bk-Tenant-Id" {
		t.Errorf("X-Bkapi-Allowed-Headers = %q, want %q", sc.Headers["X-Bkapi-Allowed-Headers"], "X-Bk-Username,X-Bk-Tenant-Id")
	}
}

func TestInjectDBMServers_AppAuthMode_WithoutUsername(t *testing.T) {
	t.Setenv("ACCESS_TOKEN", "")
	t.Setenv("ACCESS_TOKEN_FILE", "/tmp/non_existent_access_token_test")
	t.Setenv("BK_APP_CODE", "test-app")
	t.Setenv("BK_APP_SECRET", "app-secret-xyz")
	t.Setenv("BKAI_USERNAME", "")
	t.Setenv("BK_USERNAME", "")
	t.Setenv("TENANT_ID", "")
	t.Setenv("DBM_MCPS", "https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/mcp/")

	cfg := &McporterConfig{McpServers: make(map[string]*ServerConfig)}
	if err := InjectDBMServers(cfg); err != nil {
		t.Fatalf("InjectDBMServers() error: %v", err)
	}

	sc := cfg.McpServers["test-mcp-prod-mysql-query"]
	var auth map[string]string
	if err := json.Unmarshal([]byte(sc.Headers["X-Bkapi-Authorization"]), &auth); err != nil {
		t.Fatalf("invalid JSON: %v", err)
	}
	if _, hasUser := auth["bk_username"]; hasUser {
		t.Errorf("expected bk_username omitted when username is empty, got %+v", auth)
	}
	if _, ok := sc.Headers["X-Bk-Username"]; ok {
		t.Errorf("expected X-Bk-Username omitted when username is empty")
	}
	if _, ok := sc.Headers["X-Bkapi-Allowed-Headers"]; ok {
		t.Errorf("expected X-Bkapi-Allowed-Headers omitted when no forwarded headers")
	}
}

func TestInjectDBMServers_AccessTokenTakesPriorityOverAppAuth(t *testing.T) {
	t.Setenv("ACCESS_TOKEN", "user-token-999")
	t.Setenv("BK_APP_CODE", "test-app")
	t.Setenv("BK_APP_SECRET", "app-secret-xyz")
	t.Setenv("BKAI_USERNAME", "test_user")
	t.Setenv("TENANT_ID", "tenant-a")
	t.Setenv("DBM_MCPS", "https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/mcp/")

	cfg := &McporterConfig{McpServers: make(map[string]*ServerConfig)}
	if err := InjectDBMServers(cfg); err != nil {
		t.Fatalf("InjectDBMServers() error: %v", err)
	}

	sc := cfg.McpServers["test-mcp-prod-mysql-query"]
	wantURL := "https://bk-apigateway.example.com/prod/api/v2/mcp-servers/test-mcp-prod-mysql-query/mcp/"
	if sc.BaseURL != wantURL {
		t.Errorf("BaseURL = %q, want %q (user token mode should not rewrite to /application/)", sc.BaseURL, wantURL)
	}
	var auth map[string]string
	if err := json.Unmarshal([]byte(sc.Headers["X-Bkapi-Authorization"]), &auth); err != nil {
		t.Fatalf("invalid JSON: %v", err)
	}
	if auth["access_token"] != "user-token-999" || len(auth) != 1 {
		t.Errorf("expected only access_token in auth, got %+v", auth)
	}
	if _, ok := sc.Headers["X-Bk-Username"]; ok {
		t.Errorf("user token mode should not set X-Bk-Username")
	}
	if sc.Headers["X-Bkapi-Allowed-Headers"] != "X-Bk-Tenant-Id" {
		t.Errorf("X-Bkapi-Allowed-Headers = %q, want %q", sc.Headers["X-Bkapi-Allowed-Headers"], "X-Bk-Tenant-Id")
	}
}
