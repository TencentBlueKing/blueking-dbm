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

package handler

import (
	"slices"
	"strings"
	"unsafe"

	"dbm-services/common/dbha-v2/internal/cli/page"
	"dbm-services/common/dbha-v2/internal/cli/pager"
)

const (
	maxHistory  = 1000
	maxPages    = 10
	cacheBudget = 8 << 20
)

// dataPage owns its cells. Neither the fetch result nor terminal-sized lines belong in the LRU.
type dataPage struct {
	PageMeta
	header []string
	rows   [][]string
	anchor pager.Position
	bytes  int
}

func logicalPage[T any](table Table[T], result page.Result[T]) *dataPage {
	p := &dataPage{
		PageMeta: PageMeta{Paged: true, HasMore: result.HasMore, NextCursor: strings.Clone(result.NextCursor)},
		rows:     make([][]string, len(result.Items)),
	}
	p.bytes = int(unsafe.Sizeof(*p)) + len(p.NextCursor) + len(p.rows)*int(unsafe.Sizeof([]string{}))
	copyCells := func(row []string) []string {
		cells := make([]string, len(row))
		for i, s := range row {
			cells[i] = sanitizeText(s)
			// sanitizeText preallocates the original size, even for mostly stripped controls.
			if len(cells[i]) < len(s) {
				cells[i] = strings.Clone(cells[i])
			}
			p.bytes += int(unsafe.Sizeof(s)) + len(cells[i])
		}
		return cells
	}
	p.header = copyCells(table.Header)
	for i, item := range result.Items {
		p.rows[i] = copyCells(table.Row(item))
	}
	return p
}

func (p *dataPage) table() Table[[]string] {
	return Table[[]string]{Header: p.header, Row: func(row []string) []string { return row }}
}

func (p *dataPage) layout(number, width, height int) pager.View {
	var buf strings.Builder
	// strings.Builder cannot fail writes; use the same alignment as non-interactive output.
	_ = WriteTable(&buf, p.table(), p.rows, true)
	return pager.Layout(buf.String(), number, p.HasMore, width, height, p.anchor)
}

type target struct {
	number int
	cursor string
}

type history struct {
	initial string
	starts  map[int]string
	cache   map[int]*dataPage
	recent  []int // oldest first
	bytes   int
}

func newHistory(initial string) *history {
	return &history{initial: initial, starts: make(map[int]string), cache: make(map[int]*dataPage)}
}

func (h *history) valid(t target, p *dataPage) bool {
	if !p.HasMore {
		return true
	}
	if p.NextCursor == "" || p.NextCursor == t.cursor || p.NextCursor == h.initial {
		return false
	}
	for n, start := range h.starts {
		if n < t.number && start == p.NextCursor {
			return false
		}
	}
	return true
}

func (h *history) evict(n int) {
	if p := h.cache[n]; p != nil {
		h.bytes -= p.bytes
		delete(h.cache, n)
		i := slices.Index(h.recent, n)
		h.recent = slices.Delete(h.recent, i, i+1)
	}
}

// remember commits a successfully displayed page. A changed successor invalidates the entire suffix.
func (h *history) remember(t target, p *dataPage) {
	n := t.number
	next, known := h.starts[n+1]
	_, exists := h.starts[n]
	if !exists || (known && (!p.HasMore || next != p.NextCursor)) {
		for i := range h.starts {
			if i > n || i <= n-maxHistory {
				h.evict(i)
				delete(h.starts, i)
			}
		}
	}
	h.starts[n] = t.cursor
	h.evict(n)
	if p.bytes > cacheBudget {
		return
	}
	for len(h.recent) >= maxPages || h.bytes+p.bytes > cacheBudget {
		h.evict(h.recent[0])
	}
	h.bytes += p.bytes
	h.cache[n] = p
	h.recent = append(h.recent, n)
}
