package cmd

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"time"

	"github.com/spf13/cobra"

	"dbm-services/common/dbm-mcp-cli/internal/config"
	"dbm-services/common/dbm-mcp-cli/internal/logger"
	"dbm-services/common/dbm-mcp-cli/internal/output"
	"dbm-services/common/dbm-mcp-cli/internal/parser"
	"dbm-services/common/dbm-mcp-cli/internal/runtime"
)

var (
	callServer     string
	callTool       string
	callTimeout    int
	callOutput     string
	callOutputFile string
	callRawStrings bool
	callNoCoerce   bool
	callHTTPURL    string
	callStdio      string
	callName       string
	callArgsJSON   string
)

var callCmd = &cobra.Command{
	Use:   "call <server.tool> [args...]",
	Short: "Call a tool on an MCP server",
	Long: `Call a tool on an MCP server and print the response.

Arguments can be passed in multiple formats:
  key:value        colon notation
  key=value        equals notation
  --key value      flag notation
  --args '{...}'   JSON notation

Function-call syntax (like TypeScript):
  'server.tool_name(arg1: "value1", arg2: 42)'
  'server.tool_name("positional1", "positional2")'

File references: values starting with @ are treated as file paths,
and the file content is expanded into the argument value:
  sql=@query.sql              reads ./query.sql as the value
  'server.tool(body: @/tmp/payload.json)'

Unknown --key value pairs are passed as tool arguments.
Known flags (--server, --timeout, etc.) can appear in any order.`,
	FParseErrWhitelist: cobra.FParseErrWhitelist{UnknownFlags: true},
	Args:               cobra.ArbitraryArgs,
	RunE:               runCall,
}

func init() {
	callCmd.Flags().StringVar(&callServer, "server", "", "override server name")
	callCmd.Flags().StringVar(&callTool, "tool", "", "override tool name")
	callCmd.Flags().IntVar(&callTimeout, "timeout", 60000, "call timeout in milliseconds")
	callCmd.Flags().StringVar(&callOutput, "output", "text", "output format: text|markdown|json|raw")
	callCmd.Flags().StringVar(&callOutputFile, "output-file", "", "write output to file instead of stdout")
	callCmd.Flags().BoolVar(&callRawStrings, "raw-strings", false, "disable numeric coercion")
	callCmd.Flags().BoolVar(&callNoCoerce, "no-coerce", false, "disable all coercion")
	callCmd.Flags().StringVar(&callHTTPURL, "http-url", "", "ad-hoc HTTP/SSE endpoint URL")
	callCmd.Flags().StringVar(&callStdio, "stdio", "", "ad-hoc stdio command")
	callCmd.Flags().StringVar(&callName, "name", "", "name for ad-hoc server")
	callCmd.Flags().StringVar(&callArgsJSON, "args", "", "complete request body as JSON")

	rootCmd.AddCommand(callCmd)
}

// recoverUnknownFlags extracts the raw args for the call subcommand from os.Args,
// then filters out known flags, returning only unknown --key value pairs and positional args.
func recoverUnknownFlags(cmd *cobra.Command) []string {
	// Find "call" in os.Args to get raw args for this subcommand
	var rawArgs []string
	for i, a := range os.Args {
		if a == "call" {
			rawArgs = os.Args[i+1:]
			break
		}
	}
	if rawArgs == nil {
		return nil
	}

	var result []string
	i := 0
	for i < len(rawArgs) {
		arg := rawArgs[i]

		// Handle -- separator: everything after goes to result
		if arg == "--" {
			result = append(result, rawArgs[i+1:]...)
			break
		}

		// Handle --flag or --flag=value
		if strings.HasPrefix(arg, "--") {
			flagName := arg[2:]
			hasEquals := false

			if eqIdx := strings.IndexByte(flagName, '='); eqIdx >= 0 {
				flagName = flagName[:eqIdx]
				hasEquals = true
			}

			// Check if this flag is registered with cobra
			f := cmd.Flags().Lookup(flagName)
			if f == nil {
				// Also check persistent flags (--json, --config, --root)
				f = cmd.InheritedFlags().Lookup(flagName)
			}

			if f != nil {
				// Known flag: skip it and its value
				if !hasEquals && f.NoOptDefVal == "" && i+1 < len(rawArgs) {
					i++ // skip value
				}
				i++
				continue
			}

			// Unknown flag: keep it and its value as tool argument
			result = append(result, arg)
			if !hasEquals && i+1 < len(rawArgs) && !strings.HasPrefix(rawArgs[i+1], "--") {
				i++
				result = append(result, rawArgs[i])
			}
			i++
			continue
		}

		// Handle short flags (-h etc) - skip them (they are known)
		if strings.HasPrefix(arg, "-") && len(arg) > 1 {
			i++
			continue
		}

		// Non-flag positional argument
		result = append(result, arg)
		i++
	}

	return result
}

