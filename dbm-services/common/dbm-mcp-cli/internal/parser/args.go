package parser

import (
	"encoding/json"
	"fmt"
	"strings"
)

// ParseArgs parses tool call arguments from various formats:
// - key:value (colon notation)
// - key=value (equals notation)
// - --key value (flag notation)
// - --args '{"key":"value"}' (JSON notation)
func ParseArgs(args []string, rawStrings, noCoerce bool) (map[string]interface{}, error) {
	result := make(map[string]interface{})

	i := 0
	for i < len(args) {
		arg := args[i]

		// Handle --args JSON
		if arg == "--args" && i+1 < len(args) {
			i++
			var jsonArgs map[string]interface{}
			if err := json.Unmarshal([]byte(args[i]), &jsonArgs); err != nil {
				return nil, fmt.Errorf("invalid JSON in --args: %w", err)
			}
			for k, v := range jsonArgs {
				result[k] = v
			}
			i++
			continue
		}

		// Handle --key value (flag notation)
		if strings.HasPrefix(arg, "--") {
			key := strings.TrimPrefix(arg, "--")
			if i+1 < len(args) {
				i++
				result[key] = coerceValue(args[i], rawStrings, noCoerce)
			} else {
				result[key] = true
			}
			i++
			continue
		}

		// Handle key=value (equals notation)
		if idx := strings.Index(arg, "="); idx > 0 {
			key := arg[:idx]
			value := arg[idx+1:]
			result[key] = coerceValue(value, rawStrings, noCoerce)
			i++
			continue
		}

		// Handle key:value (colon notation)
		if idx := strings.Index(arg, ":"); idx > 0 {
			key := arg[:idx]
			// Value might be the rest of this arg or the next arg
			value := arg[idx+1:]
			if value == "" && i+1 < len(args) {
				i++
				value = args[i]
			}
			// Trim surrounding quotes
			value = strings.Trim(value, "'\"")
			result[key] = coerceValue(value, rawStrings, noCoerce)
			i++
			continue
		}

		// Unknown format - skip
		i++
	}

	return result, nil
}
