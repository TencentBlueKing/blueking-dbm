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
	"fmt"
	"strings"
	"unicode"
)

// Position identifies a byte boundary in an aligned record, independent of terminal size.
type Position struct {
	row, offset int
}

type line struct {
	Position
	text string
}

// View holds only the current width's layout. Scrolling copies the viewport, not the lines.
type View struct {
	header        []string
	lines         []line
	top, capacity int
	width, height int
	number, total int
	more          bool
}

const (
	help    = "Enter scroll/next | arrows page | PgUp/PgDn scroll | Home first | r retry | q quit"
	endHelp = "End: PageUp to review | q quit"
)

func columns(r rune) int {
	switch {
	case r < 0x7f:
		return 1
	case unicode.Is(unicode.Mn, r), unicode.Is(unicode.Me, r), unicode.Is(unicode.Cf, r), unicode.IsControl(r):
		return 0
	case r >= 0x1100 && r <= 0x115f, r == 0x2329, r == 0x232a,
		r >= 0x2e80 && r <= 0xa4cf, r >= 0xac00 && r <= 0xd7a3,
		r >= 0xf900 && r <= 0xfaff, r >= 0xfe10 && r <= 0xfe6f,
		r >= 0xff01 && r <= 0xff60, r >= 0xffe0 && r <= 0xffe6,
		r >= 0x1f300 && r <= 0x1faff, r >= 0x20000 && r <= 0x3fffd:
		return 2
	default:
		return 1
	}
}

func wrap(text string, width int, emit func(int, string)) {
	start, used := 0, 0
	for i, r := range text {
		size := columns(r)
		if used+size > width {
			emit(start, text[start:i])
			start, used = i, 0
		}
		used += size
	}
	emit(start, text[start:])
}

func (v View) summary(first, last int) string {
	return fmt.Sprintf("Page %d | rows %d-%d/%d | more: %t", v.number, first, last, v.total, v.more)
}

// Layout reserves a stable footer so a status change never changes the resume cursor.
func Layout(table string, number int, more bool, width, height int, anchor Position) View {
	v := View{number: number, more: more, width: width, height: height}
	if width < 2 || height < 1 {
		return v
	}
	header, body, _ := strings.Cut(table, "\n")
	wrap(header, width, func(_ int, s string) { v.header = append(v.header, s) })
	v.total = strings.Count(body, "\n")
	footer := len(v.summary(v.total, v.total))
	v.capacity = height - len(v.header) - (footer+width-1)/width - (len(help)+width-1)/width
	if !v.Valid() {
		return v
	}
	row := 0
	for record := range strings.Lines(body) {
		row++
		wrap(strings.TrimSuffix(record, "\n"), width, func(offset int, text string) {
			if row < anchor.row || (row == anchor.row && offset <= anchor.offset) {
				v.top = len(v.lines)
			}
			v.lines = append(v.lines, line{Position{row, offset}, text})
		})
	}
	return v
}

// Valid indicates that the screen has room for at least one physical data line.
func (v View) Valid() bool { return v.capacity > 0 }

// Bottom requires the last fragment of the final record to be visible.
func (v View) Bottom() bool { return v.top+v.capacity >= len(v.lines) }

// Anchor returns the logical location at the top of the screen.
func (v View) Anchor() Position {
	if len(v.lines) == 0 {
		return Position{}
	}
	return v.lines[v.top].Position
}

// Scroll moves a screen within the current data page.
func (v View) Scroll(up bool) View {
	if up {
		v.top = max(0, v.top-v.capacity)
	} else if !v.Bottom() {
		v.top += v.capacity
	}
	return v
}

// Render returns plain visible content on exit, and a complete raw-terminal frame while browsing.
func (v View) Render(interactive bool, message string) string {
	lines := append([]string(nil), v.header...)
	for _, l := range v.lines[v.top:min(len(v.lines), v.top+v.capacity)] {
		lines = append(lines, l.text)
	}
	if !interactive {
		return strings.Join(lines, "\n") + "\n" + v.visibleRange() + "\n"
	}
	return "\x1b[H\x1b[2J" + strings.Join(lines, "\r\n") + v.Footer(message)
}

func (v View) visibleRange() string {
	last := 0
	if len(v.lines) != 0 {
		last = v.lines[min(len(v.lines), v.top+v.capacity)-1].row
	}
	return v.summary(v.Anchor().row, last)
}

// Footer replaces the reserved area without clearing the table during a request.
func (v View) Footer(message string) string {
	if message == "" {
		message = help
		if !v.more && v.Bottom() {
			message = endHelp
		}
	}
	var footer []string
	add := func(_ int, s string) { footer = append(footer, s) }
	wrap(v.visibleRange(), v.width, add)
	wrap(message, v.width, add)
	return fmt.Sprintf("\x1b[%d;1H\x1b[J\x1b[%d;1H", len(v.header)+v.capacity+1, v.height-len(footer)+1) +
		strings.Join(footer, "\r\n")
}
