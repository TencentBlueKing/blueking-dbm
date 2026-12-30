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

// Package haapi defines the Admin HTTP wire types shared with dbha-cli.
package haapi

const (
	HaServerRoleAdmin    = "admin"
	HaServerRoleAnalysis = "analysis"
	HaServerRoleReceiver = "receiver"
)

// HaServerRoles returns a fresh slice in discovery and summary display order.
func HaServerRoles() []string {
	return []string{HaServerRoleAdmin, HaServerRoleAnalysis, HaServerRoleReceiver}
}

// HaServer is a live instance with timestamps formatted by Admin.
type HaServer struct {
	Role      string   `json:"role"`
	ID        string   `json:"id"`
	IPs       []string `json:"ips"`
	StartTime string   `json:"start_time"`
	UpdatedAt string   `json:"updated_at"`
	Uptime    string   `json:"uptime"`
}

// HaServerList contains the live instances and their merged IP list.
type HaServerList struct {
	Servers []HaServer `json:"servers"`
	IPs     []string   `json:"ips"`
}
