/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

// Package bkuser 提供蓝鲸用户管理相关能力，把管理员登录名解析为当前环境下可用的真实 bk_username
package bkuser

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"

	"dbm-services/common/go-pubpkg/logger"
)

const (
	// defaultNoTenantUsername 无租户模式下登录名为空时使用的默认管理员用户名
	defaultNoTenantUsername = "admin"
	// defaultTenantLoginName 租户模式下登录名为空时使用的默认管理员登录名
	defaultTenantLoginName = "bk_admin"
	// lookupTimeout 单次用户管理查询的超时时间，与 SaaS 侧 get_user_id_by_login_name 的 10s 保持一致
	lookupTimeout = 10 * time.Second
	// maxLookupResponseBytes 用户管理查询响应体允许的最大字节数
	maxLookupResponseBytes = 1 << 20
	// maxErrorBodyBytes 非 2xx 响应时写入错误信息的响应体片段上限
	maxErrorBodyBytes = 4096
	// lookupPath 用户管理登录名查询接口的固定路径
	lookupPath = "/tenant/virtual-users/-/lookup/"
)

var (
	// userIDCache login_name -> user_id 的进程内永久缓存，key 为 "<tenantID>:<loginName>"。
	// 同一租户下该映射不会变更，因此不设置过期时间。
	userIDCache sync.Map
	// httpClient 用户管理查询使用的 HTTP 客户端，超时统一由请求 context 控制；
	// 不跟随重定向，避免携带 app_secret 的自定义鉴权头被转发到其他地址。
	httpClient = &http.Client{
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
)

// ResolveConfig 解析管理员用户名所需的配置
type ResolveConfig struct {
	TenantID         string // 为空表示无租户模式
	UserManageApiURL string // 用户管理网关地址，对应 Helm 的 bk.bkUserManageApiUrl
	BkAppCode        string // 蓝鲸应用 app_code
	BkAppSecret      string // 蓝鲸应用 app_secret
	LoginName        string // 管理员登录名，即配置的 bk_username
}

// ResolveBkUsername 将管理员登录名解析为当前环境可用的真实 bk_username。
// 无租户模式（TenantID 为空）直接返回登录名，不请求用户管理接口；
// 租户模式调用用户管理接口换取真实 user_id，并在进程内永久缓存，查询失败时不写缓存。
func ResolveBkUsername(cfg ResolveConfig) (string, error) {
	loginName := strings.TrimSpace(cfg.LoginName)
	if cfg.TenantID == "" {
		if loginName == "" {
			return defaultNoTenantUsername, nil
		}
		return loginName, nil
	}
	if loginName == "" {
		loginName = defaultTenantLoginName
	}

	cacheKey := cfg.TenantID + ":" + loginName
	if cached, ok := userIDCache.Load(cacheKey); ok {
		return cached.(string), nil
	}

	bkUsername, err := lookupTenantUser(cfg, loginName)
	if err != nil {
		return "", err
	}
	userIDCache.Store(cacheKey, bkUsername)
	return bkUsername, nil
}

// lookupTenantUser 调用用户管理接口，把租户下的管理员登录名翻译为真实 user_id
func lookupTenantUser(cfg ResolveConfig, loginName string) (string, error) {
	apiBase := strings.TrimRight(strings.TrimSpace(cfg.UserManageApiURL), "/")
	if apiBase == "" {
		return "", fmt.Errorf("bk_user_manage_api_url is empty under tenant mode (tenant=%s, login_name=%s)",
			cfg.TenantID, loginName)
	}
	endpoint, err := url.Parse(apiBase + lookupPath)
	if err != nil {
		return "", fmt.Errorf("invalid bk_user_manage_api_url %q: %w (tenant=%s, login_name=%s)",
			apiBase, err, cfg.TenantID, loginName)
	}
	query := endpoint.Query()
	query.Set("lookup_field", "login_name")
	query.Set("lookups", loginName)
	endpoint.RawQuery = query.Encode()

	ctx, cancel := context.WithTimeout(context.Background(), lookupTimeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint.String(), nil)
	if err != nil {
		return "", fmt.Errorf("build lookup request failed: %w (tenant=%s, login_name=%s)",
			err, cfg.TenantID, loginName)
	}
	authBytes, err := json.Marshal(map[string]string{
		"bk_app_code":   cfg.BkAppCode,
		"bk_app_secret": cfg.BkAppSecret,
	})
	if err != nil {
		return "", fmt.Errorf("marshal lookup authorization failed: %w (tenant=%s, login_name=%s)",
			err, cfg.TenantID, loginName)
	}
	req.Header.Set("X-Bkapi-Authorization", string(authBytes))
	req.Header.Set("X-Bk-Tenant-Id", cfg.TenantID)

	resp, err := httpClient.Do(req)
	if err != nil {
		return "", fmt.Errorf("lookup tenant user failed: %w (tenant=%s, login_name=%s)",
			err, cfg.TenantID, loginName)
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode < http.StatusOK || resp.StatusCode >= http.StatusMultipleChoices {
		body, _ := io.ReadAll(io.LimitReader(resp.Body, maxErrorBodyBytes))
		return "", fmt.Errorf("lookup tenant user status=%d, body=%q (tenant=%s, login_name=%s)",
			resp.StatusCode, strings.TrimSpace(string(body)), cfg.TenantID, loginName)
	}

	var result struct {
		Data json.RawMessage `json:"data"`
	}
	if err = json.NewDecoder(io.LimitReader(resp.Body, maxLookupResponseBytes)).Decode(&result); err != nil {
		return "", fmt.Errorf("decode lookup response failed: %w (tenant=%s, login_name=%s)",
			err, cfg.TenantID, loginName)
	}
	bkUsername := pickUsername(result.Data)
	if bkUsername == "" {
		return "", fmt.Errorf("empty bk_username in lookup response (tenant=%s, login_name=%s)",
			cfg.TenantID, loginName)
	}
	logger.Info("resolve tenant admin username, tenant: %s, login_name: %s, bk_username: %s",
		cfg.TenantID, loginName, bkUsername)
	return bkUsername, nil
}

// lookupUser 用户管理查询返回的单个用户
type lookupUser struct {
	BkUsername string `json:"bk_username"`
	Username   string `json:"username"`
}

// name 返回该用户的真实用户名，优先 bk_username
func (u lookupUser) name() string {
	if u.BkUsername != "" {
		return u.BkUsername
	}
	return u.Username
}

// pickUsername 从响应的 data 字段中提取用户名，兼容数组与单个对象两种形态
func pickUsername(data json.RawMessage) string {
	var items []lookupUser
	if err := json.Unmarshal(data, &items); err == nil && len(items) > 0 {
		return items[0].name()
	}
	var single lookupUser
	if err := json.Unmarshal(data, &single); err != nil {
		return ""
	}
	return single.name()
}
