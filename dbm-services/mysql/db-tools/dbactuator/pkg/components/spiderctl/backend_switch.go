/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package spiderctl

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"path"
	"regexp"
	"strings"
	"time"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/common/go-pubpkg/mysqlcomm"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components"
	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
)

// SpiderClusterBackendSwitchComp TODO
type SpiderClusterBackendSwitchComp struct {
	GeneralParam *components.GeneralParam   `json:"general"`
	Params       *SpiderRemotedbSwitchParam `json:"extend"`
	runtimeCtx
}
type runtimeCtx struct {
	CutOverCtx
	realSwitchSvrPairs []SvrPairs
	slavesConn         map[IPPORT]*native.DbWorker
	mastersConn        map[IPPORT]*native.DbWorker
	newMastersConn     map[IPPORT]*native.DbWorker
	newSlavesConn      map[IPPORT]*native.DbWorker
}

// SpiderRemotedbSwitchParam TODO
type SpiderRemotedbSwitchParam struct {
	Host string `json:"host" validate:"required,ip"`
	Port int    `json:"port" validate:"required,lt=65536,gte=3306"`
	// 主从延迟检查
	SlaveDelayCheck bool `json:"slave_delay_check"`
	// 客户端连接检查
	ClientConnCheck bool `json:"client_conn_check"`
	// 数据校验结果检查
	VerifyChecksum bool `json:"verify_checksum"`
	// SwitchPairs fix typo from Paris to Pairs, but not change json param
	SwitchPairs []SwitchUnit `json:"switch_paris" validate:"required,gt=0,dive"`
	// force: 忽略部分切换前检查
	Force bool `json:"force"`
	// binlog pos info
	PosMapInfo string `json:"pos_map_info"`
	BatchId    int    `json:"batch_id" validate:"required,gte=1"`
}

// SvrPairs TODO
type SvrPairs struct {
	MptName string
	SptName string
	Master  *native.Server
	Slave   *native.Server
}

// SwitchUnit TODO
type SwitchUnit struct {
	ShardID int      `json:"shard_id"`
	Master  Instance `json:"master" validate:"required"`
	Slave   Instance `json:"slave"  validate:"required"`
}

// IpPort TODO
func (i Instance) IpPort() string {
	return fmt.Sprintf("%s:%d", i.Host, i.Port)
}

// Example TODO
func (r *SpiderClusterBackendSwitchComp) Example() interface{} {
	return SpiderClusterBackendSwitchComp{
		Params: &SpiderRemotedbSwitchParam{
			Host:            "1.1.1.1",
			Port:            26000,
			ClientConnCheck: true,
			//	SlaveDelayCheck: true,
			VerifyChecksum: true,
			SwitchPairs: []SwitchUnit{
				{
					Master: Instance{
						Host: "2.2.2.2",
						Port: 3306,
					},
					Slave: Instance{
						Host: "127.0.0.3",
						Port: 3306,
					},
				},
				{
					Master: Instance{
						Host: "2.2.2.2",
						Port: 3307,
					},
					Slave: Instance{
						Host: "127.0.0.3",
						Port: 3307,
					},
				},
			},
		},
	}
}

// ============================================================================
// 主分片切换流程（cluster-backend-switch）：
// Init -> PreCheck -> GenerateSwitchSqls -> PersistenceRollbackFile ->
// PersistenceSwitchSlaveSptRtSQLFile -> CutOver -> ResetRepl -> OutputBinLogPosCtx
// ============================================================================

