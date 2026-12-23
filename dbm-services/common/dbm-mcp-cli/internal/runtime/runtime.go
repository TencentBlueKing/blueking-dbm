package runtime

import (
	"context"
	"fmt"
	"strings"
	"sync"
	"time"

	"github.com/mark3labs/mcp-go/client"
	"github.com/mark3labs/mcp-go/mcp"

	"dbm-services/common/dbm-mcp-cli/internal/config"
)

// ServerStatus holds the status of a server after connection attempt.
type ServerStatus struct {
	Name        string `json:"name"`
	Description string `json:"description,omitempty"`
	Status      string `json:"status"` // "ok", "error"
	Error       string `json:"error,omitempty"`
	ToolCount   int    `json:"toolCount"`
}

// Runtime manages MCP server connections and operations.
type Runtime struct {
	Config *config.McporterConfig
}

// NewRuntime creates a new Runtime with the given config.
func NewRuntime(cfg *config.McporterConfig) *Runtime {
	return &Runtime{Config: cfg}
}

// ConnectServer creates and initializes a connection to the named server.
func (r *Runtime) ConnectServer(ctx context.Context, name string) (*client.Client, error) {
	sc, ok := r.Config.McpServers[name]
	if !ok {
		return nil, fmt.Errorf("server %q not found in configuration", name)
	}
	return CreateClient(ctx, sc)
}

// ListAllServers concurrently connects to all servers and returns their status.
func (r *Runtime) ListAllServers(ctx context.Context, timeout time.Duration) []ServerStatus {
	var (
		mu      sync.Mutex
		results []ServerStatus
		wg      sync.WaitGroup
	)

	for name, sc := range r.Config.McpServers {
		wg.Add(1)
		go func(name string, sc *config.ServerConfig) {
			defer wg.Done()

			tctx, cancel := context.WithTimeout(ctx, timeout)
			defer cancel()

			status := ServerStatus{
				Name:        name,
				Description: sc.Description,
			}

			c, err := CreateClient(tctx, sc)
			if err != nil {
				status.Status = "error"
				status.Error = err.Error()
			} else {
				defer c.Close()

				// List tools to get count
				toolsResult, err := c.ListTools(tctx, mcp.ListToolsRequest{})
				if err != nil {
					status.Status = "error"
					status.Error = err.Error()
				} else {
					status.Status = "ok"
					status.ToolCount = len(toolsResult.Tools)
				}
			}

			mu.Lock()
			results = append(results, status)
			mu.Unlock()
		}(name, sc)
	}

	wg.Wait()
	return results
}

// ListTools connects to a server and returns its tools.
func (r *Runtime) ListTools(ctx context.Context, serverName string) ([]mcp.Tool, error) {
	c, err := r.ConnectServer(ctx, serverName)
	if err != nil {
		return nil, err
	}
	defer c.Close()

	result, err := c.ListTools(ctx, mcp.ListToolsRequest{})
	if err != nil {
		return nil, fmt.Errorf("listing tools from %q: %w", serverName, err)
	}
	return result.Tools, nil
}

// CallTool connects to a server and calls the specified tool.
func (r *Runtime) CallTool(ctx context.Context, serverName, toolName string, args map[string]interface{}) (*mcp.CallToolResult, error) {
	c, err := r.ConnectServer(ctx, serverName)
	if err != nil {
		return nil, err
	}
	defer c.Close()

	request := mcp.CallToolRequest{}
	request.Params.Name = toolName
	request.Params.Arguments = args

	result, err := c.CallTool(ctx, request)
	if err != nil {
		return nil, fmt.Errorf("calling tool %q on %q: %w", toolName, serverName, err)
	}
	return result, nil
}

// ResolveServerTool parses a "server.tool" selector into server name and tool name.
func ResolveServerTool(selector string) (serverName, toolName string) {
	parts := strings.SplitN(selector, ".", 2)
	if len(parts) == 2 {
		return parts[0], parts[1]
	}
	return selector, ""
}
