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
	"io"
	"strconv"
	"unicode"
	"unicode/utf8"

	"dbm-services/common/dbha-v2/internal/cli/session"
	"dbm-services/common/dbha-v2/internal/cli/storage"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"
)

// StatusView is the rendered form of one status row.
type StatusView struct {
	storage.StatusRow
	ReportTime string               `json:"report_time"`
	UpdatedAt  string               `json:"updated_at"`
	Probe      *haprobe.ProbeMetric `json:"probe,omitempty"`
	Events     []*haprobe.DbEvent   `json:"events,omitempty"`
	Host       json.RawMessage      `json:"host,omitempty"`
	Data       json.RawMessage      `json:"data,omitempty"`
}

var statusTable = Table[StatusView]{
	Header: []string{"HARVEST_TYPE", "DB_TYPE", "ROLE", "REPORT_TIME", "PROBE_VERSION", "EVENTS", "UPDATED_AT"},
	Row: func(v StatusView) []string {
		version := ""
		if v.Probe != nil {
			version = v.Probe.Version
		}

		return []string{
			v.HarvestType, v.DbTypeName, v.InstanceRole, v.ReportTime, version, strconv.Itoa(len(v.Events)),
			v.UpdatedAt,
		}
	},
}

// StatusOptions are the status command options.
type StatusOptions struct {
	BkCloudID   *int
	IP          string
	Port        int
	HarvestType string
	Start       string
	End         string
	Like        string
	Raw         bool
	Page        PageOptions
}

// Precise reports whether both ip and port are set, which selects one instance.
func (o StatusOptions) Precise() bool {
	return o.IP != "" && o.Port > 0
}

// Validate checks the status options.
func (o StatusOptions) Validate() error {
	if err := validateOptionalPort(o.Port); err != nil {
		return err
	}

	if err := validateOptionalCloud(o.BkCloudID); err != nil {
		return err
	}

	if err := validateTimeRange(o.Start, o.End); err != nil {
		return err
	}

	if err := validateLike(o.Like); err != nil {
		return err
	}
	if o.HarvestType != "" {
		if !utf8.ValidString(o.HarvestType) {
			return fmt.Errorf("--harvest-type must be valid UTF-8")
		}
		for _, r := range o.HarvestType {
			if unicode.IsControl(r) {
				return fmt.Errorf("--harvest-type must not contain control characters")
			}
		}
	}
	if o.HarvestType != "" && !haprobe.HarvestType(o.HarvestType).IsKnown() {
		return fmt.Errorf("--harvest-type must be default, heartbeat or repldelay, got: %s",
			sanitizeText(o.HarvestType))
	}

	if o.Raw && !o.Precise() {
		return fmt.Errorf("--raw requires both --ip and --port")
	}

	if o.Precise() && (o.Page.Cursor != "" || o.Page.All) {
		return fmt.Errorf("--cursor and --all only apply without both --ip and --port")
	}

	return nil
}

func (o StatusOptions) statusFilter(raw bool) (storage.StatusFilter, error) {
	start, err := parseFilterTime(o.Start)
	if err != nil {
		return storage.StatusFilter{}, err
	}

	end, err := parseFilterTime(o.End)
	if err != nil {
		return storage.StatusFilter{}, err
	}

	return storage.StatusFilter{
		BkCloudID: o.BkCloudID, IP: o.IP, Port: o.Port, HarvestType: o.HarvestType, Start: start, End: end,
		Like: o.Like, Raw: raw,
	}, nil
}

// Status lists recent reports, or the latest row of each cloud and harvest type when both ip and port are set.
func Status(ctx context.Context, sess *session.Session, out, errOut io.Writer, opts StatusOptions) error {
	if err := opts.Validate(); err != nil {
		return err
	}

	store, err := sess.Store(ctx)
	if err != nil {
		return err
	}

	if opts.Precise() {
		return statusInstance(ctx, store, out, opts)
	}

	_, err = RunPaged(ctx, out, errOut, opts.Page, statusListTable, StatusListFetcher(store, opts))

	return err
}

func statusInstance(ctx context.Context, store *storage.Store, out io.Writer, opts StatusOptions) error {
	filter, err := opts.statusFilter(opts.Raw)
	if err != nil {
		return err
	}

	rows, err := store.InstanceStatus(ctx, filter)
	if err != nil {
		return err
	}

	views := make([]StatusView, 0, len(rows))
	for _, r := range rows {
		views = append(views, NewStatusView(r))
	}

	if opts.Page.Output == OutputJSON {
		return WriteJSON(out, views)
	}

	if len(views) == 0 {
		_, err := fmt.Fprintf(out, "no status found, ip: %s, port: %d\n", sanitizeText(opts.IP), opts.Port)
		return err
	}

	return WriteTable(out, statusInstanceTable(opts.BkCloudID != nil), views, true)
}

func statusInstanceTable(cloudSet bool) Table[StatusView] {
	if cloudSet {
		return statusTable
	}

	header := make([]string, 0, len(statusTable.Header)+1)
	header = append(header, "BK_CLOUD_ID")
	header = append(header, statusTable.Header...)
	row := statusTable.Row

	return Table[StatusView]{
		Header: header,
		Row: func(v StatusView) []string {
			return append([]string{strconv.Itoa(v.BkCloudID)}, row(v)...)
		},
	}
}

// NewStatusView converts a storage row into its rendered form.
func NewStatusView(r storage.StatusRow) StatusView {
	v := StatusView{
		StatusRow:  r,
		ReportTime: FormatUnix(r.ReportTimestamp),
		UpdatedAt:  FormatUnix(r.ReportTimestamp),
		Probe:      r.Probe.Data,
		Events:     r.Events.Data,
	}

	if r.Host.Valid {
		v.Host = r.Host.Data
	}

	if r.Value.Valid {
		v.Data = r.Value.Data
	}

	return v
}
