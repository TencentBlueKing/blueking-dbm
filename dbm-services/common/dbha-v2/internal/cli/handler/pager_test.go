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
	"context"
	"errors"
	"fmt"
	"io"
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/cli/page"
	"dbm-services/common/dbha-v2/internal/cli/pager"
	"dbm-services/common/dbha-v2/internal/cli/storage"
)

type testScreen struct {
	keys              chan pager.Key
	width, height     int
	entered, restored int
	onFrame           func(string)
	onRestore         func()
	failEnter         bool
	frames, plain     strings.Builder
}

func newScreen(keys ...pager.Key) *testScreen {
	s := &testScreen{keys: make(chan pager.Key, 32), width: 100, height: 5}
	for _, key := range keys {
		s.keys <- key
	}
	return s
}

func (s *testScreen) Size() (int, int, error) { return s.width, s.height, nil }
func (s *testScreen) Enter(context.Context) (<-chan pager.Key, error) {
	s.entered++
	if s.failEnter {
		return nil, io.ErrClosedPipe
	}
	return s.keys, nil
}
func (s *testScreen) Restore() error {
	s.restored++
	if s.onRestore != nil {
		s.onRestore()
	}
	return nil
}
func (s *testScreen) Write(buf []byte) (int, error) {
	if s.entered == 0 || s.restored != 0 || s.failEnter {
		return s.plain.Write(buf)
	}
	if s.onFrame != nil {
		s.onFrame(string(buf))
	}
	return s.frames.Write(buf)
}
func (s *testScreen) options(start string) PageOptions {
	return PageOptions{
		Output: OutputTable, Limit: 1, Cursor: start,
		Pager: &Pager{Terminal: s, ResumeCommand: func(cursor string) string { return "resume:" + cursor }},
	}
}

var testRows = Table[string]{Header: []string{"header"}, Row: func(s string) []string { return []string{s} }}

func runScreen(t *testing.T, s *testScreen, start string, fetch Fetch[string]) PageMeta {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	meta, err := RunPaged(ctx, s, io.Discard, s.options(start), testRows, fetch)
	if err != nil || strings.Contains(s.plain.String(), "\x1b") {
		t.Fatalf("unexpected output: %q, err: %v", s.plain.String(), err)
	}
	return meta
}

func TestPagerResumePosition(t *testing.T) {
	for _, tc := range []struct {
		start string
		more  bool
		keys  []pager.Key
		want  string
	}{
		{"", true, nil, "resume:"},
		{"start", true, []pager.Key{pager.Enter}, "resume:next"},
		{"start", false, []pager.Key{pager.PageDown, pager.PageUp}, "resume:start"},
		{"start", true, []pager.Key{pager.Enter, pager.Home}, "resume:start"},
		{"", false, []pager.Key{pager.Enter, pager.Enter, pager.Next, pager.Retry}, ""},
	} {
		s := newScreen(append(tc.keys, pager.Quit)...)
		calls := 0
		runScreen(t, s, tc.start, func(_ context.Context, cursor string, limit int) (page.Result[string], error) {
			calls++
			return page.Result[string]{Items: []string{"one", "two", "three", "four"}, HasMore: tc.more, NextCursor: "next"}, nil
		})
		text := s.plain.String()
		if calls != 1 || s.restored != 1 || strings.Contains(s.frames.String(), "resume:") ||
			strings.Count(text, "resume:") != len(strings.Fields(tc.want)) ||
			!strings.HasSuffix(strings.TrimSpace(text), tc.want) ||
			strings.Contains(text, "one") == strings.Contains(text, "four") {
			t.Fatalf("%+v: %q, calls: %d", tc, text, calls)
		}
	}
}

