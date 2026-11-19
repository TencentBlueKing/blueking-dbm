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
	"context"
	"errors"
	"fmt"
	"path"
	"slices"
	"time"

	"github.com/gofrs/flock"

	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/common/go-pubpkg/mysqlcomm"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components"
	"dbm-services/mysql/db-tools/dbactuator/pkg/core/cst"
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

// LOCK_FILE_NAME cutover lock file name
const LOCK_FILE_NAME = ".cutover.lock"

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
	s.spidersConn, s.masterSpidersLockConn, err = connSpiders(servers)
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
	s.fdLock = flock.New(path.Join(cst.BK_PKG_INSTALL_PATH, LOCK_FILE_NAME))
	return nil
}

// PreCheck TODO
func (s *SpiderClusterBackendMigrateCutoverComp) PreCheck() (err error) {
	if err = s.cutOverPairsParamCheck(); err != nil {
		return err
	}
	// check whether the origin master and the target master replication status is normal
	for addr, conn := range s.destMasterConn {
		var slaveStatus native.ShowSlaveStatusResp
		slaveStatus, err = conn.ShowSlaveStatus()
		if err != nil {
			return err
		}
		logger.Info("the new master %s replication status is %v", addr, slaveStatus)
		if !slaveStatus.ReplSyncIsOk() {
			return fmt.Errorf("%s replication status is abnormal ,IO Thread: %s,SQL Thread:%s", addr,
				slaveStatus.SlaveIORunning,
				slaveStatus.SlaveSQLRunning)
		}
		logger.Info("check the new master:%s synchronization status to be switched is normal", addr)
	}

	// check dest master with dest slave replicate status
	if s.existRemoteSlave {
		logger.Info("check whether the master slave synchronization status to be switched is normal")
		for addr, conn := range s.destSlaveConn {
			var slaveStatus native.ShowSlaveStatusResp
			slaveStatus, err = conn.ShowSlaveStatus()
			if err != nil {
				return err
			}
			logger.Info("the slave %s replication status is %v", addr, slaveStatus)
			if !slaveStatus.ReplSyncIsOk() {
				return fmt.Errorf("%s replication status is abnormal ,IO Thread: %s,SQL Thread:%s", addr,
					slaveStatus.SlaveIORunning,
					slaveStatus.SlaveSQLRunning)
			}
			logger.Info("check the slave:%s synchronization status to be switched is normal", addr)
		}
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

func validateChecksum(conns map[IPPORT]*native.DbWorker) (err error) {
	for addr, conn := range conns {
		if err = conn.ValidateChecksum(3, true); err != nil {
			logger.Error("%s validate checksum abnormal %s", addr, err.Error())
			return err
		}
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

// CutOver cut over
func (s *SpiderClusterBackendMigrateCutoverComp) CutOver() (err error) {
	// get file lock
	if err = s.CutOverCtx.GetFileLock(); err != nil {
		logger.Error("get file lock failed %s", err.Error())
		return err
	}

	var tdbctlNotFlushed bool
	var flushRoutingFailed bool
	// change the central control route
	// release the lock until after performing the rollback routing
	defer func() {
		// 文件锁统一在此释放：内层 defer 保证回滚完成后、函数返回前执行，覆盖所有分支
		defer func() {
			if uerr := s.fdLock.Unlock(); uerr != nil {
				logger.Error("unlock file lock failed %s", uerr.Error())
			}
		}()
		if flushRoutingFailed {
			logger.Error("[不可重试] FLUSH ROUTING 执行失败，部分节点内存路由状态不确定，" +
				"自动回滚已跳过，请人工确认各节点路由状态后执行 TDBCTL CHECK ROUTING 并手动处理")
			return
		}
		rollbackSqls := slices.Concat(s.primaryShardrollbackSqls, s.slaveShardrollbackSqls)
		if err != nil && len(rollbackSqls) > 0 {
			for _, sql := range rollbackSqls {
				logger.Info("执行路由回滚SQL(WITH SYNC): %s", mysqlcomm.CleanSvrPassword(sql))
			}
			_, xerr := s.tdbCtlConn.ExecMore(rollbackSqls)
			if xerr != nil {
				logger.Error("[不可重试] 路由回滚SQL执行失败，mysql.servers 状态不确定，请人工介入: %v", xerr)
				err = fmt.Errorf("%w,rollback err:%w", err, xerr)
				return
			}
			logger.Info("路由回滚成功")
			if tdbctlNotFlushed {
				// 存路由缓存尚未刷新（flushRoutingCache 未执行）
				// 回滚 SQL 已通过 WITH SYNC 恢复，跳过 FLUSH ROUTING CACHE
				logger.Info("内存路由缓存未刷新，回滚 SQL 已通过 WITH SYNC 同步至各 spider 节点 mysql.servers，跳过 FLUSH ROUTING CACHE")
				return
			}
			if ferr := s.flushRoutingCache(); ferr != nil {
				logger.Error("[不可重试] 路由回滚后刷新缓存失败，mysql.servers 已回滚但 spider 内存路由可能未更新，请手动执行 TDBCTL FLUSH ROUTING CACHE: %v", ferr)
				err = fmt.Errorf("%w,flush rollback route err:%w", err, ferr)
				return
			}
			logger.Info("路由回滚并刷新缓存成功")
			// 校验各节点路由与 tdbctl 主节点是否一致
			if _, cerr := s.tdbCtlConn.Exec("TDBCTL CHECK ROUTING;"); cerr != nil {
				logger.Error("[不可重试] 路由回滚后校验失败，各节点路由与 tdbctl 主节点不一致: %v", cerr)
			} else {
				logger.Info("路由回滚校验通过，各节点路由与 tdbctl 主节点一致")
			}
		}
	}()

	// 切换前从中控查询路由快照，切换成功后做真实对比
	svrNamesToTrack := make([]string, 0, len(s.cutOverPairs)*2)
	for _, pair := range s.cutOverPairs {
		svrNamesToTrack = append(svrNamesToTrack, pair.MasterSvr.ServerName)
		if s.existRemoteSlave {
			svrNamesToTrack = append(svrNamesToTrack, pair.SlaveSvr.ServerName)
		}
	}
	beforeSnapshot, snapErr := s.selectServersByNames(svrNamesToTrack)
	if snapErr != nil {
		logger.Warn("切换前路由快照查询失败，切换完成后将无法输出对比信息: %v", snapErr)
	}

	tdbctlNotFlushed = true

	if err = s.flushTablesAtEverySpiderNode(); err != nil {
		logger.Error("[未切换，可重试]: flush tables failed: %v", err)
		return fmt.Errorf("[未切换，可重试]: flush tables failed:%w", err)
	}
	logger.Info("start refreshing the primary spt route")
	if err = s.switchSpt(); err != nil {
		return err
	}

	logger.Info("update tdbctl mysql.servers successfully")
	// lock all spider write
	defer s.UnlockMasterSpiders()
	logger.Info("start locking master spiders")
	if err = s.lockMasterSpidersWrite(); err != nil {
		return err
	}
	logger.Info("lock master spiders successfully,record the location of each instance binlog")
	// check the master slave synchronization status again
	if err = checkReplicationStatus(s.destMasterConn); err != nil {
		return err
	}
	logger.Info("check replication status ok")
	// 成对迁移中 destSlave 已提前挂载在 destMaster 下，无需依赖此处位点重建主从；
	// 因此位点记录仅作排障/审计日志留档，采用受限并发 + 短超时尽力采集，失败不阻断切换。
	s.RecordBinlogPos()
	logger.Info("doing tdbctl flush routing cache ... ")
	if err = s.flushRoutingCache(); err != nil {
		flushRoutingFailed = true
		logger.Error("flush routing cache failed %v,flush routing 刷新次序是：spider-master、spider_slave,"+
			"即使这里失败也可能spider-master 的路由生效，要确认 spider-master 的路由是否生效，如果生效了，就不能回滚了", err)
		return err
	}
	tdbctlNotFlushed = false
	// 切换成功后校验各节点路由与 tdbctl 主节点一致
	if _, cerr := s.tdbCtlConn.Exec("TDBCTL CHECK ROUTING;"); cerr != nil {
		logger.Warn("[切换完成] 路由校验失败，各节点路由与 tdbctl 主节点可能不一致，请手动执行 TDBCTL CHECK ROUTING 确认: %v", cerr)
	} else {
		logger.Info("[切换完成] 路由校验通过，各节点路由与 tdbctl 主节点一致")
	}
	if snapErr == nil {
		s.logRoutingChanges(beforeSnapshot, svrNamesToTrack)
	}
	return nil
}

// StopRepl 停止复制
func (s *SpiderClusterBackendMigrateCutoverComp) StopRepl() (err error) {
	for hostPort, destMasterConn := range s.destMasterConn {
		logger.Info("%s: execute stop slave,reset slave", hostPort)
		if _, err = destMasterConn.ExecMore([]string{"stop slave;", "reset slave all;"}); err != nil {
			return err
		}
	}
	return nil
}

const (
	// recordBinlogPosPerNodeTimeout 单个目标主库执行 SHOW MASTER STATUS 的超时上限（兜底无 readTimeout 的黑洞连接）
	recordBinlogPosPerNodeTimeout = 2 * time.Second
	// recordBinlogPosTotalTimeout 整步位点采集的总耗时硬上限（防止多实例连续超时累加拖长 FTWRL 封写窗口）
	recordBinlogPosTotalTimeout = 4 * time.Second
)

// RecordBinlogPos 串行记录各目标主库在切换封写窗口内的 binlog 位点日志。
// 该步骤在 Master Spider 持有 FTWRL 全局读锁期间执行，仅用于排障与审计留档；
// 通过单实例短超时（2s）及整步总超时（4s）兜底异常挂起连接，单实例报错仅记录 Warn 并继续处理后续实例，不阻断切换。
func (s *SpiderClusterBackendMigrateCutoverComp) RecordBinlogPos() {
	s.recordBinlogPos(recordBinlogPosPerNodeTimeout, recordBinlogPosTotalTimeout)
}

// recordBinlogPos 在总超时预算内逐个查询并输出各目标主库的位点信息及统计日志。
func (s *SpiderClusterBackendMigrateCutoverComp) recordBinlogPos(
	perNodeTimeout time.Duration,
	totalTimeout time.Duration,
) {
	totalNodes := len(s.destMasterConn)
	if totalNodes == 0 {
		logger.Info("record binlog pos skipped: destMasterConn is empty")
		return
	}
	stepStart := time.Now()
	logger.Info("start recording binlog pos on %d dest master instances (per_node_timeout=%s, total_timeout=%s)",
		totalNodes, perNodeTimeout, totalTimeout)

	totalCtx, totalCancel := context.WithTimeout(context.Background(), totalTimeout)
	defer totalCancel()

	var succeeded, failed int
	for hostPort, destMasterConn := range s.destMasterConn {
		if err := totalCtx.Err(); err != nil {
			skipped := totalNodes - succeeded - failed
			logger.Warn("record binlog pos total timeout (%s) reached, skipping remaining %d instances: %v",
				totalTimeout, skipped, err)
			break
		}
		nodeStart := time.Now()
		logger.Info("record %s master status (timeout=%s)", hostPort, perNodeTimeout)
		// 基于 totalCtx 派生单节点超时，同时受单实例超时与整步剩余总预算双重约束；显式调用 instCancel 避免循环内堆积 defer
		instCtx, instCancel := context.WithTimeout(totalCtx, perNodeTimeout)
		pos, qerr := destMasterConn.ShowMasterStatusContext(instCtx)
		instCancel()
		elapsed := time.Since(nodeStart).Round(time.Millisecond)
		if qerr != nil {
			failed++
			logger.Warn("%s show master status failed %s (elapsed=%s)", hostPort, qerr.Error(), elapsed)
			continue
		}
		succeeded++
		logger.Info("%s,current pos is  binlog_file:%s,binlog_pos:%d,gtid_executed:%s (elapsed=%s)",
			hostPort, pos.File, pos.Position, pos.ExecutedGtidSet, elapsed)
	}

	skipped := totalNodes - succeeded - failed
	logger.Info("record binlog pos finished: total=%d, succeeded=%d, failed=%d, skipped=%d, total_elapsed=%s",
		totalNodes, succeeded, failed, skipped, time.Since(stepStart).Round(time.Millisecond))
}

// switchSpt 切换主分片 with sync
// 切换主分片SQL 会同步写入 tdbctl 和各 spider 节点的 mysql.servers 但是并不会立即生效，需要执行 flush routing cache 后才会生效
func (s *SpiderClusterBackendMigrateCutoverComp) switchSpt() (err error) {
	logger.Info("start switch master spt ...")
	var alterSqls []string
	for _, pair := range s.cutOverPairs {
		masterSvrName := pair.MasterSvr.ServerName
		alterSql := pair.DestMaster.getSwitchRouterSql(masterSvrName, true)
		logger.Info("will execute  master spt switch sql:%s", mysqlcomm.CleanSvrPassword(alterSql))
		alterSqls = append(alterSqls, alterSql)
		if s.existRemoteSlave {
			slaveSvrName := pair.SlaveSvr.ServerName
			alterSql := pair.DestSlave.getSwitchRouterSql(slaveSvrName, true)
			logger.Info("will execute slave spt switch sql:%s", mysqlcomm.CleanSvrPassword(alterSql))
			alterSqls = append(alterSqls, alterSql)
		}
	}
	if _, err = s.tdbCtlConn.ExecMore(alterSqls); err != nil {
		return
	}
	return err
}
