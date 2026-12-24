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
	"encoding/base64"
	"encoding/json"
	"io"
	"slices"
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/cli/adminclient"
	"dbm-services/common/dbha-v2/internal/cli/page"
	"dbm-services/common/dbha-v2/internal/cli/storage"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
)

func TestQueueAllReadsExpandedPageOnce(t *testing.T) {
	for _, tc := range []struct{ count, instances int }{{10, 3}, {1, 1000}} {
		var rows []storage.SnapshotRow
		ports := make([]int, tc.instances)
		for i := range ports {
			ports[i] = 3306 + i
		}
		for id := tc.count; id > 0; id-- {
			rows = append(rows, snapshotPorts(uint(id), ports...))
		}
		opts := SwitchQueueOptions{Page: PageOptions{All: true, Limit: tc.count, Output: OutputJSON}}
		check := func(fetch Fetch[adminclient.SwitchQueueItem]) {
			t.Helper()
			var out bytes.Buffer
			meta, err := RunPaged(context.Background(), &out, io.Discard, opts.Page, switchQueueTable, fetch)
			if err != nil || meta.HasMore || bytes.Count(out.Bytes(), []byte("\n")) != tc.count*tc.instances {
				t.Fatalf("unexpected export: %+v, err: %v", meta, err)
			}
		}
		store := &fakeSnapshots{rows: rows}
		check(SnapshotQueueFetcher(store, opts))
		if !slices.Equal(store.limits, []int{tc.count}) {
			t.Fatalf("storage requests: %d, expected one", len(store.limits))
		}
		for _, ip := range []string{"", "127.0.0.1"} {
			opts.App, opts.IP = 100, ip
			q := &fakeQueue{total: tc.count, rows: func(uid int) []adminclient.SwitchQueueItem {
				return expandSnapshots(rows[tc.count-uid:tc.count-uid+1], "", 0, "")
			}}
			check(SwitchQueueFetcher(q, opts))
			want := tc.count + 1
			if ip != "" {
				want = QueueServerPageSize
			}
			if !slices.Equal(q.offsets, []int{0}) || !slices.Equal(q.limits, []int{want}) {
				t.Fatalf("admin offsets: %v, limits: %v", q.offsets, q.limits)
			}
		}
	}
}

type queueLines int

func (n *queueLines) Write(b []byte) (int, error) {
	*n += queueLines(bytes.Count(b, []byte("\n")))
	return len(b), nil
}

func TestQueueAllAtRealCap(t *testing.T) {
	ctx := context.Background()
	q := &fakeQueue{total: 2, rows: func(uid int) []adminclient.SwitchQueueItem {
		n := 30
		if uid == 2 {
			n = page.AllMaxRows - 1
		}
		rows := make([]adminclient.SwitchQueueItem, n)
		for i := range rows {
			rows[i] = queueRow(uid, 3306+i%1000)
		}
		return rows
	}}
	opts := SwitchQueueOptions{App: 1, Page: PageOptions{All: true, Limit: 1, Output: OutputJSON}}
	var lines queueLines
	var hint bytes.Buffer
	meta, err := RunPaged(ctx, &lines, &hint, opts.Page, switchQueueTable, SwitchQueueFetcher(q, opts))
	if err != nil || lines != page.AllMaxRows || !meta.HasMore || !slices.Equal(q.offsets, []int{0, 1}) ||
		!strings.Contains(hint.String(), "--cursor "+meta.NextCursor) {
		t.Fatalf("lines: %d, meta: %+v, requests: %v, err: %v", lines, meta, q.offsets, err)
	}
	for _, all := range []bool{false, true} {
		opts.Page = PageOptions{Limit: 5, All: all, Cursor: meta.NextCursor, Output: OutputJSON}
		var out bytes.Buffer
		end, err := RunPaged(ctx, &out, io.Discard, opts.Page, switchQueueTable, SwitchQueueFetcher(q, opts))
		if err != nil || end.HasMore || q.limits[len(q.limits)-1] != 2 {
			t.Fatalf("resume: %+v, err: %v", end, err)
		}
		var got queueResult
		if all {
			dec := json.NewDecoder(&out)
			for dec.More() {
				var item adminclient.SwitchQueueItem
				if err := dec.Decode(&item); err != nil {
					t.Fatal(err)
				}
				got.Items = append(got.Items, item)
			}
		} else if err := json.Unmarshal(out.Bytes(), &got); err != nil {
			t.Fatal(err)
		}
		if !slices.Equal(got.Items, q.rows(1)[1:]) {
			t.Fatalf("unexpected remainder: %+v", got)
		}
	}
}

