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
	"errors"
	"fmt"
	"slices"

	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components"
	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
)

//  scene 1
//
//  spider --> master <-- slave
//  slave_spider ----------^
//
// 	after cutover
//
//  spider --> new_master <-- new_slave
//  slave_spider ----------------^

//  scene 2
//  the spider cluster not have slave
//
//  spider --> master
//
// 	after cutover
//
//  spider --> new_master

// LOCK_FILE_NAME cutover lock file name
const LOCK_FILE_NAME = ".cutover.lock"

// SpiderClusterBackendMigrateCutoverComp TODO
type SpiderClusterBackendMigrateCutoverComp struct {
	GeneralParam *components.GeneralParam       `json:"general"`
	Params       *RemotedbdrMigrateCutoverParam `json:"extend"`
	ctx
}

// 迁移切换前置条件：
// 带切换的实例， dest master，dest slave 需要提前给tdbctl中控授权

// RemotedbdrMigrateCutoverParam TODO
type RemotedbdrMigrateCutoverParam struct {
	// tdbctl host port
	Host string `json:"host" validate:"required,ip"`
	Port int    `json:"port" validate:"required,lt=65536,gte=3306"`
	// 客户端连接检查
	ClientConnCheck bool `json:"client_conn_check"`
	// 主从延迟检查
	SlaveDelayCheck bool `json:"slave_delay_check"`
	// 数据校验结果检查
	VerifyChecksum      bool                 `json:"verify_checksum"`
	MigrateCutoverPairs []MigrateCutoverPair `json:"migrate_cutover_pairs"`
}

type ctx struct {
	CutOverCtx
	destMasterConn   map[IPPORT]*native.DbWorker
	destSlaveConn    map[IPPORT]*native.DbWorker
	cutOverPairs     []CutOverPairs
	existRemoteSlave bool
	checkVars        []string
}

// CutOverPairs TODO
type CutOverPairs struct {
	MasterSvr  native.Server
	SlaveSvr   native.Server
	DestMaster CutoverUnit
	DestSlave  CutoverUnit
}

// MigrateCutoverPair TODO
type MigrateCutoverPair struct {
	Master     Instance    `json:"origin_master" validate:"required"`
	DestMaster CutoverUnit `json:"dest_master"  validate:"required"`
	DestSlave  CutoverUnit `json:"dest_slave"`
}

// destSlaveIsEmpty TODO
// 如果参数
func (m *MigrateCutoverPair) destSlaveIsEmpty() bool {
	return m.DestSlave == CutoverUnit{}
}

// CutoverUnit TODO
type CutoverUnit struct {
	Host string `json:"host" validate:"required,ip"`
	Port int    `json:"port" validate:"required,lt=65536,gte=3306"`
	// account password used by the tdbctl system
	User     string `json:"user"`
	Password string `json:"password"`
}

func (c *CutoverUnit) getSwitchRouterSql(svrName string, withSync bool) string {
	sqlStr := fmt.Sprintf("TDBCTL ALTER NODE %s options(user '%s', password '%s', host '%s', port %d) ",
		svrName,
		c.User,
		c.Password, c.Host, c.Port)
	if withSync {
		sqlStr += " WITH SYNC"
	}
	return sqlStr + " ;"
}

// GetHostPort TODO
func (c *CutoverUnit) GetHostPort() string {
	return fmt.Sprintf("%s:%d", c.Host, c.Port)
}

// Conn TODO
func (c *CutoverUnit) Conn() (conn *native.DbWorker, err error) {
	conn, err = native.InsObject{
		Host: c.Host,
		Port: c.Port,
		User: c.User,
		Pwd:  c.Password,
	}.Conn()
	return
}