// Init do init
func (r *SpiderClusterBackendSwitchComp) Init() (err error) {
	r.ipPortServersMap = make(map[string]native.Server)
	logger.Info("tdbctl connecting ...")
	if err = r.connTdbctl(); err != nil {
		logger.Error("Connect %d failed:%s", r.Params.Port, err.Error())
		return err
	}
	logger.Info("query tdbctl servers")
	servers, err := r.tdbCtlConn.SelectServers()
	if err != nil {
		return err
	}
	ipPortServersMap, svrNameServersMap := transServersToMap(servers)
	r.ipPortServersMap = ipPortServersMap
	r.svrNameServersMap = svrNameServersMap

	// connect spider
	logger.Info("connecting all spider ...")
	r.spidersConn, r.masterSpidersConn, err = connSpiders(servers)
	if err != nil {
		return err
	}
	logger.Info("get all sys users ...")
	r.getSysUsers(servers, r.GeneralParam.GetAllSysAccount())

	// initialize rollback sql file
	if err = r.initRollbackRouteFile(); err != nil {
		return err
	}

	logger.Info("connect backend instance ...")
	r.mastersConn = make(map[string]*native.DbWorker)
	r.slavesConn = make(map[string]*native.DbWorker)
	for _, swpair := range r.Params.SwitchPairs {
		// 故障场景下，master 一般会连接不上
		if !r.Params.Force {
			masterAddr := swpair.Master.IpPort()
			masterSvr, ok := ipPortServersMap[masterAddr]
			if !ok {
				return fmt.Errorf("%s: servers not exist in ipPortServersMap", masterAddr)
			}
			masterConn, err := masterSvr.GetConn()
			if err != nil {
				return err
			}
			r.mastersConn[masterAddr] = masterConn
		}
		slaveAddr := swpair.Slave.IpPort()
		slaveSvr, ok := ipPortServersMap[slaveAddr]
		if !ok {
			return fmt.Errorf("%s: servers not exist in ipPortServersMap", slaveAddr)
		}
		slaveConn, err := slaveSvr.GetConn()
		if err != nil {
			return err
		}
		r.slavesConn[slaveAddr] = slaveConn
	}
	r.initFileLock(r.Params.Port)
	return nil
}

// PreCheck pre-check
func (r *SpiderClusterBackendSwitchComp) PreCheck() (err error) {
	// 检查 SwitchPairs 中是否有重复的 SwitchUnit
	logger.Info("检查 SwitchPairs 中是否有重复的 SwitchUnit")
	if err = r.validateSwitchPairs(); err != nil {
		return err
	}
	// verify whether the instance relationship in the parameters is consistent with tdbctl servers
	logger.Info("verify whether the instance relationship in the parameters is consistent with tdbctl servers")
	if err = r.validateServers(); err != nil {
		return err
	}
	// 强制切换,忽略检查
	if r.Params.Force {
		return nil
	}
	// 检查复制关系
	if err = r.checkReplicationRelation(); err != nil {
		return err
	}
	// 主从延迟检查
	logger.Info("开始第一次前置的主从延迟的检查,如果是非强制切换,在真正切换还会进行一次检查 ...")
	if r.Params.SlaveDelayCheck && !r.Params.Force {
		for addr, conn := range r.slavesConn {
			logger.Info("check replicate status...")
			slaveStatus, serr := conn.ShowSlaveStatus()
			if serr != nil {
				logger.Error("[%s] show slave status failed: %s", addr, serr.Error())
				return serr
			}
			if !slaveStatus.ReplSyncIsOk() {
				return fmt.Errorf("[%s] replication status is abnormal ,IO Thread: %s,SQL Thread:%s", addr,
					slaveStatus.SlaveIORunning,
					slaveStatus.SlaveSQLRunning)
			}
			// 前置检查可以稍微宽松一点，因为实际切换也会检查
			err = cmutil.Retry(cmutil.RetryConfig{
				Times:     10,
				DelayTime: 1 * time.Second,
			}, func() error {
				return conn.ReplicateDelayCheck(1, 1024)
			})
			if err != nil {
				logger.Error("%s replicate delay abnormal %s", addr, err.Error())
				return err
			}
		}
	}
	if r.Params.ClientConnCheck {
		if err = r.CheckSpiderAppProcesslist(); err != nil {
			return err
		}
	}
	if r.Params.VerifyChecksum {
		return validateChecksum(r.slavesConn)
	}
	return err
}

