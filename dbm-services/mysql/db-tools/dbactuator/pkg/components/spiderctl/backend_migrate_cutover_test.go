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
	"bytes"
	"context"
	"errors"
	"fmt"
	"path/filepath"
	"regexp"
	"strconv"
	"testing"
	"time"

	"github.com/DATA-DOG/go-sqlmock"
	"github.com/gofrs/flock"
	"github.com/stretchr/testify/require"

	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
)

func newMockMySQLWorker(t *testing.T) (*native.DbWorker, sqlmock.Sqlmock) {
	t.Helper()
	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })
	return &native.DbWorker{Db: db, ServerVersion: "5.7.20"}, mock
}

// TestRecordBinlogPosContinuesOnErrorAndPerNodeTimeout 验证单实例报错或慢查询超时不阻塞同批次其余实例继续记录位点。
func TestRecordBinlogPosContinuesOnErrorAndPerNodeTimeout(t *testing.T) {
	var logBuf bytes.Buffer
	origLogger := logger.Default()
	logger.ResetDefault(logger.New(&logBuf, false, logger.InfoLevel))
	t.Cleanup(func() {
		logger.ResetDefault(origLogger)
	})

	errWorker, errMock := newMockMySQLWorker(t)
	errMock.ExpectQuery("show master status;").WillReturnError(errors.New("access denied"))

	slowWorker, slowMock := newMockMySQLWorker(t)
	slowMock.ExpectQuery("show master status;").
		WillDelayFor(300 * time.Millisecond).
		WillReturnRows(sqlmock.NewRows([]string{"File", "Position"}).AddRow("mysql-bin.000001", 100))

	okWorker, okMock := newMockMySQLWorker(t)
	okMock.ExpectQuery("show master status;").WillReturnRows(
		sqlmock.NewRows([]string{"File", "Position", "Executed_Gtid_Set"}).
			AddRow("mysql-bin.000012", 4096, "uuid-1:1-5"),
	)

	comp := &SpiderClusterBackendMigrateCutoverComp{}
	comp.destMasterConn = map[IPPORT]*native.DbWorker{
		"127.0.0.1:3306": errWorker,
		"127.0.0.2:3306": slowWorker,
		"127.0.0.3:3306": okWorker,
	}

	start := time.Now()
	comp.recordBinlogPosBestEffort(comp.destMasterConn, 40*time.Millisecond, 500*time.Millisecond)
	elapsed := time.Since(start)

	require.Less(t, elapsed, 250*time.Millisecond)
	require.NoError(t, errMock.ExpectationsWereMet())
	require.NoError(t, slowMock.ExpectationsWereMet())
	require.NoError(t, okMock.ExpectationsWereMet())

	logs := logBuf.String()
	require.Contains(t, logs, "127.0.0.1:3306 show master status failed access denied")
	require.Contains(t, logs, "127.0.0.2:3306 show master status failed")
	require.Contains(t, logs, "127.0.0.3:3306,current pos is  binlog_file:mysql-bin.000012,binlog_pos:4096,gtid_executed:uuid-1:1-5")
	require.Contains(t, logs, "record binlog pos finished: total=3, succeeded=1, failed=2, skipped=0")
}

