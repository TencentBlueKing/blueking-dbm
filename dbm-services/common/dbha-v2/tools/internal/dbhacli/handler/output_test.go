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
	"io"
	"strconv"
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/page"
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

	if got := FormatUnix(1767225600); !strings.HasPrefix(got, "2026-01-01T08:00:00") {
		t.Fatalf("FormatUnix = %s, want Asia/Shanghai time", got)
	}

	long := strings.Repeat("x", 200)
	if got := Cell("a\nb\t" + long); strings.Contains(got, "\n") || len([]rune(got)) != tableCellMaxRunes {
		t.Fatalf("Cell = %q", got)
	}

	if ValidateOutput("xml") == nil || ValidateOutput(OutputJSON) != nil {
		t.Fatal("ValidateOutput mismatch")
	}
}
