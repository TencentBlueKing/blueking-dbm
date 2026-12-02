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
	"strings"

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/adminclient"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/session"
)

var serverTable = Table[adminclient.HaServer]{
	Header: []string{"ROLE", "ID", "IPS", "START_TIME", "UPTIME"},
	Row: func(s adminclient.HaServer) []string {
		return []string{s.Role, s.ID, strings.Join(s.IPs, ","), s.StartTime, s.Uptime}
	},
}

// Servers lists the live HA servers.
func Servers(ctx context.Context, sess *session.Session, out io.Writer, output string) error {
	client, err := sess.Admin()
	if err != nil {
		return err
	}

	list, err := client.ListHaServers(ctx)
	if err != nil {
		return err
	}

	if output == OutputJSON {
		return WriteJSON(out, list)
	}

	return WriteTable(out, serverTable, list.Servers, true)
}
