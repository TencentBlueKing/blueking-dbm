package cmd

import (
	"context"
	"encoding/json"
	"fmt"
	"time"

	"github.com/fatih/color"
	"github.com/spf13/cobra"

	"dbm-services/common/dbm-mcp-cli/internal/config"
	"dbm-services/common/dbm-mcp-cli/internal/logger"
	"dbm-services/common/dbm-mcp-cli/internal/output"
	"dbm-services/common/dbm-mcp-cli/internal/parser"
	"dbm-services/common/dbm-mcp-cli/internal/runtime"
)

var (
	descTimeout       int
	descHTTPURL       string
	descStdio         string
	descName          string
	descAllParameters bool
)

var descCmd = &cobra.Command{
	Use:   "desc <server.tool>",
	Short: "Describe a specific tool's schema",
	Long:  `Show detailed information and JSON Schema for a specific MCP tool. like list server.tool`,
	Args:  cobra.ExactArgs(1),
	RunE:  runDesc,
}

func init() {
	descCmd.Flags().IntVar(&descTimeout, "timeout", 30000, "per-server timeout in milliseconds")
	descCmd.Flags().StringVar(&descHTTPURL, "http-url", "", "ad-hoc HTTP/SSE endpoint URL")
	descCmd.Flags().StringVar(&descStdio, "stdio", "", "ad-hoc stdio command")
	descCmd.Flags().StringVar(&descName, "name", "", "name for ad-hoc server")
	descCmd.Flags().BoolVar(&descAllParameters, "all-parameters", true, "show all parameters including optional ones (default true)")

	rootCmd.AddCommand(descCmd)
}

func runDesc(cmd *cobra.Command, args []string) error {
	cfg, err := config.Discover(cfgFile, rootDir)
	if err != nil {
		return fmt.Errorf("loading config: %w", err)
	}

	// Handle ad-hoc connection
	adhocOpts := runtime.AdhocOptions{
		HTTPURL: descHTTPURL,
		Stdio:   descStdio,
		Name:    descName,
	}
	runtime.InjectAdhocServer(cfg, adhocOpts)

	rt := runtime.NewRuntime(cfg)
	timeout := time.Duration(descTimeout) * time.Millisecond
	ctx := context.Background()

	target := args[0]
	serverName, toolName := parser.ParseSelector(target)

	if toolName == "" {
		return fmt.Errorf("please specify a tool name, e.g. %s.tool_name", serverName)
	}

	// Log the desc command
	startTime := time.Now()

	tctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	tools, err := rt.ListTools(tctx, serverName)

	if err != nil {
		logger.Log("desc", serverName, toolName, nil, time.Since(startTime).String(), "error", err.Error())
		return err
	}

	for _, tool := range tools {
		if tool.Name == toolName {
			logger.Log("desc", serverName, toolName, nil, time.Since(startTime).String(), "success", "")

			if jsonOutput {
				data, _ := json.MarshalIndent(tool, "", "  ")
				fmt.Println(string(data))
				return nil
			}

			yellow := color.New(color.FgYellow).SprintFunc()
			dim := color.New(color.FgHiBlack).SprintFunc()

			// JSDoc with colors
			parts := output.FormatToolJSDocParts(tool, descAllParameters)
			fmt.Print(dim(parts.Comment))
			fmt.Print(yellow(parts.Declaration))

			// Always show schema in desc command
			schema := output.FormatToolSchema(tool)
			fmt.Printf("\n  %s\n%s\n", yellow("Schema:"), schema)

			return nil
		}
	}

	errMsg := fmt.Sprintf("tool %q not found in server %q", toolName, serverName)
	logger.Log("desc", serverName, toolName, nil, time.Since(startTime).String(), "error", errMsg)

	return fmt.Errorf("tool %q not found in server %q", toolName, serverName)
}
