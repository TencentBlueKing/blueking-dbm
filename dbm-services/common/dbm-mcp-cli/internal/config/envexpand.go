package config

import (
	"os"
	"regexp"
	"strings"
)

// envPattern matches ${VAR} and ${VAR:-default} patterns.
var envPattern = regexp.MustCompile(`\$\{([^}]+)\}`)

// ExpandEnv expands environment variable references in a string.
// Supports ${VAR} and ${VAR:-default} syntax.
func ExpandEnv(s string) string {
	return envPattern.ReplaceAllStringFunc(s, func(match string) string {
		// Extract the inner content (without ${ and })
		inner := match[2 : len(match)-1]

		// Check for default value syntax: VAR:-default
		if idx := strings.Index(inner, ":-"); idx != -1 {
			varName := inner[:idx]
			defaultVal := inner[idx+2:]
			if val, ok := os.LookupEnv(varName); ok {
				return val
			}
			return defaultVal
		}

		// Simple ${VAR} expansion
		if val, ok := os.LookupEnv(inner); ok {
			return val
		}
		return match // Keep original if not found
	})
}

// ExpandServerEnv expands environment variables in all string fields of a ServerConfig.
func ExpandServerEnv(sc *ServerConfig) {
	if sc == nil {
		return
	}
	sc.BaseURL = ExpandEnv(sc.BaseURL)
	sc.URL = ExpandEnv(sc.URL)
	sc.ServerURL = ExpandEnv(sc.ServerURL)
	sc.Command = ExpandEnv(sc.Command)
	sc.Cwd = ExpandEnv(sc.Cwd)

	for i, arg := range sc.Args {
		sc.Args[i] = ExpandEnv(arg)
	}
	for k, v := range sc.Env {
		sc.Env[k] = ExpandEnv(v)
	}
	for k, v := range sc.Headers {
		sc.Headers[k] = ExpandEnv(v)
	}
}
