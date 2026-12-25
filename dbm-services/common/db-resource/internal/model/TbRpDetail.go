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
	"fmt"
	"regexp"
	"time"

	"dbm-services/common/db-resource/internal/svr/bk"
	"dbm-services/common/db-resource/internal/svr/dbmapi"
	"dbm-services/common/db-resource/internal/svr/yunti"
	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"

	"github.com/samber/lo"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

const (
	// Unused TODO
	Unused = "Unused"
	// Preselected 预选中
	Preselected = "Preselected"
	// Prepoccupied 已被接口申请,但不一定实际使用
	Prepoccupied = "Prepoccupied"
	// Used TODO
	Used = "Used"
	// UsedByOther 已被其他业务使用
	UsedByOther = "UsedByOther"
	// FaultHazard 故障隐患
	FaultHazard = "FaultHazard"
	// Dissolved 待裁撤
	Dissolved = "Dissolved"
)

const (
	// PUBLIC_RESOURCE_BIZ  公共资源业务ID
	PUBLIC_RESOURCE_BIZ = 0
)

// 资源类型
const (
	RESOURCE_TYPE_PUBLIC       = "PUBLIC"
	RESOURCE_TYPE_MYSQL        = "mysql"
	RESOURCE_TYPE_TENDBCLUSTER = "tendbcluster"
	RESOURCE_TYPE_REDIS        = "redis"
	RESOURCE_TYPE_MONGODB      = "mongodb"
)

// NormalizeResourceType maps legacy API values to the canonical rs_type stored in DB.
// External callers may still send RESOURCE_TYPE_TENDBCLUSTER; matching and writes use RESOURCE_TYPE_MYSQL.
func NormalizeResourceType(rsType string) string {
	if rsType == RESOURCE_TYPE_TENDBCLUSTER {
		return RESOURCE_TYPE_MYSQL
	}
	return rsType
}

// NormalizeResourceTypes applies NormalizeResourceType to each element and returns a de-duplicated slice
// in first-seen order.
func NormalizeResourceTypes(rsTypes []string) []string {
	if len(rsTypes) == 0 {
		return []string{}
	}
	seen := make(map[string]struct{}, len(rsTypes))
	out := make([]string, 0, len(rsTypes))
	for _, t := range rsTypes {
		n := NormalizeResourceType(t)
		if _, ok := seen[n]; ok {
			continue
		}
		seen[n] = struct{}{}
		out = append(out, n)
	}
	return out
}

