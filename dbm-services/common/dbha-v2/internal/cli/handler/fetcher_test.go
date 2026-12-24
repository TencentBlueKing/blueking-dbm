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
	"bytes"
	"context"
	"encoding/json"
	"strconv"
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/cli/adminclient"
	"dbm-services/common/dbha-v2/internal/cli/page"
	"dbm-services/common/dbha-v2/internal/cli/storage"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
)

// fakeQueue serves snapshots newest first; snapshot i has uid total-i and the instances
// returned by rows(uid).
type fakeQueue struct {
	total   int
	rows    func(uid int) []adminclient.SwitchQueueItem
	calls   int
	limits  []int
	offsets []int
}

func (f *fakeQueue) ListSwitchQueue(_ context.Context, req adminclient.SwitchLogRequest) (
	[]adminclient.SwitchQueueItem, error) {
	f.calls++
	f.limits = append(f.limits, req.PageArgs.Limit)
	f.offsets = append(f.offsets, req.PageArgs.Offset)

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

	if err := (SwitchQueueOptions{}).Validate(); err != nil {
		t.Fatalf("switch-queue without app must be valid, err: %v", err)
	}

	for _, opts := range []SwitchQueueOptions{{App: -1}, {AppSet: true}, {AppSet: true, App: -1}} {
		if err := opts.Validate(); err == nil || !strings.Contains(err.Error(), "--app must be positive") {
			t.Fatalf("invalid app: %+v, err: %v", opts, err)
		}
	}

	if (SwitchQueueOptions{Port: -1}).Validate() == nil {
		t.Fatal("negative port must fail")
	}

	if (SwitchQueueOptions{App: 1, Start: "2026-01-01"}).Validate() == nil {
		t.Fatal("non RFC3339 time must fail")
	}

	if (SwitchQueueOptions{Start: "2026-01-02T00:00:00Z", End: "2026-01-02T00:00:00Z"}).Validate() == nil {
		t.Fatal("switch-queue must reject start >= end")
	}

	if err := (SwitchQueueOptions{
		App: 1, End: "2026-01-02T15:04:05+08:00", Like: "completed successfully",
	}).Validate(); err != nil {
		t.Fatalf("valid options failed: %v", err)
	}

	if !(SwitchQueueOptions{App: 1}).UseAdmin() || (SwitchQueueOptions{}).UseAdmin() {
		t.Fatal("admin path requires a positive app")
	}
}

func TestSwitchQueueLikeMatchesBothBackendsAndScansPages(t *testing.T) {
	t.Parallel()

	q := &fakeQueue{total: 250, rows: func(uid int) []adminclient.SwitchQueueItem {
		row := queueRow(uid, 3306)
		if uid == 5 {
			row.SwitchResult = switchSuccessResult
		} else {
			row.SwitchResult = "dial failed"
		}
		return []adminclient.SwitchQueueItem{row}
	}}

	adminFetch := SwitchQueueFetcher(q, SwitchQueueOptions{App: 100, Like: "COMPLETED SUCCESSFULLY"})
	all, _ := collectQueue(t, adminFetch, 2)
	if len(all) != 1 || all[0].UID != 5 || q.calls < 3 {
		t.Fatalf("admin like = %+v, calls = %d", all, q.calls)
	}

	start := time.Date(2026, 12, 17, 9, 0, 0, 0, time.UTC)
	failed := snapshotRow(6, "127.0.0.1", 3306, &start)
	failed.Status = hamodel.DbSwitchingSnapshotLogStatusFailed
	failed.Result = "dial failed"
	succeeded := snapshotRow(5, "127.0.0.1", 3306, &start)

	snapFetch := SnapshotQueueFetcher(&fakeSnapshots{rows: []storage.SnapshotRow{failed, succeeded}},
		SwitchQueueOptions{Like: "COMPLETED SUCCESSFULLY"})
	first, err := snapFetch(context.Background(), "", 1)
	if err != nil || len(first.Items) != 0 || !first.HasMore {
		t.Fatalf("first snapshot page = %+v, err: %v", first, err)
	}

	second, err := snapFetch(context.Background(), first.NextCursor, 1)
	if err != nil || len(second.Items) != 1 || second.Items[0].UID != 5 {
		t.Fatalf("second snapshot page = %+v, err: %v", second, err)
	}

	_, err = SnapshotQueueFetcher(&fakeSnapshots{}, SwitchQueueOptions{Like: "other"})(
		context.Background(), first.NextCursor, 1)
	if err == nil || !strings.Contains(err.Error(), "different filter") {
		t.Fatalf("err: %v, want like scope mismatch", err)
	}
}

