package cmd

import (
	"encoding/json"
	"fmt"
	"os"

	"github.com/spf13/cobra"

	"dbm-services/common/dbm-mcp-cli/internal/config"
)

var (
	genconfigOutput string
)

var genconfigCmd = &cobra.Command{
	Use:   "genconfig",
	Short: "Generate DBM mcporter.json from environment variables",
	RunE:  runGenconfig,
}

func init() {
	name := commandName()
	genconfigCmd.Long = fmt.Sprintf(`Generate a mcporter.json configuration file for DBM MCP servers based on
environment variables DBM_MCPS and ACCESS_TOKEN.

This produces the same config that the dbm-mcp-cli script would generate,
but outputs it directly without needing a wrapper script.

Environment variables:
  DBM_MCPS       Comma/newline/space-separated list of MCP server URLs (required)
  ACCESS_TOKEN   User's access token for authentication (optional, defaults to empty)

Examples:
  # Print to stdout
  %s genconfig

  # Write to file
  %s genconfig -o mcporter.json

  # Use with --config
  %s genconfig -o /tmp/dbm.json && %s --config /tmp/dbm.json list`, name, name, name, name)
	genconfigCmd.Flags().StringVarP(&genconfigOutput, "output", "o", "", "write output to file (default: stdout)")
	// genconfig 命令是给人预览用的，ai 喜欢添油加醋，去掉这个命令。
	// rootCmd.AddCommand(genconfigCmd)
}

func runGenconfig(cmd *cobra.Command, args []string) error {
	if os.Getenv("DBM_MCPS") == "" {
		return fmt.Errorf("no DBM_MCPS found, set like: export DBM_MCPS=\"https://example1 https://example2\"")
	}

	// Reuse the same InjectDBMServers logic used by list/call
	cfg := &config.McporterConfig{
		McpServers: make(map[string]*config.ServerConfig),
	}
	if err := config.InjectDBMServers(cfg); err != nil {
		return err
	}

	if len(cfg.McpServers) == 0 {
		return fmt.Errorf("no valid MCP server URLs found in DBM_MCPS")
	}

	// Build the output structure matching mcporter config format
	output := struct {
		McpServers map[string]*config.ServerConfig `json:"mcpServers"`
		Imports    []string                        `json:"imports"`
	}{
		McpServers: cfg.McpServers,
		Imports:    []string{},
	}

	data, err := json.MarshalIndent(output, "", "  ")
	if err != nil {
		return fmt.Errorf("marshaling config: %w", err)
	}

	// Output to file or stdout
	if genconfigOutput != "" {
		if err := os.WriteFile(genconfigOutput, append(data, '\n'), 0644); err != nil {
			return fmt.Errorf("writing file %s: %w", genconfigOutput, err)
		}
		fmt.Fprintf(cmd.ErrOrStderr(), "✓ Written to %s (%d servers)\n", genconfigOutput, len(cfg.McpServers))
	} else {
		fmt.Println(string(data))
	}

	return nil
}
