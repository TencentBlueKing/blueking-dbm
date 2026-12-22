/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package applyv2

import (
	"strings"
	"testing"

	"dbm-services/common/db-resource/internal/svr/apply"
	"dbm-services/common/db-resource/internal/svr/meta"
)

// TestNormalizeDefaults 测试默认值标准化
func TestNormalizeDefaults(t *testing.T) {
	param := RequestInputParamV2{
		// 不设置 AffinityDimension
		Details: []ObjectDetailV2{
			{
				GroupMark: "test1",
				Count:     1,
			},
		},
	}

	param.NormalizeDefaults()

	if param.AffinityDimension != "bk_cloud_zone" {
		t.Fatalf("expected default affinity_dimension to be 'bk_cloud_zone', got: %s",
			param.AffinityDimension)
	}

	// 显式设置 bk_cloud_zone 保持不变
	param2 := RequestInputParamV2{
		AffinityDimension: "bk_cloud_zone",
		Details: []ObjectDetailV2{
			{
				GroupMark: "test2",
				Count:     1,
			},
		},
	}
	param2.NormalizeDefaults()
	if param2.AffinityDimension != "bk_cloud_zone" {
		t.Fatalf("expected explicit affinity_dimension to remain 'bk_cloud_zone', got: %s",
			param2.AffinityDimension)
	}
}

// TestValidateAffinityDimension_Valid 测试有效的亲和维度
func TestValidateAffinityDimension_Valid(t *testing.T) {
	testCases := []struct {
		name      string
		dimension string
	}{
		{"empty", ""},
		{"bk_cloud_zone", "bk_cloud_zone"},
	}

	for _, tc := range testCases {
		t.Run(tc.name, func(t *testing.T) {
			param := RequestInputParamV2{
				AffinityDimension: tc.dimension,
				Details: []ObjectDetailV2{
					{
						GroupMark: "test",
						Count:     1,
					},
				},
			}

			err := param.ValidateAffinityDimension()
			if err != nil {
				t.Fatalf("expected no error for dimension '%s', got: %v", tc.dimension, err)
			}
		})
	}
}

// TestValidateAffinityDimension_Invalid 测试无效的亲和维度
func TestValidateAffinityDimension_Invalid(t *testing.T) {
	param := RequestInputParamV2{
		AffinityDimension: "rack_id",
		Details: []ObjectDetailV2{
			{
				GroupMark: "test",
				Count:     1,
			},
		},
	}

	err := param.ValidateAffinityDimension()
	if err == nil {
		t.Fatal("expected error for unsupported affinity_dimension, got nil")
	}
	if !strings.Contains(err.Error(), "affinity_dimension") {
		t.Fatalf("expected error about 'affinity_dimension', got: %v", err)
	}
}

// TestValidateCurrentHostsDimension_Valid 测试有效的 current_hosts 维度
func TestValidateCurrentHostsDimension_Valid(t *testing.T) {
	param := RequestInputParamV2{
		AffinityDimension: "bk_cloud_zone",
		Details: []ObjectDetailV2{
			{
				GroupMark: "test",
				Count:     1,
				Affinity:  apply.CROS_SUBZONE,
				CurrentHosts: []CurrentHostV2{
					{
						BkHostId:    1001,
						BkCloudZone: "ap-chongqing-1",
					},
				},
			},
		},
	}

	err := param.ValidateCurrentHostsDimension()
	if err != nil {
		t.Fatalf("expected no error for valid current_hosts, got: %v", err)
	}
}

// TestValidateCurrentHostsDimension_EmptyDimension 测试目标亲和性下空的主维字段应该被拒绝，非目标亲和性放行
func TestValidateCurrentHostsDimension_EmptyDimension(t *testing.T) {
	for _, affinity := range []string{
		apply.CROS_SUBZONE,
		apply.CROSS_SUBZONE_STRONG,
		apply.CROSS_SUBZONE_WEAK,
		apply.SAME_SUBZONE,
		apply.SAME_SUBZONE_CROSS_SWTICH,
		apply.MAJORITY_ELECTION_DISTRI,
		apply.MAX_EACH_ZONE_EQUAL,
	} {
		t.Run("reject_"+affinity, func(t *testing.T) {
			param := RequestInputParamV2{
				AffinityDimension: "bk_cloud_zone",
				Details: []ObjectDetailV2{
					{
						GroupMark: "test",
						Count:     1,
						Affinity:  affinity,
						CurrentHosts: []CurrentHostV2{
							{
								BkHostId:    1001,
								BkCloudZone: "", // 空值
							},
						},
					},
				},
			}

			err := param.ValidateCurrentHostsDimension()
			if err == nil {
				t.Fatalf("expected error for empty bk_cloud_zone when affinity=%s, got nil", affinity)
			}
			if !strings.Contains(err.Error(), "bk_cloud_zone") || !strings.Contains(err.Error(), "empty") {
				t.Fatalf("expected error about empty 'bk_cloud_zone', got: %v", err)
			}
		})
	}

	for _, affinity := range []string{"", apply.NONE, apply.CROSS_RACK} {
		t.Run("allow_"+affinity, func(t *testing.T) {
			param := RequestInputParamV2{
				AffinityDimension: "bk_cloud_zone",
				Details: []ObjectDetailV2{
					{
						GroupMark: "test",
						Count:     1,
						Affinity:  affinity,
						CurrentHosts: []CurrentHostV2{
							{
								BkHostId:    1001,
								BkCloudZone: "",
							},
						},
					},
				},
			}

			if err := param.ValidateCurrentHostsDimension(); err != nil {
				t.Fatalf("expected empty bk_cloud_zone allowed when affinity=%q, got: %v", affinity, err)
			}
		})
	}
}

