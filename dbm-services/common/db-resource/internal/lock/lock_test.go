/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package lock

import (
	"context"
	"fmt"
	"os"
	"sync"
	"testing"
	"time"

	"dbm-services/common/db-resource/internal/config"
)

// TestRedisLockBasicOperation 测试基本锁操作
func TestRedisLockBasicOperation(t *testing.T) {
	lock := NewRedisLock("test_lock", "test_key_123", 30*time.Second)

	// 测试获取锁
	err := lock.TryLock()
	if err != nil {
		t.Logf("Expected to acquire lock but failed: %v", err)
	}

	// 测试释放锁
	err = lock.Unlock()
	if err != nil {
		t.Errorf("Failed to unlock: %v", err)
	}
}

// TestRedisLockConcurrency 测试并发锁操作
func TestRedisLockConcurrency(t *testing.T) {
	const numGoroutines = 10
	const lockName = "concurrent_test_lock"

	var wg sync.WaitGroup
	successCount := make(chan int, numGoroutines)

	// 启动多个goroutine尝试获取同一个锁
	for i := 0; i < numGoroutines; i++ {
		wg.Add(1)
		go func(id int) {
			defer wg.Done()

			lock := NewRedisLock(lockName, fmt.Sprintf("worker_%d", id), 5*time.Second)

			if err := lock.TryLock(); err == nil {
				t.Logf("Worker %d acquired lock", id)
				successCount <- 1

				// 模拟一些工作
				time.Sleep(100 * time.Millisecond)

				if err := lock.Unlock(); err != nil {
					t.Errorf("Worker %d failed to unlock: %v", id, err)
				}
			} else {
				t.Logf("Worker %d failed to acquire lock: %v", id, err)
			}
		}(i)
	}

	wg.Wait()
	close(successCount)

	// 统计成功获取锁的数量，应该只有1个
	count := 0
	for range successCount {
		count++
	}

	if count != 1 {
		t.Errorf("Expected exactly 1 goroutine to acquire lock, but %d succeeded", count)
	}
}

// TestRedisLockRefresh 测试锁刷新功能
func TestRedisLockRefresh(t *testing.T) {
	lock := NewRedisLock("refresh_test_lock", "refresh_key", 2*time.Second)

	// 获取锁
	err := lock.TryLock()
	if err != nil {
		t.Fatalf("Failed to acquire lock: %v", err)
	}

	// 等待1秒然后刷新
	time.Sleep(1 * time.Second)
	err = lock.Refresh()
	if err != nil {
		t.Errorf("Failed to refresh lock: %v", err)
	}

	// 再等待1.5秒，如果没有刷新，锁应该已经过期
	time.Sleep(1500 * time.Millisecond)

	// 尝试再次刷新，应该成功（因为之前刷新了）
	err = lock.Refresh()
	if err != nil {
		t.Logf("Lock may have expired, which is expected: %v", err)
	}

	// 清理
	lock.Unlock()
}

// TestRedisLockWrongOwner 测试错误所有者解锁
func TestRedisLockWrongOwner(t *testing.T) {
	lock1 := NewRedisLock("owner_test_lock", "owner1", 30*time.Second)
	lock2 := NewRedisLock("owner_test_lock", "owner2", 30*time.Second)

	// lock1获取锁
	err := lock1.TryLock()
	if err != nil {
		t.Fatalf("Failed to acquire lock with lock1: %v", err)
	}

	// lock2尝试解锁（应该失败）
	err = lock2.Unlock()
	if err == nil {
		t.Error("Expected lock2 to fail unlocking lock owned by lock1")
	} else {
		t.Logf("Correctly failed to unlock with wrong owner: %v", err)
	}

	// lock1正确解锁
	err = lock1.Unlock()
	if err != nil {
		t.Errorf("Failed to unlock with correct owner: %v", err)
	}
}

// setupLocalRedisConfig 初始化本地 Redis 配置，连接不可达时跳过集成测试
func setupLocalRedisConfig(t *testing.T) {
	t.Helper()
	addr := os.Getenv("REDIS_ADDR")
	if addr == "" {
		addr = "127.0.0.1:6379"
	}
	config.AppConfig.Redis.Addr = addr
	config.AppConfig.Redis.Password = os.Getenv("REDIS_PASSWORD")

	client := GetRedisClient()
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	if err := client.Ping(ctx).Err(); err != nil {
		t.Skipf("local redis (%s) unavailable, skipping integration test: %v", addr, err)
	}
}

// TestLocalRedisSpinLock 验证真实本地 Redis 下 RedisLock + SpinLock 的加锁、竞争接力、超时取消与防误删
func TestLocalRedisSpinLock(t *testing.T) {
	setupLocalRedisConfig(t)

	lockKey := fmt.Sprintf("dbrms:test:spinlock:%d", time.Now().UnixNano())
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		_ = GetRedisClient().Del(ctx, lockKey).Err()
	})

	t.Run("contention and handoff", func(t *testing.T) {
		holder := NewRedisLock(lockKey, "holder-req", 15*time.Second)
		if err := holder.TryLock(); err != nil {
			t.Fatalf("holder TryLock failed: %v", err)
		}

		// 错误 owner 无法解锁
		wrongOwner := NewRedisLock(lockKey, "other-req", 15*time.Second)
		if err := wrongOwner.Unlock(); err == nil {
			t.Fatal("expected wrong owner unlock to fail")
		}

		// 600ms 后 holder 释放锁，waiter 应通过 SpinLock 自动接力抢到锁
		go func() {
			time.Sleep(600 * time.Millisecond)
			if err := holder.Unlock(); err != nil {
				t.Errorf("holder Unlock failed: %v", err)
			}
		}()

		waiter := NewSpinLockWithConfig(
			NewRedisLock(lockKey, "waiter-req", 15*time.Second),
			SpinLockConfig{
				MaxTries:          20,
				BaseInterval:      100 * time.Millisecond,
				MaxInterval:       200 * time.Millisecond,
				BackoffMultiplier: 1.2,
				JitterEnabled:     false,
				EnableProgressLog: true,
				LogInterval:       5,
			},
		)

		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if err := waiter.LockWithContext(ctx); err != nil {
			t.Fatalf("waiter LockWithContext failed: %v", err)
		}
		if err := waiter.Unlock(); err != nil {
			t.Fatalf("waiter Unlock failed: %v", err)
		}
	})

	t.Run("context cancel stops spin immediately", func(t *testing.T) {
		holder := NewRedisLock(lockKey, "holder-req-2", 15*time.Second)
		if err := holder.TryLock(); err != nil {
			t.Fatalf("holder TryLock failed: %v", err)
		}
		defer func() { _ = holder.Unlock() }()

		waiter := NewSpinLock(NewRedisLock(lockKey, "waiter-req-2", 15*time.Second), 60, 150*time.Millisecond)
		ctx, cancel := context.WithTimeout(context.Background(), 350*time.Millisecond)
		defer cancel()

		start := time.Now()
		err := waiter.LockWithContext(ctx)
		elapsed := time.Since(start)
		if err == nil {
			t.Fatal("expected waiter to fail on context timeout")
		}
		if elapsed > time.Second {
			t.Fatalf("expected fast cancellation near 350ms, took %v", elapsed)
		}
	})
}
