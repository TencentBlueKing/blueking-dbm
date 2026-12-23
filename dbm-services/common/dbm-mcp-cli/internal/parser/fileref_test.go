package parser

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"testing"
)

func TestIsFileRef(t *testing.T) {
	tests := []struct {
		input    string
		expected bool
	}{
		{"@/tmp/file.txt", true},
		{"@./relative.json", true},
		{"@~/home.txt", true},
		{"@file.txt", true},
		{"@", false}, // just @ with nothing after
		{"", false},  // empty
		{"hello", false},
		{"/tmp/file", false},
		{"@@ double", true}, // starts with @ and has content
	}

	for _, tt := range tests {
		got := IsFileRef(tt.input)
		if got != tt.expected {
			t.Errorf("IsFileRef(%q) = %v, want %v", tt.input, got, tt.expected)
		}
	}
}

func TestExpandFileRef(t *testing.T) {
	// Create a temp file with known content
	dir := t.TempDir()
	testFile := filepath.Join(dir, "test.txt")
	content := "hello world\nline 2"
	if err := os.WriteFile(testFile, []byte(content), 0644); err != nil {
		t.Fatal(err)
	}

	// Test absolute path
	got, err := ExpandFileRef("@" + testFile)
	if err != nil {
		t.Fatalf("ExpandFileRef(@%s) error: %v", testFile, err)
	}
	if got != content {
		t.Errorf("got %q, want %q", got, content)
	}

	// Test non-existent file
	_, err = ExpandFileRef("@/nonexistent/path/file.txt")
	if err == nil {
		t.Error("expected error for non-existent file")
	}

	// Test empty path
	_, err = ExpandFileRef("@")
	if err == nil {
		t.Error("expected error for empty path")
	}
}

func TestExpandFileRefs(t *testing.T) {
	// Create temp files
	dir := t.TempDir()

	file1 := filepath.Join(dir, "query.sql")
	os.WriteFile(file1, []byte("SELECT * FROM users"), 0644)

	file2 := filepath.Join(dir, "config.json")
	os.WriteFile(file2, []byte(`{"host": "localhost"}`), 0644)

	tests := []struct {
		name     string
		input    map[string]interface{}
		expected map[string]interface{}
	}{
		{
			name: "simple file ref",
			input: map[string]interface{}{
				"sql": "@" + file1,
			},
			expected: map[string]interface{}{
				"sql": "SELECT * FROM users",
			},
		},
		{
			name: "mixed values",
			input: map[string]interface{}{
				"sql":     "@" + file1,
				"timeout": float64(30),
				"name":    "test",
			},
			expected: map[string]interface{}{
				"sql":     "SELECT * FROM users",
				"timeout": float64(30),
				"name":    "test",
			},
		},
		{
			name: "nested map with file ref (JSON file parsed as object)",
			input: map[string]interface{}{
				"config": map[string]interface{}{
					"data": "@" + file2,
				},
			},
			expected: map[string]interface{}{
				"config": map[string]interface{}{
					"data": map[string]interface{}{"host": "localhost"},
				},
			},
		},
		{
			name: "array with file ref (JSON file parsed as object)",
			input: map[string]interface{}{
				"files": []interface{}{"@" + file1, "@" + file2},
			},
			expected: map[string]interface{}{
				"files": []interface{}{"SELECT * FROM users", map[string]interface{}{"host": "localhost"}},
			},
		},
		{
			name: "no file refs",
			input: map[string]interface{}{
				"key": "value",
				"num": float64(42),
			},
			expected: map[string]interface{}{
				"key": "value",
				"num": float64(42),
			},
		},
		{
			name:     "nil args",
			input:    nil,
			expected: nil,
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := ExpandFileRefs(tt.input)
			if err != nil {
				t.Fatalf("ExpandFileRefs() error: %v", err)
			}

			if tt.input == nil {
				if got != nil {
					t.Errorf("expected nil, got %v", got)
				}
				return
			}

			// Use JSON-based deep comparison for robust nested checking
			gotJSON, _ := json.Marshal(got)
			expectedJSON, _ := json.Marshal(tt.expected)
			if !reflect.DeepEqual(got, tt.expected) {
				t.Errorf("mismatch:\n  got:  %s\n  want: %s", gotJSON, expectedJSON)
			}
		})
	}
}

func TestExpandFileRefsError(t *testing.T) {
	args := map[string]interface{}{
		"file": "@/nonexistent/file.txt",
	}

	_, err := ExpandFileRefs(args)
	if err == nil {
		t.Error("expected error for non-existent file reference")
	}
}
