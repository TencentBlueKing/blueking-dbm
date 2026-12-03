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
	"regexp"
	"strconv"
	"time"

	json "github.com/goccy/go-json"
	sb "github.com/huandu/go-sqlbuilder"
	"github.com/pkg/errors"
	"github.com/spf13/cast"
	"gorm.io/gorm"

	"dbm-services/common/db-event-consumer/pkg/base"
	"dbm-services/common/db-event-consumer/pkg/sinker"
)

type MysqlProxyConnlog struct {
	// DtEventTimeStamp 1577836800000
	DtEventTimeStamp time.Time `gorm:"column:dteventtimestamp;type:bigint;not null" json:"dteventtimestamp" db:"dteventtimestamp"`
	// DtEventTimeHour	'2020-01-01 01:00:00'
	DtEventTimeHour string `gorm:"column:dteventtimehour;type:varchar(127);not null" json:"dteventtimehour" db:"dteventtimehour"`
	// LogTime string 东八区: 2026-03-10 16:27:07
	LogTime string `gorm:"column:log_time;type:varchar(30);not null" json:"log_time" db:"log_time"`

	BkBizId       int    `gorm:"column:bk_biz_id;type:int;not null" json:"bk_biz_id" db:"bk_biz_id"`
	BkCloudId     int    `gorm:"column:bk_cloud_id;type:int;not null" json:"bk_cloud_id" db:"bk_cloud_id"`
	ClusterDomain string `gorm:"column:cluster_domain;type:varchar(127);not null" json:"cluster_domain" db:"cluster_domain"`
	// ProxyIp proxy serverIp
	ProxyIp   string `gorm:"column:proxy_ip;type:varchar(127);not null" json:"proxy_ip" db:"proxy_ip"`
	ProxyPort int    `gorm:"column:proxy_port;type:int" json:"proxy_port" db:"proxy_port"`
	ClientIp  string `gorm:"column:client_ip;type:varchar(127);not null" json:"client_ip" db:"client_ip"`
	ConnUser  string `gorm:"column:conn_user;type:varchar(127);not null" json:"conn_user" db:"conn_user"`
	ConnTime  string `gorm:"column:conn_time;type:varchar(30);not null" json:"conn_time" db:"conn_time"`
	SessionId int64  `gorm:"column:session_id;type:bigint;not null" json:"session_id" db:"session_id"`
}

func (m *MysqlProxyConnlog) TableName() string {
	return "mysql_proxy_connlog"
}

// UnmarshalItem 实现 BklogUnmarshalItem 接口
// item.Data 格式: 2026-08-10 19:43:31: (critical) conn_log, current user is 'user1'@'1.2.3.4' 13872793
// 解析出 conn_time, conn_user, client_ip, session_id
func (m *MysqlProxyConnlog) UnmarshalItem(data []byte, msg base.MessageWrapper) error {
	// 用 json.Unmarshal 直接解引号，比 strconv.Unquote(string(data)) 少一次 []byte→string 的内存分配
	var queryString string
	if err := json.Unmarshal(data, &queryString); err != nil || queryString == "" {
		return fmt.Errorf("invalid data: %s", data)
	}

	// 解析正则: 2026-08-10 19:43:31: (critical) conn_log, current user is 'user'@'ip' session_id
	re := connlogRegexp
	matches := re.FindStringSubmatch(queryString)
	if matches == nil {
		return fmt.Errorf("connlog format not match(%s): %s ", msg.Ip, queryString)
	}
	// matches[1]=datetime, matches[2]=user, matches[3]=ip, matches[4]=session_id
	connTime, err := time.ParseInLocation("2006-01-02 15:04:05", matches[1], loc)
	if err != nil {
		return errors.WithMessagef(err, "parse conn_time failed: %s", matches[1])
	}
	//m.ClusterDomain = msg.BkModule
	m.BkCloudId = msg.BkCloudId
	m.DtEventTimeStamp = connTime.UTC()
	m.ProxyIp = msg.Ip

	m.ConnTime = matches[1]
	m.ConnUser = matches[2]
	m.ClientIp = matches[3]
	sessionId, _ := strconv.ParseInt(matches[4], 10, 64)
	// 上游用 int32 处理 session_id，超过 int32 最大值时会溢出为负数，这里转回原始的 uint32 值
	if sessionId < 0 {
		m.SessionId = int64(uint32(int32(sessionId)))
	} else {
		m.SessionId = sessionId
	}

	// 公共时间字段
	m.DtEventTimeHour = m.DtEventTimeStamp.Format("2006-01-02 15")
	m.LogTime = m.DtEventTimeStamp.In(loc).Format(time.DateTime) // 东八区 string

	// 维度字段从 msg.Ext 中提取
	if msg.Ext != nil {
		m.BkBizId = cast.ToInt(msg.Ext["app_id"])
		m.BkCloudId = cast.ToInt(msg.Ext["bk_cloud_id"])
		m.ClusterDomain = cast.ToString(msg.Ext["cluster_domain"])
		m.ProxyPort = cast.ToInt(msg.Ext["instance_port"])
		// m.ProxyIp = cast.ToString(msg.Ext["instance_host"])
	}
	return nil
}

