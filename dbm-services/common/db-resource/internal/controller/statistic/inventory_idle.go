/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package statistic

import (
	"encoding/json"
	"fmt"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/samber/lo"
	"gorm.io/gorm"

	"dbm-services/common/db-resource/internal/model"
	"dbm-services/common/db-resource/internal/svr/bk"
	"dbm-services/common/db-resource/internal/svr/dbmapi"
	"dbm-services/common/db-resource/internal/svr/meta"
	"dbm-services/common/go-pubpkg/errno"
	"dbm-services/common/go-pubpkg/logger"
)

const (
	// validCreateTimeMinStr 有效入池时间下界，与 /resource/list idle_days 保持一致
	validCreateTimeMinStr = "1970-01-02 00:00:00"
	// memGBToMB 内存筛选入参单位 GB 转表内存储单位 MB
	memGBToMB = 1024
	// maxLogicCityResolveBudget 多逻辑城市串行查询的总时间预算，防止下游抖动导致 N 倍超时放大
	maxLogicCityResolveBudget = 20 * time.Second
)

var (
	// inPoolStatuses 在池主机状态集合（对应需求中的 total 口径）
	inPoolStatuses = []string{
		model.Unused,
		model.UsedByOther,
		model.FaultHazard,
		model.Dissolved,
	}
	validCreateTimeMin, _ = time.ParseInLocation("2006-01-02 15:04:05", validCreateTimeMinStr, time.Local)

	// 以下两个函数变量用于单测注入，生产环境直接调用 dbmapi
	queryRealCitiesByLogicCity = dbmapi.GetIdcCityByLogicCity
	queryDbmSpecByID           = func(specID int) ([]dbmapi.DbmSpec, error) {
		return dbmapi.NewDbmClient().GetDbmSpec(map[string]string{"spec_ids": strconv.Itoa(specID)})
	}
)

// StringList 兼容 JSON 字符串数组与逗号分隔字符串的多值入参类型
type StringList []string

// UnmarshalJSON 同时支持 ["a","b"] 和 "a,b" 两种传参格式
func (s *StringList) UnmarshalJSON(data []byte) error {
	trimmed := strings.TrimSpace(string(data))
	if trimmed == "" || trimmed == "null" {
		*s = nil
		return nil
	}
	if strings.HasPrefix(trimmed, "[") {
		var raw []string
		if err := json.Unmarshal(data, &raw); err != nil {
			return err
		}
		*s = cleanStringList(raw)
		return nil
	}
	var single string
	if err := json.Unmarshal(data, &single); err != nil {
		return err
	}
	*s = cleanStringList(strings.Split(single, ","))
	return nil
}

func cleanStringList(items []string) []string {
	out := make([]string, 0, len(items))
	seen := make(map[string]struct{}, len(items))
	for _, item := range items {
		v := strings.TrimSpace(item)
		if v == "" {
			continue
		}
		if _, ok := seen[v]; ok {
			continue
		}
		seen[v] = struct{}{}
		out = append(out, v)
	}
	return out
}

// IntList 兼容 JSON 整数数组、单整数与逗号分隔整数字符串的多值入参类型
type IntList []int

// UnmarshalJSON 同时支持 [0,1]、0 和 "0,1" 传参格式
func (l *IntList) UnmarshalJSON(data []byte) error {
	trimmed := strings.TrimSpace(string(data))
	if trimmed == "" || trimmed == "null" {
		*l = nil
		return nil
	}
	if strings.HasPrefix(trimmed, "[") {
		var raw []int
		if err := json.Unmarshal(data, &raw); err != nil {
			return err
		}
		*l = lo.Uniq(raw)
		return nil
	}
	if strings.HasPrefix(trimmed, "\"") {
		var single string
		if err := json.Unmarshal(data, &single); err != nil {
			return err
		}
		parts := cleanStringList(strings.Split(single, ","))
		out := make([]int, 0, len(parts))
		for _, p := range parts {
			v, err := strconv.Atoi(p)
			if err != nil {
				return fmt.Errorf("invalid integer item %q: %w", p, err)
			}
			out = append(out, v)
		}
		*l = lo.Uniq(out)
		return nil
	}
	var singleInt int
	if err := json.Unmarshal(data, &singleInt); err != nil {
		return err
	}
	*l = []int{singleInt}
	return nil
}

