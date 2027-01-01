/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package manage

import (
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"dbm-services/common/db-resource/internal/config"
	"dbm-services/common/db-resource/internal/model"
	"dbm-services/common/db-resource/internal/svr/apply"
	"dbm-services/common/db-resource/internal/svr/bk"
	"dbm-services/common/db-resource/internal/svr/task"
	"dbm-services/common/db-resource/internal/svr/yunti"
	"dbm-services/common/db-resource/internal/util"
	"dbm-services/common/go-pubpkg/cc.v3"
	"dbm-services/common/go-pubpkg/errno"
	"dbm-services/common/go-pubpkg/logger"

	rf "github.com/gin-gonic/gin"
	"github.com/samber/lo"
)

// ImportMachParam 资源导入请求参数
type ImportMachParam struct {
	// ForBizs 业务标签,表示这个资源将来给ForBizs这个业务使用
	ForBiz  int        `json:"for_biz"`
	RsType  string     `json:"resource_type"`
	BkBizId int        `json:"bk_biz_id"  binding:"number"`
	Hosts   []HostBase `json:"hosts" binding:"gt=0,dive,required"`
	Labels  []string   `json:"labels"`
	apply.ActionInfo
}

// HostBase 主机基本请求参数
type HostBase struct {
	Ip        string `json:"ip"  binding:"required,ip"`
	HostId    int    `json:"host_id" binding:"required"`
	BkCloudId int    `json:"bk_cloud_id"`
}

// getIps 从参数中获取ipList
func (p ImportMachParam) getIps() []string {
	return lo.FilterMap(p.Hosts, func(item HostBase, _ int) (string, bool) {
		return item.Ip, lo.IsNotEmpty(item.Ip)
	})
}

func (p ImportMachParam) getIpsByCloudId() (ipMap map[int][]string) {
	ipMap = make(map[int][]string)
	for _, v := range p.Hosts {
		if lo.IsNotEmpty(v.Ip) {
			ipMap[v.BkCloudId] = append(ipMap[v.BkCloudId], v.Ip)
		}
	}
	return
}

// existCheck 导入前存在性检查
func (p *ImportMachParam) existCheck() (err error) {
	var alreadyExistRs []model.TbRpDetail
	ipmap := p.getIpsByCloudId()
	for cloudId, ips := range ipmap {
		err = model.DB.Self.Table(model.TbRpDetailName()).Where("bk_cloud_id = ? and ip in (?)", cloudId, ips).
			Scan(&alreadyExistRs).Error
		if err != nil {
			return errno.ErrDBQuery.Add(err.Error())
		}
		if len(alreadyExistRs) > 0 {
			errMsg := "already exist:\n "
			for _, r := range alreadyExistRs {
				errMsg += fmt.Sprintf(" bk_cloud_id:%d,ip:%s \n", r.BkCloudID, r.IP)
			}
			return fmt.Errorf("%s", errMsg)
		}
	}
	return nil
}

// Import 导入主机资源
func (c *MachineResourceHandler) Import(r *rf.Context) {
	var input ImportMachParam
	requestID := r.GetString("request_id")
	if err := c.Prepare(r, &input); err != nil {
		logger.Error("Import prepare failed, request_id=%s, err=%s", requestID, err.Error())
		return
	}
	hosts := input.getIps()
	logger.Info("Import start, request_id=%s, bk_biz_id=%d, for_biz=%d, rs_type=%s, bill_id=%s, operator=%s, hosts=%v",
		requestID, input.BkBizId, input.ForBiz, input.RsType, input.BillId, input.Operator, hosts)
	if err := input.existCheck(); err != nil {
		logger.Error("Import exist check failed, request_id=%s, bk_biz_id=%d, hosts=%v, err=%s",
			requestID, input.BkBizId, hosts, err.Error())
		c.SendResponse(r, errno.RepeatedIpExistSystem.Add(err.Error()), err.Error())
		return
	}
	resp, err := DoImport(input, requestID)
	if err != nil {
		logger.Error("Import failed, request_id=%s, bk_biz_id=%d, hosts=%v, err=%s",
			requestID, input.BkBizId, hosts, err.Error())
		c.SendResponse(r, err, err.Error())
		return
	}
	if len(resp.NotFoundInCCHosts) == len(input.Hosts) {
		logger.Error("Import cmdb miss all hosts, request_id=%s, bk_biz_id=%d, hosts=%v, not_found=%v",
			requestID, input.BkBizId, hosts, resp.NotFoundInCCHosts)
		c.SendResponse(r, fmt.Errorf("all machines failed to query cmdb information"), resp)
		return
	}
	logger.Info("Import done, request_id=%s, bk_biz_id=%d, hosts=%v, not_found=%v, disk_failed=%v",
		requestID, input.BkBizId, hosts, resp.NotFoundInCCHosts, lo.Keys(resp.SearchDiskErrInfo))
	c.SendResponse(r, err, resp)
}

