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
	"database/sql"
	"database/sql/driver"
	"errors"
	"fmt"
	"io"
	"sync"
	"time"

	"github.com/go-sql-driver/mysql"

	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
)

// Spider 锁、刷表与持锁期停复制操作超时配置（定义为包级变量以便单元测试注入毫秒级超时，生产环境使用以下默认值）。
var (
	// spiderSetupOpTimeout 会话参数设置（set lock_wait_timeout）与借出专用连接的单步超时
	spiderSetupOpTimeout = 5 * time.Second
	// spiderFTWRLOpTimeout 客户端等待 FTWRL 的兜底超时；必须大于服务端 lock_wait_timeout=10s，
	// 使常规慢查询阻塞由服务端在 10s 温和返回 Error 1205（保持 *sql.Conn 连接可用），仅在宿主机/网络黑洞时由 15s 客户端超时兜底断连
	spiderFTWRLOpTimeout = 15 * time.Second
	// spiderFlushOpTimeout 单次无锁 FLUSH TABLES 清理表缓存的超时
	spiderFlushOpTimeout = 10 * time.Second
	// spiderUnlockOpTimeout 单次 UNLOCK TABLES 释放表锁的超时
	spiderUnlockOpTimeout = 5 * time.Second
	// spiderStopReplOpTimeout 持锁窗口内单节点 STOP SLAVE 的超时上限，防止单个慢从库长时间拖长全集群 FTWRL 封写窗口
	spiderStopReplOpTimeout = 10 * time.Second
	// spiderLockRetryDelay 整轮加锁重试及刷表/解锁单节点重试的等待间隔
	spiderLockRetryDelay = 1 * time.Second
)

// spiderLockMaxRounds Master Spider 整轮原子加锁的最大尝试轮数
const spiderLockMaxRounds = 3

// flushTablesAtEverySpiderNode 并发在所有 Master Spider 节点通过连接池执行无锁 FLUSH TABLES 清理表缓存。
// 连接断开类错误允许连接池在下次尝试自动重连自愈；但命中 context.Canceled / context.DeadlineExceeded 时立即中止重试，
// 避免在慢查询或网络黑洞节点上重复堆积多个 Waiting for table flush 会话。
func (c *CutOverCtx) flushTablesAtEverySpiderNode() error {
	totalNodes := len(c.masterSpidersConn)
	if totalNodes == 0 {
		logger.Info("flush tables skipped: masterSpidersConn is empty")
		return nil
	}
	stepStart := time.Now()
	logger.Info("start executing FLUSH TABLES on %d master spider nodes concurrently (limit=%d, per_attempt_timeout=%s, max_attempts=3)",
		totalNodes, defaultSpiderParallelLimit, spiderFlushOpTimeout)

	err := parallelForEach(context.Background(), c.masterSpidersConn, defaultSpiderParallelLimit,
		func(_ context.Context, addr string, worker *native.DbWorker) error {
			if worker == nil || worker.Db == nil {
				return fmt.Errorf("flush tables at %s,err:db worker is nil", addr)
			}
			var lastErr error
			for attempt := 1; attempt <= 3; attempt++ {
				attemptStart := time.Now()
				ctx, cancel := context.WithTimeout(context.Background(), spiderFlushOpTimeout)
				_, e := worker.Db.ExecContext(ctx, "FLUSH TABLES")
				cancel()
				if e == nil {
					logger.Info("spider %s: FLUSH TABLES succeeded (attempt=%d/3, elapsed=%s)",
						addr, attempt, time.Since(attemptStart).Round(time.Millisecond))
					return nil
				}
				lastErr = fmt.Errorf("flush tables at %s,err:%w", addr, e)
				logger.Warn("spider %s: FLUSH TABLES attempt %d/3 failed (elapsed=%s): %v",
					addr, attempt, time.Since(attemptStart).Round(time.Millisecond), e)
				if errors.Is(e, context.Canceled) || errors.Is(e, context.DeadlineExceeded) {
					logger.Warn("spider %s: FLUSH TABLES timed out or canceled on attempt %d/3, aborting retries", addr, attempt)
					break
				}
				if attempt < 3 {
					time.Sleep(spiderLockRetryDelay)
				}
			}
			return lastErr
		})
	totalElapsed := time.Since(stepStart).Round(time.Millisecond)
	if err != nil {
		logger.Error("FLUSH TABLES failed on master spider nodes (total_elapsed=%s): %v", totalElapsed, err)
		return err
	}
	logger.Info("FLUSH TABLES completed on all %d master spider nodes (total_elapsed=%s)", totalNodes, totalElapsed)
	return nil
}

