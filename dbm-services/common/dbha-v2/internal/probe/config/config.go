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

// Package config provides probe configuration loading, structures, and generation from metadata.
package config

import (
	"bytes"
	"sort"
	"sync/atomic"
	"time"

	"dbm-services/common/dbha-v2/pkg/dbtype"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"

	"github.com/spf13/viper"
)

const (
	// defaultPidFile is the fallback pid-file path used when the loaded config
	// leaves pidFile empty, so the running process never operates with an empty
	// pid-file path.
	defaultPidFile = "./pids/probe.pid"

	// MinSyncInterval is the floor applied to admin.syncInterval.
	MinSyncInterval = 10 * time.Second

	// defaultCollectTaskGoroutines is the fallback number of goroutines that run
	// collection tasks, i.e. the fallback cap on instances collected at once.
	defaultCollectTaskGoroutines = 8

	// defaultHostMetricInterval is how often the process-wide host metric sampler
	// refreshes its snapshot when collect.hostMetricInterval is unset.
	defaultHostMetricInterval = 10 * time.Second

	// minHostMetricInterval is the shortest accepted host metric sample interval.
	// One sample itself costs well over a second (cpu.Percent(1s) plus the packet
	// loss sleep), so a smaller interval would keep the sampler busy back to back.
	minHostMetricInterval = 3 * time.Second
)

// Cfg holds the currently applied probe configuration. Concurrent readers must use Snapshot.
var Cfg = defaultConfiguration()

// snapshot mirrors Cfg for lock-free concurrent reads. Apply keeps the two in step.
var snapshot atomic.Pointer[Configuration]

func init() {
	initial := Cfg
	snapshot.Store(&initial)
}

// Apply installs next as the applied configuration.
func Apply(next Configuration) {
	Cfg = next
	applied := next
	snapshot.Store(&applied)
}

// Snapshot returns the configuration currently applied, without racing against hot reload.
func Snapshot() Configuration {
	if applied := snapshot.Load(); applied != nil {
		return *applied
	}
	return Cfg
}

// ClientConfig holds gRPC client tuning (ping, message sizes) and receiver reconnect settings for the probe agent.
type ClientConfig struct {
	PingTime                     time.Duration `yaml:"pingTime"                     mapstructure:"pingTime"`
	PingTimeout                  time.Duration `yaml:"pingTimeout"                  mapstructure:"pingTimeout"`
	MaxReceiveMessageSize        int           `yaml:"maxReceiveMessageSize"        mapstructure:"maxReceiveMessageSize"`
	MaxSendMessageSize           int           `yaml:"maxSendMessageSize"           mapstructure:"maxSendMessageSize"`
	ReceiverReconnectInterval    time.Duration `yaml:"receiverReconnectInterval"    mapstructure:"receiverReconnectInterval"`
	ReceiverMaxReconnectAttempts int           `yaml:"receiverMaxReconnectAttempts" mapstructure:"receiverMaxReconnectAttempts"`
}

// AdminConfig tells the probe where to refresh its own configuration from, and how often.
type AdminConfig struct {
	Endpoints    []string      `yaml:"endpoints"    mapstructure:"endpoints"`
	BkCloudID    uint64        `yaml:"bkCloudID"    mapstructure:"bkCloudID"`
	LocalIP      string        `yaml:"localIP"      mapstructure:"localIP"`
	SyncInterval time.Duration `yaml:"syncInterval" mapstructure:"syncInterval"`
}

// IsZero reports whether the block carries nothing worth writing to disk.
func (a AdminConfig) IsZero() bool {
	return len(a.Endpoints) == 0 && a.BkCloudID == 0 && a.LocalIP == "" && a.SyncInterval == 0
}

// SyncEnabled reports whether periodic sync should run.
func (a AdminConfig) SyncEnabled() bool {
	return a.SyncInterval > 0 && len(a.Endpoints) > 0
}

// CollectConfig controls the machine-wide collection concurrency.
type CollectConfig struct {
	CollectTaskGoroutines int           `yaml:"collectTaskGoroutines" mapstructure:"collectTaskGoroutines"`
	HostMetricInterval    time.Duration `yaml:"hostMetricInterval"    mapstructure:"hostMetricInterval"`
}

// IsZero reports whether the block carries nothing worth writing to disk.
func (c CollectConfig) IsZero() bool {
	return c.CollectTaskGoroutines == 0 && c.HostMetricInterval == 0
}