// ImportHostResp 导入主机参数
type ImportHostResp struct {
	GetDiskInfoJobErrMsg string            `json:"get_disk_job_errmsg"`
	SearchDiskErrInfo    map[string]string `json:"search_disk_err_info"`
	NotFoundInCCHosts    []string          `json:"not_found_in_cc_hosts"`
}

func (p ImportMachParam) transParamToBytes() (labelJson json.RawMessage, err error) {
	return marshalLabels(p.Labels)
}

// marshalLabels TODO
func marshalLabels(labels []string) (json.RawMessage, error) {
	if len(labels) == 0 {
		return []byte("[]"), nil
	}
	labelJson, err := json.Marshal(labels)
	if err != nil {
		logger.Error(fmt.Sprintf("Conversion LabelToJsonStr Failed,Error:%s", err.Error()))
		return []byte("[]"), err
	}
	return labelJson, err
}

func (p ImportMachParam) getJobIpList() (ipList []bk.IPList) {
	return lo.Map(p.Hosts, func(host HostBase, _ int) bk.IPList {
		return bk.IPList{
			IP:        host.Ip,
			BkCloudID: host.BkCloudId,
		}
	})
}

// DoImport do import
func DoImport(param ImportMachParam, requestId string) (resp *ImportHostResp, err error) {
	var ccHostsInfo []*cc.Host
	var diskResp bk.GetDiskResp
	var notFoundHosts []string
	var bkHostIds []int
	var elems []model.TbRpDetail
	resp = &ImportHostResp{}
	targetHosts := lo.Uniq(param.getIps())
	if len(targetHosts) == 0 {
		return resp, nil
	}
	ccHostsInfo, notFoundHosts, err = bk.BatchQueryHostsInfo(param.BkBizId, targetHosts)
	if err != nil {
		logger.Error("query cc info from cmdb failed %s", err.Error())
		resp.GetDiskInfoJobErrMsg = err.Error()
		return resp, err
	}
	if len(notFoundHosts) >= len(param.Hosts) {
		return resp, fmt.Errorf("all hosts cannot query any information in cmdb~")
	}
	hostOsMap := lo.SliceToMap(ccHostsInfo, func(item *cc.Host) (string, string) {
		return item.InnerIP, model.ConvertOsTypeToHuman(item.BkOsType)
	})
	diskResp, err = bk.GetDiskInfo(param.getJobIpList(), param.BkBizId, hostOsMap)
	if err != nil {
		logger.Error("get disk info failed %s", err.Error())
		return resp, fmt.Errorf("execute job get disk info failed %w", err)
	}
	resp.SearchDiskErrInfo = diskResp.IpFailedLogMap
	resp.NotFoundInCCHosts = notFoundHosts
	if err = maybeCheckExt3DataDisk(diskResp.IpLogContentMap); err != nil {
		logger.Error("ext3 data disk check failed: %s", err.Error())
		return resp, err
	}
	labelJson, err := param.transParamToBytes()
	if err != nil {
		return resp, err
	}
	hostsMap := lo.SliceToMap(targetHosts, func(item string) (string, struct{}) { return item, struct{}{} })
	for _, emptyhost := range notFoundHosts {
		delete(hostsMap, emptyhost)
	}
	var cvmInfoMap map[string]yunti.InstanceDetail
	if config.AppConfig.Yunti.IsNotEmpty() {
		logger.Info("try to get machine info from yunti")
		var verr error
		cvmInfoMap, verr = getCvmMachDetailInfo(buildCvmMachList(ccHostsInfo))
		if verr != nil {
			logger.Warn("query cvm info failed %s", verr.Error())
		}
	}
	for _, h := range ccHostsInfo {
		delete(hostsMap, h.InnerIP)
		el := param.transHostInfoToDbModule(h, h.BkCloudId, labelJson)
		bkHostIds = append(bkHostIds, h.BKHostId)
		diskDetails := []yunti.CvmDataDisk{}
		if v, ok := cvmInfoMap[h.InnerIP]; ok {
			el.DramCap = v.Memory * 1000
			for _, disk := range v.DatadiskList {
				logger.Info("get disk info from yunti %v", disk.DiskId)
			}
			diskDetails = v.DatadiskList
		}
		el.SetMore(h.InnerIP, diskResp.IpLogContentMap, diskDetails)
		elems = append(elems, el)
	}
	if err = model.DB.Self.Table(model.TbRpDetailName()).Create(elems).Error; err != nil {
		logger.Error("failed to save resource: %s", err.Error())
		return resp, err
	}
	model.RecordTbRpEvents(elems, param.Event, param.BillId)
	task.SyncRsGseAgentStatusChan <- bkHostIds
	return resp, err
}

