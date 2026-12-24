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
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"

	"dbm-services/common/dbha-v2/internal/cli/adminclient"
	"dbm-services/common/dbha-v2/internal/cli/page"
	"dbm-services/common/dbha-v2/internal/cli/storage"
	"dbm-services/common/dbha-v2/pkg/haapi/snapshot"
)

const (
	switchSuccessResult = snapshot.SuccessResult

	// FilterTimeExamples lists one value from each accepted RFC3339 shape.
	FilterTimeExamples = "2026-01-02T15:04:05+08:00, 2026-01-02T15:04:05-07:00, 2026-01-02T15:04:05Z, " +
		"2026-01-02T15:04:05.123+08:00, 2026-01-02T15:04:05.123456789Z"
)

var rfc3339Filter = regexp.MustCompile(
	`^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})$`)

// SnapshotLister pages switch snapshots from read-only storage.
type SnapshotLister interface {
	Snapshots(ctx context.Context, f storage.SnapshotListFilter, beforeID int64, limit int) ([]storage.SnapshotRow,
		error)
}

// SnapshotQueueFetcher lists recent switch snapshots and expands each one into instance rows.
// The page size counts snapshots. A snapshot whose instances are filtered out still advances the cursor.
func SnapshotQueueFetcher(q SnapshotLister, opts SwitchQueueOptions) Fetch[adminclient.SwitchQueueItem] {
	scope := page.Scope(cmdSwitchQueue, strconv.Itoa(opts.App), opts.IP, strconv.Itoa(opts.Port), opts.Start, opts.End,
		opts.Like)

	return func(ctx context.Context, token string, limit int) (page.Result[adminclient.SwitchQueueItem], error) {
		return fetchSnapshotQueue(ctx, q, opts, scope, token, limit)
	}
}

func fetchSnapshotQueue(ctx context.Context, q SnapshotLister, opts SwitchQueueOptions, scope, token string,
	limit int) (queueResult, error) {
	var res queueResult

	cur, err := page.Decode(token, cmdSwitchQueue, scope)
	if err != nil {
		return res, err
	}

	filter, err := snapshotListFilter(opts)
	if err != nil {
		return res, err
	}

	pageSize, budget, err := queueWindow(cur, opts.Page, limit, false)
	if err != nil {
		return res, err
	}

	rows, err := q.Snapshots(ctx, filter, cur.ID, pageSize)
	if err != nil {
		return res, err
	}
	rows, more := page.Trim(rows, pageSize)
	nextFrom := cur.ID
	if len(rows) > 0 {
		nextFrom = int64(rows[len(rows)-1].ID)
	}

	base := page.Cursor{Command: cmdSwitchQueue, Scope: scope}

	return finishQueuePage(token, base, expandSnapshots(rows, opts.IP, opts.Port, opts.Like), budget, pageSize, cur.ID,
		nextFrom, more, false, queueMarkFromCursor(cur))
}

func snapshotListFilter(opts SwitchQueueOptions) (storage.SnapshotListFilter, error) {
	var f storage.SnapshotListFilter

	start, err := parseFilterTime(opts.Start)
	if err != nil {
		return f, err
	}

	end, err := parseFilterTime(opts.End)
	if err != nil {
		return f, err
	}

	f.Start, f.End = start, end

	return f, nil
}

func parseFilterTime(v string) (*time.Time, error) {
	if v == "" {
		return nil, nil
	}

	if !rfc3339Filter.MatchString(v) || !rfc3339FieldsInRange(v) {
		return nil, invalidFilterTime(v)
	}

	t, err := time.Parse(time.RFC3339, v)
	if err != nil {
		return nil, invalidFilterTime(v)
	}
	t = t.In(filterLocation)

	return &t, nil
}

func rfc3339FieldsInRange(v string) bool {
	hour, min, sec := atoi2(v[11:13]), atoi2(v[14:16]), atoi2(v[17:19])
	month, day := atoi2(v[5:7]), atoi2(v[8:10])
	if month < 1 || month > 12 || day < 1 || day > 31 || hour > 23 || min > 59 || sec > 59 {
		return false
	}

	if v[len(v)-1] == 'Z' {
		return true
	}

	offset := v[len(v)-6:]

	return atoi2(offset[1:3]) <= 23 && atoi2(offset[4:6]) <= 59
}

func atoi2(v string) int {
	return int(v[0]-'0')*10 + int(v[1]-'0')
}

func invalidFilterTime(v string) error {
	return fmt.Errorf("invalid time, must be RFC3339 (e.g. %s), got: %s", FilterTimeExamples, sanitizeText(v))
}

func expandSnapshots(rows []storage.SnapshotRow, ip string, port int, like string) []adminclient.SwitchQueueItem {
	needle := strings.ToLower(like)
	var items []adminclient.SwitchQueueItem
	checkTimes := make(snapshot.CheckTimes)

	for i := range rows {
		items = append(items, expandSnapshot(&rows[i], ip, port, checkTimes)...)
	}

	checkTimes.Backfill(items)

	return filterQueueLike(items, needle)
}

func filterQueueLike(items []adminclient.SwitchQueueItem, needleLower string) []adminclient.SwitchQueueItem {
	if needleLower == "" {
		return items
	}

	matched := make([]adminclient.SwitchQueueItem, 0, len(items))
	for _, item := range items {
		if matchQueueItemLike(item, needleLower) {
			matched = append(matched, item)
		}
	}

	return matched
}

func expandSnapshot(row *storage.SnapshotRow, ip string, port int, checkTimes snapshot.CheckTimes,
) []adminclient.SwitchQueueItem {
	if !row.Instances.Valid {
		return nil
	}

	fields := snapshot.Fields{
		ID: row.ID, BkBizID: row.BkBizID, BkCloudID: row.BkCloudID,
		Status: row.Status, Reason: row.Reason, Result: row.Result,
		StartTime: formatSnapshotTime(row.StartTime), FinishedTime: formatSnapshotTime(row.FinishedTime),
	}
	// Even an excluded port may supply a missing host check time.
	recordSnapshotCheckTimes(row, checkTimes)
	var out []adminclient.SwitchQueueItem

	for _, inst := range row.Instances.Data {
		if inst == nil || (ip != "" && inst.IP != ip) || (port > 0 && inst.Port != port) {
			continue
		}

		var checkTime string
		if inst.CheckStartTime != nil {
			checkTime = FormatTime(*inst.CheckStartTime)
			checkTimes.Record(row.ID, inst.IP, checkTime)
		}

		out = append(out, fields.Item(inst, checkTime))
	}

	return out
}

func recordSnapshotCheckTimes(row *storage.SnapshotRow, checkTimes snapshot.CheckTimes) {
	for _, inst := range row.Instances.Data {
		if inst == nil || inst.CheckStartTime == nil {
			continue
		}

		checkTimes.Record(row.ID, inst.IP, FormatTime(*inst.CheckStartTime))
	}
}

func validateOptionalPort(port int) error {
	return validateUnsetOrPositive("port", port)
}

func validateUnsetOrPositive(flag string, v int) error {
	if v < 0 {
		return fmt.Errorf("--%s must not be negative, got: %d", flag, v)
	}

	return nil
}

func validateOptionalCloud(cloud *int) error {
	if cloud == nil || *cloud >= 0 {
		return nil
	}

	return fmt.Errorf("--bk-cloud-id must not be negative, got: %d", *cloud)
}

func formatSnapshotTime(t *time.Time) string {
	if t == nil {
		return FormatTime(currentTimeInLocation())
	}

	return FormatTime(*t)
}
