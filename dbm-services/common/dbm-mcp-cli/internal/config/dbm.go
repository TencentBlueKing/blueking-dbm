package config

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

// InjectDBMServers reads DBM_MCPS environment variable and resolves access token,
// then injects the corresponding MCP server configurations into the config.
//
// DBM_MCPS is a comma-separated (or newline/space-separated) list of MCP server URLs
// or server names (without http prefix).
//
// If entries are not HTTP URLs, they are treated as server names and expanded using:
//   - BK_API_URL_TMPL env var (e.g. "https://bkapigw.example.com")
//   - BKPAAS_ENVIRONMENT env var (default "prod")
//
// Access token resolution order:
//  1. ACCESS_TOKEN env var (if already set, use directly)
//  2. ~/.bkdbm_access_token file
//
// For each URL, it extracts the server name from the URL path (the segment after "mcp-servers/")
// and creates a ServerConfig with the appropriate X-Bkapi-Authorization header.
//
// Multi-tenant: if the TENANT_ID environment variable is set (non-empty), the
// X-Bk-Tenant-Id header and X-Bkapi-Allowed-Headers: "X-Bk-Tenant-Id" are added
// so the API gateway forwards the tenant id to the upstream MCP server.
//
// Environment variable servers override same-name servers from config file.
func InjectDBMServers(cfg *McporterConfig) error {
	mcpsRaw := resolveDBMMCPs()

	if mcpsRaw == "" {
		return nil
	}

	urls, err := ParseDBMMCPs(mcpsRaw)
	if err != nil {
		return err
	}
	if len(urls) == 0 {
		return nil
	}

	accessToken := resolveAccessToken()
	BuildDBMServers(cfg, urls, accessToken)
	return nil
}

// resolveDBMMCPs resolves the DBM MCP server list from multiple sources:
//  1. DBM_MCPS env var
//  2. DBM_MCPS_FILE env var (or default ~/.bkdbm_mcp_servers)
func resolveDBMMCPs() string {
	// 1. DBM_MCPS env var takes priority
	if raw := os.Getenv("DBM_MCPS"); raw != "" {
		return raw
	}

	// 2. Read from file
	mcpsFile := os.Getenv("DBM_MCPS_FILE")
	if mcpsFile == "" {
		mcpsFile = "~/.bkdbm_mcp_servers"
	}
	// Expand ~ to home directory
	if strings.HasPrefix(mcpsFile, "~/") {
		if home, err := os.UserHomeDir(); err == nil {
			mcpsFile = filepath.Join(home, mcpsFile[2:])
		}
	}
	if data, err := os.ReadFile(mcpsFile); err == nil {
		raw := strings.TrimSpace(string(data))
		if raw != "" {
			return raw
		}
	}

	return ""
}

// resolveAccessToken resolves the access token from multiple sources:
//  1. ACCESS_TOKEN env var
//  2. ~/.bkdbm_access_token file
func resolveAccessToken() string {
	// 1. ACCESS_TOKEN takes highest priority
	if token := os.Getenv("ACCESS_TOKEN"); token != "" {
		return token
	}

	// 2. Read from ~/.bkdbm_access_token file
	tokenFile := os.Getenv("ACCESS_TOKEN_FILE")
	if tokenFile == "" {
		tokenFile = "~/.bkdbm_access_token"
	}
	// Expand ~ to home directory
	if strings.HasPrefix(tokenFile, "~/") {
		if home, err := os.UserHomeDir(); err == nil {
			tokenFile = filepath.Join(home, tokenFile[2:])
		}
	}
	if data, err := os.ReadFile(tokenFile); err == nil {
		token := strings.TrimSpace(string(data))
		if token != "" {
			return token
		}
	}

	return ""
}

type dbmAppAuth struct {
	appCode   string
	appSecret string
	username  string
}

func resolveAppAuth() dbmAppAuth {
	username := strings.TrimSpace(os.Getenv("BKAI_USERNAME"))
	if username == "" {
		username = strings.TrimSpace(os.Getenv("BK_USERNAME"))
	}
	return dbmAppAuth{
		appCode:   strings.TrimSpace(os.Getenv("BK_APP_CODE")),
		appSecret: strings.TrimSpace(os.Getenv("BK_APP_SECRET")),
		username:  username,
	}
}

func (a dbmAppAuth) enabled() bool {
	return a.appCode != "" && a.appSecret != ""
}

