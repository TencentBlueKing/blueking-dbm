// TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
// Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at https://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

package config

import (
	"strings"

	"github.com/pkg/errors"
)

// SinkerConfig 一个入库项的配置。
// 默认值全部内置在代码里(builtin_sinkers.go)，启动时用 --enable-defaults 生成 data.defaults.yaml。
// yaml tag 上的 omitempty 只影响生成 data.defaults.yaml 时的输出(零值字段不输出，便于人工复制修改)，
// 不影响解析。
type SinkerConfig struct {
	Topic    string `yaml:"topic,omitempty"`
	BkDataId int    `yaml:"bk_data_id,omitempty"`
	// BkCollectorName collector_config_name_en
	BkCollectorName string `yaml:"bk_collector_name,omitempty"`

	// ModelTable 对应的 model 已注册时，按 model 的 StrictSchema() 决定用 struct 还是 map 反序列化 kafka msg；
	// 未注册时用 map[string]interface{} 反序列化后直接入库，model_table 作为 table_name，表需要提前创建好
	ModelTable string `yaml:"model_table" validate:"required"`
	// SkipMigrateSchema do not run model_table migration change, only works for registered model
	SkipMigrateSchema bool `yaml:"skip_migrate_schema"`
	// OmitFields is used to omit fields when save to db
	//  only works for unregistered model_table
	OmitFields *[]string `yaml:"omit_fields,omitempty"`
	// ClientIdSuffix is used to generate client_id: topic + client_id_suffix
	ClientIdSuffix string `yaml:"client_id_suffix,omitempty"`
	// GroupIdSuffix is used to generate group_id: topic + group_id_suffix
	GroupIdSuffix string `yaml:"group_id_suffix"`
	// FromBeginning consumer starts reading from the beginning of the topic.
	// default is the last committed offset, not from beginning
	FromBeginning bool `yaml:"from_beginning,omitempty"`
	// FetchMinBytes consumer fetch messages at least this size, default 1024 bytes
	FetchMinBytes int32 `yaml:"fetch_min_bytes,omitempty"`
	// SinkBatchSize 一次 fetch 可能有多条记录，sink_batch_size 控制多少次 fetch 合并成一次 sink. default 10
	SinkBatchSize int `yaml:"sink_batch_size,omitempty"`
	// WriteMode default is upsert, allowed: insert_ignore, insert, upsert
	WriteMode  string `yaml:"write_mode"`
	Datasource string `yaml:"datasource"`
	// IngestThreads 每个 partition 启动的并发写入 goroutine 数量。
	// 当为 0 或 1 时保持同步处理逻辑；当 > 1 时启用固定数量的 goroutine 并发处理消息
	IngestThreads int `yaml:"ingest_threads,omitempty"`
	// Enable 是否启用。默认是启用 true
	Enable *bool `yaml:"enable"`
	// ExpireDays 数据保留天数，只对实现了 base.DataExpirer 的 model_table 生效(目前是按天分区的表)。
	// 不配置默认 30 天(config 加载时填充)；配置为 0 表示关闭过期清理
	ExpireDays *int `yaml:"expire_days,omitempty"`
}

// DefaultExpireDays 默认数据保留天数
const DefaultExpireDays = 30

// Key 入库项的唯一标识，用于 data.xxx.yaml 覆盖 data.defaults.yaml 里的同名项。
// 不用 topic/bk_collector_name 是因为它们在不同环境可能不一样(比如采集项改名)，
// 而 model_table 由代码定义，是稳定的。
func (s *SinkerConfig) Key() string {
	return s.ModelTable + "|" + s.GroupIdSuffix
}

// IsEnabled 是否启用，默认启用
func (s *SinkerConfig) IsEnabled() bool {
	return s.Enable == nil || *s.Enable
}

