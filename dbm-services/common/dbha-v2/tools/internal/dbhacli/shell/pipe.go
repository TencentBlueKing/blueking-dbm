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

// Package shell runs dbha-cli commands in a loop, interactively through
// reeflective/console or line by line from a non-terminal stdin.
package shell

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"strings"

	"github.com/kballard/go-shellquote"
	"github.com/spf13/cobra"
)

const maxLineBytes = 1024 * 1024

// Factory returns a fresh command tree. A new tree is built for every line because
// cobra keeps flag values on the command objects.
type Factory func() *cobra.Command

// ErrLinesFailed reports that at least one piped line failed.
var ErrLinesFailed = errors.New("one or more lines failed")

// SplitLine splits one input line with POSIX shell quoting. Blank lines and lines
// starting with # yield no arguments.
func SplitLine(line string) ([]string, error) {
	trimmed := strings.TrimSpace(line)
	if trimmed == "" || strings.HasPrefix(trimmed, "#") {
		return nil, nil
	}

	return shellquote.Split(trimmed)
}

// RunPipe executes every line of r with a fresh command tree, printing errors to errOut
// and continuing. It returns ErrLinesFailed when any line failed.
func RunPipe(ctx context.Context, r io.Reader, out, errOut io.Writer, factory Factory) error {
	scanner := bufio.NewScanner(r)
	scanner.Buffer(make([]byte, 0, 64*1024), maxLineBytes)

	failed := false
	lineNo := 0

	for scanner.Scan() {
		lineNo++

		if err := ctx.Err(); err != nil {
			return err
		}

		args, err := SplitLine(scanner.Text())
		if err != nil {
			fmt.Fprintf(errOut, "line: %d, errmsg: %s\n", lineNo, err)
			failed = true
			continue
		}

		if len(args) == 0 {
			continue
		}

		root := factory()
		root.SetArgs(args)
		root.SetOut(out)
		root.SetErr(errOut)

		if err := root.ExecuteContext(ctx); err != nil {
			fmt.Fprintf(errOut, "line: %d, errmsg: %s\n", lineNo, err)
			failed = true
		}
	}

	if err := scanner.Err(); err != nil {
		return fmt.Errorf("read input failed, errmsg: %s", err)
	}

	if failed {
		return ErrLinesFailed
	}

	return nil
}