// TestRecordBinlogPosTotalTimeoutStopsRemainingInstances 验证连续慢实例达到整步总超时后立即终止循环，避免耗时随分片数线性累加。
func TestRecordBinlogPosTotalTimeoutStopsRemainingInstances(t *testing.T) {
	var logBuf bytes.Buffer
	origLogger := logger.Default()
	logger.ResetDefault(logger.New(&logBuf, false, logger.InfoLevel))
	t.Cleanup(func() {
		logger.ResetDefault(origLogger)
	})

	// 6 个挂起实例，单实例超时 50ms；若无总超时会串行累加 6 * 50ms = 300ms，配置 totalTimeout=80ms 后最多跑 2 个即截断。
	comp := &SpiderClusterBackendMigrateCutoverComp{}
	comp.destMasterConn = make(map[IPPORT]*native.DbWorker, 6)
	for i := 1; i <= 6; i++ {
		w, mock := newMockMySQLWorker(t)
		mock.ExpectQuery("show master status;").
			WillDelayFor(300 * time.Millisecond).
			WillReturnRows(sqlmock.NewRows([]string{"File", "Position"}).AddRow("mysql-bin.000001", 100))
		comp.destMasterConn[fmt.Sprintf("127.0.0.1:%d", 3300+i)] = w
	}

	start := time.Now()
	comp.recordBinlogPosBestEffort(comp.destMasterConn, 50*time.Millisecond, 80*time.Millisecond)
	elapsed := time.Since(start)

	require.Less(t, elapsed, 250*time.Millisecond)
	logs := logBuf.String()
	require.Contains(t, logs, "record binlog pos total timeout")
	m := regexp.MustCompile(`total=6, succeeded=0, failed=(\d+), skipped=(\d+)`).FindStringSubmatch(logs)
	require.Len(t, m, 3, "unexpected summary log: %s", logs)
	failedCnt, err := strconv.Atoi(m[1])
	require.NoError(t, err)
	skippedCnt, err := strconv.Atoi(m[2])
	require.NoError(t, err)
	require.GreaterOrEqual(t, failedCnt, 1)
	require.Less(t, failedCnt, 6)
	require.Equal(t, 6-failedCnt, skippedCnt)
}

// TestMigrateCutoverStopReplPartialTimeoutRestoresAllAttempted 验证 stopReplBeforeCutover 中某节点客户端超时失败时，
// 回滚阶段会对所有已发起节点（含超时节点）幂等执行 START SLAVE，封堵服务端幽灵停止导致的静默断复制。
func TestMigrateCutoverStopReplPartialTimeoutRestoresAllAttempted(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 5*time.Millisecond)

	w1, m1 := newMockMySQLWorker(t)
	w2, m2 := newMockMySQLWorker(t)

	// 节点 1 停复制成功，节点 2 停复制客户端超时
	m1.ExpectExec("stop slave;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("stop slave;").WillReturnError(context.DeadlineExceeded)
	// 回滚时两个已发起节点都必须收到 START SLAVE
	m1.ExpectExec("start slave;").WillReturnResult(sqlmock.NewResult(0, 0))
	m2.ExpectExec("start slave;").WillReturnResult(sqlmock.NewResult(0, 0))

	ctx := &CutOverCtx{}
	attempted, err := ctx.stopReplBeforeCutover(map[IPPORT]*native.DbWorker{
		"127.0.0.1:3306": w1,
		"127.0.0.2:3306": w2,
	})
	require.Error(t, err)
	require.Len(t, attempted, 2)

	require.NoError(t, ctx.rollbackStoppedRepl(attempted))
	require.NoError(t, m1.ExpectationsWereMet())
	require.NoError(t, m2.ExpectationsWereMet())
}