func TestPagerRetryCacheAndHome(t *testing.T) {
	s := newScreen(pager.Next)
	s.onFrame = func(frame string) {
		switch {
		case strings.Contains(frame, "unavailable"):
			s.keys <- pager.Enter
			s.keys <- pager.Retry
		case strings.Contains(frame, "Page 2"):
			s.onFrame = nil
			for _, key := range []pager.Key{pager.Prev, pager.Next, pager.Home, pager.Quit} {
				s.keys <- key
			}
		}
	}
	calls := 0
	runScreen(t, s, "begin", func(_ context.Context, cursor string, limit int) (page.Result[string], error) {
		calls++
		if cursor == "begin" {
			return page.Result[string]{Items: []string{"one", "two", "three"}, HasMore: true, NextCursor: "token"}, nil
		}
		if calls == 2 {
			return page.Result[string]{}, errors.New("private detail")
		}
		return page.Result[string]{Items: []string{"last"}}, nil
	})
	frames := s.frames.String()
	if calls != 3 || strings.Contains(frames, "private detail") || strings.Contains(frames, "token") ||
		strings.Count(frames, "Page 2") != 2 || !strings.Contains(frames, "rows 3-3/3") ||
		!strings.Contains(s.plain.String(), "one") || !strings.Contains(s.plain.String(), "resume:begin") {
		t.Fatalf("calls: %d, frames: %q, echo: %q", calls, frames, s.plain.String())
	}
}

func TestPagerCancelBeforeLateResult(t *testing.T) {
	s := newScreen(pager.Next)
	restored := make(chan struct{})
	s.onRestore = func() { close(restored) }
	meta := runScreen(t, s, "", func(ctx context.Context, cursor string, limit int) (page.Result[string], error) {
		if cursor == "" {
			return page.Result[string]{HasMore: true, NextCursor: "second"}, nil
		}
		s.keys <- pager.Next
		s.keys <- pager.Quit
		<-ctx.Done()
		select {
		case <-restored:
		case <-time.After(time.Second):
			t.Error("terminal restoration waited for the query")
		}
		return page.Result[string]{Items: []string{"late"}}, nil
	})
	if s.restored != 1 || meta.NextCursor != "second" || strings.Contains(s.frames.String(), "late") ||
		strings.Count(s.plain.String(), "resume:second") != 1 {
		t.Fatal("late result changed output")
	}
}

func TestPagerHistoryBounds(t *testing.T) {
	h := newHistory("start")
	for n := 1; n <= maxHistory+1; n++ {
		h.remember(target{n, fmt.Sprint(n)}, &dataPage{bytes: 1})
	}
	if len(h.starts) != maxHistory || h.starts[1] != "" || len(h.cache) != maxPages || h.bytes != maxPages {
		t.Fatal("history eviction failed")
	}
	first := target{1, h.initial}
	h.remember(first, &dataPage{bytes: cacheBudget})
	h.remember(target{2, "two"}, &dataPage{bytes: 1})
	if h.cache[1] != nil || len(h.starts) != 2 || h.bytes != 1 {
		t.Fatal("Home reset or byte eviction failed")
	}
	h.remember(target{3, "three"}, &dataPage{bytes: cacheBudget + 1})
	if h.cache[3] != nil || h.bytes != 1 {
		t.Fatal("oversized page cached")
	}
	for _, cursor := range []string{"", "start", "two", "three"} {
		p := &dataPage{PageMeta: PageMeta{HasMore: true, NextCursor: cursor}}
		if h.valid(target{3, "three"}, p) {
			t.Fatalf("accepted cycle: %q", cursor)
		}
	}
	h.remember(first, &dataPage{PageMeta: PageMeta{HasMore: true, NextCursor: "changed"}})
	if len(h.starts) != 1 || h.cache[2] != nil {
		t.Fatal("stale history retained")
	}
}

func TestPagerSinglePageAndFallback(t *testing.T) {
	for _, tc := range []struct {
		rows, height, entered int
		more, fail            bool
	}{
		{0, 5, 0, false, false},
		{2, 5, 0, false, false},
		{3, 5, 1, false, false},
		{1, 3, 0, true, false},
		{1, 5, 1, true, true},
	} {
		s := newScreen(pager.Quit)
		s.height, s.failEnter = tc.height, tc.fail
		calls := 0
		runScreen(t, s, "", func(context.Context, string, int) (page.Result[string], error) {
			calls++
			return page.Result[string]{Items: make([]string, tc.rows), HasMore: tc.more, NextCursor: "next"}, nil
		})
		if calls != 1 || s.entered != tc.entered || strings.Contains(s.plain.String(), "--cursor next") != tc.more {
			t.Fatalf("%+v: %q", tc, s.plain.String())
		}
	}
}