func TestQueueResumeAcrossModes(t *testing.T) {
	ctx := context.Background()
	for _, source := range []string{"storage", "admin", "filtered"} {
		for _, size := range []int{1, 5} {
			opts := SwitchQueueOptions{Page: PageOptions{Limit: 2, All: true}}
			if source != "storage" {
				opts.App = 1
			}
			if source == "filtered" {
				opts.IP = "127.0.0.1"
			}
			rows := []storage.SnapshotRow{snapshotPorts(3, 3306, 3307), snapshotPorts(2, 3308, 3309),
				snapshotPorts(1, 3310)}
			for i := range rows {
				rows[i].FinishedTime = rows[i].StartTime
			}
			want := expandSnapshots(rows, "", 0, "")
			fetch := func(token string, limit int) (queueResult, error) {
				if source == "storage" {
					return SnapshotQueueFetcher(&fakeSnapshots{rows: rows}, opts)(ctx, token, limit)
				}
				q := &fakeQueue{total: 3, rows: func(uid int) []adminclient.SwitchQueueItem {
					return expandSnapshots(rows[3-uid:4-uid], "", 0, "")
				}}
				return SwitchQueueFetcher(q, opts)(ctx, token, limit)
			}
			first, err := fetch("", 1)
			if err != nil || !first.HasMore {
				t.Fatalf("first: %+v, err: %v", first, err)
			}
			opts.Page = PageOptions{Limit: size}
			rest, err := fetch(first.NextCursor, size)
			if err != nil || (rest.HasMore && decodeCursorToken(t, rest.NextCursor).PageSize != 0) {
				t.Fatalf("ordinary: %+v, err: %v", rest, err)
			}
			got := append(first.Items, rest.Items...)
			if rest.HasMore {
				opts.Page.All = true
				last, err := fetch(rest.NextCursor, page.AllMaxRows)
				if err != nil || last.HasMore {
					t.Fatalf("last: %+v, err: %v", last, err)
				}
				got = append(got, last.Items...)
			}
			if !slices.Equal(got, want) {
				t.Fatalf("%s limit %d: %+v", source, size, got)
			}
		}
	}
}

func TestQueueInvalidProgress(t *testing.T) {
	items := []adminclient.SwitchQueueItem{queueRow(2, 3306), queueRow(1, 3307), queueRow(2, 3306)}
	if _, _, err := splitQueuePage(items, 2, nil); err == nil {
		t.Fatal("ambiguous mark generated")
	}
	if _, err := findQueueMark(items, queueMark{UID: 2, IP: "127.0.0.1", Port: 3306}); err == nil {
		t.Fatal("ambiguous mark accepted")
	}
	for _, admin := range []bool{false, true} {
		cur := page.Cursor{ID: 1, Offset: 1}
		if _, _, err := queueWindow(cur, PageOptions{}, 1, admin); err == nil {
			t.Fatal("mixed source cursor accepted")
		}
		if _, err := finishQueuePage("", page.Cursor{}, nil, 1, 1, 3, 3, true, admin, nil); err == nil {
			t.Fatal("stationary boundary accepted")
		}
	}
}

func TestQueueBudgetMatchesUntruncatedStorage(t *testing.T) {
	t.Parallel()

	rows := []storage.SnapshotRow{
		snapshotPorts(30, 3306, 3307),
		snapshotPorts(20, 3306, 3307),
		snapshotPorts(10, 3306, 3307),
	}
	full := SnapshotQueueFetcher(&fakeSnapshots{rows: rows}, SwitchQueueOptions{Page: PageOptions{All: true, Limit: 10}})
	chunked := SnapshotQueueFetcher(&fakeSnapshots{rows: rows}, SwitchQueueOptions{Page: PageOptions{All: true, Limit: 2}})

	if got, want := queueKeys(collectBudget(t, chunked, 3)), queueKeys(collectBudget(t, full, 100)); got != want {
		t.Fatalf("chunked = %s, want %s", got, want)
	}
}

