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
	"io"
	"net/http"
	"strings"
	"time"
)

const (
	pathHaServers   = "/api/admin/meta/ha-servers"
	pathSwitchQueue = "/api/admin/switchqueue/"
	pathSwitchLogs  = "/api/admin/switchlogs/"

	respCodeOK = 0

	maxErrorBodyBytes = 1024
)

// Client is an Admin Web HTTP client.
type Client struct {
	baseURL    string
	httpClient *http.Client
}

// New creates a client. endpoint may omit the scheme, in which case http is assumed.
func New(endpoint string, timeout time.Duration) *Client {
	return &Client{
		baseURL:    NormalizeEndpoint(endpoint),
		httpClient: &http.Client{Timeout: timeout},
	}
}

// NormalizeEndpoint adds the http scheme when missing and drops trailing slashes.
func NormalizeEndpoint(endpoint string) string {
	e := strings.TrimSpace(endpoint)
	if !strings.Contains(e, "://") {
		e = "http://" + e
	}

	return strings.TrimRight(e, "/")
}

// HaServer is one live HA server instance.
type HaServer struct {
	Role      string   `json:"role"`
	ID        string   `json:"id"`
	IPs       []string `json:"ips"`
	StartTime string   `json:"start_time"`
	UpdatedAt string   `json:"updated_at"`
	Uptime    string   `json:"uptime"`
}

// HaServerList is the data of the ha-servers API.
type HaServerList struct {
	Servers []HaServer `json:"servers"`
	IPs     []string   `json:"ips"`
}

// QueryArgs is the query_args of the switch queue and switch logs APIs.
type QueryArgs struct {
	App                string `json:"app"`
	SwID               int    `json:"sw_id"`
	IP                 string `json:"ip"`
	Port               int    `json:"port"`
	SwitchStartTime    string `json:"switch_start_time"`
	SwitchFinishedTime string `json:"switch_finished_time"`
}

// PageArgs is the page_args of the switch queue API.
type PageArgs struct {
	Limit  int `json:"limit"`
	Offset int `json:"offset"`
}

// SwitchLogRequest is the request body of the switch queue and switch logs APIs.
type SwitchLogRequest struct {
	QueryArgs QueryArgs `json:"query_args"`
	PageArgs  PageArgs  `json:"page_args"`
}

// SwitchQueueItem is one instance row of the switch queue API. UID is the snapshot id (sw_id).
type SwitchQueueItem struct {
	UID                uint   `json:"uid"`
	IP                 string `json:"ip"`
	Port               int    `json:"port"`
	ConfirmCheckTime   string `json:"confirm_check_time"`
	DbRole             string `json:"db_role"`
	Status             string `json:"status"`
	SlaveIP            string `json:"slave_ip"`
	SlavePort          int    `json:"slave_port"`
	ConfirmResult      string `json:"confirm_result"`
	SwitchResult       string `json:"switch_result"`
	Remark             string `json:"remark"`
	App                string `json:"app"`
	DbType             string `json:"db_type"`
	IdcID              int    `json:"idc_id"`
	CloudID            int    `json:"cloud_id"`
	Cluster            string `json:"cluster"`
	SwitchStartTime    string `json:"switch_start_time"`
	SwitchFinishedTime string `json:"switch_finished_time"`
	SwitchVersion      string `json:"switch_version"`
}

// SwitchLogItem is one log line of the switch logs API.
type SwitchLogItem struct {
	UID      uint   `json:"uid"`
	SwID     int    `json:"sw_id"`
	App      string `json:"app"`
	IP       string `json:"ip"`
	Port     int    `json:"port"`
	Result   string `json:"result"`
	Datetime string `json:"datetime"`
	Comment  string `json:"comment"`
}

type v1Response struct {
	Data    json.RawMessage `json:"data"`
	Code    int             `json:"code"`
	Message string          `json:"message"`
}

// ListHaServers lists live admin, analysis and receiver instances.
func (c *Client) ListHaServers(ctx context.Context) (*HaServerList, error) {
	var out HaServerList
	if err := c.do(ctx, http.MethodGet, pathHaServers, nil, &out); err != nil {
		return nil, err
	}

	return &out, nil
}

// ListSwitchQueue lists switch records of one business, newest first.
func (c *Client) ListSwitchQueue(ctx context.Context, req SwitchLogRequest) ([]SwitchQueueItem, error) {
	var out []SwitchQueueItem
	if err := c.do(ctx, http.MethodPost, pathSwitchQueue, req, &out); err != nil {
		return nil, err
	}

	return out, nil
}

// ListSwitchLogs lists the log lines of one switch for one instance.
func (c *Client) ListSwitchLogs(ctx context.Context, req SwitchLogRequest) ([]SwitchLogItem, error) {
	var out []SwitchLogItem
	if err := c.do(ctx, http.MethodPost, pathSwitchLogs, req, &out); err != nil {
		return nil, err
	}

	return out, nil
}

func (c *Client) do(ctx context.Context, method, path string, body any, out any) error {
	var reader io.Reader
	if body != nil {
		data, err := json.Marshal(body)
		if err != nil {
			return fmt.Errorf("encode admin request failed, errmsg: %s", err)
		}
		reader = bytes.NewReader(data)
	}

	req, err := http.NewRequestWithContext(ctx, method, c.baseURL+path, reader)
	if err != nil {
		return fmt.Errorf("build admin request failed, errmsg: %s", err)
	}

	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}

	resp, err := c.httpClient.Do(req)
	if err != nil {
		return fmt.Errorf("call admin api failed, path: %s, errmsg: %s", path, err)
	}
	defer resp.Body.Close()

	data, err := io.ReadAll(resp.Body)
	if err != nil {
		return fmt.Errorf("read admin response failed, path: %s, errmsg: %s", path, err)
	}

	var v1 v1Response
	decodeErr := json.Unmarshal(data, &v1)

	if resp.StatusCode != http.StatusOK {
		message := http.StatusText(resp.StatusCode)
		if decodeErr == nil && v1.Message != "" {
			message = v1.Message
		} else if len(bytes.TrimSpace(data)) > 0 && decodeErr != nil {
			message = truncate(strings.TrimSpace(string(data)), maxErrorBodyBytes)
		}

		return fmt.Errorf("admin api failed, path: %s, http_status: %d, message: %s", path, resp.StatusCode, message)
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

func truncate(s string, n int) string {
	if len(s) <= n {
		return s
	}

	return s[:n] + "..."
}
