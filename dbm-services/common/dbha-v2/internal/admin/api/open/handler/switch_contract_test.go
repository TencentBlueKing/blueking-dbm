//go:build cgo

/**
 * MIT License
 *
 * Copyright (c) 2023 腾讯蓝鲸
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

package handler

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"dbm-services/common/dbha-v2/internal/admin/switchlog"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"

	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
	"gorm.io/driver/sqlite"
	"gorm.io/gorm"
)

// TestSwitchHTTPContract exercises the DBM client payloads without depending on the Go wire types.
func TestSwitchHTTPContract(t *testing.T) {
	db, err := gorm.Open(sqlite.Open(":memory:"), &gorm.Config{})
	require.NoError(t, err)
	conn, err := db.DB()
	require.NoError(t, err)
	conn.SetMaxOpenConns(1)
	t.Cleanup(func() { require.NoError(t, conn.Close()) })

	require.NoError(t, db.Exec(`CREATE TABLE t_db_switching_snapshot_log (
		id INTEGER PRIMARY KEY, switch_id TEXT, bk_biz_id INTEGER, bk_cloud_id INTEGER,
		instances TEXT, status TEXT, result TEXT, reason TEXT, action TEXT,
		start_time DATETIME, finished_time DATETIME)`).Error)
	require.NoError(t, db.Exec(`CREATE TABLE t_db_switching_log (
		id INTEGER PRIMARY KEY, switch_id TEXT, bk_biz_id INTEGER, db_ip TEXT, db_port INTEGER,
		level TEXT, content TEXT, created_time DATETIME)`).Error)
	const (
		handoff = "cluster not in dbha-v2 whitelist, handed over to dbha-v1 for switching, skip switch"
		one     = `[{"ip":"127.0.0.1","port":3306}]`
		two     = `[{"ip":"127.0.0.1","port":3306,"status":"success","check_start_time":"2026-01-02T07:04:05Z",
			"cluster_name":"demo","instance_role":"master","machine_type":"redis","idc_id":4,
			"new_master_ip":"127.0.0.1","new_master_port":3308},{"ip":"127.0.0.1","port":3307}]`
	)
	require.NoError(t, db.Exec(`INSERT INTO t_db_switching_snapshot_log VALUES
		(1,'old',7,3,?,'doing','','',NULL,NULL,NULL),
		(2,'skip',7,3,?,'failed',?,'','switch','2026-01-01 00:00:00',NULL),
		(3,'mixed',7,3,?,'failed','timeout','reason','switch','2026-01-02 07:00:00','2026-01-02 07:05:00'),
		(4,'notice',7,3,?,'success','','','notify',NULL,NULL)`, one, one, handoff, two, one).Error)
	require.NoError(t, db.Exec(`INSERT INTO t_db_switching_log VALUES
		(8,'mixed',7,'127.0.0.1',3306,'info','done','2026-01-02 07:04:05'),
		(9,'mixed',7,'127.0.0.1',3307,'fail','other','2026-01-02 07:04:05')`).Error)

	h := NewSwitchLogHandler(&switchlog.SwitchLog{DB: hamysql.WithGormDB(db, nil)})
	router := gin.New()
	router.POST("/api/admin/switchqueue/", h.List)
	router.POST("/api/admin/switchqueue/autofix/", h.AutoFixList)
	router.POST("/api/admin/switchlogs/", h.Get)
	post := func(path, body string, status int) string {
		t.Helper()
		req := httptest.NewRequest(http.MethodPost, "/api/admin/"+path, strings.NewReader(body))
		req.Header.Set("Content-Type", "application/json")
		rec := httptest.NewRecorder()
		router.ServeHTTP(rec, req)
		require.Equal(t, status, rec.Code, rec.Body.String())
		return rec.Body.String()
	}
	rows := func(path, body string) []map[string]any {
		t.Helper()
		var res struct {
			Data    []map[string]any `json:"data"`
			Code    int              `json:"code"`
			Message string           `json:"message"`
		}
		require.NoError(t, json.Unmarshal([]byte(post(path, body, 200)), &res))
		require.Zero(t, res.Code)
		require.Empty(t, res.Message)
		require.NotNil(t, res.Data)
		return res.Data
	}

	const autofix = "switchqueue/autofix/"
	latest := rows(autofix, `{"query_args":{"uid":0},"page_args":{"limit":1}}`)
	require.Len(t, latest, 2)
	require.Equal(t, map[string]any{
		"uid": 3.0, "ip": "127.0.0.1", "port": 3306.0, "app": "7", "cloud_id": 3.0, "idc_id": 4.0,
		"cluster": "demo", "db_role": "master", "db_type": "redis", "slave_ip": "127.0.0.1", "slave_port": 3308.0,
		"status": "success", "switch_result": "switching completed successfully", "switch_version": "v2",
		"confirm_result": "reason", "remark": "", "confirm_check_time": "2026-01-02T15:04:05+08:00",
		"switch_start_time": "2026-01-02T15:00:00+08:00", "switch_finished_time": "2026-01-02T15:05:00+08:00",
	}, latest[0])
	require.Equal(t, latest[0]["confirm_check_time"], latest[1]["confirm_check_time"])
	require.Equal(t, "failed", latest[1]["status"])
	require.Equal(t, "timeout", latest[1]["switch_result"])
	delta := rows(autofix, `{"query_args":{"uid":2}}`)
	require.Len(t, delta, 3)
	require.Equal(t, latest, delta[:2])
	skipped := rows(autofix, `{"query_args":{"uid":2},"page_args":{"offset":1,"limit":1}}`)
	require.Len(t, skipped, 1)
	for _, item := range []map[string]any{delta[2], skipped[0]} {
		require.Equal(t, 2.0, item["uid"])
		require.Equal(t, "failed", item["status"])
		require.Equal(t, handoff, item["switch_result"])
		require.Equal(t, "2026-01-01T08:00:00+08:00", item["confirm_check_time"])
	}
	require.Empty(t, rows(autofix, `{"query_args":{"uid":4}}`))
	queue := rows("switchqueue/", `{"name":"query_switch_queue","query_args":{"app":"7"}}`)
	require.Len(t, queue, 4)
	require.Equal(t, latest, queue[:2])
	require.Equal(t, "doing", queue[3]["status"])
	require.Equal(t, 1.0, queue[3]["uid"])
	logs := post("switchlogs/", `{"query_args":{"sw_id":3,"ip":"127.0.0.1","port":3306}}`, 200)
	require.JSONEq(t, `{"code":0,"message":"","data":[{"uid":8,"sw_id":3,"app":"7","ip":"127.0.0.1",
		"port":3306,"result":"info","datetime":"2026-01-02T15:04:05+08:00","comment":"done"}]}`, logs)
	require.JSONEq(t, `{"code":1,"message":"app is not valid","data":""}`, post("switchqueue/", `{}`, 400))
	require.JSONEq(t, `{"code":1,"message":"sw_id is not valid","data":""}`, post("switchlogs/", `{}`, 400))
	require.Contains(t, post(autofix, `{"query_args":{"uid":"bad"}}`, 400), "query_args.uid")
	require.NoError(t, db.Exec("DROP TABLE t_db_switching_snapshot_log").Error)
	require.Contains(t, post(autofix, `{}`, 400), `"code":1`)
}
