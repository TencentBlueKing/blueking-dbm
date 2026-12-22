/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package apply

import (
	"encoding/json"
	"fmt"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/samber/lo"

	"dbm-services/common/db-resource/internal/model"
	"dbm-services/common/db-resource/internal/svr/meta"
	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"
)

// ParamCheck TODO
// NormalizeAffinity 申请入参亲和性转成大写再匹配，空值视为 NONE。
// "None"/"none" 与常量 NONE 对齐，避免 switch 空转选不中机器。
func NormalizeAffinity(affinity string) string {
	affinity = strings.ToUpper(strings.TrimSpace(affinity))
	if affinity == "" {
		return NONE
	}
	return affinity
}

// NeedZoneAffinity 判断亲和性是否要求 current_hosts 必须提供非空园区/云可用区主维字段。
// 覆盖跨园区、同城同园区、MAJORITY_ELECTION_DISTRI 与 MAX_EACH_ZONE_EQUAL 等依赖园区/可用区归属的亲和性；
// 入参会先经 NormalizeAffinity 归一化。
func NeedZoneAffinity(affinity string) bool {
	switch NormalizeAffinity(affinity) {
	case CROS_SUBZONE, CROSS_SUBZONE_STRONG, CROSS_SUBZONE_WEAK,
		SAME_SUBZONE, SAME_SUBZONE_CROSS_SWTICH,
		MAJORITY_ELECTION_DISTRI, MAX_EACH_ZONE_EQUAL:
		return true
	default:
		return false
	}
}

// NormalizeAffinities 就地规范化本批申请的亲和性字面量
func (param *RequestInputParam) NormalizeAffinities() {
	if param == nil {
		return
	}
	for i := range param.Details {
		param.Details[i].Affinity = NormalizeAffinity(param.Details[i].Affinity)
	}
}

// ValidateGroupsInSameLocation 校验同地点申请的跨分组地域参数一致性。
// GroupsInSameLocation 为真且存在多个分组时，所有分组的 city 必须相同；
// 在城市一致的前提下，若任意分组指定了 sub_zone，则所有分组的 sub_zone 配置也必须相同。
func (param RequestInputParam) ValidateGroupsInSameLocation() error {
	if !param.GroupsInSameLocation || len(param.Details) <= 1 {
		return nil
	}
	first := param.Details[0]
	firstCity := strings.TrimSpace(first.LocationSpec.City)
	if firstCity == "" {
		return fmt.Errorf("groups_in_same_location=true 时各分组必须指定相同的 city, 分组 %s 的 city 为空",
			first.GroupMark)
	}
	firstZones := locationSubZoneKey(first.LocationSpec)
	for _, detail := range param.Details[1:] {
		city := strings.TrimSpace(detail.LocationSpec.City)
		if city != firstCity {
			return fmt.Errorf("groups_in_same_location=true 时各分组 city 必须相同: 分组 %s=%s, 分组 %s=%s",
				first.GroupMark, firstCity, detail.GroupMark, city)
		}
		if zones := locationSubZoneKey(detail.LocationSpec); zones != firstZones {
			return fmt.Errorf("groups_in_same_location=true 时各分组 sub_zone 必须相同: 分组 %s=%q, 分组 %s=%q",
				first.GroupMark, firstZones, detail.GroupMark, zones)
		}
	}
	return nil
}

// locationSubZoneKey 把 sub_zone 相关配置归一化成可比字符串：
// 去掉空白与重复项并排序，顺序差异不影响判定；未指定任何 sub_zone 时返回空串。
func locationSubZoneKey(spec meta.LocationSpec) string {
	subZoneIds := normalizeSubZoneIds(spec.SubZoneIds)
	excludeSubZoneIds := normalizeSubZoneIds(spec.ExcludeSubZoneIds)
	if len(subZoneIds) == 0 && len(excludeSubZoneIds) == 0 {
		return ""
	}
	return fmt.Sprintf("is_exclude=%t,sub_zone_ids=%v,exclude_sub_zone_ids=%v",
		spec.IsExclude(), subZoneIds, excludeSubZoneIds)
}

// normalizeSubZoneIds 去掉空白项、排序并去重
func normalizeSubZoneIds(ids []string) []string {
	result := make([]string, 0, len(ids))
	for _, id := range ids {
		id = strings.TrimSpace(id)
		if id != "" {
			result = append(result, id)
		}
	}
	sort.Strings(result)
	return lo.Uniq(result)
}

