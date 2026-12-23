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

package pager

import (
	"strings"
	"testing"
)

func TestFoldedRowResize(t *testing.T) {
	text := strings.Repeat("蓝", 120)
	table := "列\n" + text + "\n"
	v := Layout(table, 1, false, 100, 4, Position{})
	if !v.Valid() || v.Bottom() || len(v.lines) != 3 || len(v.lines[0].text) != 50*len("蓝") {
		t.Fatal("expected a single record spanning three screens")
	}
	v = v.Scroll(false)
	if v.Bottom() || v.Anchor().offset != 50*len("蓝") {
		t.Fatal("premature end of record")
	}
	v = Layout(table, 1, false, 80, 6, v.Anchor())
	if !v.Bottom() || v.Anchor().offset != 40*len("蓝") || v.Scroll(true).Anchor().offset != 0 {
		t.Fatal("resize lost the previous visible position")
	}
	if got := v.Render(false, ""); strings.Count(got, "蓝") != 80 || !strings.Contains(got, "rows 1-1/1") {
		t.Fatalf("unexpected visible fragments: %q", got)
	}
}

func TestFoldedHeaderAndCombiningMarks(t *testing.T) {
	table := strings.Repeat("字", 51) + "\n" + strings.Repeat("e\u0301", 100) + "\n"
	if Layout(table, 1, false, 100, 4, Position{}).Valid() {
		t.Fatal("folded header did not reserve its second line")
	}
	v := Layout(table, 1, false, 100, 5, Position{})
	if !v.Valid() || !v.Bottom() || len(v.lines) != 1 || len(v.header) != 2 {
		t.Fatal("combining marks should not advance the cursor")
	}
	empty := Layout("header\n", 1, true, 100, 4, Position{})
	if !empty.Bottom() || !strings.Contains(empty.Render(false, ""), "rows 0-0/0") {
		t.Fatal("empty data page contains a phantom record")
	}
}
