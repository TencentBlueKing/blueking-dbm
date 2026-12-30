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

	w1, m1 := newSpiderPoolMockNode(t)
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
				masterSpidersConn:        map[string]*native.DbWorker{"127.0.0.1:25000": w1},
				primaryShardSwitchSqls:   []string{"TDBCTL ALTER NODE SPT0 OPTIONS(host '2.2.2.2', port 3306) WITH SYNC;"},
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

	err = comp.recordBinlogPosRequired(comp.slavesConn, comp.requiredSlaveAddrs(), spiderRecordPosOpTimeout)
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

	// 2. 正常执行：走通加文件锁 -> execRouteSQLs -> FLUSH ROUTING CACHE -> CHECK ROUTING -> 释放文件锁
	sqlStmt := "TDBCTL ALTER NODE SPT_SLAVE0 OPTIONS(host '1.1.1.1', port 3306) WITH SYNC;"
	comp.slaveShardSwitchSqls = []string{sqlStmt}
	mock.ExpectExec(sqlStmt).WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("TDBCTL FLUSH ROUTING CACHE;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("TDBCTL CHECK ROUTING;").WillReturnResult(sqlmock.NewResult(0, 0))

	require.NoError(t, comp.CutOverSlave())
	require.NoError(t, mock.ExpectationsWereMet())

	// 校验文件锁已正确释放（另一个 flock 实例能立即加锁成功）
	probeLock := flock.New(lockPath)
	locked, lerr := probeLock.TryLock()
	require.NoError(t, lerr)
	require.True(t, locked)
	_ = probeLock.Unlock()
}

// TestCutOverNormalGlobalOrderStopsReplBeforeUnlock 验证 runCutoverNormal 严格按全局顺序执行：
// FLUSH TABLES -> ALTER NODE -> FTWRL -> checkReplicationStatus -> STOP SLAVE -> SHOW MASTER STATUS -> FLUSH ROUTING CACHE -> UNLOCK TABLES。
// 通过让所有组件共享同一按序校验的 sqlmock 实例，消除多 mock 无法校验跨节点顺序的盲区。
func TestCutOverNormalGlobalOrderStopsReplBeforeUnlock(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 5*time.Millisecond)

	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })

	sharedWorker := &native.DbWorker{Db: db, ServerVersion: "5.7.20"}
	switchSQL := "TDBCTL ALTER NODE SPT0 OPTIONS(host '127.0.0.2', port 3306) WITH SYNC;"

	// 1. 切换前快照查询
	mock.ExpectQuery("select * from  mysql.servers").WillReturnRows(sqlmock.NewRows([]string{"Server_name", "Host", "Port"}))
	// 2. Step 1: FLUSH TABLES
	mock.ExpectExec("FLUSH TABLES").WillReturnResult(sqlmock.NewResult(0, 0))
	// 3. Step 2: ALTER NODE WITH SYNC
	mock.ExpectExec(switchSQL).WillReturnResult(sqlmock.NewResult(0, 0))
	// 4. Step 3: 借连设置 lock_wait_timeout + FTWRL
	mock.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	// 5. checkReplicationStatus
	mock.ExpectQuery("show slave status;").WillReturnRows(
		sqlmock.NewRows([]string{"Slave_IO_Running", "Slave_SQL_Running"}).AddRow("Yes", "Yes"),
	)
	mock.ExpectQuery("show global variables like 'max_binlog_size'").WillReturnRows(
		sqlmock.NewRows([]string{"Variable_name", "Value"}).AddRow("max_binlog_size", "1073741824"),
	)
	mock.ExpectQuery("show slave status;").WillReturnRows(
		sqlmock.NewRows([]string{"Master_Log_File", "Relay_Master_Log_File", "Read_Master_Log_Pos", "Exec_Master_Log_Pos"}).
			AddRow("mysql-bin.000001", "mysql-bin.000001", 1024, 1024),
	)
	// 6. Step 4: 持锁期间先 STOP SLAVE，再 SHOW MASTER STATUS
	mock.ExpectExec("stop slave;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("show master status;").WillReturnRows(
		sqlmock.NewRows([]string{"File", "Position", "Executed_Gtid_Set"}).AddRow("mysql-bin.000010", 2048, "uuid:1-3"),
	)
	// 7. Step 5: FLUSH ROUTING CACHE
	mock.ExpectExec("TDBCTL FLUSH ROUTING CACHE;").WillReturnResult(sqlmock.NewResult(0, 0))
	// 8. runCutoverNormal defer: UNLOCK TABLES（必须在 STOP SLAVE 和 FLUSH ROUTING CACHE 之后）
	mock.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))
	// 9. 切换后 CHECK ROUTING + 快照对比
	mock.ExpectExec("TDBCTL CHECK ROUTING;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("select * from  mysql.servers").WillReturnRows(sqlmock.NewRows([]string{"Server_name", "Host", "Port"}))

	comp := &SpiderClusterBackendSwitchComp{
		Params: &SpiderRemotedbSwitchParam{
			Force: false,
			SwitchPairs: []SwitchUnit{
				{
					Master: Instance{Host: "127.0.0.1", Port: 3306},
					Slave:  Instance{Host: "127.0.0.2", Port: 3306},
				},
			},
		},
		runtimeCtx: runtimeCtx{
			CutOverCtx: CutOverCtx{
				tdbCtlConn:             &native.TdbctlDbWork{DbWorker: *sharedWorker},
				spidersConn:            map[string]*native.DbWorker{"127.0.0.1:25000": sharedWorker},
				masterSpidersConn:      map[string]*native.DbWorker{"127.0.0.1:25000": sharedWorker},
				primaryShardSwitchSqls: []string{switchSQL},
				fdLock:                 flock.New(filepath.Join(t.TempDir(), ".cutover.lock")),
			},
			slavesConn: map[IPPORT]*native.DbWorker{"127.0.0.2:3306": sharedWorker},
		},
	}

	require.NoError(t, comp.CutOver())
	require.NoError(t, mock.ExpectationsWereMet())
	require.Equal(t, 0, db.Stats().InUse)
}