func (param *RequestInputParam) ParamCheck() (err error) {
	param.NormalizeAffinities()
	if err = param.ValidateGroupsInSameLocation(); err != nil {
		return err
	}
	for _, a := range param.Details {
		for _, d := range a.StorageSpecs {
			if d.MaxSize > 0 && d.MinSize > d.MaxSize {
				return fmt.Errorf("min %d great thane min %d", d.MinSize, d.MaxSize)
			}
		}
		if !a.Spec.Cpu.Legal() {
			return fmt.Errorf("cpu参数不合法: min:%d,max:%d", a.Spec.Cpu.Min, a.Spec.Cpu.Max)
		}
		if !a.Spec.Mem.Legal() {
			return fmt.Errorf("mem参数不合法: min:%d,max:%d", a.Spec.Mem.Min, a.Spec.Mem.Max)
		}
		// 依赖园区/可用区归属的亲和性，即使 count=1（扩容场景）也要求 current_hosts 的 sub_zone 非空（拦截纯空白与直接调用 ParamCheck 的场景）
		if NeedZoneAffinity(a.Affinity) {
			for hostIdx, host := range a.CurrentHosts {
				if cmutil.IsEmpty(host.SubZone) {
					return fmt.Errorf("detail(%s).current_hosts[%d](bk_host_id=%d): sub_zone is empty when affinity='%s'",
						a.GroupMark, hostIdx, host.BkHostId, a.Affinity)
				}
			}
		}
		// 如果只是申请一个机器，则没有亲和性的必要
		if a.Count <= 1 {
			continue
		}
		switch a.Affinity {
		case SAME_SUBZONE, SAME_SUBZONE_CROSS_SWTICH:
			if a.LocationSpec.IsEmpty() {
				return fmt.Errorf("you need choose a city !!! ")
			}
			// 验证容忍度参数
			if a.Tolerance < 0 || a.Tolerance > 1 {
				return fmt.Errorf("tolerance must be between 0 and 1, got: %f", a.Tolerance)
			}
			// tolerance=0的特殊场景验证：必须跨机架，检查是否有足够的机架
			if a.Tolerance == 0 {
				totalMachines := a.Count + len(a.CurrentHosts)
				// 当tolerance=0时，每个机架最多只能有1台机器，所以需要至少totalMachines个机架
				if totalMachines > 1 {
					logger.Info("tolerance=0要求所有机器跨机架分布，总计需要%d个不同机架", totalMachines)
				}
			}
		case CROS_SUBZONE:
			if a.LocationSpec.IsEmpty() {
				return fmt.Errorf("you need choose a city !!! ")
			}
			if !a.LocationSpec.IsExclude() && (len(a.LocationSpec.SubZoneIds) > 0 &&
				len(a.LocationSpec.SubZoneIds) < 2) {
				return fmt.Errorf("because need cross sub-zone,you special subzones need more than 2 subzones")
			}
			// 验证容忍度参数
			if a.Tolerance < 0 || a.Tolerance > 1 {
				return fmt.Errorf("tolerance must be between 0 and 1, got: %f", a.Tolerance)
			}
			// tolerance=0的特殊场景验证：必须跨园区，检查是否有足够的园区
			if a.Tolerance == 0 {
				totalMachines := a.Count + len(a.CurrentHosts)
				// 当tolerance=0时，每个园区最多只能有1台机器，所以需要至少totalMachines个园区
				if !a.LocationSpec.IsExclude() && len(a.LocationSpec.SubZoneIds) > 0 &&
					len(a.LocationSpec.SubZoneIds) < totalMachines {
					return fmt.Errorf("tolerance=0 requires all machines in different subzones, "+
						"need at least %d subzones but only specified %d",
						totalMachines, len(a.LocationSpec.SubZoneIds))
				}
			}
		case CROSS_SUBZONE_STRONG:
			if a.LocationSpec.IsEmpty() {
				return fmt.Errorf("you need choose a city !!! ")
			}
			// 跨园区(强)需要至少3个园区
			if !a.LocationSpec.IsExclude() && len(a.LocationSpec.SubZoneIds) > 0 &&
				len(a.LocationSpec.SubZoneIds) < 3 {
				return fmt.Errorf("CROSS_SUBZONE_STRONG requires at least 3 subzones, but only specified %d",
					len(a.LocationSpec.SubZoneIds))
			}
		case CROSS_SUBZONE_WEAK:
			if a.LocationSpec.IsEmpty() {
				return fmt.Errorf("you need choose a city !!! ")
			}
			// 跨园区(弱)需要至少2个园区
			if !a.LocationSpec.IsExclude() && len(a.LocationSpec.SubZoneIds) > 0 &&
				len(a.LocationSpec.SubZoneIds) < 2 {
				return fmt.Errorf("CROSS_SUBZONE_WEAK requires at least 2 subzones, but only specified %d",
					len(a.LocationSpec.SubZoneIds))
			}
		case NONE:
			// NONE 只表示本条无额外亲和性约束，不能结束整单 ParamCheck。
			continue
		}
	}
	return nil
}

