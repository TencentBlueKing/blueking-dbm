//go:build linux || darwin || freebsd || netbsd || openbsd || dragonfly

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
	"errors"
	"io"
	"os"
	"os/signal"
	"strings"
	"time"

	"golang.org/x/sys/unix"
	"golang.org/x/term"
)

const (
	enterScreen = "\x1b[?1049h\x1b[?25l"
	leaveScreen = "\x1b[?25h\x1b[?1049l"
)

type nativeTerminal struct {
	in, out *os.File
	state   *term.State
	cancel  context.CancelFunc
	done    chan struct{}
}

func newTerminal(in io.Reader, out io.Writer) Terminal {
	input, _ := in.(*os.File)
	output, _ := out.(*os.File)
	if input == nil || output == nil || strings.EqualFold(os.Getenv("TERM"), "dumb") {
		return nil
	}
	if !term.IsTerminal(int(input.Fd())) || !term.IsTerminal(int(output.Fd())) {
		return nil
	}
	t := &nativeTerminal{in: input, out: output}
	if _, _, err := t.Size(); err != nil {
		return nil
	}
	return t
}

// Size returns output dimensions in character cells, rejecting unknown sizes.
func (t *nativeTerminal) Size() (int, int, error) {
	w, h, err := term.GetSize(int(t.out.Fd()))
	if err == nil && (w <= 0 || h <= 0) {
		err = errors.New("unknown terminal size")
	}
	return w, h, err
}

// Enter switches to raw input and starts key and resize delivery on the alternate screen.
func (t *nativeTerminal) Enter(ctx context.Context) (<-chan Key, error) {
	if t.state != nil {
		return nil, errors.New("terminal already active")
	}
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	ctx, cancel := context.WithCancel(ctx)
	reader, release, err := interruptible(ctx, t.in)
	if err != nil {
		cancel()
		return nil, err
	}
	state, err := term.MakeRaw(int(t.in.Fd()))
	if err != nil {
		cancel()
		release()
		return nil, err
	}
	t.state = state
	if _, err := t.out.WriteString(enterScreen); err != nil {
		cancel()
		release()
		return nil, errors.Join(err, t.Restore())
	}

	keys := make(chan Key)
	resizes := make(chan os.Signal, 1)
	signal.Notify(resizes, unix.SIGWINCH)
	t.cancel = cancel
	t.done = make(chan struct{})
	go func() {
		defer close(t.done)
		defer close(keys)
		defer release()
		defer signal.Stop(resizes)
		stopped := make(chan struct{})
		go func() {
			defer close(stopped)
			for {
				select {
				case <-ctx.Done():
					return
				case <-resizes:
					sendKey(ctx, keys, Resize)
				}
			}
		}()
		readKeys(ctx, reader, keys)
		cancel()
		<-stopped
	}()
	return keys, nil
}

// Restore stops input delivery and restores the cursor, screen and terminal attributes once.
func (t *nativeTerminal) Restore() error {
	if t.state == nil {
		return nil
	}
	if t.cancel != nil {
		t.cancel()
		<-t.done
		t.cancel = nil
	}
	_, screenErr := t.out.WriteString(leaveScreen)
	rawErr := term.Restore(int(t.in.Fd()), t.state)
	t.state = nil
	return errors.Join(screenErr, rawErr)
}

func readKeys(ctx context.Context, reader *pollReader, keys chan<- Key) {
	var decoder keyDecoder
	var b [1]byte
	for ctx.Err() == nil {
		_, err := reader.Read(b[:])
		if errors.Is(err, os.ErrDeadlineExceeded) {
			decoder.sequence = ""
			reader.deadline = time.Time{}
			continue
		}
		if err != nil {
			if ctx.Err() == nil && !errors.Is(err, io.EOF) {
				sendKey(ctx, keys, InputError)
			}
			return
		}
		key := decoder.feed(b[0])
		if decoder.sequence == "" {
			reader.deadline = time.Time{}
		} else if reader.deadline.IsZero() || b[0] == '\x1b' {
			reader.deadline = time.Now().Add(escapeTimeout)
		}
		if key != unknown {
			sendKey(ctx, keys, key)
			if key == Quit {
				return
			}
		}
	}
}

func sendKey(ctx context.Context, keys chan<- Key, key Key) {
	select {
	case keys <- key:
	case <-ctx.Done():
	}
}
