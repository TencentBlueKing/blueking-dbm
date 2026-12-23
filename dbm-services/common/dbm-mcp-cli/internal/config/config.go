package config

// McporterConfig represents the top-level mcporter configuration.
type McporterConfig struct {
	McpServers map[string]*ServerConfig `json:"mcpServers"`
	Imports    []string                 `json:"imports,omitempty"`
}

// ServerConfig represents a single MCP server definition.
type ServerConfig struct {
	// Description of the server.
	Description string `json:"description,omitempty"`

	// HTTP/SSE transport endpoints (any one is sufficient).
	BaseURL   string `json:"baseUrl,omitempty"`
	URL       string `json:"url,omitempty"`
	ServerURL string `json:"serverUrl,omitempty"`

	// Stdio transport.
	Command string   `json:"command,omitempty"`
	Args    []string `json:"args,omitempty"`
	Cwd     string   `json:"cwd,omitempty"`

	// Environment variables for stdio command.
	Env map[string]string `json:"env,omitempty"`

	// HTTP headers (for HTTP/SSE transport).
	Headers map[string]string `json:"headers,omitempty"`

	// Tool filtering.
	AllowedTools []string `json:"allowedTools,omitempty"`
	BlockedTools []string `json:"blockedTools,omitempty"`
}

// GetEndpoint returns the effective HTTP endpoint URL from the server config.
// It checks baseUrl, url, and serverUrl in order.
func (s *ServerConfig) GetEndpoint() string {
	if s.BaseURL != "" {
		return s.BaseURL
	}
	if s.URL != "" {
		return s.URL
	}
	return s.ServerURL
}

// IsStdio returns true if this server config uses stdio transport.
func (s *ServerConfig) IsStdio() bool {
	return s.Command != ""
}

// IsHTTP returns true if this server config uses HTTP/SSE transport.
func (s *ServerConfig) IsHTTP() bool {
	return s.GetEndpoint() != ""
}
