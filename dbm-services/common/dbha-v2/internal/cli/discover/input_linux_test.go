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

package discover

import (
	"context"
	"errors"
	"io"
	"os"
	"testing"
	"time"
)

func TestConfirmationReleasesInput(t *testing.T) {
	reader, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer reader.Close()
	defer writer.Close()
	env := Env{Stdin: reader}
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Millisecond)
	defer cancel()
	if _, err := promptAndConfirm(ctx, env, "", "", nil); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("expected cancellation while waiting, got %v", err)
	}
	if _, err := writer.WriteString(" YeS \nq"); err != nil {
		t.Fatal(err)
	}
	writer.Close()
	if yes, err := promptAndConfirm(t.Context(), env, "", "", nil); err != nil || !yes {
		t.Fatalf("confirmation after cancellation: %t, %v", yes, err)
	}
	if rest, err := io.ReadAll(reader); err != nil || string(rest) != "q" {
		t.Fatalf("remaining pager input: %q, %v", rest, err)
	}
}