// InventoryFilterParam 概览与结果表共用的资源筛选入参
type InventoryFilterParam struct {
	Hosts           StringList `json:"hosts"`
	ForBiz          *int       `json:"for_biz"`
	ResourceType    StringList `json:"resource_type"`
	City            StringList `json:"city"`
	SubZoneIds      StringList `json:"subzone_ids"`
	SubZones        StringList `json:"subzones"`
	BkCloudRegion   StringList `json:"bk_cloud_region"`
	BkCloudZoneList StringList `json:"bk_cloud_zone_list"`
	SpecId          *int       `json:"spec_id"`
	DeviceClass     StringList `json:"device_class"`
	Labels          StringList `json:"labels"`
	Cpu             string     `json:"cpu"`
	Mem             string     `json:"mem"`
	Disk            string     `json:"disk"`
	DiskType        string     `json:"disk_type"`
	MountPoint      string     `json:"mount_point"`
	OsType          string     `json:"os_type"`
	OsNames         StringList `json:"os_names"`
	BkCloudIds      IntList    `json:"bk_cloud_ids"`
	AgentStatus     *bool      `json:"agent_status"`
}

// InventoryGroupsParam 结果表分组统计请求参数
type InventoryGroupsParam struct {
	GroupBy  string `json:"group_by" binding:"required"`
	StatTime string `json:"stat_time"`
	InventoryFilterParam
}

// InventoryCounts 库存与四档闲置计数
type InventoryCounts struct {
	Total     int `gorm:"column:total" json:"total"`
	Unused    int `gorm:"column:unused" json:"unused"`
	IdleGt30  int `gorm:"column:idle_gt_30" json:"idle_gt_30"`
	IdleGt60  int `gorm:"column:idle_gt_60" json:"idle_gt_60"`
	IdleGt90  int `gorm:"column:idle_gt_90" json:"idle_gt_90"`
	IdleGt180 int `gorm:"column:idle_gt_180" json:"idle_gt_180"`
}

// InventoryOverviewResp 概览接口响应
type InventoryOverviewResp struct {
	StatTime string `json:"stat_time"`
	InventoryCounts
}

// InventoryGroupItem 结果表单个分组的库存与进出统计
type InventoryGroupItem struct {
	GroupValue string `json:"group_value"`
	InventoryCounts
	HcmReplenish    *int `json:"hcm_replenish"`
	ImportResource  *int `json:"import_resource"`
	ReturnOffline   *int `json:"return_offline"`
	ReturnTerminate *int `json:"return_terminate"`
	ReturnFault     *int `json:"return_fault"`
	ReturnRecycle   *int `json:"return_recycle"`
	ApplyResource   *int `json:"apply_resource"`
	ToFault         *int `json:"to_fault"`
	ToRecycle       *int `json:"to_recycle"`
	UndoImport      *int `json:"undo_import"`
	HcmRemove       *int `json:"hcm_remove"`
	Recycled        *int `json:"recycled"`
	RemoveHost      *int `json:"remove_host"`
}

// InventoryGroupsResp 结果表接口响应
type InventoryGroupsResp struct {
	StatTime string               `json:"stat_time"`
	Groups   []InventoryGroupItem `json:"groups"`
}

type idleCutoffs struct {
	gt30  time.Time
	gt60  time.Time
	gt90  time.Time
	gt180 time.Time
}

func newIdleCutoffs(queryTime time.Time) idleCutoffs {
	return idleCutoffs{
		gt30:  queryTime.AddDate(0, 0, -30),
		gt60:  queryTime.AddDate(0, 0, -60),
		gt90:  queryTime.AddDate(0, 0, -90),
		gt180: queryTime.AddDate(0, 0, -180),
	}
}

// parsedInventoryFilter 校验并解析后的筛选条件，避免概览/结果表重复解析或重复调下游 API
type parsedInventoryFilter struct {
	raw        InventoryFilterParam
	realCities []string
	cpuRange   *meta.MeasureRange
	memRange   *meta.MeasureRange
	diskRange  *meta.MeasureRange
}