// ReporterConfig reporter config
type ReporterConfig struct {
	Name        string        `yaml:"name"        mapstructure:"name"`
	Endpoint    string        `yaml:"endpoint"    mapstructure:"endpoint"`
	DataID      uint64        `yaml:"dataID"      mapstructure:"dataID"`
	ConnTimeout time.Duration `yaml:"connTimeout" mapstructure:"connTimeout"`
	BkCloudID   int           `yaml:"bkCloudID"   mapstructure:"bkCloudID"`
	// LocalSocketPort is the local TCP port used by the GSE agent-report SDK on
	// Windows (the SDK selects domain socket vs local TCP by build tag). Zero
	// means unset: on Unix it is ignored, on Windows it must be provided to report
	// via GSE. Kept optional so existing Linux configs (which omit it) are
	// unaffected and generate byte-identical YAML.
	LocalSocketPort uint `yaml:"localSocketPort" mapstructure:"localSocketPort"`
}

// DbEndpointConfig db instance endpoint config
type DbEndpointConfig struct {
	Proto        string                             `yaml:"proto"               mapstructure:"proto"`
	ClusterType  haprobe.DbmMetadataClusterType     `yaml:"clusterType"         mapstructure:"clusterType"`
	MachineType  haprobe.DbmMetadataMachineType     `yaml:"machineType"         mapstructure:"machineType"`
	InstanceRole haprobe.DbmMetadataInstanceRole    `yaml:"instanceRole"        mapstructure:"instanceRole"`
	AccessLayer  haprobe.DbmMetadataAccessLayerType `yaml:"accessLayer"         mapstructure:"accessLayer"`
	Ip           string                             `yaml:"ip"                  mapstructure:"ip"`
	Ports        []string                           `yaml:"ports"               mapstructure:"ports"`
	AdminPorts   []string                           `yaml:"adminPorts"          mapstructure:"adminPorts"`
	ClusterID    int                                `yaml:"clusterID,omitempty" mapstructure:"clusterID"`
	User         string                             `yaml:"user,omitempty"      mapstructure:"user"`
	Password     string                             `yaml:"password,omitempty"  mapstructure:"password"`
}

// RawHarvesterConfig is the common shape of a probe harvester YAML block.
// Known blocks (mysql / mysqlProxyAdmin / redis) and future DB types share this layout.
// Timeout bounds both DSN dial timeout and per-query context timeout for MySQL collectors.
// HeartbeatInterval / ReplDelayInterval only apply to the MySQL family blocks; other
// DB types leave them zero and their collectors fall back to Interval.
type RawHarvesterConfig struct {
	User              string             `yaml:"user"              mapstructure:"user"`
	Password          string             `yaml:"password"          mapstructure:"password"`
	Interval          time.Duration      `yaml:"interval"          mapstructure:"interval"`
	HeartbeatInterval time.Duration      `yaml:"heartbeatInterval" mapstructure:"heartbeatInterval"`
	ReplDelayInterval time.Duration      `yaml:"replDelayInterval" mapstructure:"replDelayInterval"`
	Timeout           time.Duration      `yaml:"timeout"           mapstructure:"timeout"`
	Endpoints         []DbEndpointConfig `yaml:"endpoints"         mapstructure:"endpoints"`
}

// Well-known harvester block names (YAML keys under harvester:).
const (
	HarvesterBlockMySQL           = "mysql"
	HarvesterBlockMySQLProxyAdmin = "mysqlProxyAdmin"
	HarvesterBlockRedis           = "redis"
)

// Precomputed normalized forms of the well-known block names for Block() lookups.
var (
	normBlockMySQL           = dbtype.NormalizeBlockName(HarvesterBlockMySQL)
	normBlockMySQLProxyAdmin = dbtype.NormalizeBlockName(HarvesterBlockMySQLProxyAdmin)
	normBlockRedis           = dbtype.NormalizeBlockName(HarvesterBlockRedis)
)

// HarvesterConfig keeps named mysql/redis/proxyAdmin fields for viper/mapstructure
// zero regression (viper lowercases bare map keys), and Extra collects new DB blocks
// via mapstructure ",remain".
type HarvesterConfig struct {
	MySql           *RawHarvesterConfig            `yaml:"mysql"           mapstructure:"mysql"`
	MySqlProxyAdmin *RawHarvesterConfig            `yaml:"mysqlProxyAdmin" mapstructure:"mysqlProxyAdmin"`
	Redis           *RawHarvesterConfig            `yaml:"redis"           mapstructure:"redis"`
	Extra           map[string]*RawHarvesterConfig `yaml:",inline"         mapstructure:",remain"`
}

// Block returns the config for a harvester block name, or nil if absent.
// The name is normalized so camelCase and lowercase lookups are equivalent.
func (h HarvesterConfig) Block(name string) *RawHarvesterConfig {
	n := dbtype.NormalizeBlockName(name)
	switch n {
	case normBlockMySQL:
		return h.MySql
	case normBlockMySQLProxyAdmin:
		return h.MySqlProxyAdmin
	case normBlockRedis:
		return h.Redis
	default:
		if h.Extra == nil {
			return nil
		}
		return h.Extra[n]
	}
}