// getCvmMachDetailInfo 获取cvm的相关的信息
func getCvmMachDetailInfo(ipList []string) (cvmInfoMap map[string]yunti.InstanceDetail, err error) {
	cvmInfoMap = make(map[string]yunti.InstanceDetail)
	if len(ipList) == 0 {
		return cvmInfoMap, nil
	}
	resp, err := config.AppConfig.Yunti.QueryCVMInstances(ipList)
	if err != nil {
		return cvmInfoMap, err
	}

	logger.Info("get total  %d machines by yunti", resp.Result.Total)
	return lo.SliceToMap(resp.Result.Data, func(item yunti.InstanceDetail) (string, yunti.InstanceDetail) {
		return item.LanIp, item
	}), nil
}

// buildCvmMachList 判断主机是否是cvm
func buildCvmMachList(hosts []*cc.Host) []string {
	var machIpList []string
	for _, host := range hosts {
		machIpList = append(machIpList, host.InnerIP)
	}
	return machIpList
}

// QueryCvmDetailParam 查询云梯CVM详情请求参数
type QueryCvmDetailParam struct {
	Ips []string `json:"ips" binding:"required,gt=0,dive,ip"`
}

// QueryCvmDetail 按 IP 列表查询云梯 CVM 详情
func (c *MachineResourceHandler) QueryCvmDetail(r *rf.Context) {
	var input QueryCvmDetailParam
	if err := c.Prepare(r, &input); err != nil {
		logger.Error("Prepare Error %s", err.Error())
		return
	}
	if !config.AppConfig.Yunti.IsNotEmpty() {
		err := fmt.Errorf("yunti config is empty, cvm detail api is unavailable")
		logger.Error(err.Error())
		c.SendResponse(r, err, nil)
		return
	}
	cvmInfoMap, err := getCvmMachDetailInfo(lo.Uniq(input.Ips))
	if err != nil {
		logger.Error("query cvm detail failed: %s", err.Error())
		c.SendResponse(r, err, nil)
		return
	}
	c.SendResponse(r, nil, cvmInfoMap)
}

// transHostInfoToDbModule 获取的到的主机信息赋值给db model
func (p ImportMachParam) transHostInfoToDbModule(h *cc.Host, bkCloudId int, label []byte) model.TbRpDetail {
	return buildTbRpItem(h, p.ForBiz, p.BkBizId, bkCloudId, p.RsType, label, p.Operator)
}

// tlinux12OsName 低版本 tlinux 系统名，命中后需要把公共资源中转到 TransBizId
const tlinux12OsName = "tlinux-1.2"
const tlinux32OsName = "tlinux-3.2"

