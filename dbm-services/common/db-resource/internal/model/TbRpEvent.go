/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package model

import (
	"encoding/json"
	"strings"
	"time"

	"dbm-services/common/go-pubpkg/logger"

	"gorm.io/gorm"
)

// 资源池进出统计原始事件常量
const (
	// 入池原始事件
	EventHcmReplenish    = "hcm_replenish"
	EventImportResource  = "import_resource"
	EventReturnOffline   = "return_offline"
	EventReturnTerminate = "return_terminate"
	EventReturnFault     = "return_fault"
	EventReturnRecycle   = "return_recycle"

	// 出池原始事件
	EventApplyResource = "apply_resource"
	EventToFault       = "to_fault"
	EventToRecycle     = "to_recycle"
	EventUndoImport    = "undo_import"
	EventHcmRemove     = "hcm_remove"
	EventRecycled      = "recycled"
	EventRemoveHost    = "remove_host"
)

// StatEventTypes 结果表进出统计包含的 13 个原始事件（入池 6 + 出池 7）
var StatEventTypes = []string{
	EventHcmReplenish,
	EventImportResource,
	EventReturnOffline,
	EventReturnTerminate,
	EventReturnFault,
	EventReturnRecycle,
	EventApplyResource,
	EventToFault,
	EventToRecycle,
	EventUndoImport,
	EventHcmRemove,
	EventRecycled,
	EventRemoveHost,
}

// TbRpEventHostSnapshot 事件发生时的主机轻量快照，用于未来扩展新统计维度与问题追溯
type TbRpEventHostSnapshot struct {
	BkCloudID           int             `json:"bk_cloud_id"`
	BkBizId             int             `json:"bk_biz_id"`
	DedicatedBiz        int             `json:"dedicated_biz"`
	CityID              string          `json:"city_id"`
	SubZoneID           string          `json:"sub_zone_id"`
	IDCName             string          `json:"idc_name"`
	IDCID               int             `json:"idc_id"`
	BkCloudInstID       string          `json:"bk_cloud_inst_id"`
	RackID              string          `json:"rack_id"`
	SvrTypeName         string          `json:"svr_type_name"`
	CPUNum              int             `json:"cpu_num"`
	DramCap             int             `json:"dram_cap"`
	TotalStorageCap     int             `json:"total_storage_cap"`
	TotalDataStorageCap int             `json:"total_data_storage_cap"`
	OsVersion           string          `json:"os_version"`
	OsBit               string          `json:"os_bit"`
	Labels              json.RawMessage `json:"labels,omitempty"`
	StorageDevice       json.RawMessage `json:"storage_device,omitempty"`
}

// TbRpEvent 资源池单机事件流水表，记录每台主机每次成功进/出/变更时的属性快照
type TbRpEvent struct {
	ID            int64           `gorm:"primaryKey;autoIncrement;not null" json:"id"`
	BkHostID      int             `gorm:"index:idx_bk_host_id;column:bk_host_id;type:int(11);not null;comment:'bk主机ID'" json:"bk_host_id"`
	IP            string          `gorm:"column:ip;type:varchar(64);not null;comment:'主机IP'" json:"ip"`
	Event         string          `gorm:"index:idx_create_time_event,priority:2;column:event;type:varchar(64);not null;comment:'原始事件'" json:"event"`
	RsType        *string         `gorm:"column:rs_type;type:varchar(64);default:'PUBLIC';comment:'当时所属DB类型'" json:"rs_type"`
	City          *string         `gorm:"column:city;type:varchar(128);default:'';comment:'当时实际城市'" json:"city"`
	SubZone       *string         `gorm:"column:sub_zone;type:varchar(64);default:'';comment:'当时园区/可用区'" json:"sub_zone"`
	BkCloudRegion *string         `gorm:"column:bk_cloud_region;type:varchar(64);default:'';comment:'当时云地域'" json:"bk_cloud_region"`
	BkCloudZone   *string         `gorm:"column:bk_cloud_zone;type:varchar(64);default:'';comment:'当时云可用区'" json:"bk_cloud_zone"`
	DeviceClass   *string         `gorm:"column:device_class;type:varchar(64);default:'';comment:'当时机型'" json:"device_class"`
	OsType        *string         `gorm:"column:os_type;type:varchar(32);default:'';comment:'当时操作系统类型'" json:"os_type"`
	OsName        *string         `gorm:"column:os_name;type:varchar(64);default:'';comment:'当时操作系统名称'" json:"os_name"`
	HostSnapshot  json.RawMessage `gorm:"column:host_snapshot;type:json;comment:'事件发生时的主机轻量快照'" json:"host_snapshot"`
	BillID        string          `gorm:"index:idx_bill_id;column:bill_id;type:varchar(128);not null;default:'';comment:'单据ID'" json:"bill_id"`
	CreateTime    time.Time       `gorm:"index:idx_create_time_event,priority:1;column:create_time;type:datetime;not null;comment:'创建时间'" json:"create_time"`
}

// TableName 返回事件流水表名
func (TbRpEvent) TableName() string {
	return TbRpEventTableName()
}

// TbRpEventTableName 返回事件流水表名
func TbRpEventTableName() string {
	return "tb_rp_event"
}

