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

package switchcore

import (
	"testing"

	"dbm-services/common/dbha-v2/internal/analysis/dbm"
)

type fakeStatusUpdater struct {
	enabled    bool
	instCalls  []CacheInst
	instsCalls [][]CacheInst
	ipCalls    [][2]any
	statuses   []dbm.DbmMetadataStatus
}

func (f *fakeStatusUpdater) Enabled() bool { return f.enabled }
func (f *fakeStatusUpdater) UpdateInstStatus(bkCloudID int, ip string, port int, status dbm.DbmMetadataStatus) error {
	f.instCalls = append(f.instCalls, CacheInst{BkCloudID: bkCloudID, IP: ip, Port: port})
	f.statuses = append(f.statuses, status)
	return nil
}
func (f *fakeStatusUpdater) UpdateBatchInstsStatus(insts []CacheInst, status dbm.DbmMetadataStatus) error {
	f.instsCalls = append(f.instsCalls, insts)
	f.statuses = append(f.statuses, status)
	return nil
}
func (f *fakeStatusUpdater) UpdateMachineStatus(bkCloudID int, ip string, status dbm.DbmMetadataStatus) error {
	f.ipCalls = append(f.ipCalls, [2]any{bkCloudID, ip})
	f.statuses = append(f.statuses, status)
	return nil
}

func TestMetadataStatusUpdaterDisabledSkipsCalls(t *testing.T) {
	original := getMetadataStatusUpdater()
	t.Cleanup(func() { SetMetadataStatusUpdater(original) })

	fake := &fakeStatusUpdater{enabled: false}
	SetMetadataStatusUpdater(fake)

	updateInstStatusInCache(1, "127.0.0.1", 3306, dbm.Unavailable)
	updateMachineStatusInCache(1, "127.0.0.1", dbm.Unavailable)

	if len(fake.instCalls) != 0 || len(fake.ipCalls) != 0 {
		t.Fatalf("disabled updater should not be called, inst=%v ip=%v", fake.instCalls, fake.ipCalls)
	}
}

func TestMetadataStatusUpdaterEnabledRecordsCalls(t *testing.T) {
	original := getMetadataStatusUpdater()
	t.Cleanup(func() { SetMetadataStatusUpdater(original) })

	fake := &fakeStatusUpdater{enabled: true}
	SetMetadataStatusUpdater(fake)

	inst := CacheInst{BkCloudID: 1, IP: "127.0.0.1", Port: 3306}
	updateInstStatusInCache(inst.BkCloudID, inst.IP, inst.Port, dbm.Unavailable)
	updateMachineStatusInCache(2, "127.0.0.2", dbm.Unavailable)

	if len(fake.instCalls) != 1 || fake.instCalls[0] != inst {
		t.Fatalf("unexpected inst calls: %v", fake.instCalls)
	}
	if len(fake.ipCalls) != 1 || fake.ipCalls[0] != [2]any{2, "127.0.0.2"} {
		t.Fatalf("unexpected ip calls: %v", fake.ipCalls)
	}
	if len(fake.statuses) != 2 || fake.statuses[0] != dbm.Unavailable || fake.statuses[1] != dbm.Unavailable {
		t.Fatalf("unexpected statuses: %v", fake.statuses)
	}
}

func TestUpdateBatchInstsStatusInCacheCrossCloud(t *testing.T) {
	original := getMetadataStatusUpdater()
	t.Cleanup(func() { SetMetadataStatusUpdater(original) })

	fake := &fakeStatusUpdater{enabled: true}
	SetMetadataStatusUpdater(fake)

	insts := []CacheInst{
		{BkCloudID: 1, IP: "127.0.0.1", Port: 3306},
		{BkCloudID: 2, IP: "127.0.0.1", Port: 3307},
	}
	updateBatchInstsStatusInCache(insts, dbm.Unavailable)

	if len(fake.instsCalls) != 1 || len(fake.instsCalls[0]) != 2 || fake.instsCalls[0][0].BkCloudID != 1 ||
		fake.instsCalls[0][1].BkCloudID != 2 {
		t.Fatalf("unexpected batch insts: %v", fake.instsCalls)
	}
}

func TestSetMetadataStatusUpdaterNilRestoresNoop(t *testing.T) {
	original := getMetadataStatusUpdater()
	t.Cleanup(func() { SetMetadataStatusUpdater(original) })

	SetMetadataStatusUpdater(&fakeStatusUpdater{enabled: true})
	SetMetadataStatusUpdater(nil)
	if MetadataStatusUpdateEnabled() {
		t.Fatal("nil updater should restore disabled noop")
	}
	updateInstStatusInCache(1, "127.0.0.1", 3306, dbm.Unavailable)
	updateMachineStatusInCache(1, "127.0.0.1", dbm.Unavailable) // must not panic
}