func buildTbRpItem(h *cc.Host, forBizId, bkbizId, bkCloudId int, rsType string, label []byte,
	operator string) model.TbRpDetail {
	osType := h.BkOsType
	if lo.IsEmpty(osType) {
		osType = bk.OsLinux
	}
	cleanOsName := util.CleanOsName(h.OSName)
	normalizedRsType := dealEmptyRs(rsType)
	dedicatedBiz := resolveDedicatedBiz(forBizId, cleanOsName, normalizedRsType)
	return model.TbRpDetail{
		DedicatedBiz:          dedicatedBiz,
		RsType:                normalizedRsType,
		BkCloudID:             bkCloudId,
		BkBizId:               bkbizId,
		AssetID:               h.AssetID,
		BkSvrOwnerAssetID:     h.BkSvrOwnerAssetID,
		BkHostID:              h.BKHostId,
		IP:                    h.InnerIP,
		Labels:                label,
		DeviceClass:           h.DeviceClass,
		DramCap:               h.BkMem,
		CPUNum:                h.BkCpu,
		City:                  h.IdcCityName,
		CityID:                h.IdcCityId,
		SubZone:               h.SZone,
		SubZoneID:             h.SZoneID,
		IDCName:               h.IDC,
		IDCID:                 h.IDCID,
		BkCloudRegion:         h.BkCloudRegion,
		BkCloudZone:           h.BkCloudZone,
		BkCloudInstID:         h.BkCloudInstID,
		RackID:                util.CleanStr(h.Equipment),
		SvrTypeName:           h.SvrTypeName,
		Status:                model.Unused,
		NetDeviceID:           util.TransInnerSwitchIpAsNetDeviceId(h.InnerSwitchIp),
		StorageDevice:         []byte("{}"),
		TotalStorageCap:       h.BkDisk,
		BkAgentId:             h.BkAgentId,
		AgentStatusCode:       bk.GseAlive,
		AgentStatusUpdateTime: time.Now(),
		OsType:                model.ConvertOsTypeToHuman(osType),
		OsBit:                 h.BkOsBit,
		OsVersion:             h.BkOsVersion,
		OsName:                cleanOsName,
		OsNameOrigin:          h.OSName,
		Operator:              operator,
		UpdateTime:            time.Now(),
		CreateTime:            time.Now(),
	}
}

// resolveDedicatedBiz 解析最终落库的专属业务ID
// 规则：当机器为公共资源(forBizId == PUBLIC_RESOURCE_BIZ)、操作系统为 tlinux-1.2，
// 且资源类型属于 PUBLIC 或 mysql 时，将专属业务ID替换为配置的中转业务ID(TransBizId)，
// 避免低版本系统污染默认的公共资源池。其余场景保持原 forBizId 不变。
func resolveDedicatedBiz(forBizId int, cleanOsName, normalizedRsType string) int {
	if forBizId != model.PUBLIC_RESOURCE_BIZ {
		return forBizId
	}
	if cleanOsName != tlinux12OsName && cleanOsName != tlinux32OsName {
		return forBizId
	}
	if normalizedRsType != model.RESOURCE_TYPE_PUBLIC && normalizedRsType != model.RESOURCE_TYPE_MYSQL {
		return forBizId
	}
	transBizId := config.AppConfig.TransBizId
	if transBizId <= 0 {
		return forBizId
	}
	logger.Info("redirect public resource to trans biz, os_name=%s rs_type=%s trans_biz_id=%d",
		cleanOsName, normalizedRsType, transBizId)
	return transBizId
}

func dealEmptyRs(rsType string) string {
	if lo.IsEmpty(rsType) {
		return model.RESOURCE_TYPE_PUBLIC
	}
	return model.NormalizeResourceType(rsType)
}

// ImportMachineWithDiffInfoParam 导入主机信息
type ImportMachineWithDiffInfoParam struct {
	Hosts []HostInfo `json:"hosts" binding:"required,dive,required"`
	apply.ActionInfo
}

// HostInfo 主机信息
type HostInfo struct {
	Ip        string `json:"ip"  binding:"required,ip"`
	HostId    int    `json:"host_id" binding:"required"`
	BkBizId   int    `json:"bk_biz_id"  binding:"required,number"`
	BkCloudId int    `json:"bk_cloud_id"`
	// 机器导入的专属业务id
	ForBiz int    `json:"for_biz"`
	RsType string `json:"resource_type"`
	// 机器所在业务的 bk_biz_id
	Labels []string `json:"labels"`
}

