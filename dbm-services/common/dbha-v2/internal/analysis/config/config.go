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

// Package config provides configuration management for the DBHA v2 analysis module.
package config

import (
	"fmt"
	"strings"
	"time"

	"dbm-services/common/dbha-v2/pkg/logger"

	"github.com/spf13/viper"
)

// defaultPidFile is the fallback pid-file path used when the loaded config
// leaves pidFile empty, so the running process never operates with an empty
// pid-file path.
const defaultPidFile = "./pids/analysis.pid"

// defaultSshTimeout is the default overall time budget of one SSH probe.
const defaultSshTimeout = 10 * time.Second

const (
	// defaultDbmApiTimeout is the fallback timeout for regular DBM and DBHA v1 API requests.
	defaultDbmApiTimeout = 10 * time.Second
	// defaultDbmApiLongTimeout is the fallback timeout for slower switch-related APIs.
	defaultDbmApiLongTimeout = 30 * time.Second
)

// DefaultDbmApiMetadataConcurrency is the default number of concurrent metadata requests
// during one periodic DBM metadata sync round.
const DefaultDbmApiMetadataConcurrency = 4

var Cfg = Configuration{
	Name:    "analysis",
	PidFile: defaultPidFile,
	Workflow: WorkflowConfig{
		WorkerBusinessCount:        100,
		LockBusinessWaitTimeout:    5 * time.Second,
		ScanTimeout:                60 * time.Second,
		ScanInterval:               3 * time.Second,
		UpdateDbmCacheInterval:     10 * time.Second,
		ReadDbMetaOffsetDuration:   -24 * time.Hour,
		ReadDbMetricOffsetDuration: DefaultDbMetricOffsets(),
		ReadDbEventOffsetDuration:  -10 * time.Minute,
		PopInterval:                5 * time.Second,
		PopSwitchSemSize:           10,
		WindowDuration:             0,
		InflightTTL:                30 * time.Second,
		ReportedInstanceTTL:        10 * time.Minute,
		SwitchTimeout:              10 * time.Minute,
		StaleMetadataSyncTimeout:   DefaultStaleMetadataSyncTimeout,
		DbmApiMetadataHashCnt:      minDbmApiMetadataHashCnt,
		DbmApiMetadataConcurrency:  DefaultDbmApiMetadataConcurrency,
		EnableWhiteListForSwitch:   true,
		EnableWhiteListForScan:     true,
		SwitchFlow: SwitchFlowConfig{
			Common: SwitchFlowCommonConfig{
				HostLevelSwitchMaxHostNum:        32,
				HostLevelSwitchMaxInstanceNum:    64,
				ClusterLevelSwitchMaxClusterNum:  32,
				ClusterLevelSwitchMaxInstanceNum: 64,
				DbmApiMaxConcurrentRequests:      8,
				DbConnectTimeout:                 10 * time.Second,
				SwitchLogWriteTimeout:            1 * time.Second,
				SwitchLogOpenCheckTimeout:        10 * time.Second,
				SwitchLogBatchSize:               64,
				SwitchLogFlushInterval:           200 * time.Millisecond,
				SwitchLogQueueSize:               64000,
				SwitchLogCloseTimeout:            60 * time.Second,
				ClusterLockTimeout:               60 * time.Second,
				EnableCacheStatusSync:            true,
				CacheStatusSyncTimeout:           5 * time.Second,
			},
			Mysql: SwitchFlowMysqlConfig{
				ExecSqlTimeout:                30 * time.Second,
				TdbctlFlushRoutingTimeout:     30 * time.Second,
				AllowedIgnoreCheckSum:         false,
				AllowedIgnoreSlaveDelay:       false,
				AllowedSlowBytes:              0,
				AllowedMaxChecksumFailCnt:     2,
				AllowedMaxHeartbeatDelay:      600,
				AllowedMaxSecondsBehindMaster: 600,
			},
			Redis: SwitchFlowRedisConfig{
				CommandTimeout:                       10 * time.Second,
				TwemproxyBackendSwitchDialTimeout:    3 * time.Second,
				TwemproxyBackendSwitchCommandTimeout: 3 * time.Second,
				TwemproxyBackendSwitchMaxRetry:       3,
				TwemproxyBackendSwitchRetryWait:      200 * time.Millisecond,
				PredixyBackendSwitchDialTimeout:      3 * time.Second,
				PredixyBackendSwitchCommandTimeout:   3 * time.Second,
				PredixyBackendSwitchMaxRetry:         3,
				PredixyBackendSwitchRetryWait:        200 * time.Millisecond,
			},
		},
		Retention: DefaultRetentionConfig(),
	},

	Monitor: MonitorConfig{
		Timeout: 10 * time.Second,
	},

	Log: LogConfig{
		Path:      "./logs/analysis.log",
		Level:     logger.InfoLevel.String(),
		FileCount: 10,
		FileSize:  100,
	},
}

