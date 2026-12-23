package config

import (
	"encoding/json"

	"github.com/tidwall/jsonc"
)

// ParseJSONC parses JSONC (JSON with comments) content into the target struct.
func ParseJSONC(data []byte, v interface{}) error {
	// Strip comments and trailing commas
	cleaned := jsonc.ToJSON(data)
	return json.Unmarshal(cleaned, v)
}
