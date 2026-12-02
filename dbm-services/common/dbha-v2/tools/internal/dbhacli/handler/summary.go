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
	"errors"
	"fmt"
	"io"
	"strconv"
	"strings"
	"time"

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/adminclient"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/session"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/storage"
)

// haServerRoles mirrors discovery.HaServerRoles without linking the etcd client into the CLI.
var haServerRoles = []string{"admin", "analysis", "receiver"}

// SummaryOptions are the summary command options.
type SummaryOptions struct {
	ActiveWithin time.Duration
	SwitchWithin time.Duration
	Output       string
}

// RoleStat counts the live servers of one HA role.
type RoleStat struct {
	Role  string   `json:"role"`
	Count int      `json:"count"`
	IPs   []string `json:"ips"`
}

// SummaryView is the rendered summary. Each section carries its own error so one
// unavailable backend does not hide the others.
type SummaryView struct {
	Servers       []RoleStat           `json:"servers"`
	ServersError  string               `json:"servers_error,omitempty"`
	Reports       []storage.ReportStat `json:"reports"`
	Switches      []storage.SwitchStat `json:"switches"`
	StorageError  string               `json:"storage_error,omitempty"`
	ActiveWithin  string               `json:"active_within"`
	SwitchWithin  string               `json:"switch_within"`
	GeneratedTime string               `json:"generated_time"`
}

var roleTable = Table[RoleStat]{
	Header: []string{"ROLE", "COUNT", "IPS"},
	Row: func(r RoleStat) []string {
		return []string{r.Role, strconv.Itoa(r.Count), Cell(strings.Join(r.IPs, ","))}
	},
}

var reportTable = Table[storage.ReportStat]{
	Header: []string{"DB_TYPE", "TOTAL", "ACTIVE"},
	Row: func(r storage.ReportStat) []string {
		return []string{r.DbTypeName, strconv.FormatInt(r.Total, 10), strconv.FormatInt(r.Active, 10)}
	},
}

var switchStatTable = Table[storage.SwitchStat]{
	Header: []string{"STATUS", "COUNT"},
	Row: func(s storage.SwitchStat) []string {
		return []string{s.Status, strconv.FormatInt(s.Count, 10)}
	},
}

// Validate checks the summary options.
func (o SummaryOptions) Validate() error {
	if o.ActiveWithin <= 0 || o.SwitchWithin <= 0 {
		return fmt.Errorf("--active-within and --switch-within must be positive")
	}

	return nil
}

// Summary shows an overview of HA servers, probe reports and recent switches.
func Summary(ctx context.Context, sess *session.Session, out io.Writer, opts SummaryOptions) error {
	if err := opts.Validate(); err != nil {
		return err
	}

	now := time.Now()
	view := SummaryView{
		Servers:       []RoleStat{},
		Reports:       []storage.ReportStat{},
		Switches:      []storage.SwitchStat{},
		ActiveWithin:  opts.ActiveWithin.String(),
		SwitchWithin:  opts.SwitchWithin.String(),
		GeneratedTime: FormatTime(now),
	}

	var errs []error

	if list, err := listServers(ctx, sess); err != nil {
		view.ServersError = err.Error()
		errs = append(errs, err)
	} else {
		view.Servers = RoleStats(list)
	}

	if stats, err := storageSummary(ctx, sess, opts, now); err != nil {
		view.StorageError = err.Error()
		errs = append(errs, err)
	} else {
		if stats.Reports != nil {
			view.Reports = stats.Reports
		}
		if stats.Switches != nil {
			view.Switches = stats.Switches
		}
	}

	if opts.Output == OutputJSON {
		if err := WriteJSON(out, view); err != nil {
			return err
		}
	} else if err := writeSummaryTable(out, view); err != nil {
		return err
	}

	if len(errs) > 0 {
		return fmt.Errorf("summary incomplete, errmsg: %s", errors.Join(errs...))
	}

	return nil
}

func listServers(ctx context.Context, sess *session.Session) (*adminclient.HaServerList, error) {
	client, err := sess.Admin()
	if err != nil {
		return nil, err
	}

	return client.ListHaServers(ctx)
}

func storageSummary(ctx context.Context, sess *session.Session, opts SummaryOptions,
	now time.Time) (*storage.SummaryStats, error) {
	store, err := sess.Store(ctx)
	if err != nil {
		return nil, err
	}

	return store.Summary(ctx, storage.SummaryFilter{
		ActiveWithin: opts.ActiveWithin, SwitchWithin: opts.SwitchWithin, Now: now,
	})
}

// RoleStats groups servers by role in admin, analysis, receiver order; roles with no
// live server are kept with a zero count.
func RoleStats(list *adminclient.HaServerList) []RoleStat {
	roles := haServerRoles
	stats := make([]RoleStat, 0, len(roles))
	index := make(map[string]int, len(roles))

	for _, role := range roles {
		index[role] = len(stats)
		stats = append(stats, RoleStat{Role: role, IPs: []string{}})
	}

	for _, s := range list.Servers {
		i, ok := index[s.Role]
		if !ok {
			index[s.Role] = len(stats)
			i = len(stats)
			stats = append(stats, RoleStat{Role: s.Role, IPs: []string{}})
		}

		stats[i].Count++
		stats[i].IPs = append(stats[i].IPs, s.IPs...)
	}

	return stats
}

func writeSummaryTable(out io.Writer, v SummaryView) error {
	sections := []struct {
		title string
		err   string
		write func() error
	}{
		{"HA servers", v.ServersError, func() error { return WriteTable(out, roleTable, v.Servers, true) }},
		{fmt.Sprintf("Probe reports (active within %s)", v.ActiveWithin), v.StorageError,
			func() error { return WriteTable(out, reportTable, v.Reports, true) }},
		{fmt.Sprintf("Switches (within %s, notify excluded)", v.SwitchWithin), v.StorageError,
			func() error { return WriteTable(out, switchStatTable, v.Switches, true) }},
	}

	for i, s := range sections {
		if i > 0 {
			if _, err := fmt.Fprintln(out); err != nil {
				return writeErr(err)
			}
		}

		if _, err := fmt.Fprintf(out, "== %s ==\n", s.title); err != nil {
			return writeErr(err)
		}

		if s.err != "" {
			if _, err := fmt.Fprintf(out, "unavailable, errmsg: %s\n", s.err); err != nil {
				return writeErr(err)
			}
			continue
		}

		if err := s.write(); err != nil {
			return err
		}
	}

	return nil
}