// DiscoveryConfig discovery configuration
type DiscoveryConfig struct {
	Endpoint             string        `yaml:"endpoint"              mapstructure:"endpoint"`
	User                 string        `yaml:"user"                  mapstructure:"user"`
	Password             string        `yaml:"password"              mapstructure:"password"`
	CertFile             string        `yaml:"certFile"              mapstructure:"certFile"`
	KeyFile              string        `yaml:"keyFile"               mapstructure:"keyFile"`
	TrustedCAFile        string        `yaml:"trustedCAFile"         mapstructure:"trustedCAFile"`
	ServiceTimerInterval time.Duration `yaml:"serviceTimerInterval"  mapstructure:"serviceTimerInterval"`
	ServiceUpdateTimeout time.Duration `yaml:"serviceUpdateTimeout"  mapstructure:"serviceUpdateTimeout"`
}

// DbmApi the API config of the DBM metadata
type DbmApi struct {
	Api     string        `yaml:"api"     mapstructure:"api"`
	Token   string        `yaml:"token"   mapstructure:"token"`
	Timeout time.Duration `yaml:"timeout" mapstructure:"timeout"`
}

// SwitchFlowConfig groups switch-flow settings by shared / mysql / redis.
type SwitchFlowConfig struct {
	Common SwitchFlowCommonConfig `yaml:"common" mapstructure:"common"`
	Mysql  SwitchFlowMysqlConfig  `yaml:"mysql"  mapstructure:"mysql"`
	Redis  SwitchFlowRedisConfig  `yaml:"redis"  mapstructure:"redis"`
}

// SwitchFlowCommonConfig holds switch-flow settings shared by all database types.
type SwitchFlowCommonConfig struct {
	DbmApiMaxConcurrentRequests      int           `yaml:"dbmApiMaxConcurrentRequests"      mapstructure:"dbmApiMaxConcurrentRequests"`
	HostLevelSwitchMaxHostNum        int           `yaml:"hostLevelSwitchMaxHostNum"        mapstructure:"hostLevelSwitchMaxHostNum"`
	HostLevelSwitchMaxInstanceNum    int           `yaml:"hostLevelSwitchMaxInstanceNum"    mapstructure:"hostLevelSwitchMaxInstanceNum"`
	ClusterLevelSwitchMaxClusterNum  int           `yaml:"clusterLevelSwitchMaxClusterNum"  mapstructure:"clusterLevelSwitchMaxClusterNum"`
	ClusterLevelSwitchMaxInstanceNum int           `yaml:"clusterLevelSwitchMaxInstanceNum" mapstructure:"clusterLevelSwitchMaxInstanceNum"`
	DbConnectTimeout                 time.Duration `yaml:"dbConnectTimeout"                 mapstructure:"dbConnectTimeout"`
	SwitchLogWriteTimeout            time.Duration `yaml:"switchLogWriteTimeout"            mapstructure:"switchLogWriteTimeout"`
	SwitchLogOpenCheckTimeout        time.Duration `yaml:"switchLogOpenCheckTimeout"        mapstructure:"switchLogOpenCheckTimeout"`
	SwitchLogBatchSize               int           `yaml:"switchLogBatchSize"               mapstructure:"switchLogBatchSize"`
	SwitchLogFlushInterval           time.Duration `yaml:"switchLogFlushInterval"           mapstructure:"switchLogFlushInterval"`
	SwitchLogQueueSize               int           `yaml:"switchLogQueueSize"               mapstructure:"switchLogQueueSize"`
	SwitchLogCloseTimeout            time.Duration `yaml:"switchLogCloseTimeout"            mapstructure:"switchLogCloseTimeout"`
	ClusterLockTimeout               time.Duration `yaml:"clusterLockTimeout"               mapstructure:"clusterLockTimeout"`
	EnableCacheStatusSync            bool          `yaml:"enableCacheStatusSync"            mapstructure:"enableCacheStatusSync"`
	CacheStatusSyncTimeout           time.Duration `yaml:"cacheStatusSyncTimeout"           mapstructure:"cacheStatusSyncTimeout"`
}