// TestCutOverNormalRestoresReplOnRecordBinlogFailure 验证 phaseRouteAltered 阶段 collectBinlogPos 失败时，
// 依次执行 UNLOCK TABLES -> 回滚路由 -> START SLAVE 恢复复制。
func TestCutOverNormalRestoresReplOnRecordBinlogFailure(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 5*time.Millisecond)

	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })

	sharedWorker := &native.DbWorker{Db: db, ServerVersion: "5.7.20"}
	switchSQL := "TDBCTL ALTER NODE SPT0 OPTIONS(host '127.0.0.2', port 3306) WITH SYNC;"
	rollbackSQL := "TDBCTL ALTER NODE SPT0 OPTIONS(host '127.0.0.1', port 3306) WITH SYNC;"

	mock.ExpectQuery("select * from  mysql.servers").WillReturnRows(sqlmock.NewRows([]string{"Server_name", "Host", "Port"}))
	mock.ExpectExec("FLUSH TABLES").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec(switchSQL).WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("show slave status;").WillReturnRows(
		sqlmock.NewRows([]string{"Slave_IO_Running", "Slave_SQL_Running"}).AddRow("Yes", "Yes"),
	)
	mock.ExpectQuery("show global variables like 'max_binlog_size'").WillReturnRows(
		sqlmock.NewRows([]string{"Variable_name", "Value"}).AddRow("max_binlog_size", "1073741824"),
	)
	mock.ExpectQuery("show slave status;").WillReturnRows(
		sqlmock.NewRows([]string{"Master_Log_File", "Relay_Master_Log_File", "Read_Master_Log_Pos", "Exec_Master_Log_Pos"}).
			AddRow("mysql-bin.000001", "mysql-bin.000001", 1024, 1024),
	)
	mock.ExpectExec("stop slave;").WillReturnResult(sqlmock.NewResult(0, 0))
	// SHOW MASTER STATUS 失败触发回滚
	mock.ExpectQuery("show master status;").WillReturnError(errors.New("show master status err"))
	// 严格顺序：先解锁 Spider -> 再回滚路由（phaseRouteAltered 跳过 FLUSH ROUTING）-> 再 START SLAVE 恢复复制
	mock.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec(rollbackSQL).WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("start slave;").WillReturnResult(sqlmock.NewResult(0, 0))

	comp := &SpiderClusterBackendSwitchComp{
		Params: &SpiderRemotedbSwitchParam{
			Force: false,
			SwitchPairs: []SwitchUnit{
				{
					Master: Instance{Host: "127.0.0.1", Port: 3306},
					Slave:  Instance{Host: "127.0.0.2", Port: 3306},
				},
			},
		},
		runtimeCtx: runtimeCtx{
			CutOverCtx: CutOverCtx{
				tdbCtlConn:               &native.TdbctlDbWork{DbWorker: *sharedWorker},
				spidersConn:              map[string]*native.DbWorker{"127.0.0.1:25000": sharedWorker},
				masterSpidersConn:        map[string]*native.DbWorker{"127.0.0.1:25000": sharedWorker},
				primaryShardSwitchSqls:   []string{switchSQL},
				primaryShardrollbackSqls: []string{rollbackSQL},
				fdLock:                   flock.New(filepath.Join(t.TempDir(), ".cutover.lock")),
			},
			slavesConn: map[IPPORT]*native.DbWorker{"127.0.0.2:3306": sharedWorker},
		},
	}

	err = comp.CutOver()
	require.Error(t, err)
	require.Contains(t, err.Error(), "show master status err")
	require.NoError(t, mock.ExpectationsWereMet())
	require.Equal(t, 0, db.Stats().InUse)
}