// parseIntRange 解析形如 "4-16"、"4-"、"-16"、"8" 的正整数范围，并按 unitScale 换算单位。
// 不允许上下界同时为 0，避免 cpu/mem 底层 MatchRange 静默忽略 0-0 筛选条件。
func parseIntRange(raw string, unitScale int) (*meta.MeasureRange, error) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return nil, nil
	}
	if !strings.Contains(s, "-") {
		v, err := strconv.Atoi(s)
		if err != nil || v <= 0 {
			return nil, fmt.Errorf("invalid range %q, must be a positive integer", raw)
		}
		return &meta.MeasureRange{Min: v * unitScale, Max: v * unitScale}, nil
	}
	parts := strings.Split(s, "-")
	if len(parts) != 2 {
		return nil, fmt.Errorf("invalid range %q", raw)
	}
	left := strings.TrimSpace(parts[0])
	right := strings.TrimSpace(parts[1])
	if left == "" && right == "" {
		return nil, fmt.Errorf("invalid range %q", raw)
	}
	var minVal, maxVal int
	if left != "" {
		v, err := strconv.Atoi(left)
		if err != nil || v < 0 {
			return nil, fmt.Errorf("invalid range min in %q", raw)
		}
		minVal = v
	}
	if right != "" {
		v, err := strconv.Atoi(right)
		if err != nil || v < 0 {
			return nil, fmt.Errorf("invalid range max in %q", raw)
		}
		maxVal = v
	}
	if left != "" && right != "" && minVal > maxVal {
		return nil, fmt.Errorf("range min %d greater than max %d in %q", minVal, maxVal, raw)
	}
	if minVal == 0 && maxVal == 0 {
		return nil, fmt.Errorf("range %q must specify a positive bound", raw)
	}
	return &meta.MeasureRange{Min: minVal * unitScale, Max: maxVal * unitScale}, nil
}

// parseStatTime 解析结果表进出统计起点时间，支持 RFC3339 与常见日期格式；
// 空串默认往前 30 天；不允许传入晚于查询时间的未来时间。
func parseStatTime(raw string, queryTime time.Time) (time.Time, error) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return queryTime.AddDate(0, 0, -30), nil
	}
	if t, err := time.Parse(time.RFC3339, s); err == nil {
		if t.After(queryTime) {
			return time.Time{}, fmt.Errorf("stat_time %q cannot be in the future", raw)
		}
		return t, nil
	}
	loc := queryTime.Location()
	for _, layout := range []string{"2006-01-02 15:04:05", "2006-01-02", "2006.01.02"} {
		if t, err := time.ParseInLocation(layout, s, loc); err == nil {
			if t.After(queryTime) {
				return time.Time{}, fmt.Errorf("stat_time %q cannot be in the future", raw)
			}
			return t, nil
		}
	}
	return time.Time{}, fmt.Errorf("invalid stat_time %q, expected RFC3339 or YYYY-MM-DD / YYYY.MM.DD", raw)
}

// parseAndResolve 解析数值范围并将逻辑城市转换为实际城市列表
func (p InventoryFilterParam) parseAndResolve() (*parsedInventoryFilter, error) {
	cpuRange, err := parseIntRange(p.Cpu, 1)
	if err != nil {
		return nil, fmt.Errorf("invalid cpu: %w", err)
	}
	memRange, err := parseIntRange(p.Mem, memGBToMB)
	if err != nil {
		return nil, fmt.Errorf("invalid mem: %w", err)
	}
	diskRange, err := parseIntRange(p.Disk, 1)
	if err != nil {
		return nil, fmt.Errorf("invalid disk: %w", err)
	}
	var realCities []string
	if len(p.City) > 0 {
		deadline := time.Now().Add(maxLogicCityResolveBudget)
		for _, logicCity := range p.City {
			if time.Now().After(deadline) {
				return nil, fmt.Errorf("resolve logic cities timed out after %s", maxLogicCityResolveBudget)
			}
			cities, err := queryRealCitiesByLogicCity(logicCity)
			if err != nil {
				return nil, fmt.Errorf("resolve logic city %s failed: %w", logicCity, err)
			}
			realCities = append(realCities, cities...)
		}
		realCities = lo.Uniq(realCities)
	}
	return &parsedInventoryFilter{
		raw:        p,
		realCities: realCities,
		cpuRange:   cpuRange,
		memRange:   memRange,
		diskRange:  diskRange,
	}, nil
}

