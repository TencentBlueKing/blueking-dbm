// TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
// Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at https://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

package cst

const NoStrictSchemaModel = "FakeModelForNoStrictSchema"

var (
	PtrTrue  = true
	PtrFalse = false
)

// Ptr 返回 v 的指针，用于给配置里的指针类型字段赋默认值
func Ptr[T any](v T) *T {
	return &v
}

const (
	ModeInsert       = "insert"
	ModeUpsert       = "upsert"
	ModeInsertIgnore = "insert_ignore"
	ModeReplace      = "replace"
)