// TbRpDetail  机器资源明细表
// nolint
type TbRpDetail struct {
	ID           int               `gorm:"primary_key;auto_increment;not_null" json:"-"`
	BkCloudID    int               `gorm:"uniqueIndex:ip;column:bk_cloud_id;type:int(11);not null;comment:'云区域 ID'" json:"bk_cloud_id"`
	BkBizId      int               `gorm:"column:bk_biz_id;type:int(11);not null;comment:机器当前所属业务" json:"bk_biz_id"`
	DedicatedBiz int               `gorm:"column:dedicated_biz;type:int(11);default:0;comment:专属业务" json:"dedicated_biz"`
	RsType       string            `gorm:"column:rs_type;type:varchar(64);default:'PUBLIC';comment:资源专用组件类型" json:"rs_type"`
	Bizs         map[string]string `gorm:"-" json:"-"`
	BkHostID     int               `gorm:"index:idx_host_id;column:bk_host_id;type:int(11);not null;comment:'bk主机ID'" json:"bk_host_id"`
	IP           string            `gorm:"uniqueIndex:ip;column:ip;type:varchar(20);not null" json:"ip"`
	AssetID      string            `gorm:"column:asset_id;type:varchar(64);not null;comment:'固定资产编号'" json:"asset_id"`
	// BkSvrOwnerAssetID 母机固资号（CMDB: bk_svr_owner_asset_id）
	BkSvrOwnerAssetID string `gorm:"index:idx_status_svr_owner,priority:2;column:bk_svr_owner_asset_id;type:varchar(64);not null;default:'';comment:'母机固资号'" json:"bk_svr_owner_asset_id"`
	// SameSvrOwnerCount 同母机台数（动态计算，不落库）
	SameSvrOwnerCount   int                      `gorm:"-" json:"same_svr_owner_count"`
	DeviceClass         string                   `gorm:"column:device_class;type:varchar(64);not null" json:"device_class"`
	SvrTypeName         string                   `gorm:"column:svr_type_name;type:varchar(64);not null;comment:'服务器型号,判断是否是云机器'" json:"svr_type_name"`
	CPUNum              int                      `gorm:"column:cpu_num;type:int(11);not null;comment:'cpu核数'" json:"cpu_num"`
	DramCap             int                      `gorm:"column:dram_cap;type:int(11);not null;comment:'内存大小'" json:"dram_cap"`
	StorageDevice       json.RawMessage          `gorm:"column:storage_device;type:json;comment:'磁盘设备'" json:"storage_device"`
	TotalStorageCap     int                      `gorm:"column:total_storage_cap;type:int(11);comment:'磁盘总容量'" json:"total_storage_cap"`
	TotalDataStorageCap int                      `gorm:"column:total_data_storage_cap;type:int(11);comment:'数据盘总容量'" json:"total_data_storage_cap"`
	Storages            map[string]bk.DiskDetail `gorm:"-" json:"-"`
	//  操作系统类型 Linux,Windows
	/*Linux(1) Windows(2) AIX(3) Unix(4) Solaris(5) FreeBSD(7)*/
	OsType string `gorm:"column:os_type;type:varchar(32);not null;comment:'操作系统类型'" json:"os_type"`
	OsBit  string `gorm:"column:os_bit;type:varchar(32);not null;comment:'操作系统位数'" json:"os_bit"`
	//  操作系统版本
	OsVersion string `gorm:"column:os_version;type:varchar(64);not null;comment:'操作系统版本'" json:"os_version"`
	//  操作系统名称
	OsName string `gorm:"column:os_name;type:varchar(64);not null;comment:'操作系统名称'" json:"os_name"`
	//  操作系统名称原始
	OsNameOrigin string `gorm:"column:os_name_origin;type:varchar(128);not null;comment:'操作系统名称原始'" json:"os_name_origin"`
	//  磁盘Raid
	Raid string `gorm:"column:raid;type:varchar(20);not null" json:"raid"`
	//  实际城市ID
	CityID string `gorm:"column:city_id;type:varchar(64);not null" json:"city_id"`
	//  实际城市名称
	City string `gorm:"column:city;type:varchar(128);not null" json:"city"`
	//  园区, 例如光明 cc_device_szone
	SubZone string `gorm:"column:sub_zone;type:varchar(32);not null" json:"sub_zone"`
	//  园区ID cc_device_szone_id
	SubZoneID string `gorm:"column:sub_zone_id;type:varchar(64);not null" json:"sub_zone_id"`
	//  IDC 名称 cc idc_name
	IDCName string `gorm:"column:idc_name;type:varchar(128);not null;default:'';comment:'IDC名称'" json:"idc_name"`
	//  IDC ID cc idc_id
	IDCID int `gorm:"column:idc_id;type:int(11);not null;default:0;comment:'IDC ID'" json:"idc_id"`
	// BkCloudRegion 云地域，CMDB 主机属性 bk_cloud_region
	BkCloudRegion string `gorm:"column:bk_cloud_region;type:varchar(64);not null;default:'';comment:'云地域'" json:"bk_cloud_region"`
	// BkCloudZone 云可用区，CMDB 主机属性 bk_cloud_zone
	BkCloudZone string `gorm:"column:bk_cloud_zone;type:varchar(64);not null;default:'';comment:'云可用区'" json:"bk_cloud_zone"`
	// BkCloudInstID 云主机实例 ID，CMDB 主机属性 bk_cloud_inst_id
	BkCloudInstID string `gorm:"column:bk_cloud_inst_id;type:varchar(64);not null;default:'';comment:'云主机实例ID'" json:"bk_cloud_inst_id"`
	//  存放机架ID,判断是否是同机架
	RackID string `gorm:"column:rack_id;type:varchar(64);not null" json:"rack_id"`
	//  网络设备ID, 判断是同交换机
	NetDeviceID string `gorm:"column:net_device_id;type:varchar(128)" json:"net_device_id"`
	//  标签
	Labels json.RawMessage `gorm:"column:labels;type:json" json:"labels"`
	// 是否初始化过
	IsInit int `gorm:"column:is_init;type:int(11);comment:'是否初始化过'" json:"-"`
	// 是否空闲检查过
	IsIdle int `gorm:"column:is_idle;type:int(11);comment:'是否空闲检查过'" json:"-"`
	//  Unused: 未使用 Used: 已经售卖被使用: Preselected:预占用
	Status    string `gorm:"index:idx_status_svr_owner,priority:1;column:status;type:varchar(20);not null" json:"status"`
	BkAgentId string `gorm:"index:idx_bk_agent_id;column:bk_agent_id;type:varchar(64);not null" json:"bk_agent_id"`
	// gse Agent当前运行状态码, -1:未知 0:初始安装 1:启动中 2:运行中 3:有损状态 4:繁忙状态 5:升级中 6:停止中 7:解除安装
	AgentStatusCode int `gorm:"column:gse_agent_status_code;type:int(11);not null" json:"gse_agent_status_code"`
	// agent status 最后一次更新时间
	AgentStatusUpdateTime time.Time `gorm:"column:agent_status_update_time;type:timestamp;default:1970-01-01 08:00:01" json:"agent_status_update_time"`
	// 资源导入者
	Operator string `gorm:"column:operator;type:char(64);not null" json:"operator"`
	// 消费时间
	ConsumeTime time.Time `gorm:"column:consume_time;type:timestamp;default:1970-01-01 08:00:01" json:"consume_time"`
	// 最后修改时间
	UpdateTime time.Time `gorm:"column:update_time;type:timestamp;default:CURRENT_TIMESTAMP()" json:"update_time"`
	// 创建时间
	CreateTime time.Time `gorm:"column:create_time;type:timestamp;default:CURRENT_TIMESTAMP()" json:"create_time"`
	// foreignKey:关联表的结构字段 references:当前表的结构字段
	// SubStorages []TbRpStorageItem `gorm:"foreignKey:BkHostID;references:BkHostID"`
}