// Example TODO
func (s *SpiderClusterBackendMigrateCutoverComp) Example() interface{} {
	return SpiderClusterBackendMigrateCutoverComp{
		Params: &RemotedbdrMigrateCutoverParam{
			Host:            "1.1.1.1",
			Port:            26000,
			ClientConnCheck: true,
			SlaveDelayCheck: true,
			VerifyChecksum:  true,
			MigrateCutoverPairs: []MigrateCutoverPair{
				{
					Master: Instance{
						Host: "2.2.2.2",
						Port: 3006,
					},
					DestMaster: CutoverUnit{
						Host:     "127.0.0.3",
						Port:     3306,
						User:     "xx",
						Password: "xx",
					},
					DestSlave: CutoverUnit{
						Host:     "127.0.0.4",
						Port:     3306,
						User:     "xx",
						Password: "xx",
					},
				},
				{
					Master: Instance{
						Host: "2.2.2.2",
						Port: 3007,
					},
					DestMaster: CutoverUnit{
						Host:     "127.0.0.3",
						Port:     3307,
						User:     "xx",
						Password: "xx",
					},
					DestSlave: CutoverUnit{
						Host:     "127.0.0.4",
						Port:     3307,
						User:     "xx",
						Password: "xx",
					},
				},
			},
		},
	}
}

// ============================================================================
// 生命周期流程（Init -> PreCheck -> PersistenceRollbackFile -> CutOver -> ResetRepl）
// ============================================================================

// Init TODO
func (s *SpiderClusterBackendMigrateCutoverComp) Init() (err error) {
	logger.Info("cutover param is %v", s.Params.MigrateCutoverPairs)
	var conn *native.DbWorker
	conn, err = native.InsObject{
		Host: s.Params.Host,
		Port: s.Params.Port,
		User: s.GeneralParam.RuntimeAccountParam.TdbctlUser,
		Pwd:  s.GeneralParam.RuntimeAccountParam.TdbctlPwd,
	}.Conn()
	if err != nil {
		return err
	}
	s.tdbCtlConn = &native.TdbctlDbWork{DbWorker: *conn}
	// 查询mysql.servers tables
	servers, err := s.tdbCtlConn.SelectServers()
	if err != nil {
		return err
	}
	// connect spider
	s.spidersConn, s.masterSpidersConn, err = connSpiders(servers)
	if err != nil {
		return err
	}
	// conn dest master slave
	if err = s.connDest(); err != nil {
		return err
	}
	s.getSysUsers(servers, s.GeneralParam.GetAllSysAccount())
	ipPortServersMap, svrNameServersMap := transServersToMap(servers)
	s.ipPortServersMap = ipPortServersMap
	s.svrNameServersMap = svrNameServersMap
	s.checkVars = []string{"character_set_server", "lower_case_table_names", "time_zone", "binlog_format",
		"log_bin_compress"}
	s.initFileLock(s.Params.Port)
	return nil
}

func (s *SpiderClusterBackendMigrateCutoverComp) connDest() (err error) {
	s.destMasterConn = make(map[string]*native.DbWorker)
	s.destSlaveConn = make(map[string]*native.DbWorker)
	for _, ins := range s.Params.MigrateCutoverPairs {
		destMasterAddr := ins.DestMaster.GetHostPort()
		logger.Info("connecting %s ...", destMasterAddr)
		masterConn, err := ins.DestMaster.Conn()
		if err != nil {
			return err
		}
		s.destMasterConn[destMasterAddr] = masterConn
		if !ins.destSlaveIsEmpty() {
			slaveConn, err := ins.DestSlave.Conn()
			if err != nil {
				return err
			}
			s.destSlaveConn[ins.DestSlave.GetHostPort()] = slaveConn
		}
	}
	logger.Info("dest master conn %v", s.destMasterConn)
	return
}

