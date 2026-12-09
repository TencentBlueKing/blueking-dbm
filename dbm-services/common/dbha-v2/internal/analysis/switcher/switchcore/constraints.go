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

package switchcore

import (
	"context"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/switcher/switchlogger"
	"dbm-services/common/dbha-v2/internal/analysis/switcher/switchmutex"
	"dbm-services/common/dbha-v2/pkg/gerrors"
	"dbm-services/common/dbha-v2/pkg/logger"
)

const (
	HostLevelSwitchDefaultMaxHostNum     = 32
	HostLevelSwitchDefaultMaxInstanceNum = 64

	ClusterLevelSwitchDefaultMaxClusterNum  = 32
	ClusterLevelSwitchDefaultMaxInstanceNum = 64

	DbmApiDefaultMaxConcurrentRequests = 8

	defaultDbConnectTimeout   = 10 * time.Second
	defaultClusterLockTimeout = 60 * time.Second

	// Backend route refresh uses multiple fast attempts to avoid stalling the switch on unreachable proxies.
	defaultTwemproxyBackendSwitchDialTimeout    = 3 * time.Second
	defaultTwemproxyBackendSwitchCommandTimeout = 3 * time.Second
	defaultTwemproxyBackendSwitchMaxRetry       = 3
	defaultTwemproxyBackendSwitchRetryWait      = 200 * time.Millisecond

	defaultPredixyBackendSwitchDialTimeout    = 3 * time.Second
	defaultPredixyBackendSwitchCommandTimeout = 3 * time.Second
	defaultPredixyBackendSwitchMaxRetry       = 3
	defaultPredixyBackendSwitchRetryWait      = 200 * time.Millisecond
)

// HostLevelSwitchMaxHostConcurrency returns a positive cap for
// parallel host-level switch workers (bounded number of hosts processed concurrently).
func HostLevelSwitchMaxHostConcurrency() int {
	n := config.Cfg.Workflow.SwitchFlow.Common.HostLevelSwitchMaxHostNum
	if n <= 0 {
		logger.Warn("hostLevelSwitchMaxHostNum(%d) is invalid, using default %d",
			n, HostLevelSwitchDefaultMaxHostNum)
		return HostLevelSwitchDefaultMaxHostNum
	}
	return n
}

// HostLevelSwitchMaxInstanceConcurrency returns the cap for
// parallel per-instance switch work on the same host (shared across all switch groups of the host).
func HostLevelSwitchMaxInstanceConcurrency() int {
	n := config.Cfg.Workflow.SwitchFlow.Common.HostLevelSwitchMaxInstanceNum
	if n <= 0 {
		logger.Warn("hostLevelSwitchMaxInstanceNum(%d) is invalid, using default %d",
			n, HostLevelSwitchDefaultMaxInstanceNum)
		return HostLevelSwitchDefaultMaxInstanceNum
	}
	return n
}

// ClusterLevelSwitchMaxClusterConcurrency returns a positive cap for
// parallel cluster-level switch workers.
func ClusterLevelSwitchMaxClusterConcurrency() int {
	n := config.Cfg.Workflow.SwitchFlow.Common.ClusterLevelSwitchMaxClusterNum
	if n <= 0 {
		logger.Warn("max cluster number(%d) for cluster level switch is invalid, using default %d",
			n, ClusterLevelSwitchDefaultMaxClusterNum)
		return ClusterLevelSwitchDefaultMaxClusterNum
	}
	return n
}

// ClusterLevelSwitchMaxInstanceConcurrency returns the cap for
// parallel per-instance work inside one cluster (e.g. pre-switch checks).
func ClusterLevelSwitchMaxInstanceConcurrency() int {
	n := config.Cfg.Workflow.SwitchFlow.Common.ClusterLevelSwitchMaxInstanceNum
	if n <= 0 {
		logger.Warn("clusterLevelSwitchMaxInstanceNum(%d) is invalid, using default %d",
			n, ClusterLevelSwitchDefaultMaxInstanceNum)
		return ClusterLevelSwitchDefaultMaxInstanceNum
	}
	return n
}

// DbmApiMaxConcurrentRequests returns the cap for
// parallel in-flight DBM API calls (e.g. per-instance status update).
func DbmApiMaxConcurrentRequests() int {
	n := config.Cfg.Workflow.SwitchFlow.Common.DbmApiMaxConcurrentRequests
	if n <= 0 {
		logger.Warn("dbmApiMaxConcurrentRequests(%d) is invalid, using default %d",
			n, DbmApiDefaultMaxConcurrentRequests)
		return DbmApiDefaultMaxConcurrentRequests
	}
	return n
}

// DbConnectTimeout returns workflow.switchflow.common.dbConnectTimeout, or default when unset.
func DbConnectTimeout() time.Duration {
	d := config.Cfg.Workflow.SwitchFlow.Common.DbConnectTimeout
	if d <= 0 {
		return defaultDbConnectTimeout
	}
	return d
}

// ClusterLockTimeout returns workflow.switchflow.common.clusterLockTimeout, or default when unset.
func ClusterLockTimeout() time.Duration {
	d := config.Cfg.Workflow.SwitchFlow.Common.ClusterLockTimeout
	if d <= 0 {
		return defaultClusterLockTimeout
	}
	return d
}

