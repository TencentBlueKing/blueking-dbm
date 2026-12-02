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

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/adminclient"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/page"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/session"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/storage"
)

const cmdSwitchLog = "switch-log"

// SwitchLogSource tells which backend served a switch-log invocation.
type SwitchLogSource string

const (
	// SwitchLogSourceAPI means the Admin switchlogs API (sw_id given).
	SwitchLogSourceAPI SwitchLogSource = "api"
	// SwitchLogSourceStorage means a direct query of t_db_switching_log (instance only).
	SwitchLogSourceStorage SwitchLogSource = "storage"
)

// SwitchLogOptions are the switch-log command options.
type SwitchLogOptions struct {
	SwID      int
	IP        string
	Port      int
	BkBizID   int
	BkCloudID *int
	Page      PageOptions
}

var apiSwitchLogTable = Table[adminclient.SwitchLogItem]{
	Header: []string{"SW_ID", "UID", "IP", "PORT", "RESULT", "DATETIME", "COMMENT"},
	Row: func(i adminclient.SwitchLogItem) []string {
		return []string{
			strconv.Itoa(i.SwID), strconv.FormatUint(uint64(i.UID), 10), i.IP, strconv.Itoa(i.Port), i.Result,
			i.Datetime, Cell(i.Comment),
		}
	},
}

var storageSwitchLogTable = Table[storage.SwitchLogRow]{
	Header: []string{"ID", "SWITCH_ID", "BK_BIZ_ID", "CLUSTER", "IP", "PORT", "LEVEL", "CREATED_TIME", "CONTENT"},
	Row: func(r storage.SwitchLogRow) []string {
		return []string{
			strconv.FormatUint(uint64(r.ID), 10), r.SwitchID, strconv.Itoa(r.BkBizID), r.ClusterName, r.DbIP,
			strconv.Itoa(r.DbPort), r.Level, FormatTime(r.CreatedTime), Cell(r.Content),
		}
	},
}

// Source returns the backend these options select.
func (o SwitchLogOptions) Source() SwitchLogSource {
	if o.SwID > 0 {
		return SwitchLogSourceAPI
	}

	return SwitchLogSourceStorage
}

// Validate checks the switch-log options.
func (o SwitchLogOptions) Validate() error {
	if o.IP == "" || o.Port <= 0 {
		return fmt.Errorf("--ip and --port are required")
	}

	if o.SwID < 0 {
		return fmt.Errorf("--sw-id must be positive, got: %d", o.SwID)
	}

	if o.Source() == SwitchLogSourceAPI && (o.Page.Cursor != "" || o.Page.All) {
		return fmt.Errorf("--cursor and --all only apply without --sw-id")
	}

	return nil
}

// SwitchLog shows the switch log of one instance, via the Admin API when sw_id is given
// and via the storage otherwise.
func SwitchLog(ctx context.Context, sess *session.Session, out, errOut io.Writer,
	opts SwitchLogOptions) (PageMeta, error) {
	if err := opts.Validate(); err != nil {
		return PageMeta{}, err
	}

	if opts.Source() == SwitchLogSourceAPI {
		return PageMeta{}, switchLogFromAPI(ctx, sess, out, opts)
	}

	store, err := sess.Store(ctx)
	if err != nil {
		return PageMeta{}, err
	}

	return RunPaged(ctx, out, errOut, opts.Page, storageSwitchLogTable, SwitchLogFetcher(store, opts))
}

func switchLogFromAPI(ctx context.Context, sess *session.Session, out io.Writer, opts SwitchLogOptions) error {
	client, err := sess.Admin()
	if err != nil {
		return err
	}

	items, err := client.ListSwitchLogs(ctx, adminclient.SwitchLogRequest{
		QueryArgs: adminclient.QueryArgs{SwID: opts.SwID, IP: opts.IP, Port: opts.Port},
	})
	if err != nil {
		return err
	}

	if items == nil {
		items = []adminclient.SwitchLogItem{}
	}

	if opts.Page.Output == OutputJSON {
		return WriteJSON(out, items)
	}

	return WriteTable(out, apiSwitchLogTable, items, true)
}

// SwitchLogQuerier is the storage query used by the switch-log command.
type SwitchLogQuerier interface {
	SwitchLogs(ctx context.Context, f storage.SwitchLogFilter, beforeID int64, limit int) ([]storage.SwitchLogRow,
		error)
}

// SwitchLogFetcher pages through t_db_switching_log by descending id.
func SwitchLogFetcher(q SwitchLogQuerier, opts SwitchLogOptions) Fetch[storage.SwitchLogRow] {
	cloud := ""
	if opts.BkCloudID != nil {
		cloud = strconv.Itoa(*opts.BkCloudID)
	}

	scope := page.Scope(cmdSwitchLog, opts.IP, strconv.Itoa(opts.Port), strconv.Itoa(opts.BkBizID), cloud)
	filter := storage.SwitchLogFilter{IP: opts.IP, Port: opts.Port, BkBizID: opts.BkBizID, BkCloudID: opts.BkCloudID}

	return func(ctx context.Context, token string, limit int) (page.Result[storage.SwitchLogRow], error) {
		var res page.Result[storage.SwitchLogRow]

		cur, err := page.Decode(token, cmdSwitchLog, scope)
		if err != nil {
			return res, err
		}

		rows, err := q.SwitchLogs(ctx, filter, cur.ID, limit)
		if err != nil {
			return res, err
		}

		res.Items, res.HasMore = page.Trim(rows, limit)
		if res.HasMore {
			last := res.Items[len(res.Items)-1]
			res.NextCursor = page.Encode(page.Cursor{Command: cmdSwitchLog, Scope: scope, ID: int64(last.ID)})
		}

		return res, nil
	}
}