// ActionInfo 资源池写操作公共审计与事件信息
type ActionInfo struct {
	TaskId   string `json:"task_id"`
	BillId   string `json:"bill_id"`
	BillType string `json:"bill_type"`
	Operator string `json:"operator"`
	Event    string `json:"event"`
}

// RequestInputParam 请求接口参数
type RequestInputParam struct {
	ResourceType string         `json:"resource_type"` // 申请的资源用作的用途 Redis|MySQL|Proxy
	DryRun       bool           `json:"dry_run"`
	ForbizId     int            `json:"for_biz_id"`
	Details      []ObjectDetail `json:"details" binding:"required,gt=0,dive"`
	// 表示 details 需要保证每个请求的资源都在同一个园区：各分组 city 必须相同，
	// 若指定 sub_zone，则所有分组的 sub_zone 配置也必须相同，详见 ValidateGroupsInSameLocation
	GroupsInSameLocation bool `json:"groups_in_same_location"`
	ActionInfo
}

// GetAllAffinities 获取这批请求的所有亲和性的参数
func (param RequestInputParam) GetAllAffinities() (affinities []string) {
	for _, d := range param.Details {
		if !lo.Contains(affinities, d.Affinity) {
			affinities = append(affinities, d.Affinity)
		}
	}
	return affinities
}

// BuildMessage build apply message
func (param RequestInputParam) BuildMessage() (msg string) {
	var count int
	groupMap := make(map[string]int)
	groupCountMap := make(map[string]int)
	for _, d := range param.Details {
		groupMap[d.Affinity]++
		groupCountMap[d.Affinity] += d.Count
		count += d.Count
	}
	msg = fmt.Sprintf("\n此次申请分%d组申请%d个机器\n", len(param.Details), count)
	msg += fmt.Sprintf("申请的资源类型: %s\n", param.ResourceType)
	for affinity, count := range groupMap {
		msg += fmt.Sprintf("按照亲和性 [%s] 申请: %d组机器,总共机器数量: %d\n", affinity, count, groupCountMap[affinity])
	}
	return msg
}

// FormatOSNameFilter 格式化申请需求中的 OS 名称条件。
func FormatOSNameFilter(osNames []string, excludeOsName bool, hosts Hosts) string {
	var meaning string
	switch {
	case len(hosts) > 0:
		meaning = "指定主机，不按名称筛选"
	case len(osNames) == 0:
		meaning = "名单为空，不按名称筛选"
	case excludeOsName:
		meaning = "排除列表中的系统"
	default:
		meaning = "仅匹配列表中的系统"
	}
	return fmt.Sprintf("操作系统名称: %s（os_names: %q，exclude_os_name: %t）\n", meaning, osNames, excludeOsName)
}

// SpecialSubZoneIds get special subzone ids
func (param RequestInputParam) SpecialSubZoneIds() (specialZones []string, isExclude bool) {
	d := param.Details[0]
	return d.LocationSpec.SubZoneIds, d.LocationSpec.IsExclude()
}

// SortDetails 优先去匹配有明确需求的参数
func (param RequestInputParam) SortDetails() ([]ObjectDetail, error) {
	if len(param.Details) == 1 {
		return param.Details, nil
	}
	var dlts []ObjectDetail
	pq := NewPriorityQueue()
	for idx, dtlp := range param.Details {
		item := Item{
			Key:      strconv.Itoa(idx),
			Value:    dtlp,
			Priority: 0,
		}
		if len(dtlp.StorageSpecs) > 0 {
			item.Priority += int64(len(dtlp.StorageSpecs))
		}
		if !dtlp.LocationSpec.IsEmpty() {
			item.Priority++
			if !dtlp.LocationSpec.SubZoneIsEmpty() {
				item.Priority++
			}
		}
		if len(dtlp.DeviceClass) > 0 {
			item.Priority++
		}
		if dtlp.Count > 1 {
			item.Priority += int64(dtlp.Count)
		}
		if err := pq.Push(&item); err != nil {
			return nil, err
		}
	}

	// 预分配切片容量
	dlts = make([]ObjectDetail, 0, len(param.Details))
	for pq.Len() > 0 {
		item, err := pq.Pop()
		if err != nil {
			return nil, err
		}
		// 添加类型检查
		// nolint
		if objDetail, ok := item.Value.(ObjectDetail); ok {
			dlts = append(dlts, objDetail)
		} else {
			return nil, fmt.Errorf("invalid type in PriorityQueue: expected ObjectDetail, got %T", item.Value)
		}
	}
	return dlts, nil
}

