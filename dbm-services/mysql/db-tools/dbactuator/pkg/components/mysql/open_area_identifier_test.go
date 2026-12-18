/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package mysql

import (
	"strings"
	"testing"
)

func TestCheckOpenAreaDumpNames(t *testing.T) {
	t.Parallel()

	valid := []OneOpenAreaSchema{
		{Schema: "db1", Tables: []string{"tb1", "tb_2", "tb-3"}},
		{Schema: "db_worldsvr_1002", Tables: nil},
		{Schema: strings.Repeat("a", 64), Tables: []string{"*"}},
		{Schema: "_db", Tables: []string{}},
	}
	if err := checkOpenAreaDumpNames(valid); err != nil {
		t.Fatalf("valid dump names should pass: %v", err)
	}

	cases := []struct {
		name  string
		param []OneOpenAreaSchema
	}{
		{"empty schema", []OneOpenAreaSchema{{Schema: ""}}},
		{"schema meta", []OneOpenAreaSchema{{Schema: "db1;id"}}},
		{"schema subst", []OneOpenAreaSchema{{Schema: "db$(id)"}}},
		{"schema backtick", []OneOpenAreaSchema{{Schema: "db`id"}}},
		{"schema space", []OneOpenAreaSchema{{Schema: "db 1"}}},
		{"schema slash", []OneOpenAreaSchema{{Schema: "../etc"}}},
		{"schema dot", []OneOpenAreaSchema{{Schema: "db.name"}}},
		{"schema leading hyphen", []OneOpenAreaSchema{{Schema: "-db"}}},
		{"schema too long", []OneOpenAreaSchema{{Schema: strings.Repeat("a", 65)}}},
		{"table meta", []OneOpenAreaSchema{{Schema: "db1", Tables: []string{"tb;id"}}}},
		{"star with others", []OneOpenAreaSchema{{Schema: "db1", Tables: []string{"*", "tb1"}}}},
		{"star not sole", []OneOpenAreaSchema{{Schema: "db1", Tables: []string{"tb1", "*"}}}},
		{"empty table", []OneOpenAreaSchema{{Schema: "db1", Tables: []string{""}}}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			if err := checkOpenAreaDumpNames(tc.param); err == nil {
				t.Fatal("expected identifier error")
			}
		})
	}
}

func TestCheckOpenAreaImportNames(t *testing.T) {
	t.Parallel()

	valid := []OneOpenAreaImportSchema{
		{Schema: "db1", NewDB: "db1-1001"},
		{Schema: "db_worldsvr", NewDB: strings.Repeat("b", 64)},
	}
	if err := checkOpenAreaImportNames(valid); err != nil {
		t.Fatalf("valid import names should pass: %v", err)
	}
	if err := checkOpenAreaImportNames(nil); err != nil {
		t.Fatalf("empty import params should pass: %v", err)
	}

	cases := []struct {
		name  string
		param []OneOpenAreaImportSchema
	}{
		{"bad schema", []OneOpenAreaImportSchema{{Schema: "db;id", NewDB: "db1"}}},
		{"bad newdb", []OneOpenAreaImportSchema{{Schema: "db1", NewDB: "db1;id"}}},
		{"newdb subst", []OneOpenAreaImportSchema{{Schema: "db1", NewDB: "db$(id)"}}},
		{"newdb slash", []OneOpenAreaImportSchema{{Schema: "db1", NewDB: "a/b"}}},
		{"newdb leading hyphen", []OneOpenAreaImportSchema{{Schema: "db1", NewDB: "-db"}}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			if err := checkOpenAreaImportNames(tc.param); err == nil {
				t.Fatal("expected identifier error")
			}
		})
	}
}
