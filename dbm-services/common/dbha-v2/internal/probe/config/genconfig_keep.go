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

// GenProbeYAMLKeepEndpoints renders a config for a machine admin has no metadata for. Reporter,
// credentials and intervals come from payload, while every harvester block keeps the endpoints
// it already has in kept, so a defaults-only answer never empties a working instance list.
//
// A block that payload has no credentials for keeps the credentials and intervals from kept.
// That also keeps payload.ProxyAdmin non-nil whenever kept has mysqlProxyAdmin endpoints, so the
// legacy fallback that folds them into the mysql block does not run and the layout is unchanged.
// spec only contributes harvest interval and timeout overrides; GSE and health overlays are
// applied by the caller through OverridePayloadWithLocal, and spec.Groups is ignored.
func GenProbeYAMLKeepEndpoints(
	payload probeconfig.ProbeConfigPayload, spec LocalMetadataSpec, kept HarvesterConfig, opts ...GenOption,
) (string, error) {
	byBlock := endpointsFromHarvester(kept)
	backfillKeptCredentials(&payload, kept)
	applyKeptIntervalOverride(&payload, spec)
	return genProbeYAMLCore(payload, LocalMetadataSpec{}, byBlock, opts...)
}

// endpointsFromHarvester returns the endpoints of every non-empty block in h. Extra blocks are
// parsed with lowercased names, so registered blocks are mapped back to their original casing.
func endpointsFromHarvester(h HarvesterConfig) map[string][]DbEndpointConfig {
	out := map[string][]DbEndpointConfig{}
	add := func(name string, b *RawHarvesterConfig) {
		if b == nil || len(b.Endpoints) == 0 {
			return
		}
		out[name] = append([]DbEndpointConfig(nil), b.Endpoints...)
	}
	add(HarvesterBlockMySQL, h.MySql)
	add(HarvesterBlockMySQLProxyAdmin, h.MySqlProxyAdmin)
	add(HarvesterBlockRedis, h.Redis)
	for name, b := range h.Extra {
		if hb, ok := dbtype.HarvestBlockByName(name); ok && hb.BlockName != "" {
			name = hb.BlockName
		}
		add(name, b)
	}
	return out
}

// backfillKeptCredentials fills the credential blocks payload lacks from the blocks in kept that
// still have endpoints. Blocks payload already carries are left alone: admin owns them.
func backfillKeptCredentials(payload *probeconfig.ProbeConfigPayload, kept HarvesterConfig) {
	if b := kept.MySql; b != nil && len(b.Endpoints) > 0 && payload.MySQL == nil {
		payload.MySQL = &probeconfig.ProbeMySQLConfig{
			User: b.User, Password: b.Password,
			Interval: durationToYAML(b.Interval), Timeout: durationToYAML(b.Timeout),
			HeartbeatInterval: durationToYAML(b.HeartbeatInterval),
			ReplDelayInterval: durationToYAML(b.ReplDelayInterval),
		}
	}
	if b := kept.MySqlProxyAdmin; b != nil && len(b.Endpoints) > 0 && payload.ProxyAdmin == nil {
		payload.ProxyAdmin = &probeconfig.ProbeProxyAdminConfig{
			User: b.User, Password: b.Password,
			Interval: durationToYAML(b.Interval), Timeout: durationToYAML(b.Timeout),
			HeartbeatInterval: durationToYAML(b.HeartbeatInterval),
			ReplDelayInterval: durationToYAML(b.ReplDelayInterval),
		}
	}
	if b := kept.Redis; b != nil && len(b.Endpoints) > 0 && payload.Redis == nil {
		payload.Redis = &probeconfig.ProbeRedisConfig{
			User: b.User, Password: b.Password,
			Interval: durationToYAML(b.Interval), Timeout: durationToYAML(b.Timeout),
		}
	}
	for name, b := range kept.Extra {
		if b == nil || len(b.Endpoints) == 0 {
			continue
		}
		if _, ok := lookupExtraHarvesterCred(*payload, name); ok {
			continue
		}
		if payload.Harvesters == nil {
			payload.Harvesters = make(map[string]probeconfig.ProbeHarvesterConfig)
		}
		payload.Harvesters[dbtype.NormalizeBlockName(name)] = probeconfig.ProbeHarvesterConfig{
			User: b.User, Password: b.Password,
			Interval: durationToYAML(b.Interval), Timeout: durationToYAML(b.Timeout),
		}
	}
}

// applyKeptIntervalOverride applies the sidecar harvest interval and timeout to every credential
// block, the same overrides local groups get, without inventing blocks or defaults.
func applyKeptIntervalOverride(payload *probeconfig.ProbeConfigPayload, spec LocalMetadataSpec) {
	if spec.HarvestInterval == "" && spec.HarvestTimeout == "" {
		return
	}
	override := func(interval, timeout *string) {
		applyIntervalOverride(interval, timeout, spec.HarvestInterval, spec.HarvestTimeout, "", "", false)
	}
	if payload.MySQL != nil {
		override(&payload.MySQL.Interval, &payload.MySQL.Timeout)
	}
	if payload.ProxyAdmin != nil {
		override(&payload.ProxyAdmin.Interval, &payload.ProxyAdmin.Timeout)
	}
	if payload.Redis != nil {
		override(&payload.Redis.Interval, &payload.Redis.Timeout)
	}
	for name, cred := range payload.Harvesters {
		override(&cred.Interval, &cred.Timeout)
		payload.Harvesters[name] = cred
	}
}
