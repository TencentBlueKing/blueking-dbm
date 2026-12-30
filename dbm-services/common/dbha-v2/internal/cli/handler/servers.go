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
	"io"
	"slices"
	"strings"
	"time"

	"dbm-services/common/dbha-v2/internal/cli/adminclient"
	"dbm-services/common/dbha-v2/internal/cli/session"
)

// ServersOptions are the servers command options.
type ServersOptions struct {
	Start  string
	End    string
	Like   string
	Output string
}

var serverTable = Table[adminclient.HaServer]{
	Header: []string{"ROLE", "ID", "IPS", "START_TIME", "UPTIME"},
	Row: func(s adminclient.HaServer) []string {
		return []string{s.Role, s.ID, strings.Join(s.IPs, ","), s.StartTime, s.Uptime}
	},
}

// Validate checks the servers options.
func (o ServersOptions) Validate() error {
	if err := validateTimeRange(o.Start, o.End); err != nil {
		return err
	}

	return validateLike(o.Like)
}

// Servers lists the live HA servers.
func Servers(ctx context.Context, sess *session.Session, out io.Writer, opts ServersOptions) error {
	if err := opts.Validate(); err != nil {
		return err
	}

	client, err := sess.Admin()
	if err != nil {
		return err
	}

	list, err := client.ListHaServers(ctx)
	if err != nil {
		return err
	}

	if opts.Start != "" || opts.End != "" || opts.Like != "" {
		list, err = filterServerList(list, opts)
		if err != nil {
			return err
		}
	}

	if opts.Output == OutputJSON {
		return WriteJSON(out, list)
	}

	return WriteTable(out, serverTable, list.Servers, true)
}

func filterServerList(list *adminclient.HaServerList, opts ServersOptions) (*adminclient.HaServerList, error) {
	startAt, err := parseFilterTime(opts.Start)
	if err != nil {
		return nil, err
	}

	endAt, err := parseFilterTime(opts.End)
	if err != nil {
		return nil, err
	}

	needle := strings.ToLower(opts.Like)
	servers := make([]adminclient.HaServer, 0, len(list.Servers))
	ipSet := map[string]struct{}{}

	for _, s := range list.Servers {
		if !matchServer(s, startAt, endAt, needle) {
			continue
		}

		servers = append(servers, s)
		for _, ip := range s.IPs {
			ipSet[ip] = struct{}{}
		}
	}

	ips := make([]string, 0, len(ipSet))
	for ip := range ipSet {
		ips = append(ips, ip)
	}
	slices.Sort(ips)

	return &adminclient.HaServerList{Servers: servers, IPs: ips}, nil
}

func matchServer(s adminclient.HaServer, startAt, endAt *time.Time, needleLower string) bool {
	if startAt != nil || endAt != nil {
		started, err := time.Parse(time.RFC3339, s.StartTime)
		if err != nil {
			return false
		}

		if (startAt != nil && started.Before(*startAt)) || (endAt != nil && !started.Before(*endAt)) {
			return false
		}
	}

	if needleLower == "" {
		return true
	}

	return containsFold(s.Role, needleLower) || containsFold(s.ID, needleLower) ||
		containsFold(strings.Join(s.IPs, ","), needleLower) || containsFold(s.StartTime, needleLower) ||
		containsFold(s.Uptime, needleLower) || containsFold(s.UpdatedAt, needleLower)
}
