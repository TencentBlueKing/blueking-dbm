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

package probe

import (
	"context"
	"errors"
	"fmt"
	"math/rand/v2"
	"os"
	"reflect"
	"time"

	"dbm-services/common/dbha-v2/internal/probe/config"
	"dbm-services/common/dbha-v2/internal/probe/configsync"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/probeconfig"
	"dbm-services/common/dbha-v2/pkg/process"
	"dbm-services/common/dbha-v2/pkg/proto"
)

const (
	// syncJitterDivisor sets the jitter added to each interval to a tenth of it.
	syncJitterDivisor = 10

	// maxStartupDelay caps how long the first sync is held back to spread a fleet restart.
	maxStartupDelay = 30 * time.Second

	// syncPullTimeout bounds one round of fetching from admin. The effective timeout is also
	// capped by the sync interval, so a slow admin cannot make requests overlap.
	syncPullTimeout = 30 * time.Second

	// syncLockTimeout bounds the wait for the config file lock. Failing the round is fine: the
	// next tick retries, whereas waiting indefinitely would pin the goroutine on a stuck peer.
	syncLockTimeout = 10 * time.Second
)

// runAdminSync keeps the config file in step with what admin reports for this machine.
//
// Each round re-reads the settings through config.Snapshot, so turning sync on or off, or
// changing its interval, takes effect on the next round without restarting the probe. The
// goroutine therefore stays alive even while sync is disabled: exiting would make enabling it
// again require a restart.
func (p *Probe) runAdminSync() {
	if p.configPath == "" {
		logger.Warn("config path is empty, periodic admin config sync is disabled")
		return
	}

	// Hold the first round back by a random delay. A fleet restarted together would otherwise
	// query admin in one burst and, since every probe uses the same interval, stay aligned.
	if !p.waitStartupDelay() {
		return
	}

	for {
		admin := config.Snapshot().Admin
		if !admin.SyncEnabled() {
			if !p.sleepOrStop(config.MinSyncInterval) {
				return
			}
			continue
		}

		if !p.sleepOrStop(nextSyncDelay(admin.SyncInterval)) {
			return
		}

		// Re-read: the settings may have changed while this round was waiting.
		p.syncOnce(config.Snapshot().Admin)
	}
}

// syncOnce runs one fetch-and-reconcile round. Every failure is logged and swallowed, because
// a round that cannot complete must leave the running configuration exactly as it was; the next
// round retries.
func (p *Probe) syncOnce(admin config.AdminConfig) {
	if !admin.SyncEnabled() {
		return
	}

	payload, err := p.fetchRemoteConfig(admin)
	noData := false
	if err != nil {
		if !errors.Is(err, configsync.ErrNoData) {
			logger.Warn("fetch config from admin failed, errmsg: %s", err)
			return
		}
		// Admin answered, it just has no metadata for this machine. Overwriting a working
		// config with an empty instance list would silently stop all collection, so only the
		// defaults admin still sends are applied; an older admin sends none.
		if !configsync.HasDefaults(payload) {
			logger.Warn("admin has no metadata for this machine, keeping current config, ip: %s", admin.LocalIP)
			return
		}
		logger.Warn("admin has no metadata for this machine, applying defaults only, ip: %s", admin.LocalIP)
		noData = true
	}

	changed, err := p.reconcile(payload, admin, noData)
	if err != nil {
		logger.Warn("reconcile config file failed, config_path: %s, errmsg: %s", p.configPath, err)
		return
	}
	if !changed {
		return
	}

	logger.Info("config file updated from admin, config_path: %s", p.configPath)
	p.requestReload()
}

func (p *Probe) fetchRemoteConfig(admin config.AdminConfig) (probeconfig.ProbeConfigPayload, error) {
	timeout := syncPullTimeout
	if admin.SyncInterval > 0 && admin.SyncInterval < timeout {
		timeout = admin.SyncInterval
	}

	ctx, cancel := context.WithTimeout(p.parent, timeout)
	defer cancel()

	return configsync.Fetch(ctx, admin.Endpoints, &proto.ProbeConfigRequest{
		BkCloudId: admin.BkCloudID,
		Ip:        admin.LocalIP,
		ClientID:  p.clientID,
	})
}

