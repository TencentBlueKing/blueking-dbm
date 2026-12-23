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
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"strconv"
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/cli/page"
)

var intTable = Table[int]{
	Header: []string{"N"},
	Row:    func(n int) []string { return []string{strconv.Itoa(n)} },
}

// intFetcher serves 1..total; the cursor is the last returned number.
func intFetcher(total int, calls *int) Fetch[int] {
	return func(_ context.Context, cursor string, limit int) (page.Result[int], error) {
		*calls++

		var res page.Result[int]
		start := 0
		if cursor != "" {
			start, _ = strconv.Atoi(cursor)
		}

		for n := start + 1; n <= total && len(res.Items) < limit+1; n++ {
			res.Items = append(res.Items, n)
		}

		res.Items, res.HasMore = page.Trim(res.Items, limit)
		if res.HasMore {
			res.NextCursor = strconv.Itoa(res.Items[len(res.Items)-1])
		}

		return res, nil
	}
}

func pageFetcher[T any](pages []page.Result[T]) Fetch[T] {
	next := 0

	return func(context.Context, string, int) (page.Result[T], error) {
		if next >= len(pages) {
			return page.Result[T]{}, nil
		}

		res := pages[next]
		next++

		return res, nil
	}
}

func TestRunPagedRejectsBadLimit(t *testing.T) {
	t.Parallel()

	for _, limit := range []int{0, page.MaxLimit + 1} {
		calls := 0
		_, err := RunPaged(context.Background(), io.Discard, io.Discard, PageOptions{Output: OutputTable,
			Limit: limit}, intTable, intFetcher(10, &calls))
		if err == nil || calls != 0 {
			t.Errorf("limit %d: err: %v, calls: %d, want rejection before fetching", limit, err, calls)
		}
	}
}

func TestRunPagedTableFooter(t *testing.T) {
	t.Parallel()

	var out bytes.Buffer
	calls := 0

	meta, err := RunPaged(context.Background(), &out, io.Discard, PageOptions{Output: OutputTable, Limit: 3},
		intTable, intFetcher(10, &calls))
	if err != nil {
		t.Fatalf("RunPaged failed: %v", err)
	}

	if !meta.Paged || !meta.HasMore || meta.NextCursor != "3" {
		t.Fatalf("meta = %+v", meta)
	}

	if !strings.Contains(out.String(), "more results, next: --cursor 3") {
		t.Fatalf("missing footer: %q", out.String())
	}

	out.Reset()
	meta, _ = RunPaged(context.Background(), &out, io.Discard, PageOptions{Output: OutputTable, Limit: 3,
		Cursor: "9"}, intTable, intFetcher(10, &calls))
	if meta.HasMore || strings.Contains(out.String(), "more results") {
		t.Fatalf("last page must not show a footer: %q", out.String())
	}
}

func TestRunPagedJSONEnvelope(t *testing.T) {
	t.Parallel()

	var out bytes.Buffer
	calls := 0

	if _, err := RunPaged(context.Background(), &out, io.Discard, PageOptions{Output: OutputJSON, Limit: 2},
		intTable, intFetcher(5, &calls)); err != nil {
		t.Fatalf("RunPaged failed: %v", err)
	}

	var res page.Result[int]
	if err := json.Unmarshal(out.Bytes(), &res); err != nil {
		t.Fatalf("output is not the JSON envelope: %v, %q", err, out.String())
	}

	if len(res.Items) != 2 || !res.HasMore || res.NextCursor != "2" {
		t.Fatalf("envelope = %+v", res)
	}

	out.Reset()
	_, _ = RunPaged(context.Background(), &out, io.Discard, PageOptions{Output: OutputJSON, Limit: 2},
		intTable, intFetcher(0, &calls))
	if !strings.Contains(out.String(), `"items": []`) {
		t.Fatalf("empty page must render items as []: %q", out.String())
	}
}