// SwitchFlowMysqlConfig holds MySQL / TenDB switch-flow settings.
type SwitchFlowMysqlConfig struct {
	ExecSqlTimeout                time.Duration `yaml:"execSqlTimeout"                     mapstructure:"execSqlTimeout"`
	TdbctlFlushRoutingTimeout     time.Duration `yaml:"tdbctlFlushRoutingTimeout"          mapstructure:"tdbctlFlushRoutingTimeout"`
	AllowedIgnoreCheckSum         bool          `yaml:"slaveAllowedIgnoreCheckSum"         mapstructure:"slaveAllowedIgnoreCheckSum"`
	AllowedIgnoreSlaveDelay       bool          `yaml:"slaveAllowedIgnoreSlaveDelay"       mapstructure:"slaveAllowedIgnoreSlaveDelay"`
	AllowedSlowBytes              int           `yaml:"slaveAllowedSlowBytes"              mapstructure:"slaveAllowedSlowBytes"`
	AllowedMaxChecksumFailCnt     int           `yaml:"slaveAllowedMaxChecksumFailCnt"     mapstructure:"slaveAllowedMaxChecksumFailCnt"`
	AllowedMaxHeartbeatDelay      int           `yaml:"slaveAllowedMaxHeartbeatDelay"      mapstructure:"slaveAllowedMaxHeartbeatDelay"`
	AllowedMaxSecondsBehindMaster int           `yaml:"slaveAllowedMaxSecondsBehindMaster" mapstructure:"slaveAllowedMaxSecondsBehindMaster"`
}

// SwitchFlowRedisConfig holds Redis switch-flow settings.
type SwitchFlowRedisConfig struct {
	CommandTimeout                       time.Duration `yaml:"commandTimeout"                       mapstructure:"commandTimeout"`
	TwemproxyBackendSwitchDialTimeout    time.Duration `yaml:"twemproxyBackendSwitchDialTimeout"    mapstructure:"twemproxyBackendSwitchDialTimeout"`
	TwemproxyBackendSwitchCommandTimeout time.Duration `yaml:"twemproxyBackendSwitchCommandTimeout" mapstructure:"twemproxyBackendSwitchCommandTimeout"`
	TwemproxyBackendSwitchMaxRetry       int           `yaml:"twemproxyBackendSwitchMaxRetry"       mapstructure:"twemproxyBackendSwitchMaxRetry"`
	TwemproxyBackendSwitchRetryWait      time.Duration `yaml:"twemproxyBackendSwitchRetryWait"      mapstructure:"twemproxyBackendSwitchRetryWait"`
	PredixyBackendSwitchDialTimeout      time.Duration `yaml:"predixyBackendSwitchDialTimeout"      mapstructure:"predixyBackendSwitchDialTimeout"`
	PredixyBackendSwitchCommandTimeout   time.Duration `yaml:"predixyBackendSwitchCommandTimeout"   mapstructure:"predixyBackendSwitchCommandTimeout"`
	PredixyBackendSwitchMaxRetry         int           `yaml:"predixyBackendSwitchMaxRetry"         mapstructure:"predixyBackendSwitchMaxRetry"`
	PredixyBackendSwitchRetryWait        time.Duration `yaml:"predixyBackendSwitchRetryWait"        mapstructure:"predixyBackendSwitchRetryWait"`
}

