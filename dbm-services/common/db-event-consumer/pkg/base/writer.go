// TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
// Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at https://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

package base

import (
	"context"
	"database/sql"

	"gorm.io/gorm"
)

type DSWriter interface {
	Type() string
	AutoMigrate(interface{}) error
	WriteBatch(table interface{}, models interface{}) error
	OnDuplicate(objs interface{}) error

	SetWriteMode(mode string)
	GetWriteMode() string
}

type GormMigrator interface {
	GormDB() *gorm.DB
	CloseGormDB() error
}

// MysqlInstanceInfo 建立独立 mysql 连接所需的实例信息。
// 写入用的连接池带有会话变量(如 time_zone)，需要独立会话的 model 能力(如分区维护)用它另建连接
type MysqlInstanceInfo struct {
	Host     string
	Port     int
	User     string
	Password string
	Database string
}

// MysqlInstanceInfoProvider 能提供实例连接信息的 DSWriter
type MysqlInstanceInfoProvider interface {
	MysqlInstanceInfo() *MysqlInstanceInfo
}

type DbExec interface {
	ExecContext(ctx context.Context, query string, args ...any) (sql.Result, error)
	Exec(query string, args ...any) (sql.Result, error)
	//Query(query string, args ...any) (*sql.Rows, error)
	//QueryContext(ctx context.Context, query string, args ...any) (*sql.Rows, error)
}
