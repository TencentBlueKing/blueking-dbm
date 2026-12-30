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

	"dbm-services/common/dbha-v2/internal/cli/adminclient"
	"dbm-services/common/dbha-v2/internal/cli/page"
	"dbm-services/common/dbha-v2/internal/cli/session"
	"dbm-services/common/dbha-v2/internal/cli/storage"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
)

const cmdSwitchLog = "switch-log"

// SwitchLogSource tells which backend served a switch-log invocation.
type SwitchLogSource string

// SwitchLogQuerier is the storage query used by the switch-log command.
type SwitchLogQuerier interface {
	SwitchLogs(ctx context.Context, f storage.SwitchLogFilter, beforeID int64, limit int) ([]storage.SwitchLogRow,
		error)
	SwitchLogsForSnapshot(ctx context.Context, snapshotID int, f storage.SwitchLogFilter, beforeID int64,
		limit int) ([]storage.SwitchLogRow, error)
}

const (
	// SwitchLogSourceAPI means the Admin switchlogs API (uid, ip and port, with no other filter).
	SwitchLogSourceAPI SwitchLogSource = "api"
	// SwitchLogSourceStorage means a direct query of t_db_switching_log.
	SwitchLogSourceStorage SwitchLogSource = "storage"
)

// switchLogLevels are the level values written to t_db_switching_log.
var switchLogLevels = map[string]struct{}{
	"info": {}, "warn": {}, "error": {}, "fail": {}, "success": {},
}

// SwitchLogOptions are the switch-log command options.
type SwitchLogOptions struct {
	UID         int
	SwID        string
	IP          string
	Port        int
	BkBizID     int
	BkCloudID   *int
	Cluster     string
	ClusterID   int
	Level       string
	ActionScope string
	Start       string
	End         string
	Like        string
	Page        PageOptions
}

type switchLogView struct {
	ID          uint   `json:"id"`
	SwitchID    string `json:"switch_id"`
	BkBizID     int    `json:"bk_biz_id"`
	ClusterName string `json:"cluster_name"`
	DbIP        string `json:"db_ip"`
	DbPort      int    `json:"db_port"`
	Level       string `json:"level"`
	ActionScope string `json:"action_scope"`
	CreatedTime string `json:"created_time"`
	Content     string `json:"content"`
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

var storageSwitchLogTable = Table[switchLogView]{
	Header: []string{"ID", "SWITCH_ID", "BK_BIZ_ID", "CLUSTER", "IP", "PORT", "LEVEL", "ACTION_SCOPE", "CREATED_TIME",
		"CONTENT"},
	Row: func(r switchLogView) []string {
		return []string{
			strconv.FormatUint(uint64(r.ID), 10), r.SwitchID, strconv.Itoa(r.BkBizID), r.ClusterName, r.DbIP,
			strconv.Itoa(r.DbPort), r.Level, r.ActionScope, r.CreatedTime, Cell(r.Content),
		}
	},
}

// Source returns the backend these options select.
// Admin answers only for --uid, --ip and --port with no storage-side filter.
func (o SwitchLogOptions) Source() SwitchLogSource {
	if o.UID > 0 && o.IP != "" && o.Port > 0 && !o.hasStorageFilter() {
		return SwitchLogSourceAPI
	}

	return SwitchLogSourceStorage
}

// hasStorageFilter reports filters the Admin switchlogs API cannot apply.
// Pagination flags are not filters and do not change the route.
func (o SwitchLogOptions) hasStorageFilter() bool {
	return o.SwID != "" || o.BkBizID > 0 || o.BkCloudID != nil || o.Cluster != "" || o.ClusterID > 0 ||
		o.Level != "" || o.ActionScope != "" || o.Start != "" || o.End != "" || o.Like != ""
}

// Validate checks the switch-log options.
func (o SwitchLogOptions) Validate() error {
	if err := validateOptionalPort(o.Port); err != nil {
		return err
	}

	if err := validateUnsetOrPositive("uid", o.UID); err != nil {
		return err
	}

	if err := validateUnsetOrPositive("bk-biz-id", o.BkBizID); err != nil {
		return err
	}

	if err := validateUnsetOrPositive("cluster-id", o.ClusterID); err != nil {
		return err
	}

	if err := validateOptionalCloud(o.BkCloudID); err != nil {
		return err
	}

	if err := validateSwitchLogIdentity(o.UID, o.SwID); err != nil {
		return err
	}

	if err := validateSwitchLogLevel(o.Level); err != nil {
		return err
	}

	if err := validateSwitchLogScope(o.ActionScope); err != nil {
		return err
	}

	if err := validateTimeRange(o.Start, o.End); err != nil {
		return err
	}

	if err := validateLike(o.Like); err != nil {
		return err
	}

	if o.Source() == SwitchLogSourceAPI && (o.Page.Cursor != "" || o.Page.All) {
		return fmt.Errorf("--cursor and --all only apply to the storage query")
	}

	return nil
}

// SwitchLog lists switch logs. Admin is used only for --uid with --ip and --port and no other filter.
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

	return RunPaged(ctx, out, errOut, opts.Page, storageSwitchLogTable, switchLogViewFetcher(SwitchLogFetcher(store,
		opts)))
}