// PreCheck 执行成对迁移切换前置检查：参数配对、复制链路与复制源校验、中控路由校验、关键变量对比及可选连接/校验和检查。
func (s *SpiderClusterBackendMigrateCutoverComp) PreCheck() (err error) {
	if err = s.cutOverPairsParamCheck(); err != nil {
		return err
	}
	// 校验每个迁移对的复制线程状态与复制上游关系：origin_master -> dest_master [-> dest_slave]
	if err = s.checkMigrateReplRelation(); err != nil {
		return err
	}
	// compare origin master with dest master variables
	if err = s.validateServers(); err != nil {
		return err
	}
	logger.Info("check whether the key variables of the source master and the target master are consistent")
	if err = s.checkPairsVariables(); err != nil {
		return err
	}
	if s.Params.ClientConnCheck {
		if err = s.CheckSpiderAppProcesslist(); err != nil {
			return err
		}
	}
	//  check origin master with dest master replicate status
	if s.Params.VerifyChecksum {
		if err = validateChecksum(s.destMasterConn); err != nil {
			return err
		}
	}
	return err
}

// cutOverPairsParamCheck 参数中、目标的master 和目标slave 检查
// 目标slave 只能都为空、或者呀完全匹配目标master的个数
func (s *SpiderClusterBackendMigrateCutoverComp) cutOverPairsParamCheck() (err error) {
	destSlaveNum := 0
	s.existRemoteSlave = false
	for _, ins := range s.Params.MigrateCutoverPairs {
		if ins.destSlaveIsEmpty() {
			if destSlaveNum > 0 {
				return fmt.Errorf("you must send slave param for master: %s", ins.DestMaster.GetHostPort())
			}
			continue
		}
		destSlaveNum++
	}
	slaveSptServers := s.getSlaveSptServers()
	slaveSpiderServers := s.getSlaveSpiderServers()
	// 如果传参中并没有待切换的slave
	// 但是在mysql.server 表中查询到了spider slave 相关信息
	// 则需要抛出异常
	if destSlaveNum == 0 && len(slaveSptServers) > 0 && len(slaveSpiderServers) > 0 {
		return errors.New(`the origin spider cluster exist spider spt and slave spider,
							but this time cutover not have waited cutover slaves`)
	}
	// 其他情况只切换spider master对应的主分片
	if destSlaveNum == len(s.Params.MigrateCutoverPairs) {
		s.existRemoteSlave = true
	}
	return nil
}

// checkMigrateReplRelation 按迁移对逐一校验目标新主/新从的复制线程状态及实际复制上游（MasterHost:MasterPort）。
// 复用 SHOW SLAVE STATUS 结果直接做内存比对（零新增 SQL 查询）：
//   - dest_master 的复制上游必须为对应的 origin_master；
//   - 当存在远程从分片时，dest_slave 的复制上游必须为对应的 dest_master。
func (s *SpiderClusterBackendMigrateCutoverComp) checkMigrateReplRelation() error {
	for _, pair := range s.Params.MigrateCutoverPairs {
		destMasterAddr := pair.DestMaster.GetHostPort()
		masterConn, ok := s.destMasterConn[destMasterAddr]
		if !ok || masterConn == nil {
			return fmt.Errorf("get %s conn from destMasterConn map failed", destMasterAddr)
		}
		slaveStatus, err := masterConn.ShowSlaveStatus()
		if err != nil {
			return err
		}
		logger.Info("the new master %s replication status is %v", destMasterAddr, slaveStatus)
		if !slaveStatus.ReplSyncIsOk() {
			return fmt.Errorf("%s replication status is abnormal ,IO Thread: %s,SQL Thread:%s", destMasterAddr,
				slaveStatus.SlaveIORunning,
				slaveStatus.SlaveSQLRunning)
		}
		actualMaster := fmt.Sprintf("%s:%d", slaveStatus.MasterHost, slaveStatus.MasterPort)
		if actualMaster != pair.Master.IpPort() {
			return fmt.Errorf("dest master %s real repl from %s, but expected origin master is %s",
				destMasterAddr, actualMaster, pair.Master.IpPort())
		}
		logger.Info("check the new master:%s synchronization status to be switched is normal", destMasterAddr)

		if s.existRemoteSlave {
			destSlaveAddr := pair.DestSlave.GetHostPort()
			slaveConn, ok := s.destSlaveConn[destSlaveAddr]
			if !ok || slaveConn == nil {
				return fmt.Errorf("get %s conn from destSlaveConn map failed", destSlaveAddr)
			}
			dsStatus, err := slaveConn.ShowSlaveStatus()
			if err != nil {
				return err
			}
			logger.Info("the slave %s replication status is %v", destSlaveAddr, dsStatus)
			if !dsStatus.ReplSyncIsOk() {
				return fmt.Errorf("%s replication status is abnormal ,IO Thread: %s,SQL Thread:%s", destSlaveAddr,
					dsStatus.SlaveIORunning,
					dsStatus.SlaveSQLRunning)
			}
			actualSlaveMaster := fmt.Sprintf("%s:%d", dsStatus.MasterHost, dsStatus.MasterPort)
			if actualSlaveMaster != destMasterAddr {
				return fmt.Errorf("dest slave %s real repl from %s, but expected dest master is %s",
					destSlaveAddr, actualSlaveMaster, destMasterAddr)
			}
			logger.Info("check the slave:%s synchronization status to be switched is normal", destSlaveAddr)
		}
	}
	return nil
}

