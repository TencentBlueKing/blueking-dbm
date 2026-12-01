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
	"dbm-services/common/dbha-v2/pkg/dbtype"
	"dbm-services/common/dbha-v2/pkg/probeconfig"
)

// PayloadFromConfiguration rebuilds a ProbeConfigPayload from an existing probe.yaml on disk.
// It is used when admin is unreachable (offline gen-config) so the renderer still has GSE,
// credential blocks, and health config to start from. Local spec groups replace Metadata
// entirely, so endpoints are not reverse-engineered back into Metadata items.
//
// The returned bool gseOK reports whether the reporter block carries a non-empty endpoint and
// a non-zero data id, the two fields an offline render cannot default.
func PayloadFromConfiguration(cfg Configuration) (probeconfig.ProbeConfigPayload, bool) {
	var payload probeconfig.ProbeConfigPayload

	gseOK := false
	if cfg.Reporter != nil {
		payload.Gse = probeconfig.GseConfig{
			Endpoint:        cfg.Reporter.Endpoint,
			DataID:          cfg.Reporter.DataID,
			ConnTimeout:     durationToYAML(cfg.Reporter.ConnTimeout),
			LocalSocketPort: cfg.Reporter.LocalSocketPort,
		}
		gseOK = cfg.Reporter.Endpoint != "" && cfg.Reporter.DataID != 0
	}

	if b := cfg.Harvester.MySql; b != nil {
		payload.MySQL = &probeconfig.ProbeMySQLConfig{
			User:              b.User,
			Password:          b.Password,
			Interval:          durationToYAML(b.Interval),
			HeartbeatInterval: durationToYAML(b.HeartbeatInterval),
			ReplDelayInterval: durationToYAML(b.ReplDelayInterval),
			Timeout:           durationToYAML(b.Timeout),
		}
	}

	if b := cfg.Harvester.MySqlProxyAdmin; b != nil {
		payload.ProxyAdmin = &probeconfig.ProbeProxyAdminConfig{
			User:              b.User,
			Password:          b.Password,
			Interval:          durationToYAML(b.Interval),
			HeartbeatInterval: durationToYAML(b.HeartbeatInterval),
			ReplDelayInterval: durationToYAML(b.ReplDelayInterval),
			Timeout:           durationToYAML(b.Timeout),
		}
	}

	if b := cfg.Harvester.Redis; b != nil {
		payload.Redis = &probeconfig.ProbeRedisConfig{
			User:     b.User,
			Password: b.Password,
			Interval: durationToYAML(b.Interval),
			Timeout:  durationToYAML(b.Timeout),
		}
	}

	if len(cfg.Harvester.Extra) > 0 {
		payload.Harvesters = make(map[string]probeconfig.ProbeHarvesterConfig, len(cfg.Harvester.Extra))
		for name, b := range cfg.Harvester.Extra {
			if b == nil {
				continue
			}
			payload.Harvesters[dbtype.NormalizeBlockName(name)] = probeconfig.ProbeHarvesterConfig{
				User:     b.User,
				Password: b.Password,
				Interval: durationToYAML(b.Interval),
				Timeout:  durationToYAML(b.Timeout),
			}
		}
	}

	if len(cfg.Health.DiskWriteDirs) > 0 {
		payload.Health = &probeconfig.ProbeHealthConfig{DiskWriteDirs: cfg.Health.DiskWriteDirs}
	}

	return payload, gseOK
}