func switchLogViewFetcher(fetch Fetch[storage.SwitchLogRow]) Fetch[switchLogView] {
	return func(ctx context.Context, token string, limit int) (page.Result[switchLogView], error) {
		raw, err := fetch(ctx, token, limit)
		if err != nil {
			return page.Result[switchLogView]{}, err
		}
		out := page.Result[switchLogView]{NextCursor: raw.NextCursor, HasMore: raw.HasMore}
		out.Items = make([]switchLogView, 0, len(raw.Items))
		for _, row := range raw.Items {
			out.Items = append(out.Items, switchLogView{
				ID: row.ID, SwitchID: row.SwitchID, BkBizID: row.BkBizID, ClusterName: row.ClusterName, DbIP: row.DbIP,
				DbPort: row.DbPort, Level: row.Level, ActionScope: row.ActionScope, CreatedTime: FormatTime(row.CreatedTime),
				Content: row.Content,
			})
		}

		return out, nil
	}
}

// SwitchLogFetcher pages through t_db_switching_log by descending id.
func SwitchLogFetcher(q SwitchLogQuerier, opts SwitchLogOptions) Fetch[storage.SwitchLogRow] {
	scope := opts.scope()

	return func(ctx context.Context, token string, limit int) (page.Result[storage.SwitchLogRow], error) {
		var res page.Result[storage.SwitchLogRow]

		cur, err := page.Decode(token, cmdSwitchLog, scope)
		if err != nil {
			return res, err
		}

		filter, err := opts.logFilter()
		if err != nil {
			return res, err
		}

		var rows []storage.SwitchLogRow
		if opts.UID > 0 {
			rows, err = q.SwitchLogsForSnapshot(ctx, opts.UID, filter, cur.ID, limit)
		} else {
			rows, err = q.SwitchLogs(ctx, filter, cur.ID, limit)
		}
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

func switchLogFromAPI(ctx context.Context, sess *session.Session, out io.Writer, opts SwitchLogOptions) error {
	client, err := sess.Admin()
	if err != nil {
		return err
	}

	items, err := client.ListSwitchLogs(ctx, adminclient.SwitchLogRequest{
		QueryArgs: adminclient.QueryArgs{SwID: opts.UID, IP: opts.IP, Port: opts.Port},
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

func (o SwitchLogOptions) scope() string {
	cloud := ""
	if o.BkCloudID != nil {
		cloud = strconv.Itoa(*o.BkCloudID)
	}

	return page.Scope(cmdSwitchLog, o.IP, strconv.Itoa(o.Port), strconv.Itoa(o.BkBizID), cloud, strconv.Itoa(o.UID),
		o.SwID, o.Cluster, strconv.Itoa(o.ClusterID), o.Level, o.ActionScope, o.Start, o.End, o.Like)
}

func (o SwitchLogOptions) logFilter() (storage.SwitchLogFilter, error) {
	start, err := parseFilterTime(o.Start)
	if err != nil {
		return storage.SwitchLogFilter{}, err
	}

	end, err := parseFilterTime(o.End)
	if err != nil {
		return storage.SwitchLogFilter{}, err
	}

	return storage.SwitchLogFilter{
		IP: o.IP, Port: o.Port, BkBizID: o.BkBizID, BkCloudID: o.BkCloudID, SwitchID: o.SwID,
		ClusterName: o.Cluster, ClusterID: o.ClusterID, Level: o.Level, ActionScope: o.ActionScope,
		Start: start, End: end, Like: o.Like,
	}, nil
}

func validateSwitchLogIdentity(uid int, swID string) error {
	if uid > 0 && swID != "" {
		return fmt.Errorf("--uid and --sw-id cannot be used together")
	}

	return nil
}

func validateSwitchLogLevel(level string) error {
	if level == "" {
		return nil
	}

	if _, ok := switchLogLevels[level]; ok {
		return nil
	}

	return fmt.Errorf("--level must be info, warn, error, fail or success, got: %s", sanitizeText(level))
}

func validateSwitchLogScope(scope string) error {
	if scope == "" || hamodel.ActionScopeType(scope).IsKnown() {
		return nil
	}

	return fmt.Errorf("--action-scope must be cluster, host or db_instance, got: %s", sanitizeText(scope))
}

func validateTimeRange(start, end string) error {
	startAt, err := parseFilterTime(start)
	if err != nil {
		return err
	}

	endAt, err := parseFilterTime(end)
	if err != nil {
		return err
	}

	if startAt != nil && endAt != nil && !startAt.Before(*endAt) {
		return fmt.Errorf("--start must be before --end")
	}

	return nil
}