func runCall(cmd *cobra.Command, args []string) error {
	// cobra parsed known flags already (thanks to FParseErrWhitelist).
	// But unknown --key value pairs were silently dropped.
	// Recover them from os.Args.
	args = recoverUnknownFlags(cmd)

	if len(args) < 1 {
		return fmt.Errorf("requires at least 1 arg(s), only received 0")
	}

	cfg, err := config.Discover(cfgFile, rootDir)
	if err != nil {
		return fmt.Errorf("loading config: %w", err)
	}

	// Handle ad-hoc connection
	adhocOpts := runtime.AdhocOptions{
		HTTPURL: callHTTPURL,
		Stdio:   callStdio,
		Name:    callName,
	}
	adhocName := runtime.InjectAdhocServer(cfg, adhocOpts)

	// Determine server and tool names
	var serverName, toolName string
	var toolArgs map[string]interface{}

	target := args[0]

	// Check if this is a function-call expression: server.tool(arg1: val1, ...)
	if parser.IsFuncCall(target) {
		fcResult, err := parser.ParseFuncCall(target)
		if err != nil {
			return fmt.Errorf("parsing function-call expression: %w", err)
		}
		serverName = fcResult.Server
		toolName = fcResult.Tool
		toolArgs = fcResult.Args

		// Handle URL server in function-call syntax
		if isURL(serverName) {
			sc := &config.ServerConfig{BaseURL: serverName}
			name := "adhoc"
			if callName != "" {
				name = callName
			}
			if cfg.McpServers == nil {
				cfg.McpServers = make(map[string]*config.ServerConfig)
			}
			cfg.McpServers[name] = sc
			serverName = name
		}
	} else if isURL(target) {
		// Ad-hoc URL call: inject server and parse tool from remaining args
		sc := &config.ServerConfig{BaseURL: target}
		name := "adhoc"
		if callName != "" {
			name = callName
		}
		if cfg.McpServers == nil {
			cfg.McpServers = make(map[string]*config.ServerConfig)
		}
		cfg.McpServers[name] = sc
		serverName = name
		if callTool != "" {
			toolName = callTool
		} else if len(args) > 1 {
			toolName = args[1]
			args = args[2:]
		} else {
			return fmt.Errorf("tool name required when using URL")
		}
		// Parse remaining args
		parsed, err := parser.ParseArgs(args, callRawStrings, callNoCoerce)
		if err != nil {
			return fmt.Errorf("parsing arguments: %w", err)
		}
		toolArgs = parsed
	} else {
		// Parse server.tool from first argument
		serverName, toolName = parser.ParseSelector(target)
		args = args[1:]

		// Parse remaining args
		parsed, err := parser.ParseArgs(args, callRawStrings, callNoCoerce)
		if err != nil {
			return fmt.Errorf("parsing arguments: %w", err)
		}
		toolArgs = parsed
	}

	// Allow --server/--tool to override
	if callServer != "" {
		serverName = callServer
	}
	if callTool != "" {
		toolName = callTool
	}

	// Use adhoc server name if set
	if adhocName != "" && serverName == "" {
		serverName = adhocName
	}

	if serverName == "" {
		return fmt.Errorf("server name required")
	}
	if toolName == "" {
		return fmt.Errorf("tool name required (use server.tool format)")
	}

	// Merge --args JSON flag (overrides positional args on conflict)
	if callArgsJSON != "" {
		var jsonArgs map[string]interface{}
		if err := json.Unmarshal([]byte(callArgsJSON), &jsonArgs); err != nil {
			return fmt.Errorf("invalid JSON in --args: %w", err)
		}
		if toolArgs == nil {
			toolArgs = make(map[string]interface{})
		}
		for k, v := range jsonArgs {
			toolArgs[k] = v
		}
	}

	// Expand file references (@filepath -> file content)
	if toolArgs != nil {
		expanded, err := parser.ExpandFileRefs(toolArgs)
		if err != nil {
			return fmt.Errorf("expanding file references: %w", err)
		}
		toolArgs = expanded
	}

	// Debug: print arguments sent to MCP server
	if _, err := json.MarshalIndent(toolArgs, "", "  "); err == nil {
		// fmt.Fprintf(cmd.ErrOrStderr(), ">>> Sending to %s.%s:\n%s\n", serverName, toolName, string(argsJSON))
	}

	// Execute the call
	rt := runtime.NewRuntime(cfg)
	timeout := time.Duration(callTimeout) * time.Millisecond
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()

	startTime := time.Now()
	result, err := rt.CallTool(ctx, serverName, toolName, toolArgs)
	elapsed := time.Since(startTime)

	// Log the call
	if err != nil {
		logger.Log("call", serverName, toolName, toolArgs, elapsed.String(), "error", err.Error())
		return err
	}
	exitStatus := "success"
	if result.IsError {
		exitStatus = "tool_error"
	}
	logger.Log("call", serverName, toolName, toolArgs, elapsed.String(), exitStatus, "")

	// Format and print result
	mode := output.FormatMode(callOutput)
	if jsonOutput {
		mode = output.FormatJSON
	}

	formatted := output.FormatCallResult(result, mode)
	if formatted != "" {
		if callOutputFile != "" {
			if err := os.WriteFile(callOutputFile, []byte(formatted+"\n"), 0644); err != nil {
				return fmt.Errorf("writing output to file %s: %w", callOutputFile, err)
			}
		} else {
			fmt.Println(formatted)
		}
	}

	// Check if the tool reported an error
	if result.IsError {
		return fmt.Errorf("tool returned an error")
	}

	return nil
}