func (s *SpiderClusterBackendMigrateCutoverComp) validateServers() (err error) {
	for _, ins := range s.Params.MigrateCutoverPairs {
		var mastersvr native.Server
		var exist bool
		var pair CutOverPairs
		if mastersvr, exist = s.ipPortServersMap[ins.Master.IpPort()]; !exist {
			return fmt.Errorf("master %s: not found in mysql.servers", ins.Master.IpPort())
		}
		if !native.SvrNameIsMasterShard(mastersvr.ServerName) {
			return fmt.Errorf("%s in tdbctl server name is not master shard", ins.Master.IpPort())
		}
		if s.existRemoteSlave {
			slaveSptName := native.GetSlaveShardNameByMasterShardName(mastersvr.ServerName)
			logger.Info("slave spt name is:%s", slaveSptName)
			slavesvr, exists := s.svrNameServersMap[slaveSptName]
			if !exists {
				return fmt.Errorf("the key %s,not found in svrNameServersMap ", slaveSptName)
			}
			pair.SlaveSvr = slavesvr
			pair.DestSlave = ins.DestSlave
		}
		pair.MasterSvr = mastersvr
		pair.DestMaster = ins.DestMaster
		s.cutOverPairs = append(s.cutOverPairs, pair)
	}
	return
}

func (s *SpiderClusterBackendMigrateCutoverComp) checkPairsVariables() (err error) {
	for _, pair := range s.cutOverPairs {
		svrName := pair.MasterSvr.ServerName
		destMasterConn, ok := s.destMasterConn[pair.DestMaster.GetHostPort()]
		if !ok {
			return fmt.Errorf("get %s conn from destMasterConn map failed", pair.DestMaster.GetHostPort())
		}
		logger.Info("check %s with %s variables", pair.MasterSvr.ServerName, pair.DestMaster.GetHostPort())
		if err = s.tdbCtlConn.MySQLVarsCompare(svrName, destMasterConn, s.checkVars); err != nil {
			return fmt.Errorf("check %s with %s variables failed %s", pair.MasterSvr.ServerName,
				pair.DestMaster.GetHostPort(), err.Error())
		}
	}
	return
}

