package cmd

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"github.com/fatih/color"
	"github.com/spf13/cobra"

	"dbm-services/common/dbm-mcp-cli/internal/config"
)

// ─── config (parent) ─────────────────────────────────────────────────────────

var configCmd = &cobra.Command{
	Use:   "config",
	Short: "Manage MCP server configuration",
	Long: `Manage MCP server configuration — add, remove, list, import, and inspect
server definitions stored in local config files or imported from editors.`,
}

func init() {
	rootCmd.AddCommand(configCmd)
	configCmd.AddCommand(configListCmd)
	configCmd.AddCommand(configGetCmd)
	configCmd.AddCommand(configAddCmd)
	configCmd.AddCommand(configRemoveCmd)
	configCmd.AddCommand(configImportCmd)
	configCmd.AddCommand(configDoctorCmd)
}

// ─── config list ─────────────────────────────────────────────────────────────

var (
	configListSource string
)

var configListCmd = &cobra.Command{
	Use:   "list [filter]",
	Short: "List configured MCP servers",
	Long: `Display the merged server list (local + imported + ad-hoc cache).

Filters:
  <name>        exact server name
  <glob>        wildcard pattern (e.g. "my-*")
  source:<kind> filter by source (e.g. "source:cursor")`,
	Args: cobra.MaximumNArgs(1),
	RunE: runConfigList,
}

func init() {
	configListCmd.Flags().StringVar(&configListSource, "source", "", "filter by source (e.g. cursor, claude-code, local)")
}

// serverEntry represents a single server in config list output.
type serverEntry struct {
	Name      string               `json:"name"`
	Transport string               `json:"transport"`
	Endpoint  string               `json:"endpoint,omitempty"`
	Command   string               `json:"command,omitempty"`
	Source    string               `json:"source"`
	Config    *config.ServerConfig `json:"config,omitempty"`
}

func runConfigList(cmd *cobra.Command, args []string) error {
	cfg, err := config.Discover(cfgFile, rootDir)
	if err != nil {
		return fmt.Errorf("loading config: %w", err)
	}

	effectiveRoot := rootDir
	if effectiveRoot == "" {
		effectiveRoot, _ = os.Getwd()
	}

	var entries []serverEntry
	for name, sc := range cfg.McpServers {
		entry := serverEntry{
			Name: name,
		}

		// Determine transport
		if sc.IsStdio() {
			entry.Transport = "stdio"
			entry.Command = sc.Command
			if len(sc.Args) > 0 {
				entry.Command += " " + strings.Join(sc.Args, " ")
			}
		} else if sc.IsHTTP() {
			entry.Transport = "http"
			entry.Endpoint = sc.GetEndpoint()
		}

		// Determine source
		scope, _ := config.FindServerSource(name, effectiveRoot)
		if scope != "" {
			entry.Source = string(scope)
		} else if src := config.GetEditorSource(name, effectiveRoot); src != "" {
			entry.Source = "import:" + src
		} else {
			entry.Source = "unknown"
		}

		if jsonOutput {
			entry.Config = sc
		}

		entries = append(entries, entry)
	}

	// Apply source filter
	if configListSource != "" {
		var filtered []serverEntry
		for _, e := range entries {
			if configListSource == "local" {
				if e.Source == "home" || e.Source == "project" {
					filtered = append(filtered, e)
				}
			} else if strings.Contains(e.Source, configListSource) {
				filtered = append(filtered, e)
			}
		}
		entries = filtered
	}

	// Apply name filter
	if len(args) > 0 {
		filter := args[0]
		// Handle source:xxx selector
		if src, ok := strings.CutPrefix(filter, "source:"); ok {
			var filtered []serverEntry
			for _, e := range entries {
				if strings.Contains(e.Source, src) {
					filtered = append(filtered, e)
				}
			}
			entries = filtered
		} else {
			// Glob or exact match
			var filtered []serverEntry
			for _, e := range entries {
				matched, _ := filepath.Match(filter, e.Name)
				if matched || e.Name == filter {
					filtered = append(filtered, e)
				}
			}
			entries = filtered
		}
	}

	// Sort
	sort.Slice(entries, func(i, j int) bool {
		return entries[i].Name < entries[j].Name
	})

	// Output
	if jsonOutput {
		data, _ := json.MarshalIndent(entries, "", "  ")
		fmt.Println(string(data))
		return nil
	}

	if len(entries) == 0 {
		fmt.Fprintln(os.Stderr, "No servers found.")
		return nil
	}

	bold := color.New(color.Bold).SprintFunc()
	dim := color.New(color.FgHiBlack).SprintFunc()
	cyan := color.New(color.FgCyan).SprintFunc()

	for _, e := range entries {
		transport := cyan(e.Transport)
		detail := e.Endpoint
		if detail == "" {
			detail = e.Command
		}
		source := dim("[" + e.Source + "]")
		fmt.Printf("  %s  %s  %s  %s\n", bold(e.Name), transport, detail, source)
	}

	return nil
}