// applyToDetailDB 将筛选条件应用到 tb_rp_detail 查询，返回 false 表示筛选集合为空无需再查库
func (f *parsedInventoryFilter) applyToDetailDB(db *gorm.DB) bool {
	db.Where("status IN (?)", inPoolStatuses)
	if len(f.raw.Hosts) > 0 {
		db.Where("ip IN (?)", []string(f.raw.Hosts))
	}
	if f.raw.ForBiz != nil {
		db.Where("dedicated_biz = ?", *f.raw.ForBiz)
	}
	if len(f.raw.ResourceType) > 0 {
		rsTypes := model.NormalizeResourceTypes([]string(f.raw.ResourceType))
		if lo.Contains(rsTypes, model.RESOURCE_TYPE_PUBLIC) {
			db.Where("(rs_type IN (?) OR rs_type = '' OR rs_type IS NULL)", rsTypes)
		} else {
			db.Where("rs_type IN (?)", rsTypes)
		}
	}
	if len(f.raw.City) > 0 {
		if len(f.realCities) == 0 {
			return false
		}
		db.Where("city IN (?)", f.realCities)
	}
	if len(f.raw.SubZoneIds) > 0 {
		db.Where("sub_zone_id IN (?)", []string(f.raw.SubZoneIds))
	}
	if len(f.raw.SubZones) > 0 {
		db.Where("sub_zone IN (?)", []string(f.raw.SubZones))
	}
	if len(f.raw.BkCloudRegion) > 0 {
		db.Where("bk_cloud_region IN (?)", []string(f.raw.BkCloudRegion))
	}
	if len(f.raw.BkCloudZoneList) > 0 {
		db.Where("bk_cloud_zone IN (?)", []string(f.raw.BkCloudZoneList))
	}
	if len(f.raw.DeviceClass) > 0 {
		db.Where("device_class IN (?)", []string(f.raw.DeviceClass))
	}
	if len(f.raw.Labels) > 0 {
		db.Where(model.JSONQuery("labels").JointOrContains([]string(f.raw.Labels)))
	}
	if f.cpuRange != nil {
		f.cpuRange.MatchCpu(db)
	}
	if f.memRange != nil {
		f.memRange.MatchMem(db)
	}
	if f.diskRange != nil {
		f.diskRange.MatchTotalDataStorageSize(db)
	}
	if strings.TrimSpace(f.raw.MountPoint) != "" {
		mp := strings.TrimSpace(f.raw.MountPoint)
		if dt := strings.TrimSpace(f.raw.DiskType); dt != "" {
			db.Where(model.JSONQuery("storage_device").Equals(dt, mp, "disk_type"))
		} else {
			db.Where(model.JSONQuery("storage_device").KeysContains([]string{mp}))
		}
	} else if dt := strings.TrimSpace(f.raw.DiskType); dt != "" {
		db.Where(model.JSONQuery("storage_device").SubValContains(dt, "disk_type"))
	}
	if ot := strings.TrimSpace(f.raw.OsType); ot != "" {
		db.Where("os_type = ?", ot)
	}
	if len(f.raw.OsNames) > 0 {
		db.Where("os_name IN (?)", []string(f.raw.OsNames))
	}
	if len(f.raw.BkCloudIds) > 0 {
		db.Where("bk_cloud_id IN (?)", []int(f.raw.BkCloudIds))
	}
	if f.raw.AgentStatus != nil {
		if *f.raw.AgentStatus {
			db.Where("gse_agent_status_code = ?", bk.GseAlive)
		} else {
			db.Where("gse_agent_status_code != ?", bk.GseAlive)
		}
	}
	return true
}

// applyEventColFilter 对 tb_rp_event 维度列施加 IN 筛选；
// 当筛选列与本次 group_by 列相同时，额外保留 col IS NULL，确保缺失当时属性的事件仍可触发 null 语义。
func applyEventColFilter(db *gorm.DB, col string, values []string, groupEventCol string) {
	if col == groupEventCol {
		db.Where("("+col+" IN (?) OR "+col+" IS NULL)", values)
		return
	}
	db.Where(col+" IN (?)", values)
}

