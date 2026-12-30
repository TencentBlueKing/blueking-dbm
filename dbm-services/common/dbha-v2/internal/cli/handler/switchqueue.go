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
	"io"
	"strconv"
	"strings"

	"dbm-services/common/dbha-v2/internal/cli/adminclient"
	"dbm-services/common/dbha-v2/internal/cli/page"
	"dbm-services/common/dbha-v2/internal/cli/session"
)

const (
	cmdSwitchQueue = "switch-queue"

	// QueueServerPageSize is the number of switch records requested per Admin call when filtering.
	QueueServerPageSize = 100
	// QueueMaxServerPages caps the Admin calls made for one filtered page.
	QueueMaxServerPages = 20
)

// SwitchQueueLister is the Admin API used by the switch-queue command.
type SwitchQueueLister interface {
	ListSwitchQueue(ctx context.Context, req adminclient.SwitchLogRequest) ([]adminclient.SwitchQueueItem, error)
}

// SwitchQueueOptions are the switch-queue command options.
type SwitchQueueOptions struct {
	App    int
	AppSet bool
	IP     string
	Port   int
	Start  string
	End    string
	Like   string
	Page   PageOptions
}

type switchQueuePager struct {
	client SwitchQueueLister
	opts   SwitchQueueOptions
	scope  string
}

var switchQueueTable = Table[adminclient.SwitchQueueItem]{
	expanded: true,
	Header: []string{"UID", "APP", "CLUSTER", "IP", "PORT", "ROLE", "STATUS", "START_TIME", "FINISHED_TIME",
		"SWITCH_RESULT"},
	Row: func(i adminclient.SwitchQueueItem) []string {
		return []string{
			strconv.FormatUint(uint64(i.UID), 10), i.App, i.Cluster, i.IP, strconv.Itoa(i.Port), i.DbRole, i.Status,
			i.SwitchStartTime, i.SwitchFinishedTime, Cell(i.SwitchResult),
		}
	},
}

// UseAdmin reports whether the Admin switch queue API can answer these options.
func (o SwitchQueueOptions) UseAdmin() bool {
	return o.App > 0
}

// Validate checks the switch-queue options.
func (o SwitchQueueOptions) Validate() error {
	if err := validateOptionalPort(o.Port); err != nil {
		return err
	}

	if o.App < 0 || (o.AppSet && o.App == 0) {
		return fmt.Errorf("--app must be positive, got: %d", o.App)
	}

	if err := validateTimeRange(o.Start, o.End); err != nil {
		return err
	}

	return validateLike(o.Like)
}

// SwitchQueue lists recent snapshots or the queue of one business.
func SwitchQueue(ctx context.Context, sess *session.Session, out, errOut io.Writer,
	opts SwitchQueueOptions) (PageMeta, error) {
	if err := opts.Validate(); err != nil {
		return PageMeta{}, err
	}

	if !opts.UseAdmin() {
		store, err := sess.Store(ctx)
		if err != nil {
			return PageMeta{}, err
		}

		return RunPaged(ctx, out, errOut, opts.Page, switchQueueTable, SnapshotQueueFetcher(store, opts))
	}

	client, err := sess.Admin()
	if err != nil {
		return PageMeta{}, err
	}

	return RunPaged(ctx, out, errOut, opts.Page, switchQueueTable, SwitchQueueFetcher(client, opts))
}

// SwitchQueueFetcher pages through the switch queue. The cursor stores the Admin offset,
// counted in switch records (snapshots), not in the instance rows they expand to.
func SwitchQueueFetcher(client SwitchQueueLister, opts SwitchQueueOptions) Fetch[adminclient.SwitchQueueItem] {
	pager := &switchQueuePager{
		client: client,
		opts:   opts,
		scope: page.Scope(cmdSwitchQueue, strconv.Itoa(opts.App), opts.IP, strconv.Itoa(opts.Port), opts.Start,
			opts.End, opts.Like),
	}

	return pager.fetch
}

func (p *switchQueuePager) fetch(ctx context.Context, token string, limit int) (queueResult, error) {
	var res queueResult

	cur, err := page.Decode(token, cmdSwitchQueue, p.scope)
	if err != nil {
		return res, err
	}

	pageSize, budget, err := queueWindow(cur, p.opts.Page, limit, true)
	if err != nil {
		return res, err
	}

	base := page.Cursor{Command: cmdSwitchQueue, Scope: p.scope}
	mark := queueMarkFromCursor(cur)
	from := int64(cur.Offset)
	if p.opts.IP == "" && p.opts.Port == 0 && p.opts.Like == "" {
		return p.finishUnfilteredBudget(ctx, token, base, from, pageSize, budget, mark)
	}

	wholeBatch := p.opts.Page.All || cur.PageSize > 0
	items, nextOffset, more, err := p.collectFiltered(ctx, cur.Offset, pageSize, wholeBatch)
	if err != nil {
		return res, err
	}

	return finishQueuePage(token, base, items, budget, pageSize, from, int64(nextOffset), more, true, mark)
}