func TestQueueBudgetChangesLimitAfterStoredPage(t *testing.T) {
	t.Parallel()

	q := &fakeSnapshots{rows: []storage.SnapshotRow{
		snapshotPorts(30, 3306, 3307), snapshotPorts(20, 3306, 3307), snapshotPorts(10, 3306, 3307),
	}}
	fetch := SnapshotQueueFetcher(q, SwitchQueueOptions{Page: PageOptions{All: true, Limit: 2}})
	first, err := fetch(context.Background(), "", 3)
	if err != nil || len(first.Items) != 3 || !first.HasMore {
		t.Fatalf("first = %+v, err: %v", first, err)
	}
	cur := decodeCursorToken(t, first.NextCursor)
	if cur.PageSize != 2 || cur.ID != 0 || cur.MarkUID != 20 || cur.MarkPort != 3307 || len(first.NextCursor) > 4096 {
		t.Fatalf("cursor = %+v, token length %d", cur, len(first.NextCursor))
	}

	resumed := SnapshotQueueFetcher(q, SwitchQueueOptions{Page: PageOptions{All: true, Limit: 5}})
	second, err := resumed(context.Background(), first.NextCursor, 3)
	if err != nil || len(second.Items) != 1 || second.Items[0].UID != 20 || second.Items[0].Port != 3307 ||
		!second.HasMore {
		t.Fatalf("second = %+v, err: %v", second, err)
	}
	if decodeCursorToken(t, second.NextCursor).PageSize != 0 || decodeCursorToken(t, second.NextCursor).ID != 20 {
		t.Fatalf("second cursor = %+v", decodeCursorToken(t, second.NextCursor))
	}
	third, err := resumed(context.Background(), second.NextCursor, 3)
	if err != nil || len(third.Items) != 2 || third.HasMore {
		t.Fatalf("third = %+v, err: %v", third, err)
	}
	if q.limits[0] != 2 || q.limits[1] != 2 || q.limits[2] != 5 {
		t.Fatalf("query limits = %v, want [2 2 5]", q.limits)
	}
}

func TestQueueBudgetLastPageAndExactCap(t *testing.T) {
	t.Parallel()

	one := SnapshotQueueFetcher(&fakeSnapshots{rows: []storage.SnapshotRow{snapshotPorts(8, 3306, 3307, 3308)}},
		SwitchQueueOptions{Page: PageOptions{All: true, Limit: 1}})
	over, err := one(context.Background(), "", 2)
	if err != nil || len(over.Items) != 2 || !over.HasMore {
		t.Fatalf("overshoot = %+v, err: %v", over, err)
	}
	rest, err := one(context.Background(), over.NextCursor, 2)
	if err != nil || len(rest.Items) != 1 || rest.Items[0].Port != 3308 || rest.HasMore {
		t.Fatalf("rest = %+v, err: %v", rest, err)
	}

	exact := SnapshotQueueFetcher(&fakeSnapshots{rows: []storage.SnapshotRow{snapshotPorts(8, 3306, 3307)}},
		SwitchQueueOptions{Page: PageOptions{All: true, Limit: 1}})
	done, err := exact(context.Background(), "", 2)
	if err != nil || len(done.Items) != 2 || done.HasMore {
		t.Fatalf("exact cap = %+v, err: %v", done, err)
	}

	more := SnapshotQueueFetcher(&fakeSnapshots{rows: []storage.SnapshotRow{
		snapshotPorts(8, 3306), snapshotPorts(7, 3307),
	}}, SwitchQueueOptions{Page: PageOptions{All: true, Limit: 1}})
	page1, err := more(context.Background(), "", 1)
	if err != nil || len(page1.Items) != 1 || !page1.HasMore || decodeCursorToken(t, page1.NextCursor).PageSize != 0 {
		t.Fatalf("exact page with more = %+v, err: %v", page1, err)
	}
}

func TestQueueBudgetRepeatedTruncationAndEmptyPage(t *testing.T) {
	t.Parallel()

	q := &fakeSnapshots{rows: []storage.SnapshotRow{snapshotPorts(9, 3306, 3307, 3308)}}
	fetch := SnapshotQueueFetcher(q, SwitchQueueOptions{Page: PageOptions{All: true, Limit: 1}})
	var got []int
	cursor := ""
	for range 3 {
		res, err := fetch(context.Background(), cursor, 1)
		if err != nil || len(res.Items) != 1 {
			t.Fatalf("res = %+v, err: %v", res, err)
		}
		got = append(got, res.Items[0].Port)
		cursor = res.NextCursor
	}
	if strings.Trim(strings.Join(intsToStrings(got), ","), "") != "3306,3307,3308" {
		t.Fatalf("ports = %v", got)
	}

	filtered := SnapshotQueueFetcher(&fakeSnapshots{rows: []storage.SnapshotRow{
		snapshotPorts(5, 3307), snapshotPorts(4, 3306),
	}}, SwitchQueueOptions{Port: 3306, Page: PageOptions{All: true, Limit: 1}})
	empty, err := filtered(context.Background(), "", 10)
	if err != nil || len(empty.Items) != 0 || !empty.HasMore || decodeCursorToken(t, empty.NextCursor).PageSize != 0 {
		t.Fatalf("empty filtered page = %+v, err: %v", empty, err)
	}
	hit, err := filtered(context.Background(), empty.NextCursor, 10)
	if err != nil || len(hit.Items) != 1 || hit.Items[0].Port != 3306 || hit.HasMore {
		t.Fatalf("hit = %+v, err: %v", hit, err)
	}
}

