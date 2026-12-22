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
	"strconv"
)

const (
	// DefaultLimit is the default number of items per page.
	DefaultLimit = 10
	// MaxLimit is the largest accepted page size.
	MaxLimit = 1000
	// AllMaxRows caps the rows emitted by one --all invocation.
	AllMaxRows = 100000

	maxCursorTokenLen = 4096
	maxCursorCmdLen   = 32
)

// Cursor is the decoded form of a page token. Command and Scope bind a token to the
// command and filter parameters that produced it, so it cannot be replayed elsewhere.
// PageSize and the mark fields are set only while a switch-queue page is resumed
// inside a snapshot that was already fetched. Other commands leave them empty.
type Cursor struct {
	Command  string `json:"c"`
	Scope    string `json:"s"`
	ID       int64  `json:"i,omitempty"`
	Key      string `json:"k,omitempty"`
	Offset   int    `json:"o,omitempty"`
	PageSize int    `json:"ps,omitempty"`
	MarkUID  uint64 `json:"mu,omitempty"`
	MarkAt   int    `json:"ma,omitempty"`
	MarkIP   string `json:"mi,omitempty"`
	MarkPort int    `json:"mp,omitempty"`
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
// Each parameter is length-prefixed so embedded delimiters cannot collide.
func Scope(params ...string) string {
	h := fnv.New64a()
	_, _ = h.Write([]byte(strconv.Itoa(len(params))))
	_, _ = h.Write([]byte{'#'})

	for _, p := range params {
		_, _ = h.Write([]byte(strconv.Itoa(len(p))))
		_, _ = h.Write([]byte{':'})
		_, _ = h.Write([]byte(p))
		_, _ = h.Write([]byte{';'})
	}

	return fmt.Sprintf("%016x", h.Sum64())
}

// Encode serializes the cursor into an opaque URL-safe token.
func Encode(c Cursor) string {
	data, _ := json.Marshal(c)

	return base64.RawURLEncoding.EncodeToString(data)
}

// CheckToken reports whether token fits in a cursor.
func CheckToken(token string) error {
	if len(token) > maxCursorTokenLen {
		return fmt.Errorf("cursor exceeds %d characters", maxCursorTokenLen)
	}

	return nil
}

// Decode parses token and verifies it belongs to command and scope.
// An empty token decodes to the first page.
func Decode(token, command, scope string) (Cursor, error) {
	first := Cursor{Command: command, Scope: scope}
	if token == "" {
		return first, nil
	}

	if len(token) > maxCursorTokenLen {
		return first, fmt.Errorf("invalid cursor")
	}

	data, err := base64.RawURLEncoding.DecodeString(token)
	if err != nil {
		return first, fmt.Errorf("invalid cursor")
	}

	var c Cursor
	if err := json.Unmarshal(data, &c); err != nil {
		return first, fmt.Errorf("invalid cursor")
	}

	if c.ID < 0 || c.Offset < 0 || c.PageSize < 0 || c.PageSize > MaxLimit || c.MarkAt < 0 || c.MarkPort < 0 ||
		!isValidCursorCommand(c.Command) {
		return first, fmt.Errorf("invalid cursor")
	}

	if c.Command != command {
		return first, fmt.Errorf("cursor belongs to command: %s, not: %s", c.Command, command)
	}

	if c.Scope != scope {
		return first, fmt.Errorf("cursor was created with different filter parameters")
	}
	if c.PageSize == 0 {
		if c.MarkUID != 0 || c.MarkAt != 0 || c.MarkIP != "" || c.MarkPort != 0 {
			return first, fmt.Errorf("invalid cursor: unexpected instance position")
		}
	} else if command != "switch-queue" || c.MarkUID == 0 || c.MarkIP == "" || c.MarkPort <= 0 {
		return first, fmt.Errorf("invalid cursor: incomplete or unexpected queue position")
	}

	return c, nil
}

func isValidCursorCommand(s string) bool {
	if len(s) == 0 || len(s) > maxCursorCmdLen {
		return false
	}

	for i := range len(s) {
		b := s[i]
		if (b < 'a' || b > 'z') && (b < '0' || b > '9') && b != '-' {
			return false
		}
	}

	return true
}

// Trim cuts items fetched with limit+1 down to limit and reports whether more exist.
func Trim[T any](items []T, limit int) ([]T, bool) {
	if len(items) > limit {
		return items[:limit], true
	}

	return items, false
}
