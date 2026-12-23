package config

import (
	"os"
	"testing"
)

func TestExpandEnv_Simple(t *testing.T) {
	os.Setenv("TEST_VAR", "hello")
	defer os.Unsetenv("TEST_VAR")

	result := ExpandEnv("${TEST_VAR}")
	if result != "hello" {
		t.Errorf("ExpandEnv(${TEST_VAR}) = %q, want %q", result, "hello")
	}
}

func TestExpandEnv_Default(t *testing.T) {
	os.Unsetenv("UNSET_VAR")

	result := ExpandEnv("${UNSET_VAR:-fallback}")
	if result != "fallback" {
		t.Errorf("ExpandEnv(${UNSET_VAR:-fallback}) = %q, want %q", result, "fallback")
	}
}

func TestExpandEnv_DefaultWithSet(t *testing.T) {
	os.Setenv("SET_VAR", "actual")
	defer os.Unsetenv("SET_VAR")

	result := ExpandEnv("${SET_VAR:-fallback}")
	if result != "actual" {
		t.Errorf("ExpandEnv(${SET_VAR:-fallback}) = %q, want %q", result, "actual")
	}
}

func TestExpandEnv_Multiple(t *testing.T) {
	os.Setenv("HOST", "localhost")
	os.Setenv("PORT", "8080")
	defer os.Unsetenv("HOST")
	defer os.Unsetenv("PORT")

	result := ExpandEnv("http://${HOST}:${PORT}/api")
	if result != "http://localhost:8080/api" {
		t.Errorf("got %q, want %q", result, "http://localhost:8080/api")
	}
}

func TestExpandEnv_Unset(t *testing.T) {
	os.Unsetenv("NOPE")
	result := ExpandEnv("${NOPE}")
	if result != "${NOPE}" {
		t.Errorf("got %q, want %q", result, "${NOPE}")
	}
}

func TestParseJSONC(t *testing.T) {
	input := []byte(`{
		// This is a comment
		"mcpServers": {
			"test": {
				"command": "node",
				"args": ["server.js"] // trailing comment
			}
		}
	}`)

	var cfg McporterConfig
	err := ParseJSONC(input, &cfg)
	if err != nil {
		t.Fatal(err)
	}

	sc, ok := cfg.McpServers["test"]
	if !ok {
		t.Fatal("expected 'test' server in config")
	}
	if sc.Command != "node" {
		t.Errorf("got command=%q, want %q", sc.Command, "node")
	}
	if len(sc.Args) != 1 || sc.Args[0] != "server.js" {
		t.Errorf("got args=%v, want [server.js]", sc.Args)
	}
}
