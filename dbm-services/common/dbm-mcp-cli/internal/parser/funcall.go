package parser

import (
	"fmt"
	"strings"
	"unicode"
)

// FuncCallResult represents a parsed function-call expression.
type FuncCallResult struct {
	Server string
	Tool   string
	Args   map[string]interface{}
}

// IsFuncCall checks if the input looks like a function-call expression.
// A function-call expression contains '(' somewhere.
func IsFuncCall(s string) bool {
	return strings.Contains(s, "(") && strings.HasSuffix(strings.TrimSpace(s), ")")
}

// ParseFuncCall parses a function-call expression like:
//
//	server.tool_name(arg1: "value1", arg2: 42)
//	server.tool_name("positional1", "positional2")
//	tool_name(arg1: "value1")
//
// It returns the parsed server, tool, and arguments.
// For positional arguments (without key:), they are stored as "_0", "_1", etc.
func ParseFuncCall(expr string) (*FuncCallResult, error) {
	expr = strings.TrimSpace(expr)

	// Find the opening parenthesis
	parenIdx := strings.Index(expr, "(")
	if parenIdx < 0 {
		return nil, fmt.Errorf("not a function-call expression: missing '('")
	}

	// Must end with ')'
	if !strings.HasSuffix(expr, ")") {
		return nil, fmt.Errorf("not a function-call expression: missing closing ')'")
	}

	// Extract selector (server.tool or just tool)
	selector := strings.TrimSpace(expr[:parenIdx])
	if selector == "" {
		return nil, fmt.Errorf("empty function name")
	}

	// Extract the arguments string (between parentheses)
	argsStr := expr[parenIdx+1 : len(expr)-1]
	argsStr = strings.TrimSpace(argsStr)

	// Parse server and tool from selector
	var server, tool string

	// Check if selector contains a URL (has "://" or starts with known protocol)
	if strings.Contains(selector, "://") {
		// URL form: https://example.com/path.tool_name
		lastDot := strings.LastIndex(selector, ".")
		if lastDot < 0 {
			return nil, fmt.Errorf("cannot determine tool name from URL selector %q", selector)
		}
		server = selector[:lastDot]
		tool = selector[lastDot+1:]
	} else {
		server, tool = ParseSelector(selector)
	}

	// Parse arguments
	args, err := parseFuncArgs(argsStr)
	if err != nil {
		return nil, fmt.Errorf("parsing arguments: %w", err)
	}

	return &FuncCallResult{
		Server: server,
		Tool:   tool,
		Args:   args,
	}, nil
}

// parseFuncArgs parses the arguments inside parentheses.
// Supports named args (key: value) and positional args.
func parseFuncArgs(s string) (map[string]interface{}, error) {
	result := make(map[string]interface{})
	if s == "" {
		return result, nil
	}

	tokens, err := splitArgs(s)
	if err != nil {
		return nil, err
	}

	posIdx := 0
	for _, token := range tokens {
		token = strings.TrimSpace(token)
		if token == "" {
			continue
		}

		// Check if this is a named argument (key: value)
		key, value, isNamed := splitNamedArg(token)
		if isNamed {
			parsed, err := parseValue(strings.TrimSpace(value))
			if err != nil {
				return nil, fmt.Errorf("parsing value for key %q: %w", key, err)
			}
			result[key] = parsed
		} else {
			// Positional argument
			parsed, err := parseValue(token)
			if err != nil {
				return nil, fmt.Errorf("parsing positional argument %d: %w", posIdx, err)
			}
			result[fmt.Sprintf("_%d", posIdx)] = parsed
			posIdx++
		}
	}

	return result, nil
}

// splitArgs splits the arguments string by commas, respecting nested structures.
func splitArgs(s string) ([]string, error) {
	var result []string
	var current strings.Builder
	depth := 0 // tracks {} and [] nesting
	inStr := false
	strChar := byte(0)

	for i := 0; i < len(s); i++ {
		ch := s[i]

		if inStr {
			current.WriteByte(ch)
			if ch == '\\' && i+1 < len(s) {
				i++
				current.WriteByte(s[i])
				continue
			}
			if ch == strChar {
				inStr = false
			}
			continue
		}

		switch ch {
		case '"':
			inStr = true
			strChar = ch
			current.WriteByte(ch)
		case '{', '[':
			depth++
			current.WriteByte(ch)
		case '}', ']':
			depth--
			if depth < 0 {
				return nil, fmt.Errorf("unexpected closing bracket at position %d", i)
			}
			current.WriteByte(ch)
		case ',':
			if depth == 0 {
				result = append(result, current.String())
				current.Reset()
			} else {
				current.WriteByte(ch)
			}
		default:
			current.WriteByte(ch)
		}
	}

	if inStr {
		return nil, fmt.Errorf("unterminated string")
	}
	if depth != 0 {
		return nil, fmt.Errorf("unmatched brackets")
	}

	last := current.String()
	if strings.TrimSpace(last) != "" {
		result = append(result, last)
	}

	return result, nil
}