func TestQueueBudgetRejectsStalePosition(t *testing.T) {
	t.Parallel()

	row := snapshotPorts(6, 3306, 3307)
	q := &fakeSnapshots{rows: []storage.SnapshotRow{row}}
	fetch := SnapshotQueueFetcher(q, SwitchQueueOptions{Page: PageOptions{All: true, Limit: 1}})
	first, err := fetch(context.Background(), "", 1)
	if err != nil || first.NextCursor == "" {
		t.Fatalf("first = %+v, err: %v", first, err)
	}
	q.rows[0].Instances.Data[1].Port = 3308
	res, err := fetch(context.Background(), first.NextCursor, 1)
	if err == nil || !strings.Contains(err.Error(), "not found") || len(res.Items) != 0 {
		t.Fatalf("stale res = %+v, err: %v", res, err)
	}

	items := []adminclient.SwitchQueueItem{queueRow(1, 3306), queueRow(1, 3307)}
	base := page.Cursor{Command: cmdSwitchQueue, Scope: "scope"}
	again, err := finishQueuePage("", base, items, 1, 2, 0, 9, true, false, nil)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := finishQueuePage(again.NextCursor, base, items, 1, 2, 0, 9, true, false, nil); err == nil ||
		!strings.Contains(err.Error(), "no progress") {
		t.Fatalf("no progress err: %v", err)
	}
	if _, _, err := splitQueuePage(items, 1, &queueMark{UID: 1, At: 4, IP: "127.0.0.1", Port: 3306}); err == nil ||
		!strings.Contains(err.Error(), "not found") {
		t.Fatalf("missing mark err: %v", err)
	}
}

func TestAdminQueueBudgetMatchesUntruncated(t *testing.T) {
	t.Parallel()

	rows := func(uid int) []adminclient.SwitchQueueItem {
		return []adminclient.SwitchQueueItem{queueRow(uid, 3306), queueRow(uid, 3307)}
	}
	fullQ := &fakeQueue{total: 3, rows: rows}
	chunkQ := &fakeQueue{total: 3, rows: rows}
	full := SwitchQueueFetcher(fullQ, SwitchQueueOptions{App: 100, Page: PageOptions{All: true, Limit: 10}})
	chunked := SwitchQueueFetcher(chunkQ, SwitchQueueOptions{App: 100, Page: PageOptions{All: true, Limit: 2}})
	if got, want := queueKeys(collectBudget(t, chunked, 3)), queueKeys(collectBudget(t, full, 100)); got != want {
		t.Fatalf("admin chunked = %s, want %s", got, want)
	}

	resumed := SwitchQueueFetcher(chunkQ, SwitchQueueOptions{App: 100, Page: PageOptions{All: true, Limit: 5}})
	first, err := chunked(context.Background(), "", 3)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := resumed(context.Background(), first.NextCursor, 3); err != nil {
		t.Fatal(err)
	}
	if chunkQ.limits[0] != 3 || chunkQ.offsets[1] != 0 || chunkQ.limits[1] != 3 {
		t.Fatalf("admin requests limits %v offsets %v", chunkQ.limits, chunkQ.offsets)
	}
}

func TestAdminQueueBudgetFilteredEmptyWindow(t *testing.T) {
	t.Parallel()

	const window = QueueMaxServerPages * QueueServerPageSize
	q := &fakeQueue{total: window + 1, rows: func(uid int) []adminclient.SwitchQueueItem {
		port := 3307
		if uid == 1 {
			port = 3306
		}

		return []adminclient.SwitchQueueItem{queueRow(uid, port)}
	}}
	fetch := SwitchQueueFetcher(q, SwitchQueueOptions{
		App: 100, Port: 3306, Page: PageOptions{All: true, Limit: 1},
	})
	empty, err := fetch(context.Background(), "", 10)
	if err != nil || len(empty.Items) != 0 || !empty.HasMore {
		t.Fatalf("empty window = %+v, err: %v", empty, err)
	}
	hit, err := fetch(context.Background(), empty.NextCursor, 10)
	if err != nil || len(hit.Items) != 1 || hit.Items[0].Port != 3306 {
		t.Fatalf("hit = %+v, err: %v", hit, err)
	}
}

