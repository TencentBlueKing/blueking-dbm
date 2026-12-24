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

// Package adminclient calls the existing dbha-v2 Admin Web V1 APIs.
package adminclient

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"strings"
	"time"

	"dbm-services/common/dbha-v2/pkg/haapi"
	"dbm-services/common/dbha-v2/pkg/hanet"
)

const (
	pathHaServers   = "/api/admin/meta/ha-servers"
	pathSwitchQueue = "/api/admin/switchqueue/"
	pathSwitchLogs  = "/api/admin/switchlogs/"

	respCodeOK = 0

	maxErrorBodyBytes = 1024
)

// Keep the names used by CLI handlers and their test doubles.
type (
	HaServer         = haapi.HaServer
	HaServerList     = haapi.HaServerList
	QueryArgs        = haapi.QueryArgs
	PageArgs         = haapi.QueryPage
	SwitchLogRequest = haapi.SwitchLogRequest
	SwitchQueueItem  = haapi.SwitchQueueItem
	SwitchLogItem    = haapi.SwitchLogItem
)

type v1Response struct {
	Data    json.RawMessage `json:"data"`
	Code    int             `json:"code"`
	Message string          `json:"message"`
}

// Client is an Admin Web HTTP client.
type Client struct {
	baseURL    string
	httpClient *hanet.HttpClient
	jsonClient *hanet.HttpClient
}

// New creates a client. endpoint may omit the scheme, in which case http is assumed.
func New(endpoint string, timeout time.Duration) *Client {
	httpClient := hanet.NewHttpClient().SetTimeout(timeout)
	jsonClient := httpClient.Clone().SetHeader("Content-Type", "application/json")

	return &Client{
		baseURL:    NormalizeEndpoint(endpoint),
		httpClient: httpClient,
		jsonClient: jsonClient,
	}
}

// ListHaServers lists live admin, analysis and receiver instances.
func (c *Client) ListHaServers(ctx context.Context) (*HaServerList, error) {
	var out HaServerList
	if err := c.do(ctx, hanet.HttpMethodGet, pathHaServers, nil, &out); err != nil {
		return nil, err
	}

	return &out, nil
}

// ListSwitchQueue lists switch records of one business, newest first.
func (c *Client) ListSwitchQueue(ctx context.Context, req SwitchLogRequest) ([]SwitchQueueItem, error) {
	var out []SwitchQueueItem
	if err := c.do(ctx, hanet.HttpMethodPost, pathSwitchQueue, req, &out); err != nil {
		return nil, err
	}

	return out, nil
}

// ListSwitchLogs lists the log lines of one switch for one instance.
func (c *Client) ListSwitchLogs(ctx context.Context, req SwitchLogRequest) ([]SwitchLogItem, error) {
	var out []SwitchLogItem
	if err := c.do(ctx, hanet.HttpMethodPost, pathSwitchLogs, req, &out); err != nil {
		return nil, err
	}

	return out, nil
}

func (c *Client) do(ctx context.Context, method hanet.HttpMethod, path string, body any, out any) error {
	if ctx == nil {
		return fmt.Errorf("build admin request failed, errmsg: nil context")
	}

	var payload []byte
	cli := c.httpClient
	if body != nil {
		data, err := json.Marshal(body)
		if err != nil {
			return fmt.Errorf("encode admin request failed, errmsg: %s", err)
		}
		payload = data
		cli = c.jsonClient
	}

	statusCode, data, err := cli.Request(ctx, c.baseURL+path, method, payload)
	if err != nil {
		return fmt.Errorf("call admin api failed, path: %s, errmsg: %s", path, err)
	}

	var v1 v1Response
	decodeErr := json.Unmarshal(data, &v1)

	if statusCode != http.StatusOK {
		message := http.StatusText(statusCode)
		if decodeErr == nil && v1.Message != "" {
			message = v1.Message
		} else if len(bytes.TrimSpace(data)) > 0 && decodeErr != nil {
			message = truncate(strings.TrimSpace(string(data)), maxErrorBodyBytes)
		}

		return fmt.Errorf("admin api failed, path: %s, http_status: %d, message: %s", path, statusCode, message)
	}

	if decodeErr != nil {
		return fmt.Errorf("decode admin response failed, path: %s, errmsg: %s", path, decodeErr)
	}

	if v1.Code != respCodeOK {
		return fmt.Errorf("admin api failed, path: %s, code: %d, message: %s", path, v1.Code, v1.Message)
	}

	if err := json.Unmarshal(v1.Data, out); err != nil {
		return fmt.Errorf("decode admin response data failed, path: %s, errmsg: %s", path, err)
	}

	return nil
}

// NormalizeEndpoint adds the http scheme when missing and drops trailing slashes.
func NormalizeEndpoint(endpoint string) string {
	e := strings.TrimSpace(endpoint)
	if !strings.Contains(e, "://") {
		e = "http://" + e
	}

	return strings.TrimRight(e, "/")
}

func truncate(s string, n int) string {
	if len(s) <= n {
		return s
	}

	return s[:n] + "..."
}
