package parser

import (
	"encoding/json"
	"strconv"
	"strings"
)

// coerceValue attempts to convert string values to appropriate Go types.
// If rawStrings or noCoerce is true, returns the value as-is.
func coerceValue(s string, rawStrings, noCoerce bool) interface{} {
	if rawStrings || noCoerce {
		return s
	}

	// Try boolean
	lower := strings.ToLower(s)
	if lower == "true" {
		return true
	}
	if lower == "false" {
		return false
	}

	// Try JSON object or array
	trimmed := strings.TrimSpace(s)
	if len(trimmed) > 1 && (trimmed[0] == '{' || trimmed[0] == '[') {
		var jsonVal interface{}
		if err := json.Unmarshal([]byte(trimmed), &jsonVal); err == nil {
			return jsonVal
		}
	}

	// Try integer
	if i, err := strconv.ParseInt(s, 10, 64); err == nil {
		return float64(i) // Use float64 for JSON number compatibility
	}

	// Try float
	if f, err := strconv.ParseFloat(s, 64); err == nil {
		return f
	}

	// Try null
	if lower == "null" {
		return nil
	}

	return s
}
