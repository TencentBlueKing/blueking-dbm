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

package snapshot_test

import (
	"context"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/admin/api/open/serializer"
	"dbm-services/common/dbha-v2/internal/cli/handler"
	"dbm-services/common/dbha-v2/internal/cli/storage"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"

	"github.com/stretchr/testify/require"
)

type fixtures []storage.SnapshotRow

func (rows fixtures) Snapshots(context.Context, storage.SnapshotListFilter, int64, int) ([]storage.SnapshotRow, error) {
	return rows, nil
}

func TestAdminAndCLIQueueRows(t *testing.T) {
	loc, err := time.LoadLocation("Asia/Shanghai")
	require.NoError(t, err)
	handler.ConfigureTimeLocation(loc)
	t.Cleanup(func() { handler.ConfigureTimeLocation(time.Local) })

	start := time.Date(2026, 1, 2, 7, 0, 0, 0, time.UTC)
	check, finish := start.Add(time.Minute), start.Add(5*time.Minute)
	log := &hamodel.DbSwitchingSnapshotLog{
		ID: 12, BkBizID: 7, BkCloudID: 3, Status: "failed", Reason: "timeout", Result: "failed to switch",
		StartTime: &start, FinishedTime: &finish,
	}
	log.SetInstances([]*hamodel.SwitchingSnapshotInstance{
		{IP: "127.0.0.1", Port: 3306, Status: "success", CheckStartTime: &check, ClusterName: "demo"},
		{IP: "127.0.0.1", Port: 3307, InstanceRole: "master"},
	})
	admin := serializer.SwitchLogInfoListOutput([]*hamodel.DbSwitchingSnapshotLog{log})
	require.Len(t, admin, 2)
	rows := fixtures{{
		ID: log.ID, BkBizID: log.BkBizID, BkCloudID: log.BkCloudID, Instances: log.Instances,
		Status: log.Status, Reason: log.Reason, Result: log.Result, StartTime: &start, FinishedTime: &finish,
	}}
	fetch := handler.SnapshotQueueFetcher(rows, handler.SwitchQueueOptions{Port: 3307, Like: "15:01:00"})
	page, err := fetch(context.Background(), "", 10)
	require.NoError(t, err)
	require.Len(t, page.Items, 1)
	require.Equal(t, admin[1], page.Items[0])
}