// validateSwitchPairs 检查 SwitchPairs 中是否有重复的 SwitchUnit
func (r *SpiderClusterBackendSwitchComp) validateSwitchPairs() (err error) {
	// 使用 map 来跟踪已见过的 SwitchUnit
	seenUnits := make(map[string]bool)

	for i, switchUnit := range r.Params.SwitchPairs {
		// 创建 SwitchUnit 的唯一标识符，基于 ShardID、Master 和 Slave 的组合
		unitKey := fmt.Sprintf("shard_%d_master_%s_slave_%s",
			switchUnit.ShardID,
			switchUnit.Master.IpPort(),
			switchUnit.Slave.IpPort())

		// 检查是否已经存在相同的 SwitchUnit
		if seenUnits[unitKey] {
			return fmt.Errorf("发现重复的 SwitchUnit: ShardID=%d, Master=%s, Slave=%s (索引: %d)",
				switchUnit.ShardID,
				switchUnit.Master.IpPort(),
				switchUnit.Slave.IpPort(),
				i)
		}

		// 标记这个 SwitchUnit 为已见过
		seenUnits[unitKey] = true
	}

	logger.Info("SwitchPairs 重复检查通过，共 %d 个 SwitchUnit", len(r.Params.SwitchPairs))
	return nil
}

func (r *SpiderClusterBackendSwitchComp) validateServers() (err error) {
	svrmap := r.ipPortServersMap
	for _, ms := range r.Params.SwitchPairs {
		var mastersvr, slavesvr native.Server
		var exist bool
		mh := ms.Master.IpPort()
		if mastersvr, exist = svrmap[mh]; !exist {
			return fmt.Errorf("master %s: not found in mysql.servers", mh)
		}
		if !native.SvrNameIsMasterShard(mastersvr.ServerName) {
			return fmt.Errorf("%s in tdbctl server name:%s is not master shard", mh, mastersvr.ServerName)
		}
		sh := ms.Slave.IpPort()
		if slavesvr, exist = svrmap[sh]; !exist {
			return fmt.Errorf("slave %s: not found in mysql.servers", sh)
		}
		if !native.SvrNameIsSlaveShard(slavesvr.ServerName) {
			return fmt.Errorf("%s in tdbctl server name:%s is not slave shard", sh, slavesvr.ServerName)
		}
		masterShardNum := native.GetShardNumberFromMasterServerName(mastersvr.ServerName)
		slaveShardNum := native.GetShardNumberFromSlaveServerName(slavesvr.ServerName)
		if cmutil.IsEmpty(masterShardNum) {
			return fmt.Errorf("the master %s shard id is empty", mh)
		}
		if cmutil.IsEmpty(slaveShardNum) {
			return fmt.Errorf("the slave %s shard id is empty", sh)
		}
		if strings.Compare(masterShardNum, slaveShardNum) != 0 {
			return fmt.Errorf("master slave shard id is not equal,master shard id is %s,slave shard id  is %s",
				masterShardNum,
				slaveShardNum)
		}
	}
	return nil
}

// checkReplicationRelation 检查remotedb remotedr 同步关系是否正常
func (r *SpiderClusterBackendSwitchComp) checkReplicationRelation() (err error) {
	for _, switch_pair := range r.Params.SwitchPairs {
		slaveAddr := switch_pair.Slave.IpPort()
		slaveptname, err := r.getSvrName(slaveAddr)
		if err != nil {
			return err
		}
		logger.Info("check replication relation for slave %s (%s) -> master %s",
			slaveAddr, slaveptname, switch_pair.Master.IpPort())
		slaveStaus, err := r.tdbCtlConn.ShowSlaveStatus(slaveptname)
		if err != nil {
			return fmt.Errorf("[%s](%s) show slave status failed: %w", slaveAddr, slaveptname, err)
		}
		// 检查从库实际的复制主库是否正确
		replMaster := fmt.Sprintf("%s:%d", slaveStaus.MasterHost, slaveStaus.MasterPort)
		if strings.Compare(replMaster, switch_pair.Master.IpPort()) != 0 {
			return fmt.Errorf("the %s real repl from %s,but the send param master is %s", slaveAddr,
				replMaster, switch_pair.Master.IpPort())
		}
		err = r.tdbCtlConn.CheckSlaveReplStatus(slaveAddr, func() (resp native.ShowSlaveStatusResp, err error) {
			return r.tdbCtlConn.ShowSlaveStatus(slaveptname)
		})
		if err != nil {
			return err
		}
	}
	return
}