// ImportMachineWithDiffInfo 导入主机信息
// nolint
func (c *MachineResourceHandler) ImportMachineWithDiffInfo(r *rf.Context) {
	var input ImportMachineWithDiffInfoParam
	if err := c.Prepare(r, &input); err != nil {
		logger.Error(fmt.Sprintf("Prepare Error %s", err.Error()))
		return
	}
	hostMap := make(map[int]HostInfo)
	hostsGroupbyBkBizId := make(map[int][]HostInfo)
	for _, v := range input.Hosts {
		hostMap[v.HostId] = v
		hostsGroupbyBkBizId[v.BkBizId] = append(hostsGroupbyBkBizId[v.BkBizId], v)
	}
	var elems []model.TbRpDetail
	var bkHostIds []int
	for bkBizId, hostList := range hostsGroupbyBkBizId {
		var ccHostsInfo []*cc.Host
		var diskResp bk.GetDiskResp
		var notFoundHosts []string
		var err error
		targetHosts := getIpList(hostList)
		ccHostsInfo, notFoundHosts, err = bk.BatchQueryHostsInfo(bkBizId, targetHosts)
		if err != nil {
			logger.Error("query cc info from cmdb failed %s", err.Error())
			c.SendResponse(r, err, err)
			return
		}
		hostOsMap := lo.SliceToMap(ccHostsInfo, func(item *cc.Host) (string, string) {
			return item.InnerIP, model.ConvertOsTypeToHuman(item.BkOsType)
		})

		diskResp, err = bk.GetDiskInfo(buildJobIpList(hostList), bkBizId, hostOsMap)
		if err != nil {
			logger.Error("get disk info failed %s", err.Error())
			c.SendResponse(r, err, err)
			return
		}
		if err = maybeCheckExt3DataDisk(diskResp.IpLogContentMap); err != nil {
			logger.Error("ext3 data disk check failed: %s", err.Error())
			c.SendResponse(r, err, err.Error())
			return
		}
		hostsMap := lo.SliceToMap(targetHosts, func(item string) (string, struct{}) { return item, struct{}{} })
		for _, emptyHost := range notFoundHosts {
			delete(hostsMap, emptyHost)
		}
		var cvmInfoMap map[string]yunti.InstanceDetail
		if config.AppConfig.Yunti.IsNotEmpty() {
			logger.Info("try to get machine info from yunti")
			cvmInfoMap, err = getCvmMachDetailInfo(buildCvmMachList(ccHostsInfo))
			if err != nil {
				logger.Warn("query cvm info failed %s", err.Error())
			}
		}
		for _, h := range ccHostsInfo {
			delete(hostsMap, h.InnerIP)
			hostInfo, ok := hostMap[h.BKHostId]
			if !ok {
				logger.Error("host not found in input hosts %s", h.InnerIP)
				continue
			}
			jsonRaw, err := marshalLabels(hostInfo.Labels)
			if err != nil {
				logger.Error("marshal labels failed %s", err.Error())
				c.SendResponse(r, err, err)
				return
			}
			el := buildTbRpItem(h, hostInfo.ForBiz, hostInfo.BkBizId, hostInfo.BkCloudId, hostInfo.RsType, jsonRaw,
				input.Operator)
			bkHostIds = append(bkHostIds, h.BKHostId)
			diskDetailInfo := []yunti.CvmDataDisk{}
			if v, ok := cvmInfoMap[h.InnerIP]; ok {
				el.DramCap = v.Memory * 1000
				diskDetailInfo = v.DatadiskList
			}
			el.SetMore(h.InnerIP, diskResp.IpLogContentMap, diskDetailInfo)
			elems = append(elems, el)
		}
	}
	if err := model.DB.Self.Table(model.TbRpDetailName()).Create(elems).Error; err != nil {
		c.SendResponse(r, err, err)
		return
	}
	model.RecordTbRpEvents(elems, input.Event, input.BillId)
	task.SyncRsGseAgentStatusChan <- bkHostIds
	c.SendResponse(r, nil, "success")
}

// maybeCheckExt3DataDisk 按配置决定是否执行 ext3 数据盘检查
func maybeCheckExt3DataDisk(diskMap map[string]*bk.ShellResCollection) error {
	if !config.AppConfig.CheckExt3DataDisk {
		logger.Info("skip ext3 data disk check because checkExt3DataDisk is disabled")
		return nil
	}
	return checkExt3DataDisk(diskMap)
}