// GetOperationInfo TODO
func (param RequestInputParam) GetOperationInfo(requestId, mode string,
	data []model.BatchGetTbDetailResult) model.TbRpOperationInfo {
	var count int
	var bkHostIds []int
	var ipList []string
	for _, v := range param.Details {
		count += v.Count
	}
	for _, group := range data {
		bkHostIds = append(bkHostIds, lo.Map(group.Data, func(d model.TbRpDetail, _ int) int {
			return d.BkHostID
		})...)
		ipList = append(ipList, lo.Map(group.Data, func(d model.TbRpDetail, _ int) string {
			return d.IP
		})...)
	}
	var desc string
	bkHostIdsBytes, err := json.Marshal(bkHostIds)
	if err != nil {
		desc += "failed to serialize bkhost ids"
		logger.Error("json marshal failed  %s", err.Error())
	}
	ipListBytes, err := json.Marshal(ipList)
	if err != nil {
		desc += "failed to serialize ipList"
		logger.Error("json marshal failed  %s", err.Error())
	}
	return model.TbRpOperationInfo{
		RequestID:     requestId,
		TotalCount:    count,
		OperationType: model.Consumed,
		BkHostIds:     bkHostIdsBytes,
		IpList:        ipListBytes,
		BillId:        param.BillId,
		BillType:      param.BillType,
		TaskId:        param.TaskId,
		Operator:      param.Operator,
		Status:        mode,
		CreateTime:    time.Now(),
		UpdateTime:    time.Now(),
		Description:   desc,
	}
}

// LockKey get lock key
func (param RequestInputParam) LockKey() string {
	if cmutil.IsEmpty(param.ResourceType) {
		return fmt.Sprintf("dbrms:lock:global")
	}
	return fmt.Sprintf("dbrms:lock:%s", model.NormalizeResourceType(param.ResourceType))
}

const (
	// SAME_SUBZONE_CROSS_SWTICH 同城同园区跨交换机跨机架
	SAME_SUBZONE_CROSS_SWTICH = "SAME_SUBZONE_CROSS_SWTICH"
	// SAME_SUBZONE 同城同园区
	SAME_SUBZONE = "SAME_SUBZONE"
	// CROS_SUBZONE 同城跨园区
	CROS_SUBZONE = "CROS_SUBZONE"
	// CROSS_SUBZONE_STRONG 跨园区(强)：至少3个园区，园区容忍度1/3，同一园区至少2机架，机架容忍度1/2
	CROSS_SUBZONE_STRONG = "CROSS_SUBZONE_STRONG"
	// CROSS_SUBZONE_WEAK 跨园区(弱)：至少2个园区，园区容忍度1/2，同一园区至少2机架，机架容忍度1/2
	CROSS_SUBZONE_WEAK = "CROSS_SUBZONE_WEAK"
	// MAJORITY_ELECTION_DISTRI 最少跨2个园区，园区内跨机架
	// 	1）不能超过ceil(n/2）的机器在同一个园区
	// 2）同一个机架上不能超过1个机器
	// 3）申请到的机器的园区分布要尽量平均（根据资源情况平均给到）
	MAJORITY_ELECTION_DISTRI = "MAJORITY_ELECTION_DISTRI"
	// MAX_EACH_ZONE_EQUAL 尽量每个zone分配数量相等
	MAX_EACH_ZONE_EQUAL = "MAX_EACH_ZONE_EQUAL"
	// CROSS_RACK 跨机架
	CROSS_RACK = "CROSS_RACK"
	// NONE 无亲和性
	NONE = "NONE"
)