type KafkaMeta struct {
	ClusterConfig struct {
		// Brokers ip1:port,ip2:port,ip3:port
		Brokers string `json:"brokers" yaml:"brokers"`
		Port    int    `json:"port" yaml:"port"`
	} `json:"cluster_config" yaml:"cluster_config"`
	AuthInfo struct {
		Username string `json:"username" yaml:"username"`
		Password string `json:"password" yaml:"password"`
		// SaslMechanisms like SCRAM-SHA-512
		SaslMechanisms string `json:"sasl_mechanisms" yaml:"sasl_mechanisms"`
		// SecurityProtocol like SASL_PLAINTEXT
		SecurityProtocol string `json:"security_protocol" yaml:"security_protocol"`
	} `json:"auth_info" yaml:"auth_info"`
}

// Validate 校验 kafka 连接信息是否完整。
// 只配置了 topic 的入库项直接使用配置文件里的 kafka_info，不会请求接口获取，连接信息缺失时在启动阶段报错，
// 避免创建消费者时空指针。认证信息可以为空(不启用 SASL 的集群)，这里不做强制要求。
func (k *KafkaMeta) Validate() error {
	if k == nil {
		return errors.New("kafka_info is not configured: it is required by sinkers configured with topic only")
	}
	if strings.TrimSpace(k.ClusterConfig.Brokers) == "" {
		return errors.New("kafka_info.cluster_config.brokers is empty")
	}
	if k.ClusterConfig.Port <= 0 || k.ClusterConfig.Port > 65535 {
		return errors.Errorf("kafka_info.cluster_config.port %d is invalid", k.ClusterConfig.Port)
	}
	return nil
}

type BkmApiInfo struct {
	BkAppCode   string `yaml:"bk_app_code" json:"bk_app_code"`
	BkAppSecret string `yaml:"bk_app_secret" json:"bk_app_secret"`
	BkBizId     int    `yaml:"bk_biz_id" json:"bk_biz_id"`
	// BkUsername ->bkAdminUsername
	// 无租户环境:  BK_TENANT_ID 为空, 即真实用户名（默认 admin）
	//    直接使用，不请求用户管理接口
	// 开启租户环境: BK_TENANT_ID 非空,仅为登录名 login_name（如 bk_admin_xxxxx），不是真实 user_id
	//    调用 bk第三方系统 api, 需要将 login_name 翻译为真实 user_id 后使用
	BkUsername string `yaml:"bk_username" json:"bk_username"`
	// BkUserManageApiUrl 用户管理网关地址，仅租户模式下用于把管理员登录名解析为真实用户名
	BkUserManageApiUrl string `yaml:"bk_user_manage_api_url" json:"bk_user_manage_api_url"`
	// BkTicket    string `yaml:"bk_ticket" json:"bk_ticket"`
	// BkToken     string `yaml:"bk_token" json:"bk_token"`
	// BkmonitorApiUrl https://bk-monitor.xxx.com/prod/
	BkmonitorApiUrl string `yaml:"bkmonitor_api_url" json:"bkmonitor_api_url"`
	BklogApiUrl     string `yaml:"bklog_api_url" json:"bklog_api_url"`
}

type BkDataKafkaMeta struct {
	ClusterConfig struct {
		DomainName string `json:"domain_name" yaml:"domain_name"`
		Port       int    `json:"port" yaml:"port"`
	} `json:"cluster_config" yaml:"cluster_config"`
	StorageConfig struct {
		Topic     string `json:"topic" yaml:"topic"`
		Partition int    `json:"partition" yaml:"partition"`
	} `json:"storage_config" yaml:"storage_config"`
	AuthInfo struct {
		Username string `json:"username" yaml:"username"`
		Password string `json:"password" yaml:"password"`
		// SaslMechanisms like SCRAM-SHA-512
		SaslMechanisms string `json:"sasl_mechanisms" yaml:"sasl_mechanisms"`
		// SecurityProtocol like SASL_PLAINTEXT
		SecurityProtocol string `json:"security_protocol" yaml:"security_protocol"`
	} `json:"auth_info" yaml:"auth_info"`
}