// applyToEventDB 将 tb_rp_event 上具备的维度筛选条件应用到进出统计查询
func (f *parsedInventoryFilter) applyToEventDB(db *gorm.DB, groupEventCol string) bool {
	if len(f.raw.Hosts) > 0 {
		db.Where("ip IN (?)", []string(f.raw.Hosts))
	}
	if len(f.raw.ResourceType) > 0 {
		rsTypes := model.NormalizeResourceTypes([]string(f.raw.ResourceType))
		includeNull := groupEventCol == "rs_type"
		switch {
		case lo.Contains(rsTypes, model.RESOURCE_TYPE_PUBLIC) && includeNull:
			db.Where("(rs_type IN (?) OR rs_type = '' OR rs_type IS NULL)", rsTypes)
		case lo.Contains(rsTypes, model.RESOURCE_TYPE_PUBLIC):
			db.Where("(rs_type IN (?) OR rs_type = '')", rsTypes)
		case includeNull:
			db.Where("(rs_type IN (?) OR rs_type IS NULL)", rsTypes)
		default:
			db.Where("rs_type IN (?)", rsTypes)
		}
	}
	if len(f.raw.City) > 0 {
		if len(f.realCities) == 0 {
			return false
		}
		applyEventColFilter(db, "city", f.realCities, groupEventCol)
	}
	if len(f.raw.SubZones) > 0 {
		applyEventColFilter(db, "sub_zone", []string(f.raw.SubZones), groupEventCol)
	}
	if len(f.raw.BkCloudRegion) > 0 {
		applyEventColFilter(db, "bk_cloud_region", []string(f.raw.BkCloudRegion), groupEventCol)
	}
	if len(f.raw.BkCloudZoneList) > 0 {
		applyEventColFilter(db, "bk_cloud_zone", []string(f.raw.BkCloudZoneList), groupEventCol)
	}
	if len(f.raw.DeviceClass) > 0 {
		applyEventColFilter(db, "device_class", []string(f.raw.DeviceClass), groupEventCol)
	}
	if ot := strings.TrimSpace(f.raw.OsType); ot != "" {
		db.Where("os_type = ?", ot)
	}
	if len(f.raw.OsNames) > 0 {
		db.Where("os_name IN (?)", []string(f.raw.OsNames))
	}
	return true
}

// accumulateInventoryCount 按与 SQL 完全一致的口径，将单台在池主机累加到库存与四档闲置计数
func accumulateInventoryCount(c *InventoryCounts, d model.TbRpDetail, cutoffs idleCutoffs) {
	c.Total++
	if d.Status != model.Unused {
		return
	}
	c.Unused++
	if d.CreateTime.IsZero() || !d.CreateTime.After(validCreateTimeMin) {
		return
	}
	if d.CreateTime.Before(cutoffs.gt30) {
		c.IdleGt30++
	}
	if d.CreateTime.Before(cutoffs.gt60) {
		c.IdleGt60++
	}
	if d.CreateTime.Before(cutoffs.gt90) {
		c.IdleGt90++
	}
	if d.CreateTime.Before(cutoffs.gt180) {
		c.IdleGt180++
	}
}

// groupBySpec 描述结果表单个分组维度的列映射与值提取规则，新增维度只需在此表中注册一项
type groupBySpec struct {
	detailCol string
	eventCol  string
	normalize func(string) string
	extract   func(model.TbRpDetail) string
}

func normalizeGroupRsType(v string) string {
	trimmed := strings.TrimSpace(v)
	if trimmed == "" || trimmed == model.RESOURCE_TYPE_PUBLIC {
		return model.RESOURCE_TYPE_PUBLIC
	}
	return model.NormalizeResourceType(trimmed)
}

func identityGroupValue(v string) string {
	return v
}

var inventoryGroupBySpecs = map[string]groupBySpec{
	"resource_type": {
		detailCol: "rs_type",
		eventCol:  "rs_type",
		normalize: normalizeGroupRsType,
		extract:   func(d model.TbRpDetail) string { return normalizeGroupRsType(d.RsType) },
	},
	"city": {
		detailCol: "city",
		eventCol:  "city",
		normalize: identityGroupValue,
		extract:   func(d model.TbRpDetail) string { return d.City },
	},
	"sub_zone": {
		detailCol: "sub_zone",
		eventCol:  "sub_zone",
		normalize: identityGroupValue,
		extract:   func(d model.TbRpDetail) string { return d.SubZone },
	},
	"device_class": {
		detailCol: "device_class",
		eventCol:  "device_class",
		normalize: identityGroupValue,
		extract:   func(d model.TbRpDetail) string { return d.DeviceClass },
	},
	"bk_cloud_region": {
		detailCol: "bk_cloud_region",
		eventCol:  "bk_cloud_region",
		normalize: identityGroupValue,
		extract:   func(d model.TbRpDetail) string { return d.BkCloudRegion },
	},
	"bk_cloud_zone": {
		detailCol: "bk_cloud_zone",
		eventCol:  "bk_cloud_zone",
		normalize: identityGroupValue,
		extract:   func(d model.TbRpDetail) string { return d.BkCloudZone },
	},
}