// ObjectDetail 资源申请对象详情
// 反亲和性 目前只有一种选项,当campus是空的时候，则此值生效
// SAME_SUBZONE_CROSS_SWTICH: 同城同subzone跨交换机跨机架、
// SAME_SUBZONE: 同城同subzone
// CROS_SUBZONE：同城跨subzone
// NONE: 无需亲和性处理
type ObjectDetail struct {
	// 云区域id
	BkCloudId int `json:"bk_cloud_id"`
	// 主机id
	Hosts Hosts `json:"hosts"`
	// 资源组标记
	GroupMark string `json:"group_mark" binding:"required" `
	// 标签
	Labels []string `json:"labels"`
	// 通过机型规格 或者 资源规格描述来匹配资源
	// 这两个条件是 || 关系
	// 机器类型 "IT5.8XLARGE128" "SA3.2XLARGE32"
	DeviceClass []string `json:"device_class"`
	// 规格描述
	Spec         meta.Spec       `json:"spec"`
	StorageSpecs []meta.DiskSpec `json:"storage_spec"`
	// 地域区间
	LocationSpec meta.LocationSpec `json:"location_spec"`
	// 容忍度，表示每个园区最多不能超过总数total * tolerance 向上取整
	Tolerance float64 `json:"tolerance"`
	// 当前集群已经存在的资源，用于亲和性处理
	CurrentHosts []CurrentResource `json:"current_hosts"`
	// 亲和性
	Affinity string `json:"affinity"`
	// Windows,Linux
	OsType        string   `json:"os_type"`
	OsNames       []string `json:"os_names"`
	ExcludeOsName bool     `json:"exclude_os_name"`
	// 申请数量
	Count int `json:"count" binding:"required,min=1"`
}

// CurrentResource 当前集群已存在的资源信息，用于亲和性处理
type CurrentResource struct {
	BkHostId int    `json:"bk_host_id" binding:"required,gt=0,number"`
	SubZone  string `json:"sub_zone" binding:"required,min=1,max=40"`
	RackId   string `json:"rack_id" binding:"required,min=1,max=40"`
}

// Hosts bk hosts
type Hosts []Host

// GetBkHostIds get bk host ids
func (a Hosts) GetBkHostIds() []int {
	var bkHostIds []int
	for _, v := range a {
		bkHostIds = append(bkHostIds, v.BkHostId)
	}
	return bkHostIds
}

// Host bk host
type Host struct {
	BkHostId int    `json:"bk_host_id"`
	IP       string `json:"ip"`
}

// GetDiskMatchInfo 格式化当前分组的磁盘需求。
func (a *ObjectDetail) GetDiskMatchInfo() string {
	return FormatDiskMatchInfo(a.StorageSpecs)
}

// FormatDiskMatchInfo 每条磁盘需求独占一行，只显示已配置的类型和容量。
func FormatDiskMatchInfo(specs []meta.DiskSpec) string {
	var b strings.Builder
	for _, spec := range specs {
		mountPoint := spec.MountPoint
		if cmutil.IsEmpty(mountPoint) {
			mountPoint = "未指定挂载点"
		}
		fmt.Fprintf(&b, "磁盘: %s", mountPoint)
		var conditions []string
		if cmutil.IsNotEmpty(spec.DiskType) {
			conditions = append(conditions, "类型: "+spec.DiskType)
		}
		switch {
		case spec.MinSize > 0 && spec.MaxSize > 0:
			conditions = append(conditions, fmt.Sprintf("容量: %d ~ %d GB", spec.MinSize, spec.MaxSize))
		case spec.MaxSize > 0:
			conditions = append(conditions, fmt.Sprintf("容量: ≤ %d GB", spec.MaxSize))
		case spec.MinSize > 0:
			conditions = append(conditions, fmt.Sprintf("容量: ≥ %d GB", spec.MinSize))
		}
		if len(conditions) > 0 {
			fmt.Fprintf(&b, "（%s）", strings.Join(conditions, "；"))
		}
		b.WriteByte('\n')
	}
	return b.String()
}

