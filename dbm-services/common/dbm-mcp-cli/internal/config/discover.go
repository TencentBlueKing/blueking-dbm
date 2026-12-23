package config

import (
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
)

// defaultImports lists the default editor sources to import from.
var defaultImports = []string{
	"cursor",
	"claude-code",
	"claude-desktop",
	"codex",
	"windsurf",
	"opencode",
	"vscode",
}

// Discover finds and loads the merged configuration from all sources.
// Priority: explicit config > home config > project config, then imports.
func Discover(explicitConfig, rootDir string) (*McporterConfig, error) {
	// If explicit config is provided, use only that
	if explicitConfig != "" {
		return loadConfigFile(explicitConfig)
	}

	merged := &McporterConfig{
		McpServers: make(map[string]*ServerConfig),
	}

	// Load home-level config
	homeConfig := findHomeConfig()
	if homeConfig != "" {
		if cfg, err := loadConfigFile(homeConfig); err == nil {
			mergeConfig(merged, cfg)
		}
	}

	// Load project-level config
	if rootDir == "" {
		rootDir, _ = os.Getwd()
	}
	projectConfig := filepath.Join(rootDir, "config", "mcporter.json")
	if cfg, err := loadConfigFile(projectConfig); err == nil {
		mergeConfig(merged, cfg)
	}

	// Determine imports list
	imports := merged.Imports
	if imports == nil {
		imports = defaultImports
	}

	// Import from editors
	for _, source := range imports {
		if editorCfg := loadEditorConfig(source, rootDir); editorCfg != nil {
			// Editor configs have lowest priority - don't override existing
			for name, sc := range editorCfg.McpServers {
				if _, exists := merged.McpServers[name]; !exists {
					merged.McpServers[name] = sc
				}
			}
		}
	}

	// Inject DBM MCP servers from environment variables (DBM_MCPS + ACCESS_TOKEN)
	if err := InjectDBMServers(merged); err != nil {
		return nil, err
	}

	// Expand environment variables in all server configs
	for _, sc := range merged.McpServers {
		ExpandServerEnv(sc)
	}

	return merged, nil
}

// findHomeConfig returns the path to the home-level config file.
func findHomeConfig() string {
	// Check XDG_CONFIG_HOME first
	if xdg := os.Getenv("XDG_CONFIG_HOME"); xdg != "" {
		for _, name := range []string{"mcporter.jsonc", "mcporter.json"} {
			p := filepath.Join(xdg, "mcporter", name)
			if fileExists(p) {
				return p
			}
		}
	}

	// Fallback to ~/.mcporter/
	home, err := os.UserHomeDir()
	if err != nil {
		return ""
	}
	for _, name := range []string{"mcporter.jsonc", "mcporter.json"} {
		p := filepath.Join(home, ".mcporter", name)
		if fileExists(p) {
			return p
		}
	}
	return ""
}

// loadConfigFile loads and parses a single config file.
func loadConfigFile(path string) (*McporterConfig, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var cfg McporterConfig
	if err := ParseJSONC(data, &cfg); err != nil {
		return nil, err
	}
	if cfg.McpServers == nil {
		cfg.McpServers = make(map[string]*ServerConfig)
	}
	return &cfg, nil
}

// mergeConfig merges src into dst. src entries override dst entries with the same name.
func mergeConfig(dst, src *McporterConfig) {
	for name, sc := range src.McpServers {
		dst.McpServers[name] = sc
	}
	if src.Imports != nil {
		dst.Imports = src.Imports
	}
}

// loadEditorConfig loads MCP server configuration from a specific editor.
func loadEditorConfig(source, rootDir string) *McporterConfig {
	paths := getEditorConfigPaths(source, rootDir)
	for _, p := range paths {
		if cfg, err := loadEditorFile(p, source); err == nil && len(cfg.McpServers) > 0 {
			return cfg
		}
	}
	return nil
}

// loadEditorFile loads an editor config file and extracts MCP server definitions.
func loadEditorFile(path, source string) (*McporterConfig, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}

	// Most editors use the same format: { "mcpServers": { ... } }
	// Some (like claude-code settings) nest it differently
	var raw map[string]interface{}
	if err := ParseJSONC(data, &raw); err != nil {
		return nil, err
	}

	// Try direct mcpServers key
	cfg := &McporterConfig{McpServers: make(map[string]*ServerConfig)}

	if servers, ok := raw["mcpServers"]; ok {
		if err := remarshalServers(servers, cfg); err == nil {
			return cfg, nil
		}
	}

	// For claude-code settings.json format
	if servers, ok := raw["mcpServers"]; ok {
		if err := remarshalServers(servers, cfg); err == nil {
			return cfg, nil
		}
	}

	return cfg, nil
}

