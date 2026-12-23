package runtime

import (
	"dbm-services/common/dbm-mcp-cli/internal/config"
)

// AdhocOptions holds ad-hoc connection parameters from CLI flags.
type AdhocOptions struct {
	HTTPURL string
	Stdio   string
	Name    string
}

// BuildAdhocConfig creates a ServerConfig from ad-hoc CLI flags.
// Returns nil if no ad-hoc options were provided.
func BuildAdhocConfig(opts AdhocOptions) *config.ServerConfig {
	if opts.HTTPURL == "" && opts.Stdio == "" {
		return nil
	}

	sc := &config.ServerConfig{}

	if opts.HTTPURL != "" {
		sc.BaseURL = opts.HTTPURL
	} else if opts.Stdio != "" {
		// Parse the stdio command string
		sc.Command = opts.Stdio
	}

	return sc
}

// InjectAdhocServer adds an ad-hoc server config into the runtime config.
// Returns the effective server name.
func InjectAdhocServer(cfg *config.McporterConfig, opts AdhocOptions) string {
	sc := BuildAdhocConfig(opts)
	if sc == nil {
		return ""
	}

	name := opts.Name
	if name == "" {
		if opts.HTTPURL != "" {
			name = "adhoc-http"
		} else {
			name = "adhoc-stdio"
		}
	}

	if cfg.McpServers == nil {
		cfg.McpServers = make(map[string]*config.ServerConfig)
	}
	cfg.McpServers[name] = sc
	return name
}