// reconcileConfigFile brings the config file in line with what admin returned and reports
// whether it had to change anything.
//
// The read-render-compare-write sequence runs as a whole under the config file lock. Doing the
// read and the write as two separately locked steps would leave a gap in which a concurrent
// gen-config could land, and this path would then quietly revert it.
//
// The fetch deliberately happens outside the lock: holding it across a round-trip to admin
// would block gen-config for as long as admin takes to answer.
func (p *Probe) reconcileConfigFile(
	payload probeconfig.ProbeConfigPayload, admin config.AdminConfig,
) (bool, error) {
	return p.reconcile(payload, admin, false)
}

// reconcile is reconcileConfigFile with noData set for a defaults-only payload. Such a payload
// never replaces the instances: local groups render as usual, and without groups the endpoints
// already in the file are kept.
func (p *Probe) reconcile(
	payload probeconfig.ProbeConfigPayload, admin config.AdminConfig, noData bool,
) (bool, error) {
	lockPath, err := process.LockPathFor(p.configPath)
	if err != nil {
		return false, fmt.Errorf("resolve config lock path: %w", err)
	}
	fl, err := process.AcquireFileLock(lockPath, syncLockTimeout)
	if err != nil {
		return false, fmt.Errorf("acquire config lock: %w", err)
	}
	defer func() { _ = fl.Unlock() }()

	disk, diskErr := config.Parse(p.configPath)
	if noData && diskErr != nil {
		// The file's instances cannot be kept when it does not parse; a defaults-only payload
		// must not rewrite it with an empty instance list.
		logger.Warn("config file cannot be parsed, skip applying admin defaults, config_path: %s, errmsg: %s",
			p.configPath, diskErr)
		return false, nil
	}

	if diskErr == nil && !adminPullParamsEqual(disk.Admin, admin) {
		logger.Warn(
			"admin pull params differ from the config file, skip write and request reload, "+
				"file_endpoints: %v, mem_endpoints: %v, file_bk_cloud_id: %d, mem_bk_cloud_id: %d, "+
				"file_local_ip: %s, mem_local_ip: %s",
			disk.Admin.Endpoints, admin.Endpoints,
			disk.Admin.BkCloudID, admin.BkCloudID,
			disk.Admin.LocalIP, admin.LocalIP,
		)
		p.requestReload()
		return false, nil
	}

	// Locally owned fields are taken from the file, not from memory. An operator may have
	// edited the file and not reloaded yet; sourcing these from the applied config would
	// overwrite that edit as soon as the harvester section happens to change. Memory is used
	// only when the file cannot be parsed, which is the self-healing case handled below.
	local := disk
	if diskErr != nil {
		local = config.Snapshot()
	}

	localSpec, specActive, skip := p.loadReconcileLocalSpec(disk, diskErr)
	if skip {
		return false, nil
	}

	var rendered string
	switch {
	case noData && len(localSpec.Groups) == 0:
		rendered, err = configsync.RenderKeepEndpoints(payload, localSpec, disk.Harvester, config.LocalFields(local)...)
	case specActive:
		rendered, err = configsync.RenderLocal(payload, localSpec, config.LocalFields(local)...)
	default:
		rendered, err = configsync.Render(payload, config.LocalFields(local)...)
	}
	if err != nil {
		return false, err
	}

	// Validate before overwriting anything. A rendering defect would otherwise replace a
	// working file with one the probe cannot parse, unattended and on every machine at once.
	// Keeping the old file turns that into a logged warning instead of an outage on restart.
	renderedCfg, err := config.ParseBytes([]byte(rendered))
	if err != nil {
		return false, fmt.Errorf("rendered config does not parse, keeping the current file: %w", err)
	}

	if diskErr != nil {
		logger.Warn("config file cannot be parsed, rewriting it from admin, config_path: %s, errmsg: %s",
			p.configPath, diskErr)
		return process.WriteSecretFileLocked(p.configPath, []byte(rendered))
	}

	if configEquivalent(disk, renderedCfg, specActive) {
		return false, nil
	}

	return process.WriteSecretFileLocked(p.configPath, []byte(rendered))
}