// HasEndpoints reports whether the named block exists and lists at least one endpoint.
func (h HarvesterConfig) HasEndpoints(name string) bool {
	b := h.Block(name)
	return b != nil && len(b.Endpoints) > 0
}

// AnyEndpoints reports whether any block, named or extra, lists at least one endpoint.
func (h HarvesterConfig) AnyEndpoints() bool {
	for _, b := range []*RawHarvesterConfig{h.MySql, h.MySqlProxyAdmin, h.Redis} {
		if b != nil && len(b.Endpoints) > 0 {
			return true
		}
	}
	for _, b := range h.Extra {
		if b != nil && len(b.Endpoints) > 0 {
			return true
		}
	}
	return false
}

// HealthConfig health check configuration. DiskWriteDirs lists the directories the probe health
// command writes a marker file into to verify the local disk is writable; empty means fall back to
// the default dirs (DefaultDiskWriteDirs).
type HealthConfig struct {
	DiskWriteDirs []string `yaml:"diskWriteDirs" mapstructure:"diskWriteDirs"`
}

// LogConfig log configuration.
type LogConfig struct {
	Path      string `yaml:"path"      mapstructure:"path"`
	Level     string `yaml:"level"     mapstructure:"level"`
	FileCount int    `yaml:"fileCount" mapstructure:"fileCount"`
	FileSize  int    `yaml:"fileSize"  mapstructure:"fileSize"`
}

// PausePort is one port whose collection is temporarily paused.
type PausePort struct {
	Port     int           `yaml:"port"     mapstructure:"port"`
	Duration time.Duration `yaml:"duration" mapstructure:"duration"`
	ExpireAt int64         `yaml:"expireAt" mapstructure:"expireAt"`
}

// Configuration receiver's configuration
type Configuration struct {
	Name              string          `yaml:"name"              mapstructure:"name"`
	Version           string          `yaml:"version"           mapstructure:"version"`
	ServiceID         string          `yaml:"serviceID"         mapstructure:"serviceID"`
	PidFile           string          `yaml:"pidFile"           mapstructure:"pidFile"`
	Reporter          *ReporterConfig `yaml:"reporter"          mapstructure:"reporter"`
	Client            ClientConfig    `yaml:"client"            mapstructure:"client"`
	Admin             AdminConfig     `yaml:"admin"             mapstructure:"admin"`
	Harvester         HarvesterConfig `yaml:"harvester"         mapstructure:"harvester"`
	Health            HealthConfig    `yaml:"health"            mapstructure:"health"`
	Log               LogConfig       `yaml:"log"               mapstructure:"log"`
	Collect           CollectConfig   `yaml:"collect"           mapstructure:"collect"`
	ClearPorts        []int           `yaml:"clearPorts"        mapstructure:"clearPorts"`
	PausePorts        []PausePort     `yaml:"pausePorts"        mapstructure:"pausePorts"`
	LocalMetadataFile string          `yaml:"localMetadataFile" mapstructure:"localMetadataFile"`
}

// IsPortPaused reports whether collection of port is currently paused.
func (c Configuration) IsPortPaused(port int) bool {
	if len(c.PausePorts) == 0 {
		return false
	}

	now := time.Now().Unix()
	for _, p := range c.PausePorts {
		if p.Port == port && p.ExpireAt > now {
			return true
		}
	}
	return false
}

// NormalizePausePorts sorts entries by port and drops duplicates.
func NormalizePausePorts(ports []PausePort) []PausePort {
	if len(ports) == 0 {
		return nil
	}

	byPort := make(map[int]PausePort, len(ports))
	for _, p := range ports {
		byPort[p.Port] = p
	}

	out := make([]PausePort, 0, len(byPort))
	for _, p := range byPort {
		out = append(out, p)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Port < out[j].Port })
	return out
}

// Parse reads probe configuration from path without mutating the package-level Cfg
// or the global viper instance.
func Parse(configFilePath string) (Configuration, error) {
	v := newConfigViper()

	if configFilePath != "" {
		v.SetConfigFile(configFilePath)
	}

	if err := v.ReadInConfig(); err != nil {
		return Configuration{}, err
	}

	return unmarshalConfig(v)
}

// ParseBytes parses an in-memory YAML document into a Configuration.
func ParseBytes(data []byte) (Configuration, error) {
	v := newConfigViper()

	if err := v.ReadConfig(bytes.NewReader(data)); err != nil {
		return Configuration{}, err
	}

	return unmarshalConfig(v)
}

func newConfigViper() *viper.Viper {
	v := viper.New()
	v.SetConfigName("probe")
	v.SetConfigType("yaml")
	v.AddConfigPath("./etc")
	return v
}