// GetMessage return apply failed message
func (a *ObjectDetail) GetMessage() (message string) {
	message += fmt.Sprintf("分组: %s\n", a.GroupMark)
	if len(a.DeviceClass) > 0 {
		message += fmt.Sprintf("机型: %v\n", a.DeviceClass)
	}
	if len(a.Labels) > 0 {
		message += fmt.Sprintf("标签: %v\n", a.Labels)
	} else {
		message += "标签: 无\n"
	}
	if a.Spec.NotEmpty() {
		if a.Spec.Cpu.IsNotEmpty() {
			message += fmt.Sprintf("CPU: %d ~ %d 核\n", a.Spec.Cpu.Min, a.Spec.Cpu.Max)
		}
		if a.Spec.Mem.IsNotEmpty() {
			message += fmt.Sprintf("内存: %d ~ %d MB\n", a.Spec.Mem.Min, a.Spec.Mem.Max)
		}
	}
	// disk info
	message += a.GetDiskMatchInfo()
	if cmutil.IsNotEmpty(a.OsType) {
		message += fmt.Sprintf("操作系统类型: %s\n", a.OsType)
	}
	message += FormatOSNameFilter(a.OsNames, a.ExcludeOsName, a.Hosts)
	if !a.LocationSpec.IsEmpty() {
		message += fmt.Sprintf("城市: %s\n", a.LocationSpec.City)
		if len(a.LocationSpec.SubZoneIds) > 0 {
			if a.LocationSpec.IsExclude() {
				message += fmt.Sprintf("排除园区: %v\n", translateSubzoneIdToName(a.LocationSpec.SubZoneIds))
			} else {
				message += fmt.Sprintf("园区: %v\n", translateSubzoneIdToName(a.LocationSpec.SubZoneIds))
			}
		}
	}
	switch a.Affinity {
	case NONE:
		message += "资源亲和性: NONE\n"
	case CROS_SUBZONE:
		message += "资源亲和性: 同城跨园区\n"
		if a.Tolerance >= 0 {
			if a.Tolerance == 0 {
				message += "容忍度: 0 (所有机器必须跨园区)\n"
			} else {
				message += fmt.Sprintf("容忍度: %.2f (每个园区最多不超过总数的%.1f%%)\n", a.Tolerance, a.Tolerance*100)
			}
		}
		if len(a.CurrentHosts) > 0 {
			message += fmt.Sprintf("当前集群已有机器数: %d\n", len(a.CurrentHosts))
		}
	case SAME_SUBZONE:
		message += "资源亲和性: 同城同园区\n"
		if a.Tolerance >= 0 {
			if a.Tolerance == 0 {
				message += "容忍度: 0 (所有机器必须跨机架)\n"
			} else {
				message += fmt.Sprintf("容忍度: %.2f (每个机架最多不超过总数的%.1f%%)\n", a.Tolerance, a.Tolerance*100)
			}
		}
		if len(a.CurrentHosts) > 0 {
			message += fmt.Sprintf("当前集群已有机器数: %d\n", len(a.CurrentHosts))
		}
	case SAME_SUBZONE_CROSS_SWTICH:
		message += "资源亲和性: 同城同园区 跨交换机跨机架\n"
		if a.Tolerance >= 0 {
			if a.Tolerance == 0 {
				message += "容忍度: 0 (所有机器必须跨机架)\n"
			} else {
				message += fmt.Sprintf("容忍度: %.2f (每个机架最多不超过总数的%.1f%%)\n", a.Tolerance, a.Tolerance*100)
			}
		}
		if len(a.CurrentHosts) > 0 {
			message += fmt.Sprintf("当前集群已有机器数: %d\n", len(a.CurrentHosts))
		}
	case CROSS_SUBZONE_STRONG:
		message += "资源亲和性: 跨园区(强)\n"
		message += "要求: 至少3个园区，园区容忍度1/3，同一园区至少2机架，机架容忍度1/2\n"
		if len(a.CurrentHosts) > 0 {
			message += fmt.Sprintf("当前集群已有机器数: %d\n", len(a.CurrentHosts))
		}
	case CROSS_SUBZONE_WEAK:
		message += "资源亲和性: 跨园区(弱)\n"
		message += "要求: 至少2个园区，园区容忍度1/2，同一园区至少2机架，机架容忍度1/2\n"
		if len(a.CurrentHosts) > 0 {
			message += fmt.Sprintf("当前集群已有机器数: %d\n", len(a.CurrentHosts))
		}
	}
	message += fmt.Sprintf("申请数量: %d 台\n", a.Count)
	return message
}

// translateSubzoneIdToName 将subzoneId 转换为subzoneName
func translateSubzoneIdToName(subzoneIds []string) string {
	subzoneNames := make([]string, 0, len(subzoneIds))
	for _, subzoneId := range subzoneIds {
		subzoneName, ok := model.SubzoneIdMap[subzoneId]
		if !ok {
			subzoneNames = append(subzoneNames, subzoneId)
		} else {
			subzoneNames = append(subzoneNames, subzoneName)
		}
	}
	return strings.Join(subzoneNames, ",")
}