// inventoryAggSelectSQL 构造库存与四档闲置聚合 SELECT 子句及对应绑定参数
func inventoryAggSelectSQL(cutoffs idleCutoffs) (string, []interface{}) {
	sqlExpr := `COUNT(*) AS total,
		COALESCE(SUM(CASE WHEN status = ? THEN 1 ELSE 0 END), 0) AS unused,
		COALESCE(SUM(CASE WHEN status = ? AND create_time IS NOT NULL AND create_time > ? AND create_time < ? THEN 1 ELSE 0 END), 0) AS idle_gt_30,
		COALESCE(SUM(CASE WHEN status = ? AND create_time IS NOT NULL AND create_time > ? AND create_time < ? THEN 1 ELSE 0 END), 0) AS idle_gt_60,
		COALESCE(SUM(CASE WHEN status = ? AND create_time IS NOT NULL AND create_time > ? AND create_time < ? THEN 1 ELSE 0 END), 0) AS idle_gt_90,
		COALESCE(SUM(CASE WHEN status = ? AND create_time IS NOT NULL AND create_time > ? AND create_time < ? THEN 1 ELSE 0 END), 0) AS idle_gt_180`
	args := []interface{}{
		model.Unused,
		model.Unused, validCreateTimeMinStr, cutoffs.gt30,
		model.Unused, validCreateTimeMinStr, cutoffs.gt60,
		model.Unused, validCreateTimeMinStr, cutoffs.gt90,
		model.Unused, validCreateTimeMinStr, cutoffs.gt180,
	}
	return sqlExpr, args
}

// InventoryOverview 资源池库存与闲置概览接口
func (s *Handler) InventoryOverview(c *gin.Context) {
	var param InventoryFilterParam
	if err := s.Prepare(c, &param); err != nil {
		logger.Error("InventoryOverview prepare failed: %s", err.Error())
		return
	}
	filter, err := param.parseAndResolve()
	if err != nil {
		s.SendResponse(c, errno.ErrErrInvalidParam.AddErr(err), err.Error())
		return
	}
	queryTime := time.Now()
	counts, err := queryInventoryOverview(model.DB.Self, filter, queryTime)
	if err != nil {
		logger.Error("InventoryOverview query failed: %s", err.Error())
		s.SendResponse(c, errno.ErrDBQuery.AddErr(err), err.Error())
		return
	}
	s.SendResponse(c, nil, InventoryOverviewResp{
		StatTime:        queryTime.Format(time.RFC3339),
		InventoryCounts: counts,
	})
}

func queryInventoryOverview(db *gorm.DB, filter *parsedInventoryFilter, queryTime time.Time) (InventoryCounts, error) {
	var counts InventoryCounts
	cutoffs := newIdleCutoffs(queryTime)

	if filter.raw.SpecId == nil {
		q := db.Table(model.TbRpDetailName())
		if !filter.applyToDetailDB(q) {
			return counts, nil
		}
		selectSQL, args := inventoryAggSelectSQL(cutoffs)
		if err := q.Select(selectSQL, args...).Scan(&counts).Error; err != nil {
			return counts, err
		}
		return counts, nil
	}

	specs, err := queryDbmSpecByID(*filter.raw.SpecId)
	if err != nil {
		return counts, fmt.Errorf("query spec_id %d failed: %w", *filter.raw.SpecId, err)
	}
	if len(specs) == 0 {
		// 指定了不存在的规格时直接返回全 0，不能回退成全池统计
		return counts, nil
	}
	spec := specs[0]

	q := db.Table(model.TbRpDetailName())
	if !filter.applyToDetailDB(q) {
		return counts, nil
	}
	var hosts []model.TbRpDetail
	if err := q.Select("ip, status, create_time, device_class, cpu_num, dram_cap, storage_device").
		Find(&hosts).Error; err != nil {
		return counts, err
	}
	for _, h := range hosts {
		if h.MatchDbmSpec(spec) {
			accumulateInventoryCount(&counts, h, cutoffs)
		}
	}
	return counts, nil
}

