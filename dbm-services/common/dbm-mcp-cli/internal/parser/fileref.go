package parser

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

const fileRefPrefix = "@"

// IsFileRef checks if a string value is a file reference (starts with "@").
func IsFileRef(s string) bool {
	return strings.HasPrefix(s, fileRefPrefix) && len(s) > 1
}

// ExpandFileRef reads the file referenced by a "@/path/to/file" value
// and returns its content as a string.
func ExpandFileRef(s string) (string, error) {
	path := s[len(fileRefPrefix):]
	path = strings.TrimSpace(path)

	if path == "" {
		return "", fmt.Errorf("empty file path after @")
	}

	// Expand ~ to home directory
	if strings.HasPrefix(path, "~") {
		home, err := os.UserHomeDir()
		if err != nil {
			return "", fmt.Errorf("expanding ~: %w", err)
		}
		path = filepath.Join(home, path[1:])
	}

	// Resolve relative paths against current working directory
	if !filepath.IsAbs(path) {
		cwd, err := os.Getwd()
		if err != nil {
			return "", fmt.Errorf("getting working directory: %w", err)
		}
		path = filepath.Join(cwd, path)
	}

	data, err := os.ReadFile(path)
	if err != nil {
		return "", fmt.Errorf("reading file %q: %w", path, err)
	}

	return string(data), nil
}

// ExpandFileRefs walks through a map of tool arguments and expands any
// string values that start with "@" by reading the referenced file.
// It handles nested maps and slices recursively.
func ExpandFileRefs(args map[string]interface{}) (map[string]interface{}, error) {
	if args == nil {
		return args, nil
	}

	result := make(map[string]interface{}, len(args))
	for k, v := range args {
		expanded, err := expandValue(v)
		if err != nil {
			return nil, fmt.Errorf("expanding file ref for key %q: %w", k, err)
		}
		result[k] = expanded
	}
	return result, nil
}

// expandValue recursively expands file references in a value.
func expandValue(v interface{}) (interface{}, error) {
	switch val := v.(type) {
	case string:
		if IsFileRef(val) {
			content, err := ExpandFileRef(val)
			if err != nil {
				return nil, err
			}
			// If the file content is valid JSON, parse it as a structured value
			// instead of passing it as a raw string.
			trimmed := strings.TrimSpace(content)
			if len(trimmed) > 0 && (trimmed[0] == '{' || trimmed[0] == '[') {
				var parsed interface{}
				if json.Unmarshal([]byte(trimmed), &parsed) == nil {
					return parsed, nil
				}
			}
			return content, nil
		}
		return val, nil

	case map[string]interface{}:
		return ExpandFileRefs(val)

	case []interface{}:
		expanded := make([]interface{}, len(val))
		for i, item := range val {
			exp, err := expandValue(item)
			if err != nil {
				return nil, fmt.Errorf("index %d: %w", i, err)
			}
			expanded[i] = exp
		}
		return expanded, nil

	default:
		return v, nil
	}
}
