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
	"sync"

	"dbm-services/common/dbha-v2/internal/analysis/dbm"
)

// CacheInst identifies one instance for a cache status update.
type CacheInst struct {
	BkCloudID int
	IP        string
	Port      int
}

// MetadataStatusUpdater syncs instance status into the local metadata cache
// during a switch. It is best-effort: implementations must not fail the switch
// when a cache update fails.
type MetadataStatusUpdater interface {
	// UpdateInstStatus updates one instance's status in the cache.
	UpdateInstStatus(bkCloudID int, ip string, port int, status dbm.DbmMetadataStatus) error
	// UpdateBatchInstsStatus updates a batch of instances' status in one cache update.
	UpdateBatchInstsStatus(insts []CacheInst, status dbm.DbmMetadataStatus) error
	// UpdateMachineStatus updates every instance on one IP in the cache.
	UpdateMachineStatus(bkCloudID int, ip string, status dbm.DbmMetadataStatus) error
	// Enabled reports whether the cache update is active.
	Enabled() bool
}

type noopMetadataStatusUpdater struct{}

func (noopMetadataStatusUpdater) UpdateInstStatus(int, string, int, dbm.DbmMetadataStatus) error {
	return nil
}

func (noopMetadataStatusUpdater) UpdateBatchInstsStatus([]CacheInst, dbm.DbmMetadataStatus) error {
	return nil
}

func (noopMetadataStatusUpdater) UpdateMachineStatus(int, string, dbm.DbmMetadataStatus) error {
	return nil
}

func (noopMetadataStatusUpdater) Enabled() bool {
	return false
}

var (
	metadataStatusMu      sync.RWMutex
	metadataStatusUpdater MetadataStatusUpdater = noopMetadataStatusUpdater{}
)

// SetMetadataStatusUpdater installs the process-wide metadata status updater.
// Passing nil restores the noop updater.
func SetMetadataStatusUpdater(u MetadataStatusUpdater) {
	metadataStatusMu.Lock()
	defer metadataStatusMu.Unlock()
	if u == nil {
		metadataStatusUpdater = noopMetadataStatusUpdater{}
		return
	}
	metadataStatusUpdater = u
}

// getMetadataStatusUpdater snapshots the updater under a read lock so callers
// never hold the lock across a DB write.
func getMetadataStatusUpdater() MetadataStatusUpdater {
	metadataStatusMu.RLock()
	u := metadataStatusUpdater
	metadataStatusMu.RUnlock()
	return u
}

// MetadataStatusUpdateEnabled reports whether cache status updates are active.
func MetadataStatusUpdateEnabled() bool {
	return getMetadataStatusUpdater().Enabled()
}

// updateInstStatusInCache best-effort updates one instance's status in the cache.
func updateInstStatusInCache(bkCloudID int, ip string, port int, status dbm.DbmMetadataStatus) error {
	u := getMetadataStatusUpdater()
	if !u.Enabled() {
		return nil
	}
	return u.UpdateInstStatus(bkCloudID, ip, port, status)
}

// updateBatchInstsStatusInCache best-effort updates a batch of instances' status in the cache.
func updateBatchInstsStatusInCache(insts []CacheInst, status dbm.DbmMetadataStatus) error {
	u := getMetadataStatusUpdater()
	if !u.Enabled() || len(insts) == 0 {
		return nil
	}
	return u.UpdateBatchInstsStatus(insts, status)
}

// updateMachineStatusInCache best-effort updates every instance on one IP in the cache.
func updateMachineStatusInCache(bkCloudID int, ip string, status dbm.DbmMetadataStatus) error {
	u := getMetadataStatusUpdater()
	if !u.Enabled() {
		return nil
	}
	return u.UpdateMachineStatus(bkCloudID, ip, status)
}
