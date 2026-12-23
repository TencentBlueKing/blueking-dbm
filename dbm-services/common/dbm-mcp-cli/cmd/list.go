package cmd

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"sort"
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
	listSchema        bool
	listBrief         bool
	listAllParameters bool
	listTimeout       int
	listHTTPURL       string
	listStdio         string
	listName          string
)

var listCmd = &cobra.Command{
	Use:     "list [server[.tool]]",
	Short:   "List servers and their tools",
	Long:    `List all configured MCP servers, or list tools for a specific server.`,
	Aliases: []string{"list-tools"},
	Args:    cobra.MaximumNArgs(1),
	RunE:    runList,
}

func init() {
	listCmd.Flags().BoolVar(&listSchema, "schema", false, "print JSON Schema for each tool")
	listCmd.Flags().BoolVar(&listBrief, "brief", false, "compact single-server output")
	listCmd.Flags().BoolVar(&listBrief, "signatures", false, "alias for --brief")
	listCmd.Flags().BoolVar(&listAllParameters, "all-parameters", false, "include optional parameters in signatures")
	listCmd.Flags().IntVar(&listTimeout, "timeout", 30000, "per-server timeout in milliseconds")
	listCmd.Flags().StringVar(&listHTTPURL, "http-url", "", "ad-hoc HTTP/SSE endpoint URL")
	listCmd.Flags().StringVar(&listStdio, "stdio", "", "ad-hoc stdio command")
	listCmd.Flags().StringVar(&listName, "name", "", "name for ad-hoc server")

	rootCmd.AddCommand(listCmd)
}

func runList(cmd *cobra.Command, args []string) error {
	cfg, err := config.Discover(cfgFile, rootDir)
	if err != nil {
		return fmt.Errorf("loading config: %w", err)
	}

	// Handle ad-hoc connection
	adhocOpts := runtime.AdhocOptions{
		HTTPURL: listHTTPURL,
		Stdio:   listStdio,
		Name:    listName,
	}
	adhocName := runtime.InjectAdhocServer(cfg, adhocOpts)

	rt := runtime.NewRuntime(cfg)
	timeout := time.Duration(listTimeout) * time.Millisecond
	ctx := context.Background()

	// Log the list command
	startTime := time.Now()
	defer func() {
		server := ""
		if len(args) > 0 {
			server = args[0]
		}
		exitStatus := "success"
		errMsg := ""
		if err != nil {
			exitStatus = "error"
			errMsg = err.Error()
		}
		logger.Log("list", server, "", nil, time.Since(startTime).String(), exitStatus, errMsg)
	}()

	// No arguments: list all servers
	if len(args) == 0 {
		// If ad-hoc was specified without a target, list just that server
		if adhocName != "" {
			err = listServerTools(ctx, rt, adhocName, timeout)
			return err
		}
		err = listAllServers(ctx, rt, timeout)
		return err
	}

	// Parse the target argument
	target := args[0]

	// Check if target is a URL (ad-hoc)
	if isURL(target) {
		sc := &config.ServerConfig{BaseURL: target}
		name := "adhoc"
		if listName != "" {
			name = listName
		}
		cfg.McpServers[name] = sc
		err = listServerTools(ctx, rt, name, timeout)
		return err
	}

	serverName, toolName := parser.ParseSelector(target)

	if toolName != "" {
		// List specific tool
		err = listSingleTool(ctx, rt, serverName, toolName, timeout)
		return err
	}

	// List all tools for a server
	err = listServerTools(ctx, rt, serverName, timeout)
	return err
}

func listAllServers(ctx context.Context, rt *runtime.Runtime, timeout time.Duration) error {
	statuses := rt.ListAllServers(ctx, timeout)

	// Sort by name
	sort.Slice(statuses, func(i, j int) bool {
		return statuses[i].Name < statuses[j].Name
	})

	if jsonOutput {
		data, _ := json.MarshalIndent(statuses, "", "  ")
		fmt.Println(string(data))
		return nil
	}

	if len(statuses) == 0 {
		fmt.Fprintln(os.Stderr, "No MCP servers configured. See https://mcporter.sh/config.html")
		return nil
	}

	green := color.New(color.FgGreen).SprintFunc()
	red := color.New(color.FgRed).SprintFunc()
	bold := color.New(color.Bold).SprintFunc()

	for _, s := range statuses {
		statusIcon := green("●")
		if s.Status == "error" {
			statusIcon = red("●")
		}

		desc := ""
		if s.Description != "" {
			desc = fmt.Sprintf(" — %s", s.Description)
		}

		toolInfo := ""
		if s.Status == "ok" {
			toolInfo = fmt.Sprintf(" (%d tools)", s.ToolCount)
		} else if s.Error != "" {
			toolInfo = fmt.Sprintf(" [%s]", s.Error)
		}

		fmt.Printf("%s %s%s%s\n", statusIcon, bold(s.Name), desc, toolInfo)
	}

	return nil
}

func listServerTools(ctx context.Context, rt *runtime.Runtime, serverName string, timeout time.Duration) error {
	tctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	tools, err := rt.ListTools(tctx, serverName)
	if err != nil {
		return err
	}

	if jsonOutput {
		data, _ := json.MarshalIndent(tools, "", "  ")
		fmt.Println(string(data))
		return nil
	}

	if len(tools) == 0 {
		fmt.Printf("Server %q has no tools.\n", serverName)
		return nil
	}

	bold := color.New(color.Bold).SprintFunc()
	dim := color.New(color.FgHiBlack).SprintFunc()
	yellow := color.New(color.FgYellow).SprintFunc()

	fmt.Printf("%s (%d tools)\n\n", bold(serverName), len(tools))

	for _, tool := range tools {
		if listBrief {
			// Brief mode: just the function signature
			sig := output.FormatToolSignature(tool, listAllParameters)
			fmt.Printf("  %s\n", sig)
			continue
		}

		// Default mode: JSDoc style with description and @param annotations
		parts := output.FormatToolJSDocParts(tool, listAllParameters || listSchema)
		fmt.Print(dim(parts.Comment))
		fmt.Print(yellow(parts.Declaration))

		if listSchema {
			schema := output.FormatToolSchema(tool)
			fmt.Printf("  %s %s\n", yellow("Schema:"), schema)
		}
		fmt.Println()
	}

	return nil
}

func listSingleTool(ctx context.Context, rt *runtime.Runtime, serverName, toolName string, timeout time.Duration) error {
	tctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	tools, err := rt.ListTools(tctx, serverName)
	if err != nil {
		return err
	}

	for _, tool := range tools {
		if tool.Name == toolName {
			if jsonOutput {
				data, _ := json.MarshalIndent(tool, "", "  ")
				fmt.Println(string(data))
				return nil
			}
			fmt.Print(output.FormatToolDetail(tool, listSchema))
			return nil
		}
	}

	return fmt.Errorf("tool %q not found in server %q", toolName, serverName)
}

func isURL(s string) bool {
	return len(s) > 8 && (s[:8] == "https://" || s[:7] == "http://")
}