// WorkflowConfig workflow's configuration
type WorkflowConfig struct {
	WorkerBusinessCount          int              `yaml:"workerBusinessCount"          mapstructure:"workerBusinessCount"`
	LockBusinessWaitTimeout      time.Duration    `yaml:"lockBusinessWaitTimeout"      mapstructure:"lockBusinessWaitTimeout"`
	ScanTimeout                  time.Duration    `yaml:"scanTimeout"                  mapstructure:"scanTimeout"`
	ScanInterval                 time.Duration    `yaml:"scanInterval"                 mapstructure:"scanInterval"`
	UpdateDbmCacheInterval       time.Duration    `yaml:"updateDbmCacheInterval"       mapstructure:"updateDbmCacheInterval"`
	ReadDbMetaOffsetDuration     time.Duration    `yaml:"readDbMetaOffsetDuration"     mapstructure:"readDbMetaOffsetDuration"`
	ReadDbMetricOffsetDuration   DbMetricOffsets  `yaml:"readDbMetricOffsetDuration"   mapstructure:"readDbMetricOffsetDuration"`
	ReadDbEventOffsetDuration    time.Duration    `yaml:"readDbEventOffsetDuration"    mapstructure:"readDbEventOffsetDuration"`
	EnableSwitching              bool             `yaml:"enableSwitching"              mapstructure:"enableSwitching"`
	EnableWhiteListForSwitch     bool             `yaml:"enableWhiteListForSwitch"     mapstructure:"enableWhiteListForSwitch"`
	EnableWhiteListForScan       bool             `yaml:"enableWhiteListForScan"       mapstructure:"enableWhiteListForScan"`
	WindowDuration               time.Duration    `yaml:"windowDuration"               mapstructure:"windowDuration"`
	PopInterval                  time.Duration    `yaml:"popInterval"                  mapstructure:"popInterval"`
	PopSwitchSemSize             int              `yaml:"popSwitchSemSize"             mapstructure:"popSwitchSemSize"`
	InflightTTL                  time.Duration    `yaml:"inflightTTL"                  mapstructure:"inflightTTL"`
	ReportedInstanceTTL          time.Duration    `yaml:"reportedInstanceTTL"          mapstructure:"reportedInstanceTTL"`
	SwitchTimeout                time.Duration    `yaml:"switchTimeout"                mapstructure:"switchTimeout"`
	StaleMetadataSyncTimeout     time.Duration    `yaml:"staleMetadataSyncTimeout"     mapstructure:"staleMetadataSyncTimeout"`
	DbmApiMetadataHashCnt        int              `yaml:"dbmApiMetadataHashCnt"        mapstructure:"dbmApiMetadataHashCnt"`
	DbmApiMetadataConcurrency    int              `yaml:"dbmApiMetadataConcurrency"    mapstructure:"dbmApiMetadataConcurrency"`
	SwitchFlow                   SwitchFlowConfig `yaml:"switchflow"                   mapstructure:"switchflow"`
	Retention                    RetentionConfig  `yaml:"retention"                    mapstructure:"retention"`
	DbmApiMetadata               DbmApi           `yaml:"dbmApiMetadata"               mapstructure:"dbmApiMetadata"`
	DbmApiUpdateStatus           DbmApi           `yaml:"dbmApiUpdateStatus"           mapstructure:"dbmApiUpdateStatus"`
	DbmApiSetMachinesUnavailable DbmApi           `yaml:"dbmApiSetMachinesUnavailable" mapstructure:"dbmApiSetMachinesUnavailable"`
	DbmApiSwapMysqlRole          DbmApi           `yaml:"dbmApiSwapMysqlRole"          mapstructure:"dbmApiSwapMysqlRole"`
	DbmApiSwapTendisCluster      DbmApi           `yaml:"dbmApiSwapTendisCluster"      mapstructure:"dbmApiSwapTendisCluster"`
	DbmApiDomainGet              DbmApi           `yaml:"dbmApiDomainGet"              mapstructure:"dbmApiDomainGet"`
	DbmApiDomainDelete           DbmApi           `yaml:"dbmApiDomainDelete"           mapstructure:"dbmApiDomainDelete"`
	DbmApiCLBDeregister          DbmApi           `yaml:"dbmApiCLBDeregister"          mapstructure:"dbmApiCLBDeregister"`
	DbmApiPolarisUnbind          DbmApi           `yaml:"dbmApiPolarisUnbind"          mapstructure:"dbmApiPolarisUnbind"`
	DbmApiDumperSwitch           DbmApi           `yaml:"dbmApiDumperSwitch"           mapstructure:"dbmApiDumperSwitch"`
	DbmApiQueryRedisPassword     DbmApi           `yaml:"dbmApiQueryRedisPassword"     mapstructure:"dbmApiQueryRedisPassword"`
	Dbhav1ApiBlackWhitelistGet   DbmApi           `yaml:"dbhav1ApiBlackWhitelistGet"   mapstructure:"dbhav1ApiBlackWhitelistGet"`
}