// ─── config get ──────────────────────────────────────────────────────────────

var configGetCmd = &cobra.Command{
	Use:   "get <name>",
	Short: "Show full resolved definition for a server",
	Long: `Display the complete resolved definition for a named server, including
disk path, inherited headers/env, transport details, and source information.`,
	Args: cobra.ExactArgs(1),
	RunE: runConfigGet,
}

func runConfigGet(cmd *cobra.Command, args []string) error {
	name := args[0]

	cfg, err := config.Discover(cfgFile, rootDir)
	if err != nil {
		return fmt.Errorf("loading config: %w", err)
	}

	sc, exists := cfg.McpServers[name]
	if !exists {
		// Try fuzzy match
		var suggestions []string
		for n := range cfg.McpServers {
			if strings.Contains(strings.ToLower(n), strings.ToLower(name)) {
				suggestions = append(suggestions, n)
			}
		}
		if len(suggestions) > 0 {
			return fmt.Errorf("server %q not found. Did you mean: %s", name, strings.Join(suggestions, ", "))
		}
		return fmt.Errorf("server %q not found", name)
	}

	effectiveRoot := rootDir
	if effectiveRoot == "" {
		effectiveRoot, _ = os.Getwd()
	}

	if jsonOutput {
		out := map[string]any{
			"name":   name,
			"config": sc,
		}
		// Add source info
		scope, path := config.FindServerSource(name, effectiveRoot)
		if scope != "" {
			out["source"] = map[string]any{
				"scope": string(scope),
				"path":  path,
			}
		} else if src := config.GetEditorSource(name, effectiveRoot); src != "" {
			out["source"] = map[string]any{
				"scope": "import",
				"kind":  src,
			}
		}
		data, _ := json.MarshalIndent(out, "", "  ")
		fmt.Println(string(data))
		return nil
	}

	// Pretty print
	bold := color.New(color.Bold).SprintFunc()
	dim := color.New(color.FgHiBlack).SprintFunc()
	cyan := color.New(color.FgCyan).SprintFunc()
	yellow := color.New(color.FgYellow).SprintFunc()

	fmt.Printf("%s\n\n", bold(name))

	// Transport
	if sc.IsStdio() {
		fmt.Printf("  %s  %s\n", cyan("Transport:"), "stdio")
		fmt.Printf("  %s  %s\n", cyan("Command:"), sc.Command)
		if len(sc.Args) > 0 {
			fmt.Printf("  %s  %s\n", cyan("Args:"), strings.Join(sc.Args, " "))
		}
		if sc.Cwd != "" {
			fmt.Printf("  %s  %s\n", cyan("Cwd:"), sc.Cwd)
		}
	} else if sc.IsHTTP() {
		fmt.Printf("  %s  %s\n", cyan("Transport:"), "http/sse")
		fmt.Printf("  %s  %s\n", cyan("URL:"), sc.GetEndpoint())
	}

	// Description
	if sc.Description != "" {
		fmt.Printf("  %s  %s\n", cyan("Description:"), sc.Description)
	}

	// Env
	if len(sc.Env) > 0 {
		fmt.Printf("\n  %s\n", yellow("Env:"))
		for k, v := range sc.Env {
			fmt.Printf("    %s=%s\n", k, v)
		}
	}

	// Headers
	if len(sc.Headers) > 0 {
		fmt.Printf("\n  %s\n", yellow("Headers:"))
		for k, v := range sc.Headers {
			fmt.Printf("    %s: %s\n", k, v)
		}
	}

	// Tool filtering
	if len(sc.AllowedTools) > 0 {
		fmt.Printf("\n  %s  %s\n", yellow("AllowedTools:"), strings.Join(sc.AllowedTools, ", "))
	}
	if len(sc.BlockedTools) > 0 {
		fmt.Printf("\n  %s  %s\n", yellow("BlockedTools:"), strings.Join(sc.BlockedTools, ", "))
	}

	// Source
	scope, path := config.FindServerSource(name, effectiveRoot)
	if scope != "" {
		fmt.Printf("\n  %s  %s (%s)\n", dim("Source:"), path, scope)
	} else if src := config.GetEditorSource(name, effectiveRoot); src != "" {
		fmt.Printf("\n  %s  imported from %s\n", dim("Source:"), src)
	}

	return nil
}

