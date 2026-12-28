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
	"encoding/binary"
	"encoding/hex"
	"fmt"
	"net/netip"
	"strconv"
	"time"

	"dbm-services/common/dbha-v2/internal/cli/page"
	"dbm-services/common/dbha-v2/internal/cli/storage"
)

const (
	cmdStatus = "status"

	statusKeyVersion byte = 1

	statusFlagNano    byte = 1 << 0
	statusHarvestMask byte = 0x06
	statusHarvestDef  byte = 1 << 1
	statusHarvestHB   byte = 2 << 1
	statusIPMask      byte = 0x18
	statusIPV4        byte = 1 << 3
	statusIPV6        byte = 2 << 3
	statusFlagMidHex  byte = 1 << 5
)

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
	var flags byte
	nano := r.UpdatedAt.Nanosecond()
	if nano != 0 {
		flags |= statusFlagNano
	}

	switch r.HarvestType {
	case "default":
		flags |= statusHarvestDef
	case "heartbeat":
		flags |= statusHarvestHB
	}

	var ipBytes []byte
	addr, err := netip.ParseAddr(r.DbIp)
	if err == nil && addr.Zone() == "" && addr.String() == r.DbIp {
		if addr.Is4() {
			b := addr.As4()
			flags |= statusIPV4
			ipBytes = b[:]
		} else if addr.Is6() {
			b := addr.As16()
			flags |= statusIPV6
			ipBytes = b[:]
		}
	}

	midBytes := []byte(r.MachineID)
	if raw, ok := decodeLowerHexString(r.MachineID); ok {
		flags |= statusFlagMidHex
		midBytes = raw
	}

	buf := make([]byte, 0, 48)
	buf = append(buf, statusKeyVersion, flags)
	buf = binary.AppendVarint(buf, r.UpdatedAt.Unix())
	if nano != 0 {
		buf = binary.AppendUvarint(buf, uint64(nano))
	}
	buf = binary.AppendVarint(buf, int64(r.BkCloudID))
	buf = binary.AppendVarint(buf, int64(r.DbPort))

	if ipBytes != nil {
		buf = append(buf, ipBytes...)
	} else {
		buf = binary.AppendUvarint(buf, uint64(len(r.DbIp)))
		buf = append(buf, r.DbIp...)
	}

	if flags&statusHarvestMask == 0 {
		buf = binary.AppendUvarint(buf, uint64(len(r.HarvestType)))
		buf = append(buf, r.HarvestType...)
	}

	buf = binary.AppendUvarint(buf, uint64(len(midBytes)))
	buf = append(buf, midBytes...)

	return string(buf)
}

func decodeStatusKey(raw string) (*storage.StatusListKey, error) {
	if raw == "" {
		return nil, nil
	}

	data := []byte(raw)
	if len(data) < 2 || data[0] != statusKeyVersion {
		return nil, fmt.Errorf("invalid cursor")
	}

	flags := data[1]
	if flags&^(statusFlagNano|statusHarvestMask|statusIPMask|statusFlagMidHex) != 0 {
		return nil, fmt.Errorf("invalid cursor")
	}

	pos := 2
	sec, n := binary.Varint(data[pos:])
	if n <= 0 {
		return nil, fmt.Errorf("invalid cursor")
	}
	pos += n

	var nano uint64
	if flags&statusFlagNano != 0 {
		nano, n = binary.Uvarint(data[pos:])
		if n <= 0 || nano >= uint64(time.Second) {
			return nil, fmt.Errorf("invalid cursor")
		}
		pos += n
	}

	cloud, n := binary.Varint(data[pos:])
	if n <= 0 {
		return nil, fmt.Errorf("invalid cursor")
	}
	pos += n

	port, n := binary.Varint(data[pos:])
	if n <= 0 {
		return nil, fmt.Errorf("invalid cursor")
	}
	pos += n

	var ip string
	switch flags & statusIPMask {
	case statusIPV4:
		if len(data)-pos < 4 {
			return nil, fmt.Errorf("invalid cursor")
		}
		ip = netip.AddrFrom4([4]byte(data[pos : pos+4])).String()
		pos += 4
	case statusIPV6:
		if len(data)-pos < 16 {
			return nil, fmt.Errorf("invalid cursor")
		}
		ip = netip.AddrFrom16([16]byte(data[pos : pos+16])).String()
		pos += 16
	case 0:
		ipLen, n := binary.Uvarint(data[pos:])
		if n <= 0 || ipLen > uint64(len(data)-pos-n) {
			return nil, fmt.Errorf("invalid cursor")
		}
		pos += n
		ip = string(data[pos : pos+int(ipLen)])
		pos += int(ipLen)
	default:
		return nil, fmt.Errorf("invalid cursor")
	}

	var harvestType string
	switch flags & statusHarvestMask {
	case statusHarvestDef:
		harvestType = "default"
	case statusHarvestHB:
		harvestType = "heartbeat"
	case 0:
		hLen, n := binary.Uvarint(data[pos:])
		if n <= 0 || hLen > uint64(len(data)-pos-n) {
			return nil, fmt.Errorf("invalid cursor")
		}
		pos += n
		harvestType = string(data[pos : pos+int(hLen)])
		pos += int(hLen)
	default:
		return nil, fmt.Errorf("invalid cursor")
	}

	midLen, n := binary.Uvarint(data[pos:])
	if n <= 0 || midLen > uint64(len(data)-pos-n) {
		return nil, fmt.Errorf("invalid cursor")
	}
	pos += n
	midRaw := data[pos : pos+int(midLen)]
	pos += int(midLen)

	if pos != len(data) {
		return nil, fmt.Errorf("invalid cursor")
	}

	machineID := string(midRaw)
	if flags&statusFlagMidHex != 0 {
		machineID = hex.EncodeToString(midRaw)
	}

	return &storage.StatusListKey{
		UpdatedAt: time.Unix(sec, int64(nano)).UTC(), MachineID: machineID, BkCloudID: int(cloud), IP: ip,
		Port: int(port), HarvestType: harvestType,
	}, nil
}

func decodeLowerHexString(s string) ([]byte, bool) {
	if len(s) < 16 || len(s)%2 != 0 {
		return nil, false
	}
	for i := range len(s) {
		b := s[i]
		if (b < '0' || b > '9') && (b < 'a' || b > 'f') {
			return nil, false
		}
	}
	raw, err := hex.DecodeString(s)
	if err != nil {
		return nil, false
	}

	return raw, true
}
