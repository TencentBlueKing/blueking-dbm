/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

// Package config app config pkg
package config

import (
	"os"

	"github.com/samber/lo"
	"github.com/spf13/viper"

	"dbm-services/common/go-pubpkg/logger"
)

// GAppConfig global app config
var GAppConfig = AppConfig{}

// AppConfig app config
type AppConfig struct {
	BkRepo                BkRepoConfig `yaml:"bkrepo"`
	Image                 Images
	ListenAddr            string            `yaml:"listenAddr"`
	RulePath              string            `yaml:"rulePath"`
	SpiderRulePath        string            `yaml:"spiderRulePath"`
	Bcs                   BcsConfig         `yaml:"bcs"`
	DbConf                DbConfig          `yaml:"dbconf"`
	MirrorsAddress        []ImgConfig       `yaml:"mirrorsAddress"`
	Debug                 bool              `yaml:"debug"`
	LoadRuleFromdb        bool              `yaml:"loadRuleFromdb"`
	AssumeTmysqlByVersion bool              `yaml:"assumeTmysqlByVersion"`
	MySQLPodResource      MySQLPodResource  `yaml:"mysqlPodResource"`
	TdbctlPodResource     TdbctlPodResource `yaml:"tdbctlPodResource"`
	SimulationNodeLables  []LabelItem       `yaml:"simulationNodeLables"`
	SimulationtaintLables []LabelItem       `yaml:"simulationtaintLables"`
	Redis                 RedisDb           `yaml:"redis"`
}

// BkRepoConfig bkrepo config
type BkRepoConfig struct {
	Project      string `yaml:"project"`
	PublicBucket string `yaml:"publicBucket"`
	User         string `yaml:"user"`
	Pwd          string `yaml:"pwd"`
	EndPointUrl  string `yaml:"endpointUrl"`
}

// LabelItem kubernetes label item
type LabelItem struct {
	Key   string `json:"key" yaml:"key"`
	Value string `json:"value" yaml:"value"`
}

// Images simulate execution of basic image configuration
type Images struct {
	Tendb55Img string
	Tendb57Img string // 5.7版本对应的镜像
	Tendb56Img string // 5.6版本对应的镜像
	Tendb80Img string // 8.0版本对应的镜像
	TdbCtlImg  string // tdbctl 对应版本镜像
	SpiderImg  string // spider 镜像
}

// BcsConfig bcs config
type BcsConfig struct {
	EndpointUrl string `yaml:"endpointUrl"`
	ClusterId   string `yaml:"clusterId"`
	Token       string `yaml:"token"`
	NameSpace   string `yaml:"namespace"`
	Timeout     int    `yaml:"timeout"`
}

// DbConfig db config
type DbConfig struct {
	User         string `yaml:"user"`
	Pwd          string `yaml:"pwd"`
	Name         string `yaml:"name"`
	Host         string `yaml:"host"`
	Port         int    `yaml:"port"`
	MaxOpenConns int    `yaml:"maxOpenConns"`
	MaxIdleConns int    `yaml:"maxIdleConns"`
	MaxLifetime  int    `yaml:"maxLifetime"` // 单位：小时
}

// 数据库连接池默认值
const (
	defaultMaxOpenConns = 200
	defaultMaxIdleConns = 20
	defaultMaxLifetime  = 1 // 小时
)

// SetDefaults 为零值字段填充默认值
func (c *DbConfig) SetDefaults() {
	if c.MaxOpenConns <= 0 {
		c.MaxOpenConns = defaultMaxOpenConns
	}
	if c.MaxIdleConns <= 0 {
		c.MaxIdleConns = defaultMaxIdleConns
	}
	if c.MaxLifetime <= 0 {
		c.MaxLifetime = defaultMaxLifetime
	}
}

// MySQLPodResource  tendbha pod resource limits
type MySQLPodResource struct {
	Limits   PodResource `yaml:"limits"`
	Requests PodResource `yaml:"requests"`
}

// TdbctlPodResource tendbctl pod resource limits
type TdbctlPodResource struct {
	Limits   PodResource `yaml:"limits"`
	Requests PodResource `yaml:"requests"`
}

// PodResource pod resource limits
type PodResource struct {
	Cpu string `yaml:"cpu"`
	Mem string `yaml:"mem"`
}

// ImgConfig img config
type ImgConfig struct {
	Version string `yaml:"version"`
	Image   string `yaml:"image"`
}

// RedisDb redis
type RedisDb struct {
	Addr     string `yaml:"addr"`
	Password string `yaml:"password"`
}

