package parser

import (
	"testing"
)

func TestIsFuncCall(t *testing.T) {
	tests := []struct {
		input string
		want  bool
	}{
		{"server.tool(arg: 1)", true},
		{"server.tool()", true},
		{`linear.create_comment(issueId: "LNR-123", body: "Hi")`, true},
		{"server.tool", false},
		{"key:value", false},
		{"()", true}, // technically matches, but ParseFuncCall will reject it
		{`https://example.com/api.getComponent(component: "vortex")`, true},
	}

	for _, tt := range tests {
		got := IsFuncCall(tt.input)
		if got != tt.want {
			t.Errorf("IsFuncCall(%q) = %v, want %v", tt.input, got, tt.want)
		}
	}
}

func TestParseFuncCall_NamedArgs(t *testing.T) {
	result, err := ParseFuncCall(`linear.create_comment(issueId: "LNR-123", body: "Hello world")`)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	if result.Server != "linear" {
		t.Errorf("server = %q, want %q", result.Server, "linear")
	}
	if result.Tool != "create_comment" {
		t.Errorf("tool = %q, want %q", result.Tool, "create_comment")
	}
	if result.Args["issueId"] != "LNR-123" {
		t.Errorf("issueId = %v, want %q", result.Args["issueId"], "LNR-123")
	}
	if result.Args["body"] != "Hello world" {
		t.Errorf("body = %v, want %q", result.Args["body"], "Hello world")
	}
}

func TestParseFuncCall_PositionalArgs(t *testing.T) {
	result, err := ParseFuncCall(`context7.resolve-library-id("React hooks docs", "react")`)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	if result.Server != "context7" {
		t.Errorf("server = %q, want %q", result.Server, "context7")
	}
	if result.Tool != "resolve-library-id" {
		t.Errorf("tool = %q, want %q", result.Tool, "resolve-library-id")
	}
	if result.Args["_0"] != "React hooks docs" {
		t.Errorf("_0 = %v, want %q", result.Args["_0"], "React hooks docs")
	}
	if result.Args["_1"] != "react" {
		t.Errorf("_1 = %v, want %q", result.Args["_1"], "react")
	}
}

func TestParseFuncCall_MixedTypes(t *testing.T) {
	result, err := ParseFuncCall(`myserver.my_tool(name: "test", count: 42, enabled: true, data: null)`)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	if result.Args["name"] != "test" {
		t.Errorf("name = %v, want %q", result.Args["name"], "test")
	}
	if result.Args["count"] != float64(42) {
		t.Errorf("count = %v, want %v", result.Args["count"], float64(42))
	}
	if result.Args["enabled"] != true {
		t.Errorf("enabled = %v, want %v", result.Args["enabled"], true)
	}
	if result.Args["data"] != nil {
		t.Errorf("data = %v, want nil", result.Args["data"])
	}
}

func TestParseFuncCall_ArrayArg(t *testing.T) {
	result, err := ParseFuncCall(`server.tool(ids: [1, 2, 3])`)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	arr, ok := result.Args["ids"].([]interface{})
	if !ok {
		t.Fatalf("ids is not []interface{}, got %T", result.Args["ids"])
	}
	if len(arr) != 3 {
		t.Errorf("len(ids) = %d, want 3", len(arr))
	}
	if arr[0] != float64(1) {
		t.Errorf("ids[0] = %v, want 1", arr[0])
	}
}

func TestParseFuncCall_ObjectArg(t *testing.T) {
	result, err := ParseFuncCall(`server.tool(config: { host: "localhost", port: 8080 })`)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	obj, ok := result.Args["config"].(map[string]interface{})
	if !ok {
		t.Fatalf("config is not map, got %T", result.Args["config"])
	}
	if obj["host"] != "localhost" {
		t.Errorf("config.host = %v, want %q", obj["host"], "localhost")
	}
	if obj["port"] != float64(8080) {
		t.Errorf("config.port = %v, want %v", obj["port"], float64(8080))
	}
}

func TestParseFuncCall_EmptyArgs(t *testing.T) {
	result, err := ParseFuncCall(`server.tool()`)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	if result.Server != "server" {
		t.Errorf("server = %q, want %q", result.Server, "server")
	}
	if result.Tool != "tool" {
		t.Errorf("tool = %q, want %q", result.Tool, "tool")
	}
	if len(result.Args) != 0 {
		t.Errorf("args count = %d, want 0", len(result.Args))
	}
}

func TestParseFuncCall_NoServer(t *testing.T) {
	result, err := ParseFuncCall(`tool_name(key: "value")`)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	if result.Server != "tool_name" {
		t.Errorf("server = %q, want %q", result.Server, "tool_name")
	}
	if result.Tool != "" {
		t.Errorf("tool = %q, want empty", result.Tool)
	}
}

func TestParseFuncCall_URLSelector(t *testing.T) {
	result, err := ParseFuncCall(`https://www.shadcn.io/api/mcp.getComponent(component: "vortex")`)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	if result.Server != "https://www.shadcn.io/api/mcp" {
		t.Errorf("server = %q, want %q", result.Server, "https://www.shadcn.io/api/mcp")
	}
	if result.Tool != "getComponent" {
		t.Errorf("tool = %q, want %q", result.Tool, "getComponent")
	}
	if result.Args["component"] != "vortex" {
		t.Errorf("component = %v, want %q", result.Args["component"], "vortex")
	}
}

func TestParseFuncCall_FloatNumber(t *testing.T) {
	result, err := ParseFuncCall(`server.tool(temp: 3.14, neg: -1.5)`)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	if result.Args["temp"] != float64(3.14) {
		t.Errorf("temp = %v, want %v", result.Args["temp"], 3.14)
	}
	if result.Args["neg"] != float64(-1.5) {
		t.Errorf("neg = %v, want %v", result.Args["neg"], -1.5)
	}
}

func TestParseFuncCall_EscapedString(t *testing.T) {
	result, err := ParseFuncCall(`server.tool(msg: "hello \"world\"")`)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	if result.Args["msg"] != `hello "world"` {
		t.Errorf("msg = %v, want %q", result.Args["msg"], `hello "world"`)
	}
}

func TestParseFuncCall_NestedArray(t *testing.T) {
	result, err := ParseFuncCall(`server.tool(matrix: [[1, 2], [3, 4]])`)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	arr, ok := result.Args["matrix"].([]interface{})
	if !ok {
		t.Fatalf("matrix is not array, got %T", result.Args["matrix"])
	}
	if len(arr) != 2 {
		t.Errorf("len(matrix) = %d, want 2", len(arr))
	}
}

func TestParseFuncCall_ErrorCases(t *testing.T) {
	tests := []struct {
		name  string
		input string
	}{
		{"missing paren", "server.tool"},
		{"missing close", "server.tool(arg: 1"},
		{"empty name", "(arg: 1)"},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			_, err := ParseFuncCall(tt.input)
			if err == nil {
				t.Errorf("ParseFuncCall(%q) expected error, got nil", tt.input)
			}
		})
	}
}
