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
	"errors"
	"testing"
	"time"

	"github.com/DATA-DOG/go-sqlmock"
	"github.com/go-sql-driver/mysql"
	"github.com/stretchr/testify/require"

	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
)

// overrideSpiderTimeoutsForTest 在测试期间将 Spider 操作超时与重试间隔替换为毫秒级，测试结束后自动恢复。
func overrideSpiderTimeoutsForTest(t *testing.T, ftwrlTimeout, retryDelay time.Duration) {
	t.Helper()
	origSetup := spiderSetupOpTimeout
	origFTWRL := spiderFTWRLOpTimeout
	origFlush := spiderFlushOpTimeout
	origUnlock := spiderUnlockOpTimeout
	origStopRepl := spiderStopReplOpTimeout
	origRecordPos := spiderRecordPosOpTimeout
	origDelay := spiderLockRetryDelay

	spiderSetupOpTimeout = 100 * time.Millisecond
	spiderFTWRLOpTimeout = ftwrlTimeout
	spiderFlushOpTimeout = 100 * time.Millisecond
	spiderUnlockOpTimeout = 100 * time.Millisecond
	spiderStopReplOpTimeout = 100 * time.Millisecond
	spiderRecordPosOpTimeout = 100 * time.Millisecond
	spiderLockRetryDelay = retryDelay

	t.Cleanup(func() {
		spiderSetupOpTimeout = origSetup
		spiderFTWRLOpTimeout = origFTWRL
		spiderFlushOpTimeout = origFlush
		spiderUnlockOpTimeout = origUnlock
		spiderStopReplOpTimeout = origStopRepl
		spiderRecordPosOpTimeout = origRecordPos
		spiderLockRetryDelay = origDelay
	})
}

func newSpiderPoolMockNode(t *testing.T) (*native.DbWorker, sqlmock.Sqlmock) {
	t.Helper()
	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })
	return &native.DbWorker{Db: db, ServerVersion: "5.7.20"}, mock
}

// TestFlushTablesAtEverySpiderNodeConcurrentRetry 验证通过连接池并发 FLUSH TABLES 在单节点瞬时报错或连接断开后可重试恢复，
// 且命中 ctx 超时时立即中止重试防止黑洞放大。
func TestFlushTablesAtEverySpiderNodeConcurrentRetry(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 10*time.Millisecond)

	w1, m1 := newSpiderPoolMockNode(t)
	w2, m2 := newSpiderPoolMockNode(t)

	// 节点 1 首次连接断开、第 2 次重试成功；节点 2 一次成功
	m1.ExpectExec("FLUSH TABLES").WillReturnError(mysql.ErrInvalidConn)
	m1.ExpectExec("FLUSH TABLES").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("FLUSH TABLES").WillReturnResult(sqlmock.NewResult(0, 0))

	ctx := &CutOverCtx{
		spidersConn:       map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
		masterSpidersConn: map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
	}
	require.NoError(t, ctx.flushTablesAtEverySpiderNode())
	require.NoError(t, m1.ExpectationsWereMet())
	require.NoError(t, m2.ExpectationsWereMet())
	require.Equal(t, 0, w1.Db.Stats().InUse)
	require.Equal(t, 0, w2.Db.Stats().InUse)

	// 超时（DeadlineExceeded）应只尝试 1 次即中止，避免黑洞堆积多个 Waiting for table flush
	w3, m3 := newSpiderPoolMockNode(t)
	m3.ExpectExec("FLUSH TABLES").WillReturnError(context.DeadlineExceeded)
	ctxTimeout := &CutOverCtx{
		masterSpidersConn: map[string]*native.DbWorker{"127.0.0.3:25000": w3},
	}
	err := ctxTimeout.flushTablesAtEverySpiderNode()
	require.ErrorIs(t, err, context.DeadlineExceeded)
	require.NoError(t, m3.ExpectationsWereMet())
}

