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
	"encoding/binary"
	"encoding/hex"
	"fmt"
	"hash/fnv"
	"net/netip"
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

	cursorVersion byte = 1

	cmdCodeCustom byte = 0
	cmdCodeMask   byte = 0x0f
	metaScopeHex  byte = 0x10

	flagID       byte = 1 << 0
	flagKey      byte = 1 << 1
	flagOffset   byte = 1 << 2
	flagPageSize byte = 1 << 3
	flagMarkUID  byte = 1 << 4
	flagMarkAt   byte = 1 << 5
	flagMarkIP   byte = 1 << 6
	flagMarkPort byte = 1 << 7

	keyTagRaw byte = 0
	keyTagHex byte = 1

	ipTagRaw byte = 0
	ipTagV4  byte = 1
	ipTagV6  byte = 2

	minHexCompressLen = 16
)

var knownCommands = []string{"status", "switch-queue", "switch-log", "probe-version"}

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

// Encode serializes the cursor into a compact opaque URL-safe token.
func Encode(c Cursor) string {
	buf := make([]byte, 0, 64)
	buf = append(buf, cursorVersion)

	cmdCode := encodeCommandCode(c.Command)
	scopeBytes, isHexScope := decodeLowerHex(c.Scope, 16)
	meta := cmdCode
	if isHexScope {
		meta |= metaScopeHex
	}
	buf = append(buf, meta)

	if cmdCode == cmdCodeCustom {
		buf = appendBytes(buf, []byte(c.Command))
	}
	if isHexScope {
		buf = append(buf, scopeBytes...)
	} else {
		buf = appendBytes(buf, []byte(c.Scope))
	}

	var flags byte
	if c.ID != 0 {
		flags |= flagID
	}
	if c.Key != "" {
		flags |= flagKey
	}
	if c.Offset != 0 {
		flags |= flagOffset
	}
	if c.PageSize != 0 {
		flags |= flagPageSize
	}
	if c.MarkUID != 0 {
		flags |= flagMarkUID
	}
	if c.MarkAt != 0 {
		flags |= flagMarkAt
	}
	if c.MarkIP != "" {
		flags |= flagMarkIP
	}
	if c.MarkPort != 0 {
		flags |= flagMarkPort
	}
	buf = append(buf, flags)

	if flags&flagID != 0 {
		buf = binary.AppendVarint(buf, c.ID)
	}
	if flags&flagKey != 0 {
		buf = appendCompactString(buf, c.Key)
	}
	if flags&flagOffset != 0 {
		buf = binary.AppendVarint(buf, int64(c.Offset))
	}
	if flags&flagPageSize != 0 {
		buf = binary.AppendVarint(buf, int64(c.PageSize))
	}
	if flags&flagMarkUID != 0 {
		buf = binary.AppendUvarint(buf, c.MarkUID)
	}
	if flags&flagMarkAt != 0 {
		buf = binary.AppendVarint(buf, int64(c.MarkAt))
	}
	if flags&flagMarkIP != 0 {
		buf = appendIP(buf, c.MarkIP)
	}
	if flags&flagMarkPort != 0 {
		buf = binary.AppendVarint(buf, int64(c.MarkPort))
	}

	return base64.RawURLEncoding.EncodeToString(buf)
}

// CheckToken reports whether token fits in a cursor.
func CheckToken(token string) error {
	if len(token) > maxCursorTokenLen {
		return fmt.Errorf("cursor exceeds %d characters", maxCursorTokenLen)
	}

	return nil
}

// DecodeToken parses token into a Cursor without checking command or scope ownership.
func DecodeToken(token string) (Cursor, error) {
	var c Cursor
	if len(token) > maxCursorTokenLen {
		return c, fmt.Errorf("invalid cursor")
	}

	data, err := base64.RawURLEncoding.DecodeString(token)
	if err != nil {
		return c, fmt.Errorf("invalid cursor")
	}

	r := byteReader{data: data}
	ver, ok := r.readByte()
	if !ok || ver != cursorVersion {
		return c, fmt.Errorf("invalid cursor")
	}

	meta, ok := r.readByte()
	if !ok || meta&^(cmdCodeMask|metaScopeHex) != 0 {
		return c, fmt.Errorf("invalid cursor")
	}

	cmdCode := meta & cmdCodeMask
	if cmdCode == cmdCodeCustom {
		b, ok := r.readBytes()
		if !ok {
			return c, fmt.Errorf("invalid cursor")
		}
		c.Command = string(b)
	} else {
		cmd, ok := decodeCommandCode(cmdCode)
		if !ok {
			return c, fmt.Errorf("invalid cursor")
		}
		c.Command = cmd
	}

	if meta&metaScopeHex != 0 {
		b, ok := r.readExact(8)
		if !ok {
			return c, fmt.Errorf("invalid cursor")
		}
		c.Scope = hex.EncodeToString(b)
	} else {
		b, ok := r.readBytes()
		if !ok {
			return c, fmt.Errorf("invalid cursor")
		}
		c.Scope = string(b)
	}

	flags, ok := r.readByte()
	if !ok {
		return c, fmt.Errorf("invalid cursor")
	}

	if flags&flagID != 0 {
		v, ok := r.readVarint()
		if !ok {
			return c, fmt.Errorf("invalid cursor")
		}
		c.ID = v
	}
	if flags&flagKey != 0 {
		s, ok := r.readCompactString()
		if !ok {
			return c, fmt.Errorf("invalid cursor")
		}
		c.Key = s
	}
	if flags&flagOffset != 0 {
		v, ok := r.readVarint()
		if !ok {
			return c, fmt.Errorf("invalid cursor")
		}
		c.Offset = int(v)
	}
	if flags&flagPageSize != 0 {
		v, ok := r.readVarint()
		if !ok {
			return c, fmt.Errorf("invalid cursor")
		}
		c.PageSize = int(v)
	}
	if flags&flagMarkUID != 0 {
		v, ok := r.readUvarint()
		if !ok {
			return c, fmt.Errorf("invalid cursor")
		}
		c.MarkUID = v
	}
	if flags&flagMarkAt != 0 {
		v, ok := r.readVarint()
		if !ok {
			return c, fmt.Errorf("invalid cursor")
		}
		c.MarkAt = int(v)
	}
	if flags&flagMarkIP != 0 {
		s, ok := r.readIP()
		if !ok {
			return c, fmt.Errorf("invalid cursor")
		}
		c.MarkIP = s
	}
	if flags&flagMarkPort != 0 {
		v, ok := r.readVarint()
		if !ok {
			return c, fmt.Errorf("invalid cursor")
		}
		c.MarkPort = int(v)
	}

	if r.pos != len(r.data) {
		return c, fmt.Errorf("invalid cursor")
	}

	return c, nil
}