func TestRunPagedAllStreams(t *testing.T) {
	t.Parallel()

	var out bytes.Buffer
	calls := 0

	meta, err := RunPaged(context.Background(), &out, io.Discard, PageOptions{Output: OutputJSON, Limit: 3,
		All: true}, intTable, intFetcher(10, &calls))
	if err != nil {
		t.Fatalf("RunPaged failed: %v", err)
	}

	if meta.HasMore || calls != 4 {
		t.Fatalf("meta = %+v, calls = %d, want 4 pages and no more", meta, calls)
	}

	lines := 0
	scanner := bufio.NewScanner(&out)
	for scanner.Scan() {
		lines++
	}

	if lines != 10 {
		t.Fatalf("JSON Lines count = %d, want 10", lines)
	}

	out.Reset()
	_, _ = RunPaged(context.Background(), &out, io.Discard, PageOptions{Output: OutputTable, Limit: 4, All: true},
		intTable, intFetcher(10, &calls))
	if strings.Count(out.String(), "N\n") != 1 {
		t.Fatalf("table header must be printed once: %q", out.String())
	}
}

func TestRunPagedAllStopsAtCap(t *testing.T) {
	t.Parallel()

	var errOut bytes.Buffer
	calls := 0

	meta, err := RunPaged(context.Background(), io.Discard, &errOut, PageOptions{Output: OutputJSON,
		Limit: page.MaxLimit, All: true}, intTable, intFetcher(page.AllMaxRows+5, &calls))
	if err != nil {
		t.Fatalf("RunPaged failed: %v", err)
	}

	if !meta.HasMore || meta.NextCursor != strconv.Itoa(page.AllMaxRows) {
		t.Fatalf("meta = %+v, want stop at %d with cursor", meta, page.AllMaxRows)
	}

	if !strings.Contains(errOut.String(), "reached --all limit") {
		t.Fatalf("missing cap hint: %q", errOut.String())
	}
}

func TestRunPagedAllRejectsOversizedPage(t *testing.T) {
	t.Parallel()

	var out bytes.Buffer
	fetch := func(context.Context, string, int) (page.Result[int], error) {
		return page.Result[int]{Items: []int{1, 2, 3}}, nil
	}
	_, err := RunPaged(context.Background(), &out, io.Discard, PageOptions{Output: OutputJSON, Limit: 2, All: true},
		intTable, fetch)
	if err == nil || out.Len() != 0 {
		t.Fatalf("oversized page err: %v, output: %q", err, out.String())
	}
}

func TestRunPagedAllChecksProgressBeforeWrite(t *testing.T) {
	opts := PageOptions{Output: OutputJSON, Limit: page.DefaultLimit, All: true, Cursor: "same"}
	for _, next := range []string{"", opts.Cursor} {
		for _, items := range [][]int{nil, {1}} {
			var out bytes.Buffer
			fetch := pageFetcher([]page.Result[int]{{Items: items, HasMore: true, NextCursor: next}})
			_, err := RunPaged(context.Background(), &out, io.Discard, opts, intTable, fetch)
			if err == nil || out.Len() != 0 {
				t.Fatalf("cursor: %q, output: %q, err: %v", next, out.String(), err)
			}
		}
	}
	calls := 0
	boom := failingWriter{err: errors.New("broken pipe")}
	opts.Cursor = ""
	_, err := RunPaged(context.Background(), boom, io.Discard, opts, intTable, intFetcher(30, &calls))
	if err == nil || calls != 1 {
		t.Fatalf("write failure: calls: %d, err: %v", calls, err)
	}
	var hint bytes.Buffer
	opts.Limit = page.MaxLimit
	meta, err := RunPaged(context.Background(), io.Discard, &hint, opts, intTable, intFetcher(page.AllMaxRows, &calls))
	if err != nil || meta.HasMore || hint.Len() != 0 {
		t.Fatalf("exact cap: %+v, hint: %q, err: %v", meta, hint.String(), err)
	}
}

func TestRunPagedAllHonorsCancel(t *testing.T) {
	t.Parallel()

	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	calls := 0
	if _, err := RunPaged(ctx, io.Discard, io.Discard, PageOptions{Output: OutputTable, Limit: 1, All: true},
		intTable, intFetcher(10, &calls)); err == nil || calls != 0 {
		t.Fatalf("canceled --all must stop before fetching, err: %v, calls: %d", err, calls)
	}
}

