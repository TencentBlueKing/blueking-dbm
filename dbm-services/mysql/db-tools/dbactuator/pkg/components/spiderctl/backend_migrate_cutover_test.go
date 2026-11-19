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
	"errors"
	"fmt"
	"testing"
	"time"

	"github.com/DATA-DOG/go-sqlmock"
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
	comp.recordBinlogPos(40*time.Millisecond, 500*time.Millisecond)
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
	comp.recordBinlogPos(50*time.Millisecond, 80*time.Millisecond)
	elapsed := time.Since(start)

	require.Less(t, elapsed, 200*time.Millisecond)
	logs := logBuf.String()
	require.Contains(t, logs, "record binlog pos total timeout")
	require.Contains(t, logs, "skipped=4")
}
