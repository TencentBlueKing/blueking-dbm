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
	"fmt"
	"regexp"
)

// 库名、表名会进入 mysqldump / mysql 的 shell 拼接。只接受标识符字符，避免元字符被 bash 解释。
// 首字符不能是中划线，避免被 mysqldump 当成选项。长度对齐 MySQL 标识符上限 64。
var openAreaIdentRe = regexp.MustCompile(`^[A-Za-z0-9_][-A-Za-z0-9_]{0,63}$`)

func checkOpenAreaIdent(kind, name string) error {
	if openAreaIdentRe.MatchString(name) {
		return nil
	}
	return fmt.Errorf("开区%s不合法:%q，只允许字母、数字、下划线和中划线，且不能以中划线开头，长度1-64", kind, name)
}

// checkOpenAreaTables 空列表表示不带表名。仅当列表只有一项 "*" 时表示整库。
func checkOpenAreaTables(tables []string) error {
	if len(tables) == 1 && tables[0] == "*" {
		return nil
	}
	for _, table := range tables {
		if err := checkOpenAreaIdent("表名", table); err != nil {
			return err
		}
	}
	return nil
}

func checkOpenAreaDumpNames(params []OneOpenAreaSchema) error {
	for _, item := range params {
		if err := checkOpenAreaIdent("库名", item.Schema); err != nil {
			return err
		}
		if err := checkOpenAreaTables(item.Tables); err != nil {
			return err
		}
	}
	return nil
}

func checkOpenAreaImportNames(params []OneOpenAreaImportSchema) error {
	for _, item := range params {
		if err := checkOpenAreaIdent("库名", item.Schema); err != nil {
			return err
		}
		if err := checkOpenAreaIdent("目标库名", item.NewDB); err != nil {
			return err
		}
	}
	return nil
}
