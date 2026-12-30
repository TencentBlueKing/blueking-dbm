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

import "time"

// Key identifies a supported navigation command or terminal event.
type Key int

const (
	unknown Key = iota
	Enter
	Next
	Prev
	Home
	PageUp
	PageDown
	Retry
	Quit
	Resize
	InputError
)

const escapeTimeout = 150 * time.Millisecond

type keyDecoder struct {
	sequence string
}

func (d *keyDecoder) feed(b byte) Key {
	switch b {
	case 3, 4:
		d.sequence = ""
		return Quit
	case '\x1b':
		d.sequence = "\x1b"
		return unknown
	}
	if d.sequence != "" {
		return d.escape(b)
	}
	return decodeSimpleKey(b)
}

func decodeSimpleKey(b byte) Key {
	switch b {
	case '\r', '\n':
		return Enter
	case 'q':
		return Quit
	case 'r':
		return Retry
	}
	return unknown
}

func (d *keyDecoder) escape(b byte) Key {
	if d.sequence == "\x1b" && (b == '[' || b == 'O') {
		d.sequence += string(b)
		return unknown
	}
	if d.sequence == "\x1b" {
		d.sequence = ""
		return decodeSimpleKey(b)
	}
	if len(d.sequence) > 1 && b >= 0x20 && b < 0x40 {
		// Keep consuming unknown parameters until the final byte, with bounded storage.
		if len(d.sequence) < 16 {
			d.sequence += string(b)
		}
		return unknown
	}

	sequence := d.sequence + string(b)
	d.sequence = ""
	switch sequence {
	case "\x1b[B", "\x1b[C", "\x1bOB", "\x1bOC":
		return Next
	case "\x1b[A", "\x1b[D", "\x1bOA", "\x1bOD":
		return Prev
	case "\x1b[H", "\x1bOH", "\x1b[1~", "\x1b[7~":
		return Home
	case "\x1b[5~":
		return PageUp
	case "\x1b[6~":
		return PageDown
	}
	return unknown
}
