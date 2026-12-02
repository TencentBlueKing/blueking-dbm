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
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/adminclient"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/page"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/storage"
)

// fakeQueue serves snapshots newest first; snapshot i has uid total-i and the instances
// returned by rows(uid).
type fakeQueue struct {
	total int
	rows  func(uid int) []adminclient.SwitchQueueItem
	calls int
}

func (f *fakeQueue) ListSwitchQueue(_ context.Context, req adminclient.SwitchLogRequest) (
	[]adminclient.SwitchQueueItem, error) {
	f.calls++

	var out []adminclient.SwitchQueueItem
	for i := req.PageArgs.Offset; i < f.total && i < req.PageArgs.Offset+req.PageArgs.Limit; i++ {
		out = append(out, f.rows(f.total-i)...)
	}

	return out, nil
}

func queueRow(uid int, port int) adminclient.SwitchQueueItem {
	return adminclient.SwitchQueueItem{UID: uint(uid), IP: "127.0.0.1", Port: port}
}

func collectQueue(t *testing.T, fetch Fetch[adminclient.SwitchQueueItem], limit int) ([]adminclient.SwitchQueueItem,
	int) {
	t.Helper()

	var all []adminclient.SwitchQueueItem
	cursor := ""
	pages := 0

	for {
		res, err := fetch(context.Background(), cursor, limit)
		if err != nil {
			t.Fatalf("fetch failed: %v", err)
		}

		pages++
		all = append(all, res.Items...)

		if !res.HasMore {
			return all, pages
		}

		cursor = res.NextCursor
		if pages > 1000 {
			t.Fatal("pagination does not terminate")
		}
	}
}

func TestSwitchQueueUnfilteredPagesBySnapshot(t *testing.T) {
	t.Parallel()

	// every snapshot expands to two instance rows
	q := &fakeQueue{total: 7, rows: func(uid int) []adminclient.SwitchQueueItem {
		return []adminclient.SwitchQueueItem{queueRow(uid, 3306), queueRow(uid, 3307)}
	}}

	fetch := SwitchQueueFetcher(q, SwitchQueueOptions{App: 100})

	first, err := fetch(context.Background(), "", 3)
	if err != nil {
		t.Fatalf("fetch failed: %v", err)
	}

	if len(first.Items) != 6 || !first.HasMore || first.Items[0].UID != 7 || first.Items[5].UID != 5 {
		t.Fatalf("first page = %+v", first)
	}

	all, _ := collectQueue(t, fetch, 3)
	if len(all) != 14 {
		t.Fatalf("collected %d rows, want 14", len(all))
	}
}

func TestSwitchQueueFilteredAcrossServerPages(t *testing.T) {
	t.Parallel()

	// only every 50th snapshot touches port 3306
	q := &fakeQueue{total: 1000, rows: func(uid int) []adminclient.SwitchQueueItem {
		if uid%50 == 0 {
			return []adminclient.SwitchQueueItem{queueRow(uid, 3306), queueRow(uid, 3307)}
		}
		return []adminclient.SwitchQueueItem{queueRow(uid, 3307)}
	}}

	fetch := SwitchQueueFetcher(q, SwitchQueueOptions{App: 100, IP: "127.0.0.1", Port: 3306})

	all, _ := collectQueue(t, fetch, 3)
	if len(all) != 20 {
		t.Fatalf("collected %d matches, want 20", len(all))
	}

	seen := map[uint]bool{}
	for _, r := range all {
		if r.Port != 3306 || seen[r.UID] {
			t.Fatalf("unexpected or duplicate row: %+v", r)
		}
		seen[r.UID] = true
	}
}

func TestSwitchQueueFilteredServerPageCap(t *testing.T) {
	t.Parallel()

	total := QueueServerPageSize*QueueMaxServerPages + 10
	q := &fakeQueue{total: total, rows: func(uid int) []adminclient.SwitchQueueItem {
		if uid <= 5 {
			return []adminclient.SwitchQueueItem{queueRow(uid, 3306)}
		}
		return []adminclient.SwitchQueueItem{queueRow(uid, 3307)}
	}}

	fetch := SwitchQueueFetcher(q, SwitchQueueOptions{App: 100, Port: 3306})

	first, err := fetch(context.Background(), "", 3)
	if err != nil {
		t.Fatalf("fetch failed: %v", err)
	}

	if len(first.Items) != 0 || !first.HasMore || q.calls != QueueMaxServerPages {
		t.Fatalf("first = %+v, calls = %d, want empty page with cursor after %d calls", first, q.calls,
			QueueMaxServerPages)
	}

	all, _ := collectQueue(t, fetch, 3)
	if len(all) != 5 {
		t.Fatalf("continuing after the cap must find all 5 matches, got %d", len(all))
	}
}

func TestSwitchQueueOptionsValidate(t *testing.T) {
	t.Parallel()

	if (SwitchQueueOptions{}).Validate() == nil {
		t.Fatal("missing app must fail")
	}

	if (SwitchQueueOptions{App: 1, Start: "2026-01-01"}).Validate() == nil {
		t.Fatal("non RFC3339 time must fail")
	}

	if err := (SwitchQueueOptions{App: 1, End: "2026-01-02T15:04:05+08:00"}).Validate(); err != nil {
		t.Fatalf("valid options failed: %v", err)
	}
}

type fakeSwitchLogs struct {
	total   int
	before  []int64
	filters []storage.SwitchLogFilter
}

