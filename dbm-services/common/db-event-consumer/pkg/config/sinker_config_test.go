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
	"testing"
)

// TestKafkaMetaValidate 只配置了 topic 的入库项依赖 kafka_info，连接信息缺失时必须报错
func TestKafkaMetaValidate(t *testing.T) {
	newMeta := func(brokers string, port int) *KafkaMeta {
		meta := &KafkaMeta{}
		meta.ClusterConfig.Brokers = brokers
		meta.ClusterConfig.Port = port
		return meta
	}
	for _, c := range []struct {
		name      string
		meta      *KafkaMeta
		wantError string // 为空表示期望校验通过
	}{
		{"nil config", nil, "kafka_info is not configured"},
		{"valid", newMeta("ip1,ip2", 9092), ""},
		{"valid without auth", newMeta(" ip1 ", 9092), ""},
		{"empty brokers", newMeta("", 9092), "brokers is empty"},
		{"blank brokers", newMeta("   ", 9092), "brokers is empty"},
		{"zero port", newMeta("ip1", 0), "port 0 is invalid"},
		{"negative port", newMeta("ip1", -1), "port -1 is invalid"},
		{"port out of range", newMeta("ip1", 65536), "port 65536 is invalid"},
	} {
		t.Run(c.name, func(t *testing.T) {
			err := c.meta.Validate()
			if c.wantError == "" {
				if err != nil {
					t.Fatalf("unexpected error: %v", err)
				}
				return
			}
			if err == nil || !strings.Contains(err.Error(), c.wantError) {
				t.Fatalf("error = %v, want contains %q", err, c.wantError)
			}
		})
	}
}
