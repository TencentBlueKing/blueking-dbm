/**
 * MIT License
 *
 * Copyright (c) 2023 腾讯蓝鲸
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

// Package page implements the opaque cursor and page result shared by paginated dbha-cli commands.
package page

import (
	"encoding/base64"
	"encoding/json"
	"fmt"
	"hash/fnv"
	"strings"
)

const (
	// DefaultLimit is the default number of items per page.
	DefaultLimit = 50
	// MaxLimit is the largest accepted page size.
	MaxLimit = 1000
	// AllMaxRows caps the rows emitted by one --all invocation.
	AllMaxRows = 100000
)

// Cursor is the decoded form of a page token. Command and Scope bind a token to the
// command and filter parameters that produced it, so it cannot be replayed elsewhere.
type Cursor struct {
	Command string `json:"c"`
	Scope   string `json:"s"`
	ID      int64  `json:"i,omitempty"`
	Key     string `json:"k,omitempty"`
	Offset  int    `json:"o,omitempty"`
}

// Result is one page of items.
type Result[T any] struct {
	Items      []T    `json:"items"`
	NextCursor string `json:"next_cursor"`
	HasMore    bool   `json:"has_more"`
}

// ValidateLimit checks that limit is within [1, MaxLimit].
func ValidateLimit(limit int) error {
	if limit < 1 || limit > MaxLimit {
		return fmt.Errorf("limit must be between 1 and %d, got: %d", MaxLimit, limit)
	}

	return nil
}

// Scope returns a short stable fingerprint of the filter parameters.
func Scope(params ...string) string {
	h := fnv.New64a()
	_, _ = h.Write([]byte(strings.Join(params, "\x00")))

	return fmt.Sprintf("%016x", h.Sum64())
}

// Encode serializes the cursor into an opaque URL-safe token.
func Encode(c Cursor) string {
	data, _ := json.Marshal(c)

	return base64.RawURLEncoding.EncodeToString(data)
}

// Decode parses token and verifies it belongs to command and scope.
// An empty token decodes to the first page.
func Decode(token, command, scope string) (Cursor, error) {
	first := Cursor{Command: command, Scope: scope}
	if token == "" {
		return first, nil
	}

	data, err := base64.RawURLEncoding.DecodeString(token)
	if err != nil {
		return first, fmt.Errorf("invalid cursor")
	}

	var c Cursor
	if err := json.Unmarshal(data, &c); err != nil {
		return first, fmt.Errorf("invalid cursor")
	}

	if c.Command != command {
		return first, fmt.Errorf("cursor belongs to command: %s, not: %s", c.Command, command)
	}

	if c.Scope != scope {
		return first, fmt.Errorf("cursor was created with different filter parameters")
	}

	return c, nil
}

// Trim cuts items fetched with limit+1 down to limit and reports whether more exist.
func Trim[T any](items []T, limit int) ([]T, bool) {
	if len(items) > limit {
		return items[:limit], true
	}

	return items, false
}