func unmarshalConfig(v *viper.Viper) (Configuration, error) {
	next := defaultConfiguration()
	if err := v.Unmarshal(&next); err != nil {
		return Configuration{}, err
	}

	postProcess(&next)
	return next, nil
}

func postProcess(cfg *Configuration) {
	if cfg.PidFile == "" {
		cfg.PidFile = defaultPidFile
	}
	clampSyncInterval(cfg)
	clampCollect(cfg)
	normalizeHarvesterExtraKeysOn(cfg)
}

// clampCollect repairs unusable collect settings and warns about each repair.
func clampCollect(cfg *Configuration) {
	// A non-positive worker count is unusable: apply the default so the pool runs
	// with a working cap instead of silently ignoring the setting.
	if cfg.Collect.CollectTaskGoroutines <= 0 {
		logger.Warn("collect.collectTaskGoroutines is not positive, fall back to the default value, "+
			"configured: %d, default: %d", cfg.Collect.CollectTaskGoroutines, defaultCollectTaskGoroutines)
		cfg.Collect.CollectTaskGoroutines = defaultCollectTaskGoroutines
	}

	// A non-positive interval is unusable: apply the default so the sampler runs on
	// a working cadence instead of silently ignoring the setting.
	if cfg.Collect.HostMetricInterval <= 0 {
		logger.Warn("collect.hostMetricInterval is not positive, fall back to the default value, "+
			"configured: %s, default: %s", cfg.Collect.HostMetricInterval, defaultHostMetricInterval)
		cfg.Collect.HostMetricInterval = defaultHostMetricInterval
	}

	// A very small interval would keep the sampler running back to back, because
	// one sample takes longer than the interval itself.
	if cfg.Collect.HostMetricInterval > 0 && cfg.Collect.HostMetricInterval < minHostMetricInterval {
		logger.Warn("collect.hostMetricInterval is too small, reset to the minimum value, "+
			"configured: %s, minimum: %s", cfg.Collect.HostMetricInterval, minHostMetricInterval)
		cfg.Collect.HostMetricInterval = minHostMetricInterval
	}
}

// CollectTaskCount returns the effective number of goroutines running collection
// tasks, falling back to the default when the block is unset or non-positive.
func (c CollectConfig) CollectTaskCount() int {
	if c.CollectTaskGoroutines <= 0 {
		return defaultCollectTaskGoroutines
	}
	return c.CollectTaskGoroutines
}

// HostMetricIntervalDuration returns the effective host metric sample interval,
// falling back to the default when the block is unset or non-positive.
func (c CollectConfig) HostMetricIntervalDuration() time.Duration {
	if c.HostMetricInterval <= 0 {
		return defaultHostMetricInterval
	}
	return c.HostMetricInterval
}

func clampSyncInterval(cfg *Configuration) {
	if cfg.Admin.SyncInterval <= 0 || cfg.Admin.SyncInterval >= MinSyncInterval {
		return
	}

	logger.Warn("admin sync interval below the allowed floor, configured: %s, applied: %s",
		cfg.Admin.SyncInterval, MinSyncInterval)
	cfg.Admin.SyncInterval = MinSyncInterval
}

// Load loads probe configuration from file into the package-level Cfg.
func Load(configFilePath string) error {
	next, err := Parse(configFilePath)
	if err != nil {
		return err
	}
	Apply(next)
	return nil
}

// RetainIdentity copies fields that must not change across a hot reload from old into next.
func RetainIdentity(old, next Configuration) Configuration {
	next.PidFile = old.PidFile
	next.Log = old.Log
	return next
}

// DefaultCollectConfig returns the collect settings applied when they are not configured.
func DefaultCollectConfig() CollectConfig {
	return CollectConfig{
		CollectTaskGoroutines: defaultCollectTaskGoroutines,
		HostMetricInterval:    defaultHostMetricInterval,
	}
}

func defaultConfiguration() Configuration {
	return Configuration{
		Name:    "probe",
		PidFile: defaultPidFile,
		Log: LogConfig{
			Path:      "./logs/probe.log",
			Level:     logger.InfoLevel.String(),
			FileCount: 10,
			FileSize:  100,
		},
		Collect: DefaultCollectConfig(),
	}
}

// normalizeHarvesterExtraKeys rebuilds Extra so every map key is normalized.
func normalizeHarvesterExtraKeys() {
	normalizeHarvesterExtraKeysOn(&Cfg)
}

func normalizeHarvesterExtraKeysOn(cfg *Configuration) {
	extra := cfg.Harvester.Extra
	if len(extra) == 0 {
		return
	}
	normalized := make(map[string]*RawHarvesterConfig, len(extra))
	for k, v := range extra {
		normalized[dbtype.NormalizeBlockName(k)] = v
	}
	cfg.Harvester.Extra = normalized
}
