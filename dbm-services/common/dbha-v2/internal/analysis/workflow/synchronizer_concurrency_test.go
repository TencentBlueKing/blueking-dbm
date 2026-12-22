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

package workflow

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/dbm"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"

	"gorm.io/driver/sqlite"
	"gorm.io/gorm"
)

func TestSyncMetadataFromDbmBoundedConcurrency(t *testing.T) {
	saved := config.Cfg
	t.Cleanup(func() {
		config.Cfg = saved
	})

	const (
		fixtureCloudID     = 990003
		fixtureHashCnt     = 8
		fixtureConcurrency = 2
	)

	var inFlight atomic.Int32
	var maxInFlight atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		current := inFlight.Add(1)
		defer inFlight.Add(-1)
		for {
			max := maxInFlight.Load()
			if current <= max || maxInFlight.CompareAndSwap(max, current) {
				break
			}
		}

		var req dbm.Request
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}

		time.Sleep(20 * time.Millisecond)
		resp := &dbm.Response{
			ResponseCommonInfo: dbm.ResponseCommonInfo{
				Result:  true,
				Code:    0,
				Message: "ok",
			},
			Data: []*dbm.DbInstMetadata{{
				BkCloudID: fixtureCloudID,
				IP:        "127.0.0.1",
				Port:      42000 + req.HashValue,
				Status:    dbm.Running,
			}},
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(resp)
	}))
	t.Cleanup(server.Close)

	config.Cfg.Workflow.DbmApiMetadata.Api = server.URL
	config.Cfg.Workflow.DbmApiMetadata.Token = "test-token"
	config.Cfg.Workflow.DbmApiMetadata.Timeout = 2 * time.Second
	config.Cfg.Workflow.DbmApiMetadataHashCnt = fixtureHashCnt
	config.Cfg.Workflow.DbmApiMetadataConcurrency = fixtureConcurrency

	gdb, err := gorm.Open(sqlite.Open(":memory:"), &gorm.Config{})
	if err != nil {
		t.Fatalf("open sqlite failed, errmsg: %s", err)
	}
	if err := gdb.AutoMigrate(&hamodel.DbmMetadata{}); err != nil {
		t.Fatalf("auto migrate failed, errmsg: %s", err)
	}
	sqlDB, err := gdb.DB()
	if err != nil {
		t.Fatalf("get sql db failed, errmsg: %s", err)
	}
	sqlDB.SetMaxOpenConns(1)
	t.Cleanup(func() {
		_ = sqlDB.Close()
	})

	syncer := &Synchronizer{
		db:          hamysql.WithGormDB(gdb, nil),
		cli:         &dbm.Client{},
		myServiceID: "test-service",
	}
	if err := syncer.syncMetadataFromDbm(context.Background()); err != nil {
		t.Fatalf("syncMetadataFromDbm failed, errmsg: %s", err)
	}

	if got := maxInFlight.Load(); got > fixtureConcurrency {
		t.Fatalf("max in-flight requests: got %d, want <= %d", got, fixtureConcurrency)
	}
	if got := maxInFlight.Load(); got < 2 {
		t.Fatalf("expected concurrent requests, max in-flight: got %d", got)
	}

	var count int64
	if err := gdb.Model(&hamodel.DbmMetadata{}).
		Where("bk_cloud_id = ?", fixtureCloudID).
		Count(&count).Error; err != nil {
		t.Fatalf("count saved metadata failed, errmsg: %s", err)
	}
	if count != fixtureHashCnt {
		t.Fatalf("saved metadata rows: got %d, want %d", count, fixtureHashCnt)
	}
}