type fakeSwitchLogs struct {
	total       int
	before      []int64
	filters     []storage.SwitchLogFilter
	snapshotIDs []int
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

func (f *fakeSwitchLogs) SwitchLogsForSnapshot(_ context.Context, snapshotID int, filter storage.SwitchLogFilter,
	beforeID int64, limit int) ([]storage.SwitchLogRow, error) {
	f.snapshotIDs = append(f.snapshotIDs, snapshotID)
	filter.SwitchID = "sw-from-snapshot"

	return f.SwitchLogs(context.Background(), filter, beforeID, limit)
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

	_, err = SwitchLogFetcher(q, SwitchLogOptions{IP: "127.0.0.1", Port: 3306, Level: "error"})(
		context.Background(), first.NextCursor, 1)
	if err == nil || !strings.Contains(err.Error(), "different filter") {
		t.Fatalf("err: %v, want level scope mismatch", err)
	}

	_, err = SwitchLogFetcher(q, SwitchLogOptions{IP: "127.0.0.1", Port: 3306, Start: "2026-01-02T00:00:00Z"})(
		context.Background(), first.NextCursor, 1)
	if err == nil || !strings.Contains(err.Error(), "different filter") {
		t.Fatalf("err: %v, want start scope mismatch", err)
	}

	_, err = SwitchLogFetcher(q, SwitchLogOptions{IP: "127.0.0.1", Port: 3306, Like: "timeout"})(
		context.Background(), first.NextCursor, 1)
	if err == nil || !strings.Contains(err.Error(), "different filter") {
		t.Fatalf("err: %v, want like scope mismatch", err)
	}

	_, err = ProbeMachineFetcher(&fakeMachines{}, ProbeVersionOptions{}, time.Now)(context.Background(),
		first.NextCursor, 1)
	if err == nil || !strings.Contains(err.Error(), "belongs to command") {
		t.Fatalf("err: %v, want command mismatch", err)
	}
}

func TestSwitchLogViewFetcherFormatsCreatedTime(t *testing.T) {
	ConfigureTimeLocation(time.FixedZone("CST", 8*60*60))
	t.Cleanup(func() { ConfigureTimeLocation(time.Local) })

	fetch := switchLogViewFetcher(func(context.Context, string, int) (page.Result[storage.SwitchLogRow], error) {
		return page.Result[storage.SwitchLogRow]{
			Items: []storage.SwitchLogRow{{
				ID: 1, SwitchID: "sw", BkBizID: 2, ClusterName: "c", DbIP: "127.0.0.1", DbPort: 3306,
				Level: "info", ActionScope: "host", CreatedTime: time.Date(2026, 1, 2, 0, 0, 0, 0, time.UTC),
				Content: "ok",
			}},
		}, nil
	})
	res, err := fetch(context.Background(), "", 10)
	if err != nil || len(res.Items) != 1 || !strings.HasSuffix(res.Items[0].CreatedTime, "+08:00") {
		t.Fatalf("result=%+v err=%v", res, err)
	}
}

func TestSwitchLogOptions(t *testing.T) {
	t.Parallel()

	api := SwitchLogOptions{UID: 1, IP: "127.0.0.1", Port: 3306}
	if api.Source() != SwitchLogSourceAPI || api.Validate() != nil {
		t.Fatal("uid with ip and port must use the API")
	}

	direct := SwitchLogOptions{IP: "127.0.0.1", Port: 3306, SwID: "sw-1"}
	if direct.Source() != SwitchLogSourceStorage || direct.Validate() != nil {
		t.Fatal("string sw-id must query storage")
	}

	cloud := 0
	negCloud := -1
	withCloud := SwitchLogOptions{UID: 1, IP: "127.0.0.1", Port: 3306, BkCloudID: &cloud}
	withLevel := SwitchLogOptions{UID: 1, IP: "127.0.0.1", Port: 3306, Level: "error"}
	withBiz := SwitchLogOptions{UID: 1, IP: "127.0.0.1", Port: 3306, BkBizID: 100}
	withLike := SwitchLogOptions{UID: 1, IP: "127.0.0.1", Port: 3306, Like: "err", Page: PageOptions{All: true}}
	if withCloud.Source() != SwitchLogSourceStorage || withLevel.Source() != SwitchLogSourceStorage ||
		withBiz.Source() != SwitchLogSourceStorage || withLike.Source() != SwitchLogSourceStorage ||
		withLike.Validate() != nil {
		t.Fatal("storage filters including --like must leave the Admin path and allow --all/--cursor")
	}

	for _, ok := range []SwitchLogOptions{{}, {UID: 1}, {SwID: "sw-1"}, {IP: "127.0.0.1"}} {
		if ok.Source() != SwitchLogSourceStorage || ok.Validate() != nil {
			t.Errorf("options %+v must query storage", ok)
		}
	}

	for _, bad := range []SwitchLogOptions{
		{Port: -1},
		{UID: -1},
		{BkBizID: -1},
		{ClusterID: -1},
		{BkCloudID: &negCloud},
		{UID: 1, SwID: "sw-1"},
		{Level: "mysql"},
		{ActionScope: "none"},
		{Start: "2026-01-01"},
		{Start: "2026-01-02T00:00:00Z", End: "2026-01-02T00:00:00Z"},
		{Start: "2026-01-03T00:00:00Z", End: "2026-01-02T00:00:00Z"},
		{Like: strings.Repeat("a", maxLikeRunes+1)},
		{Like: "a\x00b"},
		{Like: "a\nb"},
		{Like: string([]byte{0xff})},
		{UID: 1, IP: "127.0.0.1", Port: 3306, Page: PageOptions{All: true}},
		{UID: 1, IP: "127.0.0.1", Port: 3306, Page: PageOptions{Cursor: "x"}},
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

func TestProbeVersionRejectsNegativeCloud(t *testing.T) {
	t.Parallel()

	negCloud := -1
	if (ProbeVersionOptions{BkCloudID: &negCloud}).Validate() == nil {
		t.Fatal("negative bk-cloud-id must fail")
	}
}

func TestProbeVersionCursorBoundToIP(t *testing.T) {
	t.Parallel()

	q := &fakeMachines{ids: []string{"m1", "m2"}}
	first, err := ProbeMachineFetcher(q, ProbeVersionOptions{List: true, IP: "127.0.0.1"}, time.Now)(
		context.Background(), "", 1)
	if err != nil || first.NextCursor == "" {
		t.Fatalf("first = %+v, err: %v", first, err)
	}

	_, err = ProbeMachineFetcher(q, ProbeVersionOptions{List: true}, time.Now)(context.Background(),
		first.NextCursor, 1)
	if err == nil || !strings.Contains(err.Error(), "different filter") {
		t.Fatalf("err: %v, want scope mismatch", err)
	}
}

func TestSwitchLogSwIDQueriesSwitchIDDirectly(t *testing.T) {
	t.Parallel()

	q := &fakeSwitchLogs{total: 2}
	res, err := SwitchLogFetcher(q, SwitchLogOptions{SwID: "sw-1"})(context.Background(), "", 1)
	if err != nil || len(res.Items) != 1 || len(q.snapshotIDs) != 0 || q.filters[0].SwitchID != "sw-1" {
		t.Fatalf("res = %+v, snapshots %v, filters %+v, err: %v", res, q.snapshotIDs, q.filters, err)
	}
}

func TestSwitchLogUIDWithoutInstanceUsesSnapshot(t *testing.T) {
	t.Parallel()

	q := &fakeSwitchLogs{total: 3}
	res, err := SwitchLogFetcher(q, SwitchLogOptions{UID: 7, Level: "error", ClusterID: 9})(
		context.Background(), "", 1)
	if err != nil || len(res.Items) != 1 {
		t.Fatalf("res = %+v, err: %v", res, err)
	}

	if len(q.snapshotIDs) != 1 || q.snapshotIDs[0] != 7 || q.filters[0].SwitchID != "sw-from-snapshot" ||
		q.filters[0].Level != "error" || q.filters[0].ClusterID != 9 {
		t.Fatalf("snapshot ids %v, filters %+v", q.snapshotIDs, q.filters)
	}
}

type fakeSnapshots struct {
	rows   []storage.SnapshotRow
	before []int64
	limits []int
}

func (f *fakeSnapshots) Snapshots(_ context.Context, _ storage.SnapshotListFilter, beforeID int64,
	limit int) ([]storage.SnapshotRow, error) {
	f.before = append(f.before, beforeID)
	f.limits = append(f.limits, limit)

	var out []storage.SnapshotRow
	for _, row := range f.rows {
		if beforeID > 0 && int64(row.ID) >= beforeID {
			continue
		}

		out = append(out, row)
		if len(out) == limit+1 {
			break
		}
	}

	return out, nil
}

func TestSnapshotQueueFiltersAndPages(t *testing.T) {
	t.Parallel()

	start := time.Date(2026, 12, 17, 9, 0, 0, 0, time.UTC)
	rows := []storage.SnapshotRow{
		snapshotRow(5, "127.0.0.1", 3306, &start),
		snapshotRow(4, "127.0.0.1", 3307, &start),
		snapshotRow(3, "127.0.0.1", 3306, &start),
	}
	q := &fakeSnapshots{rows: rows}
	fetch := SnapshotQueueFetcher(q, SwitchQueueOptions{IP: "127.0.0.1", Port: 3306})

	first, err := fetch(context.Background(), "", 2)
	if err != nil || len(first.Items) != 1 || first.Items[0].UID != 5 || !first.HasMore {
		t.Fatalf("first = %+v, err: %v", first, err)
	}

	second, err := fetch(context.Background(), first.NextCursor, 2)
	if err != nil || len(second.Items) != 1 || second.Items[0].UID != 3 || second.HasMore {
		t.Fatalf("second = %+v, err: %v", second, err)
	}

	if q.before[0] != 0 || q.before[1] != 4 {
		t.Fatalf("before ids = %v, want [0 4]", q.before)
	}

	if first.Items[0].SwitchResult != switchSuccessResult || first.Items[0].IP != "127.0.0.1" {
		t.Fatalf("expanded row = %+v", first.Items[0])
	}
}

func TestSnapshotQueueBackfillsCheckTimeFromFilteredPort(t *testing.T) {
	t.Parallel()

	start := time.Date(2026, 12, 17, 9, 0, 0, 0, time.UTC)
	check := start.Add(time.Minute)
	row := snapshotRow(7, "127.0.0.1", 3306, &start)
	row.Instances.Data = append(row.Instances.Data, &hamodel.SwitchingSnapshotInstance{
		IP: "127.0.0.1", Port: 3307, InstanceRole: "slave", ClusterName: "demo",
	})
	row.Instances.Data[0].CheckStartTime = &check

	res, err := SnapshotQueueFetcher(&fakeSnapshots{rows: []storage.SnapshotRow{row}},
		SwitchQueueOptions{Port: 3307})(context.Background(), "", 10)
	if err != nil || len(res.Items) != 1 {
		t.Fatalf("res = %+v, err: %v", res, err)
	}

	if res.Items[0].Port != 3307 || res.Items[0].ConfirmCheckTime != FormatTime(check) {
		t.Fatalf("row = %+v, want check time from port 3306", res.Items[0])
	}
}

func TestSnapshotQueueLikeAfterBackfill(t *testing.T) {
	t.Parallel()

	start := time.Date(2026, 12, 17, 9, 0, 0, 0, time.UTC)
	check := start.Add(time.Minute)
	row := snapshotRow(7, "127.0.0.1", 3306, &start)
	row.Reason = "ticket-8848"
	row.Instances.Data = append(row.Instances.Data, &hamodel.SwitchingSnapshotInstance{
		IP: "127.0.0.1", Port: 3307, InstanceRole: "slave", ClusterName: "demo",
	})
	row.Instances.Data[0].CheckStartTime = &check

	backfilled := FormatTime(check)
	if strings.Contains(FormatTime(start), backfilled) || strings.Contains(backfilled, "v2") {
		t.Fatalf("check time %q overlaps start time or v2", backfilled)
	}

	byCheck := SnapshotQueueFetcher(&fakeSnapshots{rows: []storage.SnapshotRow{row}},
		SwitchQueueOptions{Port: 3307, Like: backfilled})
	got, err := byCheck(context.Background(), "", 10)
	if err != nil || len(got.Items) != 1 || got.Items[0].Port != 3307 {
		t.Fatalf("backfilled check time like = %+v, err: %v", got, err)
	}

	byReason := SnapshotQueueFetcher(&fakeSnapshots{rows: []storage.SnapshotRow{row}},
		SwitchQueueOptions{Like: "ticket-8848"})
	reason, err := byReason(context.Background(), "", 10)
	if err != nil || len(reason.Items) != 2 {
		t.Fatalf("confirm result like = %+v, err: %v", reason, err)
	}

	byVersion := SnapshotQueueFetcher(&fakeSnapshots{rows: []storage.SnapshotRow{row}}, SwitchQueueOptions{Like: "v2"})
	version, err := byVersion(context.Background(), "", 10)
	if err != nil || len(version.Items) != 0 {
		t.Fatalf("switch_version must not match, got %+v, err: %v", version, err)
	}

	byPort := SnapshotQueueFetcher(&fakeSnapshots{rows: []storage.SnapshotRow{row}},
		SwitchQueueOptions{IP: "127.0.0.1", Port: 3307, Like: "demo"})
	ported, err := byPort(context.Background(), "", 10)
	if err != nil || len(ported.Items) != 1 || ported.Items[0].Port != 3307 {
		t.Fatalf("ip and port must still filter before like, got %+v, err: %v", ported, err)
	}
}

func TestParseFilterTimeForms(t *testing.T) {
	t.Parallel()

	accepted := []string{
		"2026-01-02T15:04:05+08:00", "2026-01-02T15:04:05-07:00", "2026-01-02T15:04:05Z",
		"2026-01-02T15:04:05.123+08:00", "2026-01-02T15:04:05.123456789Z", "2026-06-15T01:02:03.4Z",
	}
	for _, value := range accepted {
		if _, err := parseFilterTime(value); err != nil {
			t.Errorf("%s: %v", value, err)
		}
	}

	rejected := []string{
		"2026-01-02T5:04:05Z", "2026-01-02t15:04:05Z", "2026-01-02T15:04:05z",
		"2026-01-02T15:04:05,123Z", "2026-01-02",
	}
	for _, value := range rejected {
		err := mustTimeErr(t, value)
		if !strings.Contains(err, "invalid time") {
			t.Errorf("%s: %s", value, err)
		}
	}

	outOfRange := []string{
		"2026-01-02T15:04:05+24:00", "2026-01-02T15:04:60Z",
		"2026-01-02T15:04:05+08:60", "2026-02-29T15:04:05Z",
	}
	for _, value := range outOfRange {
		err := mustTimeErr(t, value)
		if !strings.Contains(err, "invalid time") || strings.Contains(err, "parsing time") ||
			strings.Contains(err, "out of range") {
			t.Fatalf("%s error = %s", value, err)
		}
	}
}

func mustTimeErr(t *testing.T, value string) string {
	t.Helper()

	_, err := parseFilterTime(value)
	if err == nil {
		t.Fatalf("%s must fail", value)
	}

	return err.Error()
}

func snapshotRow(id uint, ip string, port int, start *time.Time) storage.SnapshotRow {
	return storage.SnapshotRow{
		ID: id, BkBizID: 100, Status: hamodel.DbSwitchingSnapshotLogStatusSuccess, StartTime: start,
		Instances: hamodel.JSON[[]*hamodel.SwitchingSnapshotInstance]{
			Valid: true,
			Data: []*hamodel.SwitchingSnapshotInstance{{
				IP: ip, Port: port, InstanceRole: "master", ClusterName: "demo",
			}},
		},
	}
}

type fakeStatusList struct {
	rows    []storage.StatusListRow
	filters []storage.StatusFilter
	keys    []*storage.StatusListKey
}

func (f *fakeStatusList) StatusList(_ context.Context, filter storage.StatusFilter, key *storage.StatusListKey,
	limit int) ([]storage.StatusListRow, error) {
	f.filters = append(f.filters, filter)
	f.keys = append(f.keys, key)

	var out []storage.StatusListRow
	for _, row := range f.rows {
		if key != nil && !statusBefore(row, key) {
			continue
		}

		out = append(out, row)
		if len(out) == limit+1 {
			break
		}
	}

	return out, nil
}

func statusBefore(row storage.StatusListRow, key *storage.StatusListKey) bool {
	return row.UpdatedAt.Before(key.UpdatedAt) || (row.UpdatedAt.Equal(key.UpdatedAt) && row.MachineID < key.MachineID)
}

func TestStatusListOnlyIPStaysPaged(t *testing.T) {
	t.Parallel()

	now := time.Date(2026, 12, 17, 11, 20, 1, 0, time.UTC)
	q := &fakeStatusList{rows: []storage.StatusListRow{
		{BkCloudID: 0, DbIp: "127.0.0.1", DbPort: 3306, HarvestType: "default", MachineID: "m-2",
			UpdatedAt: now},
		{BkCloudID: 0, DbIp: "127.0.0.1", DbPort: 3307, HarvestType: "default", MachineID: "m-1",
			UpdatedAt: now.Add(-time.Second)},
	}}
	fetch := StatusListFetcher(q, StatusOptions{IP: "127.0.0.1"})

	first, err := fetch(context.Background(), "", 1)
	if err != nil || len(first.Items) != 1 || !first.HasMore || first.Items[0].Port != 3306 {
		t.Fatalf("first = %+v, err: %v", first, err)
	}

	second, err := fetch(context.Background(), first.NextCursor, 1)
	if err != nil || len(second.Items) != 1 || second.Items[0].Port != 3307 || second.HasMore {
		t.Fatalf("second = %+v, err: %v", second, err)
	}

	if q.filters[0].IP != "127.0.0.1" || q.filters[0].Port != 0 || q.filters[0].BkCloudID != nil || q.keys[0] != nil {
		t.Fatalf("first query filter %+v key %+v", q.filters[0], q.keys[0])
	}

	if q.keys[1] == nil || q.keys[1].IP != "127.0.0.1" || q.keys[1].Port != 3306 {
		t.Fatalf("second key = %+v", q.keys[1])
	}

	_, err = StatusListFetcher(q, StatusOptions{IP: "127.0.0.1", Like: "mysql"})(
		context.Background(), first.NextCursor, 1)
	if err == nil || !strings.Contains(err.Error(), "different filter") {
		t.Fatalf("err: %v, want status like scope mismatch", err)
	}
}

func TestOrdinaryPaginationContracts(t *testing.T) {
	if page.DefaultLimit != 10 {
		t.Fatalf("unexpected default: %d", page.DefaultLimit)
	}
	status := &fakeStatusList{}
	machines := &fakeMachines{}
	for i := 0; i < 12; i++ {
		id := strconv.Itoa(100 + i)
		machines.ids = append(machines.ids, id)
		status.rows = append(status.rows, storage.StatusListRow{
			MachineID: id, DbIp: "127.0.0.1", DbPort: 3306 + i, UpdatedAt: time.Unix(100-int64(i), 0),
		})
	}
	checkOrdinaryPages(t, statusListTable, StatusListFetcher(status, StatusOptions{}))
	checkOrdinaryPages(t, storageSwitchLogTable, switchLogViewFetcher(
		SwitchLogFetcher(&fakeSwitchLogs{total: 12}, SwitchLogOptions{})))
	checkOrdinaryPages(t, probeMachineTable, ProbeMachineFetcher(machines, ProbeVersionOptions{List: true}, time.Now))
}

func checkOrdinaryPages[T any](t *testing.T, table Table[T], fetch Fetch[T]) {
	t.Helper()
	var out, hints bytes.Buffer
	opts := PageOptions{Limit: page.DefaultLimit, Output: OutputTable}
	run := func() PageMeta {
		out.Reset()
		meta, err := RunPaged(context.Background(), &out, &hints, opts, table, fetch)
		if err != nil || hints.Len() != 0 {
			t.Fatalf("page failed: %v, stderr: %s", err, hints.String())
		}
		return meta
	}
	first := run()
	if !first.HasMore || !strings.Contains(out.String(), "more results, next: --cursor "+first.NextCursor) {
		t.Fatalf("missing footer: %s", out.String())
	}
	opts.Cursor, opts.Output = first.NextCursor, OutputJSON
	last := run()
	var envelope page.Result[json.RawMessage]
	if err := json.Unmarshal(out.Bytes(), &envelope); err != nil || len(envelope.Items) != 2 || last.HasMore {
		t.Fatalf("unexpected last page: %s", out.String())
	}
	opts.Cursor, opts.Limit, opts.All = "", 3, true
	run()
	lines := bytes.Split(bytes.TrimSpace(out.Bytes()), []byte("\n"))
	if len(lines) != 12 {
		t.Fatalf("unexpected JSON Lines count: %d", len(lines))
	}
	for _, line := range lines {
		if !json.Valid(line) || bytes.Contains(line, []byte(`"machine_id"`)) {
			t.Fatalf("invalid line: %s", line)
		}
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

	for _, bad := range []ProbeVersionOptions{
		{ActiveWithin: time.Hour, ActiveWithinSet: true, Start: "2026-01-02T00:00:00Z"},
		{ActiveWithin: 0, ActiveWithinSet: true, End: "2026-01-03T00:00:00Z"},
		{Start: "2026-01-03T00:00:00Z", End: "2026-01-02T00:00:00Z"},
		{Like: "bad\x1b"},
	} {
		if bad.Validate() == nil {
			t.Fatalf("options %+v must fail validation", bad)
		}
	}

	if (ProbeVersionOptions{ActiveWithin: time.Hour, Start: "2026-01-02T00:00:00Z"}).Validate() != nil {
		t.Fatal("default unset --active-within must allow --start")
	}

	q := &fakeMachines{ids: []string{"m1", "m2"}}
	fromCLI, err := ProbeMachineFetcher(q, ProbeVersionOptions{
		List: true, ActiveWithin: time.Hour, Start: "2026-01-02T00:00:00Z",
	}, time.Now)(context.Background(), "", 1)
	if err != nil {
		t.Fatalf("first page failed: %v", err)
	}
	if _, err := ProbeMachineFetcher(q, ProbeVersionOptions{
		List: true, Start: "2026-01-02T00:00:00Z",
	}, time.Now)(context.Background(), fromCLI.NextCursor, 1); err != nil {
		t.Fatalf("range scope must ignore replaced ActiveWithin, err: %v", err)
	}

	if (ProbeVersionOptions{List: true, Page: PageOptions{Cursor: page.Encode(page.Cursor{})}}).Validate() != nil {
		t.Fatal("--cursor with --list must pass")
	}
}