// splitNamedArg tries to split "key: value" into key and value.
// Returns isNamed=false if it's not a named argument.
func splitNamedArg(s string) (key, value string, isNamed bool) {
	s = strings.TrimSpace(s)

	// A named arg must start with an identifier (alphanumeric or _),
	// followed by ':'
	colonIdx := -1
	for i, ch := range s {
		if ch == ':' {
			colonIdx = i
			break
		}
		if ch == '"' || ch == '\'' || ch == '[' || ch == '{' {
			// If we hit a literal value start before ':', it's positional
			return "", "", false
		}
		if !unicode.IsLetter(ch) && !unicode.IsDigit(ch) && ch != '_' && ch != '-' {
			return "", "", false
		}
	}

	if colonIdx <= 0 {
		return "", "", false
	}

	key = strings.TrimSpace(s[:colonIdx])
	value = strings.TrimSpace(s[colonIdx+1:])

	// Validate key is an identifier
	if !isValidIdentifier(key) {
		return "", "", false
	}

	return key, value, true
}

// isValidIdentifier checks if s is a valid identifier (letters, digits, _, -).
func isValidIdentifier(s string) bool {
	if s == "" {
		return false
	}
	for i, ch := range s {
		if i == 0 && !unicode.IsLetter(ch) && ch != '_' {
			return false
		}
		if !unicode.IsLetter(ch) && !unicode.IsDigit(ch) && ch != '_' && ch != '-' {
			return false
		}
	}
	return true
}

// parseValue parses a value literal from the function-call syntax.
// Supports: strings ("..."), numbers, booleans, null, arrays [...], objects {...}.
func parseValue(s string) (interface{}, error) {
	s = strings.TrimSpace(s)
	if s == "" {
		return nil, fmt.Errorf("empty value")
	}

	// String literal
	if len(s) >= 2 && s[0] == '"' && s[len(s)-1] == '"' {
		return unescapeString(s[1 : len(s)-1])
	}

	// Boolean
	lower := strings.ToLower(s)
	if lower == "true" {
		return true, nil
	}
	if lower == "false" {
		return false, nil
	}

	// Null
	if lower == "null" {
		return nil, nil
	}

	// Number (integer or float)
	if isNumeric(s) {
		return parseNumber(s)
	}

	// Array
	if len(s) >= 2 && s[0] == '[' && s[len(s)-1] == ']' {
		return parseArray(s)
	}

	// Object
	if len(s) >= 2 && s[0] == '{' && s[len(s)-1] == '}' {
		return parseObject(s)
	}

	// Bare word (treat as string)
	return s, nil
}

// unescapeString handles basic escape sequences in a string.
func unescapeString(s string) (string, error) {
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] == '\\' && i+1 < len(s) {
			i++
			switch s[i] {
			case '"':
				b.WriteByte('"')
			case '\\':
				b.WriteByte('\\')
			case 'n':
				b.WriteByte('\n')
			case 't':
				b.WriteByte('\t')
			case 'r':
				b.WriteByte('\r')
			default:
				b.WriteByte('\\')
				b.WriteByte(s[i])
			}
		} else {
			b.WriteByte(s[i])
		}
	}
	return b.String(), nil
}

// isNumeric checks if a string looks like a number.
func isNumeric(s string) bool {
	if s == "" {
		return false
	}
	start := 0
	if s[0] == '-' || s[0] == '+' {
		start = 1
		if len(s) == 1 {
			return false
		}
	}
	hasDot := false
	hasE := false
	for i := start; i < len(s); i++ {
		ch := s[i]
		if ch >= '0' && ch <= '9' {
			continue
		}
		if ch == '.' && !hasDot && !hasE {
			hasDot = true
			continue
		}
		if (ch == 'e' || ch == 'E') && !hasE && i > start {
			hasE = true
			if i+1 < len(s) && (s[i+1] == '+' || s[i+1] == '-') {
				i++
			}
			continue
		}
		return false
	}
	return true
}

// parseNumber parses a numeric string to float64.
func parseNumber(s string) (float64, error) {
	var f float64
	_, err := fmt.Sscanf(s, "%g", &f)
	if err != nil {
		return 0, fmt.Errorf("invalid number %q", s)
	}
	return f, nil
}

// parseArray parses an array literal like [1, 2, 3].
func parseArray(s string) ([]interface{}, error) {
	inner := strings.TrimSpace(s[1 : len(s)-1])
	if inner == "" {
		return []interface{}{}, nil
	}

	items, err := splitArgs(inner)
	if err != nil {
		return nil, fmt.Errorf("parsing array: %w", err)
	}

	result := make([]interface{}, 0, len(items))
	for _, item := range items {
		val, err := parseValue(strings.TrimSpace(item))
		if err != nil {
			return nil, err
		}
		result = append(result, val)
	}
	return result, nil
}

// parseObject parses an object literal like { key: "value" }.
func parseObject(s string) (map[string]interface{}, error) {
	inner := strings.TrimSpace(s[1 : len(s)-1])
	if inner == "" {
		return map[string]interface{}{}, nil
	}

	items, err := splitArgs(inner)
	if err != nil {
		return nil, fmt.Errorf("parsing object: %w", err)
	}

	result := make(map[string]interface{})
	for _, item := range items {
		item = strings.TrimSpace(item)
		key, value, isNamed := splitNamedArg(item)
		if !isNamed {
			return nil, fmt.Errorf("object entries must be key: value pairs, got %q", item)
		}
		val, err := parseValue(value)
		if err != nil {
			return nil, err
		}
		result[key] = val
	}
	return result, nil
}