const (
	// LinuxOs linux
	LinuxOs = "Linux"
	// WindowsOs windows
	WindowsOs = "Windows"
	// UnixOs unix
	UnixOs = "Unix"
)

// ConvertOsTypeToHuman 转换系统类型到可读字符
//
//	/*Linux(1) Windows(2) AIX(3) Unix(4) Solaris(5) FreeBSD(7)*/
func ConvertOsTypeToHuman(osType string) string {
	switch osType {
	case "1":
		return LinuxOs
	case "2":
		return WindowsOs
	case "4":
		return UnixOs
	default:
		return "Unknown Operating System"
	}
}

// TableName table name
func (TbRpDetail) TableName() string {
	return TbRpDetailName()
}

// TbRpDetailName tbrp detail table name
func TbRpDetailName() string {
	return "tb_rp_detail"
}

// MatchDbmSpec 判断单台主机是否满足指定 DBM 规格（逐机匹配日志使用 Debug 级别避免批量统计刷屏）
func (t TbRpDetail) MatchDbmSpec(spec dbmapi.DbmSpec) bool {
	logger.Debug("spec:%+v", spec)
	logger.Debug("cpu:%d,mem:%d,city:%s,disk:%s", t.CPUNum, t.DramCap, t.City, string(t.StorageDevice))
	if len(spec.DeviceClass) > 0 {
		if !lo.Contains(spec.DeviceClass, t.DeviceClass) {
			logger.Debug("deviceClass not match, dbmSpec:%+v, detail:%s", spec.SpecName, t.IP)
			return false
		}
	} else {
		if !isWithinRange(t.CPUNum, spec.Cpu.Min, spec.Cpu.Max) {
			logger.Debug("cpu not match, dbmSpec:%+v, detail:%s", spec.SpecName, t.IP)
			return false
		}
		if !isWithinRange(t.DramCap, int(spec.Mem.Min*1024), int(spec.Mem.Max*1024)) {
			logger.Debug("mem not match, dbmSpec:%+v, detail:%s", spec.SpecName, t.IP)
			return false
		}
	}
	if len(spec.StorageSpecs) > 0 {
		if err := t.UnmarshalDiskInfo(); err != nil {
			logger.Error("unmarshal disk info failed, err:%s", err.Error())
			return false
		}
		for _, diskSpec := range spec.StorageSpecs {
			mp := diskSpec.MountPoint
			realDiskInfo, ok := t.Storages[mp]
			if !ok {
				// 如果磁盘规格最小值为0，匹配空的磁盘也允许
				if diskSpec.Min == 0 {
					continue
				}
				logger.Debug("disk not found, mp:%s, detail:%s", mp, t.IP)
				return false
			}
			if diskSpec.DiskType != "ALL" && lo.IsNotEmpty(diskSpec.DiskType) {
				if diskSpec.DiskType != realDiskInfo.DiskType {
					return false
				}
			}
			if realDiskInfo.Size < diskSpec.Min || realDiskInfo.Size > diskSpec.Max {
				return false
			}
		}
	}
	return true
}