// MysqlDatabaseConfig mysql's configuration
type MysqlDatabaseConfig struct {
	User          string        `yaml:"user"          mapstructure:"user"`
	Password      string        `yaml:"password"      mapstructure:"password"`
	ProxyUser     string        `yaml:"proxyUser"     mapstructure:"proxyUser"`
	ProxyPassword string        `yaml:"proxyPassword" mapstructure:"proxyPassword"`
	Timeout       time.Duration `yaml:"timeout"       mapstructure:"timeout"`
}

// DatabaseConfig database's configuration
type DatabaseConfig struct {
	Mysql MysqlDatabaseConfig `yaml:"mysql" mapstructure:"mysql"`
}

// DetectorConfig detector's configuration
type DetectorConfig struct {
	// CheckProbeProcessCmd remote SSH command; only "cd <workdir> && ./bin/dbha-probe health -j"
	// or the same command with ./dbha-probe is allowed.
	CheckProbeProcessCmd string `yaml:"checkProbeProcessCmd" mapstructure:"checkProbeProcessCmd"`
	Ssh                  struct {
		Port      int           `yaml:"port"      mapstructure:"port"`
		User      string        `yaml:"user"      mapstructure:"user"`
		Password  string        `yaml:"password"  mapstructure:"password"`
		Timeout   time.Duration `yaml:"timeout"   mapstructure:"timeout"`
		MaxUptime int64         `yaml:"maxUptime" mapstructure:"maxUptime"`
	} `yaml:"ssh" mapstructure:"ssh"`
}

// MonitorConfig monitor's configuration
type MonitorConfig struct {
	DataID            uint64        `yaml:"dataID"            mapstructure:"dataID"`
	Timeout           time.Duration `yaml:"timeout"           mapstructure:"timeout"`
	AccessToken       string        `yaml:"accessToken"       mapstructure:"accessToken"`
	BkMonitorBeat     string        `yaml:"bkMonitorBeat"     mapstructure:"bkMonitorBeat"`
	BkMonitorEndpoint string        `yaml:"bkMonitorEndpoint" mapstructure:"bkMonitorEndpoint"`
}

// StorageConfig storage's configuration
type StorageConfig struct {
	Endpoint string        `yaml:"endpoint"  mapstructure:"endpoint"`
	User     string        `yaml:"user"      mapstructure:"user"`
	Password string        `yaml:"password"  mapstructure:"password"`
	Timeout  time.Duration `yaml:"timeout"   mapstructure:"timeout"`
}

// ApmConfig Apm's configuration
type ApmConfig struct {
	ReadTimeout   time.Duration `yaml:"readTimeout"   mapstructure:"readTimeout"`
	WriteTimeout  time.Duration `yaml:"writeTimeout"  mapstructure:"writeTimeout"`
	ListenAddress string        `yaml:"listenAddress" mapstructure:"listenAddress"`
}

