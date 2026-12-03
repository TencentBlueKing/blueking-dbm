// TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
// Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at https://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

package model

import (
	"fmt"
	"log/slog"

	"dbm-services/mysql/db-tools/dbactuator/pkg/components"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql/partitionsvr"
	dbcst "dbm-services/mysql/db-tools/dbactuator/pkg/core/cst"

	"dbm-services/common/db-event-consumer/pkg/base"
)

// 分区维护固定参数，与 BuildMysqlPartitionClause 建表时的规则一致：RANGE(TO_DAYS(col)) 按天分区
const (
	mysqlPartitionColumnType = "datetime"
	// mysqlPartitionInterval 分区间隔(天)
	mysqlPartitionInterval = 1
	// mysqlPartitionExtra 提前创建的未来分区数(个)
	mysqlPartitionExtra = 30
	// mysqlPartitionType 0: RANGE (TO_DAYS(col))
	mysqlPartitionType = 0
	// mysqlPartitionPhase online 才会执行 drop partition
	mysqlPartitionPhase = "online"
)

// MysqlPartitionExpire 复用 dbactuator partition-execute-v2 维护按天分区表：
// 补建未来分区(保持提前 mysqlPartitionExtra 天)，删除 expireDays 之前的分区。
//
// 只对 mysql/mysql_raw 类型的 writer 生效，其它类型(doris 自带 dynamic partition)直接跳过。
// 分区 DDL 用 writer 账号另建的独立连接执行，要求该账号有 ALTER 权限。
func MysqlPartitionExpire(w base.DSWriter, table, partitionColumn string, expireDays int) error {

	if w.Type() == "mysql" || w.Type() == "mysql_raw" {
		// run partition expire
	} else {
		slog.Debug("writer type does not need mysql partition expire",
			slog.String("table", table), slog.String("writer_type", w.Type()))
		return nil
	}
	provider, ok := w.(base.MysqlInstanceInfoProvider)
	if !ok {
		return fmt.Errorf("writer %s can not provide mysql instance info for table %s", w.Type(), table)
	}
	info := provider.MysqlInstanceInfo()
	if info == nil {
		return fmt.Errorf("writer %s has no mysql dsn for table %s", w.Type(), table)
	}

	comp := partitionsvr.PartitionExecComp{
		GeneralParam: &components.GeneralParam{
			RuntimeAccountParam: components.RuntimeAccountParam{
				PartitionAccoutParam: components.PartitionAccoutParam{
					PartitionYwUser: info.User,
					PartitionYwPwd:  info.Password,
				},
			},
		},
		Params: &partitionsvr.PartitionExecParam{
			Cluster: partitionsvr.Cluster{
				IP:          info.Host,
				Port:        info.Port,
				ClusterType: dbcst.TendbHA,
			},
			Configs: []*partitionsvr.PartitionConfig{
				{
					// ConfigID 为 0 表示临时执行，partitionsvr 不会上报执行结果
					DbLike:                info.Database,
					TbLike:                table,
					PartitionColumn:       partitionColumn,
					PartitionColumnType:   mysqlPartitionColumnType,
					ExpireTime:            expireDays,
					PartitionTimeInterval: mysqlPartitionInterval,
					PartitionType:         mysqlPartitionType,
					Phase:                 mysqlPartitionPhase,
					ExtraPartition:        mysqlPartitionExtra,
				},
			},
		},
	}
	if err := comp.Init(); err != nil {
		return fmt.Errorf("connect %s:%d for partition expire %s.%s failed: %w",
			info.Host, info.Port, info.Database, table, err)
	}
	// ExecutePartition 内部会关闭 Init 建立的连接
	return comp.ExecutePartition()
}
