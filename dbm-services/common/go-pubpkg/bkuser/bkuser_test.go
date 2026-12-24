/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package bkuser

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
)

const (
	testTenantID    = "tenant-test"
	testAppCode     = "bk-dbm"
	testAppSecret   = "secret-for-test"
	testBkUsername  = "user_id_from_lookup"
	testLoginNameBk = "bk_admin"
)

// clearUserCache 清空进程内缓存，避免用例之间相互影响
func clearUserCache(t *testing.T) {
	t.Helper()
	userIDCache.Range(func(key, _ any) bool {
		userIDCache.Delete(key)
		return true
	})
}

// lookupHandler 返回一个校验请求并回显 data 的用户管理假接口
func lookupHandler(t *testing.T, hits *int32, data string) http.HandlerFunc {
	t.Helper()
	return func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(hits, 1)
		if r.URL.Path != lookupPath {
			t.Errorf("path = %q, want %q", r.URL.Path, lookupPath)
		}
		if got := r.URL.Query().Get("lookup_field"); got != "login_name" {
			t.Errorf("lookup_field = %q, want login_name", got)
		}
		if got := r.Header.Get("X-Bk-Tenant-Id"); got != testTenantID {
			t.Errorf("X-Bk-Tenant-Id = %q, want %q", got, testTenantID)
		}
		auth := map[string]string{}
		if err := json.Unmarshal([]byte(r.Header.Get("X-Bkapi-Authorization")), &auth); err != nil {
			t.Errorf("X-Bkapi-Authorization is not json: %v", err)
		}
		if auth["bk_app_code"] != testAppCode || auth["bk_app_secret"] != testAppSecret {
			t.Errorf("authorization = %v, want app_code=%s", auth, testAppCode)
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"data":` + data + `}`))
	}
}

// tenantConfig 构造指向假服务地址的租户模式配置
func tenantConfig(serverURL, loginName string) ResolveConfig {
	return ResolveConfig{
		TenantID:         testTenantID,
		UserManageApiURL: serverURL,
		BkAppCode:        testAppCode,
		BkAppSecret:      testAppSecret,
		LoginName:        loginName,
	}
}

func TestResolveBkUsername(t *testing.T) {
	t.Run("no tenant returns login name without request", func(t *testing.T) {
		got, err := ResolveBkUsername(ResolveConfig{LoginName: "  admin  "})
		if err != nil {
			t.Fatalf("unexpected error: %v", err)
		}
		if got != "admin" {
			t.Fatalf("got %q, want admin", got)
		}
	})

	t.Run("no tenant with empty login name returns default", func(t *testing.T) {
		got, err := ResolveBkUsername(ResolveConfig{UserManageApiURL: "http://127.0.0.1:1"})
		if err != nil {
			t.Fatalf("unexpected error: %v", err)
		}
		if got != defaultNoTenantUsername {
			t.Fatalf("got %q, want %q", got, defaultNoTenantUsername)
		}
	})

	t.Run("tenant translates default login name and caches result", func(t *testing.T) {
		clearUserCache(t)
		var hits int32
		var lookups []string
		inner := lookupHandler(t, &hits, `[{"bk_username":"`+testBkUsername+`"}]`)
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			lookups = append(lookups, r.URL.Query().Get("lookups"))
			inner(w, r)
		}))
		defer srv.Close()

		cfg := tenantConfig(srv.URL+"/", "")
		for i := 0; i < 2; i++ {
			got, err := ResolveBkUsername(cfg)
			if err != nil {
				t.Fatalf("call %d unexpected error: %v", i+1, err)
			}
			if got != testBkUsername {
				t.Fatalf("call %d got %q, want %q", i+1, got, testBkUsername)
			}
		}
		if got := atomic.LoadInt32(&hits); got != 1 {
			t.Fatalf("server hits = %d, want 1 (second call should hit cache)", got)
		}
		if len(lookups) != 1 || lookups[0] != testLoginNameBk {
			t.Fatalf("lookups = %v, want [%s]", lookups, testLoginNameBk)
		}
	})

	t.Run("response shapes", func(t *testing.T) {
		cases := []struct {
			name string
			data string
			want string
		}{
			{"array with bk_username", `[{"bk_username":"u1"}]`, "u1"},
			{"array with username only", `[{"username":"u2"}]`, "u2"},
			{"object with bk_username", `{"bk_username":"u3"}`, "u3"},
			{"object with username only", `{"username":"u4"}`, "u4"},
		}
		for _, c := range cases {
			t.Run(c.name, func(t *testing.T) {
				clearUserCache(t)
				var hits int32
				srv := httptest.NewServer(lookupHandler(t, &hits, c.data))
				defer srv.Close()

				got, err := ResolveBkUsername(tenantConfig(srv.URL, "someone"))
				if err != nil {
					t.Fatalf("unexpected error: %v", err)
				}
				if got != c.want {
					t.Fatalf("got %q, want %q", got, c.want)
				}
			})
		}
	})

	t.Run("empty data returns error", func(t *testing.T) {
		clearUserCache(t)
		var hits int32
		srv := httptest.NewServer(lookupHandler(t, &hits, `[]`))
		defer srv.Close()

		if _, err := ResolveBkUsername(tenantConfig(srv.URL, "")); err == nil {
			t.Fatal("want error for empty data")
		}
	})

	t.Run("failure is not cached", func(t *testing.T) {
		clearUserCache(t)
		var hits int32
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if atomic.AddInt32(&hits, 1) == 1 {
				http.Error(w, "upstream not ready", http.StatusInternalServerError)
				return
			}
			_, _ = w.Write([]byte(`{"data":[{"bk_username":"` + testBkUsername + `"}]}`))
		}))
		defer srv.Close()

		cfg := tenantConfig(srv.URL, "")
		_, err := ResolveBkUsername(cfg)
		if err == nil {
			t.Fatal("want error on first failing call")
		}
		if !strings.Contains(err.Error(), "status=500") || !strings.Contains(err.Error(), "upstream not ready") {
			t.Fatalf("error should carry status and body snippet, got %q", err.Error())
		}
		got, err := ResolveBkUsername(cfg)
		if err != nil {
			t.Fatalf("second call should retry and succeed, got %v", err)
		}
		if got != testBkUsername {
			t.Fatalf("got %q, want %q", got, testBkUsername)
		}
		if n := atomic.LoadInt32(&hits); n != 2 {
			t.Fatalf("server hits = %d, want 2", n)
		}
	})

	t.Run("redirect is rejected", func(t *testing.T) {
		clearUserCache(t)
		var targetHits int32
		target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			atomic.AddInt32(&targetHits, 1)
			_, _ = w.Write([]byte(`{"data":[{"bk_username":"hijacked"}]}`))
		}))
		defer target.Close()
		source := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			http.Redirect(w, r, target.URL, http.StatusFound)
		}))
		defer source.Close()

		_, err := ResolveBkUsername(tenantConfig(source.URL, ""))
		if err == nil {
			t.Fatal("want error on redirect")
		}
		if !strings.Contains(err.Error(), "status=302") {
			t.Fatalf("error should report 302, got %q", err.Error())
		}
		if n := atomic.LoadInt32(&targetHits); n != 0 {
			t.Fatalf("redirect target hits = %d, want 0", n)
		}
	})

	t.Run("empty api url returns error", func(t *testing.T) {
		clearUserCache(t)
		_, err := ResolveBkUsername(ResolveConfig{TenantID: testTenantID})
		if err == nil || !strings.Contains(err.Error(), "bk_user_manage_api_url is empty") {
			t.Fatalf("want empty api url error, got %v", err)
		}
	})
}