// TestCutOverNormalSkipsRollbackAndStartSlaveWhenFlushRoutingFails 验证 FLUSH ROUTING CACHE 与 FORCE 均失败
// （phaseFlushingRouting）时，只解锁 Spider，严禁执行路由回滚也严禁执行 START SLAVE。
func TestCutOverNormalSkipsRollbackAndStartSlaveWhenFlushRoutingFails(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 5*time.Millisecond)

	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })

	sharedWorker := &native.DbWorker{Db: db, ServerVersion: "5.7.20"}
	switchSQL := "TDBCTL ALTER NODE SPT0 OPTIONS(host '127.0.0.2', port 3306) WITH SYNC;"
	rollbackSQL := "TDBCTL ALTER NODE SPT0 OPTIONS(host '127.0.0.1', port 3306) WITH SYNC;"

	mock.ExpectQuery("select * from  mysql.servers").WillReturnRows(sqlmock.NewRows([]string{"Server_name", "Host", "Port"}))
	mock.ExpectExec("FLUSH TABLES").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec(switchSQL).WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("show slave status;").WillReturnRows(
		sqlmock.NewRows([]string{"Slave_IO_Running", "Slave_SQL_Running"}).AddRow("Yes", "Yes"),
	)
	mock.ExpectQuery("show global variables like 'max_binlog_size'").WillReturnRows(
		sqlmock.NewRows([]string{"Variable_name", "Value"}).AddRow("max_binlog_size", "1073741824"),
	)
	mock.ExpectQuery("show slave status;").WillReturnRows(
		sqlmock.NewRows([]string{"Master_Log_File", "Relay_Master_Log_File", "Read_Master_Log_Pos", "Exec_Master_Log_Pos"}).
			AddRow("mysql-bin.000001", "mysql-bin.000001", 1024, 1024),
	)
	mock.ExpectExec("stop slave;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("show master status;").WillReturnRows(
		sqlmock.NewRows([]string{"File", "Position"}).AddRow("mysql-bin.000010", 2048),
	)
	// FLUSH ROUTING CACHE 3 次失败 + FLUSH ROUTING FORCE 3 次失败
	for i := 0; i < 3; i++ {
		mock.ExpectExec("TDBCTL FLUSH ROUTING CACHE;").WillReturnError(errors.New("cache err"))
	}
	for i := 0; i < 3; i++ {
		mock.ExpectExec("TDBCTL FLUSH ROUTING FORCE;").WillReturnError(errors.New("force err"))
	}
	// 仅执行 UNLOCK TABLES，不注册任何 rollbackSQL 或 start slave 期望
	mock.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))

	comp := &SpiderClusterBackendSwitchComp{
		Params: &SpiderRemotedbSwitchParam{
			Force: false,
			SwitchPairs: []SwitchUnit{
				{
					Master: Instance{Host: "127.0.0.1", Port: 3306},
					Slave:  Instance{Host: "127.0.0.2", Port: 3306},
				},
			},
		},
		runtimeCtx: runtimeCtx{
			CutOverCtx: CutOverCtx{
				tdbCtlConn:               &native.TdbctlDbWork{DbWorker: *sharedWorker},
				spidersConn:              map[string]*native.DbWorker{"127.0.0.1:25000": sharedWorker},
				masterSpidersConn:        map[string]*native.DbWorker{"127.0.0.1:25000": sharedWorker},
				primaryShardSwitchSqls:   []string{switchSQL},
				primaryShardrollbackSqls: []string{rollbackSQL},
				fdLock:                   flock.New(filepath.Join(t.TempDir(), ".cutover.lock")),
			},
			slavesConn: map[IPPORT]*native.DbWorker{"127.0.0.2:3306": sharedWorker},
		},
	}

	err = comp.CutOver()
	require.Error(t, err)
	require.Contains(t, err.Error(), "force err")
	require.NoError(t, mock.ExpectationsWereMet())
}