// TestLockMasterSpidersWritePhase1FailureAcquiresZeroFTWRL 验证单轮 Phase 1 准备阶段失败时不向任何节点发 FTWRL 且归还全部临时连接。
func TestLockMasterSpidersWritePhase1FailureAcquiresZeroFTWRL(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 5*time.Millisecond)

	w1, m1 := newSpiderPoolMockNode(t)
	w2, m2 := newSpiderPoolMockNode(t)

	// 节点 1 准备成功、节点 2 set lock_wait_timeout 失败 -> Phase 2 不会执行，第 2 轮均就绪后才并发 FTWRL
	m1.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))

	m2.ExpectExec("set lock_wait_timeout = 10;").WillReturnError(errors.New("dial/setup err"))
	m2.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))

	ctx := &CutOverCtx{
		spidersConn:       map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
		masterSpidersConn: map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
	}
	require.NoError(t, ctx.lockMasterSpidersWrite())
	require.Equal(t, 1, w1.Db.Stats().InUse)
	require.Equal(t, 1, w2.Db.Stats().InUse)
	require.Len(t, ctx.masterSpidersLockConn, 2)

	require.NoError(t, ctx.UnlockMasterSpiders())
	require.Empty(t, ctx.masterSpidersLockConn)
	require.Equal(t, 0, w1.Db.Stats().InUse)
	require.Equal(t, 0, w2.Db.Stats().InUse)
	require.NoError(t, m1.ExpectationsWereMet())
	require.NoError(t, m2.ExpectationsWereMet())
}

// TestLockMasterSpidersWritePartialFailureRollbacksAndRetries 验证首轮部分节点 1205 锁超时后会释放并关闭临时连接，
// 次轮直接从连接池重新借出连接加锁成功（无需 SELECT 1 探活），全程无 *sql.Conn 泄漏。
func TestLockMasterSpidersWritePartialFailureRollbacksAndRetries(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 10*time.Millisecond)

	w1, m1 := newSpiderPoolMockNode(t)
	w2, m2 := newSpiderPoolMockNode(t)

	// 第 1 轮：节点 1 加锁成功 -> 因节点 2 失败触发回滚 unlock tables 并 Close 归还；第 2 轮现借连接加锁成功
	m1.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))

	// 第 1 轮：节点 2 服务端 1205 锁等待超时 -> 直接 Close 归还 -> 第 2 轮重新借连加锁成功
	m2.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("flush table with read lock;").WillReturnError(errors.New("Error 1205: Lock wait timeout exceeded"))
	m2.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))

	ctx := &CutOverCtx{
		spidersConn:       map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
		masterSpidersConn: map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
	}
	require.NoError(t, ctx.lockMasterSpidersWrite())
	require.Equal(t, 1, w1.Db.Stats().InUse)
	require.Equal(t, 1, w2.Db.Stats().InUse)

	require.NoError(t, ctx.UnlockMasterSpiders())
	require.Equal(t, 0, w1.Db.Stats().InUse)
	require.Equal(t, 0, w2.Db.Stats().InUse)
	require.NoError(t, m1.ExpectationsWereMet())
	require.NoError(t, m2.ExpectationsWereMet())
}

// TestLockMasterSpidersWriteReborrowsAfterClientTimeout 验证客户端 FTWRL 超时丢弃临时连接后，次轮可直接从连接池借连成功。
func TestLockMasterSpidersWriteReborrowsAfterClientTimeout(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 40*time.Millisecond, 10*time.Millisecond)

	w1, m1 := newSpiderPoolMockNode(t)
	w2, m2 := newSpiderPoolMockNode(t)

	m1.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))

	m2.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("flush table with read lock;").
		WillDelayFor(200 * time.Millisecond).
		WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))

	ctx := &CutOverCtx{
		spidersConn:       map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
		masterSpidersConn: map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
	}
	require.NoError(t, ctx.lockMasterSpidersWrite())
	require.NoError(t, ctx.UnlockMasterSpiders())
	require.Equal(t, 0, w1.Db.Stats().InUse)
	require.Equal(t, 0, w2.Db.Stats().InUse)
	require.NoError(t, m1.ExpectationsWereMet())
	require.NoError(t, m2.ExpectationsWereMet())
}