func (f *fakeSwitchLogs) SwitchLogs(_ context.Context, filter storage.SwitchLogFilter, beforeID int64,
	limit int) ([]storage.SwitchLogRow, error) {
	f.before = append(f.before, beforeID)
	f.filters = append(f.filters, filter)

	start := int64(f.total)
	if beforeID > 0 {
		start = beforeID - 1
	}

	var rows []storage.SwitchLogRow
	for id := start; id >= 1 && len(rows) < limit+1; id-- {
		rows = append(rows, storage.SwitchLogRow{ID: uint(id), DbIP: filter.IP, DbPort: filter.Port})
	}

	return rows, nil
}

func TestSwitchLogFetcherKeyset(t *testing.T) {
	t.Parallel()

	q := &fakeSwitchLogs{total: 5}
	fetch := SwitchLogFetcher(q, SwitchLogOptions{IP: "127.0.0.1", Port: 3306})

	first, err := fetch(context.Background(), "", 2)
	if err != nil || len(first.Items) != 2 || !first.HasMore {
		t.Fatalf("first = %+v, %v", first, err)
	}

	second, err := fetch(context.Background(), first.NextCursor, 2)
	if err != nil || second.Items[0].ID != 3 {
		t.Fatalf("second = %+v, %v", second, err)
	}

	third, _ := fetch(context.Background(), second.NextCursor, 2)
	if len(third.Items) != 1 || third.HasMore {
		t.Fatalf("third = %+v", third)
	}

	if q.before[0] != 0 || q.before[1] != 4 || q.before[2] != 2 {
		t.Fatalf("before ids = %v, want [0 4 2]", q.before)
	}
}

func TestSwitchLogCursorBoundToParams(t *testing.T) {
	t.Parallel()

	q := &fakeSwitchLogs{total: 5}
	first, _ := SwitchLogFetcher(q, SwitchLogOptions{IP: "127.0.0.1", Port: 3306})(context.Background(), "", 1)

	_, err := SwitchLogFetcher(q, SwitchLogOptions{IP: "127.0.0.1", Port: 3307})(context.Background(),
		first.NextCursor, 1)
	if err == nil || !strings.Contains(err.Error(), "different filter") {
		t.Fatalf("err: %v, want scope mismatch", err)
	}

	_, err = ProbeMachineFetcher(&fakeMachines{}, ProbeVersionOptions{}, time.Now)(context.Background(),
		first.NextCursor, 1)
	if err == nil || !strings.Contains(err.Error(), "belongs to command") {
		t.Fatalf("err: %v, want command mismatch", err)
	}
}

func TestSwitchLogOptions(t *testing.T) {
	t.Parallel()

	api := SwitchLogOptions{SwID: 1, IP: "127.0.0.1", Port: 3306}
	if api.Source() != SwitchLogSourceAPI || api.Validate() != nil {
		t.Fatal("sw-id with ip and port must use the API")
	}

	direct := SwitchLogOptions{IP: "127.0.0.1", Port: 3306}
	if direct.Source() != SwitchLogSourceStorage || direct.Validate() != nil {
		t.Fatal("ip and port without sw-id must query storage")
	}

	for _, bad := range []SwitchLogOptions{
		{SwID: 1},
		{IP: "127.0.0.1"},
		{SwID: 1, IP: "127.0.0.1", Port: 3306, Page: PageOptions{All: true}},
		{SwID: 1, IP: "127.0.0.1", Port: 3306, Page: PageOptions{Cursor: "x"}},
	} {
		if bad.Validate() == nil {
			t.Errorf("options %+v must fail validation", bad)
		}
	}
}

type fakeMachines struct {
	ids   []string
	after []string
}

func (f *fakeMachines) ProbeMachines(_ context.Context, _ storage.ProbeVersionFilter, afterMachineID string,
	limit int) ([]storage.ProbeMachine, error) {
	f.after = append(f.after, afterMachineID)

	var rows []storage.ProbeMachine
	for _, id := range f.ids {
		if id > afterMachineID && len(rows) < limit+1 {
			rows = append(rows, storage.ProbeMachine{MachineID: id})
		}
	}

	return rows, nil
}

func TestProbeMachineFetcherKeyset(t *testing.T) {
	t.Parallel()

	q := &fakeMachines{ids: []string{"m1", "m2", "m3"}}
	fetch := ProbeMachineFetcher(q, ProbeVersionOptions{List: true}, time.Now)

	var got []string
	cursor := ""
	for {
		res, err := fetch(context.Background(), cursor, 2)
		if err != nil {
			t.Fatalf("fetch failed: %v", err)
		}

		for _, m := range res.Items {
			got = append(got, m.MachineID)
		}

		if !res.HasMore {
			break
		}
		cursor = res.NextCursor
	}

	if strings.Join(got, ",") != "m1,m2,m3" || strings.Join(q.after, ",") != ",m2" {
		t.Fatalf("got %v, after %v", got, q.after)
	}
}

func TestProbeVersionOptionsValidate(t *testing.T) {
	t.Parallel()

	if (ProbeVersionOptions{Page: PageOptions{All: true}}).Validate() == nil {
		t.Fatal("--all without --list must fail")
	}

	if (ProbeVersionOptions{ActiveWithin: -time.Second}).Validate() == nil {
		t.Fatal("negative --active-within must fail")
	}

	if (ProbeVersionOptions{List: true, Page: PageOptions{Cursor: page.Encode(page.Cursor{})}}).Validate() != nil {
		t.Fatal("--cursor with --list must pass")
	}
}