// TestMigrateCutoverStopsReplBeforeRecordAndFlushAndSkipsRestoreOnFlushFail 验证迁移切换 CutOver：
// 1) 在持有 FTWRL 期间先 STOP SLAVE 再 collectBinlogPos（recordBinlogPosBestEffort）再 FLUSH ROUTING CACHE；
// 2) FLUSH ROUTING CACHE 与 FLUSH ROUTING FORCE 补救均失败（phaseFlushingRouting）时解锁 Spider，但严禁路由回滚与 START SLAVE。
func TestMigrateCutoverStopsReplBeforeRecordAndFlushAndSkipsRestoreOnFlushFail(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 5*time.Millisecond)

	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })

	sharedWorker := &native.DbWorker{Db: db, ServerVersion: "5.7.20"}
	alterSQL := "TDBCTL ALTER NODE SPT0 options(user 'u', password 'p', host '127.0.0.2', port 3306)  WITH SYNC ;"
	rollbackSQL := "TDBCTL ALTER NODE SPT0 options(user 'u', password 'p', host '127.0.0.1', port 3306) WITH SYNC ;"

	mock.ExpectQuery("select * from  mysql.servers").WillReturnRows(sqlmock.NewRows([]string{"Server_name", "Host", "Port"}))
	mock.ExpectExec("FLUSH TABLES").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec(alterSQL).WillReturnResult(sqlmock.NewResult(0, 0))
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
		sqlmock.NewRows([]string{"File", "Position", "Executed_Gtid_Set"}).AddRow("mysql-bin.000012", 4096, "uuid:1-5"),
	)
	for i := 0; i < 3; i++ {
		mock.ExpectExec("TDBCTL FLUSH ROUTING CACHE;").WillReturnError(errors.New("flush cache err"))
	}
	for i := 0; i < 3; i++ {
		mock.ExpectExec("TDBCTL FLUSH ROUTING FORCE;").WillReturnError(errors.New("flush force err"))
	}
	// phaseFlushingRouting：仅 UNLOCK TABLES，绝不回滚路由或 START SLAVE
	mock.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))

	comp := &SpiderClusterBackendMigrateCutoverComp{
		ctx: ctx{
			CutOverCtx: CutOverCtx{
				tdbCtlConn:               &native.TdbctlDbWork{DbWorker: *sharedWorker},
				spidersConn:              map[string]*native.DbWorker{"127.0.0.1:25000": sharedWorker},
				masterSpidersConn:        map[string]*native.DbWorker{"127.0.0.1:25000": sharedWorker},
				primaryShardrollbackSqls: []string{rollbackSQL},
				fdLock:                   flock.New(filepath.Join(t.TempDir(), ".cutover.lock.26000")),
			},
			destMasterConn: map[IPPORT]*native.DbWorker{"127.0.0.2:3306": sharedWorker},
			cutOverPairs: []CutOverPairs{
				{
					MasterSvr: native.Server{ServerName: "SPT0", Host: "127.0.0.1", Port: 3306},
					DestMaster: CutoverUnit{
						Host:     "127.0.0.2",
						Port:     3306,
						User:     "u",
						Password: "p",
					},
				},
			},
		},
	}

	err = comp.CutOver()
	require.Error(t, err)
	require.Contains(t, err.Error(), "flush force err")
	require.NoError(t, mock.ExpectationsWereMet())
	require.Equal(t, 0, db.Stats().InUse)
}

// TestMigrateCutoverFlushCacheFallbackToForceSucceeds 验证成对迁移切换在 FLUSH ROUTING CACHE 失败后可通过 FLUSH ROUTING FORCE 自愈完成。
func TestMigrateCutoverFlushCacheFallbackToForceSucceeds(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 5*time.Millisecond)

	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })

	sharedWorker := &native.DbWorker{Db: db, ServerVersion: "5.7.20"}
	alterSQL := "TDBCTL ALTER NODE SPT0 options(user 'u', password 'p', host '127.0.0.2', port 3306)  WITH SYNC ;"

	mock.ExpectQuery("select * from  mysql.servers").WillReturnRows(sqlmock.NewRows([]string{"Server_name", "Host", "Port"}))
	mock.ExpectExec("FLUSH TABLES").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec(alterSQL).WillReturnResult(sqlmock.NewResult(0, 0))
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
		sqlmock.NewRows([]string{"File", "Position", "Executed_Gtid_Set"}).AddRow("mysql-bin.000012", 4096, "uuid:1-5"),
	)
	for i := 0; i < 3; i++ {
		mock.ExpectExec("TDBCTL FLUSH ROUTING CACHE;").WillReturnError(errors.New("slave spider lock timeout"))
	}
	mock.ExpectExec("TDBCTL FLUSH ROUTING FORCE;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("TDBCTL CHECK ROUTING;").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("select * from  mysql.servers").WillReturnRows(sqlmock.NewRows([]string{"Server_name", "Host", "Port"}))

	comp := &SpiderClusterBackendMigrateCutoverComp{
		ctx: ctx{
			CutOverCtx: CutOverCtx{
				tdbCtlConn:        &native.TdbctlDbWork{DbWorker: *sharedWorker},
				spidersConn:       map[string]*native.DbWorker{"127.0.0.1:25000": sharedWorker},
				masterSpidersConn: map[string]*native.DbWorker{"127.0.0.1:25000": sharedWorker},
				fdLock:            flock.New(filepath.Join(t.TempDir(), ".cutover.lock.26000")),
			},
			destMasterConn: map[IPPORT]*native.DbWorker{"127.0.0.2:3306": sharedWorker},
			cutOverPairs: []CutOverPairs{
				{
					MasterSvr: native.Server{ServerName: "SPT0", Host: "127.0.0.1", Port: 3306},
					DestMaster: CutoverUnit{
						Host:     "127.0.0.2",
						Port:     3306,
						User:     "u",
						Password: "p",
					},
				},
			},
		},
	}

	require.NoError(t, comp.CutOver())
	require.NoError(t, mock.ExpectationsWereMet())
	require.Equal(t, 0, db.Stats().InUse)
}