// TestCutOverForceContinuesWhenStopSlaveFails 验证强制容灾切换下 STOP SLAVE 失败时仅告警放行，绝不中止把路由回滚至死主。
func TestCutOverForceContinuesWhenStopSlaveFails(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 5*time.Millisecond)

	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })

	sharedWorker := &native.DbWorker{Db: db, ServerVersion: "8.4.0"}
	switchSQL := "TDBCTL ALTER NODE SPT0 OPTIONS(host '127.0.0.2', port 3306);"

	mock.ExpectQuery("select * from  mysql.servers").WillReturnRows(sqlmock.NewRows([]string{"Server_name", "Host", "Port"}))
	mock.ExpectExec(switchSQL).WillReturnResult(sqlmock.NewResult(0, 0))
	// 同时验证 MySQL 8.4.0 精确版本下使用 stop replica; 与 SHOW BINARY LOG STATUS;
	mock.ExpectExec("stop replica;").WillReturnError(context.DeadlineExceeded)
	mock.ExpectQuery("SHOW BINARY LOG STATUS;").WillReturnRows(
		sqlmock.NewRows([]string{"File", "Position"}).AddRow("mysql-bin.000010", 2048),
	)
	mock.ExpectExec("TDBCTL FLUSH ROUTING FORCE;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("TDBCTL CHECK ROUTING;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("select * from  mysql.servers").WillReturnRows(sqlmock.NewRows([]string{"Server_name", "Host", "Port"}))

	comp := &SpiderClusterBackendSwitchComp{
		Params: &SpiderRemotedbSwitchParam{
			Force: true,
			SwitchPairs: []SwitchUnit{
				{
					Master: Instance{Host: "127.0.0.1", Port: 3306},
					Slave:  Instance{Host: "127.0.0.2", Port: 3306},
				},
			},
		},
		runtimeCtx: runtimeCtx{
			CutOverCtx: CutOverCtx{
				tdbCtlConn:             &native.TdbctlDbWork{DbWorker: *sharedWorker},
				primaryShardSwitchSqls: []string{switchSQL},
				fdLock:                 flock.New(filepath.Join(t.TempDir(), ".cutover.lock")),
			},
			slavesConn: map[IPPORT]*native.DbWorker{"127.0.0.2:3306": sharedWorker},
		},
	}

	require.NoError(t, comp.CutOver())
	require.NoError(t, mock.ExpectationsWereMet())
}

