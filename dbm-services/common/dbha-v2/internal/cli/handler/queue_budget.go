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
	"fmt"

	"dbm-services/common/dbha-v2/internal/cli/adminclient"
	"dbm-services/common/dbha-v2/internal/cli/page"
)

// queueMark is the next unemitted instance inside one already fetched switch-queue page.
type queueMark struct {
	UID  uint64
	At   int
	IP   string
	Port int
}

type queueResult = page.Result[adminclient.SwitchQueueItem]

// A zero budget means an ordinary page, including the remainder of a resumed page.
func queueWindow(cur page.Cursor, opts PageOptions, limit int, admin bool) (size, budget int, err error) {
	if cur.Key != "" || (admin && cur.ID != 0) || (!admin && cur.Offset != 0) {
		return 0, 0, fmt.Errorf("invalid cursor for queue source")
	}
	size = limit
	if opts.All {
		if limit < 1 || limit > page.AllMaxRows {
			return 0, 0, fmt.Errorf("invalid queue row budget")
		}
		size, budget = opts.Limit, limit
	}
	if cur.PageSize > 0 {
		size = cur.PageSize
	}
	return size, budget, page.ValidateLimit(size)
}

func splitQueuePage(items []adminclient.SwitchQueueItem, budget int, mark *queueMark) ([]adminclient.SwitchQueueItem,
	*queueMark, error) {
	start := 0
	if mark != nil {
		at, err := findQueueMark(items, *mark)
		if err != nil {
			return nil, nil, err
		}
		start = at
	}
	rest := items[start:]
	if budget == 0 || len(rest) <= budget {
		return rest, nil, nil
	}

	next := rest[budget]
	resume := &queueMark{UID: uint64(next.UID), At: queueGroupIndex(items, start+budget), IP: next.IP, Port: next.Port}
	if next.UID == 0 || next.IP == "" || next.Port <= 0 {
		return nil, nil, fmt.Errorf("missing queue instance identity")
	}
	at, err := findQueueMark(items, *resume)
	if err != nil {
		return nil, nil, err
	}
	if at <= start {
		return nil, nil, fmt.Errorf("switch queue resume cursor made no progress")
	}

	return rest[:budget], resume, nil
}

func findQueueMark(items []adminclient.SwitchQueueItem, mark queueMark) (int, error) {
	first, count := -1, 0
	for i, item := range items {
		if uint64(item.UID) != mark.UID {
			continue
		}
		if first == -1 {
			first = i
		} else if i != first+count {
			return 0, fmt.Errorf("ambiguous switch queue resume position")
		}
		count++
	}
	if mark.At < 0 || mark.At >= count {
		return 0, fmt.Errorf("switch queue resume position was not found")
	}
	item := items[first+mark.At]
	if item.IP != mark.IP || item.Port != mark.Port {
		return 0, fmt.Errorf("switch queue resume position was not found")
	}
	return first + mark.At, nil
}

func queueGroupIndex(items []adminclient.SwitchQueueItem, at int) int {
	uid := items[at].UID
	index := 0
	for i := at - 1; i >= 0 && items[i].UID == uid; i-- {
		index++
	}

	return index
}

func finishQueuePage(token string, base page.Cursor, items []adminclient.SwitchQueueItem, budget, pageSize int,
	from, nextFrom int64, more, admin bool, mark *queueMark) (queueResult, error) {
	var res queueResult

	taken, next, err := splitQueuePage(items, budget, mark)
	if err != nil {
		return res, err
	}
	if next == nil {
		if !more {
			return queueResult{Items: taken}, nil
		}
		if nextFrom <= 0 || (admin && nextFrom <= from) || (!admin && from > 0 && nextFrom >= from) {
			return res, fmt.Errorf("switch queue cursor made no progress")
		}
		from, pageSize = nextFrom, 0
	}

	encoded, err := encodeQueueCursor(queueCursor(base, pageSize, from, admin, next))
	if err != nil {
		return res, err
	}
	if encoded == token {
		return res, fmt.Errorf("switch queue resume cursor made no progress")
	}
	res.Items = taken
	res.HasMore = true
	res.NextCursor = encoded

	return res, nil
}

func queueCursor(base page.Cursor, pageSize int, from int64, admin bool, mark *queueMark) page.Cursor {
	cur := base
	cur.PageSize = pageSize
	if admin {
		cur.Offset = int(from)
		cur.ID = 0
	} else {
		cur.ID = from
		cur.Offset = 0
	}
	if mark == nil {
		return cur
	}

	cur.MarkUID = mark.UID
	cur.MarkAt = mark.At
	cur.MarkIP = mark.IP
	cur.MarkPort = mark.Port

	return cur
}

func encodeQueueCursor(cur page.Cursor) (string, error) {
	token := page.Encode(cur)
	if err := page.CheckToken(token); err != nil {
		return "", err
	}

	return token, nil
}

func queueMarkFromCursor(cur page.Cursor) *queueMark {
	if cur.PageSize <= 0 {
		return nil
	}

	return &queueMark{UID: cur.MarkUID, At: cur.MarkAt, IP: cur.MarkIP, Port: cur.MarkPort}
}