// TestMigrateCutoverSkipsRollbackWhenFlushTablesFails 验证成对迁移切换在 Step 1 FLUSH TABLES 失败（phaseInit）时不误触发路由回滚 SQL。
func TestMigrateCutoverSkipsRollbackWhenFlushTablesFails(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 5*time.Millisecond)

	tdbctlDB, tdbctlMock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = tdbctlDB.Close() })

	w1, m1 := newSpiderPoolMockNode(t)
	m1.ExpectExec("FLUSH TABLES").WillReturnError(context.DeadlineExceeded)

	comp := &SpiderClusterBackendMigrateCutoverComp{
		ctx: ctx{
			CutOverCtx: CutOverCtx{
				tdbCtlConn:               &native.TdbctlDbWork{DbWorker: native.DbWorker{Db: tdbctlDB}},
				spidersConn:              map[string]*native.DbWorker{"127.0.0.1:25000": w1},
				masterSpidersConn:        map[string]*native.DbWorker{"127.0.0.1:25000": w1},
				primaryShardrollbackSqls: []string{"TDBCTL ALTER NODE SPT0 options(host '1.1.1.1', port 3306) WITH SYNC ;"},
				fdLock:                   flock.New(filepath.Join(t.TempDir(), ".cutover.lock.26000")),
			},
			cutOverPairs: []CutOverPairs{
				{
					MasterSvr:  native.Server{ServerName: "SPT0", Host: "1.1.1.1", Port: 3306},
					DestMaster: CutoverUnit{Host: "2.2.2.2", Port: 3306, User: "u", Password: "p"},
				},
			},
		},
	}

	err = comp.CutOver()
	require.ErrorIs(t, err, context.DeadlineExceeded)
	require.NoError(t, m1.ExpectationsWereMet())
	require.NoError(t, tdbctlMock.ExpectationsWereMet())
}