// ─── config add ──────────────────────────────────────────────────────────────

var (
	configAddTransport   string
	configAddURL         string
	configAddCommand     string
	configAddArgs        []string
	configAddEnv         []string
	configAddHeader      []string
	configAddDescription string
	configAddScope       string
	configAddDryRun      bool
	configAddCopyFrom    string
)

var configAddCmd = &cobra.Command{
	Use:   "add <name> [target]",
	Short: "Add a server definition to config",
	Args:  cobra.RangeArgs(1, 2),
	RunE:  runConfigAdd,
}

func init() {
	name := commandName()
	configAddCmd.Long = fmt.Sprintf(`Persist a new MCP server definition to the local config file.

Examples:
  %s config add my-server --url https://example.com/mcp
  %s config add my-tool --command npx --args "-y,my-mcp-tool"
  %s config add cloned --copy-from cursor:my-server`, name, name, name)
	configAddCmd.Flags().StringVar(&configAddTransport, "transport", "", "transport type: http|sse|stdio")
	configAddCmd.Flags().StringVar(&configAddURL, "url", "", "HTTP/SSE endpoint URL")
	configAddCmd.Flags().StringVar(&configAddCommand, "command", "", "stdio command")
	configAddCmd.Flags().StringVar(&configAddCommand, "stdio", "", "alias for --command")
	configAddCmd.Flags().StringSliceVar(&configAddArgs, "args", nil, "command arguments (comma-separated)")
	configAddCmd.Flags().StringArrayVar(&configAddEnv, "env", nil, "environment variable KEY=VAL (repeatable)")
	configAddCmd.Flags().StringArrayVar(&configAddHeader, "header", nil, "HTTP header KEY=value (repeatable)")
	configAddCmd.Flags().StringVar(&configAddDescription, "description", "", "server description")
	configAddCmd.Flags().StringVar(&configAddScope, "scope", "home", "config scope: home|project")
	configAddCmd.Flags().BoolVar(&configAddDryRun, "dry-run", false, "show JSON diff without writing")
	configAddCmd.Flags().StringVar(&configAddCopyFrom, "copy-from", "", "clone from import source (e.g. cursor:server-name)")
}