func TestNonQueueCursorsOmitResumePosition(t *testing.T) {
	t.Parallel()

	status, err := StatusListFetcher(&fakeStatusList{rows: []storage.StatusListRow{
		{DbIp: "127.0.0.1", DbPort: 3306, MachineID: "m-2", UpdatedAt: time.Date(2026, 1, 2, 0, 0, 0, 0, time.UTC)},
		{DbIp: "127.0.0.1", DbPort: 3307, MachineID: "m-1",
			UpdatedAt: time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)},
	}}, StatusOptions{IP: "127.0.0.1"})(context.Background(), "", 1)
	if err != nil {
		t.Fatal(err)
	}
	logs, err := SwitchLogFetcher(&fakeSwitchLogs{total: 2}, SwitchLogOptions{IP: "127.0.0.1"})(
		context.Background(), "", 1)
	if err != nil {
		t.Fatal(err)
	}
	probes, err := ProbeMachineFetcher(&fakeMachines{ids: []string{"m1", "m2"}}, ProbeVersionOptions{List: true},
		time.Now)(context.Background(), "", 1)
	if err != nil {
		t.Fatal(err)
	}
	for _, token := range []string{status.NextCursor, logs.NextCursor, probes.NextCursor} {
		cur := decodeCursorToken(t, token)
		if cur.PageSize != 0 || cur.MarkUID != 0 || cur.MarkAt != 0 || cur.MarkIP != "" || cur.MarkPort != 0 {
			t.Fatalf("cursor = %+v", cur)
		}
	}

	second, err := SwitchLogFetcher(&fakeSwitchLogs{total: 2}, SwitchLogOptions{IP: "127.0.0.1"})(
		context.Background(), logs.NextCursor, 1)
	if err != nil || len(second.Items) != 1 || second.HasMore {
		t.Fatalf("old cursor resume = %+v, err: %v", second, err)
	}
}

func collectBudget(t *testing.T, fetch Fetch[adminclient.SwitchQueueItem], budget int) []adminclient.SwitchQueueItem {
	t.Helper()

	var all []adminclient.SwitchQueueItem
	cursor := ""
	for range 20 {
		res, err := fetch(context.Background(), cursor, budget)
		if err != nil {
			t.Fatalf("fetch failed: %v", err)
		}
		all = append(all, res.Items...)
		if !res.HasMore {
			return all
		}
		if res.NextCursor == "" || res.NextCursor == cursor {
			t.Fatal("resume cursor made no progress")
		}
		cursor = res.NextCursor
	}
	t.Fatal("pagination does not terminate")

	return nil
}

func queueKeys(items []adminclient.SwitchQueueItem) string {
	parts := make([]string, len(items))
	for i, item := range items {
		parts[i] = itemLabel(item)
	}

	return strings.Join(parts, ",")
}

func itemLabel(item adminclient.SwitchQueueItem) string {
	return strings.Join([]string{
		jsonNumber(item.UID), item.IP, jsonNumber(item.Port),
	}, ":")
}

func jsonNumber(v any) string {
	data, _ := json.Marshal(v)

	return string(data)
}

func decodeCursorToken(t *testing.T, token string) page.Cursor {
	t.Helper()

	raw, err := base64.RawURLEncoding.DecodeString(token)
	if err != nil {
		t.Fatalf("decode cursor: %v", err)
	}
	var cur page.Cursor
	if err := json.Unmarshal(raw, &cur); err != nil {
		t.Fatalf("cursor json: %v", err)
	}

	return cur
}

func snapshotPorts(id uint, ports ...int) storage.SnapshotRow {
	start := time.Date(2026, 1, 2, 3, 4, 5, 0, time.UTC)
	row := snapshotRow(id, "127.0.0.1", ports[0], &start)
	for _, port := range ports[1:] {
		row.Instances.Data = append(row.Instances.Data, &hamodel.SwitchingSnapshotInstance{
			IP: "127.0.0.1", Port: port, InstanceRole: "slave", ClusterName: "demo",
		})
	}

	return row
}

func intsToStrings(values []int) []string {
	out := make([]string, len(values))
	for i, v := range values {
		out[i] = jsonNumber(v)
	}

	return out
}
