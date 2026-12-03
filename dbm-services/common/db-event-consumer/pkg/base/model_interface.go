// TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
// Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at https://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

package base

// CustomCreator 1. 定义接口（用于编译时检查，非必须但推荐）
// 自定义 create model 不会触发 write_mode 检查
type CustomCreator interface {
	Create(objs interface{}, w DSWriter) error
}

type CustomMigrator interface {
	MigrateSchema(w DSWriter) error
}

// DataExpirer 数据过期清理。不是所有 sinker 都需要，model 按需实现。
// expireDays 是保留天数，由 sinker 配置 expire_days 决定，默认 config.DefaultExpireDays
type DataExpirer interface {
	ExpireData(w DSWriter, expireDays int) error
}

type ModelSinker interface {
	TableName() string
	StrictSchema() bool
}

type ModelFieldOmit interface {
	OmitFields() []string
}

type UniqueKey interface {
	UniqueKey() []string
}

type BklogUnmarshalItem interface {
	UnmarshalItem([]byte, MessageWrapper) error
}

// MessageHandler 消息处理器接口
// 用于将原始消息体（[]byte 切片）路由到对应的消费入库逻辑，复用完整的 AnySinker 处理链路
type MessageHandler interface {
	HandleRawMessages(payloads [][]byte) error
}