func runConfigAdd(cmd *cobra.Command, args []string) error {
	name := args[0]

	var sc *config.ServerConfig

	// Handle --copy-from
	if configAddCopyFrom != "" {
		sc = copyFromImport(configAddCopyFrom)
		if sc == nil {
			return fmt.Errorf("could not find server in import source %q", configAddCopyFrom)
		}
	} else {
		sc = &config.ServerConfig{}
	}

	// Apply target argument (URL or command)
	if len(args) > 1 {
		target := args[1]
		if isURL(target) {
			sc.BaseURL = target
		} else {
			sc.Command = target
		}
	}

	// Apply flags
	if configAddURL != "" {
		sc.BaseURL = configAddURL
	}
	if configAddCommand != "" {
		sc.Command = configAddCommand
	}
	if configAddArgs != nil {
		sc.Args = configAddArgs
	}
	if configAddDescription != "" {
		sc.Description = configAddDescription
	}

	// Parse env
	if len(configAddEnv) > 0 {
		if sc.Env == nil {
			sc.Env = make(map[string]string)
		}
		for _, e := range configAddEnv {
			parts := strings.SplitN(e, "=", 2)
			if len(parts) == 2 {
				sc.Env[parts[0]] = parts[1]
			}
		}
	}

	// Parse headers
	if len(configAddHeader) > 0 {
		if sc.Headers == nil {
			sc.Headers = make(map[string]string)
		}
		for _, h := range configAddHeader {
			parts := strings.SplitN(h, "=", 2)
			if len(parts) == 2 {
				sc.Headers[parts[0]] = parts[1]
			}
		}
	}

	// Validate
	if !sc.IsHTTP() && !sc.IsStdio() {
		return fmt.Errorf("must provide either --url or --command (or a target URL/command argument)")
	}

	// Determine scope
	scope := config.ScopeHome
	if configAddScope == "project" {
		scope = config.ScopeProject
	}

	effectiveRoot := rootDir
	if effectiveRoot == "" {
		effectiveRoot, _ = os.Getwd()
	}

	// Dry run
	if configAddDryRun {
		data, _ := json.MarshalIndent(map[string]any{
			"name":   name,
			"scope":  string(scope),
			"path":   config.ConfigPaths(scope, effectiveRoot),
			"config": sc,
		}, "", "  ")
		fmt.Printf("Would write to %s:\n%s\n", config.ConfigPaths(scope, effectiveRoot), string(data))
		return nil
	}

	if err := config.AddServer(name, sc, scope, effectiveRoot); err != nil {
		return fmt.Errorf("writing config: %w", err)
	}

	fmt.Printf("✓ Added %q to %s config (%s)\n", name, scope, config.ConfigPaths(scope, effectiveRoot))
	return nil
}

func copyFromImport(spec string) *config.ServerConfig {
	parts := strings.SplitN(spec, ":", 2)
	if len(parts) != 2 {
		return nil
	}
	source, serverName := parts[0], parts[1]

	effectiveRoot := rootDir
	if effectiveRoot == "" {
		effectiveRoot, _ = os.Getwd()
	}

	servers := config.ListEditorServers(source, effectiveRoot)
	if servers == nil {
		return nil
	}
	if sc, exists := servers[serverName]; exists {
		// Deep copy
		data, _ := json.Marshal(sc)
		var copied config.ServerConfig
		json.Unmarshal(data, &copied)
		return &copied
	}
	return nil
}

// ─── config remove ───────────────────────────────────────────────────────────

var (
	configRemoveScope string
)

var configRemoveCmd = &cobra.Command{
	Use:   "remove <name>",
	Short: "Remove a server definition from config",
	Long:  `Remove a named server definition from the local configuration file.`,
	Args:  cobra.ExactArgs(1),
	RunE:  runConfigRemove,
}

func init() {
	configRemoveCmd.Flags().StringVar(&configRemoveScope, "scope", "", "config scope: home|project (auto-detected if omitted)")
}

func runConfigRemove(cmd *cobra.Command, args []string) error {
	name := args[0]

	effectiveRoot := rootDir
	if effectiveRoot == "" {
		effectiveRoot, _ = os.Getwd()
	}

	// Auto-detect scope if not specified
	var scope config.Scope
	if configRemoveScope != "" {
		scope = config.Scope(configRemoveScope)
	} else {
		detectedScope, _ := config.FindServerSource(name, effectiveRoot)
		if detectedScope == "" {
			return fmt.Errorf("server %q not found in any local config (it may be imported from an editor)", name)
		}
		scope = detectedScope
	}

	removed, err := config.RemoveServer(name, scope, effectiveRoot)
	if err != nil {
		return fmt.Errorf("removing server: %w", err)
	}
	if !removed {
		return fmt.Errorf("server %q not found in %s config", name, scope)
	}

	fmt.Printf("✓ Removed %q from %s config\n", name, scope)
	return nil
}