func (r *SpiderClusterBackendSwitchComp) getSvrName(hostport string) (svrName string, err error) {
	if svr, ok := r.ipPortServersMap[hostport]; ok {
		return svr.ServerName, nil
	}
	return "", fmt.Errorf("get servers empty by %s", hostport)
}

// GenerateSwitchSqls 生成切换sql
func (r *SpiderClusterBackendSwitchComp) GenerateSwitchSqls() (err error) {
	for _, ms := range r.Params.SwitchPairs {
		var mastersvr, slavesvr native.Server
		var exist bool
		mh := ms.Master.IpPort()
		if mastersvr, exist = r.ipPortServersMap[mh]; !exist {
			return fmt.Errorf("master %s: not found in mysql.servers", mh)
		}
		sh := ms.Slave.IpPort()
		if slavesvr, exist = r.ipPortServersMap[sh]; !exist {
			return fmt.Errorf("slave %s: not found in mysql.servers", sh)
		}
		r.realSwitchSvrPairs = append(r.realSwitchSvrPairs, SvrPairs{
			MptName: mastersvr.ServerName,
			SptName: slavesvr.ServerName,
			Master:  &mastersvr,
			Slave:   &slavesvr,
		})
	}
	if len(r.realSwitchSvrPairs) == 0 {
		return fmt.Errorf("no switch instance")
	}
	withSync := true
	if r.Params.Force {
		withSync = false
	}
	for _, ins_pair := range r.realSwitchSvrPairs {
		primarySwitchSql := ins_pair.Slave.GetAlterNodeSql(ins_pair.MptName, withSync)
		logger.Info("primary spt switch sql:%s", mysqlcomm.CleanSvrPassword(primarySwitchSql))
		r.primaryShardSwitchSqls = append(r.primaryShardSwitchSqls, primarySwitchSql)
		if !r.Params.Force {
			slaveSwitchSql := ins_pair.Master.GetAlterNodeSql(ins_pair.SptName, withSync)
			logger.Info("slave spt switch sql:%s", mysqlcomm.CleanSvrPassword(slaveSwitchSql))
			r.slaveShardSwitchSqls = append(r.slaveShardSwitchSqls, slaveSwitchSql)
		}
	}
	return err
}

// PersistenceRollbackFile 持久化需要回滚的切换路由的SQL文件
func (r *SpiderClusterBackendSwitchComp) PersistenceRollbackFile() (err error) {
	var masterRbSqls, slaveRbSqls, w []string
	for _, ins_pair := range r.realSwitchSvrPairs {
		// 统一带 WITH SYNC（含 Force 模式）：rollback.sql 同时供人工介入时直接执行，带 WITH SYNC 可一次同步恢复所有节点 mysql.servers 且不会触发加锁或路由生效
		masterRbSqls = append(masterRbSqls, ins_pair.Master.GetAlterNodeSql(ins_pair.MptName, true))
		slaveRbSqls = append(slaveRbSqls, ins_pair.Slave.GetAlterNodeSql(ins_pair.SptName, true))
	}
	if err = r.initRollbackRouteFile(); err != nil {
		return err
	}
	w = masterRbSqls
	if !r.Params.Force {
		w = append(w, "// slave spt rollback sql text ")
		w = append(w, slaveRbSqls...)
	}
	if err = writeContents(r.fd, w); err != nil {
		return err
	}
	if err = r.fd.Close(); err != nil {
		logger.Error("close rollback file error:%s", err.Error())
		return err
	}
	r.primaryShardrollbackSqls = masterRbSqls
	r.slaveShardrollbackSqls = slaveRbSqls
	logger.Info("rollback sql file persisted successfully")
	return
}