// TestMigrateCutoverRollsBackMasterAndSlaveShardsAndRestoresRepl 验证成对迁移（含远程从分片）在 phaseRouteAltered 阶段
// 因 STOP SLAVE 失败中止时：先释放 FTWRL -> 执行主从双分片回滚 SQL -> 对已发起停复制节点幂等执行 START SLAVE。
func TestMigrateCutoverRollsBackMasterAndSlaveShardsAndRestoresRepl(t *testing.T) {
	overrideSpiderTimeoutsForTest(t, 200*time.Millisecond, 5*time.Millisecond)

	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })

	sharedWorker := &native.DbWorker{Db: db, ServerVersion: "5.7.20"}
	masterSwitchSQL := "TDBCTL ALTER NODE SPT0 options(user 'u', password 'p', host '127.0.0.2', port 3306)  WITH SYNC ;"
	slaveSwitchSQL := "TDBCTL ALTER NODE SPT_SLAVE0 options(user 'u', password 'p', host '127.0.0.3', port 3306)  WITH SYNC ;"
	masterRbSQL := "TDBCTL ALTER NODE SPT0 options(user 'u', password 'p', host '127.0.0.1', port 3306) WITH SYNC ;"
	slaveRbSQL := "TDBCTL ALTER NODE SPT_SLAVE0 options(user 'u', password 'p', host '127.0.0.4', port 3306) WITH SYNC ;"

	mock.ExpectQuery("select * from  mysql.servers").WillReturnRows(sqlmock.NewRows([]string{"Server_name", "Host", "Port"}))
	mock.ExpectExec("FLUSH TABLES").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec(masterSwitchSQL).WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec(slaveSwitchSQL).WillReturnResult(sqlmock.NewResult(0, 0))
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
	// STOP SLAVE 超时失败触发回滚
	mock.ExpectExec("stop slave;").WillReturnError(context.DeadlineExceeded)
	// 严格顺序：释放 FTWRL -> 主从双分片回滚 SQL -> 幂等 START SLAVE
	mock.ExpectExec("unlock tables").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec(masterRbSQL).WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec(slaveRbSQL).WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("start slave;").WillReturnResult(sqlmock.NewResult(0, 0))

	comp := &SpiderClusterBackendMigrateCutoverComp{
		ctx: ctx{
			CutOverCtx: CutOverCtx{
				tdbCtlConn:               &native.TdbctlDbWork{DbWorker: *sharedWorker},
				spidersConn:              map[string]*native.DbWorker{"127.0.0.1:25000": sharedWorker},
				masterSpidersConn:        map[string]*native.DbWorker{"127.0.0.1:25000": sharedWorker},
				primaryShardrollbackSqls: []string{masterRbSQL},
				slaveShardrollbackSqls:   []string{slaveRbSQL},
				fdLock:                   flock.New(filepath.Join(t.TempDir(), ".cutover.lock.26000")),
			},
			destMasterConn:   map[IPPORT]*native.DbWorker{"127.0.0.2:3306": sharedWorker},
			existRemoteSlave: true,
			cutOverPairs: []CutOverPairs{
				{
					MasterSvr:  native.Server{ServerName: "SPT0", Host: "127.0.0.1", Port: 3306},
					SlaveSvr:   native.Server{ServerName: "SPT_SLAVE0", Host: "127.0.0.4", Port: 3306},
					DestMaster: CutoverUnit{Host: "127.0.0.2", Port: 3306, User: "u", Password: "p"},
					DestSlave:  CutoverUnit{Host: "127.0.0.3", Port: 3306, User: "u", Password: "p"},
				},
			},
		},
	}

	err = comp.CutOver()
	require.ErrorIs(t, err, context.DeadlineExceeded)
	require.NoError(t, mock.ExpectationsWereMet())
	require.Equal(t, 0, db.Stats().InUse)
}