// connlogRegexp 解析 proxy connlog 格式的正则
// 格式: 2026-08-10 19:43:31: (critical) conn_log, current user is 'user'@'ip' session_id
var connlogRegexp = regexp.MustCompile(`^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}):\s*\(\w+\)\s*conn_log,\s*current user is '([^']*)'@'([^']*)'\s+(-?\d+)$`)

func (m *MysqlProxyConnlog) MigrateSchema(w base.DSWriter) error {
	loc, _ = time.LoadLocation("Asia/Shanghai")

	slog.Info("run migrate for MysqlProxyConnlog", slog.String("table", m.TableName()))
	dbWriter, ok := w.(base.GormMigrator)
	if !ok {
		return errors.Errorf("writer_type=%s has no gorm db for custom migrate: %s", w.Type(), m.TableName())
	}
	db := dbWriter.GormDB()
	if w.Type() == "mysql" || w.Type() == "mysql_raw" {
		createTableSql := CREATE_TABLE_MYSQL_MYSQL_PROXY_CONNLOG +
			BuildMysqlPartitionClause("dteventtimestamp")
		if err := db.Exec(fmt.Sprintf(createTableSql, m.TableName())).Error; err != nil {
			slog.Error("create table failed", slog.Any("err", err), slog.String("sql", createTableSql))
			return err
		}
		return nil
	} else if w.Type() == "doris" || w.Type() == "doris_http" {
		if err := db.Exec(fmt.Sprintf(CREATE_TABLE_DORIS_MYSQL_PROXY_CONNLOG, m.TableName())).Error; err != nil {
			slog.Error("create table failed", slog.Any("err", err), slog.String("sql", CREATE_TABLE_SQL_DORIS))
			return err
		}
		return nil
	} else {
		return w.AutoMigrate(m)
	}
}

func (m *MysqlProxyConnlog) StrictSchema() bool {
	return true
}

// ExpireData 维护分区：补建未来分区、删除 expireDays 之前的分区
func (m *MysqlProxyConnlog) ExpireData(w base.DSWriter, expireDays int) error {
	return MysqlPartitionExpire(w, m.TableName(), "dteventtimestamp", expireDays)
}

func (m *MysqlProxyConnlog) Create(objs interface{}, w base.DSWriter) error {
	if writer, ok := w.(*sinker.DorisWriter); ok {
		return m.dorisCreate(objs, writer.GormDB())
	} else if writer, ok := w.(*sinker.DorisHttpWriter); ok {
		return m.dorisHttpCreate(objs, writer)
	} else if writer, ok := w.(*sinker.MysqlWriter); ok {
		return m.dorisCreate(objs, writer.GormDB())
	} else {
		//return errors.Errorf("not implement custom writer: %s", w.Type())
		// mysql writer?
		newObj := objs.([]MysqlProxyConnlog)
		return w.WriteBatch(m, newObj)
	}
}

func (m *MysqlProxyConnlog) dorisHttpCreate(i interface{}, w *sinker.DorisHttpWriter) error {
	kafkaObjs, ok := i.([]MysqlProxyConnlog)
	if !ok {
		kafkaObjs = []MysqlProxyConnlog{i.(MysqlProxyConnlog)}
	}
	for idx := range kafkaObjs {
		kafkaObjs[idx].DtEventTimeHour = kafkaObjs[idx].DtEventTimeStamp.Format("2006-01-02 15")
	}
	return w.WriteBatch(m, kafkaObjs)
}

