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
	"slices"
	"testing"
)

func TestDecodeKeys(t *testing.T) {
	for _, tc := range []struct {
		input string
		want  []Key
	}{
		{"\n\rrq\x03\x04", []Key{Enter, Enter, Retry, Quit, Quit, Quit}},
		{"\x1b[A\x1b[B\x1b[C\x1b[D", []Key{Prev, Next, Next, Prev}},
		{"\x1bOA\x1bOB\x1bOC\x1bOD", []Key{Prev, Next, Next, Prev}},
		{"\x1b[H\x1bOH\x1b[1~\x1b[7~", []Key{Home, Home, Home, Home}},
		{"\x1b[5~\x1b[6~", []Key{PageUp, PageDown}},
		{"x\x1b[99~\x1b[1;2A\x1b[F\x1bOQ", nil},
		{"\x1bq", []Key{Quit}},
		{"\x1b[5\x03\x1b\x04", []Key{Quit, Quit}},
	} {
		var decoder keyDecoder
		var got []Key
		for _, b := range []byte(tc.input) {
			if k := decoder.feed(b); k != unknown {
				got = append(got, k)
			}
		}
		if !slices.Equal(got, tc.want) {
			t.Errorf("input %q: got %v, want %v", tc.input, got, tc.want)
		}
	}
}