// TestLockMasterSpidersWriteAbortsAndForceClosesOnRollbackUnlockFailure 验证首轮部分失败后若回滚解锁也失败，
// 立即熔断终止后续轮次、强关该节点连接池并清理双 map，且此时 defer UnlockMasterSpiders 安全空返回。
func TestLockMasterSpidersWriteAbortsAndForceClosesOnRollbackUnlockFailure(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 10*time.Millisecond)

	db1, m1, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	w1 := &native.DbWorker{Db: db1, ServerVersion: "5.7.20"}
	w2, m2 := newSpiderPoolMockNode(t)

	// 节点 1 加锁成功但回滚 unlock tables 失败 -> 必须强关 db1 并中止第 2/3 轮重试
	m1.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("unlock tables").WillReturnError(errors.New("rollback unlock hung"))
	m1.ExpectClose()

	// 节点 2 首轮加锁失败
	m2.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("flush table with read lock;").WillReturnError(errors.New("Error 1205: Lock wait timeout exceeded"))

	ctx := &CutOverCtx{
		spidersConn:       map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
		masterSpidersConn: map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
	}

	lerr := ctx.lockMasterSpidersWrite()
	require.Error(t, lerr)
	require.Contains(t, lerr.Error(), "rollback unlock failed")
	require.Empty(t, ctx.masterSpidersLockConn)
	_, inMaster := ctx.masterSpidersConn["127.0.0.1:25000"]
	_, inAll := ctx.spidersConn["127.0.0.1:25000"]
	require.False(t, inMaster)
	require.False(t, inAll)
	require.NoError(t, ctx.UnlockMasterSpiders())
	require.Equal(t, 0, w2.Db.Stats().InUse)
	require.NoError(t, m1.ExpectationsWereMet())
	require.NoError(t, m2.ExpectationsWereMet())
}

// TestUnlockMasterSpidersContinuesOnFailureAndForceClosesFailedPool 验证单节点连续 3 次解锁失败不阻断其余节点解锁，且强关失败节点连接池并去重清理双 map。
func TestUnlockMasterSpidersContinuesOnFailureAndForceClosesFailedPool(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 10*time.Millisecond)

	db1, m1, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	c1, err := db1.Conn(context.Background())
	require.NoError(t, err)
	w1 := &native.DbWorker{Db: db1, ServerVersion: "5.7.20"}

	w2, m2 := newSpiderPoolMockNode(t)
	c2, err := w2.Db.Conn(context.Background())
	require.NoError(t, err)

	m1.ExpectExec("unlock tables").WillReturnError(errors.New("conn hung 1"))
	m1.ExpectExec("unlock tables").WillReturnError(errors.New("conn hung 2"))
	m1.ExpectExec("unlock tables").WillReturnError(errors.New("conn hung 3"))
	m1.ExpectClose()

	m2.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))

	ctx := &CutOverCtx{
		spidersConn:           map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
		masterSpidersConn:     map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
		masterSpidersLockConn: map[string]*sql.Conn{"127.0.0.1:25000": c1, "127.0.0.2:25000": c2},
	}

	uerr := ctx.UnlockMasterSpiders()
	require.Error(t, uerr)
	require.Contains(t, uerr.Error(), "unlock lock tables at 127.0.0.1:25000 failed")
	require.NoError(t, m1.ExpectationsWereMet())
	require.NoError(t, m2.ExpectationsWereMet())
	require.Empty(t, ctx.masterSpidersLockConn)
	_, inMaster := ctx.masterSpidersConn["127.0.0.1:25000"]
	_, inAll := ctx.spidersConn["127.0.0.1:25000"]
	require.False(t, inMaster)
	require.False(t, inAll)
	require.Equal(t, 0, w2.Db.Stats().InUse)
}

// TestUnlockAbortsRetriesOnUnusableConn 验证专用持锁连接遇到 mysql.ErrInvalidConn 后立即中止重试并强关连接池。
func TestUnlockAbortsRetriesOnUnusableConn(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 50*time.Millisecond)

	db2, m2, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	c2, err := db2.Conn(context.Background())
	require.NoError(t, err)
	w2 := &native.DbWorker{Db: db2, ServerVersion: "5.7.20"}

	m2.ExpectExec("unlock tables").WillReturnError(mysql.ErrInvalidConn)
	m2.ExpectClose()
	ctxUnlock := &CutOverCtx{
		spidersConn:           map[string]*native.DbWorker{"127.0.0.2:25000": w2},
		masterSpidersConn:     map[string]*native.DbWorker{"127.0.0.2:25000": w2},
		masterSpidersLockConn: map[string]*sql.Conn{"127.0.0.2:25000": c2},
	}
	err = ctxUnlock.UnlockMasterSpiders()
	require.ErrorIs(t, err, mysql.ErrInvalidConn)
	require.NoError(t, m2.ExpectationsWereMet())
	require.Empty(t, ctxUnlock.masterSpidersLockConn)
}
