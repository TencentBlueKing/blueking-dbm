package runtime

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"strings"

	"github.com/mark3labs/mcp-go/client"
	"github.com/mark3labs/mcp-go/client/transport"
	"github.com/mark3labs/mcp-go/mcp"

	"dbm-services/common/dbm-mcp-cli/internal/config"
)

// CreateClient creates an MCP client based on the server configuration.
func CreateClient(ctx context.Context, sc *config.ServerConfig) (*client.Client, error) {
	if sc.IsStdio() {
		return createStdioClient(ctx, sc)
	}
	if sc.IsHTTP() {
		return createHTTPClient(ctx, sc)
	}
	return nil, fmt.Errorf("server config has no transport defined (no command or URL)")
}

// createStdioClient creates a stdio-based MCP client.
func createStdioClient(ctx context.Context, sc *config.ServerConfig) (*client.Client, error) {
	// Build environment
	env := os.Environ()
	for k, v := range sc.Env {
		env = append(env, k+"="+v)
	}

	var opts []transport.StdioOption

	// If cwd is set, use a custom command function
	if sc.Cwd != "" {
		cwd := sc.Cwd
		if strings.HasPrefix(cwd, "~") {
			home, _ := os.UserHomeDir()
			cwd = home + cwd[1:]
		}
		opts = append(opts, transport.WithCommandFunc(
			func(ctx context.Context, command string, envVars []string, args []string) (*exec.Cmd, error) {
				cmd := exec.CommandContext(ctx, command, args...)
				cmd.Env = envVars
				cmd.Dir = cwd
				return cmd, nil
			},
		))
	}

	c, err := client.NewStdioMCPClientWithOptions(sc.Command, env, sc.Args, opts...)
	if err != nil {
		return nil, fmt.Errorf("creating stdio client for %q: %w", sc.Command, err)
	}

	// Initialize the connection
	if err := initializeClient(ctx, c); err != nil {
		c.Close()
		return nil, err
	}

	return c, nil
}

// createHTTPClient creates an HTTP/SSE-based MCP client.
func createHTTPClient(ctx context.Context, sc *config.ServerConfig) (*client.Client, error) {
	endpoint := sc.GetEndpoint()

	var opts []transport.StreamableHTTPCOption
	if len(sc.Headers) > 0 {
		opts = append(opts, transport.WithHTTPHeaders(sc.Headers))
	}

	c, err := client.NewStreamableHttpClient(endpoint, opts...)
	if err != nil {
		return nil, fmt.Errorf("creating HTTP client for %q: %w", endpoint, err)
	}

	// Initialize the connection
	if err := initializeClient(ctx, c); err != nil {
		c.Close()
		// If the error indicates a 4xx response, check if authentication env vars are missing
		if strings.Contains(err.Error(), "server returned 4xx") || strings.Contains(err.Error(), "authorization required") {
			hasToken := os.Getenv("ACCESS_TOKEN") != ""
			hasAppAuth := os.Getenv("BK_APP_CODE") != "" && os.Getenv("BK_APP_SECRET") != ""
			if !hasToken && !hasAppAuth {
				return nil, fmt.Errorf("%w. Error: please set ACCESS_TOKEN/ACCESS_TOKEN_FILE or BK_APP_CODE+BK_APP_SECRET", err)
			}
		}
		return nil, err
	}

	return c, nil
}

// initializeClient sends the initialize request to the MCP server.
func initializeClient(ctx context.Context, c *client.Client) error {
	initReq := mcp.InitializeRequest{}
	initReq.Params.ProtocolVersion = mcp.LATEST_PROTOCOL_VERSION
	initReq.Params.ClientInfo = mcp.Implementation{
		Name:    "dbm-mcp-cli",
		Version: "0.1.0",
	}
	initReq.Params.Capabilities = mcp.ClientCapabilities{}

	_, err := c.Initialize(ctx, initReq)
	if err != nil {
		return fmt.Errorf("initializing MCP connection: %w", err)
	}
	return nil
}