// LogConfig log configuration
type LogConfig struct {
	Path      string `yaml:"path"      mapstructure:"path"`
	Level     string `yaml:"level"     mapstructure:"level"`
	FileCount int    `yaml:"fileCount" mapstructure:"fileCount"`
	FileSize  int    `yaml:"fileSize"  mapstructure:"fileSize"`
}

// Configuration receiver's configuration
type Configuration struct {
	Name      string          `yaml:"name"      mapstructure:"name"`
	Version   string          `yaml:"version"   mapstructure:"version"`
	PidFile   string          `yaml:"pidFile"   mapstructure:"pidFile"`
	Discovery DiscoveryConfig `yaml:"discovery" mapstructure:"discovery"`
	Apm       ApmConfig       `yaml:"apm"       mapstructure:"apm"`
	Workflow  WorkflowConfig  `yaml:"workflow"  mapstructure:"workflow"`
	Database  DatabaseConfig  `yaml:"database"  mapstructure:"database"`
	Detector  DetectorConfig  `yaml:"detector"  mapstructure:"detector"`
	Monitor   MonitorConfig   `yaml:"monitor"   mapstructure:"monitor"`
	Storage   StorageConfig   `yaml:"storage"   mapstructure:"storage"`
	Log       LogConfig       `yaml:"log"       mapstructure:"log"`
}

// Load loads analysis configuration from file
func Load(configFilePath string) error {
	viper.SetConfigName("analysis")
	viper.SetConfigType("yaml")
	viper.AddConfigPath("./etc")

	if configFilePath != "" {
		viper.SetConfigFile(configFilePath)
	}

	if err := viper.ReadInConfig(); err != nil {
		return err
	}

	if err := viper.Unmarshal(&Cfg); err != nil {
		return err
	}

	Cfg.Workflow.ReadDbMetricOffsetDuration = normalizeDbMetricOffsets(Cfg.Workflow.ReadDbMetricOffsetDuration)
	Cfg.Workflow.DbmApiMetadataHashCnt = clampDbmApiMetadataHashCnt(Cfg.Workflow.DbmApiMetadataHashCnt)
	Cfg.Workflow.DbmApiMetadataConcurrency = DbmApiMetadataConcurrency()
	normalizeDbmApiTimeouts()

	if Cfg.PidFile == "" {
		Cfg.PidFile = defaultPidFile
	}

	if Cfg.Detector.CheckProbeProcessCmd == "" {
		Cfg.Detector.CheckProbeProcessCmd = defaultCheckProbeProcessCmd
	}
	if err := validateCheckProbeProcessCmd(Cfg.Detector.CheckProbeProcessCmd); err != nil {
		return err
	}

	Cfg.Detector.Ssh.Timeout = clampSshTimeout(Cfg.Detector.Ssh.Timeout)

	return ValidateWhiteListForScan()
}

// ValidateWhiteListForScan checks that the DBHA v1 whitelist API is configured when
// workflow.enableWhiteListForScan is on. Without it every business scan fails the
// whitelist query and is skipped, so nothing is probed.
// It returns nil when the scan whitelist is disabled or the API is non-empty.
func ValidateWhiteListForScan() error {
	if !Cfg.Workflow.EnableWhiteListForScan {
		return nil
	}

	if strings.TrimSpace(Cfg.Workflow.Dbhav1ApiBlackWhitelistGet.Api) == "" {
		return fmt.Errorf("invalid workflow config: dbhav1ApiBlackWhitelistGet.api is empty while " +
			"enableWhiteListForScan is true, set the api or set enableWhiteListForScan: false")
	}

	return nil
}

// SwitchIDVersion is the version prefix for generated switch IDs
const (
	SwitchIDVersion          = "00"
	minDbmApiMetadataHashCnt = 200
	// DefaultStaleMetadataSyncTimeout bounds the background cleanup and sync of stale metadata cache rows.
	DefaultStaleMetadataSyncTimeout = 3 * time.Second
)