// lockMasterSpidersWrite 按“整轮全有或全无”的原子语义并发对所有 Master Spider 节点加全局读锁（FTWRL），最多重试 3 轮。
//
// 设计原因：
//  1. 专用 *sql.Conn 仅在加锁轮次内从 masterSpidersConn 连接池按需借出，避免 Init() 提前占连在 PreCheck 期间过期失效；
//  2. 单轮拆分为两阶段：Phase 1 并发借连并设置会话级 lock_wait_timeout=10，任一节点失败立即归还所有连接（零节点持锁）；
//     Phase 2 全部就绪后再在同一条连接上并发执行 FTWRL，避免单节点不可达时健康节点反复陪绑封写；
//  3. 任一节点加锁失败会立即并发释放本轮已加锁节点并 Close() 归还连接池，下一轮直接借出新鲜连接，无需额外探活状态机。
func (c *CutOverCtx) lockMasterSpidersWrite() error {
	totalNodes := len(c.masterSpidersConn)
	if totalNodes == 0 {
		logger.Info("lock master spiders skipped: masterSpidersConn is empty")
		return nil
	}
	stepStart := time.Now()
	logger.Info("start locking %d master spider nodes concurrently (limit=%d, max_rounds=%d, server_lock_wait_timeout=10s, client_timeout=%s)",
		totalNodes, defaultSpiderParallelLimit, spiderLockMaxRounds, spiderFTWRLOpTimeout)

	var lastErr error
	for round := 1; round <= spiderLockMaxRounds; round++ {
		roundStart := time.Now()
		logger.Info("[round %d/%d] starting concurrent FTWRL across %d master spider nodes",
			round, spiderLockMaxRounds, totalNodes)

		lockedConns, failedAddrs, roundErr := c.tryLockMasterSpidersOneRound(round)
		roundElapsed := time.Since(roundStart).Round(time.Millisecond)
		if roundErr == nil {
			c.masterSpidersLockConn = lockedConns
			logger.Info("[round %d/%d] all %d master spider nodes locked successfully (round_elapsed=%s, total_elapsed=%s)",
				round, spiderLockMaxRounds, totalNodes, roundElapsed, time.Since(stepStart).Round(time.Millisecond))
			return nil
		}
		lastErr = roundErr
		logger.Warn("[round %d/%d] lock master spiders failed (locked=%d, failed=%d, failed_nodes=%v, round_elapsed=%s): %v",
			round, spiderLockMaxRounds, len(lockedConns), len(failedAddrs), failedAddrs, roundElapsed, roundErr)

		// 本轮存在失败节点：优先释放本轮已取得 FTWRL 的节点并关闭临时连接；若解锁本身失败则服务端锁状态未知，立即熔断终止重试
		if rerr := c.rollbackLockedSpiders(round, lockedConns); rerr != nil {
			logger.Error("[round %d/%d] aborting lock retries due to unconfirmed rollback unlock: %v",
				round, spiderLockMaxRounds, rerr)
			return fmt.Errorf("round %d/%d lock failed (%w) and rollback unlock failed: %w",
				round, spiderLockMaxRounds, roundErr, rerr)
		}
		if round == spiderLockMaxRounds {
			break
		}
		logger.Warn("[round %d/%d] partial FTWRL rolled back and temp conns closed, sleeping %s before round %d",
			round, spiderLockMaxRounds, spiderLockRetryDelay, round+1)
		time.Sleep(spiderLockRetryDelay)
	}
	logger.Error("lock master spiders exhausted all %d rounds (total_elapsed=%s): %v",
		spiderLockMaxRounds, time.Since(stepStart).Round(time.Millisecond), lastErr)
	return lastErr
}