// ─── config import ───────────────────────────────────────────────────────────

var (
	configImportCopy   bool
	configImportFilter string
	configImportPath   string
)

var configImportCmd = &cobra.Command{
	Use:   "import [kind]",
	Short: "Show or copy servers from editor configs",
	Args:  cobra.MaximumNArgs(1),
	RunE:  runConfigImport,
}

func init() {
	name := commandName()
	configImportCmd.Long = fmt.Sprintf(`Display MCP server entries from a specific editor configuration, with
optional filtering and copy-to-local support.

Supported editors: cursor, claude-code, claude-desktop, codex, windsurf, opencode, vscode

Examples:
  %s config import cursor
  %s config import claude-code --copy
  %s config import --filter "my-*"`, name, name, name)
	configImportCmd.Flags().BoolVar(&configImportCopy, "copy", false, "copy selected entries to local config")
	configImportCmd.Flags().StringVar(&configImportFilter, "filter", "", "glob pattern to filter server names")
	configImportCmd.Flags().StringVar(&configImportPath, "path", "", "custom path to editor config file")
}

func runConfigImport(cmd *cobra.Command, args []string) error {
	effectiveRoot := rootDir
	if effectiveRoot == "" {
		effectiveRoot, _ = os.Getwd()
	}

	// If no kind specified, show all import sources
	if len(args) == 0 {
		return showAllImports(effectiveRoot)
	}

	source := args[0]

	// Validate source
	validSources := []string{"cursor", "claude-code", "claude-desktop", "codex", "windsurf", "opencode", "vscode"}
	if !sliceContains(validSources, source) {
		return fmt.Errorf("unsupported editor: %q. Supported: %s", source, strings.Join(validSources, ", "))
	}

	servers := config.ListEditorServers(source, effectiveRoot)
	if len(servers) == 0 {
		fmt.Printf("No servers found in %s configuration.\n", source)
		return nil
	}

	// Apply filter
	if configImportFilter != "" {
		filtered := make(map[string]*config.ServerConfig)
		for name, sc := range servers {
			matched, _ := filepath.Match(configImportFilter, name)
			if matched {
				filtered[name] = sc
			}
		}
		servers = filtered
	}

	if len(servers) == 0 {
		fmt.Printf("No servers match filter %q in %s.\n", configImportFilter, source)
		return nil
	}

	// Sort names
	var names []string
	for name := range servers {
		names = append(names, name)
	}
	sort.Strings(names)

	if jsonOutput {
		data, _ := json.MarshalIndent(servers, "", "  ")
		fmt.Println(string(data))
	} else {
		bold := color.New(color.Bold).SprintFunc()
		cyan := color.New(color.FgCyan).SprintFunc()

		fmt.Printf("Servers from %s:\n\n", bold(source))
		for _, name := range names {
			sc := servers[name]
			transport := "stdio"
			detail := sc.Command
			if sc.IsHTTP() {
				transport = "http"
				detail = sc.GetEndpoint()
			}
			fmt.Printf("  %s  %s  %s\n", bold(name), cyan(transport), detail)
		}
	}

	// Copy to local config
	if configImportCopy {
		fmt.Println()
		copied := 0
		for _, name := range names {
			sc := servers[name]
			if err := config.AddServer(name, sc, config.ScopeHome, effectiveRoot); err != nil {
				fmt.Fprintf(os.Stderr, "  ✗ Failed to copy %q: %v\n", name, err)
			} else {
				fmt.Printf("  ✓ Copied %q to home config\n", name)
				copied++
			}
		}
		fmt.Printf("\nCopied %d server(s) to %s\n", copied, config.ConfigPaths(config.ScopeHome, effectiveRoot))
	}

	return nil
}

