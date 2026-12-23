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
	"time"

	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"
)

const (
	// DefaultReadDbMetricOffsetCommon is the status look-back window of every DB type without
	// a dedicated window.
	DefaultReadDbMetricOffsetCommon = -30 * time.Second

	// DefaultReadDbMetricOffsetRedis is the Redis status look-back window. Redis probes report
	// every 5s, so a missing report is noticed within three report cycles.
	DefaultReadDbMetricOffsetRedis = -15 * time.Second
)

// DbMetricOffsets holds the status look-back windows per DB type. Each value is a negative
// offset from now: a status row updated before now+offset counts as not reported, so the
// window is how long AM tolerates a probe not reporting an instance.
type DbMetricOffsets struct {
	Common time.Duration `yaml:"common" mapstructure:"common"`
	Redis  time.Duration `yaml:"redis"  mapstructure:"redis"`
}

// DefaultDbMetricOffsets returns the built-in look-back windows.
func DefaultDbMetricOffsets() DbMetricOffsets {
	return DbMetricOffsets{
		Common: DefaultReadDbMetricOffsetCommon,
		Redis:  DefaultReadDbMetricOffsetRedis,
	}
}

// For returns the look-back window of dbType. Only Redis has a dedicated window; every other
// type uses Common.
func (o DbMetricOffsets) For(dbType haprobe.DbType) time.Duration {
	if dbType == haprobe.DbTypeRedis {
		return o.Redis
	}
	return o.Common
}

// Widest returns the window reaching furthest back over all DB types. Readers that must keep
// every row some DB type may still read, such as retention, size themselves by it.
func (o DbMetricOffsets) Widest() time.Duration {
	return min(o.Common, o.Redis)
}

// normalizeDbMetricOffsets replaces non-negative windows with the defaults. A zero or
// positive offset puts the cutoff at or after now, so no status row would ever be read and
// every instance would look unreported.
func normalizeDbMetricOffsets(o DbMetricOffsets) DbMetricOffsets {
	o.Common = negativeMetricOffset("common", o.Common, DefaultReadDbMetricOffsetCommon)
	o.Redis = negativeMetricOffset("redis", o.Redis, DefaultReadDbMetricOffsetRedis)
	return o
}

func negativeMetricOffset(name string, offset, fallback time.Duration) time.Duration {
	if offset < 0 {
		return offset
	}

	logger.Warn("invalid workflow.readDbMetricOffsetDuration.%s, it must be negative, configured: %s, fallback: %s",
		name, offset, fallback)
	return fallback
}