// TwemproxyBackendSwitchDialTimeout returns the dial timeout for twemproxy backend rewrite.
func TwemproxyBackendSwitchDialTimeout() time.Duration {
	d := config.Cfg.Workflow.SwitchFlow.Redis.TwemproxyBackendSwitchDialTimeout
	if d <= 0 {
		return defaultTwemproxyBackendSwitchDialTimeout
	}
	return d
}

// TwemproxyBackendSwitchCommandTimeout returns the command timeout for twemproxy backend rewrite.
func TwemproxyBackendSwitchCommandTimeout() time.Duration {
	d := config.Cfg.Workflow.SwitchFlow.Redis.TwemproxyBackendSwitchCommandTimeout
	if d <= 0 {
		return defaultTwemproxyBackendSwitchCommandTimeout
	}
	return d
}

// TwemproxyBackendSwitchMaxRetry returns the retry cap for twemproxy backend rewrite.
func TwemproxyBackendSwitchMaxRetry() int {
	n := config.Cfg.Workflow.SwitchFlow.Redis.TwemproxyBackendSwitchMaxRetry
	if n <= 0 {
		return defaultTwemproxyBackendSwitchMaxRetry
	}
	return n
}

// TwemproxyBackendSwitchRetryWait returns the wait between twemproxy backend rewrite retries.
func TwemproxyBackendSwitchRetryWait() time.Duration {
	d := config.Cfg.Workflow.SwitchFlow.Redis.TwemproxyBackendSwitchRetryWait
	if d <= 0 {
		return defaultTwemproxyBackendSwitchRetryWait
	}
	return d
}

// PredixyBackendSwitchDialTimeout returns the dial timeout for predixy backend rewrite.
func PredixyBackendSwitchDialTimeout() time.Duration {
	d := config.Cfg.Workflow.SwitchFlow.Redis.PredixyBackendSwitchDialTimeout
	if d <= 0 {
		return defaultPredixyBackendSwitchDialTimeout
	}
	return d
}

// PredixyBackendSwitchCommandTimeout returns the command timeout for predixy backend rewrite.
func PredixyBackendSwitchCommandTimeout() time.Duration {
	d := config.Cfg.Workflow.SwitchFlow.Redis.PredixyBackendSwitchCommandTimeout
	if d <= 0 {
		return defaultPredixyBackendSwitchCommandTimeout
	}
	return d
}

// PredixyBackendSwitchMaxRetry returns the retry cap for predixy backend rewrite.
func PredixyBackendSwitchMaxRetry() int {
	n := config.Cfg.Workflow.SwitchFlow.Redis.PredixyBackendSwitchMaxRetry
	if n <= 0 {
		return defaultPredixyBackendSwitchMaxRetry
	}
	return n
}

// PredixyBackendSwitchRetryWait returns the wait between predixy backend rewrite retries.
func PredixyBackendSwitchRetryWait() time.Duration {
	d := config.Cfg.Workflow.SwitchFlow.Redis.PredixyBackendSwitchRetryWait
	if d <= 0 {
		return defaultPredixyBackendSwitchRetryWait
	}
	return d
}

// LockClusterWithTimeout locks a cluster, waiting at most timeout for its turn.
// It stops waiting as soon as ctx is done, so a cancelled switch flow does not
// keep sitting in the lock queue.
//
// It returns the unlock function and error. The returned unlock function is
// always safe to call, including on the error path, and releasing twice is a
// no-op: the lock can only ever be released by the caller that acquired it.
func LockClusterWithTimeout(ctx context.Context, logFunc switchlogger.SwitchLogFunc,
	clusterKey ClusterKey, timeout time.Duration) (func(), error) {
	noopUnlock := func() {}

	if clusterKey == "" {
		return noopUnlock, gerrors.New(gerrors.Failure, "cluster key is empty")
	}

	logFunc(switchlogger.SwitchInfo, "try to acquire cluster lock: %s, timeout: %s", clusterKey, timeout)

	lockCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	releaser, acquired := switchmutex.AcquireLock(lockCtx, string(clusterKey))
	if !acquired {
		// Distinguish "the flow was cancelled" from "the lock stayed busy", so
		// that a shutdown is not reported as lock contention.
		if ctx.Err() != nil {
			logFunc(switchlogger.SwitchError, "canceled while acquiring cluster lock: %s", clusterKey)
			return noopUnlock, gerrors.Newf(gerrors.Failure,
				"canceled while acquiring cluster lock: %s", clusterKey)
		}
		logFunc(switchlogger.SwitchError, "timeout to acquire cluster lock: %s", clusterKey)
		return noopUnlock, gerrors.Newf(gerrors.Failure, "timeout to acquire cluster lock: %s", clusterKey)
	}

	logFunc(switchlogger.SwitchInfo, "successfully acquired cluster lock: %s", clusterKey)
	return func() {
		releaser.Unlock()
		logFunc(switchlogger.SwitchInfo, "released cluster lock: %s", clusterKey)
	}, nil
}
