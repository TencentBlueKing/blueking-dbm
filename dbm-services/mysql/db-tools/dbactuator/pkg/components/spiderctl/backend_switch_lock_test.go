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
	origDelay := spiderLockRetryDelay

	spiderSetupOpTimeout = 100 * time.Millisecond
	spiderFTWRLOpTimeout = ftwrlTimeout
	spiderFlushOpTimeout = 100 * time.Millisecond
	spiderUnlockOpTimeout = 100 * time.Millisecond
	spiderLockRetryDelay = retryDelay

	t.Cleanup(func() {
		spiderSetupOpTimeout = origSetup
		spiderFTWRLOpTimeout = origFTWRL
		spiderFlushOpTimeout = origFlush
		spiderUnlockOpTimeout = origUnlock
		spiderLockRetryDelay = origDelay
	})
}

func newSpiderLockMockNode(t *testing.T) (*native.DbWorker, *sql.Conn, sqlmock.Sqlmock) {
	t.Helper()
	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })

	conn, err := db.Conn(context.Background())
	require.NoError(t, err)
	t.Cleanup(func() { _ = conn.Close() })

	return &native.DbWorker{Db: db, ServerVersion: "5.7.20"}, conn, mock
}

// TestFlushTablesAtEverySpiderNodeConcurrentRetry 验证并发 FLUSH TABLES 在单节点瞬时报错后可重试恢复。
func TestFlushTablesAtEverySpiderNodeConcurrentRetry(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 10*time.Millisecond)

	w1, c1, m1 := newSpiderLockMockNode(t)
	w2, c2, m2 := newSpiderLockMockNode(t)

	// 节点 1 首次失败、第 2 次重试成功；节点 2 一次成功
	m1.ExpectExec("FLUSH TABLES").WillReturnError(errors.New("transient flush err"))
	m1.ExpectExec("FLUSH TABLES").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("FLUSH TABLES").WillReturnResult(sqlmock.NewResult(0, 0))

	ctx := &CutOverCtx{
		spidersConn:           map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
		masterSpidersLockConn: map[string]*sql.Conn{"127.0.0.1:25000": c1, "127.0.0.2:25000": c2},
	}
	require.NoError(t, ctx.flushTablesAtEverySpiderNode())
	require.NoError(t, m1.ExpectationsWereMet())
	require.NoError(t, m2.ExpectationsWereMet())
}

// TestLockMasterSpidersWritePartialFailureRollbacksAndRetries 验证首轮部分节点 1205 锁超时后会先释放已锁节点，并在次轮复用健康连接加锁成功。
func TestLockMasterSpidersWritePartialFailureRollbacksAndRetries(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 10*time.Millisecond)

	w1, c1, m1 := newSpiderLockMockNode(t)
	w2, c2, m2 := newSpiderLockMockNode(t)

	// 第 1 轮：节点 1 加锁成功 -> 因节点 2 失败触发回滚 unlock tables；第 2 轮加锁成功
	m1.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))

	// 第 1 轮：节点 2 服务端 1205 锁等待超时 -> SELECT 1 探活正常（复用原连接）-> 第 2 轮加锁成功
	m2.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("flush table with read lock;").WillReturnError(errors.New("Error 1205: Lock wait timeout exceeded"))
	m2.ExpectExec("SELECT 1").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))

	ctx := &CutOverCtx{
		spidersConn:           map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
		masterSpidersLockConn: map[string]*sql.Conn{"127.0.0.1:25000": c1, "127.0.0.2:25000": c2},
	}
	require.NoError(t, ctx.lockMasterSpidersWrite())
	require.NoError(t, m1.ExpectationsWereMet())
	require.NoError(t, m2.ExpectationsWereMet())
}

// TestLockMasterSpidersWriteReborrowsBrokenConnAfterClientTimeout 验证客户端 ctx 超时导致 *sql.Conn 失活后，主协程能从 spidersConn 重借连接并在次轮成功。
func TestLockMasterSpidersWriteReborrowsBrokenConnAfterClientTimeout(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 40*time.Millisecond, 10*time.Millisecond)

	w1, c1, m1 := newSpiderLockMockNode(t)
	w2, c2, m2 := newSpiderLockMockNode(t)

	// 节点 1：第 1 轮成功 -> 回滚解锁 -> 第 2 轮成功
	m1.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m1.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))

	// 节点 2：第 1 轮客户端 ctx 超时（40ms < 200ms）导致旧 *sql.Conn 失效 -> SELECT 1 失败 -> 从 spidersConn 重借新连接并在第 2 轮成功
	m2.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("flush table with read lock;").
		WillDelayFor(200 * time.Millisecond).
		WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))

	ctx := &CutOverCtx{
		spidersConn:           map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
		masterSpidersLockConn: map[string]*sql.Conn{"127.0.0.1:25000": c1, "127.0.0.2:25000": c2},
	}
	require.NoError(t, ctx.lockMasterSpidersWrite())
	require.NoError(t, m1.ExpectationsWereMet())
	require.NoError(t, m2.ExpectationsWereMet())
}