// remarshalServers converts a raw interface{} servers map back into typed ServerConfigs.
func remarshalServers(servers interface{}, cfg *McporterConfig) error {
	serversMap, ok := servers.(map[string]interface{})
	if !ok {
		return nil
	}
	for name, v := range serversMap {
		data, err := marshalJSON(v)
		if err != nil {
			continue
		}
		var sc ServerConfig
		if err := ParseJSONC(data, &sc); err != nil {
			continue
		}
		cfg.McpServers[name] = &sc
	}
	return nil
}

func marshalJSON(v interface{}) ([]byte, error) {
	return json.Marshal(v)
}

// getEditorConfigPaths returns candidate config file paths for a given editor.
func getEditorConfigPaths(source, rootDir string) []string {
	home, _ := os.UserHomeDir()
	if home == "" {
		return nil
	}

	switch source {
	case "cursor":
		return cursorPaths(home, rootDir)
	case "claude-code":
		return claudeCodePaths(home, rootDir)
	case "claude-desktop":
		return claudeDesktopPaths(home)
	case "codex":
		return codexPaths(home, rootDir)
	case "windsurf":
		return windsurfPaths(home)
	case "opencode":
		return opencodePaths(home, rootDir)
	case "vscode":
		return vscodePaths(home)
	}
	return nil
}

func cursorPaths(home, rootDir string) []string {
	paths := []string{}
	if rootDir != "" {
		paths = append(paths, filepath.Join(rootDir, ".cursor", "mcp.json"))
	}
	switch runtime.GOOS {
	case "darwin":
		paths = append(paths, filepath.Join(home, "Library", "Application Support", "Cursor", "User", "mcp.json"))
	case "linux":
		paths = append(paths, filepath.Join(home, ".config", "Cursor", "User", "mcp.json"))
	}
	return paths
}

func claudeCodePaths(home, rootDir string) []string {
	paths := []string{}
	if rootDir != "" {
		paths = append(paths,
			filepath.Join(rootDir, ".claude", "settings.local.json"),
			filepath.Join(rootDir, ".claude", "settings.json"),
			filepath.Join(rootDir, ".claude", "mcp.json"),
		)
	}
	paths = append(paths,
		filepath.Join(home, ".claude", "settings.local.json"),
		filepath.Join(home, ".claude", "settings.json"),
		filepath.Join(home, ".claude", "mcp.json"),
	)
	return paths
}

func claudeDesktopPaths(home string) []string {
	switch runtime.GOOS {
	case "darwin":
		return []string{
			filepath.Join(home, "Library", "Application Support", "Claude", "claude_desktop_config.json"),
		}
	case "linux":
		return []string{
			filepath.Join(home, ".config", "Claude", "claude_desktop_config.json"),
		}
	}
	return nil
}

func codexPaths(home, rootDir string) []string {
	paths := []string{}
	if rootDir != "" {
		paths = append(paths, filepath.Join(rootDir, ".codex", "config.json"))
	}
	paths = append(paths, filepath.Join(home, ".codex", "config.json"))
	return paths
}

func windsurfPaths(home string) []string {
	switch runtime.GOOS {
	case "darwin":
		return []string{
			filepath.Join(home, ".codeium", "windsurf", "mcp_config.json"),
		}
	case "linux":
		return []string{
			filepath.Join(home, ".codeium", "windsurf", "mcp_config.json"),
		}
	}
	return nil
}

func opencodePaths(home, rootDir string) []string {
	paths := []string{}
	if rootDir != "" {
		paths = append(paths,
			filepath.Join(rootDir, "opencode.jsonc"),
			filepath.Join(rootDir, "opencode.json"),
		)
	}
	if xdg := os.Getenv("XDG_CONFIG_HOME"); xdg != "" {
		paths = append(paths, filepath.Join(xdg, "opencode", "config.json"))
	}
	paths = append(paths, filepath.Join(home, ".config", "opencode", "config.json"))
	return paths
}

func vscodePaths(home string) []string {
	switch runtime.GOOS {
	case "darwin":
		return []string{
			filepath.Join(home, "Library", "Application Support", "Code", "User", "mcp.json"),
			filepath.Join(home, "Library", "Application Support", "Code - Insiders", "User", "mcp.json"),
		}
	case "linux":
		return []string{
			filepath.Join(home, ".config", "Code", "User", "mcp.json"),
			filepath.Join(home, ".config", "Code - Insiders", "User", "mcp.json"),
		}
	}
	return nil
}

// fileExists checks if a file exists at the given path (unexported).
func fileExists(path string) bool {
	_, err := os.Stat(path)
	return err == nil
}

// FileExists checks if a file exists at the given path (exported).
func FileExists(path string) bool {
	return fileExists(path)
}