func showAllImports(rootDir string) error {
	bold := color.New(color.Bold).SprintFunc()
	dim := color.New(color.FgHiBlack).SprintFunc()

	sources := []string{"cursor", "claude-code", "claude-desktop", "codex", "windsurf", "opencode", "vscode"}
	found := false

	for _, source := range sources {
		servers := config.ListEditorServers(source, rootDir)
		if len(servers) == 0 {
			continue
		}
		found = true
		fmt.Printf("  %s %s\n", bold(source), dim(fmt.Sprintf("(%d servers)", len(servers))))
		for name := range servers {
			fmt.Printf("    • %s\n", name)
		}
		fmt.Println()
	}

	if !found {
		fmt.Println("No editor configurations found.")
		fmt.Println("Supported editors: cursor, claude-code, claude-desktop, codex, windsurf, opencode, vscode")
	}

	return nil
}

// ─── config doctor ───────────────────────────────────────────────────────────

var configDoctorCmd = &cobra.Command{
	Use:   "doctor",
	Short: "Validate configuration files and report issues",
	Long: `Check all discovered configuration files for common errors such as:
  - Malformed JSON/JSONC
  - Missing transport (no command or url)
  - Ambiguous transport (both stdio and HTTP configured)
  - Unreachable file paths`,
	RunE: runConfigDoctor,
}

func runConfigDoctor(cmd *cobra.Command, args []string) error {
	effectiveRoot := rootDir
	if effectiveRoot == "" {
		effectiveRoot, _ = os.Getwd()
	}

	green := color.New(color.FgGreen).SprintFunc()
	red := color.New(color.FgRed).SprintFunc()
	bold := color.New(color.Bold).SprintFunc()

	fmt.Println(bold("Configuration Doctor"))
	fmt.Println()

	totalIssues := 0

	// Check home config
	homePath := config.ConfigPaths(config.ScopeHome, effectiveRoot)
	fmt.Printf("  %s\n", bold("Home config: "+homePath))
	if config.FileExists(homePath) {
		issues := config.ValidateConfig(homePath)
		if len(issues) == 0 {
			fmt.Printf("    %s No issues found\n", green("✓"))
		} else {
			for _, issue := range issues {
				fmt.Printf("    %s %s\n", red("✗"), issue)
				totalIssues++
			}
		}
	} else {
		fmt.Printf("    %s (not created yet)\n", "—")
	}
	fmt.Println()

	// Check project config
	projectPath := config.ConfigPaths(config.ScopeProject, effectiveRoot)
	fmt.Printf("  %s\n", bold("Project config: "+projectPath))
	if config.FileExists(projectPath) {
		issues := config.ValidateConfig(projectPath)
		if len(issues) == 0 {
			fmt.Printf("    %s No issues found\n", green("✓"))
		} else {
			for _, issue := range issues {
				fmt.Printf("    %s %s\n", red("✗"), issue)
				totalIssues++
			}
		}
	} else {
		fmt.Printf("    %s (not created yet)\n", "—")
	}
	fmt.Println()

	// Check editor imports
	fmt.Printf("  %s\n", bold("Editor imports:"))
	sources := []string{"cursor", "claude-code", "claude-desktop", "codex", "windsurf", "opencode", "vscode"}
	for _, source := range sources {
		servers := config.ListEditorServers(source, effectiveRoot)
		if len(servers) > 0 {
			fmt.Printf("    %s %s (%d servers)\n", green("✓"), source, len(servers))
		}
	}
	fmt.Println()

	// Summary
	if totalIssues == 0 {
		fmt.Printf("%s All configuration is valid.\n", green("✓"))
	} else {
		fmt.Printf("%s Found %d issue(s). Fix them and re-run `config doctor`.\n", red("✗"), totalIssues)
	}

	return nil
}

// sliceContains checks if a string slice contains a specific value.
func sliceContains(slice []string, val string) bool {
	for _, s := range slice {
		if s == val {
			return true
		}
	}
	return false
}