func TestPagerEmptyPageResizeAndEOF(t *testing.T) {
	s := newScreen(pager.Enter)
	s.onFrame = func(frame string) {
		if strings.Contains(frame, "Page 2") {
			s.height = 2
			s.keys <- pager.Resize
			close(s.keys)
		}
	}
	calls := 0
	runScreen(t, s, "", func(_ context.Context, cursor string, _ int) (page.Result[string], error) {
		calls++
		if cursor == "" {
			return page.Result[string]{HasMore: true, NextCursor: "second"}, nil
		}
		return page.Result[string]{Items: []string{"a", "b", "c"}}, nil
	})
	if calls != 2 || s.restored != 1 || !strings.Contains(s.plain.String(), "terminal too small, viewer closed\n") ||
		!strings.HasSuffix(s.plain.String(), "resume:second\n") {
		t.Fatalf("lost last usable viewport: %q", s.plain.String())
	}
	s = newScreen()
	close(s.keys)
	runScreen(t, s, "", func(context.Context, string, int) (page.Result[string], error) {
		return page.Result[string]{HasMore: true, NextCursor: "second"}, nil
	})
	if s.restored != 1 || !strings.HasSuffix(s.plain.String(), "resume:second\n") {
		t.Fatal("EOF did not resume after empty page")
	}
}

func TestPagerWriteFailureRestoresTerminal(t *testing.T) {
	s := newScreen(pager.Quit)
	out, closed := io.Pipe()
	out.Close()
	defer closed.Close()
	_, err := RunPaged(t.Context(), closed, io.Discard, s.options(""), testRows,
		func(context.Context, string, int) (page.Result[string], error) {
			return page.Result[string]{HasMore: true, NextCursor: "second"}, nil
		})
	if err == nil || s.restored != 1 {
		t.Fatal("write failure did not restore terminal")
	}
}

func TestPagerPanicRestoresTerminal(t *testing.T) {
	s := newScreen(pager.Quit)
	s.onFrame = func(string) {
		panic("boom")
	}
	defer func() {
		if recover() == nil {
			t.Fatal("expected panic")
		}
		if s.restored != 1 {
			t.Fatalf("panic did not restore terminal, restored: %d", s.restored)
		}
	}()
	_, _ = RunPaged(t.Context(), s, io.Discard, s.options(""), testRows,
		func(context.Context, string, int) (page.Result[string], error) {
			return page.Result[string]{Items: []string{"one"}, HasMore: true, NextCursor: "second"}, nil
		})
}

func TestPagerQueueResumeAfterBudget(t *testing.T) {
	ctx := t.Context()
	store := &fakeSnapshots{rows: []storage.SnapshotRow{snapshotPorts(1, 3306, 3307, 3308, 3309)}}
	opts := SwitchQueueOptions{Page: PageOptions{All: true, Limit: 1}}
	first, err := SnapshotQueueFetcher(store, opts)(ctx, "", 1)
	if err != nil || !first.HasMore {
		t.Fatalf("queue split: %v", err)
	}
	s := newScreen(pager.Quit)
	s.width = 300
	opts.Page = s.options(first.NextCursor)
	_, err = RunPaged(ctx, s, io.Discard, opts.Page, switchQueueTable, SnapshotQueueFetcher(store, opts))
	if err != nil || !strings.Contains(s.plain.String(), "resume:"+first.NextCursor) ||
		!strings.Contains(s.plain.String(), "rows 1-2/3") {
		t.Fatalf("resume expanded page: %q, err: %v", s.plain.String(), err)
	}
}
