package config

import (
	"encoding/json"
	"os"
	"path/filepath"
)

// Scope determines where the config is written.
type Scope string

const (
	ScopeHome    Scope = "home"
	ScopeProject Scope = "project"
)

// ConfigPaths returns the resolved config file path for the given scope.
func ConfigPaths(scope Scope, rootDir string) string {
	switch scope {
	case ScopeHome:
		return homeConfigPath()
	case ScopeProject:
		if rootDir == "" {
			rootDir, _ = os.Getwd()
		}
		return filepath.Join(rootDir, "config", "mcporter.json")
	}
	return ""
}

// homeConfigPath returns the path for the home-level config, creating directories if needed.
func homeConfigPath() string {
	if xdg := os.Getenv("XDG_CONFIG_HOME"); xdg != "" {
		return filepath.Join(xdg, "mcporter", "mcporter.json")
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return ""
	}
	return filepath.Join(home, ".mcporter", "mcporter.json")
}

// LoadOrCreateConfig loads an existing config file, or returns an empty config if not found.
func LoadOrCreateConfig(path string) (*McporterConfig, error) {
	if !fileExists(path) {
		return &McporterConfig{
			McpServers: make(map[string]*ServerConfig),
		}, nil
	}
	return loadConfigFile(path)
}

// SaveConfig writes the config to the specified path, creating directories as needed.
func SaveConfig(cfg *McporterConfig, path string) error {
	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0755); err != nil {
		return err
	}

	data, err := json.MarshalIndent(cfg, "", "  ")
	if err != nil {
		return err
	}
	data = append(data, '\n')
	return os.WriteFile(path, data, 0644)
}

// AddServer adds a server definition to the config file at the given scope.
func AddServer(name string, sc *ServerConfig, scope Scope, rootDir string) error {
	path := ConfigPaths(scope, rootDir)
	cfg, err := LoadOrCreateConfig(path)
	if err != nil {
		return err
	}
	cfg.McpServers[name] = sc
	return SaveConfig(cfg, path)
}

// RemoveServer removes a server definition from the config file at the given scope.
// Returns true if the server was found and removed.
func RemoveServer(name string, scope Scope, rootDir string) (bool, error) {
	path := ConfigPaths(scope, rootDir)
	cfg, err := LoadOrCreateConfig(path)
	if err != nil {
		return false, err
	}
	if _, exists := cfg.McpServers[name]; !exists {
		return false, nil
	}
	delete(cfg.McpServers, name)
	return true, SaveConfig(cfg, path)
}

// FindServerSource determines which config file a server came from.
// Returns the scope and path, or empty if not found locally.
func FindServerSource(name string, rootDir string) (Scope, string) {
	// Check project config
	projectPath := ConfigPaths(ScopeProject, rootDir)
	if cfg, err := LoadOrCreateConfig(projectPath); err == nil {
		if _, exists := cfg.McpServers[name]; exists {
			return ScopeProject, projectPath
		}
	}

	// Check home config
	homePath := ConfigPaths(ScopeHome, rootDir)
	if cfg, err := LoadOrCreateConfig(homePath); err == nil {
		if _, exists := cfg.McpServers[name]; exists {
			return ScopeHome, homePath
		}
	}

	return "", ""
}

// GetEditorSource checks if a server name comes from an editor import.
// Returns the editor source name if found, or empty string.
func GetEditorSource(name string, rootDir string) string {
	for _, source := range defaultImports {
		if editorCfg := loadEditorConfig(source, rootDir); editorCfg != nil {
			if _, exists := editorCfg.McpServers[name]; exists {
				return source
			}
		}
	}
	return ""
}

// ListEditorServers returns all servers from a specific editor import source.
func ListEditorServers(source string, rootDir string) map[string]*ServerConfig {
	if editorCfg := loadEditorConfig(source, rootDir); editorCfg != nil {
		return editorCfg.McpServers
	}
	return nil
}

// ValidateConfig checks a config file for common errors and returns a list of issues.
func ValidateConfig(path string) []string {
	var issues []string

	if !fileExists(path) {
		issues = append(issues, "config file not found: "+path)
		return issues
	}

	data, err := os.ReadFile(path)
	if err != nil {
		issues = append(issues, "cannot read file: "+err.Error())
		return issues
	}

	var cfg McporterConfig
	if err := ParseJSONC(data, &cfg); err != nil {
		issues = append(issues, "JSON parse error: "+err.Error())
		return issues
	}

	if cfg.McpServers == nil {
		issues = append(issues, "no mcpServers key found")
		return issues
	}

	for name, sc := range cfg.McpServers {
		if sc == nil {
			issues = append(issues, name+": null server definition")
			continue
		}
		if !sc.IsHTTP() && !sc.IsStdio() {
			issues = append(issues, name+": no transport configured (missing command or url)")
		}
		if sc.IsStdio() && sc.IsHTTP() {
			issues = append(issues, name+": both stdio and HTTP transport configured (ambiguous)")
		}
	}

	return issues
}