// PersistenceSwitchSlaveSptRtSQLFile 将切换slave 分片的路由的SQL持久化到文件
// 因为生成路由的spider密码没有记录，只在server表里面
// 要拆分切换的步骤，为了减少再次授权
// 直接生成切换的SQL 供下次个节点使用 暂时这样实现
func (r *SpiderClusterBackendSwitchComp) PersistenceSwitchSlaveSptRtSQLFile(taskid string) (err error) {
	currentPath, err := os.Getwd()
	if err != nil {
		return
	}
	fileName := buildSwitchSlaveSptRtSQLFileName(taskid, r.Params.BatchId)
	// 使用 os.O_CREATE|os.O_WRONLY|os.O_TRUNC 标志
	// os.O_CREATE - 如果文件不存在则创建
	// os.O_WRONLY - 只写模式
	// os.O_TRUNC - 如果文件存在则清空内容
	fd, err := os.OpenFile(path.Join(currentPath, fileName), os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0644)
	if err != nil {
		return err
	}
	defer fd.Close()
	if err = writeContents(fd, r.slaveShardSwitchSqls); err != nil {
		return err
	}
	return nil
}

// CutOver 执行【主从互切 / 主故障切换】的主分片路由切换，委托 CutOverCtx.executeCutover 统一管理锁、回滚与位点采集。
func (r *SpiderClusterBackendSwitchComp) CutOver() (err error) {
	svrNamesToTrack := make([]string, 0, len(r.realSwitchSvrPairs)*2)
	for _, pair := range r.realSwitchSvrPairs {
		svrNamesToTrack = append(svrNamesToTrack, pair.MptName, pair.SptName)
	}
	return r.executeCutover(cutoverPlan{
		Force:              r.Params.Force,
		SwitchSQLs:         r.primaryShardSwitchSqls,
		RollbackSQLs:       r.primaryShardrollbackSqls,
		TrackedServerNames: svrNamesToTrack,
		TargetMasterConns:  r.slavesConn,
		RequiredPosAddrs:   r.requiredSlaveAddrs(),
		BinlogPosPolicy:    binlogPosRequired,
	})
}

// requiredSlaveAddrs 提取本次切换涉及的所有目标新主（原从库）地址列表。
func (r *SpiderClusterBackendSwitchComp) requiredSlaveAddrs() []IPPORT {
	if r.Params == nil {
		return nil
	}
	addrs := make([]IPPORT, 0, len(r.Params.SwitchPairs))
	for _, swpair := range r.Params.SwitchPairs {
		addrs = append(addrs, swpair.Slave.IpPort())
	}
	return addrs
}

// ResetRepl 切换完成后清理新主的复制元信息（幂等确保复制已停后执行 RESET SLAVE/REPLICA ALL，兼容 MySQL 8.4+）。
func (r *SpiderClusterBackendSwitchComp) ResetRepl() (err error) {
	for _, swpair := range r.Params.SwitchPairs {
		conn, ok := r.slavesConn[swpair.Slave.IpPort()]
		if !ok {
			return fmt.Errorf("get  %s conn failed", swpair.Slave.IpPort())
		}
		if err = conn.StopSlave(); err != nil {
			return err
		}
		if err = conn.ResetSlave(true); err != nil {
			return err
		}
	}
	return nil
}

// OutputBinLogPosCtx output the instance binlog position ctx
func (r *SpiderClusterBackendSwitchComp) OutputBinLogPosCtx() (err error) {
	return components.PrintOutputCtx(r.newMasterPosInfos)
}

// ============================================================================
// 从分片切换流程（switch-slave-router）：
// CommInit -> InitSwitchSlaveRt -> GrantReplForNewSlave ->
// ChangeMasterToNewMaster -> CutOverSlave
// ============================================================================