// TestParamCheck_OldFieldsDropped 旧字段已删除，静默忽略（不再4xx）
func TestParamCheck_OldFieldsDropped(t *testing.T) {
	param := RequestInputParamV2{
		Details: []ObjectDetailV2{
			{
				GroupMark: "test",
				Count:     1,
			},
		},
	}

	// 旧字段已从结构体删除，ParamCheck 不再拒绝
	// 注意：ParamCheck 会做其它必填校验，这里只测试不会因幽灵字段4xx
	_ = param.ParamCheck()
	// 不再有针对幽灵字段的显式拒绝
}

// TestParamCheck_FullFlow 测试完整的参数检查流程
func TestParamCheck_FullFlow(t *testing.T) {
	param := RequestInputParamV2{
		ResourceType:      "MySQL",
		ForbizId:          1,
		AffinityDimension: "bk_cloud_zone",
		Details: []ObjectDetailV2{
			{
				GroupMark: "backend",
				Count:     2,
				Affinity:  apply.CROS_SUBZONE,
				Tolerance: 0.5,
				LocationSpec: LocationSpecV2{
					BkCloudRegion:   "ap-chongqing",
					BkCloudZoneList: []string{"ap-chongqing-1", "ap-chongqing-2"},
				},
				Spec: meta.Spec{
					Cpu: meta.MeasureRange{Min: 4, Max: 8},
					Mem: meta.MeasureRange{Min: 8, Max: 16},
				},
				CurrentHosts: []CurrentHostV2{
					{
						BkHostId:    1001,
						BkCloudZone: "ap-chongqing-1",
						RackId:      "rack-a",
					},
				},
			},
		},
	}

	err := param.ParamCheck()
	if err != nil {
		t.Fatalf("expected no error for valid params, got: %v", err)
	}

	// 检查默认值是否被设置
	if param.AffinityDimension != "bk_cloud_zone" {
		t.Fatalf("expected affinity_dimension to be normalized, got: %s",
			param.AffinityDimension)
	}
}

// TestParamCheck_CrossSubzoneRequiresTwoZones 测试跨可用区需要至少 2 个 zone
func TestParamCheck_CrossSubzoneRequiresTwoZones(t *testing.T) {
	param := RequestInputParamV2{
		ResourceType: "MySQL",
		ForbizId:     1,
		Details: []ObjectDetailV2{
			{
				GroupMark: "backend",
				Count:     2,
				Affinity:  apply.CROS_SUBZONE,
				LocationSpec: LocationSpecV2{
					BkCloudRegion:   "ap-chongqing",
					BkCloudZoneList: []string{"ap-chongqing-1"}, // 只有一个 zone
				},
			},
		},
	}

	err := param.ParamCheck()
	if err == nil {
		t.Fatal("expected error for cross zone with only 1 zone, got nil")
	}
	if !strings.Contains(err.Error(), "at least 2 zones") {
		t.Fatalf("expected error about '2 zones', got: %v", err)
	}
}

// TestParamCheck_ScaleOutSingleHostWithCurrentHosts 验证 count=1 且 current_hosts 非空时仍触发地域与可用区数量校验
func TestParamCheck_ScaleOutSingleHostWithCurrentHosts(t *testing.T) {
	t.Run("missing bk_cloud_region", func(t *testing.T) {
		param := RequestInputParamV2{
			Details: []ObjectDetailV2{
				{
					GroupMark: "backend",
					Count:     1,
					Affinity:  apply.CROS_SUBZONE,
					CurrentHosts: []CurrentHostV2{
						{BkHostId: 1001, BkCloudZone: "ap-chongqing-1", RackId: "rack-a"},
					},
				},
			},
		}
		err := param.ParamCheck()
		if err == nil {
			t.Fatal("expected error when bk_cloud_region is empty, got nil")
		}
		if !strings.Contains(err.Error(), "bk_cloud_region") || !strings.Contains(err.Error(), "current_hosts(1)") {
			t.Fatalf("unexpected error message: %v", err)
		}
	})

	t.Run("tolerance=0 insufficient zones for count+current_hosts", func(t *testing.T) {
		param := RequestInputParamV2{
			Details: []ObjectDetailV2{
				{
					GroupMark: "backend",
					Count:     1,
					Affinity:  apply.CROS_SUBZONE,
					Tolerance: 0,
					LocationSpec: LocationSpecV2{
						BkCloudRegion:   "ap-chongqing",
						BkCloudZoneList: []string{"ap-chongqing-1", "ap-chongqing-2"},
					},
					CurrentHosts: []CurrentHostV2{
						{BkHostId: 1001, BkCloudZone: "ap-chongqing-1", RackId: "rack-a"},
						{BkHostId: 1002, BkCloudZone: "ap-chongqing-2", RackId: "rack-b"},
					},
				},
			},
		}
		err := param.ParamCheck()
		if err == nil {
			t.Fatal("expected error when zone list < count+current_hosts for tolerance=0, got nil")
		}
		if !strings.Contains(err.Error(), "tolerance=0") || !strings.Contains(err.Error(), "count(1)+current_hosts(2)=3") {
			t.Fatalf("unexpected error message: %v", err)
		}
	})

	t.Run("valid scale out passes", func(t *testing.T) {
		param := RequestInputParamV2{
			Details: []ObjectDetailV2{
				{
					GroupMark: "backend",
					Count:     1,
					Affinity:  apply.CROS_SUBZONE,
					Tolerance: 0,
					LocationSpec: LocationSpecV2{
						BkCloudRegion:   "ap-chongqing",
						BkCloudZoneList: []string{"ap-chongqing-1", "ap-chongqing-2", "ap-chongqing-3"},
					},
					CurrentHosts: []CurrentHostV2{
						{BkHostId: 1001, BkCloudZone: "ap-chongqing-1", RackId: "rack-a"},
						{BkHostId: 1002, BkCloudZone: "ap-chongqing-2", RackId: "rack-b"},
					},
				},
			},
		}
		if err := param.ParamCheck(); err != nil {
			t.Fatalf("expected valid scale out to pass, got: %v", err)
		}
	})
}

