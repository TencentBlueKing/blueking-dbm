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
	"sync"

	"dbm-services/common/go-pubpkg/logger"
)

// defaultSpiderParallelLimit 前端 Master Spider 锁与刷表操作默认并发上限
const defaultSpiderParallelLimit = 32

// mapEntry 保存 map 的键值快照，避免并发执行期间持有或迭代原 map。
type mapEntry[K comparable, V any] struct {
	key K
	val V
}

// parallelForEach 并发受限地对 items 中所有条目执行 fn，等待已派发任务全部结束后通过 errors.Join 汇总错误。
//
// 参数契约与并发安全保证：
//  1. ctx 用于控制“未派发任务的排队总预算”并透传给 fn；单节点失败不会联动取消其他节点（需全量执行的场景传 context.Background()）；
//  2. 启动协程前先在主协程完成 map 切片快照，子协程按独占下标写入 errs[idx]，消除 map 迭代期并发隐患与互斥锁开销；
//  3. 实际条目数小于 limit 时自动收缩信号量容量，严格按实际条目数按需起协程，不预建空闲常驻协程；
//  4. 排队获取信号量前优先检查 ctx.Err()，若 ctx 已到期则未派发条目直接记录错误，不再启动新协程；
//  5. 子协程 defer 内先 recover() 再释放信号量与 wg.Done()，既避免子协程 panic 死锁派发循环，也防止直接崩溃绕过 CutOver 主协程回滚 defer。
func parallelForEach[K comparable, V any](
	ctx context.Context,
	items map[K]V,
	limit int,
	fn func(context.Context, K, V) error,
) error {
	n := len(items)
	if n == 0 {
		return nil
	}
	if ctx == nil {
		ctx = context.Background()
	}
	if limit <= 0 || limit > n {
		limit = n
	}

	// 主协程先一次性快照所有键值，后续并发阶段不再读取 items map
	entries := make([]mapEntry[K, V], 0, n)
	for k, v := range items {
		entries = append(entries, mapEntry[K, V]{key: k, val: v})
	}

	// 每个下标 idx 由对应子协程（或未派发时的主协程）独占写入，wg.Wait() 后统一只读汇总，无需加锁
	errs := make([]error, n)
	sem := make(chan struct{}, limit)
	var wg sync.WaitGroup
	for i, entry := range entries {
		// 先单独检查 ctx.Err()，防止 ctx 已到期但 sem 仍有空位时 Go select 伪随机继续派发协程
		if err := ctx.Err(); err != nil {
			errs[i] = fmt.Errorf("%v: %w", entry.key, err)
			continue
		}
		select {
		case <-ctx.Done():
			errs[i] = fmt.Errorf("%v: %w", entry.key, ctx.Err())
			continue
		case sem <- struct{}{}:
		}

		wg.Add(1)
		go func(idx int, e mapEntry[K, V]) {
			defer func() {
				if r := recover(); r != nil {
					logger.Error("parallelForEach task %v panicked: %v", e.key, r)
					errs[idx] = fmt.Errorf("%v: panic: %v", e.key, r)
				}
				// 即使 fn 发生 panic 也必须归还信号量令牌，防止主协程阻塞在 sem 发送处死锁
				<-sem
				wg.Done()
			}()
			// fn 内部已按业务约定格式化节点标识，此处直接保留原 error 避免重复拼接 key 前缀
			if err := fn(ctx, e.key, e.val); err != nil {
				errs[idx] = err
			}
		}(i, entry)
	}
	wg.Wait()
	return errors.Join(errs...)
}