// tryLockMasterSpidersOneRound 执行单轮两阶段并发加锁，返回本轮已成功持锁的连接表、失败节点地址列表及汇总错误。
//
// Phase 1 先并发借连并执行 `set lock_wait_timeout = 10;`，全部就绪后 Phase 2 再在同一条 *sql.Conn 上并发执行 FTWRL。
// 注意：Phase 2 故意传入 context.Background() 而不做“任一失败即联动 cancel”，让其他在途节点通过服务端 lock_wait_timeout=10s 温和返回。
func (c *CutOverCtx) tryLockMasterSpidersOneRound(round int) (map[string]*sql.Conn, []string, error) {
	var (
		mu            sync.Mutex
		preparedConns = make(map[string]*sql.Conn, len(c.masterSpidersConn))
		lockedConns   = make(map[string]*sql.Conn, len(c.masterSpidersConn))
		failedAddrs   []string
	)

	// Phase 1: 并发借出专用连接并设置会话级 lock_wait_timeout=10（尚未加任何锁）
	prepErr := parallelForEach(context.Background(), c.masterSpidersConn, defaultSpiderParallelLimit,
		func(_ context.Context, addr string, worker *native.DbWorker) error {
			nodeStart := time.Now()
			if worker == nil || worker.Db == nil {
				mu.Lock()
				failedAddrs = append(failedAddrs, addr)
				mu.Unlock()
				return fmt.Errorf("master spider %s db worker is nil", addr)
			}
			borrowCtx, borrowCancel := context.WithTimeout(context.Background(), spiderSetupOpTimeout)
			lockConn, berr := worker.Db.Conn(borrowCtx)
			borrowCancel()
			if berr != nil {
				logger.Warn("[round %d/%d] spider %s: borrow lockConn failed (elapsed=%s): %v",
					round, spiderLockMaxRounds, addr, time.Since(nodeStart).Round(time.Millisecond), berr)
				mu.Lock()
				failedAddrs = append(failedAddrs, addr)
				mu.Unlock()
				return fmt.Errorf("borrow lock conn at %s failed,err:%w", addr, berr)
			}
			keepConn := false
			defer func() {
				if !keepConn {
					_ = lockConn.Close()
				}
			}()

			// 会话级 lock_wait_timeout 必须在与 FTWRL 相同的专用 *sql.Conn 上执行才生效
			setupCtx, setupCancel := context.WithTimeout(context.Background(), spiderSetupOpTimeout)
			_, serr := lockConn.ExecContext(setupCtx, "set lock_wait_timeout = 10;")
			setupCancel()
			if serr != nil {
				logger.Warn("[round %d/%d] spider %s: set lock_wait_timeout=10 failed (elapsed=%s): %v",
					round, spiderLockMaxRounds, addr, time.Since(nodeStart).Round(time.Millisecond), serr)
				mu.Lock()
				failedAddrs = append(failedAddrs, addr)
				mu.Unlock()
				return fmt.Errorf("set lock_wait_timeout at %s failed,err:%w", addr, serr)
			}
			keepConn = true
			mu.Lock()
			preparedConns[addr] = lockConn
			mu.Unlock()
			return nil
		})
	if prepErr != nil {
		// Phase 1 失败时零节点持锁，直接关闭并归还本轮所有已借出的临时连接
		for _, conn := range preparedConns {
			_ = conn.Close()
		}
		return nil, failedAddrs, prepErr
	}

	// Phase 2: 全部节点连接就绪后，在各自同一条 *sql.Conn 上并发执行 FTWRL
	ftwrlErr := parallelForEach(context.Background(), preparedConns, defaultSpiderParallelLimit,
		func(_ context.Context, addr string, lockConn *sql.Conn) error {
			keepConn := false
			defer func() {
				if !keepConn {
					_ = lockConn.Close()
				}
			}()
			ftwrlStart := time.Now()
			logger.Info("[round %d/%d] spider %s: acquiring FTWRL", round, spiderLockMaxRounds, addr)
			lockCtx, lockCancel := context.WithTimeout(context.Background(), spiderFTWRLOpTimeout)
			_, lerr := lockConn.ExecContext(lockCtx, "flush table with read lock;")
			lockCancel()
			elapsed := time.Since(ftwrlStart).Round(time.Millisecond)
			if lerr != nil {
				logger.Warn("[round %d/%d] spider %s: flush table with read lock failed (elapsed=%s): %v",
					round, spiderLockMaxRounds, addr, elapsed, lerr)
				mu.Lock()
				failedAddrs = append(failedAddrs, addr)
				mu.Unlock()
				return fmt.Errorf("lock tables at %s,err:%w", addr, lerr)
			}
			logger.Info("[round %d/%d] spider %s: acquired FTWRL successfully (elapsed=%s)",
				round, spiderLockMaxRounds, addr, elapsed)
			keepConn = true
			mu.Lock()
			lockedConns[addr] = lockConn
			mu.Unlock()
			return nil
		})
	return lockedConns, failedAddrs, ftwrlErr
}

