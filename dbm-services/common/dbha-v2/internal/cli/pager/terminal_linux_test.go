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

package pager_test

import (
	"context"
	"fmt"
	"io"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/cli/handler"
	"dbm-services/common/dbha-v2/internal/cli/page"
	"dbm-services/common/dbha-v2/internal/cli/pager"

	"golang.org/x/sys/unix"
)

func openPTY(t *testing.T, width, height uint16) (*os.File, *os.File) {
	t.Helper()
	t.Setenv("TERM", "xterm")
	master, err := os.OpenFile("/dev/ptmx", os.O_RDWR|unix.O_NOCTTY, 0)
	if err != nil {
		t.Skipf("PTY unavailable: %s", err)
	}
	t.Cleanup(func() { master.Close() })
	fd := int(master.Fd())
	if err := unix.IoctlSetPointerInt(fd, unix.TIOCSPTLCK, 0); err != nil {
		t.Fatal(err)
	}
	index, err := unix.IoctlGetUint32(fd, unix.TIOCGPTN)
	if err != nil {
		t.Fatal(err)
	}
	slave, err := os.OpenFile(fmt.Sprintf("/dev/pts/%d", index), os.O_RDWR|unix.O_NOCTTY, 0)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { slave.Close() })
	size := &unix.Winsize{Col: width, Row: height}
	if err := unix.IoctlSetWinsize(fd, unix.TIOCSWINSZ, size); err != nil {
		t.Fatal(err)
	}
	return master, slave
}

func readThrough(t *testing.T, master *os.File, marker string) string {
	t.Helper()
	fds := []unix.PollFd{{Fd: int32(master.Fd()), Events: unix.POLLIN}}
	var s strings.Builder
	var buf [4096]byte
	for !strings.Contains(s.String(), marker) {
		n, err := unix.Poll(fds, 3000)
		if err == unix.EINTR {
			continue
		}
		if err != nil || n == 0 {
			t.Fatalf("missing %q in %q", marker, s.String())
		}
		n, err = master.Read(buf[:])
		if err != nil {
			t.Fatal(err)
		}
		s.Write(buf[:n])
	}
	return s.String()
}

func attributes(t *testing.T, slave *os.File) unix.Termios {
	t.Helper()
	state, err := unix.IoctlGetTermios(int(slave.Fd()), unix.TCGETS)
	if err != nil {
		t.Fatal(err)
	}
	return *state
}

func TestTerminalDetection(t *testing.T) {
	_, slave := openPTY(t, 80, 24)
	if pager.New(slave, slave) == nil || pager.New(slave, io.Discard) != nil ||
		pager.New(strings.NewReader(""), slave) != nil || pager.New(strings.NewReader(""), io.Discard) != nil {
		t.Fatal("expected native TTY input and output only")
	}
	t.Setenv("TERM", "dumb")
	if pager.New(slave, slave) != nil {
		t.Fatal("dumb terminal accepted")
	}
	_, empty := openPTY(t, 0, 0)
	if pager.New(empty, empty) != nil {
		t.Fatal("unknown dimensions accepted")
	}
}