// Decode parses token and verifies it belongs to command and scope.
// An empty token decodes to the first page.
func Decode(token, command, scope string) (Cursor, error) {
	first := Cursor{Command: command, Scope: scope}
	if token == "" {
		return first, nil
	}

	c, err := DecodeToken(token)
	if err != nil {
		return first, err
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

func encodeCommandCode(cmd string) byte {
	for i, name := range knownCommands {
		if cmd == name {
			return byte(i + 1)
		}
	}

	return cmdCodeCustom
}

func decodeCommandCode(code byte) (string, bool) {
	idx := int(code) - 1
	if idx < 0 || idx >= len(knownCommands) {
		return "", false
	}

	return knownCommands[idx], true
}

// decodeLowerHex decodes s when it is lowercase hex of exactLen (or any even length >= minHexCompressLen when 0).
func decodeLowerHex(s string, exactLen int) ([]byte, bool) {
	if exactLen > 0 {
		if len(s) != exactLen {
			return nil, false
		}
	} else if len(s) < minHexCompressLen || len(s)%2 != 0 {
		return nil, false
	}

	for i := range len(s) {
		b := s[i]
		if (b < '0' || b > '9') && (b < 'a' || b > 'f') {
			return nil, false
		}
	}

	raw, err := hex.DecodeString(s)
	if err != nil {
		return nil, false
	}

	return raw, true
}

func appendBytes(dst, b []byte) []byte {
	dst = binary.AppendUvarint(dst, uint64(len(b)))

	return append(dst, b...)
}

func appendCompactString(dst []byte, s string) []byte {
	if raw, ok := decodeLowerHex(s, 0); ok {
		dst = append(dst, keyTagHex)

		return appendBytes(dst, raw)
	}
	dst = append(dst, keyTagRaw)

	return appendBytes(dst, []byte(s))
}

func appendIP(dst []byte, ip string) []byte {
	addr, err := netip.ParseAddr(ip)
	if err == nil && addr.Zone() == "" && addr.String() == ip {
		if addr.Is4() {
			b := addr.As4()
			dst = append(dst, ipTagV4)

			return append(dst, b[:]...)
		}
		if addr.Is6() {
			b := addr.As16()
			dst = append(dst, ipTagV6)

			return append(dst, b[:]...)
		}
	}
	dst = append(dst, ipTagRaw)

	return appendBytes(dst, []byte(ip))
}

type byteReader struct {
	data []byte
	pos  int
}

func (r *byteReader) readByte() (byte, bool) {
	if r.pos >= len(r.data) {
		return 0, false
	}
	b := r.data[r.pos]
	r.pos++

	return b, true
}

func (r *byteReader) readExact(n int) ([]byte, bool) {
	if n < 0 || n > len(r.data)-r.pos {
		return nil, false
	}
	b := r.data[r.pos : r.pos+n]
	r.pos += n

	return b, true
}

func (r *byteReader) readUvarint() (uint64, bool) {
	v, n := binary.Uvarint(r.data[r.pos:])
	if n <= 0 {
		return 0, false
	}
	r.pos += n

	return v, true
}

func (r *byteReader) readVarint() (int64, bool) {
	v, n := binary.Varint(r.data[r.pos:])
	if n <= 0 {
		return 0, false
	}
	r.pos += n

	return v, true
}

func (r *byteReader) readBytes() ([]byte, bool) {
	n, ok := r.readUvarint()
	if !ok || n > uint64(len(r.data)-r.pos) {
		return nil, false
	}

	return r.readExact(int(n))
}

func (r *byteReader) readCompactString() (string, bool) {
	tag, ok := r.readByte()
	if !ok {
		return "", false
	}
	b, ok := r.readBytes()
	if !ok {
		return "", false
	}
	switch tag {
	case keyTagRaw:
		return string(b), true
	case keyTagHex:
		return hex.EncodeToString(b), true
	default:
		return "", false
	}
}

func (r *byteReader) readIP() (string, bool) {
	tag, ok := r.readByte()
	if !ok {
		return "", false
	}
	switch tag {
	case ipTagRaw:
		b, ok := r.readBytes()
		if !ok {
			return "", false
		}

		return string(b), true
	case ipTagV4:
		b, ok := r.readExact(4)
		if !ok {
			return "", false
		}

		return netip.AddrFrom4([4]byte(b)).String(), true
	case ipTagV6:
		b, ok := r.readExact(16)
		if !ok {
			return "", false
		}

		return netip.AddrFrom16([16]byte(b)).String(), true
	default:
		return "", false
	}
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