// rollbackLockedSpiders 并发释放单轮加锁失败时已取得 FTWRL 的节点，并在解锁成功后立即 Close() 归还连接池。
// 归还后的连接会在下一轮重新按需借出（可能保留会话级 lock_wait_timeout=10，对后续无副作用）；
// 若某节点连回滚解锁都失败，则在主协程强制关闭其专用连接与底层连接池以切断服务端会话，并返回错误终止后续重试。
func (c *CutOverCtx) rollbackLockedSpiders(round int, lockedConns map[string]*sql.Conn) error {
	if len(lockedConns) == 0 {
		logger.Info("[round %d/%d] no spider node acquired FTWRL in this failed round, skip rollback unlock",
			round, spiderLockMaxRounds)
		return nil
	}
	logger.Warn("[round %d/%d] rolling back FTWRL on %d already-locked spider nodes",
		round, spiderLockMaxRounds, len(lockedConns))

	var (
		mu               sync.Mutex
		unconfirmedConns = make(map[string]*sql.Conn)
	)
	err := parallelForEach(context.Background(), lockedConns, defaultSpiderParallelLimit,
		func(_ context.Context, addr string, lockConn *sql.Conn) error {
			ustart := time.Now()
			uctx, ucancel := context.WithTimeout(context.Background(), spiderUnlockOpTimeout)
			_, uerr := lockConn.ExecContext(uctx, "unlock tables")
			ucancel()
			elapsed := time.Since(ustart).Round(time.Millisecond)
			if uerr != nil {
				logger.Error("[round %d/%d] spider %s: rollback unlock tables failed (elapsed=%s): %v",
					round, spiderLockMaxRounds, addr, elapsed, uerr)
				mu.Lock()
				unconfirmedConns[addr] = lockConn
				mu.Unlock()
				return fmt.Errorf("rollback unlock tables at %s failed,err:%w", addr, uerr)
			}
			_ = lockConn.Close()
			logger.Info("[round %d/%d] spider %s: rollback unlock tables succeeded and closed temp conn (elapsed=%s)",
				round, spiderLockMaxRounds, addr, elapsed)
			return nil
		})
	// 统一在并发结束后由主协程移除并强关失联节点，保证连接 map 无并发写
	for addr, lockConn := range unconfirmedConns {
		logger.Error("[round %d/%d] spider %s: force closing lockConn and db pool after rollback unlock failure",
			round, spiderLockMaxRounds, addr)
		c.forceCloseSpiderLockNode(addr, lockConn)
	}
	return err
}