func isWithinRange(value, min, max int) bool {
	return value >= min && value <= max
}

// DeviceClassIsLocalSSD TODO
func (t TbRpDetail) DeviceClassIsLocalSSD() bool {
	if cmutil.IsEmpty(t.DeviceClass) {
		return false
	}
	r := regexp.MustCompile("^IT")
	return r.MatchString(t.DeviceClass)
}

// UnmarshalDiskInfo TODO
func (t *TbRpDetail) UnmarshalDiskInfo() (err error) {
	t.Storages = make(map[string]bk.DiskDetail)
	err = json.Unmarshal(t.StorageDevice, &t.Storages)
	return
}

// ConcatDiskInfoIgnoreDiskId concat disk info
func (t *TbRpDetail) ConcatDiskInfoIgnoreDiskId() (info string) {
	for mp, dk := range t.Storages {
		info += fmt.Sprintf("%s:%d:%s,", mp, dk.Size, dk.DiskType)
	}
	return
}

// GetSubzoneIdMap 获取subzone,subzone_id 对应的关系
func GetSubzoneIdMap() (map[string]string, error) {
	var m []TbRpDetail
	err := DB.Self.Table(TbRpDetailName()).Select("sub_zone,sub_zone_id").Scan(&m).Error
	if err != nil {
		return nil, err
	}
	// 并合并 tbrpdetailarchive表的信息
	var mArchive []TbRpDetail
	errArchive := DB.Self.Table(TbRpDetailArchiveName()).Select("sub_zone,sub_zone_id").Scan(&mArchive).Error
	if errArchive != nil {
		return nil, errArchive
	}
	m = append(m, mArchive...)
	subzoneIdMap := make(map[string]string)
	for _, v := range m {
		subzoneIdMap[v.SubZoneID] = v.SubZone
	}
	return subzoneIdMap, nil
}

// SetMore TODO
func (t *TbRpDetail) SetMore(ip string, diskMap map[string]*bk.ShellResCollection, diskList []yunti.CvmDataDisk) {
	diskDetailMap := lo.SliceToMap(diskList, func(d yunti.CvmDataDisk) (string, yunti.CvmDataDisk) {
		return d.DiskId, d
	})
	logger.Info("diskDetailMap:%v", diskDetailMap)
	if disk, ok := diskMap[ip]; ok {
		if t.CPUNum <= 0 {
			t.CPUNum = disk.Cpu
		}
		if t.DramCap <= 0 {
			t.DramCap = disk.Mem
		}
		dks := disk.Disk
		if t.DeviceClassIsLocalSSD() {
			dks = bk.SetDiskType(disk.Disk, bk.SSD)
		}
		// 判断是否存在相同的diskId
		diskIdSet := make(map[string]struct{})
		hasSameDiskId := false
		for _, dk := range dks {
			if _, exist := diskIdSet[dk.DiskId]; exist {
				logger.Info("发现重复的diskId: %s,可能存在分盘", dk.DiskId)
				hasSameDiskId = true
			} else {
				diskIdSet[dk.DiskId] = struct{}{}
			}
		}
		if len(diskDetailMap) > 0 {
			rebuildDks := make([]bk.DiskInfo, 0)
			for _, dk := range dks {
				dd := dk
				if detail, exist := diskDetailMap[dk.DiskId]; exist {
					if !hasSameDiskId {
						dd.Size = detail.DiskSize
						dd.DiskType = TransferCloudDiskType(detail.DiskType)
					}
				}
				rebuildDks = append(rebuildDks, dd)
			}
			dks = rebuildDks
		}
		logger.Info("disk detail:%v", dks)
		if r, err := bk.MarshalDisk(dks); err != nil {
			logger.Warn("disk marshal failed %s", err.Error())
		} else {
			t.StorageDevice = []byte(r)
		}
		// reset total storage cap
		totalSize := 0
		for _, dk := range disk.Disk {
			totalSize += dk.Size
		}
		t.TotalDataStorageCap = totalSize
	}
}