// toApplicationMCPURL rewrites a standard BlueKing APIGW MCP server URL into
// its application-mode endpoint by inserting the "/application/" segment before
// the trailing "/mcp/" or "/sse/" suffix.
// Non-standard URLs (without "mcp-servers/") or URLs already containing
// "/application/" are returned unchanged.
func toApplicationMCPURL(rawURL string) string {
	if !strings.Contains(rawURL, "mcp-servers/") || strings.Contains(rawURL, "/application/") {
		return rawURL
	}
	trimmed := strings.TrimRight(rawURL, "/")
	idx := strings.LastIndex(trimmed, "/")
	if idx <= 0 {
		return rawURL
	}
	suffix := trimmed[idx+1:]
	if suffix != "mcp" && suffix != "sse" {
		return rawURL
	}
	return trimmed[:idx] + "/application/" + suffix + "/"
}

func marshalBkapiAuth(payload map[string]string) string {
	data, err := json.Marshal(payload)
	if err != nil {
		return "{}"
	}
	return string(data)
}

// BuildDBMServers injects DBM MCP server configs into cfg for the given urls and token.
// This is the underlying logic used by both InjectDBMServers and genconfig.
//
// Authentication mode priority:
//  1. User token mode when accessToken is non-empty (preserves existing behavior).
//  2. App-scoped mode when accessToken is empty and both BK_APP_CODE and BK_APP_SECRET are set:
//     rewrites APIGW MCP URLs to "/application/{mcp|sse}/", sets bk_app_code/bk_app_secret
//     (and bk_username if BKAI_USERNAME/BK_USERNAME is set) in X-Bkapi-Authorization,
//     and forwards X-Bk-Username via X-Bkapi-Allowed-Headers.
func BuildDBMServers(cfg *McporterConfig, urls []string, accessToken string) {
	appAuth := resolveAppAuth()
	useAppAuth := accessToken == "" && appAuth.enabled()

	var authHeader string
	if useAppAuth {
		authPayload := map[string]string{
			"bk_app_code":   appAuth.appCode,
			"bk_app_secret": appAuth.appSecret,
		}
		if appAuth.username != "" {
			authPayload["bk_username"] = appAuth.username
		}
		authHeader = marshalBkapiAuth(authPayload)
	} else {
		authHeader = marshalBkapiAuth(map[string]string{
			"access_token": accessToken,
		})
	}

	// Multi-tenant support: pass tenant id via header when TENANT_ID is set.
	// X-Bkapi-Allowed-Headers tells the API gateway which custom headers to forward upstream.
	tenantID := strings.TrimSpace(os.Getenv("TENANT_ID"))

	for _, url := range urls {
		name := extractServerName(url)
		if name == "" {
			continue
		}

		targetURL := url
		headers := map[string]string{
			"X-Bkapi-Authorization": authHeader,
		}
		var allowedHeaders []string
		if useAppAuth {
			targetURL = toApplicationMCPURL(url)
			if appAuth.username != "" {
				headers["X-Bk-Username"] = appAuth.username
				allowedHeaders = append(allowedHeaders, "X-Bk-Username")
			}
		}
		if tenantID != "" {
			headers["X-Bk-Tenant-Id"] = tenantID
			allowedHeaders = append(allowedHeaders, "X-Bk-Tenant-Id")
		}
		if len(allowedHeaders) > 0 {
			headers["X-Bkapi-Allowed-Headers"] = strings.Join(allowedHeaders, ",")
		}

		// Environment variable takes priority over config file
		cfg.McpServers[name] = &ServerConfig{
			BaseURL: targetURL,
			Headers: headers,
		}
	}
}