// UnlockMasterSpiders 并发释放所有 Master Spider 节点的表锁并归还专用连接。
// 单节点解锁失败绝不阻断其余健康节点继续解锁；若命中连接不可用错误则立即终止该节点重试并交由主协程
// 调用 forceCloseSpiderLockNode 强关底层连接池以切断服务端会话释放 FTWRL，最后清空 masterSpidersLockConn 保证重复调用幂等。
func (c *CutOverCtx) UnlockMasterSpiders() error {
	totalNodes := len(c.masterSpidersLockConn)
	if totalNodes == 0 {
		logger.Info("unlock master spiders skipped: no active lockConn remaining")
		return nil
	}
	stepStart := time.Now()
	logger.Info("start unlocking %d master spider nodes concurrently (limit=%d, per_attempt_timeout=%s, max_attempts=3)",
		totalNodes, defaultSpiderParallelLimit, spiderUnlockOpTimeout)

	var (
		mu          sync.Mutex
		failedConns = make(map[string]*sql.Conn)
	)
	err := parallelForEach(context.Background(), c.masterSpidersLockConn, defaultSpiderParallelLimit,
		func(_ context.Context, addr string, lockConn *sql.Conn) error {
			var lastErr error
			for attempt := 1; attempt <= 3; attempt++ {
				attemptStart := time.Now()
				ctx, cancel := context.WithTimeout(context.Background(), spiderUnlockOpTimeout)
				_, ierr := lockConn.ExecContext(ctx, "unlock tables")
				cancel()
				if ierr == nil {
					// 归还连接到连接池
					logger.Info("unlock lock tables at %s successfully (attempt=%d/3, elapsed=%s)",
						addr, attempt, time.Since(attemptStart).Round(time.Millisecond))
					_ = lockConn.Close()
					return nil
				}
				lastErr = ierr
				logger.Warn("spider %s: unlock tables attempt %d/3 failed (elapsed=%s): %v",
					addr, attempt, time.Since(attemptStart).Round(time.Millisecond), ierr)
				if isConnUnusableErr(ierr) {
					logger.Warn("spider %s: unlock tables conn unusable on attempt %d/3, aborting retries to force close", addr, attempt)
					break
				}
				if attempt < 3 {
					time.Sleep(spiderLockRetryDelay)
				}
			}
			mu.Lock()
			failedConns[addr] = lockConn
			mu.Unlock()
			return fmt.Errorf("unlock lock tables at %s failed,err:%w", addr, lastErr)
		})
	for addr, lockConn := range failedConns {
		logger.Error("spider %s: unlock tables failed, force closing lockConn and db pool to ensure server FTWRL release", addr)
		c.forceCloseSpiderLockNode(addr, lockConn)
	}
	clear(c.masterSpidersLockConn)
	logger.Info("unlock master spiders finished: total=%d, unlocked=%d, force_closed=%d, total_elapsed=%s",
		totalNodes, totalNodes-len(failedConns), len(failedConns), time.Since(stepStart).Round(time.Millisecond))
	return err
}

// isConnUnusableErr 判断错误是否已导致专用 *sql.Conn 物理连接断开或被驱动标坏，原地重试无法恢复。
func isConnUnusableErr(err error) bool {
	return errors.Is(err, context.DeadlineExceeded) ||
		errors.Is(err, context.Canceled) ||
		errors.Is(err, sql.ErrConnDone) ||
		errors.Is(err, driver.ErrBadConn) ||
		errors.Is(err, mysql.ErrInvalidConn) ||
		errors.Is(err, io.EOF)
}

// forceCloseSpiderLockNode 强制销毁指定 Spider 节点的专用持锁连接与底层 *sql.DB 连接池（仅允许在主协程调用）。
// Go database/sql 中 db.Close() 不会主动切断仍在借出状态的 *sql.Conn 底层 TCP，因此必须先关闭 lockConn 再关闭连接池；
// 同时对 masterSpidersConn 与 spidersConn 中可能指向同一 *native.DbWorker 的引用做去重关闭并清理，防止重复 Close 或悬空句柄。
func (c *CutOverCtx) forceCloseSpiderLockNode(addr string, lockConn *sql.Conn) {
	if lockConn == nil {
		lockConn = c.masterSpidersLockConn[addr]
	}
	if lockConn != nil {
		_ = lockConn.Close()
	}
	delete(c.masterSpidersLockConn, addr)

	mw := c.masterSpidersConn[addr]
	if mw != nil {
		mw.Close()
	}
	delete(c.masterSpidersConn, addr)

	sw := c.spidersConn[addr]
	if sw != nil && sw != mw {
		sw.Close()
	}
	delete(c.spidersConn, addr)
}