// TransferCloudDiskType 云硬盘类型转换
func TransferCloudDiskType(diskType string) string {
	switch diskType {
	case "CLOUD_PREMIUM":
		return "HDD"
	case "LOCAL_NVME":
		return "SSD"
	// nolint
	case "CLOUD_SSD", "CLOUD_HSSD", "CLOUD_TSSD":
		return "CLOUD_SSD"
	case "LOCAL_PRO":
		return "LOCAL_HDD"
	default:
		return diskType
	}
}

// PreselectFromUnused CAS 将 Unused 的资源更新为目标状态(典型为 Preselected)。
// 通过显式 status=Unused 条件，避免依赖驱动行为(rows-changed vs rows-matched)
// 与表 schema(是否带 ON UPDATE CURRENT_TIMESTAMP) 隐式保护带来的不确定性。
func PreselectFromUnused(ids []int, status string) (int64, error) {
	db := DB.Self.Table(TbRpDetailName()).
		Where("bk_host_id in (?) and status = ?", ids, Unused).
		Update("status", status)
	return db.RowsAffected, db.Error
}

// PreselectFromUnusedWithIDs 与 PreselectFromUnused 同样的 CAS 语义，
// 但额外返回本次真正从 Unused 更新成功的 bk_host_id，供失败回滚精确匹配，
// 避免把其他请求预选成功的机器误回滚。
func PreselectFromUnusedWithIDs(ids []int, status string) (succeeded []int, err error) {
	if len(ids) == 0 {
		return nil, nil
	}
	tx := DB.Self.Begin()
	if tx.Error != nil {
		return nil, tx.Error
	}
	defer func() {
		if err != nil {
			tx.Rollback()
		}
	}()

	// 事务内先锁定本批中仍为 Unused 的行（FOR UPDATE 保证并发下只有本请求拿到）
	var candidates []int
	if err = tx.Table(TbRpDetailName()).
		Select("bk_host_id").
		Where("bk_host_id in (?) and status = ?", ids, Unused).
		Clauses(clause.Locking{Strength: "UPDATE"}).
		Scan(&candidates).Error; err != nil {
		return nil, err
	}
	if len(candidates) == 0 {
		return nil, tx.Commit().Error
	}
	if err = tx.Table(TbRpDetailName()).
		Where("bk_host_id in (?) and status = ?", candidates, Unused).
		Update("status", status).Error; err != nil {
		return nil, err
	}
	if err = tx.Commit().Error; err != nil {
		return nil, err
	}
	return candidates, nil
}

// UpdateTbRpDetailStatusAtSelling TODO
func UpdateTbRpDetailStatusAtSelling(ids []int, status string) error {
	return DB.Self.Table(TbRpDetailName()).Where("bk_host_id in (?) and status = ? ", ids, Preselected).
		Update("status", status).Error
}

// DeleteTbRpDetail TODO
func DeleteTbRpDetail(ids []int) (int64, error) {
	db := DB.Self.Table(TbRpDetailName()).Where("bk_host_id in (?)", ids).Delete(&TbRpDetail{})
	return db.RowsAffected, db.Error
}

// GetExistTbRpDetailHostIds 查询入参 ids 中实际存在于资源池的 bk_host_id 列表
func GetExistTbRpDetailHostIds(ids []int) ([]int, error) {
	var existIds []int
	err := DB.Self.Table(TbRpDetailName()).
		Where("bk_host_id in (?)", ids).
		Pluck("bk_host_id", &existIds).Error
	return existIds, err
}

// InUseStatusList 资源池中视为"已被占用"的状态集合,这些状态下的主机不可被删除
var InUseStatusList = []string{Preselected, Prepoccupied, Used}

// GetInUseTbRpDetailHostIds 查询入参 ids 中处于"已被占用"状态(Preselected/Prepoccupied/Used)的 bk_host_id 列表
func GetInUseTbRpDetailHostIds(ids []int) ([]int, error) {
	var inUseIds []int
	err := DB.Self.Table(TbRpDetailName()).
		Where("bk_host_id in (?) and status in (?)", ids, InUseStatusList).
		Pluck("bk_host_id", &inUseIds).Error
	return inUseIds, err
}