// CommInit TODO
func (r *SpiderClusterBackendSwitchComp) CommInit() (err error) {
	r.ipPortServersMap = make(map[string]native.Server)
	logger.Info("tdbctl connecting ...")
	if err = r.connTdbctl(); err != nil {
		logger.Error("Connect %d failed:%s", r.Params.Port, err.Error())
		return err
	}
	logger.Info("query tdbctl servers")
	servers, err := r.tdbCtlConn.SelectServers()
	if err != nil {
		return err
	}
	ipPortServersMap, svrNameServersMap := transServersToMap(servers)
	r.ipPortServersMap = ipPortServersMap
	r.svrNameServersMap = svrNameServersMap

	// SwitchSlaveRoute 流程不涉及 Spider 加锁/检查，无需建立 spidersConn 与 masterSpidersConn，避免连接泄漏
	logger.Info("connect backend instance ...")
	r.newMastersConn = make(map[string]*native.DbWorker)
	r.newSlavesConn = make(map[string]*native.DbWorker)
	for _, swpair := range r.Params.SwitchPairs {
		newMasterAddr := swpair.Slave.IpPort()
		slaveSvr, ok := ipPortServersMap[newMasterAddr]
		if !ok {
			return fmt.Errorf("%s: servers not exist in ipPortServersMap", newMasterAddr)
		}
		slaveConn, errx := slaveSvr.GetConn()
		if errx != nil {
			return errx
		}
		r.newMastersConn[newMasterAddr] = slaveConn
	}
	r.initFileLock(r.Params.Port)
	return err
}

// InitSwitchSlaveRt SwitchSlaveRoute init
func (r *SpiderClusterBackendSwitchComp) InitSwitchSlaveRt(taskid string) (err error) {
	var posMap map[string]native.MasterStatusResp
	logger.Info("get pos map info %s", r.Params.PosMapInfo)
	if err = json.Unmarshal([]byte(r.Params.PosMapInfo), &posMap); err != nil {
		logger.Error("Unmarshal posMap failed:%s", err.Error())
		return err
	}
	r.newMasterPosInfos = posMap
	// check position
	for _, swpair := range r.Params.SwitchPairs {
		pos, exist := r.newMasterPosInfos[swpair.Slave.IpPort()]
		if !exist {
			return fmt.Errorf("%s: not found change master pos info ", swpair.Slave.IpPort())
		}
		if pos.File == "" {
			return fmt.Errorf("%s: change master binlog file is empty", swpair.Slave.IpPort())
		}
	}
	// 读取 switch slave rt sql
	currentPath, err := os.Getwd()
	if err != nil {
		return err
	}
	fileName := buildSwitchSlaveSptRtSQLFileName(taskid, r.Params.BatchId)
	// 读取 switch slave rt sql
	switchSlaveSptRtSQLFile, err := os.OpenFile(path.Join(currentPath, fileName), os.O_RDONLY, 0666)
	if err != nil {
		return err
	}
	defer switchSlaveSptRtSQLFile.Close()
	scanner := bufio.NewScanner(switchSlaveSptRtSQLFile)
	for scanner.Scan() {
		line := scanner.Text()
		if strings.TrimSpace(line) == "" {
			continue
		}
		r.slaveShardSwitchSqls = append(r.slaveShardSwitchSqls, line)
	}
	if err = scanner.Err(); err != nil {
		return err
	}
	// 因为路由已经切了，server是找不到原master的信息
	for _, switch_sql := range r.slaveShardSwitchSqls {
		user := readInfo("user", switch_sql)
		host := readInfo("host", switch_sql)
		port := readPort(switch_sql)
		password := readInfo("password", switch_sql)
		if user == "" || host == "" || port == "" {
			return fmt.Errorf("parse slave switch sql failed (empty user/host/port): %s",
				mysqlcomm.CleanSvrPassword(switch_sql))
		}
		conn, err := native.NewDbWorker(fmt.Sprintf(
			"%s:%s@tcp(%s:%s)/%s?parseTime=True&loc=Local&timeout=10s",
			user, password, host, port, ""))
		if err != nil {
			return err
		}
		r.newSlavesConn[fmt.Sprintf("%s:%s", host, port)] = conn
	}
	return nil
}