// checkExt3DataDisk 检查数据盘是否为 ext3：忽略根盘 "/"，其余挂载点（/data、/data1、/data2 等）
// 若 file_type 大小写不敏感等于 ext3 则整批失败。主机未采到磁盘信息不拦截。
func checkExt3DataDisk(diskMap map[string]*bk.ShellResCollection) error {
	if len(diskMap) == 0 {
		return nil
	}
	var violations []string
	for ip, shellRes := range diskMap {
		if shellRes == nil {
			continue
		}
		for _, disk := range shellRes.Disk {
			if disk.MountPoint == "/" {
				continue
			}
			if strings.EqualFold(disk.FileType, "ext3") {
				violations = append(violations,
					fmt.Sprintf("IP[%s] 挂载点[%s] 文件系统[%s]", ip, disk.MountPoint, disk.FileType))
			}
		}
	}
	if len(violations) == 0 {
		return nil
	}
	return fmt.Errorf(
		"导入失败：禁止数据盘使用 ext3 文件系统，本批机器均未入库，请将数据盘格式化为 ext4/xfs 后重试。违规详情：%s",
		strings.Join(violations, "；"),
	)
}

func getIpList(ss []HostInfo) (ips []string) {
	for _, v := range ss {
		ips = append(ips, v.Ip)
	}
	return
}
func buildJobIpList(ss []HostInfo) (ipList []bk.IPList) {
	for _, v := range ss {
		ipList = append(ipList, bk.IPList{
			IP:        v.Ip,
			BkCloudID: v.BkCloudId,
		})
	}
	return
}

// RefreshDiskInfoParam 刷新磁盘信息参数
type RefreshDiskInfoParam struct {
	DeviceClass string `json:"device_class"`
}

// RefreshDiskInfo 刷新所有资源的磁盘信息
func (c *MachineResourceHandler) RefreshDiskInfo(r *rf.Context) {
	var input RefreshDiskInfoParam
	if err := c.Prepare(r, &input); err != nil {
		logger.Error("prepare failed %s", err.Error())
		return
	}

	var rsList []model.TbRpDetail
	var err error
	if input.DeviceClass == "" {
		err = model.DB.Self.Table(model.TbRpDetailName()).Find(&rsList).Error
	} else {
		err = model.DB.Self.Table(model.TbRpDetailName()).Where("device_class = ?", input.DeviceClass).Find(&rsList).Error
	}
	if err != nil {
		logger.Error("查询资源记录失败: %s", err.Error())
		c.SendResponse(r, err, err.Error())
		return
	}

	if len(rsList) == 0 {
		logger.Info("没有找到需要刷新的资源记录")
		c.SendResponse(r, nil, "没有找到需要刷新的资源记录")
		return
	}

	// 按业务ID分组处理资源
	bizMap := lo.GroupBy(rsList, func(item model.TbRpDetail) int {
		return item.BkBizId
	})

	successCount, failedCount, errorMessages := refreshDiskInfoByBiz(bizMap)

	// 返回刷新结果
	result := buildRefreshResult(successCount, failedCount, len(rsList), errorMessages)

	logger.Info("磁盘信息刷新完成: 成功 %d 台, 失败 %d 台, 总计 %d 台", successCount, failedCount, len(rsList))

	c.SendResponse(r, nil, result)
}