// PersistenceRollbackFile TODO
func (s *SpiderClusterBackendMigrateCutoverComp) PersistenceRollbackFile() (err error) {
	logger.Info("the switching operation will be performed")
	if err = s.initRollbackRouteFile(); err != nil {
		logger.Info("init create rollback file failed %s", err.Error())
		return err
	}
	for _, pair := range s.cutOverPairs {
		masterSvrName := pair.MasterSvr.ServerName
		s.primaryShardrollbackSqls = append(s.primaryShardrollbackSqls, pair.MasterSvr.GetAlterNodeSql(masterSvrName, true))
		if s.existRemoteSlave {
			slaveSvrName := pair.SlaveSvr.ServerName
			s.slaveShardrollbackSqls = append(s.slaveShardrollbackSqls, pair.SlaveSvr.GetAlterNodeSql(slaveSvrName, true))
		}
	}
	rollbackSqls := slices.Concat(s.primaryShardrollbackSqls, s.slaveShardrollbackSqls)
	if err = writeContents(s.fd, rollbackSqls); err != nil {
		return err
	}
	s.fd.Close()
	return
}

// CutOver 执行【成对迁移切换】的主分片（及远程从分片）原子路由切换，委托 CutOverCtx.executeCutover 统一管理锁、回滚与审计位点采集。
func (s *SpiderClusterBackendMigrateCutoverComp) CutOver() (err error) {
	svrNamesToTrack := make([]string, 0, len(s.cutOverPairs)*2)
	for _, pair := range s.cutOverPairs {
		svrNamesToTrack = append(svrNamesToTrack, pair.MasterSvr.ServerName)
		if s.existRemoteSlave {
			svrNamesToTrack = append(svrNamesToTrack, pair.SlaveSvr.ServerName)
		}
	}
	return s.executeCutover(cutoverPlan{
		Force:              false,
		SwitchSQLs:         s.buildSwitchSQLs(),
		RollbackSQLs:       slices.Concat(s.primaryShardrollbackSqls, s.slaveShardrollbackSqls),
		TrackedServerNames: svrNamesToTrack,
		TargetMasterConns:  s.destMasterConn,
		BinlogPosPolicy:    binlogPosBestEffort,
	})
}

// buildSwitchSQLs 纯函数构造【成对迁移切换】的正向路由变更 SQL 列表（包含主分片 SPT{N} 及可选的从分片 SPT_SLAVE{N}，均带 WITH SYNC）。
// 路由变更 SQL 执行后会同步写入 tdbctl 和各 spider 节点的 mysql.servers，并在后续 FLUSH ROUTING 后刷新内存路由缓存生效。
func (s *SpiderClusterBackendMigrateCutoverComp) buildSwitchSQLs() []string {
	alterSqls := make([]string, 0, len(s.cutOverPairs)*2)
	for _, pair := range s.cutOverPairs {
		masterSvrName := pair.MasterSvr.ServerName
		alterSqls = append(alterSqls, pair.DestMaster.getSwitchRouterSql(masterSvrName, true))
		if s.existRemoteSlave {
			slaveSvrName := pair.SlaveSvr.ServerName
			alterSqls = append(alterSqls, pair.DestSlave.getSwitchRouterSql(slaveSvrName, true))
		}
	}
	return alterSqls
}

// ResetRepl 切换完成后清理目标主库的复制元信息（幂等确保复制已停后执行 RESET SLAVE/REPLICA ALL，兼容 MySQL 8.4+）。
func (s *SpiderClusterBackendMigrateCutoverComp) ResetRepl() (err error) {
	for hostPort, destMasterConn := range s.destMasterConn {
		logger.Info("%s: execute stop slave (idempotent) and reset slave all", hostPort)
		if err = destMasterConn.StopSlave(); err != nil {
			return err
		}
		if err = destMasterConn.ResetSlave(true); err != nil {
			return err
		}
	}
	return nil
}

// ============================================================================
// 包内公共辅助函数
// ============================================================================

func validateChecksum(conns map[IPPORT]*native.DbWorker) (err error) {
	for addr, conn := range conns {
		if err = conn.ValidateChecksum(3, true); err != nil {
			logger.Error("%s validate checksum abnormal %s", addr, err.Error())
			return err
		}
	}
	return
}
