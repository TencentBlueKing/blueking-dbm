package parser

import "testing"

func TestParseSelector(t *testing.T) {
	tests := []struct {
		input      string
		wantServer string
		wantTool   string
	}{
		{"linear.create_issue", "linear", "create_issue"},
		{"linear", "linear", ""},
		{"my-server.my-tool", "my-server", "my-tool"},
		{"server.tool.with.dots", "server", "tool.with.dots"},
	}

	for _, tt := range tests {
		t.Run(tt.input, func(t *testing.T) {
			server, tool := ParseSelector(tt.input)
			if server != tt.wantServer {
				t.Errorf("ParseSelector(%q) server = %q, want %q", tt.input, server, tt.wantServer)
			}
			if tool != tt.wantTool {
				t.Errorf("ParseSelector(%q) tool = %q, want %q", tt.input, tool, tt.wantTool)
			}
		})
	}
}
