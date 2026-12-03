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

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/page"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/session"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/storage"
)

const cmdProbeVersion = "probe-version"

// ProbeMachineQuerier is the storage query used by probe-version --list.
type ProbeMachineQuerier interface {
	ProbeMachines(ctx context.Context, f storage.ProbeVersionFilter, afterMachineID string,
		limit int) ([]storage.ProbeMachine, error)
}

// ProbeVersionOptions are the probe-version command options.
type ProbeVersionOptions struct {
	BkCloudID    *int
	ActiveWithin time.Duration
	Version      string
	List         bool
	Page         PageOptions
}

var probeVersionTable = Table[storage.ProbeVersionStat]{
	Header: []string{"VERSION", "MACHINES", "INSTANCES", "LAST_REPORT"},
	Row: func(s storage.ProbeVersionStat) []string {
		return []string{
			s.Version, strconv.FormatInt(s.Machines, 10), strconv.FormatInt(s.Instances, 10),
			FormatUnix(s.LastReport),
		}
	},
}

var probeMachineTable = Table[storage.ProbeMachine]{
	Header: []string{"MACHINE_ID", "VERSION", "INSTANCES", "IPS", "LAST_REPORT"},
	Row: func(m storage.ProbeMachine) []string {
		return []string{
			m.MachineID, m.Version, strconv.FormatInt(m.Instances, 10), Cell(m.IPs), FormatUnix(m.LastReport),
		}
	},
}

// Validate checks the probe-version options.
func (o ProbeVersionOptions) Validate() error {
	if o.ActiveWithin < 0 {
		return fmt.Errorf("--active-within must not be negative")
	}

	if !o.List && (o.Page.Cursor != "" || o.Page.All) {
		return fmt.Errorf("--cursor and --all only apply with --list")
	}

	return nil
}

func (o ProbeVersionOptions) filter(now time.Time) storage.ProbeVersionFilter {
	return storage.ProbeVersionFilter{
		BkCloudID: o.BkCloudID, ActiveWithin: o.ActiveWithin, Version: o.Version, Now: now,
	}
}

// ProbeVersion shows the probe versions in use, aggregated by version or listed per probe.
func ProbeVersion(ctx context.Context, sess *session.Session, out, errOut io.Writer,
	opts ProbeVersionOptions) (PageMeta, error) {
	if err := opts.Validate(); err != nil {
		return PageMeta{}, err
	}

	store, err := sess.Store(ctx)
	if err != nil {
		return PageMeta{}, err
	}

	if opts.List {
		return RunPaged(ctx, out, errOut, opts.Page, probeMachineTable, ProbeMachineFetcher(store, opts, time.Now))
	}

	stats, err := store.ProbeVersions(ctx, opts.filter(time.Now()))
	if err != nil {
		return PageMeta{}, err
	}

	if stats == nil {
		stats = []storage.ProbeVersionStat{}
	}

	if opts.Page.Output == OutputJSON {
		return PageMeta{}, WriteJSON(out, stats)
	}

	return PageMeta{}, WriteTable(out, probeVersionTable, stats, true)
}

// ProbeMachineFetcher pages through probes by ascending machine_id.
func ProbeMachineFetcher(q ProbeMachineQuerier, opts ProbeVersionOptions,
	now func() time.Time) Fetch[storage.ProbeMachine] {
	cloud := ""
	if opts.BkCloudID != nil {
		cloud = strconv.Itoa(*opts.BkCloudID)
	}

	scope := page.Scope(cmdProbeVersion, cloud, opts.ActiveWithin.String(), opts.Version)

	return func(ctx context.Context, token string, limit int) (page.Result[storage.ProbeMachine], error) {
		var res page.Result[storage.ProbeMachine]

		cur, err := page.Decode(token, cmdProbeVersion, scope)
		if err != nil {
			return res, err
		}

		rows, err := q.ProbeMachines(ctx, opts.filter(now()), cur.Key, limit)
		if err != nil {
			return res, err
		}

		res.Items, res.HasMore = page.Trim(rows, limit)
		if res.HasMore {
			last := res.Items[len(res.Items)-1]
			res.NextCursor = page.Encode(page.Cursor{Command: cmdProbeVersion, Scope: scope, Key: last.MachineID})
		}

		return res, nil
	}
}