func (m *MysqlProxyConnlog) dorisCreate(i interface{}, db *gorm.DB) error {
	// 从 kafka msg 里面反序列化出来，可能是单个，也可能是批量
	// custom writer 反序列化出来，一半是具体的对象，不是 map (比较难处理)
	kafkaObjs, ok := i.([]MysqlProxyConnlog)
	if !ok {
		kafkaObjs = []MysqlProxyConnlog{i.(MysqlProxyConnlog)}
	}

	builder := sb.NewInsertBuilder()
	builder.InsertInto(m.TableName())
	builder.Cols(
		"dteventtimestamp", "dteventtimehour", "log_time",
		"cluster_domain",
		"proxy_ip",
		"proxy_port",
		"conn_time",
		"client_ip",
		"conn_user",
		"session_id",
		"bk_biz_id",
		"bk_cloud_id",
	)
	for _, kafkaObj := range kafkaObjs {
		kafkaObj.DtEventTimeHour = kafkaObj.DtEventTimeStamp.Format("2006-01-02 15")
		builder.Values(
			kafkaObj.DtEventTimeStamp, kafkaObj.DtEventTimeHour, kafkaObj.LogTime,
			kafkaObj.ClusterDomain,
			kafkaObj.ProxyIp,
			kafkaObj.ProxyPort,
			kafkaObj.ConnTime,
			kafkaObj.ClientIp,
			kafkaObj.ConnUser,
			kafkaObj.SessionId,
			kafkaObj.BkBizId,
			kafkaObj.BkCloudId,
		)
	}

	sqlStr, sqlArgs := builder.Build()
	sqlFull, err := sb.Doris.Interpolate(sqlStr, sqlArgs)
	if err != nil {
		return err
	}
	err = db.Exec(sqlFull).Error
	if err != nil {
		slog.Error("replace message",
			slog.Any("msg", err), slog.String("sql", sqlFull))
		//return err
	}
	return nil
}

var CREATE_TABLE_MYSQL_MYSQL_PROXY_CONNLOG = `
CREATE TABLE IF NOT EXISTS %s (
  id bigint NOT NULL AUTO_INCREMENT,
  cluster_domain varchar(200) NOT NULL,
  dteventtimehour datetime NOT NULL COMMENT 'datetime precision to hour, used as where,group-by',
  dteventtimestamp datetime NOT NULL,
  log_time varchar(30) NULL COMMENT 'cst time',
  proxy_ip varchar(60) NOT NULL,
  proxy_port int DEFAULT NULL,
  conn_time varchar(30) NOT NULL,
  client_ip varchar(127) DEFAULT NULL,
  conn_user varchar(127) DEFAULT NULL,
  session_id bigint DEFAULT NULL,
  bk_biz_id int DEFAULT NULL,
  bk_cloud_id int DEFAULT NULL,
  PRIMARY KEY (proxy_ip,dteventtimestamp,id),
  KEY id(id),
  KEY idx_0 (dteventtimestamp),
  KEY idx_1 (proxy_ip, conn_time),
  KEY idx_2 (cluster_domain, conn_user),
  KEY idx_3 (proxy_ip, session_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 
`

// CREATE_TABLE_DORIS_MYSQL_PROXY_CONNLOG doris table
//
//	4.x "group_commit_mode" = "async_mode"
var CREATE_TABLE_DORIS_MYSQL_PROXY_CONNLOG = `
CREATE TABLE IF NOT EXISTS %s (
  cluster_domain varchar(200) NOT NULL,
  dteventtimehour datetime NOT NULL COMMENT "datetime precision to hour, used as where,group-by,expire",
  dteventtimestamp datetime NOT NULL,
  log_time varchar(30) NULL COMMENT 'cst time',
  proxy_ip varchar(60) NOT NULL,
  proxy_port int NULL,
  conn_time varchar(30) NOT NULL,
  client_ip varchar(60) NULL,
  conn_user varchar(100) NULL,
  session_id bigint NULL,
  bk_biz_id int NULL,
  bk_cloud_id int NULL,
  INDEX idx_session_id (session_id) USING INVERTED,
  INDEX idx_proxy_ip (proxy_ip) USING INVERTED
) ENGINE=OLAP
DUPLICATE KEY(cluster_domain, dteventtimehour)
PARTITION BY RANGE(dteventtimehour)()
DISTRIBUTED BY HASH(cluster_domain) BUCKETS 12
PROPERTIES (
  "replication_allocation" = "tag.location.default: 1",
  "min_load_replica_num" = "-1",
  "bloom_filter_columns" = "conn_user",
  "is_being_synced" = "false",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "DAY",
  "dynamic_partition.time_zone" = "Asia/Shanghai",
  "dynamic_partition.start" = "-30",
  "dynamic_partition.end" = "2",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.replication_allocation" = "tag.location.default: 1",
  "dynamic_partition.buckets" = "12",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "7",
  "dynamic_partition.hot_partition_num" = "0",
  "dynamic_partition.reserved_history_periods" = "NULL",
  "dynamic_partition.storage_policy" = "",
  "storage_medium" = "ssd",
  "storage_format" = "V2",
  "inverted_index_storage_format" = "V2",
  "light_schema_change" = "true",
  "disable_auto_compaction" = "false",
  "enable_single_replica_compaction" = "false",
  "group_commit_interval_ms" = "10000",
  "group_commit_data_bytes" = "134217728"
);
`
