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

package config

import (
	"encoding/json"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/pkg/probeconfig"
)

// A machine without metadata still needs admin's gse and harvester settings, so the defaults
// payload must carry them with an empty, non-null metadata list.
func TestBuildProbeDefaultsPayload_CarriesDefaults(t *testing.T) {
	cfg := Configuration{
		ProbeGse:    ProbeGseConfig{Endpoint: "127.0.0.1:58625", DataID: 9, ConnTimeout: "5s"},
		ProbeHealth: ProbeHealthConfig{DiskWriteDirs: []string{"/data"}},
	}
	cfg.ProbeRedis.User = "redis-user"
	cfg.ProbeRedis.Interval = 20 * time.Second

	raw, err := marshalProbeConfigPayload(buildProbeDefaultsPayload(cfg))
	if err != nil {
		t.Fatalf("marshal failed, errmsg: %s", err)
	}
	var payload probeconfig.ProbeConfigPayload
	if err := json.Unmarshal([]byte(raw), &payload); err != nil {
		t.Fatalf("unmarshal failed, errmsg: %s", err)
	}
	if payload.Gse.Endpoint != "127.0.0.1:58625" || payload.Gse.DataID != 9 {
		t.Fatalf("gse defaults missing, endpoint empty: %v, data id zero: %v",
			payload.Gse.Endpoint == "", payload.Gse.DataID == 0)
	}
	if payload.Redis == nil || payload.Redis.User != "redis-user" || payload.Redis.Interval != "20s" {
		t.Fatalf("redis block missing or wrong: %+v", payload.Redis)
	}
	if payload.Health == nil || len(payload.Health.DiskWriteDirs) != 1 {
		t.Fatalf("health dirs missing: %+v", payload.Health)
	}
	if payload.Metadata == nil || len(payload.Metadata) != 0 {
		t.Fatalf("metadata should be an empty list, len: %d", len(payload.Metadata))
	}
}
