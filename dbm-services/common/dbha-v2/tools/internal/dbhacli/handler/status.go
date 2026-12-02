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

	"dbm-services/common/dbha-v2/pkg/storage/haprobe"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/session"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/storage"
)

// StatusOptions are the status command options.
type StatusOptions struct {
	BkCloudID   int
	IP          string
	Port        int
	HarvestType string
	Raw         bool
	Output      string
}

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
	Header: []string{"HARVEST_TYPE", "MACHINE_ID", "DB_TYPE", "ROLE", "REPORT_TIME", "PROBE_VERSION", "EVENTS",
		"UPDATED_AT"},
	Row: func(v StatusView) []string {
		version := ""
		if v.Probe != nil {
			version = v.Probe.Version
		}

		return []string{
			v.HarvestType, v.MachineID, v.DbTypeName, v.InstanceRole, v.ReportTime, version,
			strconv.Itoa(len(v.Events)), v.UpdatedAt,
		}
	},
}

// Validate checks the status options.
func (o StatusOptions) Validate() error {
	if o.IP == "" || o.Port <= 0 {
		return fmt.Errorf("--ip and --port are required")
	}

	return nil
}

// Status shows the latest probe report of each harvest type for one instance.
func Status(ctx context.Context, sess *session.Session, out io.Writer, opts StatusOptions) error {
	if err := opts.Validate(); err != nil {
		return err
	}

	store, err := sess.Store(ctx)
	if err != nil {
		return err
	}

	rows, err := store.InstanceStatus(ctx, storage.StatusFilter{
		BkCloudID: opts.BkCloudID, IP: opts.IP, Port: opts.Port, HarvestType: opts.HarvestType, Raw: opts.Raw,
	})
	if err != nil {
		return err
	}

	views := make([]StatusView, 0, len(rows))
	for _, r := range rows {
		views = append(views, NewStatusView(r))
	}

	if opts.Output == OutputJSON {
		return WriteJSON(out, views)
	}

	if len(views) == 0 {
		_, err := fmt.Fprintf(out, "no status found, bk_cloud_id: %d, ip: %s, port: %d\n",
			opts.BkCloudID, opts.IP, opts.Port)
		return err
	}

	return WriteTable(out, statusTable, views, true)
}

// NewStatusView converts a storage row into its rendered form.
func NewStatusView(r storage.StatusRow) StatusView {
	v := StatusView{
		StatusRow:  r,
		ReportTime: FormatUnix(r.ReportTimestamp),
		UpdatedAt:  FormatTime(r.UpdatedAt),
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
