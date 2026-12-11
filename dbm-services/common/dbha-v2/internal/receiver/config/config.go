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

// Package config provides configuration management for the DBHA v2 receiver module.
package config

import (
	"time"

	"dbm-services/common/dbha-v2/pkg/logger"

	"github.com/spf13/viper"
)

// defaultPidFile is the fallback pid-file path used when the loaded config
// leaves pidFile empty, so the running process never operates with an empty
// pid-file path.
const defaultPidFile = "./pids/receiver.pid"

var Cfg = Configuration{
	Name:    "receiver",
	PidFile: defaultPidFile,
	Log: LogConfig{
		Path:      "./logs/receiver.log",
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

// ApmConfig apm's configuration
type ApmConfig struct {
	ReadTimeout   time.Duration `yaml:"readTimeout"   mapstructure:"readTimeout"`
	WriteTimeout  time.Duration `yaml:"writeTimeout"  mapstructure:"writeTimeout"`
	ListenAddress string        `yaml:"listenAddress" mapstructure:"listenAddress"`
}

// SourceConfig define the information of data input stream.
// name, enable, and endpoint are shared by Kafka and probe.
// Kafka reads the net timeouts, user, password, mechanism, topics, maxMessageAge,
// and the five batch fields (batchSize, batchMaxBytes, batchLinger, channelBufferSize,
// maxProcessingTime). Probe reads bufferSize and the five gRPC fields.
type SourceConfig struct {
	Name                      string        `yaml:"name"                       mapstructure:"name"`
	Enable                    bool          `yaml:"enable"                     mapstructure:"enable"`
	Endpoints                 string        `yaml:"endpoint"                   mapstructure:"endpoint"`
	NetDialTimeout            time.Duration `yaml:"netDialTimeout"             mapstructure:"netDialTimeout"`
	NetReadTimeout            time.Duration `yaml:"netReadTimeout"             mapstructure:"netReadTimeout"`
	NetWriteTimeout           time.Duration `yaml:"netWriteTimeout"            mapstructure:"netWriteTimeout"`
	User                      string        `yaml:"user"                       mapstructure:"user"`
	Password                  string        `yaml:"password"                   mapstructure:"password"`
	Mechanism                 string        `yaml:"mechanism"                  mapstructure:"mechanism"`
	Topics                    []string      `yaml:"topics"                     mapstructure:"topics"`
	MaxMessageAge             time.Duration `yaml:"maxMessageAge"              mapstructure:"maxMessageAge"`
	BufferSize                int           `yaml:"bufferSize"                 mapstructure:"bufferSize"`
	BatchSize                 int           `yaml:"batchSize"                  mapstructure:"batchSize"`
	BatchMaxBytes             int           `yaml:"batchMaxBytes"              mapstructure:"batchMaxBytes"`
	BatchLinger               time.Duration `yaml:"batchLinger"                mapstructure:"batchLinger"`
	ChannelBufferSize         int           `yaml:"channelBufferSize"          mapstructure:"channelBufferSize"`
	MaxProcessingTime         time.Duration `yaml:"maxProcessingTime"          mapstructure:"maxProcessingTime"`
	GrpcServerPingTime        time.Duration `yaml:"grpcServerPingTime"         mapstructure:"grpcServerPingTime"`
	GrpcPingTimeout           time.Duration `yaml:"grpcPingTimeout"            mapstructure:"grpcPingTimeout"`
	GrpcKeepAliveMinTime      time.Duration `yaml:"grpcKeepAliveMinTime"       mapstructure:"grpcKeepAliveMinTime"`
	GrpcMaxReceiveMessageSize int           `yaml:"grpcMaxReceiveMessageSize"  mapstructure:"grpcMaxReceiveMessageSize"`
	GrpcMaxSendMessageSize    int           `yaml:"grpcMaxSendMessageSize"     mapstructure:"grpcMaxSendMessageSize"`
}

// SinkConfig Configuration related to data storage.
// Endpoint is one MySQL address. A semicolon-separated list keeps the first
// address that parses. The sink does not connect to the rest.
// BinlogMode controls session binlog settings for t_dbha_status writes.
// Empty or "server" leaves the session unchanged. "statement" sets
// binlog_format=STATEMENT. "off" sets sql_log_bin=OFF.
// OmitDataDbTypes lists db types whose t_dbha_status data column is stored as NULL.
// Nil means mysql. An empty slice stores data for every type. Only mysql is allowed.
type SinkConfig struct {
	Name              string        `yaml:"name"              mapstructure:"name"`
	Enable            bool          `yaml:"enable"            mapstructure:"enable"`
	Endpoint          string        `yaml:"endpoint"          mapstructure:"endpoint"`
	User              string        `yaml:"user"              mapstructure:"user"`
	Password          string        `yaml:"password"          mapstructure:"password"`
	SaveTimeout       time.Duration `yaml:"saveTimeout"       mapstructure:"saveTimeout"`
	BatchChunkSize    int           `yaml:"batchChunkSize"    mapstructure:"batchChunkSize"`
	ChunkMaxBytes     int           `yaml:"chunkMaxBytes"     mapstructure:"chunkMaxBytes"`
	WriteRetryTimeout time.Duration `yaml:"writeRetryTimeout" mapstructure:"writeRetryTimeout"`
	InterpolateParams *bool         `yaml:"interpolateParams" mapstructure:"interpolateParams"`
	MaxOpenConns      int           `yaml:"maxOpenConns"      mapstructure:"maxOpenConns"`
	MaxIdleConns      int           `yaml:"maxIdleConns"      mapstructure:"maxIdleConns"`
	ConnMaxLifetime   time.Duration `yaml:"connMaxLifetime"   mapstructure:"connMaxLifetime"`
	BinlogMode        string        `yaml:"binlogMode"        mapstructure:"binlogMode"`
	OmitDataDbTypes   *[]string     `yaml:"omitDataDbTypes"   mapstructure:"omitDataDbTypes"`
}

// ServiceConfig service's configuration
type ServiceConfig struct {
	Sources []SourceConfig `yaml:"source" mapstructure:"source"`
	Sinks   []SinkConfig   `yaml:"sink"   mapstructure:"sink"`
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
	Service   ServiceConfig   `yaml:"service"   mapstructure:"service"`
	Log       LogConfig       `yaml:"log"       mapstructure:"log"`
}

// Load loads receiver configuration from file
func Load(configFilePath string) error {
	viper.SetConfigName("receiver")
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

	if Cfg.PidFile == "" {
		Cfg.PidFile = defaultPidFile
	}

	return nil
}
