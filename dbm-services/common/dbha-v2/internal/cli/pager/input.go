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
	"context"
	"io"
	"os"
	"strings"
)

// ReadLine reads through the first newline without consuming any subsequent pager input.
// Files use interruptible waits on supported platforms. Other readers must be synchronous
// in-memory sources or io.Pipe readers, which are closed on cancellation.
func ReadLine(ctx context.Context, in io.Reader) (string, error) {
	if in == nil {
		return "", io.EOF
	}
	switch r := in.(type) {
	case *os.File:
		reader, release, err := interruptible(ctx, r)
		if err != nil {
			return "", err
		}
		defer release()
		in = reader
	case *io.PipeReader:
		stop := context.AfterFunc(ctx, func() { _ = r.CloseWithError(ctx.Err()) })
		defer stop()
	}

	var line strings.Builder
	var b [1]byte
	for {
		if err := ctx.Err(); err != nil {
			return "", err
		}
		n, err := in.Read(b[:])
		if n > 0 {
			line.WriteByte(b[0])
		}
		if err != nil || n > 0 && b[0] == '\n' {
			return line.String(), err
		}
	}
}
