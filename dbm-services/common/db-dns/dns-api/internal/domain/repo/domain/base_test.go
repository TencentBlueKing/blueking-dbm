package domain

import (
	"reflect"
	"testing"
)

func TestBuildInsCond(t *testing.T) {
	cases := []struct {
		name     string
		ins      []string
		wantCond string
		wantArgs []interface{}
	}{
		{
			name:     "single ip#port",
			ins:      []string{"1.1.1.1#10002"},
			wantCond: "ip = ? and port = ?",
			wantArgs: []interface{}{"1.1.1.1", 10002},
		},
		{
			name:     "single ip#0 matches any port",
			ins:      []string{"1.1.1.1#0"},
			wantCond: "ip = ?",
			wantArgs: []interface{}{"1.1.1.1"},
		},
		{
			name:     "multiple ip#port",
			ins:      []string{"1.1.1.1#53", "2.2.2.2#5353"},
			wantCond: "((ip = ? and port = ?) or (ip = ? and port = ?))",
			wantArgs: []interface{}{"1.1.1.1", 53, "2.2.2.2", 5353},
		},
		{
			name:     "mixed ip#port and ip#0",
			ins:      []string{"1.1.1.1#53", "2.2.2.2#0"},
			wantCond: "(ip = ? or (ip = ? and port = ?))",
			wantArgs: []interface{}{"2.2.2.2", "1.1.1.1", 53},
		},
		{
			name:     "only ip#0 items",
			ins:      []string{"1.1.1.1#0", "2.2.2.2#0"},
			wantCond: "(ip = ? or ip = ?)",
			wantArgs: []interface{}{"1.1.1.1", "2.2.2.2"},
		},
		{
			name:     "invalid items never match",
			ins:      []string{"1.1.1.1", "2.2.2.2#abc"},
			wantCond: "1 = 0",
			wantArgs: nil,
		},
		{
			name:     "empty ins never match",
			ins:      nil,
			wantCond: "1 = 0",
			wantArgs: nil,
		},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			cond, args := buildInsCond(c.ins)
			if cond != c.wantCond {
				t.Errorf("cond = %q, want %q", cond, c.wantCond)
			}
			if !reflect.DeepEqual(args, c.wantArgs) {
				t.Errorf("args = %#v, want %#v", args, c.wantArgs)
			}
		})
	}
}

func TestBuildMatchCond(t *testing.T) {
	cases := []struct {
		name     string
		exact    []string
		ips      []string
		wantCond string
		wantArgs []interface{}
	}{
		{
			name:     "ips only",
			exact:    nil,
			ips:      []string{"1.1.1.1", "2.2.2.2"},
			wantCond: "(ip = ? or ip = ?)",
			wantArgs: []interface{}{"1.1.1.1", "2.2.2.2"},
		},
		{
			name:     "exact only",
			exact:    []string{"1.1.1.1#10002"},
			ips:      nil,
			wantCond: "ip = ? and port = ?",
			wantArgs: []interface{}{"1.1.1.1", 10002},
		},
		{
			name:     "exact and ips mixed",
			exact:    []string{"1.1.1.1#53"},
			ips:      []string{"2.2.2.2"},
			wantCond: "(ip = ? or (ip = ? and port = ?))",
			wantArgs: []interface{}{"2.2.2.2", "1.1.1.1", 53},
		},
		{
			name:     "exact ip#0 means port 0 not any port",
			exact:    []string{"1.1.1.1#0"},
			ips:      nil,
			wantCond: "ip = ? and port = ?",
			wantArgs: []interface{}{"1.1.1.1", 0},
		},
		{
			name:     "empty ip skipped",
			exact:    nil,
			ips:      []string{"", "1.1.1.1"},
			wantCond: "ip = ?",
			wantArgs: []interface{}{"1.1.1.1"},
		},
		{
			name:     "all unparsable never match",
			exact:    []string{"1.1.1.1", "2.2.2.2#x"},
			ips:      nil,
			wantCond: "1 = 0",
			wantArgs: nil,
		},
		{
			name:     "leading zero port never matches",
			exact:    []string{"1.1.1.1#053", "2.2.2.2#00"},
			ips:      nil,
			wantCond: "1 = 0",
			wantArgs: nil,
		},
		{
			name:     "both empty never match",
			exact:    nil,
			ips:      nil,
			wantCond: "1 = 0",
			wantArgs: nil,
		},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			cond, args := buildMatchCond(c.exact, c.ips)
			if cond != c.wantCond {
				t.Errorf("cond = %q, want %q", cond, c.wantCond)
			}
			if !reflect.DeepEqual(args, c.wantArgs) {
				t.Errorf("args = %#v, want %#v", args, c.wantArgs)
			}
		})
	}
}