func TestTerminalHandoffAndRestore(t *testing.T) {
	master, slave := openPTY(t, 80, 24)
	before := attributes(t, slave)
	ctx, cancel := context.WithTimeout(t.Context(), 4*time.Second)
	defer cancel()
	master.WriteString("yes\n\x1b[")
	if line, err := pager.ReadLine(ctx, slave); err != nil || line != "yes\n" {
		t.Fatalf("confirmation: %q, %v", line, err)
	}
	term := pager.New(slave, slave)
	keys, err := term.Enter(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer term.Restore()
	if attributes(t, slave).Lflag&(unix.ICANON|unix.ECHO) != 0 {
		t.Fatal("canonical mode or echo still enabled")
	}
	readThrough(t, master, "\x1b[?1049h\x1b[?25l")
	master.WriteString("6~")
	if key := <-keys; key != pager.PageDown {
		t.Fatalf("fragmented key: %d", key)
	}
	master.WriteString("\x1b[")
	time.Sleep(300 * time.Millisecond)
	master.WriteString("r")
	if key := <-keys; key != pager.Retry {
		t.Fatalf("escape timeout: %d", key)
	}
	if err := unix.Kill(os.Getpid(), unix.SIGWINCH); err != nil {
		t.Fatal(err)
	}
	if key := <-keys; key != pager.Resize {
		t.Fatalf("resize: %d", key)
	}
	for range 2 {
		if err := term.Restore(); err != nil {
			t.Fatal(err)
		}
	}
	if _, open := <-keys; open || ctx.Err() != nil || attributes(t, slave) != before {
		t.Fatal("reader not stopped or terminal not restored")
	}
	slave.WriteString("done\n")
	if got := readThrough(t, master, "done\r\n"); got != "\x1b[?25h\x1b[?1049ldone\r\n" {
		t.Fatalf("unexpected restoration: %q", got)
	}
}

func TestTerminalEnterRollback(t *testing.T) {
	_, slave := openPTY(t, 80, 24)
	before := attributes(t, slave)
	out, err := os.Open(slave.Name())
	if err != nil {
		t.Fatal(err)
	}
	defer out.Close()
	term := pager.New(slave, out)
	if _, err := term.Enter(t.Context()); err == nil || attributes(t, slave) != before {
		t.Fatal("read-only output did not roll back raw mode")
	}
}

func TestPTYBrowsing(t *testing.T) {
	master, slave := openPTY(t, 48, 6)
	ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
	defer cancel()
	opts := handler.PageOptions{Output: handler.OutputTable, Limit: 2,
		Pager: &handler.Pager{Terminal: pager.New(slave, slave)}}
	table := handler.Table[string]{Header: []string{"标题"}, Row: func(s string) []string { return []string{s} }}
	var requests atomic.Int32
	fetch := func(_ context.Context, cursor string, _ int) (page.Result[string], error) {
		requests.Add(1)
		if cursor == "" {
			return page.Result[string]{Items: []string{strings.Repeat("蓝", 35), "页底"},
				HasMore: true, NextCursor: "opaque-cursor"}, nil
		}
		return page.Result[string]{Items: []string{"末页"}}, nil
	}
	done := make(chan error, 1)
	go func() {
		_, err := handler.RunPaged(ctx, slave, io.Discard, opts, table, fetch)
		done <- err
	}()
	for _, step := range []struct{ key, want string }{
		{"", strings.Repeat("蓝", 24) + "\r\n" + strings.Repeat("蓝", 11)},
		{"\r", "页底"},
		{"\x1b[6~", "页底"},
		{"\x1b[5~", "蓝"},
		{"\x1b[6~", "页底"},
	} {
		master.WriteString(step.key)
		frame := readThrough(t, master, "q quit")
		if requests.Load() != 1 || strings.Contains(frame, "opaque-cursor") || !strings.Contains(frame, step.want) {
			t.Fatalf("unexpected frame after %q: %q", step.key, frame)
		}
	}
	master.WriteString("\r")
	readThrough(t, master, "末页")
	master.WriteString("q")
	if err := <-done; err != nil || requests.Load() != 2 {
		t.Fatalf("requests: %d, err: %v", requests.Load(), err)
	}
	echo := readThrough(t, master, "末页")
	if !strings.Contains(echo, "\x1b[?1049l") || strings.Contains(echo, "蓝") {
		t.Fatalf("unexpected echo: %q", echo)
	}

	if err := unix.IoctlSetWinsize(int(master.Fd()), unix.TIOCSWINSZ, &unix.Winsize{Col: 4, Row: 2}); err != nil {
		t.Fatal(err)
	}
	if _, err := handler.RunPaged(ctx, slave, io.Discard, opts, table, fetch); err != nil {
		t.Fatal(err)
	}
	if got := readThrough(t, master, "页底"); strings.Contains(got, "\x1b") || requests.Load() != 3 {
		t.Fatalf("narrow terminal did not fall back: %q", got)
	}
}
