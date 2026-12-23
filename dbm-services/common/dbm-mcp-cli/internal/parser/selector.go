package parser

import "strings"

// ParseSelector parses a "server.tool" selector string.
// Returns server name and tool name. If no dot is found, toolName is empty.
func ParseSelector(selector string) (serverName, toolName string) {
	parts := strings.SplitN(selector, ".", 2)
	if len(parts) == 2 {
		return parts[0], parts[1]
	}
	return selector, ""
}
