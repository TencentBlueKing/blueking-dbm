// TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
// Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at https://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

package consumer

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"

	"dbm-services/common/db-event-consumer/pkg/config"
)

// TestBkApiAuthorizationNoTenant 无租户模式：直接使用配置的 bk_username，不请求用户管理接口
func TestBkApiAuthorizationNoTenant(t *testing.T) {
	var hits int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&hits, 1)
		_, _ = w.Write([]byte(`{"data":[{"bk_username":"should-not-be-used"}]}`))
	}))
	defer srv.Close()
	t.Setenv(bkTenantIdEnv, "")

	for _, c := range []struct {
		name     string
		username string
		want     string
	}{
		{"configured username is used as-is", "bk_admin_xxxxx", "bk_admin_xxxxx"},
		{"empty username falls back to admin", "", "admin"},
	} {
		t.Run(c.name, func(t *testing.T) {
			bkdata := &config.BkmApiInfo{
				BkAppCode:          "bk-dbm",
				BkAppSecret:        "secret",
				BkUsername:         c.username,
				BkUserManageApiUrl: srv.URL,
			}
			authorization, bkTenantId, err := bkApiAuthorization(bkdata)
			if err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			if bkTenantId != "" {
				t.Fatalf("bkTenantId = %q, want empty", bkTenantId)
			}
			auth := map[string]string{}
			if err := json.Unmarshal([]byte(authorization), &auth); err != nil {
				t.Fatalf("authorization is not json: %v", err)
			}
			if auth["bk_username"] != c.want || auth["bk_app_code"] != "bk-dbm" || auth["bk_app_secret"] != "secret" {
				t.Fatalf("authorization = %v, want bk_username=%s", auth, c.want)
			}
			if n := atomic.LoadInt32(&hits); n != 0 {
				t.Fatalf("user manage api hits = %d, want 0", n)
			}
		})
	}
}

// TestBkApiAuthorizationTenant 租户模式：登录名翻译为真实用户名，并返回租户 ID 供请求头使用
func TestBkApiAuthorizationTenant(t *testing.T) {
	const (
		tenantID     = "tenant-db-event-consumer-test"
		loginName    = "bk_admin_xxxxx"
		realUsername = "user_id_from_lookup"
	)
	var hits int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&hits, 1)
		if got := r.Header.Get("X-Bk-Tenant-Id"); got != tenantID {
			t.Errorf("X-Bk-Tenant-Id = %q, want %q", got, tenantID)
		}
		if got := r.URL.Query().Get("lookups"); got != loginName {
			t.Errorf("lookups = %q, want %q", got, loginName)
		}
		_, _ = w.Write([]byte(`{"data":[{"bk_username":"` + realUsername + `"}]}`))
	}))
	defer srv.Close()
	t.Setenv(bkTenantIdEnv, tenantID)

	bkdata := &config.BkmApiInfo{
		BkAppCode:          "bk-dbm",
		BkAppSecret:        "secret",
		BkUsername:         loginName,
		BkUserManageApiUrl: srv.URL + "/",
	}
	authorization, bkTenantId, err := bkApiAuthorization(bkdata)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if bkTenantId != tenantID {
		t.Fatalf("bkTenantId = %q, want %q", bkTenantId, tenantID)
	}
	auth := map[string]string{}
	if err := json.Unmarshal([]byte(authorization), &auth); err != nil {
		t.Fatalf("authorization is not json: %v", err)
	}
	if auth["bk_username"] != realUsername {
		t.Fatalf("bk_username = %q, want %q", auth["bk_username"], realUsername)
	}
	if bkdata.BkUsername != loginName {
		t.Fatalf("config bk_username was overwritten to %q", bkdata.BkUsername)
	}
	if n := atomic.LoadInt32(&hits); n != 1 {
		t.Fatalf("user manage api hits = %d, want 1", n)
	}
}

// TestBkApiAuthorizationTenantFailure 租户模式下解析失败时返回错误，不回退为登录名
func TestBkApiAuthorizationTenantFailure(t *testing.T) {
	t.Setenv(bkTenantIdEnv, "tenant-db-event-consumer-fail-test")
	bkdata := &config.BkmApiInfo{
		BkAppCode:   "bk-dbm",
		BkAppSecret: "secret",
		BkUsername:  "bk_admin_xxxxx",
		// 未配置用户管理网关地址
		BkUserManageApiUrl: "",
	}
	authorization, _, err := bkApiAuthorization(bkdata)
	if err == nil {
		t.Fatal("want error when bk_user_manage_api_url is empty under tenant mode")
	}
	if authorization != "" {
		t.Fatalf("authorization = %q, want empty on error", authorization)
	}
}