func (p *switchQueuePager) finishUnfilteredBudget(ctx context.Context, token string, base page.Cursor, from int64,
	pageSize, budget int, mark *queueMark) (queueResult, error) {
	var res page.Result[adminclient.SwitchQueueItem]

	groups, err := p.request(ctx, int(from), pageSize+1)
	if err != nil {
		return res, err
	}
	groups, more := page.Trim(groups, pageSize)

	return finishQueuePage(token, base, flatten(groups), budget, pageSize, from, from+int64(len(groups)), more, true,
		mark)
}

func (p *switchQueuePager) request(ctx context.Context, offset, size int) ([][]adminclient.SwitchQueueItem, error) {
	rows, err := p.client.ListSwitchQueue(ctx, adminclient.SwitchLogRequest{
		QueryArgs: adminclient.QueryArgs{
			App:                strconv.Itoa(p.opts.App),
			SwitchStartTime:    p.opts.Start,
			SwitchFinishedTime: p.opts.End,
		},
		PageArgs: adminclient.PageArgs{Limit: size, Offset: offset},
	})
	if err != nil {
		return nil, err
	}

	return groupByUID(rows), nil
}

// collectFiltered scans Admin pages until limit matching rows are buffered.
// Snapshots without instances are dropped by Admin, so the offset can only be
// advanced by the records actually returned. One matching snapshot may extend past limit.
func (p *switchQueuePager) collectFiltered(ctx context.Context, offset, limit int,
	wholeBatch bool) ([]adminclient.SwitchQueueItem, int, bool, error) {
	var items []adminclient.SwitchQueueItem

	for range QueueMaxServerPages {
		groups, err := p.request(ctx, offset, QueueServerPageSize)
		if err != nil {
			return nil, 0, false, err
		}

		for i, g := range groups {
			matched := matchInstance(g, p.opts.IP, p.opts.Port, p.opts.Like)
			if len(matched) == 0 {
				continue
			}
			// An export consumes the whole server response. Only ordinary pages
			// stop before the next matching group within that response.
			if !wholeBatch && len(items) >= limit {
				return items, offset + i, true, nil
			}
			items = append(items, matched...)
		}

		offset += len(groups)
		if len(groups) < QueueServerPageSize {
			return items, offset, false, nil
		}
		if len(items) >= limit {
			return items, offset, true, nil
		}
	}

	return items, offset, true, nil
}

func groupByUID(rows []adminclient.SwitchQueueItem) [][]adminclient.SwitchQueueItem {
	var groups [][]adminclient.SwitchQueueItem

	for _, r := range rows {
		last := len(groups) - 1
		if last >= 0 && groups[last][0].UID == r.UID {
			groups[last] = append(groups[last], r)
			continue
		}

		groups = append(groups, []adminclient.SwitchQueueItem{r})
	}

	return groups
}

func flatten(groups [][]adminclient.SwitchQueueItem) []adminclient.SwitchQueueItem {
	var out []adminclient.SwitchQueueItem
	for _, g := range groups {
		out = append(out, g...)
	}

	return out
}

func matchInstance(rows []adminclient.SwitchQueueItem, ip string, port int, like string) []adminclient.SwitchQueueItem {
	needle := strings.ToLower(like)
	var out []adminclient.SwitchQueueItem

	for _, r := range rows {
		if ip != "" && r.IP != ip {
			continue
		}

		if port != 0 && r.Port != port {
			continue
		}

		if !matchQueueItemLike(r, needle) {
			continue
		}

		out = append(out, r)
	}

	return out
}

func matchQueueItemLike(item adminclient.SwitchQueueItem, needleLower string) bool {
	if needleLower == "" {
		return true
	}

	texts := []string{
		item.App, item.Cluster, item.IP, item.DbRole, item.Status, item.SwitchStartTime, item.SwitchFinishedTime,
		item.SwitchResult, item.ConfirmCheckTime, item.SlaveIP, item.ConfirmResult, item.Remark, item.DbType,
		strconv.FormatUint(uint64(item.UID), 10), strconv.Itoa(item.Port), strconv.Itoa(item.SlavePort),
		strconv.Itoa(item.IdcID), strconv.Itoa(item.CloudID),
	}
	for _, text := range texts {
		if text != "" && containsFold(text, needleLower) {
			return true
		}
	}

	return false
}
