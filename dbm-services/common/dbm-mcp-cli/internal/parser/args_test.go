package parser

import (
	"reflect"
	"testing"
)

func TestParseArgs_ColonNotation(t *testing.T) {
	args := []string{"issueId:ENG-123", "body:Looks good!"}
	result, err := ParseArgs(args, false, false)
	if err != nil {
		t.Fatal(err)
	}
	if result["issueId"] != "ENG-123" {
		t.Errorf("got issueId=%v, want ENG-123", result["issueId"])
	}
	if result["body"] != "Looks good!" {
		t.Errorf("got body=%v, want 'Looks good!'", result["body"])
	}
}

func TestParseArgs_EqualsNotation(t *testing.T) {
	args := []string{"team=ENG", "count=42"}
	result, err := ParseArgs(args, false, false)
	if err != nil {
		t.Fatal(err)
	}
	if result["team"] != "ENG" {
		t.Errorf("got team=%v, want ENG", result["team"])
	}
	// count should be coerced to float64
	if result["count"] != float64(42) {
		t.Errorf("got count=%v (%T), want float64(42)", result["count"], result["count"])
	}
}

func TestParseArgs_FlagNotation(t *testing.T) {
	args := []string{"--team", "ENG", "--title", "Bug report"}
	result, err := ParseArgs(args, false, false)
	if err != nil {
		t.Fatal(err)
	}
	if result["team"] != "ENG" {
		t.Errorf("got team=%v, want ENG", result["team"])
	}
	if result["title"] != "Bug report" {
		t.Errorf("got title=%v, want 'Bug report'", result["title"])
	}
}

func TestParseArgs_JSONNotation(t *testing.T) {
	args := []string{"--args", `{"team":"ENG","priority":1}`}
	result, err := ParseArgs(args, false, false)
	if err != nil {
		t.Fatal(err)
	}
	if result["team"] != "ENG" {
		t.Errorf("got team=%v, want ENG", result["team"])
	}
	if result["priority"] != float64(1) {
		t.Errorf("got priority=%v, want 1", result["priority"])
	}
}

func TestParseArgs_RawStrings(t *testing.T) {
	args := []string{"count=42", "flag=true"}
	result, err := ParseArgs(args, true, false)
	if err != nil {
		t.Fatal(err)
	}
	if result["count"] != "42" {
		t.Errorf("got count=%v (%T), want string '42'", result["count"], result["count"])
	}
	if result["flag"] != "true" {
		t.Errorf("got flag=%v (%T), want string 'true'", result["flag"], result["flag"])
	}
}

func TestParseArgs_Mixed(t *testing.T) {
	args := []string{"issueId:ENG-123", "--priority", "1", "team=Backend"}
	result, err := ParseArgs(args, false, false)
	if err != nil {
		t.Fatal(err)
	}

	expected := map[string]interface{}{
		"issueId":  "ENG-123",
		"priority": float64(1),
		"team":     "Backend",
	}

	if !reflect.DeepEqual(result, expected) {
		t.Errorf("got %v, want %v", result, expected)
	}
}