// InventoryGroups 资源池库存与进出事件分组统计接口（结果表）
func (s *Handler) InventoryGroups(c *gin.Context) {
	var param InventoryGroupsParam
	if err := s.Prepare(c, &param); err != nil {
		logger.Error("InventoryGroups prepare failed: %s", err.Error())
		return
	}
	spec, ok := inventoryGroupBySpecs[param.GroupBy]
	if !ok {
		err := fmt.Errorf("unsupported group_by %q", param.GroupBy)
		s.SendResponse(c, errno.ErrErrInvalidParam.AddErr(err), err.Error())
		return
	}
	queryTime := time.Now()
	startTime, err := parseStatTime(param.StatTime, queryTime)
	if err != nil {
		s.SendResponse(c, errno.ErrErrInvalidParam.AddErr(err), err.Error())
		return
	}
	filter, err := param.InventoryFilterParam.parseAndResolve()
	if err != nil {
		s.SendResponse(c, errno.ErrErrInvalidParam.AddErr(err), err.Error())
		return
	}

	inventoryMap, err := queryGroupedInventory(model.DB.Self, spec, filter, queryTime)
	if err != nil {
		logger.Error("InventoryGroups query inventory failed: %s", err.Error())
		s.SendResponse(c, errno.ErrDBQuery.AddErr(err), err.Error())
		return
	}
	eventCounts, nullEvents, err := queryGroupedEvents(model.DB.Self, spec, filter, startTime, queryTime)
	if err != nil {
		logger.Error("InventoryGroups query events failed: %s", err.Error())
		s.SendResponse(c, errno.ErrDBQuery.AddErr(err), err.Error())
		return
	}

	groups := mergeInventoryAndEventGroups(inventoryMap, eventCounts, nullEvents)
	s.SendResponse(c, nil, InventoryGroupsResp{
		StatTime: queryTime.Format(time.RFC3339),
		Groups:   groups,
	})
}

type detailGroupAggRow struct {
	GroupKey *string `gorm:"column:group_key"`
	InventoryCounts
}

func queryGroupedInventory(
	db *gorm.DB,
	spec groupBySpec,
	filter *parsedInventoryFilter,
	queryTime time.Time,
) (map[string]InventoryCounts, error) {
	result := make(map[string]InventoryCounts)
	cutoffs := newIdleCutoffs(queryTime)

	if filter.raw.SpecId == nil {
		q := db.Table(model.TbRpDetailName())
		if !filter.applyToDetailDB(q) {
			return result, nil
		}
		selectSQL, args := inventoryAggSelectSQL(cutoffs)
		var rows []detailGroupAggRow
		if err := q.Select(spec.detailCol+" AS group_key, "+selectSQL, args...).
			Group(spec.detailCol).
			Scan(&rows).Error; err != nil {
			return nil, err
		}
		for _, row := range rows {
			rawKey := ""
			if row.GroupKey != nil {
				rawKey = *row.GroupKey
			}
			key := spec.normalize(rawKey)
			cur := result[key]
			cur.Total += row.Total
			cur.Unused += row.Unused
			cur.IdleGt30 += row.IdleGt30
			cur.IdleGt60 += row.IdleGt60
			cur.IdleGt90 += row.IdleGt90
			cur.IdleGt180 += row.IdleGt180
			result[key] = cur
		}
		return result, nil
	}

	specs, err := queryDbmSpecByID(*filter.raw.SpecId)
	if err != nil {
		return nil, fmt.Errorf("query spec_id %d failed: %w", *filter.raw.SpecId, err)
	}
	if len(specs) == 0 {
		return result, nil
	}
	dbmSpec := specs[0]

	q := db.Table(model.TbRpDetailName())
	if !filter.applyToDetailDB(q) {
		return result, nil
	}
	var hosts []model.TbRpDetail
	if err := q.Select(
		"ip, status, create_time, rs_type, city, sub_zone, bk_cloud_region, bk_cloud_zone, device_class, cpu_num, dram_cap, storage_device",
	).Find(&hosts).Error; err != nil {
		return nil, err
	}
	for _, h := range hosts {
		if !h.MatchDbmSpec(dbmSpec) {
			continue
		}
		key := spec.extract(h)
		cur := result[key]
		accumulateInventoryCount(&cur, h, cutoffs)
		result[key] = cur
	}
	return result, nil
}