func clampDbmApiMetadataHashCnt(hashCnt int) int {
	if hashCnt < minDbmApiMetadataHashCnt {
		logger.Warn(
			"dbm api metadata hash count too small, configured: %d, fallback: %d",
			hashCnt, minDbmApiMetadataHashCnt,
		)
		return minDbmApiMetadataHashCnt
	}

	return hashCnt
}

// DbmApiMetadataConcurrency returns the configured concurrent metadata sync request count,
// falling back to DefaultDbmApiMetadataConcurrency when the value is invalid.
func DbmApiMetadataConcurrency() int {
	concurrency := Cfg.Workflow.DbmApiMetadataConcurrency
	if concurrency <= 0 {
		logger.Warn(
			"dbm api metadata concurrency is invalid, configured: %d, fallback: %d",
			concurrency, DefaultDbmApiMetadataConcurrency,
		)
		return DefaultDbmApiMetadataConcurrency
	}

	return concurrency
}

func normalizeDbmApiTimeouts() {
	normalizeDbmApiTimeout("dbmApiMetadata", &Cfg.Workflow.DbmApiMetadata, defaultDbmApiTimeout)
	normalizeDbmApiTimeout("dbmApiUpdateStatus", &Cfg.Workflow.DbmApiUpdateStatus, defaultDbmApiTimeout)
	normalizeDbmApiTimeout("dbmApiSetMachinesUnavailable", &Cfg.Workflow.DbmApiSetMachinesUnavailable, defaultDbmApiTimeout)
	normalizeDbmApiTimeout("dbmApiSwapMysqlRole", &Cfg.Workflow.DbmApiSwapMysqlRole, defaultDbmApiLongTimeout)
	normalizeDbmApiTimeout("dbmApiSwapTendisCluster", &Cfg.Workflow.DbmApiSwapTendisCluster, defaultDbmApiLongTimeout)
	normalizeDbmApiTimeout("dbmApiDomainGet", &Cfg.Workflow.DbmApiDomainGet, defaultDbmApiLongTimeout)
	normalizeDbmApiTimeout("dbmApiDomainDelete", &Cfg.Workflow.DbmApiDomainDelete, defaultDbmApiLongTimeout)
	normalizeDbmApiTimeout("dbmApiCLBDeregister", &Cfg.Workflow.DbmApiCLBDeregister, defaultDbmApiLongTimeout)
	normalizeDbmApiTimeout("dbmApiPolarisUnbind", &Cfg.Workflow.DbmApiPolarisUnbind, defaultDbmApiLongTimeout)
	normalizeDbmApiTimeout("dbmApiDumperSwitch", &Cfg.Workflow.DbmApiDumperSwitch, defaultDbmApiTimeout)
	normalizeDbmApiTimeout("dbmApiQueryRedisPassword", &Cfg.Workflow.DbmApiQueryRedisPassword, defaultDbmApiTimeout)
	normalizeDbmApiTimeout("dbhav1ApiBlackWhitelistGet", &Cfg.Workflow.Dbhav1ApiBlackWhitelistGet, defaultDbmApiTimeout)
}

func normalizeDbmApiTimeout(name string, api *DbmApi, fallback time.Duration) {
	if api.Timeout > 0 {
		return
	}

	logger.Warn("invalid api timeout, api-name: %s, timeout: %s, fallback: %s", name, api.Timeout, fallback)
	api.Timeout = fallback
}

func clampSshTimeout(timeout time.Duration) time.Duration {
	if timeout <= 0 {
		logger.Warn("invalid detector ssh timeout: %s, fallback: %s", timeout, defaultSshTimeout)
		return defaultSshTimeout
	}

	return timeout
}

func init() {
	Cfg.Detector.CheckProbeProcessCmd = defaultCheckProbeProcessCmd
	Cfg.Detector.Ssh.Port = 22
	Cfg.Detector.Ssh.User = "root"
	Cfg.Detector.Ssh.Timeout = defaultSshTimeout
	Cfg.Database.Mysql.Timeout = 10 * time.Second
	Cfg.Storage.Timeout = 10 * time.Second
}