func readInfo(keyWord string, text string) string {
	re := regexp.MustCompile(fmt.Sprintf(`%s\s+'([^']+)'`, keyWord))
	// 在SQL字符串中查找匹配项
	matches := re.FindStringSubmatch(text)
	if len(matches) <= 1 {
		logger.Warn("未提取到")
		return ""
	}
	return matches[1]
}

func readPort(text string) string {
	re := regexp.MustCompile(`port\s+(\d+)`)
	// 在SQL字符串中查找匹配项
	matches := re.FindStringSubmatch(text)

	if len(matches) <= 1 {
		logger.Warn("未提取到")
		return ""
	}
	return matches[1]
}

// GrantReplForNewSlave grant repl for new slave
func (r *SpiderClusterBackendSwitchComp) GrantReplForNewSlave() (err error) {
	for _, swpair := range r.Params.SwitchPairs {
		conn, ok := r.newMastersConn[swpair.Slave.IpPort()]
		if !ok {
			return fmt.Errorf("get  %s conn failed", swpair.Slave.IpPort())
		}
		// 获取版本信息
		ver, err := conn.SelectVersion()
		if err != nil {
			return err
		}
		if _, err = conn.ExecMore(r.grantReplSql(swpair.Master.Host, ver)); err != nil {
			logger.Error("在[%s] 授权对新的slave[%s] repl账户失败, err:%v", swpair.Slave.IpPort(), swpair.Master.IpPort(), err)
			return err
		}
	}
	return nil
}

func (r *SpiderClusterBackendSwitchComp) grantReplSql(host string, version string) []string {
	var execSQLs []string
	repl_user := r.GeneralParam.RuntimeAccountParam.ReplUser
	repl_pwd := r.GeneralParam.RuntimeAccountParam.ReplPwd
	if cmutil.MySQLVersionParse(version) >= cmutil.MySQLVersionParse("5.7") {
		// MySQL5.7以上的版本的授权
		execSQLs = append(execSQLs, fmt.Sprintf("CREATE USER /*!50706 IF NOT EXISTS */ `%s`@`%s` IDENTIFIED BY '%s';",
			repl_user, host, repl_pwd))
		execSQLs = append(execSQLs, fmt.Sprintf("GRANT REPLICATION SLAVE, REPLICATION CLIENT ON *.* TO `%s`@`%s`;", repl_user,
			host))
	} else {
		// 兼容MySQL5.7以下的版本的授权
		execSQLs = append(execSQLs,
			fmt.Sprintf("GRANT REPLICATION SLAVE, REPLICATION CLIENT ON *.* TO `%s`@`%s` IDENTIFIED BY '%s';",
				repl_user,
				host,
				repl_pwd))
	}

	return execSQLs
}