type eventGroupAggRow struct {
	GroupKey *string `gorm:"column:group_key"`
	Event    string  `gorm:"column:event"`
	Cnt      int     `gorm:"column:cnt"`
}

// queryGroupedEvents 统计 [startTime, queryTime] 闭区间内的原始事件台次，并标记存在 NULL 属性列的事件
func queryGroupedEvents(
	db *gorm.DB,
	spec groupBySpec,
	filter *parsedInventoryFilter,
	startTime, queryTime time.Time,
) (map[string]map[string]int, map[string]bool, error) {
	eventCounts := make(map[string]map[string]int)
	nullEvents := make(map[string]bool)

	q := db.Table(model.TbRpEventTableName()).
		Where("create_time >= ? AND create_time <= ?", startTime, queryTime).
		Where("event IN (?)", model.StatEventTypes)
	if !filter.applyToEventDB(q, spec.eventCol) {
		return eventCounts, nullEvents, nil
	}
	var rows []eventGroupAggRow
	if err := q.Select(spec.eventCol + " AS group_key, event, COUNT(*) AS cnt").
		Group(spec.eventCol + ", event").
		Scan(&rows).Error; err != nil {
		return nil, nil, err
	}
	for _, row := range rows {
		if row.GroupKey == nil {
			// 该事件在窗口内存在缺失当时属性的记录，无法归入任一分组，该事件列在结果中返回 null
			nullEvents[row.Event] = true
			continue
		}
		key := spec.normalize(*row.GroupKey)
		if _, ok := eventCounts[key]; !ok {
			eventCounts[key] = make(map[string]int)
		}
		eventCounts[key][row.Event] += row.Cnt
	}
	return eventCounts, nullEvents, nil
}

func eventMetricPtr(counts map[string]int, nullEvents map[string]bool, event string) *int {
	if nullEvents[event] {
		return nil
	}
	v := 0
	if counts != nil {
		v = counts[event]
	}
	return &v
}

// mergeInventoryAndEventGroups 合并库存分组与进出事件分组的并集并按稳定顺序输出
func mergeInventoryAndEventGroups(
	inventoryMap map[string]InventoryCounts,
	eventCounts map[string]map[string]int,
	nullEvents map[string]bool,
) []InventoryGroupItem {
	keys := make(map[string]struct{}, len(inventoryMap)+len(eventCounts))
	for k := range inventoryMap {
		keys[k] = struct{}{}
	}
	for k := range eventCounts {
		keys[k] = struct{}{}
	}

	items := make([]InventoryGroupItem, 0, len(keys))
	for k := range keys {
		evMap := eventCounts[k]
		items = append(items, InventoryGroupItem{
			GroupValue:      k,
			InventoryCounts: inventoryMap[k],
			HcmReplenish:    eventMetricPtr(evMap, nullEvents, model.EventHcmReplenish),
			ImportResource:  eventMetricPtr(evMap, nullEvents, model.EventImportResource),
			ReturnOffline:   eventMetricPtr(evMap, nullEvents, model.EventReturnOffline),
			ReturnTerminate: eventMetricPtr(evMap, nullEvents, model.EventReturnTerminate),
			ReturnFault:     eventMetricPtr(evMap, nullEvents, model.EventReturnFault),
			ReturnRecycle:   eventMetricPtr(evMap, nullEvents, model.EventReturnRecycle),
			ApplyResource:   eventMetricPtr(evMap, nullEvents, model.EventApplyResource),
			ToFault:         eventMetricPtr(evMap, nullEvents, model.EventToFault),
			ToRecycle:       eventMetricPtr(evMap, nullEvents, model.EventToRecycle),
			UndoImport:      eventMetricPtr(evMap, nullEvents, model.EventUndoImport),
			HcmRemove:       eventMetricPtr(evMap, nullEvents, model.EventHcmRemove),
			Recycled:        eventMetricPtr(evMap, nullEvents, model.EventRecycled),
			RemoveHost:      eventMetricPtr(evMap, nullEvents, model.EventRemoveHost),
		})
	}
	sort.Slice(items, func(i, j int) bool {
		if items[i].Total != items[j].Total {
			return items[i].Total > items[j].Total
		}
		return items[i].GroupValue < items[j].GroupValue
	})
	return items
}