// normalizeEventRsType 规范化事件落库的所属 DB 类型：空值归 PUBLIC，历史别名统一映射
func normalizeEventRsType(rsType string) string {
	trimmed := strings.TrimSpace(rsType)
	if trimmed == "" {
		return RESOURCE_TYPE_PUBLIC
	}
	return NormalizeResourceType(trimmed)
}

func strPtr(v string) *string {
	return &v
}

// buildHostSnapshot 将主机明细序列化为轻量快照 JSON
func buildHostSnapshot(d TbRpDetail) json.RawMessage {
	snap := TbRpEventHostSnapshot{
		BkCloudID:           d.BkCloudID,
		BkBizId:             d.BkBizId,
		DedicatedBiz:        d.DedicatedBiz,
		CityID:              d.CityID,
		SubZoneID:           d.SubZoneID,
		IDCName:             d.IDCName,
		IDCID:               d.IDCID,
		BkCloudInstID:       d.BkCloudInstID,
		RackID:              d.RackID,
		SvrTypeName:         d.SvrTypeName,
		CPUNum:              d.CPUNum,
		DramCap:             d.DramCap,
		TotalStorageCap:     d.TotalStorageCap,
		TotalDataStorageCap: d.TotalDataStorageCap,
		OsVersion:           d.OsVersion,
		OsBit:               d.OsBit,
		Labels:              d.Labels,
		StorageDevice:       d.StorageDevice,
	}
	raw, err := json.Marshal(snap)
	if err != nil {
		logger.Warn("marshal tb_rp_event host_snapshot failed for host %d: %s", d.BkHostID, err.Error())
		return []byte("{}")
	}
	return raw
}

// BuildTbRpEvents 根据主机明细快照构造待落库的事件列表。
// event 为空（或全空白）时返回 nil，兼容未传 event 的旧调用。
func BuildTbRpEvents(details []TbRpDetail, event, billID string, now time.Time) []TbRpEvent {
	ev := strings.TrimSpace(event)
	if ev == "" || len(details) == 0 {
		return nil
	}
	if now.IsZero() {
		now = time.Now()
	}
	events := make([]TbRpEvent, 0, len(details))
	for _, d := range details {
		events = append(events, TbRpEvent{
			BkHostID:      d.BkHostID,
			IP:            d.IP,
			Event:         ev,
			RsType:        strPtr(normalizeEventRsType(d.RsType)),
			City:          strPtr(d.City),
			SubZone:       strPtr(d.SubZone),
			BkCloudRegion: strPtr(d.BkCloudRegion),
			BkCloudZone:   strPtr(d.BkCloudZone),
			DeviceClass:   strPtr(d.DeviceClass),
			OsType:        strPtr(d.OsType),
			OsName:        strPtr(d.OsName),
			HostSnapshot:  buildHostSnapshot(d),
			BillID:        billID,
			CreateTime:    now,
		})
	}
	return events
}

// BatchCreateTbRpEvents 批量写入事件流水记录
func BatchCreateTbRpEvents(db *gorm.DB, events []TbRpEvent) error {
	if len(events) == 0 {
		return nil
	}
	return db.Table(TbRpEventTableName()).CreateInBatches(events, 200).Error
}

// RecordTbRpEvents 同步批量记录主机事件流水。
// event 为空或明细为空时直接跳过；写库失败仅记录错误日志，不阻断主业务。
func RecordTbRpEvents(details []TbRpDetail, event, billID string) {
	events := BuildTbRpEvents(details, event, billID, time.Now())
	if len(events) == 0 {
		return
	}
	if DB == nil || DB.Self == nil {
		logger.Error("record tb_rp_event skipped: database not initialized, event=%s, bill_id=%s, count=%d",
			event, billID, len(events))
		return
	}
	if err := BatchCreateTbRpEvents(DB.Self, events); err != nil {
		logger.Error("record tb_rp_event failed, event=%s, bill_id=%s, count=%d, err=%s",
			event, billID, len(events), err.Error())
	}
}

// FlattenApplyData 将申请结果分组展平为单机明细切片
func FlattenApplyData(data []BatchGetTbDetailResult) []TbRpDetail {
	var details []TbRpDetail
	for _, group := range data {
		details = append(details, group.Data...)
	}
	return details
}

// RecordTbRpEventsFromApplyData 从资源申请出池结果同步记录事件流水
func RecordTbRpEventsFromApplyData(data []BatchGetTbDetailResult, event, billID string) {
	if strings.TrimSpace(event) == "" || len(data) == 0 {
		return
	}
	RecordTbRpEvents(FlattenApplyData(data), event, billID)
}

// QueryTbRpDetailsByHostIds 按 bk_host_id 列表查询主机明细快照，供 delete/update 记事件使用
func QueryTbRpDetailsByHostIds(bkHostIds []int) ([]TbRpDetail, error) {
	if len(bkHostIds) == 0 {
		return nil, nil
	}
	var details []TbRpDetail
	err := DB.Self.Table(TbRpDetailName()).Where("bk_host_id in (?)", bkHostIds).Find(&details).Error
	return details, err
}
