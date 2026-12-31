package atomsys

import (
	"encoding/json"
	"testing"
)

func TestBuildRdbRegexKeys(t *testing.T) {
	got, err := BuildRdbRegex("", []string{"user:1", "a.b"})
	if err != nil {
		t.Fatal(err)
	}
	if got != `^(?:user:1|a\.b)$` {
		t.Fatalf("unexpected regex: %s", got)
	}
}

func TestBuildRdbRegexWhiteWins(t *testing.T) {
	got, err := BuildRdbRegex("^foo", []string{"user:1"})
	if err != nil {
		t.Fatal(err)
	}
	if got != "^foo" {
		t.Fatalf("unexpected regex: %s", got)
	}
}

func TestFilterValueJSON(t *testing.T) {
	raw := []byte(`[
		{"key":"user:1","value":"a"},
		{"key":"user:2","value":"b"},
		{"key":"tmp:1","value":"c"}
	]`)
	out, err := FilterValueJSON(raw, "user:", []string{"user:1", "tmp:1"}, "tmp:")
	if err != nil {
		t.Fatal(err)
	}
	var items []map[string]interface{}
	if err := json.Unmarshal(out, &items); err != nil {
		t.Fatal(err)
	}
	if len(items) != 1 || items[0]["key"] != "user:1" {
		t.Fatalf("unexpected filter result: %s", out)
	}
}

func TestCollectValueJSONKeys(t *testing.T) {
	keys, err := CollectValueJSONKeys([]byte(`[{"key":"user:1","value":"a"},{"key":"user:2","value":"b"}]`))
	if err != nil {
		t.Fatal(err)
	}
	if len(keys) != 2 || keys[0] != "user:1" || keys[1] != "user:2" {
		t.Fatalf("unexpected keys: %#v", keys)
	}
}

func TestCollectValueJSONKeysEmpty(t *testing.T) {
	keys, err := CollectValueJSONKeys([]byte(`[]`))
	if err != nil {
		t.Fatal(err)
	}
	if len(keys) != 0 {
		t.Fatalf("expected 0 keys, got %#v", keys)
	}
}
