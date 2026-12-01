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

package harvest

import (
	"testing"

	"dbm-services/common/dbha-v2/internal/probe/config"
)

func TestMakeCollector_EndpointCredsOverrideBlock(t *testing.T) {
	m := &MySql{cfg: &config.RawHarvesterConfig{User: "block-user", Password: "block-pass"}}
	withEndpoint := m.makeCollector(config.DbEndpointConfig{
		Proto: "tcp", Ip: "127.0.0.1", User: "ep-user", Password: "ep-pass",
	}, 10000, true)
	if withEndpoint.user != "ep-user" || withEndpoint.password != "ep-pass" || !withEndpoint.isAdminNode {
		t.Fatalf("admin endpoint creds: user: %s, admin: %v", withEndpoint.user, withEndpoint.isAdminNode)
	}

	fallback := m.makeCollector(config.DbEndpointConfig{Proto: "tcp", Ip: "127.0.0.1"}, 3306, false)
	if fallback.user != "block-user" || fallback.password != "block-pass" || fallback.isAdminNode {
		t.Fatalf("empty endpoint creds should use the block, user: %s, admin: %v", fallback.user, fallback.isAdminNode)
	}

	emptyPass := m.makeCollector(config.DbEndpointConfig{Proto: "tcp", Ip: "127.0.0.1", User: "ep-user"}, 3306, false)
	if emptyPass.user != "ep-user" || emptyPass.password != "" {
		t.Fatalf("endpoint user with an empty password must not fall back to the block password, user: %s",
			emptyPass.user)
	}
}