// TestCutOverWrapsSanitizedRollbackErrAndStillRestoresRepl 验证 phaseRouteAltered 阶段当回滚 SQL 也失败时：
// 1) 回滚错误被并入 CutOver() 返回值且明文密码已自动脱敏；
// 2) 因内存路由从未刷新（流量仍在旧主），依然会执行 START SLAVE 恢复复制。
func TestCutOverWrapsSanitizedRollbackErrAndStillRestoresRepl(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 5*time.Millisecond)

	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })

	sharedWorker := &native.DbWorker{Db: db, ServerVersion: "5.7.20"}
	switchSQL := "TDBCTL ALTER NODE SPT0 OPTIONS(user 'u', password 'secret_new', host '127.0.0.2', port 3306) WITH SYNC;"
	rollbackSQL := "TDBCTL ALTER NODE SPT0 OPTIONS(user 'u', password 'secret_old', host '127.0.0.1', port 3306) WITH SYNC;"

	mock.ExpectQuery("select * from  mysql.servers").WillReturnRows(sqlmock.NewRows([]string{"Server_name", "Host", "Port"}))
	mock.ExpectExec("FLUSH TABLES").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec(switchSQL).WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("show slave status;").WillReturnRows(
		sqlmock.NewRows([]string{"Slave_IO_Running", "Slave_SQL_Running"}).AddRow("Yes", "Yes"),
	)
	mock.ExpectQuery("show global variables like 'max_binlog_size'").WillReturnRows(
		sqlmock.NewRows([]string{"Variable_name", "Value"}).AddRow("max_binlog_size", "1073741824"),
	)
	mock.ExpectQuery("show slave status;").WillReturnRows(
		sqlmock.NewRows([]string{"Master_Log_File", "Relay_Master_Log_File", "Read_Master_Log_Pos", "Exec_Master_Log_Pos"}).
			AddRow("mysql-bin.000001", "mysql-bin.000001", 1024, 1024),
	)
	mock.ExpectExec("stop slave;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("show master status;").WillReturnError(errors.New("pos query failed"))
	mock.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec(rollbackSQL).WillReturnError(errors.New("tdbctl lost"))
	mock.ExpectExec("start slave;").WillReturnResult(sqlmock.NewResult(0, 0))

	comp := &SpiderClusterBackendSwitchComp{
		Params: &SpiderRemotedbSwitchParam{
			Force: false,
			SwitchPairs: []SwitchUnit{
				{
					Master: Instance{Host: "127.0.0.1", Port: 3306},
					Slave:  Instance{Host: "127.0.0.2", Port: 3306},
				},
			},
		},
		runtimeCtx: runtimeCtx{
			CutOverCtx: CutOverCtx{
				tdbCtlConn:               &native.TdbctlDbWork{DbWorker: *sharedWorker},
				spidersConn:              map[string]*native.DbWorker{"127.0.0.1:25000": sharedWorker},
				masterSpidersConn:        map[string]*native.DbWorker{"127.0.0.1:25000": sharedWorker},
				primaryShardSwitchSqls:   []string{switchSQL},
				primaryShardrollbackSqls: []string{rollbackSQL},
				fdLock:                   flock.New(filepath.Join(t.TempDir(), ".cutover.lock")),
			},
			slavesConn: map[IPPORT]*native.DbWorker{"127.0.0.2:3306": sharedWorker},
		},
	}

	err = comp.CutOver()
	require.Error(t, err)
	require.Contains(t, err.Error(), "pos query failed")
	require.Contains(t, err.Error(), "rollback err:")
	require.Contains(t, err.Error(), "tdbctl lost")
	require.NotContains(t, err.Error(), "secret_old")
	require.NoError(t, mock.ExpectationsWereMet())
}

