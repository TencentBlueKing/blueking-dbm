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

package workflow

import (
	"errors"
	"fmt"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/storage"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"

	_ "dbm-services/common/dbha-v2/internal/provider/redis/dbtypedesc"
)

// redisClusterMeta builds metadata whose cluster type maps to Redis, so it selects the Redis
// status look-back window.
func redisClusterMeta(bkCloudID int, ip string, port int) *hamodel.DbmMetadata {
	return &hamodel.DbmMetadata{
		BkCloudID:   bkCloudID,
		IP:          ip,
		Port:        port,
		ClusterType: haprobe.DbmMetadataClusterTypeRedis,
	}
}

// mysqlClusterMeta builds metadata whose cluster type maps to MySQL, so it selects the common
// status look-back window.
func mysqlClusterMeta(bkCloudID int, ip string, port int) *hamodel.DbmMetadata {
	return &hamodel.DbmMetadata{
		BkCloudID:   bkCloudID,
		IP:          ip,
		Port:        port,
		ClusterType: haprobe.DbmMetadataClusterTypeTendbha,
	}
}

// statusTestConds builds n conditions for a business whose metadata is Redis when
// withRedisMeta is true and MySQL otherwise.
func statusTestConds(n int, withRedisMeta bool) (*BusinessMetadata, config.DbMetricOffsets) {
	bizMeta := &BusinessMetadata{
		MetaInsts: make(map[string]*hamodel.DbmMetadata, n),
		Conds:     make([]*storage.DbInstance, 0, n),
	}
	for i := 0; i < n; i++ {
		ip := fmt.Sprintf("127.0.0.%d", i%250+1)
		cond := &storage.DbInstance{BkCloudID: 1, IP: ip, Port: 3306 + i}
		bizMeta.Conds = append(bizMeta.Conds, cond)
		if withRedisMeta {
			bizMeta.MetaInsts[instanceKey(cond.BkCloudID, cond.IP, cond.Port)] =
				redisClusterMeta(cond.BkCloudID, cond.IP, cond.Port)
		} else {
			bizMeta.MetaInsts[instanceKey(cond.BkCloudID, cond.IP, cond.Port)] =
				mysqlClusterMeta(cond.BkCloudID, cond.IP, cond.Port)
		}
	}

	return bizMeta, config.DefaultDbMetricOffsets()
}

func TestGroupCondsByMetricOffset(t *testing.T) {
	bizMeta, offsets := statusTestConds(3, false)
	// Override the first instance to Redis; the remaining instances keep the common window.
	key := instanceKey(1, "127.0.0.1", 3306)
	bizMeta.MetaInsts[key] = redisClusterMeta(1, "127.0.0.1", 3306)
	// An instance without metadata must keep the common window.
	bizMeta.Conds = append(bizMeta.Conds, &storage.DbInstance{BkCloudID: 1, IP: "127.0.0.200", Port: 3306})

	groups := groupCondsByMetricOffset(bizMeta, offsets)
	if len(groups) != 2 {
		t.Fatalf("expected 2 offset groups, got %d", len(groups))
	}
	if groups[0].offset != offsets.Common || groups[1].offset != offsets.Redis {
		t.Fatalf("unexpected group offsets: %v, %v", groups[0].offset, groups[1].offset)
	}
	if len(groups[0].conds) != 3 {
		t.Fatalf("common group: expected 3 conds, got %d", len(groups[0].conds))
	}
	if len(groups[1].conds) != 1 || groups[1].conds[0].IP != "127.0.0.1" {
		t.Fatalf("redis group: unexpected conds %v", groups[1].conds)
	}
}

func TestSplitDbStatusReadTasksDefaultShardSize(t *testing.T) {
	tests := []struct {
		name        string
		instances   int
		wantTasks   int
		wantLastLen int
	}{
		{name: "empty", instances: 0, wantTasks: 0, wantLastLen: 0},
		{name: "below_shard", instances: 1, wantTasks: 1, wantLastLen: 1},
		{name: "one_full_shard", instances: readDbStatusShardSize, wantTasks: 1, wantLastLen: readDbStatusShardSize},
		{name: "shard_plus_one", instances: readDbStatusShardSize + 1, wantTasks: 2, wantLastLen: 1},
		{name: "two_and_a_half_shards", instances: 2*readDbStatusShardSize + 500, wantTasks: 3, wantLastLen: 500},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			bizMeta, offsets := statusTestConds(tc.instances, false)
			tasks := splitDbStatusReadTasks(bizMeta, offsets, readDbStatusShardSize)
			if len(tasks) != tc.wantTasks {
				t.Fatalf("expected %d tasks, got %d", tc.wantTasks, len(tasks))
			}
			if tc.wantTasks == 0 {
				return
			}
			if len(tasks[len(tasks)-1].conds) != tc.wantLastLen {
				t.Fatalf("expected last shard of %d conds, got %d", tc.wantLastLen, len(tasks[len(tasks)-1].conds))
			}
			seen := 0
			for _, task := range tasks {
				if len(task.conds) > readDbStatusShardSize {
					t.Fatalf("shard exceeds %d conds: %d", readDbStatusShardSize, len(task.conds))
				}
				seen += len(task.conds)
			}
			if seen != tc.instances {
				t.Fatalf("expected %d total conds across shards, got %d", tc.instances, seen)
			}
		})
	}
}

