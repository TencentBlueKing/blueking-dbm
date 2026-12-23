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
	"encoding/json"
	"fmt"
	"strconv"
	"time"

	"dbm-services/common/dbha-v2/internal/cli/page"
	"dbm-services/common/dbha-v2/internal/cli/storage"
)

const statusTimeLayout = time.RFC3339Nano

const cmdStatus = "status"

// StatusLister pages t_dbha_status without the large JSON columns.
type StatusLister interface {
	StatusList(ctx context.Context, f storage.StatusFilter, key *storage.StatusListKey,
		limit int) ([]storage.StatusListRow, error)
}

// StatusListView is one recent status row, including the instance address.
type StatusListView struct {
	BkCloudID   int    `json:"bk_cloud_id"`
	IP          string `json:"ip"`
	Port        int    `json:"port"`
	HarvestType string `json:"harvest_type"`
	DbType      string `json:"db_type"`
	Role        string `json:"role"`
	ReportTime  string `json:"report_time"`
	UpdatedAt   string `json:"updated_at"`
}

type statusCursorKey struct {
	UpdatedAt   string `json:"u"`
	MachineID   string `json:"m"`
	BkCloudID   int    `json:"c"`
	IP          string `json:"i"`
	Port        int    `json:"p"`
	HarvestType string `json:"h"`
}

var statusListTable = Table[StatusListView]{
	Header: []string{"BK_CLOUD_ID", "IP", "PORT", "HARVEST_TYPE", "DB_TYPE", "ROLE", "REPORT_TIME", "UPDATED_AT"},
	Row: func(v StatusListView) []string {
		return []string{
			strconv.Itoa(v.BkCloudID), v.IP, strconv.Itoa(v.Port), v.HarvestType, v.DbType, v.Role, v.ReportTime,
			v.UpdatedAt,
		}
	},
}

// StatusListFetcher pages recent status rows by updated_at descending.
func StatusListFetcher(q StatusLister, opts StatusOptions) Fetch[StatusListView] {
	cloud := ""
	if opts.BkCloudID != nil {
		cloud = strconv.Itoa(*opts.BkCloudID)
	}

	scope := page.Scope(cmdStatus, opts.IP, strconv.Itoa(opts.Port), cloud, opts.HarvestType, opts.Start, opts.End,
		opts.Like)

	return func(ctx context.Context, token string, limit int) (page.Result[StatusListView], error) {
		return fetchStatusList(ctx, q, opts, scope, token, limit)
	}
}

func fetchStatusList(ctx context.Context, q StatusLister, opts StatusOptions, scope, token string,
	limit int) (page.Result[StatusListView], error) {
	var res page.Result[StatusListView]

	cur, err := page.Decode(token, cmdStatus, scope)
	if err != nil {
		return res, err
	}

	key, err := decodeStatusKey(cur.Key)
	if err != nil {
		return res, err
	}

	filter, err := opts.statusFilter(false)
	if err != nil {
		return res, err
	}

	rows, err := q.StatusList(ctx, filter, key, limit)
	if err != nil {
		return res, err
	}

	rows, res.HasMore = page.Trim(rows, limit)
	res.Items = statusListViews(rows)
	if res.HasMore {
		last := rows[len(rows)-1]
		res.NextCursor = page.Encode(page.Cursor{Command: cmdStatus, Scope: scope, Key: encodeStatusKey(last)})
	}

	return res, nil
}

func statusListViews(rows []storage.StatusListRow) []StatusListView {
	views := make([]StatusListView, 0, len(rows))
	for _, r := range rows {
		views = append(views, StatusListView{
			BkCloudID: r.BkCloudID, IP: r.DbIp, Port: r.DbPort, HarvestType: r.HarvestType, DbType: r.DbTypeName,
			Role: r.InstanceRole, ReportTime: FormatUnix(r.ReportTimestamp),
			UpdatedAt: FormatUnix(r.ReportTimestamp),
		})
	}

	return views
}

func encodeStatusKey(r storage.StatusListRow) string {
	data, err := json.Marshal(statusCursorKey{
		UpdatedAt: r.UpdatedAt.Format(statusTimeLayout), MachineID: r.MachineID, BkCloudID: r.BkCloudID, IP: r.DbIp,
		Port: r.DbPort, HarvestType: r.HarvestType,
	})
	if err != nil {
		return ""
	}

	return string(data)
}

func decodeStatusKey(raw string) (*storage.StatusListKey, error) {
	if raw == "" {
		return nil, nil
	}

	var key statusCursorKey
	if err := json.Unmarshal([]byte(raw), &key); err != nil {
		return nil, fmt.Errorf("invalid cursor")
	}

	updatedAt, err := time.Parse(statusTimeLayout, key.UpdatedAt)
	if err != nil {
		return nil, fmt.Errorf("invalid cursor")
	}

	return &storage.StatusListKey{
		UpdatedAt: updatedAt, MachineID: key.MachineID, BkCloudID: key.BkCloudID, IP: key.IP, Port: key.Port,
		HarvestType: key.HarvestType,
	}, nil
}