// TestCheckReplicationStatusConcurrentFailureTriggersRollbackWithoutStartSlave 验证并发 checkReplicationStatus
// 在某分片复制线程异常时触发 phaseRouteAltered 回滚（释放 FTWRL -> 回滚路由），且因尚未执行 STOP SLAVE 不会误发 START SLAVE。
func TestCheckReplicationStatusConcurrentFailureTriggersRollbackWithoutStartSlave(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 5*time.Millisecond)

	tdbctlDB, tdbctlMock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = tdbctlDB.Close() })

	spiderW, spiderMock := newSpiderPoolMockNode(t)
	okSlaveW, okSlaveMock := newSpiderPoolMockNode(t)
	badSlaveW, badSlaveMock := newSpiderPoolMockNode(t)

	switchSQL := "TDBCTL ALTER NODE SPT0 OPTIONS(host '127.0.0.2', port 3306) WITH SYNC;"
	rollbackSQL := "TDBCTL ALTER NODE SPT0 OPTIONS(host '127.0.0.1', port 3306) WITH SYNC;"

	tdbctlMock.ExpectQuery("select * from  mysql.servers").WillReturnRows(sqlmock.NewRows([]string{"Server_name", "Host", "Port"}))
	tdbctlMock.ExpectExec(switchSQL).WillReturnResult(sqlmock.NewResult(0, 0))
	tdbctlMock.ExpectExec(rollbackSQL).WillReturnResult(sqlmock.NewResult(0, 0))

	spiderMock.ExpectExec("FLUSH TABLES").WillReturnResult(sqlmock.NewResult(0, 0))
	spiderMock.ExpectExec("set lock_wait_timeout = 10;").WillReturnResult(sqlmock.NewResult(0, 0))
	spiderMock.ExpectExec("flush table with read lock;").WillReturnResult(sqlmock.NewResult(0, 0))
	spiderMock.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))

	// 分片 1 正常追平；分片 2 SQL 线程断开立即报错（两节点均不应收到 start slave;）
	okSlaveMock.ExpectQuery("show slave status;").WillReturnRows(
		sqlmock.NewRows([]string{"Slave_IO_Running", "Slave_SQL_Running"}).AddRow("Yes", "Yes"),
	)
	okSlaveMock.ExpectQuery("show global variables like 'max_binlog_size'").WillReturnRows(
		sqlmock.NewRows([]string{"Variable_name", "Value"}).AddRow("max_binlog_size", "1073741824"),
	)
	okSlaveMock.ExpectQuery("show slave status;").WillReturnRows(
		sqlmock.NewRows([]string{"Master_Log_File", "Relay_Master_Log_File", "Read_Master_Log_Pos", "Exec_Master_Log_Pos"}).
			AddRow("mysql-bin.000001", "mysql-bin.000001", 1024, 1024),
	)
	badSlaveMock.ExpectQuery("show slave status;").WillReturnRows(
		sqlmock.NewRows([]string{"Slave_IO_Running", "Slave_SQL_Running"}).AddRow("Yes", "No"),
	)

	comp := &SpiderClusterBackendSwitchComp{
		Params: &SpiderRemotedbSwitchParam{Force: false},
		runtimeCtx: runtimeCtx{
			CutOverCtx: CutOverCtx{
				tdbCtlConn:               &native.TdbctlDbWork{DbWorker: native.DbWorker{Db: tdbctlDB}},
				spidersConn:              map[string]*native.DbWorker{"127.0.0.1:25000": spiderW},
				masterSpidersConn:        map[string]*native.DbWorker{"127.0.0.1:25000": spiderW},
				primaryShardSwitchSqls:   []string{switchSQL},
				primaryShardrollbackSqls: []string{rollbackSQL},
				fdLock:                   flock.New(filepath.Join(t.TempDir(), ".cutover.lock.26000")),
			},
			slavesConn: map[IPPORT]*native.DbWorker{
				"127.0.0.2:3306": okSlaveW,
				"127.0.0.3:3306": badSlaveW,
			},
		},
	}

	err = comp.CutOver()
	require.Error(t, err)
	require.Contains(t, err.Error(), "replication status is abnormal")
	require.NoError(t, tdbctlMock.ExpectationsWereMet())
	require.NoError(t, spiderMock.ExpectationsWereMet())
	require.NoError(t, okSlaveMock.ExpectationsWereMet())
	require.NoError(t, badSlaveMock.ExpectationsWereMet())
}

