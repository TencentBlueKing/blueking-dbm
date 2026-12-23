package output

import (
	"encoding/json"
	"fmt"
	"sort"
	"strings"

	"github.com/mark3labs/mcp-go/mcp"
)

// FormatMode defines the output format.
type FormatMode string

const (
	FormatText     FormatMode = "text"
	FormatMarkdown FormatMode = "markdown"
	FormatJSON     FormatMode = "json"
	FormatRaw      FormatMode = "raw"
)

// FormatCallResult formats a tool call result according to the specified mode.
func FormatCallResult(result *mcp.CallToolResult, mode FormatMode) string {
	switch mode {
	case FormatJSON:
		data, _ := json.MarshalIndent(result, "", "  ")
		return string(data)
	case FormatRaw:
		return formatRawResult(result)
	default:
		return formatTextResult(result)
	}
}

func formatTextResult(result *mcp.CallToolResult) string {
	var sb strings.Builder
	for _, content := range result.Content {
		if textContent, ok := content.(mcp.TextContent); ok {
			sb.WriteString(textContent.Text)
			sb.WriteString("\n")
		}
	}
	return strings.TrimRight(sb.String(), "\n")
}

func formatRawResult(result *mcp.CallToolResult) string {
	data, _ := json.Marshal(result)
	return string(data)
}

// FormatToolSchema pretty-prints a tool's input schema as JSON.
func FormatToolSchema(tool mcp.Tool) string {
	data, _ := json.MarshalIndent(tool.InputSchema, "", "  ")
	return string(data)
}

// FormatToolSignature generates a TypeScript-style signature for a tool.
func FormatToolSignature(tool mcp.Tool, allParameters bool) string {
	var sb strings.Builder

	sb.WriteString(tool.Name)
	sb.WriteString("(")

	props := tool.InputSchema.Properties
	required := make(map[string]bool)
	for _, r := range tool.InputSchema.Required {
		required[r] = true
	}

	// Sort property names for consistent output
	propNames := make([]string, 0, len(props))
	for name := range props {
		propNames = append(propNames, name)
	}
	sort.Strings(propNames)

	first := true
	for _, name := range propNames {
		if !allParameters && !required[name] {
			continue
		}

		if !first {
			sb.WriteString(", ")
		}
		first = false

		sb.WriteString(name)
		if !required[name] {
			sb.WriteString("?")
		}
		sb.WriteString(": ")

		// Get type from property schema
		propSchema := props[name]
		sb.WriteString(schemaTypeString(propSchema))
	}

	sb.WriteString(")")
	return sb.String()
}

// ToolJSDocParts holds the comment and declaration parts of a JSDoc-style tool output.
type ToolJSDocParts struct {
	Comment     string // The /** ... */ block
	Declaration string // The function declaration line
}

// FormatToolJSDoc generates a JSDoc-style comment block with function declaration,
// matching the original mcporter output format. Returns the full combined string.
func FormatToolJSDoc(tool mcp.Tool, allParameters bool) string {
	parts := FormatToolJSDocParts(tool, allParameters)
	return parts.Comment + parts.Declaration
}

