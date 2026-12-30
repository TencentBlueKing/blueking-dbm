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

package serializer

import (
	"testing"
	"time"

	"dbm-services/common/dbha-v2/pkg/storage/hamodel"

	"github.com/stretchr/testify/require"
)

func TestSnapshotCheckTimePrecedence(t *testing.T) {
	start := time.Date(2026, 1, 2, 7, 0, 0, 0, time.UTC)
	first, last := start.Add(time.Minute), start.Add(2*time.Minute)
	a := &hamodel.DbSwitchingSnapshotLog{ID: 1, StartTime: &start}
	a.SetInstances([]*hamodel.SwitchingSnapshotInstance{
		{IP: "127.0.0.1", Port: 3306, CheckStartTime: &first},
		{IP: "127.0.0.1", Port: 3307},
		{IP: "127.0.0.1", Port: 3308, CheckStartTime: &last},
		{IP: "::1", Port: 3306},
	})
	b := &hamodel.DbSwitchingSnapshotLog{ID: 2, StartTime: &start}
	b.SetInstances([]*hamodel.SwitchingSnapshotInstance{{IP: "127.0.0.1", Port: 3306}})
	rows := SwitchLogInfoListOutput([]*hamodel.DbSwitchingSnapshotLog{a, b})
	require.Len(t, rows, 5)
	for i, want := range []string{"15:01:00", "15:02:00", "15:02:00", "15:00:00", "15:00:00"} {
		require.Equal(t, "2026-01-02T"+want+"+08:00", rows[i].ConfirmCheckTime)
		_, err := time.Parse("2006-01-02T15:04:05-07:00", rows[i].SwitchFinishedTime)
		require.NoError(t, err)
	}
}
