package parser

import "testing"

func TestCoerceValue(t *testing.T) {
	tests := []struct {
		input      string
		rawStrings bool
		noCoerce   bool
		want       interface{}
	}{
		{"42", false, false, float64(42)},
		{"3.14", false, false, float64(3.14)},
		{"true", false, false, true},
		{"false", false, false, false},
		{"null", false, false, nil},
		{"hello", false, false, "hello"},
		{"42", true, false, "42"},
		{"true", false, true, "true"},
		{"3.14", true, false, "3.14"},
	}

	for _, tt := range tests {
		t.Run(tt.input, func(t *testing.T) {
			got := coerceValue(tt.input, tt.rawStrings, tt.noCoerce)
			if got != tt.want {
				t.Errorf("coerceValue(%q, rawStrings=%v, noCoerce=%v) = %v (%T), want %v (%T)",
					tt.input, tt.rawStrings, tt.noCoerce, got, got, tt.want, tt.want)
			}
		})
	}
}