func init() {
	viper.AutomaticEnv()
	GAppConfig.ListenAddr = "0.0.0.0:80"
	if viper.GetString("LISTEN_ADDR") != "" {
		GAppConfig.ListenAddr = viper.GetString("LISTEN_ADDR")
	}
	GAppConfig.Debug = viper.GetBool("DEBUG")
	GAppConfig.BkRepo = BkRepoConfig{
		PublicBucket: viper.GetString("BKREPO_BUCKET"),
		Project:      viper.GetString("BKREPO_PROJECT"),
		User:         viper.GetString("BKREPO_USERNAME"),
		Pwd:          viper.GetString("BKREPO_PASSWORD"),
		EndPointUrl:  viper.GetString("BKREPO_ENDPOINT_URL"),
	}
	GAppConfig.Bcs = BcsConfig{
		NameSpace:   viper.GetString("BCS_NAMESPACE"),
		EndpointUrl: viper.GetString("BCS_BASE_URL"),
		ClusterId:   viper.GetString("BCS_CLUSTER_ID"),
		Token:       viper.GetString("BCS_TOKEN"),
		Timeout:     10,
	}
	GAppConfig.DbConf = DbConfig{
		User: viper.GetString("DB_USER"),
		Pwd:  viper.GetString("DB_PASSWORD"),
		Host: viper.GetString("DB_HOST"),
		Port: viper.GetInt("DB_PORT"),
		Name: viper.GetString("DBSIMULATION_DB"),
	}

	if err := loadConfig(); err != nil {
		logger.Error("load config file failed:%s", err.Error())
	}
	GAppConfig.AssumeTmysqlByVersion = viper.GetBool("assumeTmysqlByVersion")
	if _, ok := os.LookupEnv("ASSUME_TMYSQL_BY_VERSION"); ok {
		GAppConfig.AssumeTmysqlByVersion = viper.GetBool("ASSUME_TMYSQL_BY_VERSION")
	}
	// KMS：必须在 model/service 等包的 init() 建立 MySQL、Redis、BCS 连接之前完成覆盖。
	// config 包不依赖其他业务包，其 init() 总是最先执行。
	// 开启 KMS 后加载失败即停止启动，不回退配置文件中的旧凭证。
	credentials, err := LoadRuntimeCredentials()
	if err != nil {
		logger.Error("load KMS runtime credentials failed: %s", err.Error())
		os.Exit(1)
	}
	if credentials != nil {
		applyRuntimeCredentials(&GAppConfig, credentials)
	}
	if v := viper.GetString("LISTEN_ADDR"); v != "" {
		GAppConfig.ListenAddr = v
	}
	GAppConfig.DbConf.SetDefaults()
	for _, v := range GAppConfig.MirrorsAddress {
		switch v.Version {
		case "5.5":
			GAppConfig.Image.Tendb55Img = v.Image
		case "5.6":
			GAppConfig.Image.Tendb56Img = v.Image
		case "5.7":
			GAppConfig.Image.Tendb57Img = v.Image
		case "8.0":
			GAppConfig.Image.Tendb80Img = v.Image
		case "spider":
			GAppConfig.Image.SpiderImg = v.Image
		case "tdbctl":
			GAppConfig.Image.TdbCtlImg = v.Image
		}
	}
	logger.Info("simulationNodeLabels: %v", lo.SliceToMap(GAppConfig.SimulationNodeLables, func(item LabelItem) (k,
		v string) {
		return item.Key, item.Value
	}))
	logger.Info("simulationTaintLabels: %v", lo.SliceToMap(GAppConfig.SimulationtaintLables, func(item LabelItem) (k,
		v string) {
		return item.Key, item.Value
	}))
}

// IsEmptyMySQLPodResourceConfig determine whether the pod resource limit configuration is empty
func IsEmptyMySQLPodResourceConfig() bool {
	return GAppConfig.MySQLPodResource == MySQLPodResource{}
}

// IsEmptyTdbctlPodResourceConfig determine whether the pod resource limit configuration is empty
func IsEmptyTdbctlPodResourceConfig() bool {
	return GAppConfig.TdbctlPodResource == TdbctlPodResource{}
}

// loadConfig 加载配置文件
func loadConfig() (err error) {
	viper.SetConfigName("config")
	viper.SetConfigType("yaml")
	viper.AddConfigPath("./conf")
	viper.AddConfigPath("$HOME/conf")
	if err = viper.ReadInConfig(); err != nil {
		if _, ok := err.(viper.ConfigFileNotFoundError); ok {
			logger.Error("config file not found,maybe read by env")
			return nil
		}
		return err
	}
	if err = viper.Unmarshal(&GAppConfig); err != nil {
		return err
	}
	return
}
