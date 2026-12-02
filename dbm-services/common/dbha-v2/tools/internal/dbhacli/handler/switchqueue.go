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
	"time"

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/adminclient"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/page"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/session"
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
	App   int
	IP    string
	Port  int
	Start string
	End   string
	Page  PageOptions
}

var switchQueueTable = Table[adminclient.SwitchQueueItem]{
	Header: []string{"UID", "APP", "CLUSTER", "IP", "PORT", "ROLE", "STATUS", "START_TIME", "FINISHED_TIME",
		"SWITCH_RESULT"},
	Row: func(i adminclient.SwitchQueueItem) []string {
		return []string{
			strconv.FormatUint(uint64(i.UID), 10), i.App, i.Cluster, i.IP, strconv.Itoa(i.Port), i.DbRole, i.Status,
			i.SwitchStartTime, i.SwitchFinishedTime, Cell(i.SwitchResult),
		}
	},
}

// Validate checks the switch-queue options.
func (o SwitchQueueOptions) Validate() error {
	if o.App <= 0 {
		return fmt.Errorf("--app is required and must be a positive bk_biz_id")
	}

	for _, v := range []string{o.Start, o.End} {
		if v == "" {
			continue
		}

		if _, err := time.Parse(time.RFC3339, v); err != nil {
			return fmt.Errorf("invalid time, must be RFC3339 (e.g. 2026-01-02T15:04:05+08:00), got: %s", v)
		}
	}

	return nil
}

// SwitchQueue lists the switch queue of one business.
func SwitchQueue(ctx context.Context, sess *session.Session, out, errOut io.Writer,
	opts SwitchQueueOptions) (PageMeta, error) {
	if err := opts.Validate(); err != nil {
		return PageMeta{}, err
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
	scope := page.Scope(cmdSwitchQueue, strconv.Itoa(opts.App), opts.IP, strconv.Itoa(opts.Port), opts.Start,
		opts.End)

	return func(ctx context.Context, token string, limit int) (page.Result[adminclient.SwitchQueueItem], error) {
		var res page.Result[adminclient.SwitchQueueItem]

		cur, err := page.Decode(token, cmdSwitchQueue, scope)
		if err != nil {
			return res, err
		}

		request := func(offset, size int) ([][]adminclient.SwitchQueueItem, error) {
			rows, err := client.ListSwitchQueue(ctx, adminclient.SwitchLogRequest{
				QueryArgs: adminclient.QueryArgs{
					App:                strconv.Itoa(opts.App),
					SwitchStartTime:    opts.Start,
					SwitchFinishedTime: opts.End,
				},
				PageArgs: adminclient.PageArgs{Limit: size, Offset: offset},
			})
			if err != nil {
				return nil, err
			}

			return groupByUID(rows), nil
		}

		next := func(offset int) string {
			return page.Encode(page.Cursor{Command: cmdSwitchQueue, Scope: scope, Offset: offset})
		}

		offset := cur.Offset

		if opts.IP == "" && opts.Port == 0 {
			groups, err := request(offset, limit+1)
			if err != nil {
				return res, err
			}

			groups, res.HasMore = page.Trim(groups, limit)
			res.Items = flatten(groups)
			if res.HasMore {
				res.NextCursor = next(offset + len(groups))
			}

			return res, nil
		}

		// Snapshots without instances are dropped by Admin, so the offset can only be
		// advanced by the records actually returned.
		for range QueueMaxServerPages {
			groups, err := request(offset, QueueServerPageSize)
			if err != nil {
				return res, err
			}

			for i, g := range groups {
				matched := matchInstance(g, opts.IP, opts.Port)
				if len(matched) == 0 {
					continue
				}

				if len(res.Items) >= limit {
					res.HasMore = true
					res.NextCursor = next(offset + i)

					return res, nil
				}

				res.Items = append(res.Items, matched...)
			}

			offset += len(groups)

			if len(groups) < QueueServerPageSize {
				return res, nil
			}

			if len(res.Items) >= limit {
				break
			}
		}

		res.HasMore = true
		res.NextCursor = next(offset)

		return res, nil
	}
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

func matchInstance(rows []adminclient.SwitchQueueItem, ip string, port int) []adminclient.SwitchQueueItem {
	var out []adminclient.SwitchQueueItem

	for _, r := range rows {
		if ip != "" && r.IP != ip {
			continue
		}

		if port != 0 && r.Port != port {
			continue
		}

		out = append(out, r)
	}

	return out
}