// TestUnlockMasterSpidersContinuesOnFailureAndForceClosesFailedPool 验证单节点连续 3 次解锁失败不阻断其余节点解锁，且会强关失败节点的底层连接池。
func TestUnlockMasterSpidersContinuesOnFailureAndForceClosesFailedPool(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 10*time.Millisecond)

	db1, m1, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	c1, err := db1.Conn(context.Background())
	require.NoError(t, err)
	w1 := &native.DbWorker{Db: db1, ServerVersion: "5.7.20"}

	w2, c2, m2 := newSpiderLockMockNode(t)

	// 节点 1 连续 3 次 unlock tables 失败，必须强制关闭底层 db1 连接池，且绝不阻断节点 2 解锁
	m1.ExpectExec("unlock tables").WillReturnError(errors.New("conn hung 1"))
	m1.ExpectExec("unlock tables").WillReturnError(errors.New("conn hung 2"))
	m1.ExpectExec("unlock tables").WillReturnError(errors.New("conn hung 3"))
	m1.ExpectClose()

	m2.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))

	ctx := &CutOverCtx{
		spidersConn:           map[string]*native.DbWorker{"127.0.0.1:25000": w1, "127.0.0.2:25000": w2},
		masterSpidersLockConn: map[string]*sql.Conn{"127.0.0.1:25000": c1, "127.0.0.2:25000": c2},
	}

	uerr := ctx.UnlockMasterSpiders()
	require.Error(t, uerr)
	require.Contains(t, uerr.Error(), "unlock lock tables at 127.0.0.1:25000 failed")
	require.NoError(t, m1.ExpectationsWereMet())
	require.NoError(t, m2.ExpectationsWereMet())
	require.Empty(t, ctx.masterSpidersLockConn)
}

// TestFlushAndUnlockAbortRetriesOnUnusableConn 验证专用连接出现 mysql.ErrInvalidConn 或 ctx 超时后立即停止重试（避免死连接空等）。
func TestFlushAndUnlockAbortRetriesOnUnusableConn(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 50*time.Millisecond)

	// 1. FLUSH TABLES 遇到 mysql.ErrInvalidConn 只应执行 1 次
	w1, c1, m1 := newSpiderLockMockNode(t)
	m1.ExpectExec("FLUSH TABLES").WillReturnError(mysql.ErrInvalidConn)
	ctxFlush := &CutOverCtx{
		spidersConn:           map[string]*native.DbWorker{"127.0.0.1:25000": w1},
		masterSpidersLockConn: map[string]*sql.Conn{"127.0.0.1:25000": c1},
	}
	err := ctxFlush.flushTablesAtEverySpiderNode()
	require.ErrorIs(t, err, mysql.ErrInvalidConn)
	require.NoError(t, m1.ExpectationsWereMet())

	// 2. UnlockMasterSpiders 遇到 mysql.ErrInvalidConn 只应执行 1 次并直接强关连接池
	db2, m2, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	c2, err := db2.Conn(context.Background())
	require.NoError(t, err)
	w2 := &native.DbWorker{Db: db2, ServerVersion: "5.7.20"}

	m2.ExpectExec("unlock tables").WillReturnError(mysql.ErrInvalidConn)
	m2.ExpectClose()
	ctxUnlock := &CutOverCtx{
		spidersConn:           map[string]*native.DbWorker{"127.0.0.2:25000": w2},
		masterSpidersLockConn: map[string]*sql.Conn{"127.0.0.2:25000": c2},
	}
	err = ctxUnlock.UnlockMasterSpiders()
	require.ErrorIs(t, err, mysql.ErrInvalidConn)
	require.NoError(t, m2.ExpectationsWereMet())
	require.Empty(t, ctxUnlock.masterSpidersLockConn)
}