func TestFormatting(t *testing.T) {
	t.Parallel()

	if FormatUnix(0) != "" || FormatTime(time.Time{}) != "" {
		t.Fatal("zero times must render empty")
	}

	want := time.Unix(1767225600, 0).In(time.Local).Format(TimeFormat)
	if got := FormatUnix(1767225600); got != want {
		t.Fatalf("FormatUnix = %s, want %s", got, want)
	}

	long := strings.Repeat("x", 200)
	if got := Cell("a\nb\t" + long); strings.Contains(got, "\n") || len([]rune(got)) != tableCellMaxRunes {
		t.Fatalf("Cell = %q", got)
	}

	if got := Cell("a\x1b[31mb" + long); strings.Contains(got, "\x1b") || len([]rune(got)) != tableCellMaxRunes {
		t.Fatalf("Cell with escape = %q, len=%d", got, len([]rune(got)))
	}

	strTable := Table[string]{Header: []string{"A", "B"}, Row: func(s string) []string { return []string{s, "ok"} }}
	var buf bytes.Buffer
	if err := WriteTable(&buf, strTable, []string{"col1\tspoof\n\x1b]52;c;evil\x07"}, true); err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(strings.TrimSpace(buf.String()), "\n")
	if len(lines) != 2 || strings.ContainsAny(buf.String(), "\x1b\x07") {
		t.Fatalf("WriteTable must strip escapes and prevent row spoofing: %q", buf.String())
	}

	longTable := Table[string]{
		Header: []string{"VALUE", "NAME"},
		Row:    func(s string) []string { return []string{s, "x"} },
	}
	wide := strings.Repeat("n", 40)
	pages := []page.Result[string]{
		{Items: nil, HasMore: true, NextCursor: "1"},
		{Items: []string{wide}, HasMore: false},
	}
	var aligned bytes.Buffer
	if _, err := RunPaged(context.Background(), &aligned, io.Discard, PageOptions{Output: OutputTable, Limit: 1,
		All: true}, longTable, pageFetcher(pages)); err != nil {
		t.Fatal(err)
	}
	headerLines := strings.Split(strings.TrimRight(aligned.String(), "\n"), "\n")
	if len(headerLines) != 2 || strings.Count(aligned.String(), "NAME") != 1 || len(headerLines[0]) < len(wide) {
		t.Fatalf("header must align with the first data page: %q", aligned.String())
	}

	var emptyTable bytes.Buffer
	if _, err := RunPaged(context.Background(), &emptyTable, io.Discard, PageOptions{Output: OutputTable, Limit: 1,
		All: true}, longTable, pageFetcher([]page.Result[string]{{}})); err != nil {
		t.Fatal(err)
	}
	if strings.Count(emptyTable.String(), "NAME") != 1 || strings.Contains(emptyTable.String(), wide) {
		t.Fatalf("empty table = %q", emptyTable.String())
	}

	var emptyJSON bytes.Buffer
	if _, err := RunPaged(context.Background(), &emptyJSON, io.Discard, PageOptions{Output: OutputJSON, Limit: 1,
		All: true}, longTable, pageFetcher([]page.Result[string]{{}})); err != nil {
		t.Fatal(err)
	}
	if emptyJSON.Len() != 0 {
		t.Fatalf("empty json = %q", emptyJSON.String())
	}

	err := ValidateOutput("xml\x1b[2J")
	if err == nil || strings.Contains(err.Error(), "\x1b") || ValidateOutput(OutputJSON) != nil {
		t.Fatalf("ValidateOutput err: %v", err)
	}
}

type failingWriter struct {
	err error
}

func (w failingWriter) Write([]byte) (int, error) {
	return 0, w.err
}

func TestRunPagedAllEmptyWriteErrorWrappedOnce(t *testing.T) {
	t.Parallel()

	boom := failingWriter{err: errors.New("broken pipe")}
	_, err := RunPaged(context.Background(), boom, io.Discard, PageOptions{Output: OutputTable, Limit: 1, All: true},
		intTable, pageFetcher([]page.Result[int]{{}}))
	if err == nil {
		t.Fatal("expected write error on empty --all table header")
	}

	if got := strings.Count(err.Error(), "write output failed, errmsg:"); got != 1 {
		t.Fatalf("error wrapped %d times, want 1: %s", got, err)
	}
}