// refreshDiskInfoByBiz 按业务分组刷新磁盘信息
func refreshDiskInfoByBiz(bizMap map[int][]model.TbRpDetail) (int, int, []string) {
	var successCount, failedCount int
	var errorMessages []string

	for bizId, bizRsList := range bizMap {
		logger.Info("开始刷新业务 %d 的磁盘信息, 共 %d 台主机", bizId, len(bizRsList))

		// 构建主机列表和OS映射
		ipList, hostOsMap := buildHostListAndOsMap(bizRsList)

		// 获取磁盘信息
		diskResp, err := bk.GetDiskInfo(ipList, bizId, hostOsMap)
		if err != nil {
			errMsg := fmt.Sprintf("业务 %d 获取磁盘信息失败: %s", bizId, err.Error())
			logger.Error(errMsg)
			errorMessages = append(errorMessages, errMsg)
			failedCount += len(bizRsList)
			continue
		}

		// 获取云主机详细信息
		cvmInfoMap := getCvmInfoForBiz(bizRsList, bizId)

		// 更新主机磁盘信息
		bizSuccessCount, bizFailedCount, bizErrors := updateHostsDiskInfo(bizRsList, diskResp, cvmInfoMap)
		successCount += bizSuccessCount
		failedCount += bizFailedCount
		errorMessages = append(errorMessages, bizErrors...)

		// 记录失败的主机信息
		for ip, errMsg := range diskResp.IpFailedLogMap {
			logger.Warn("主机 %s 磁盘信息获取失败: %s", ip, errMsg)
		}
	}

	return successCount, failedCount, errorMessages
}

// buildHostListAndOsMap 构建主机列表和操作系统映射
func buildHostListAndOsMap(bizRsList []model.TbRpDetail) ([]bk.IPList, map[string]string) {
	var ipList []bk.IPList
	hostOsMap := make(map[string]string)

	for _, rs := range bizRsList {
		ipList = append(ipList, bk.IPList{
			IP:        rs.IP,
			BkCloudID: rs.BkCloudID,
		})
		hostOsMap[rs.IP] = rs.OsType
	}

	return ipList, hostOsMap
}

// getCvmInfoForBiz 获取业务的云主机信息
func getCvmInfoForBiz(bizRsList []model.TbRpDetail, bizId int) map[string]yunti.InstanceDetail {
	var cvmInfoMap map[string]yunti.InstanceDetail

	if config.AppConfig.Yunti.IsNotEmpty() {
		logger.Info("尝试从云平台获取业务 %d 的主机信息", bizId)
		var ipStringList []string
		for _, rs := range bizRsList {
			ipStringList = append(ipStringList, rs.IP)
		}

		var err error
		cvmInfoMap, err = getCvmMachDetailInfo(ipStringList)
		if err != nil {
			logger.Warn("查询业务 %d 云主机信息失败: %s", bizId, err.Error())
		}
	}

	return cvmInfoMap
}

// updateHostsDiskInfo 更新主机磁盘信息
func updateHostsDiskInfo(bizRsList []model.TbRpDetail, diskResp bk.GetDiskResp,
	cvmInfoMap map[string]yunti.InstanceDetail) (int, int, []string) {
	var successCount, failedCount int
	var errorMessages []string

	for _, rs := range bizRsList {
		// 获取云主机磁盘详细信息
		diskDetails := []yunti.CvmDataDisk{}
		if v, ok := cvmInfoMap[rs.IP]; ok {
			// 如果内存信息为空，使用云平台的内存信息
			if rs.DramCap <= 0 {
				rs.DramCap = v.Memory * 1000
			}
			diskDetails = v.DatadiskList
			for _, disk := range v.DatadiskList {
				logger.Info("从云平台获取 %s 的磁盘信息: %v", rs.IP, disk.DiskId)
			}
		}

		// 设置磁盘和云主机信息
		rs.SetMore(rs.IP, diskResp.IpLogContentMap, diskDetails)

		// 更新数据库记录
		if err := model.DB.Self.Table(model.TbRpDetailName()).Where("id = ?", rs.ID).Updates(&rs).Error; err != nil {
			errMsg := fmt.Sprintf("更新主机 %s 磁盘信息失败: %s", rs.IP, err.Error())
			logger.Error(errMsg)
			errorMessages = append(errorMessages, errMsg)
			failedCount++
		} else {
			logger.Info("成功更新主机 %s 的磁盘信息", rs.IP)
			successCount++
		}
	}

	return successCount, failedCount, errorMessages
}

// buildRefreshResult 构建刷新结果
func buildRefreshResult(successCount, failedCount, totalCount int, errorMessages []string) map[string]interface{} {
	result := map[string]interface{}{
		"success_count": successCount,
		"failed_count":  failedCount,
		"total_count":   totalCount,
	}

	if len(errorMessages) > 0 {
		result["errors"] = errorMessages
	}

	return result
}