func TestRunDbStatusReadTasksConcurrencyAndOrder(t *testing.T) {
	const taskCount = 12
	tasks := make([]dbStatusReadTask, 0, taskCount)
	for i := 0; i < taskCount; i++ {
		tasks = append(tasks, dbStatusReadTask{
			offset: time.Duration(-i) * time.Second,
			conds:  []*storage.DbInstance{{BkCloudID: 1, IP: "127.0.0.1", Port: 3300 + i}},
		})
	}

	var inflight int32
	var maxInflight int32
	var mu sync.Mutex
	var seen []time.Duration

	read := func(conds []*storage.DbInstance, offset time.Duration) ([]*hamodel.DbhaDataStatus, error) {
		cur := atomic.AddInt32(&inflight, 1)
		for {
			prev := atomic.LoadInt32(&maxInflight)
			if cur <= prev || atomic.CompareAndSwapInt32(&maxInflight, prev, cur) {
				break
			}
		}
		// Hold the slot long enough that concurrency would exceed the cap if it were unbounded.
		time.Sleep(20 * time.Millisecond)
		atomic.AddInt32(&inflight, -1)

		mu.Lock()
		seen = append(seen, offset)
		mu.Unlock()

		return []*hamodel.DbhaDataStatus{{DbPort: conds[0].Port}}, nil
	}

	rows, err := runDbStatusReadTasks(tasks, read, 4)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if got := atomic.LoadInt32(&maxInflight); got > 4 {
		t.Fatalf("max concurrency exceeded 4: %d", got)
	}
	if got := atomic.LoadInt32(&maxInflight); got < 2 {
		t.Fatalf("expected concurrent execution, max concurrency was %d", got)
	}
	if len(seen) != taskCount {
		t.Fatalf("expected %d reads, got %d", taskCount, len(seen))
	}
	if len(rows) != taskCount {
		t.Fatalf("expected %d rows, got %d", taskCount, len(rows))
	}
	for i, row := range rows {
		if row.DbPort != 3300+i {
			t.Fatalf("row order mismatch at %d: expected port %d, got %d", i, 3300+i, row.DbPort)
		}
	}
}

func TestRunDbStatusReadTasksReturnsError(t *testing.T) {
	tasks := []dbStatusReadTask{
		{conds: []*storage.DbInstance{{Port: 1}}},
		{conds: []*storage.DbInstance{{Port: 2}}},
	}
	boom := errors.New("query failed")

	read := func(conds []*storage.DbInstance, _ time.Duration) ([]*hamodel.DbhaDataStatus, error) {
		if conds[0].Port == 2 {
			return nil, boom
		}
		return []*hamodel.DbhaDataStatus{{DbPort: 1}}, nil
	}

	rows, err := runDbStatusReadTasks(tasks, read, 4)
	if !errors.Is(err, boom) {
		t.Fatalf("expected error %v, got %v", boom, err)
	}
	if rows != nil {
		t.Fatalf("expected nil rows on error, got %v", rows)
	}
}

func TestRunDbStatusReadTasksEmpty(t *testing.T) {
	called := false
	rows, err := runDbStatusReadTasks(nil, func(_ []*storage.DbInstance, _ time.Duration) (
		[]*hamodel.DbhaDataStatus, error) {
		called = true
		return nil, nil
	}, 4)
	if err != nil || rows != nil || called {
		t.Fatalf("empty tasks should return nil without reading, called=%v err=%v rows=%v", called, err, rows)
	}
}

func TestSplitDbStatusReadTasksShardsByOffsetGroup(t *testing.T) {
	bizMeta, offsets := statusTestConds(4, false)
	// Put the first instance on Redis so it forms its own offset group.
	bizMeta.MetaInsts[instanceKey(1, "127.0.0.1", 3306)] = redisClusterMeta(1, "127.0.0.1", 3306)

	tasks := splitDbStatusReadTasks(bizMeta, offsets, 2)
	// Common group has 3 instances -> 2 shards (2 + 1), Redis group has 1 -> 1 shard.
	if len(tasks) != 3 {
		t.Fatalf("expected 3 tasks, got %d", len(tasks))
	}
	if tasks[0].offset != offsets.Common || len(tasks[0].conds) != 2 {
		t.Fatalf("task 0: offset=%s conds=%d", tasks[0].offset, len(tasks[0].conds))
	}
	if tasks[1].offset != offsets.Common || len(tasks[1].conds) != 1 {
		t.Fatalf("task 1: offset=%s conds=%d", tasks[1].offset, len(tasks[1].conds))
	}
	if tasks[2].offset != offsets.Redis || len(tasks[2].conds) != 1 {
		t.Fatalf("task 2: offset=%s conds=%d", tasks[2].offset, len(tasks[2].conds))
	}
}

func TestReadBusinessDbStatusEmptyReturnsNil(t *testing.T) {
	w := &Workflow{}
	rows, err := w.readBusinessDbStatus(&BusinessMetadata{}, config.DefaultDbMetricOffsets())
	if err != nil || rows != nil {
		t.Fatalf("expected nil result and nil error, got rows=%v err=%v", rows, err)
	}
}
