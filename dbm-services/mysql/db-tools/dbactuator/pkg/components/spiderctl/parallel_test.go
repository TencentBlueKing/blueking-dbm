/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package spiderctl

import (
	"context"
	"errors"
	"fmt"
	"sync/atomic"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
)

// TestParallelForEachEmptyAndSmallLimitShrink 验证空 map 直接返回，且条目数小于 limit 时自动收缩信号量正常跑完。
func TestParallelForEachEmptyAndSmallLimitShrink(t *testing.T) {
	require.NoError(t, parallelForEach(context.Background(), map[string]int(nil), 16, func(context.Context, string, int) error {
		t.Fatal("should not be called on empty map")
		return nil
	}))

	var visited atomic.Int32
	items := map[string]int{"a": 1, "b": 2, "c": 3}
	err := parallelForEach(context.Background(), items, 16, func(_ context.Context, _ string, v int) error {
		visited.Add(int32(v))
		return nil
	})
	require.NoError(t, err)
	require.Equal(t, int32(6), visited.Load())
}

// TestParallelForEachRespectsConcurrencyLimit 验证并发执行峰值严格不超过 limit。
func TestParallelForEachRespectsConcurrencyLimit(t *testing.T) {
	const (
		totalNodes = 40
		limit      = 6
	)
	items := make(map[string]int, totalNodes)
	for i := 0; i < totalNodes; i++ {
		items[fmt.Sprintf("node-%d", i)] = i
	}

	var (
		inFlight atomic.Int32
		maxSeen  atomic.Int32
		ranCount atomic.Int32
	)
	err := parallelForEach(context.Background(), items, limit, func(_ context.Context, _ string, _ int) error {
		cur := inFlight.Add(1)
		for {
			prev := maxSeen.Load()
			if cur <= prev || maxSeen.CompareAndSwap(prev, cur) {
				break
			}
		}
		time.Sleep(10 * time.Millisecond)
		inFlight.Add(-1)
		ranCount.Add(1)
		return nil
	})
	require.NoError(t, err)
	require.Equal(t, int32(totalNodes), ranCount.Load())
	require.LessOrEqual(t, maxSeen.Load(), int32(limit))
	require.Greater(t, maxSeen.Load(), int32(1))
}

// TestParallelForEachStopsDispatchWhenCtxExpires 验证总预算 ctx 到期后，尚未排上信号量的条目不再启动新协程。
func TestParallelForEachStopsDispatchWhenCtxExpires(t *testing.T) {
	items := make(map[string]int, 20)
	for i := 0; i < 20; i++ {
		items[fmt.Sprintf("node-%d", i)] = i
	}

	ctx, cancel := context.WithTimeout(context.Background(), 35*time.Millisecond)
	defer cancel()

	var started atomic.Int32
	err := parallelForEach(ctx, items, 3, func(parentCtx context.Context, key string, _ int) error {
		started.Add(1)
		<-parentCtx.Done()
		return fmt.Errorf("%s: %w", key, parentCtx.Err())
	})
	require.Error(t, err)
	require.ErrorIs(t, err, context.DeadlineExceeded)
	// limit=3 且第一批阻塞直到 ctx 到期，后续排队的 17 个条目不应再启动协程
	require.Equal(t, int32(3), started.Load())
}

// TestParallelForEachAggregatesErrorsAndRecoversPanic 验证多节点错误聚合及子协程 panic 捕获转 error（不崩溃、不死锁信号量）。
func TestParallelForEachAggregatesErrorsAndRecoversPanic(t *testing.T) {
	items := map[string]string{
		"ok":    "ok",
		"err1":  "fail1",
		"panic": "boom",
	}
	err := parallelForEach(context.Background(), items, 16, func(_ context.Context, key string, val string) error {
		switch key {
		case "err1":
			return errors.New(val)
		case "panic":
			panic(val)
		default:
			return nil
		}
	})
	require.Error(t, err)
	require.Contains(t, err.Error(), "fail1")
	require.Contains(t, err.Error(), "panic: boom")
}