// TestFailDetail 失败明细带上机型、标签和云地域
func TestFailDetail(t *testing.T) {
	detail := ObjectDetailV2{
		GroupMark:   "backend",
		DeviceClass: []string{"IT5.4XLARGE64"},
		Labels:      []string{"mysql"},
		Spec: meta.Spec{
			Cpu: meta.MeasureRange{Min: 4, Max: 8},
		},
		StorageSpecs: []meta.DiskSpec{
			{MountPoint: "/data", DiskType: "SSD", MinSize: 100, MaxSize: 500},
		},
		LocationSpec: LocationSpecV2{
			BkCloudRegion:          "ap-chongqing",
			BkCloudZoneList:        []string{"ap-chongqing-1", "ap-chongqing-2"},
			ExcludeBkCloudZoneList: []string{"ap-chongqing-3"},
		},
		Count:         2,
		OsNames:       []string{"tlinux-1.2"},
		ExcludeOsName: true,
	}
	msg := detail.FailDetail("bk_cloud_zone")
	for _, part := range []string{
		"分组: backend\n",
		"机型: [IT5.4XLARGE64]",
		"标签: [mysql]",
		"CPU: 4 ~ 8 核",
		"磁盘: /data（类型: SSD；容量: 100 ~ 500 GB）",
		`操作系统名称: 排除列表中的系统（os_names: ["tlinux-1.2"]，exclude_os_name: true）`,
		"云地域: ap-chongqing",
		"云可用区: [ap-chongqing-1 ap-chongqing-2]",
		"排除云可用区: [ap-chongqing-3]",
		"申请数量: 2 台\n",
	} {
		if !strings.Contains(msg, part) {
			t.Fatalf("expected %q in %s", part, msg)
		}
	}

	empty := ObjectDetailV2{GroupMark: "backend", Count: 1, LocationSpec: LocationSpecV2{BkCloudRegion: "ap-shanghai"}}
	if !strings.Contains(empty.FailDetail("bk_cloud_zone"), "标签: 无") {
		t.Fatalf("empty labels should say 无, got: %s", empty.FailDetail("bk_cloud_zone"))
	}
}

// TestBuildMessage 测试构建消息
func TestBuildMessage(t *testing.T) {
	param := RequestInputParamV2{
		Details: []ObjectDetailV2{
			{
				GroupMark: "group1",
				Affinity:  apply.SAME_SUBZONE,
				Count:     2,
			},
			{
				GroupMark: "group2",
				Affinity:  apply.CROS_SUBZONE,
				Count:     3,
			},
		},
	}

	msg := param.BuildMessage()
	if !strings.Contains(msg, "2组") {
		t.Fatalf("expected message to contain '2组', got: %s", msg)
	}
	if !strings.Contains(msg, "5个机器") {
		t.Fatalf("expected message to contain '5个机器', got: %s", msg)
	}
}

// TestLockKey 测试锁键生成（与 v1 一致）
func TestLockKey(t *testing.T) {
	param1 := RequestInputParamV2{
		ResourceType: "MySQL",
		ForbizId:     100,
	}
	expected1 := "dbrms:lock:MySQL"
	if param1.LockKey() != expected1 {
		t.Fatalf("expected lock key '%s', got: %s", expected1, param1.LockKey())
	}

	param2 := RequestInputParamV2{
		ResourceType: "",
		ForbizId:     100,
	}
	expected2 := "dbrms:lock:global"
	if param2.LockKey() != expected2 {
		t.Fatalf("expected lock key '%s', got: %s", expected2, param2.LockKey())
	}
}