// loadReconcileLocalSpec loads the sidecar named by the on-disk config.
// skip is true when that file is missing or unreadable: this round must not write,
// so a broken sidecar cannot be replaced by remote instances.
func (p *Probe) loadReconcileLocalSpec(
	disk config.Configuration, diskErr error,
) (spec config.LocalMetadataSpec, active, skip bool) {
	if diskErr != nil || disk.LocalMetadataFile == "" {
		return config.LocalMetadataSpec{}, false, false
	}
	sidecarPath := config.ResolveSidecarAbsPath(disk.LocalMetadataFile, p.configPath)
	loaded, loadErr := config.LoadLocalSpec(sidecarPath)
	if loadErr != nil {
		if os.IsNotExist(loadErr) {
			logger.Warn("local metadata file missing, skip this round, file: %s", sidecarPath)
		} else {
			logger.Warn("local metadata file parse failed, skip this round, file: %s, errmsg: %s",
				sidecarPath, loadErr)
		}
		return config.LocalMetadataSpec{}, false, true
	}
	active = !loaded.IsZero()
	if active {
		total := len(loaded.Groups)
		for i, g := range loaded.Groups {
			logger.Info("local metadata applied, source: admin-sync, file: %s, group: %d/%d, %s",
				sidecarPath, i+1, total, g.LogString())
		}
	}
	return loaded, active, false
}

// configEquivalent compares the sections periodic sync owns.
//
// When specActive is false (no sidecar or zero spec), it compares Reporter and Harvester only,
// preserving the existing behavior for machines without local metadata.
// When specActive is true, it also compares Health and LocalMetadataFile, so a sidecar
// change to healthDiskWriteDirs or the sidecar path itself triggers a rewrite and reload.
func configEquivalent(disk, rendered config.Configuration, specActive bool) bool {
	if !reflect.DeepEqual(disk.Reporter, rendered.Reporter) {
		return false
	}
	if !reflect.DeepEqual(disk.Harvester, rendered.Harvester) {
		return false
	}
	if specActive {
		if !reflect.DeepEqual(disk.Health, rendered.Health) {
			return false
		}
		if disk.LocalMetadataFile != rendered.LocalMetadataFile {
			return false
		}
	}
	return true
}

func adminPullParamsEqual(disk, used config.AdminConfig) bool {
	return reflect.DeepEqual(disk.Endpoints, used.Endpoints) &&
		disk.BkCloudID == used.BkCloudID &&
		disk.LocalIP == used.LocalIP
}

// requestReload nudges the reload worker to pick up the new file.
//
// A full buffer means a reload is already queued, and dropping the signal is safe: the worker
// re-reads the file when it runs, so the pending reload will see this change as well.
func (p *Probe) requestReload() {
	select {
	case p.reloadC <- struct{}{}:
	default:
	}
}

// waitStartupDelay spreads the first round across the interval, capped at maxStartupDelay so a
// long interval does not postpone the first sync for hours.
func (p *Probe) waitStartupDelay() bool {
	admin := config.Snapshot().Admin
	if !admin.SyncEnabled() {
		return true
	}

	delay := maxStartupDelay
	if admin.SyncInterval < delay {
		delay = admin.SyncInterval
	}

	return p.sleepOrStop(randomDuration(delay))
}

// nextSyncDelay is the interval plus up to a tenth of it, so probes that started together drift
// apart instead of hitting admin in step forever.
func nextSyncDelay(interval time.Duration) time.Duration {
	jitter := interval / syncJitterDivisor
	if jitter <= 0 {
		return interval
	}

	return interval + randomDuration(jitter)
}

func randomDuration(limit time.Duration) time.Duration {
	if limit <= 0 {
		return 0
	}

	return time.Duration(rand.Int64N(int64(limit)))
}

// sleepOrStop waits for d and reports whether the caller should keep going; it returns false as
// soon as the probe starts shutting down.
func (p *Probe) sleepOrStop(d time.Duration) bool {
	timer := time.NewTimer(d)
	defer timer.Stop()

	select {
	case <-p.shutdown:
		return false
	case <-p.parent.Done():
		return false
	case <-timer.C:
		return true
	}
}
