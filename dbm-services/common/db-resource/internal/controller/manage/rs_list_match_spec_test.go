/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package manage

import (
	"reflect"
	"strings"
	"testing"

	"dbm-services/common/db-resource/internal/svr/meta"
)

// TestMatchSpec 验证 device_class 与 CPU/内存范围（含单边与双边区间）按 AND 交集组合生成 SQL。
func TestMatchSpec(t *testing.T) {
	tests := []struct {
		name           string
		param          MachineResourceGetterInputParam
		wantContains   []string
		wantNotContain []string
		wantVars       []interface{}
	}{
		{
			name: "only device_class",
			param: MachineResourceGetterInputParam{
				DeviceClass: []string{"S5.MEDIUM8", "S5.LARGE16"},
			},
			wantContains:   []string{"device_class in (?,?)"},
			wantNotContain: []string{"cpu_num", "dram_cap", " OR ", " or "},
			wantVars:       []interface{}{"S5.MEDIUM8", "S5.LARGE16"},
		},
		{
			name: "device_class with full cpu and mem range",
			param: MachineResourceGetterInputParam{
				DeviceClass: []string{"S5.MEDIUM8"},
				Cpu:         meta.MeasureRange{Min: 4, Max: 16},
				Mem:         meta.MeasureRange{Min: 8192, Max: 32768},
			},
			wantContains:   []string{"device_class in (?)", "cpu_num BETWEEN ? AND ?", "dram_cap BETWEEN ? AND ?"},
			wantNotContain: []string{" OR ", " or "},
			wantVars:       []interface{}{"S5.MEDIUM8", 4, 16, 8192, 32768},
		},
		{
			name: "device_class with upper-bound only cpu and mem",
			param: MachineResourceGetterInputParam{
				DeviceClass: []string{"S5.MEDIUM8"},
				Cpu:         meta.MeasureRange{Min: 0, Max: 8},
				Mem:         meta.MeasureRange{Min: 0, Max: 16384},
			},
			wantContains:   []string{"device_class in (?)", "cpu_num <= ?", "dram_cap <= ?"},
			wantNotContain: []string{" OR ", " or "},
			wantVars:       []interface{}{"S5.MEDIUM8", 8, 16384},
		},
		{
			name: "device_class with lower-bound only cpu and mem",
			param: MachineResourceGetterInputParam{
				DeviceClass: []string{"S5.MEDIUM8"},
				Cpu:         meta.MeasureRange{Min: 4, Max: 0},
				Mem:         meta.MeasureRange{Min: 8192, Max: 0},
			},
			wantContains:   []string{"device_class in (?)", "cpu_num >= ?", "dram_cap >= ?"},
			wantNotContain: []string{" OR ", " or "},
			wantVars:       []interface{}{"S5.MEDIUM8", 4, 8192},
		},
		{
			name: "cpu and mem without device_class",
			param: MachineResourceGetterInputParam{
				Cpu: meta.MeasureRange{Min: 4, Max: 8},
				Mem: meta.MeasureRange{Min: 0, Max: 16384},
			},
			wantContains:   []string{"cpu_num BETWEEN ? AND ?", "dram_cap <= ?"},
			wantNotContain: []string{"device_class", " OR ", " or "},
			wantVars:       []interface{}{4, 8, 16384},
		},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			db := newDryRunDB(t).Table("tb_rp_detail")
			tc.param.matchSpec(db)

			stmt := db.Find(&[]struct{}{}).Statement
			sql := stmt.SQL.String()
			for _, sub := range tc.wantContains {
				if !strings.Contains(sql, sub) {
					t.Fatalf("expected sql to contain %q, got: %s", sub, sql)
				}
			}
			for _, sub := range tc.wantNotContain {
				if strings.Contains(sql, sub) {
					t.Fatalf("expected sql NOT to contain %q, got: %s", sub, sql)
				}
			}
			if !reflect.DeepEqual(stmt.Vars, tc.wantVars) {
				t.Fatalf("expected vars %v, got %v", tc.wantVars, stmt.Vars)
			}
		})
	}
}