// ChangeMasterToNewMaster change master to new master
func (r *SpiderClusterBackendSwitchComp) ChangeMasterToNewMaster() (err error) {
	replUser := r.GeneralParam.RuntimeAccountParam.ReplUser
	replPwd := r.GeneralParam.RuntimeAccountParam.ReplPwd
	for _, swpair := range r.Params.SwitchPairs {
		masterAddr := swpair.Master.IpPort()
		slaveAddr := swpair.Slave.IpPort()
		conn, ok := r.newSlavesConn[masterAddr]
		if !ok || conn == nil {
			return fmt.Errorf("get new slave %s conn failed (not found in newSlavesConn)", masterAddr)
		}
		pos, ok := r.newMasterPosInfos[slaveAddr]
		if !ok || pos.File == "" {
			return fmt.Errorf("get new master %s binlog pos failed (missing or empty binlog file)", slaveAddr)
		}
		// mysql 8.4: CHANGE REPLICATION SOURCE TO ...
		logger.Info("[%s] 执行 change master to [%s]", masterAddr, slaveAddr)
		if err = conn.ChangeMaster(
			swpair.Slave.Host, replUser, replPwd, swpair.Slave.Port, pos.File, pos.Position); err != nil {
			return err
		}
		if err = conn.StartSlave(); err != nil {
			return err
		}
		logger.Info("[%s] 执行 start slave successfully~", swpair.Master.IpPort())
		err = cmutil.Retry(cmutil.RetryConfig{
			Times:     30,
			DelayTime: 1 * time.Second,
		}, func() error {
			ss, serr := conn.ShowSlaveStatus()
			if serr != nil {
				return serr
			}
			if ss.ReplSyncIsOk() {
				return nil
			}
			return fmt.Errorf("wating..., IOThread:%s,SQLThread:%s", ss.SlaveIORunning, ss.SlaveSQLRunning)
		})
		if err != nil {
			logger.Error("[%s] 复制状态异常: %v", swpair.Master.IpPort(), err)
			return err
		}
	}
	return err
}

// CutOverSlave 切换从分片路由并刷新中控路由缓存。
// 通过与主分片切换共用同一个中控端口文件锁 fdLock，保证同中控节点上多批次路由变更互斥执行；
// 复用 execRouteSQLs 自动脱敏路由 SQL 日志与错误，刷路由成功后执行 TDBCTL CHECK ROUTING 校验一致性。
func (r *SpiderClusterBackendSwitchComp) CutOverSlave() (err error) {
	if !hasNonEmptySQL(r.slaveShardSwitchSqls) {
		return fmt.Errorf("slaveShardSwitchSqls is empty")
	}
	if err = r.CutOverCtx.GetFileLock(); err != nil {
		logger.Error("get file lock failed %s", err.Error())
		return err
	}
	defer func() {
		if uerr := r.fdLock.Unlock(); uerr != nil {
			logger.Error("unlock file lock failed %s", uerr.Error())
		}
	}()

	if err = r.execRouteSQLs("执行从分片路由切换SQL", r.slaveShardSwitchSqls); err != nil {
		logger.Error("执行切换从分片路由失败: %v", err)
		return err
	}
	// flush 到中控生效
	logger.Info("执行:tdbctl flush routing cache")
	if err = r.flushRoutingCache(); err != nil {
		logger.Warn("execute flush routing cache failed %s", err.Error())
		logger.Info("try flush routing force")
		if err = r.flushRoutingForce(); err != nil {
			return err
		}
	} else {
		logger.Info("switch slave successfully,execute flush routing cache successfully")
	}
	if _, cerr := r.tdbCtlConn.Exec("TDBCTL CHECK ROUTING;"); cerr != nil {
		logger.Warn("[从分片切换完成] 路由校验失败，各节点路由与 tdbctl 主节点可能不一致，请手动执行 TDBCTL CHECK ROUTING 确认: %v", cerr)
	} else {
		logger.Info("[从分片切换完成] 路由校验通过，各节点路由与 tdbctl 主节点一致")
	}
	return nil
}

// ============================================================================
// 双流程公共辅助函数
// ============================================================================

func (r *SpiderClusterBackendSwitchComp) connTdbctl() (err error) {
	// connection central control
	conn, err := native.InsObject{
		Host: r.Params.Host,
		Port: r.Params.Port,
		User: r.GeneralParam.RuntimeAccountParam.AdminUser,
		Pwd:  r.GeneralParam.RuntimeAccountParam.AdminPwd,
	}.Conn()
	if err != nil {
		return err
	}
	r.tdbCtlConn = &native.TdbctlDbWork{DbWorker: *conn}
	return nil
}

func buildSwitchSlaveSptRtSQLFileName(taskId string, batchId int) string {
	return fmt.Sprintf(".%s_%d_switch_slave_spt.sql", taskId, batchId)
}