// ParseDBMMCPs parses the DBM_MCPS environment variable value into a list of URLs.
// It supports comma-separated, newline-separated, and space-separated formats.
// It also handles bash-array-style syntax like "(s1 s2 s3)", must be quoted.
//
// Entries can be:
//   - Full URLs starting with http:// or https://
//   - Server names (e.g. "bkdbm-mcp-prod-mysql-query") which will be expanded
//     using BK_API_URL_TMPL and BKPAAS_ENVIRONMENT env vars.
func ParseDBMMCPs(raw string) ([]string, error) {
	// Strip surrounding parentheses to handle bash-array-style: (s1 s2 s3)
	raw = strings.TrimSpace(raw)
	if strings.HasPrefix(raw, "(") && strings.HasSuffix(raw, ")") {
		raw = raw[1 : len(raw)-1]
	}

	// Normalize separators: replace newlines with commas, then split by comma
	raw = strings.ReplaceAll(raw, "\n", ",")
	raw = strings.ReplaceAll(raw, "\r", ",")

	parts := strings.Split(raw, ",")
	var urls []string
	var needsExpand []string

	for _, part := range parts {
		// Further split by whitespace to handle space-separated lists
		fields := strings.Fields(part)
		for _, f := range fields {
			f = strings.TrimSpace(f)
			if f == "" {
				continue
			}
			if strings.HasPrefix(f, "http://") || strings.HasPrefix(f, "https://") {
				urls = append(urls, f)
			} else {
				// Treat as server name, need to expand
				needsExpand = append(needsExpand, f)
			}
		}
	}

	// Expand server names to full URLs
	if len(needsExpand) > 0 {
		baseURL := os.Getenv("BK_API_URL_TMPL")
		if baseURL == "" {
			return nil, fmt.Errorf("BK_API_URL_TMPL environment variable is required when DBM_MCPS contains non-URL server names: %v", needsExpand)
		}
		// Some environments set BK_API_URL_TMPL with {api_name} placeholder,
		// e.g. "http://{api_name}.bkapigw.example.com". Replace it with "bk-apigateway".
		if strings.Contains(baseURL, "{api_name}") {
			baseURL = strings.ReplaceAll(baseURL, "{api_name}", "bk-apigateway")
		}
		baseURL = strings.TrimRight(baseURL, "/")

		env := os.Getenv("BKPAAS_ENVIRONMENT")
		if env == "" {
			env = "prod"
		}

		for _, name := range needsExpand {
			// Format: <BK_API_URL_TMPL>/<env>/api/v2/mcp-servers/<name>/mcp/
			fullURL := fmt.Sprintf("%s/%s/api/v2/mcp-servers/%s/mcp/", baseURL, env, name)
			urls = append(urls, fullURL)
		}
	}

	return urls, nil
}

// genericPathSuffixes are trailing path segments that do NOT identify a
// specific MCP server (they are protocol/endpoint suffixes). When the last
// path segment is one of these, we fall back to the host's first label.
var genericPathSuffixes = map[string]bool{
	"mcp": true,
	"sse": true,
}

// extractServerName extracts the MCP server name from a URL.
// For standard URLs like "https://host/prod/api/v2/mcp-servers/bkdbm-mcp-prod-xxx/mcp/",
// it extracts "bkdbm-mcp-prod-xxx" (the segment after "mcp-servers/").
//
// For non-standard URLs without the "mcp-servers/" marker, it falls back to the
// last path segment. But when that last segment is a generic endpoint suffix
// (e.g. "mcp" / "sse"), it instead uses the first label of the host, so that
// "https://bkmemory.bkapigw.example.com/prod/mcp/" resolves to "bkmemory" rather
// than the meaningless "mcp".
func extractServerName(url string) string {
	const marker = "mcp-servers/"
	if idx := strings.Index(url, marker); idx != -1 {
		rest := url[idx+len(marker):]
		// Take everything before the next "/"
		if slashIdx := strings.Index(rest, "/"); slashIdx >= 0 {
			return rest[:slashIdx]
		}
		return rest
	}

	// Fallback: use the last path segment (excluding trailing slashes).
	lastSeg := ""
	trimmed := strings.TrimRight(url, "/")
	if lastSlash := strings.LastIndex(trimmed, "/"); lastSlash >= 0 {
		lastSeg = trimmed[lastSlash+1:]
	}

	// If the last segment is a generic endpoint suffix (or empty), use the
	// first label of the host instead (e.g. "bkmemory").
	if lastSeg == "" || genericPathSuffixes[lastSeg] {
		if host := extractHostFirstLabel(url); host != "" {
			return host
		}
	}
	return lastSeg
}

// extractHostFirstLabel returns the first label of the host component of a URL.
// e.g. "https://bkmemory.bkapigw.example.com/prod/mcp/" -> "bkmemory".
func extractHostFirstLabel(url string) string {
	s := url
	// Strip scheme.
	if i := strings.Index(s, "://"); i >= 0 {
		s = s[i+3:]
	}
	// Host ends at the first "/".
	if i := strings.Index(s, "/"); i >= 0 {
		s = s[:i]
	}
	// Strip credentials if present (user:pass@host).
	if i := strings.LastIndex(s, "@"); i >= 0 {
		s = s[i+1:]
	}
	// Strip port.
	if i := strings.Index(s, ":"); i >= 0 {
		s = s[:i]
	}
	// First DNS label.
	if i := strings.Index(s, "."); i >= 0 {
		return s[:i]
	}
	return s
}
