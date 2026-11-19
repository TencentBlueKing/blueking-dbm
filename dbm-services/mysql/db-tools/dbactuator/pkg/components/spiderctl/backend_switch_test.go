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
	"database/sql"
	"errors"
	"path/filepath"
	"testing"
	"time"

	"github.com/DATA-DOG/go-sqlmock"
	"github.com/gofrs/flock"
	"github.com/stretchr/testify/require"

	"dbm-services/mysql/db-tools/dbactuator/pkg/components"
	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
)

// TestConnTdbctlReturnsErrorWithoutPanicOnDialFailure 验证中控建连失败时返回错误而非空指针解引用 panic。
func TestConnTdbctlReturnsErrorWithoutPanicOnDialFailure(t *testing.T) {
	gp := &components.GeneralParam{}
	gp.RuntimeAccountParam.AdminUser = "admin"
	gp.RuntimeAccountParam.AdminPwd = "pwd"
	comp := &SpiderClusterBackendSwitchComp{
		GeneralParam: gp,
		Params: &SpiderRemotedbSwitchParam{
			Host: "127.0.0.1",
			Port: 1, // 不可达端口，触发建连失败
		},
	}
	err := comp.connTdbctl()
	require.Error(t, err)
	require.Nil(t, comp.tdbCtlConn)
}

// TestCutOverSkipsRouteRollbackWhenFlushTablesFails 验证 Step 1 flushTables 失败（尚未修改路由）时不执行任何路由回滚 SQL。
func TestCutOverSkipsRouteRollbackWhenFlushTablesFails(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 5*time.Millisecond)

	tdbctlDB, tdbctlMock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = tdbctlDB.Close() })

	w1, c1, m1 := newSpiderLockMockNode(t)
	m1.ExpectExec("FLUSH TABLES").WillReturnError(errors.New("flush err 1"))
	m1.ExpectExec("FLUSH TABLES").WillReturnError(errors.New("flush err 2"))
	m1.ExpectExec("FLUSH TABLES").WillReturnError(errors.New("flush err 3"))

	// tdbctlMock 不注册任何路由回滚 SQL 期望；如果 defer 误触发回滚，sqlmock 会立即报错
	comp := &SpiderClusterBackendSwitchComp{
		Params: &SpiderRemotedbSwitchParam{Force: false},
		runtimeCtx: runtimeCtx{
			CutOverCtx: CutOverCtx{
				tdbCtlConn:               &native.TdbctlDbWork{DbWorker: native.DbWorker{Db: tdbctlDB}},
				spidersConn:              map[string]*native.DbWorker{"127.0.0.1:25000": w1},
				masterSpidersLockConn:    map[string]*sql.Conn{"127.0.0.1:25000": c1},
				primaryShardrollbackSqls: []string{"TDBCTL ALTER NODE SPT0 OPTIONS(host '1.1.1.1', port 3306) WITH SYNC;"},
				fdLock:                   flock.New(filepath.Join(t.TempDir(), ".cutover.lock")),
			},
		},
	}

	err = comp.CutOver()
	require.Error(t, err)
	require.Contains(t, err.Error(), "flush tables at 127.0.0.1:25000")
	require.NoError(t, m1.ExpectationsWereMet())
	require.NoError(t, tdbctlMock.ExpectationsWereMet())
}

// TestRecordBinLogPosRejectsEmptyBinlogFile 验证从库未开启 binlog（SHOW MASTER STATUS 返回空行）时明确报错拦截。
func TestRecordBinLogPosRejectsEmptyBinlogFile(t *testing.T) {
	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })

	mock.ExpectQuery("show master status;").WillReturnRows(sqlmock.NewRows([]string{"File", "Position"}))

	comp := &SpiderClusterBackendSwitchComp{
		Params: &SpiderRemotedbSwitchParam{
			SwitchPairs: []SwitchUnit{
				{
					Master: Instance{Host: "127.0.0.1", Port: 3306},
					Slave:  Instance{Host: "127.0.0.2", Port: 3306},
				},
			},
		},
		runtimeCtx: runtimeCtx{
			slavesConn: map[IPPORT]*native.DbWorker{
				"127.0.0.2:3306": {Db: db, ServerVersion: "5.7.20"},
			},
		},
	}

	err = comp.recordBinLogPos()
	require.Error(t, err)
	require.Contains(t, err.Error(), "empty binlog file")
	require.NoError(t, mock.ExpectationsWereMet())
}

// TestChangeMasterToNewMasterRejectsMissingConnOrEmptyPos 验证缺失新从库连接或位点为空时返回明确错误而非空指针 panic。
func TestChangeMasterToNewMasterRejectsMissingConnOrEmptyPos(t *testing.T) {
	gp := &components.GeneralParam{}
	gp.RuntimeAccountParam.ReplUser = "repl"
	gp.RuntimeAccountParam.ReplPwd = "pwd"
	comp := &SpiderClusterBackendSwitchComp{
		GeneralParam: gp,
		Params: &SpiderRemotedbSwitchParam{
			SwitchPairs: []SwitchUnit{
				{
					Master: Instance{Host: "127.0.0.1", Port: 3306},
					Slave:  Instance{Host: "127.0.0.2", Port: 3306},
				},
			},
		},
		runtimeCtx: runtimeCtx{
			newSlavesConn: map[IPPORT]*native.DbWorker{},
		},
	}

	err := comp.ChangeMasterToNewMaster()
	require.Error(t, err)
	require.Contains(t, err.Error(), "not found in newSlavesConn")

	// 连接存在但位点文件为空时同样应拦截
	comp.newSlavesConn["127.0.0.1:3306"] = &native.DbWorker{}
	comp.newMasterPosInfos = map[string]native.MasterStatusResp{
		"127.0.0.2:3306": {File: "", Position: 0},
	}
	err = comp.ChangeMasterToNewMaster()
	require.Error(t, err)
	require.Contains(t, err.Error(), "missing or empty binlog file")
}

// TestCutOverSlaveAcquiresAndReleasesFileLock 验证 CutOverSlave 校验 SQL 非空并正确获取和释放文件锁。
func TestCutOverSlaveAcquiresAndReleasesFileLock(t *testing.T) {
	lockPath := filepath.Join(t.TempDir(), ".cutover.lock")
	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })

	// 1. 空 SQL 列表应直接报错
	comp := &SpiderClusterBackendSwitchComp{
		runtimeCtx: runtimeCtx{
			CutOverCtx: CutOverCtx{
				tdbCtlConn: &native.TdbctlDbWork{DbWorker: native.DbWorker{Db: db}},
				fdLock:     flock.New(lockPath),
			},
		},
	}
	require.Error(t, comp.CutOverSlave())

	// 2. 正常执行：走通加文件锁 -> ExecMore -> FLUSH ROUTING CACHE -> 释放文件锁
	sqlStmt := "TDBCTL ALTER NODE SPT_SLAVE0 OPTIONS(host '1.1.1.1', port 3306) WITH SYNC;"
	comp.slaveShardSwitchSqls = []string{sqlStmt}
	mock.ExpectExec(sqlStmt).WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("TDBCTL FLUSH ROUTING CACHE;").WillReturnResult(sqlmock.NewResult(0, 0))

	require.NoError(t, comp.CutOverSlave())
	require.NoError(t, mock.ExpectationsWereMet())

	// 校验文件锁已正确释放（另一个 flock 实例能立即加锁成功）
	probeLock := flock.New(lockPath)
	locked, lerr := probeLock.TryLock()
	require.NoError(t, lerr)
	require.True(t, locked)
	_ = probeLock.Unlock()
}