// TestCutOverSlaveFallbackToForceAndSanitizesErr 验证 CutOverSlave：
// 1) FLUSH ROUTING CACHE 失败后降级 FLUSH ROUTING FORCE 自愈并执行 CHECK ROUTING；
// 2) execRouteSQLs 失败时自动脱敏明文密码并正确释放文件锁。
func TestCutOverSlaveFallbackToForceAndSanitizesErr(t *testing.T) {
	lockPath := filepath.Join(t.TempDir(), ".cutover.lock.26000")
	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })

	sqlStmt := "TDBCTL ALTER NODE SPT_SLAVE0 OPTIONS(user 'u', password 'slave_secret', host '1.1.1.1', port 3306) WITH SYNC;"
	comp := &SpiderClusterBackendSwitchComp{
		runtimeCtx: runtimeCtx{
			CutOverCtx: CutOverCtx{
				tdbCtlConn:           &native.TdbctlDbWork{DbWorker: native.DbWorker{Db: db}},
				slaveShardSwitchSqls: []string{sqlStmt},
				fdLock:               flock.New(lockPath),
			},
		},
	}

	// 1. execRouteSQLs 失败时脱敏密码并释放文件锁
	mock.ExpectExec(sqlStmt).WillReturnError(errors.New("syntax err"))
	err = comp.CutOverSlave()
	require.Error(t, err)
	require.Contains(t, err.Error(), "syntax err")
	require.NotContains(t, err.Error(), "slave_secret")

	// 2. FLUSH ROUTING CACHE 3 次失败后降级 FLUSH ROUTING FORCE 自愈成功并执行 CHECK ROUTING
	mock.ExpectExec(sqlStmt).WillReturnResult(sqlmock.NewResult(0, 0))
	for i := 0; i < 3; i++ {
		mock.ExpectExec("TDBCTL FLUSH ROUTING CACHE;").WillReturnError(errors.New("cache err"))
	}
	mock.ExpectExec("TDBCTL FLUSH ROUTING FORCE;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("TDBCTL CHECK ROUTING;").WillReturnResult(sqlmock.NewResult(0, 0))

	require.NoError(t, comp.CutOverSlave())
	require.NoError(t, mock.ExpectationsWereMet())

	probeLock := flock.New(lockPath)
	locked, lerr := probeLock.TryLock()
	require.NoError(t, lerr)
	require.True(t, locked)
	_ = probeLock.Unlock()
}

// TestExecuteCutoverEmptySwitchSQLsFailFast 验证 SwitchSQLs 为空或仅空白字符时，
// executeCutover 在获取文件锁与执行 FLUSH TABLES 之前直接快速失败返回。
func TestExecuteCutoverEmptySwitchSQLsFailFast(t *testing.T) {
	ctx := &CutOverCtx{} // fdLock / tdbCtlConn / masterSpidersConn 均为 nil，若未前置拦截将 panic
	for _, force := range []bool{false, true} {
		err := ctx.executeCutover(cutoverPlan{
			Force:      force,
			SwitchSQLs: []string{"", "   "},
		})
		require.Error(t, err)
		require.Contains(t, err.Error(), "switch route sqls is empty")
	}
}
