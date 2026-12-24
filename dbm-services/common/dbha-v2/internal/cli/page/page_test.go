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

package page

import (
	"strings"
	"testing"
)

func TestValidateLimit(t *testing.T) {
	t.Parallel()

	for _, tc := range []struct {
		limit int
		ok    bool
	}{
		{0, false}, {-1, false}, {1, true}, {DefaultLimit, true}, {MaxLimit, true}, {MaxLimit + 1, false},
	} {
		err := ValidateLimit(tc.limit)
		if (err == nil) != tc.ok {
			t.Errorf("ValidateLimit(%d) err: %v, want ok: %v", tc.limit, err, tc.ok)
		}
	}
}

func TestCursorRoundTrip(t *testing.T) {
	t.Parallel()

	scope := Scope("127.0.0.1", "3306")
	in := Cursor{Command: "switch-log", Scope: scope, ID: 42, Key: "m1", Offset: 7}

	out, err := Decode(Encode(in), "switch-log", scope)
	if err != nil {
		t.Fatalf("Decode failed: %v", err)
	}

	if out != in {
		t.Fatalf("Decode = %+v, want %+v", out, in)
	}

	resume := Cursor{Command: "switch-queue", Scope: scope, PageSize: 10, MarkUID: 7, MarkAt: 1,
		MarkIP: "127.0.0.1", MarkPort: 3306}
	got, err := Decode(Encode(resume), "switch-queue", scope)
	if err != nil || got != resume || len(Encode(resume)) > maxCursorTokenLen {
		t.Fatalf("resume cursor = %+v, err: %v", got, err)
	}
}

func TestRejectIncompleteQueueCursor(t *testing.T) {
	for _, c := range []Cursor{
		{Command: "switch-queue", MarkUID: 1},
		{Command: "switch-queue", PageSize: 1, MarkUID: 2, MarkIP: "127.0.0.1"},
		{Command: "switch-queue", PageSize: 1, MarkPort: 3306, MarkIP: "127.0.0.1"},
		{Command: "status", PageSize: 1, MarkUID: 1, MarkIP: "127.0.0.1", MarkPort: 3306},
	} {
		if _, err := Decode(Encode(c), c.Command, c.Scope); err == nil {
			t.Fatalf("accepted invalid cursor: %+v", c)
		}
	}
}

func TestDecodeEmptyIsFirstPage(t *testing.T) {
	t.Parallel()

	c, err := Decode("", "switch-log", "s")
	if err != nil || c.ID != 0 || c.Key != "" || c.Offset != 0 {
		t.Fatalf("Decode(\"\") = %+v, %v, want first page", c, err)
	}
}

func TestDecodeRejectsInvalidCursor(t *testing.T) {
	t.Parallel()

	scope := Scope("a")
	valid := Encode(Cursor{Command: "switch-log", Scope: scope, ID: 1})

	for _, tc := range []struct {
		name, token, command, scope, want string
	}{
		{"not base64", "!!!", "switch-log", scope, "invalid cursor"},
		{"not json", Encode(Cursor{})[:2] + "zz", "switch-log", scope, "invalid cursor"},
		{"too long", strings.Repeat("a", maxCursorTokenLen+1), "switch-log", scope, "invalid cursor"},
		{"negative id", Encode(Cursor{Command: "switch-log", Scope: scope, ID: -1}), "switch-log", scope,
			"invalid cursor"},
		{"negative offset", Encode(Cursor{Command: "switch-log", Scope: scope, Offset: -1}), "switch-log", scope,
			"invalid cursor"},
		{"negative page", Encode(Cursor{Command: "switch-log", Scope: scope, PageSize: -1}), "switch-log", scope,
			"invalid cursor"},
		{"page too large", Encode(Cursor{Command: "switch-log", Scope: scope, PageSize: MaxLimit + 1}),
			"switch-log", scope, "invalid cursor"},
		{"empty command", Encode(Cursor{Scope: scope}), "switch-log", scope, "invalid cursor"},
		{"control command", Encode(Cursor{Command: "bad\x1b[2J", Scope: scope}), "switch-log", scope, "invalid cursor"},
		{"other command", valid, "probe-version", scope, "belongs to command"},
		{"other scope", valid, "switch-log", Scope("b"), "different filter parameters"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()

			_, err := Decode(tc.token, tc.command, tc.scope)
			if err == nil || !strings.Contains(err.Error(), tc.want) || strings.Contains(err.Error(), "\x1b") {
				t.Fatalf("Decode err: %v, want contains %q without escape chars", err, tc.want)
			}
		})
	}
}

func TestScopeDistinguishesParams(t *testing.T) {
	t.Parallel()

	if Scope("ab", "c") == Scope("a", "bc") {
		t.Fatal("Scope must separate parameters")
	}

	if Scope("a\x00b", "c") == Scope("a", "b\x00c") {
		t.Fatal("Scope must not collide on embedded NUL bytes")
	}

	if Scope("a", "b") != Scope("a", "b") {
		t.Fatal("Scope must be stable")
	}
}

func TestTrim(t *testing.T) {
	t.Parallel()

	items, more := Trim([]int{1, 2, 3}, 2)
	if len(items) != 2 || !more {
		t.Fatalf("Trim limit+1 = %v, %v", items, more)
	}

	items, more = Trim([]int{1, 2}, 2)
	if len(items) != 2 || more {
		t.Fatalf("Trim exact = %v, %v", items, more)
	}
}
