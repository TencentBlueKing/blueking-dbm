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
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"

	"github.com/stretchr/testify/require"
)

func TestStopAndConvergeAcceptsCleanPausedAsStopped(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if strings.HasSuffix(r.URL.Path, "/stop") {
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte(`{"result":true}`))
			return
		}
		_, _ = w.Write([]byte(`{"total":2,"data":[{"name":"task-a","source_name":"s0","stage":"Paused"},{"name":"task-a","source_name":"s1","stage":"Paused"}]}`))
	}))
	defer srv.Close()

	p := &Params{
		DtsMasterAddr:   strings.TrimPrefix(srv.URL, "http://"),
		TaskName:        "task-a",
		StopConvergeSec: 2,
	}
	outcome, items, err := stopAndConverge(p)
	require.NoError(t, err)
	require.Equal(t, stopOutcomeSuccess, outcome)
	require.Len(t, items, 2)
}

func TestIdempotentCheckAllowsCleanPausedWhenPositionFileExists(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"total":2,"data":[{"name":"task-a","source_name":"s0","stage":"Paused"},{"name":"task-a","source_name":"s1","stage":"Paused"}]}`))
	}))
	defer srv.Close()

	dir := t.TempDir()
	key := "root_task-a"
	posPath := filepath.Join(dir, "cutover", key+".json")
	require.NoError(t, writePositionFileAtomic(posPath, &PositionFile{
		State:    PositionStateStopped,
		TaskName: "task-a",
	}))

	comp := &Comp{
		Params: &Params{
			DtsMasterAddr:   strings.TrimPrefix(srv.URL, "http://"),
			DeployPath:      dir,
			TaskName:        "task-a",
			PositionFileKey: key,
		},
	}
	dec, err := comp.checkIdempotent(context.Background())
	require.NoError(t, err)
	require.Equal(t, idempotentDirectOutput, dec.action)
}

func TestPollStoppingLateWaitsThroughPausingToPaused(t *testing.T) {
	calls := 0
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		w.Header().Set("Content-Type", "application/json")
		if calls == 1 {
			_, _ = w.Write([]byte(`{"total":2,"data":[{"name":"task-a","source_name":"s0","stage":"Pausing"},{"name":"task-a","source_name":"s1","stage":"Running"}]}`))
			return
		}
		_, _ = w.Write([]byte(`{"total":2,"data":[{"name":"task-a","source_name":"s0","stage":"Paused"},{"name":"task-a","source_name":"s1","stage":"Paused"}]}`))
	}))
	defer srv.Close()

	dir := t.TempDir()
	key := "root_task-a"
	posPath := filepath.Join(dir, "cutover", key+".json")
	require.NoError(t, writePositionFileAtomic(posPath, &PositionFile{
		State:    PositionStateStopping,
		TaskName: "task-a",
	}))

	comp := &Comp{
		Params: &Params{
			DtsMasterAddr:   strings.TrimPrefix(srv.URL, "http://"),
			DeployPath:      dir,
			TaskName:        "task-a",
			PositionFileKey: key,
		},
	}
	_, err := comp.pollStoppingLate(context.Background(), posPath)
	require.Error(t, err)
	require.Contains(t, err.Error(), "任务已全部停止但位点文件为 stopping")
	require.Contains(t, err.Error(), "resume-task task-a")
	require.Contains(t, err.Error(), "rm -f "+posPath)
	require.GreaterOrEqual(t, calls, 2)
}