// TestCheckMigrateReplRelationValidatesCascadeSources 验证 checkMigrateReplRelation 对
// origin_master -> dest_master -> dest_slave 级联复制源关系的校验（正常通过、dest_master 上游不匹配拦截、dest_slave 上游不匹配拦截）。
func TestCheckMigrateReplRelationValidatesCascadeSources(t *testing.T) {
	cols := []string{"Slave_IO_Running", "Slave_SQL_Running", "Master_Host", "Master_Port"}

	t.Run("cascade matches passes", func(t *testing.T) {
		dmW, dmMock := newMockMySQLWorker(t)
		dsW, dsMock := newMockMySQLWorker(t)
		dmMock.ExpectQuery("show slave status;").WillReturnRows(
			sqlmock.NewRows(cols).AddRow("Yes", "Yes", "127.0.0.1", 3306),
		)
		dsMock.ExpectQuery("show slave status;").WillReturnRows(
			sqlmock.NewRows(cols).AddRow("Yes", "Yes", "127.0.0.2", 3306),
		)
		comp := &SpiderClusterBackendMigrateCutoverComp{
			Params: &RemotedbdrMigrateCutoverParam{
				MigrateCutoverPairs: []MigrateCutoverPair{
					{
						Master:     Instance{Host: "127.0.0.1", Port: 3306},
						DestMaster: CutoverUnit{Host: "127.0.0.2", Port: 3306},
						DestSlave:  CutoverUnit{Host: "127.0.0.3", Port: 3306},
					},
				},
			},
			ctx: ctx{
				destMasterConn:   map[IPPORT]*native.DbWorker{"127.0.0.2:3306": dmW},
				destSlaveConn:    map[IPPORT]*native.DbWorker{"127.0.0.3:3306": dsW},
				existRemoteSlave: true,
			},
		}
		require.NoError(t, comp.checkMigrateReplRelation())
		require.NoError(t, dmMock.ExpectationsWereMet())
		require.NoError(t, dsMock.ExpectationsWereMet())
	})

	t.Run("dest master wrong upstream rejected", func(t *testing.T) {
		dmW, dmMock := newMockMySQLWorker(t)
		dmMock.ExpectQuery("show slave status;").WillReturnRows(
			sqlmock.NewRows(cols).AddRow("Yes", "Yes", "127.0.0.9", 3306),
		)
		comp := &SpiderClusterBackendMigrateCutoverComp{
			Params: &RemotedbdrMigrateCutoverParam{
				MigrateCutoverPairs: []MigrateCutoverPair{
					{
						Master:     Instance{Host: "127.0.0.1", Port: 3306},
						DestMaster: CutoverUnit{Host: "127.0.0.2", Port: 3306},
					},
				},
			},
			ctx: ctx{
				destMasterConn: map[IPPORT]*native.DbWorker{"127.0.0.2:3306": dmW},
			},
		}
		err := comp.checkMigrateReplRelation()
		require.Error(t, err)
		require.Contains(t, err.Error(), "dest master 127.0.0.2:3306 real repl from 127.0.0.9:3306")
		require.NoError(t, dmMock.ExpectationsWereMet())
	})

	t.Run("dest slave wrong upstream rejected", func(t *testing.T) {
		dmW, dmMock := newMockMySQLWorker(t)
		dsW, dsMock := newMockMySQLWorker(t)
		dmMock.ExpectQuery("show slave status;").WillReturnRows(
			sqlmock.NewRows(cols).AddRow("Yes", "Yes", "127.0.0.1", 3306),
		)
		// dest_slave 错挂到了 origin_master 而非 dest_master
		dsMock.ExpectQuery("show slave status;").WillReturnRows(
			sqlmock.NewRows(cols).AddRow("Yes", "Yes", "127.0.0.1", 3306),
		)
		comp := &SpiderClusterBackendMigrateCutoverComp{
			Params: &RemotedbdrMigrateCutoverParam{
				MigrateCutoverPairs: []MigrateCutoverPair{
					{
						Master:     Instance{Host: "127.0.0.1", Port: 3306},
						DestMaster: CutoverUnit{Host: "127.0.0.2", Port: 3306},
						DestSlave:  CutoverUnit{Host: "127.0.0.3", Port: 3306},
					},
				},
			},
			ctx: ctx{
				destMasterConn:   map[IPPORT]*native.DbWorker{"127.0.0.2:3306": dmW},
				destSlaveConn:    map[IPPORT]*native.DbWorker{"127.0.0.3:3306": dsW},
				existRemoteSlave: true,
			},
		}
		err := comp.checkMigrateReplRelation()
		require.Error(t, err)
		require.Contains(t, err.Error(), "dest slave 127.0.0.3:3306 real repl from 127.0.0.1:3306")
		require.NoError(t, dmMock.ExpectationsWereMet())
		require.NoError(t, dsMock.ExpectationsWereMet())
	})
}
