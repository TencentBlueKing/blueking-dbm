/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package dts_cutover

import (
	"context"
	"fmt"
	"testing"

	"github.com/DATA-DOG/go-sqlmock"
	"github.com/stretchr/testify/require"
)

func TestProbeShardMasterReadOnlyCheck(t *testing.T) {
	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	defer db.Close()

	// 1. writable + table accessible -> pass without any write
	mock.ExpectQuery(checkReadOnlySQL).WillReturnRows(sqlmock.NewRows([]string{"@@read_only"}).AddRow(0))
	mock.ExpectQuery(checkHeartbeatTableSQL).WillReturnRows(sqlmock.NewRows([]string{"1"}))
	require.NoError(t, probeShardMaster(context.Background(), db))

	// 2. read_only=1 -> rejected
	mock.ExpectQuery(checkReadOnlySQL).WillReturnRows(sqlmock.NewRows([]string{"@@read_only"}).AddRow(1))
	err = probeShardMaster(context.Background(), db)
	require.Error(t, err)
	require.Contains(t, err.Error(), "@@read_only=1")

	// 3. heartbeat table missing -> rejected
	mock.ExpectQuery(checkReadOnlySQL).WillReturnRows(sqlmock.NewRows([]string{"@@read_only"}).AddRow(0))
	mock.ExpectQuery(checkHeartbeatTableSQL).WillReturnError(fmt.Errorf("Table 'infodba_schema.check_heartbeat' doesn't exist"))
	err = probeShardMaster(context.Background(), db)
	require.Error(t, err)
	require.Contains(t, err.Error(), "check_heartbeat")

	require.NoError(t, mock.ExpectationsWereMet())
}

func TestWriteHeartbeatTickUsesUidZeroAndCleansUp(t *testing.T) {
	db, mock, err := sqlmock.New(sqlmock.QueryMatcherOption(sqlmock.QueryMatcherEqual))
	require.NoError(t, err)
	defer db.Close()

	mock.ExpectExec(heartbeatDeleteSQL).WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec(heartbeatInsertSQL).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec(heartbeatDeleteSQL).WillReturnResult(sqlmock.NewResult(0, 1))

	require.NoError(t, writeHeartbeatTick(context.Background(), db))
	require.NoError(t, mock.ExpectationsWereMet())
}