// BatchGetTbDetail TODO
type BatchGetTbDetail struct {
	Item      string `json:"item"`
	BkHostIds []int  `json:"bk_host_ids"`
}

// BatchGetTbDetailResult TODO
type BatchGetTbDetailResult struct {
	Item    string                 `json:"item"`
	Data    []TbRpDetail           `json:"data"`
	Total   int                    `json:"total"`
	Summary map[string]interface{} `json:"summary"`
}

// BatchGetSatisfiedByAssetIds batch setting resource status.
//
// 流程:
//  1. 在同一事务内，对每个 item 执行 SetSatisfiedStatus 完成「纯 status CAS」
//     (Preselected → 目标状态)，任一失败则整事务回滚；
//  2. 全部 CAS 通过后，一次性批量刷新所有 host 的 consume_time，
//     让同一批申请落账时间一致，并把状态机迁移与 bookkeeping 解耦。
func BatchGetSatisfiedByAssetIds(elements []BatchGetTbDetail, mode string) (result []BatchGetTbDetailResult,
	err error) {
	db := DB.Self.Begin()
	defer func() {
		if err != nil {
			db.Rollback()
		}
	}()
	var d []TbRpDetail
	var allHostIds []int
	for _, v := range elements {
		d, err = SetSatisfiedStatus(db, v.BkHostIds, mode)
		if err != nil {
			logger.Error("Item:%s,failed to obtain resource details!,Error is %s", v.Item, err.Error())
			return nil, err
		}
		result = append(result, BatchGetTbDetailResult{Item: v.Item, Data: d, Total: len(d)})
		allHostIds = append(allHostIds, v.BkHostIds...)
	}
	if len(allHostIds) > 0 {
		ar := db.Exec(
			"update tb_rp_detail set consume_time=now() where bk_host_id in ?",
			allHostIds,
		)
		if ar.Error != nil {
			err = ar.Error
			logger.Error("batch update consume_time failed: %v", err)
			return nil, err
		}
		if int(ar.RowsAffected) != len(allHostIds) {
			err = fmt.Errorf(
				"batch update consume_time affected %d rows, expect %d",
				ar.RowsAffected, len(allHostIds),
			)
			logger.Error("%s", err.Error())
			return nil, err
		}
	}
	err = db.Commit().Error
	if err != nil {
		logger.Error("transaction commit failed: %v", err)
		return nil, err
	}
	return
}

// SetSatisfiedStatus 纯 CAS：仅当 status 仍为 Preselected 时才把行推进到目标状态
// (Used / Prepoccupied)，用以防止并发申请下同一台机器被重复落账。
//
// 这里只更新 status 一列，consume_time 由调用方 (BatchGetSatisfiedByAssetIds)
// 在所有 item CAS 通过后统一批量刷新，原因：
//   - status UPDATE 的 RowsAffected 直接 = CAS 通过的行数，语义最清晰；
//   - 同一批申请 consume_time 取同一个 NOW()，便于按申请单维度对账。
func SetSatisfiedStatus(tx *gorm.DB, bkhostIds []int, status string) (result []TbRpDetail, err error) {
	err = tx.Exec("select * from tb_rp_detail where bk_host_id in (?) for update", bkhostIds).Error
	if err != nil {
		return nil, err
	}
	err = tx.Raw("select * from tb_rp_detail where  bk_host_id in ? ", bkhostIds).Scan(&result).Error
	if err != nil {
		return nil, err
	}
	if len(bkhostIds) != len(result) {
		logger.Error("Get TbRpDetail is %v", result)
		return nil, fmt.Errorf("required count is %d, But Get %d (possible duplicate bk_host_id rows)",
			len(bkhostIds), len(result))
	}
	rdb := tx.Exec(
		"update tb_rp_detail set status=? where bk_host_id in ? and status = ?",
		status, bkhostIds, Preselected,
	)
	if rdb.Error != nil {
		logger.Error("update status Failed,Error %v", rdb.Error)
		return nil, rdb.Error
	}
	if int(rdb.RowsAffected) != len(bkhostIds) {
		return nil, fmt.Errorf(
			"required Update Instance count is %d, But Affected Rows Count Only %d "+
				"(expect status=%s, possibly already allocated by another request)",
			len(bkhostIds), rdb.RowsAffected, Preselected,
		)
	}
	return result, nil
}