// FormatToolJSDocParts generates a JSDoc-style output split into comment and declaration,
// so callers can apply different colors to each part.
func FormatToolJSDocParts(tool mcp.Tool, allParameters bool) ToolJSDocParts {
	props := tool.InputSchema.Properties
	required := make(map[string]bool)
	for _, r := range tool.InputSchema.Required {
		required[r] = true
	}

	// Sort property names for consistent output
	propNames := make([]string, 0, len(props))
	for name := range props {
		propNames = append(propNames, name)
	}
	sort.Strings(propNames)

	// Filter parameters
	paramNames := make([]string, 0, len(propNames))
	for _, name := range propNames {
		if !allParameters && !required[name] {
			continue
		}
		paramNames = append(paramNames, name)
	}

	// Build JSDoc comment
	var comment strings.Builder
	comment.WriteString("  /**\n")

	if tool.Description != "" {
		descLines := wrapText(tool.Description, 80)
		for _, line := range descLines {
			comment.WriteString(fmt.Sprintf("   * %s\n", line))
		}
	}

	if len(paramNames) > 0 && tool.Description != "" {
		comment.WriteString("   *\n")
	}

	for _, name := range paramNames {
		optMark := ""
		if !required[name] {
			optMark = "?"
		}

		desc := getPropertyDescription(props[name])
		if desc != "" {
			paramLine := fmt.Sprintf("@param %s%s %s", name, optMark, desc)
			wrapped := wrapText(paramLine, 76)
			for i, line := range wrapped {
				if i == 0 {
					comment.WriteString(fmt.Sprintf("   * %s\n", line))
				} else {
					comment.WriteString(fmt.Sprintf("   *%s%s\n", strings.Repeat(" ", 20), line))
				}
			}
		} else {
			comment.WriteString(fmt.Sprintf("   * @param %s%s\n", name, optMark))
		}
	}

	comment.WriteString("   */\n")

	// Build function declaration
	var decl strings.Builder
	decl.WriteString("  function ")
	decl.WriteString(tool.Name)
	decl.WriteString("(")

	first := true
	for _, name := range paramNames {
		if !first {
			decl.WriteString(", ")
		}
		first = false

		decl.WriteString(name)
		if !required[name] {
			decl.WriteString("?")
		}
		decl.WriteString(": ")
		propSchema := props[name]
		decl.WriteString(schemaTypeString(propSchema))
	}

	decl.WriteString(");\n")

	return ToolJSDocParts{
		Comment:     comment.String(),
		Declaration: decl.String(),
	}
}

// getPropertyDescription extracts description from a JSON schema property.
func getPropertyDescription(prop interface{}) string {
	propMap, ok := prop.(map[string]interface{})
	if !ok {
		return ""
	}
	if desc, ok := propMap["description"]; ok {
		if s, ok := desc.(string); ok {
			return s
		}
	}
	return ""
}

// wrapText wraps a string to the specified width, splitting on word boundaries.
func wrapText(text string, width int) []string {
	if len(text) <= width {
		return []string{text}
	}

	var lines []string
	words := strings.Fields(text)
	currentLine := ""

	for _, word := range words {
		if currentLine == "" {
			currentLine = word
		} else if len(currentLine)+1+len(word) <= width {
			currentLine += " " + word
		} else {
			lines = append(lines, currentLine)
			currentLine = word
		}
	}
	if currentLine != "" {
		lines = append(lines, currentLine)
	}

	return lines
}

// FormatToolDetail generates detailed info for a single tool using JSDoc format.
func FormatToolDetail(tool mcp.Tool, showSchema bool) string {
	var sb strings.Builder

	// Always show all parameters in detail view
	sb.WriteString(FormatToolJSDoc(tool, true))

	if showSchema {
		sb.WriteString(fmt.Sprintf("\nSchema:\n%s\n", FormatToolSchema(tool)))
	}

	return sb.String()
}

// schemaTypeString returns a TypeScript-style type string from a JSON schema property.
func schemaTypeString(prop interface{}) string {
	propMap, ok := prop.(map[string]interface{})
	if !ok {
		return "any"
	}

	if t, ok := propMap["type"]; ok {
		typeStr, _ := t.(string)
		switch typeStr {
		case "string":
			if enum, ok := propMap["enum"]; ok {
				return formatEnum(enum)
			}
			return "string"
		case "number", "integer":
			return "number"
		case "boolean":
			return "boolean"
		case "array":
			if items, ok := propMap["items"]; ok {
				return schemaTypeString(items) + "[]"
			}
			return "any[]"
		case "object":
			return "object"
		default:
			return typeStr
		}
	}

	return "any"
}

func formatEnum(enum interface{}) string {
	arr, ok := enum.([]interface{})
	if !ok {
		return "string"
	}
	values := make([]string, 0, len(arr))
	for _, v := range arr {
		values = append(values, fmt.Sprintf("%q", v))
	}
	return strings.Join(values, " | ")
}
