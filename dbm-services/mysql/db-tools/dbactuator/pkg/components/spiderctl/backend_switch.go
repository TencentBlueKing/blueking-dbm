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
	"context"
	"database/sql"
	"database/sql/driver"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/rand/v2"
	"os"
	"path"
	"regexp"
	"strings"
	"sync"
	"time"

	"github.com/go-sql-driver/mysql"
	"github.com/gofrs/flock"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/common/go-pubpkg/mysqlcomm"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components"
	"dbm-services/mysql/db-tools/dbactuator/pkg/core/cst"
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

// CutOverCtx TODO
type CutOverCtx struct {
	tdbCtlConn  *native.TdbctlDbWork
	spidersConn map[string]*native.DbWorker
	// 加锁解锁只能在一个连接内，仅包含 master spider 节点
	masterSpidersLockConn    map[string]*sql.Conn
	ipPortServersMap         map[IPPORT]native.Server
	svrNameServersMap        map[SVRNAME]native.Server
	newMasterPosInfos        map[string]native.MasterStatusResp
	sysUsers                 []string
	primaryShardrollbackSqls []string
	slaveShardrollbackSqls   []string
	fd                       *os.File //  持久化回滚sql
	primaryShardSwitchSqls   []string
	slaveShardSwitchSqls     []string
	fdLock                   *flock.Flock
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
	r.spidersConn, r.masterSpidersLockConn, err = connSpiders(servers)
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
	r.fdLock = flock.New(path.Join(cst.BK_PKG_INSTALL_PATH, fmt.Sprintf("%s.%d", LOCK_FILE_NAME, r.Params.Port)))
	return nil
}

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

	// SwitchSlaveRoute 流程不涉及 Spider 加锁/检查，无需建立 spidersConn 与 masterSpidersLockConn，避免连接泄漏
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
	r.fdLock = flock.New(path.Join(cst.BK_PKG_INSTALL_PATH, fmt.Sprintf("%s.%d", LOCK_FILE_NAME, r.Params.Port)))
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

// connSpiders TODO
func connSpiders(servers []native.Server) (conns map[string]*native.DbWorker, lockConns map[string]*sql.Conn,
	err error) {
	conns = make(map[string]*native.DbWorker)
	lockConns = make(map[string]*sql.Conn)
	spiderPrefixReg := regexp.MustCompile(native.SPIDER_PREFIX)
	for _, server := range servers {
		if !spiderPrefixReg.MatchString(server.ServerName) {
			continue
		}
		conn, err := native.InsObject{
			Host: server.Host,
			Port: server.Port,
			User: server.Username,
			Pwd:  server.Password,
		}.Conn()
		if err != nil {
			return nil, nil, err
		}
		key := fmt.Sprintf("%s:%d", server.Host, server.Port)
		conns[key] = conn
		// SPIDER_SLAVE 节点不参与切换加锁，跳过
		if native.SvrNameIsSlaveSpiderShard(server.ServerName) {
			continue
		}
		sqlConn, err := conn.Db.Conn(context.Background())
		if err != nil {
			logger.Error("failed to get a persistent connection: %w", err.Error())
			return nil, nil, err
		}
		lockConns[key] = sqlConn
	}
	return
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

func checkReplicationStatus(conns map[IPPORT]*native.DbWorker) (err error) {
	for addr, conn := range conns {
		logger.Info("check replicate status...")
		slaveStatus, err := conn.ShowSlaveStatus()
		if err != nil {
			return err
		}
		if !slaveStatus.ReplSyncIsOk() {
			return fmt.Errorf("[%s] replication status is abnormal ,IO Thread: %s,SQL Thread:%s", addr,
				slaveStatus.SlaveIORunning,
				slaveStatus.SlaveSQLRunning)
		}
		err = cmutil.Retry(cmutil.RetryConfig{
			DelayTime: 1 * time.Second,
			Times:     20,
		}, func() error {
			logger.Info("waiting for the slave to be fully synchronized...")
			return conn.CheckDelayBytesToZero()
		})
		if err != nil {
			logger.Error("[%s]check delay bytes failed: %s", addr, err.Error())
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

// IPPORT TODO
type IPPORT = string

// SVRNAME TODO
type SVRNAME = string

func transServersToMap(servers []native.Server) (map[IPPORT]native.Server, map[SVRNAME]native.Server) {
	m := make(map[IPPORT]native.Server)
	sm := make(map[string]native.Server)
	for _, server := range servers {
		key := fmt.Sprintf("%s:%d", server.Host, server.Port)
		m[key] = server
		sm[server.ServerName] = server
	}
	return m, sm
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

// CutOver cut over
func (r *SpiderClusterBackendSwitchComp) CutOver() (err error) {
	var tdbctlNotFlushed bool
	var flushRoutingFailed bool
	// routeAltered 标记是否已开始修改中控路由表；Step 1 flushTables 失败时路由尚未变更，不应触发回滚 SQL
	var routeAltered bool
	// get file lock
	if err = r.CutOverCtx.GetFileLock(); err != nil {
		logger.Error("get file lock failed %s", err.Error())
		return err
	}
	defer func() {
		if uerr := r.fdLock.Unlock(); uerr != nil {
			logger.Error("unlock file lock failed %s", uerr.Error())
		}
	}()

	logger.Info("the switching operation will be performed")
	// 注册路由回滚逻辑：仅在已开始变更路由且切换失败时自动回滚
	defer func() {
		if flushRoutingFailed {
			logger.Error("[不可重试] FLUSH ROUTING 执行失败，部分节点内存路由状态不确定，" +
				"自动回滚已跳过，请人工确认各节点路由状态后执行 TDBCTL CHECK ROUTING 并手动处理")
			return
		}
		if err != nil && !routeAltered {
			logger.Info("[未切换] 尚未修改路由表，跳过路由回滚")
			return
		}
		if err != nil && len(r.primaryShardrollbackSqls) > 0 {
			for _, sql := range r.primaryShardrollbackSqls {
				logger.Info("执行路由回滚SQL(WITH SYNC): %s", mysqlcomm.CleanSvrPassword(sql))
			}
			if _, rerr := r.tdbCtlConn.ExecMore(r.primaryShardrollbackSqls); rerr != nil {
				logger.Error("[不可重试] 路由回滚SQL执行失败，mysql.servers 状态不确定，请人工介入: %v", rerr)
				return
			}
			logger.Info("路由回滚成功")
			// 表示只是在tdbctl层面更改了,并没有刷新路由
			// 只需回滚中控的路由即可
			if tdbctlNotFlushed {
				logger.Info("路由刷新操作未执行，不需要执行flush路由操作")
				return
			}
			if ferr := r.flushRoutingCache(); ferr != nil {
				logger.Error("[不可重试] 路由回滚后刷新缓存失败，mysql.servers 已回滚但 spider 内存路由可能未更新，请手动执行 TDBCTL FLUSH ROUTING CACHE: %v", ferr)
				return
			}
			logger.Info("flush rollback route successfully~")
			// 校验各节点路由与 tdbctl 主节点是否一致
			if _, cerr := r.tdbCtlConn.Exec("TDBCTL CHECK ROUTING;"); cerr != nil {
				logger.Error("[不可重试] 路由回滚后校验失败，各节点路由与 tdbctl 主节点不一致: %v", cerr)
			} else {
				logger.Info("路由回滚校验通过，各节点路由与 tdbctl 主节点一致")
			}
		}
	}()

	// 切换前从中控查询路由快照，切换成功后做真实对比
	svrNamesToTrack := make([]string, 0, len(r.realSwitchSvrPairs)*2)
	for _, pair := range r.realSwitchSvrPairs {
		svrNamesToTrack = append(svrNamesToTrack, pair.MptName, pair.SptName)
	}
	beforeSnapshot, snapErr := r.selectServersByNames(svrNamesToTrack)
	if snapErr != nil {
		logger.Warn("切换前路由快照查询失败，切换完成后将无法输出对比信息: %v", snapErr)
	}

	if r.Params.Force {
		err = r.cutOverForce(&tdbctlNotFlushed, &flushRoutingFailed, &routeAltered)
	} else {
		err = r.cutOverNormal(&tdbctlNotFlushed, &flushRoutingFailed, &routeAltered)
	}
	if err != nil {
		return err
	}
	logger.Info("已经完成,已经刷新了路由")
	// 切换成功后校验各节点路由与 tdbctl 主节点一致
	if _, cerr := r.tdbCtlConn.Exec("TDBCTL CHECK ROUTING;"); cerr != nil {
		logger.Warn("[切换完成] 路由校验失败，各节点路由与 tdbctl 主节点可能不一致，请先检查差异: %v", cerr)
	} else {
		logger.Info("[切换完成] 路由校验通过，各节点路由与 tdbctl 主节点一致")
	}
	if snapErr == nil {
		r.logRoutingChanges(beforeSnapshot, svrNamesToTrack)
	}
	return err
}

// cutOverForce 强制切换模式：跳过 flush tables、锁定Spider、复制状态检查
func (r *SpiderClusterBackendSwitchComp) cutOverForce(
	tdbctlNotFlushed *bool,
	flushRoutingFailed *bool,
	routeAltered *bool,
) (err error) {
	logger.Info("force switch mode: skip flush tables, lock spider and replication check")

	*tdbctlNotFlushed = true
	// 在开始执行 ALTER NODE 前标记 routeAltered，避免多条 SQL 中途失败时漏掉前序分片的回滚
	*routeAltered = true
	// 执行路由切换SQL
	if _, err = r.tdbCtlConn.ExecMore(r.primaryShardSwitchSqls); err != nil {
		return err
	}

	// 记录binlog位置
	logger.Info("record the location of each node binlog")
	if err = r.recordBinLogPos(); err != nil {
		return err
	}

	// flush 到中控生效
	logger.Info("execute:tdbctl flush routing force")
	err = r.flushRoutingForce()
	if err != nil {
		*flushRoutingFailed = true
		return err
	}
	*tdbctlNotFlushed = false
	*flushRoutingFailed = false
	return nil
}

// selectServersByNames 从中控查询指定 ServerName 的路由快照，返回 map[ServerName]Server
func (c *CutOverCtx) selectServersByNames(names []string) (map[string]native.Server, error) {
	servers, err := c.tdbCtlConn.SelectServers()
	if err != nil {
		return nil, err
	}
	nameSet := make(map[string]struct{}, len(names))
	for _, n := range names {
		nameSet[n] = struct{}{}
	}
	result := make(map[string]native.Server, len(names))
	for _, s := range servers {
		if _, ok := nameSet[s.ServerName]; ok {
			result[s.ServerName] = s
		}
	}
	return result, nil
}

// logRoutingChanges 查询中控当前路由，与切换前快照对比后输出日志
func (c *CutOverCtx) logRoutingChanges(beforeSnapshot map[string]native.Server, svrNames []string) {
	afterSnapshot, err := c.selectServersByNames(svrNames)
	if err != nil {
		logger.Warn("[切换完成] 查询切换后路由失败，无法输出对比信息: %v", err)
		return
	}
	logger.Info("[切换完成] 路由变更汇总（来自中控 mysql.servers），共 %d 个节点:", len(svrNames))
	for _, name := range svrNames {
		before, ok1 := beforeSnapshot[name]
		after, ok2 := afterSnapshot[name]
		if !ok1 || !ok2 {
			logger.Warn("[切换完成] %s: 路由信息不完整，跳过", name)
			continue
		}
		beforeEndpoint := fmt.Sprintf("%s:%d", before.Host, before.Port)
		afterEndpoint := fmt.Sprintf("%s:%d", after.Host, after.Port)
		logger.Info("[切换完成] %s: %s -> %s", name, beforeEndpoint, afterEndpoint)
	}
}

// cutOverNormal 正常切换模式：完整的安全检查流程
func (r *SpiderClusterBackendSwitchComp) cutOverNormal(
	tdbctlNotFlushed *bool,
	flushRoutingFailed *bool,
	routeAltered *bool,
) (err error) {
	*tdbctlNotFlushed = true
	// Step 1: 在每个Spider节点执行 flush tables
	if err = r.flushTablesAtEverySpiderNode(); err != nil {
		logger.Error("[未切换，可重试]: flush tables failed: %v", err)
		return err
	}
	// Step 2: 执行路由切换SQL（开始修改路由前标记 routeAltered，确保部分分片成功时能触发自动回滚）
	*routeAltered = true
	logger.Info("执行 TDBCTL ALTER NODE WITH SYNC，路由变更将写入 tdbctl 及各 spider 节点 mysql.servers（内存路由缓存将在 Step 5 统一刷新）...")
	if _, err = r.tdbCtlConn.ExecMore(r.primaryShardSwitchSqls); err != nil {

		return err
	}
	logger.Info("[已变更-自动保护] 路由切换SQL(WITH SYNC)执行成功，SPT路由已写入 tdbctl 及各 spider 节点 mysql.servers；若后续步骤失败将自动触发回滚")
	// Step 3: 锁定所有 Master Spider 写入并检查复制状态。
	// 必须在加锁前注册解锁 defer：既覆盖加锁失败退出后的兜底清理，也保证 cutOverNormal 返回时先释放 FTWRL，
	// 再触发外层 CutOver 的路由回滚 FLUSH ROUTING CACHE（避免回滚刷路由时与未释放的 FTWRL 自死锁）。
	defer func() {
		if uerr := r.UnlockMasterSpiders(); uerr != nil {
			logger.Error("unlock failed: %v", uerr)
		} else {
			logger.Info("unlock master spiders successfully")
		}
	}()
	logger.Info("准备锁定所有 Master Spider 节点，开始锁定...")
	if err = r.lockMasterSpidersWrite(); err != nil {
		logger.Error("锁定所有 Master Spider 节点失败: %v", err)
		return err
	}
	logger.Info("Spider节点锁定成功，开始检查复制状态")
	if err = checkReplicationStatus(r.slavesConn); err != nil {
		return err
	}

	// Step 4: 记录binlog位置
	logger.Info("record the location of each node binlog")
	if err = r.recordBinLogPos(); err != nil {
		return err
	}

	// Step 5: flush 到中控生效
	logger.Info("执行 TDBCTL FLUSH ROUTING CACHE，刷新各节点内存路由缓存使切换生效...")
	if err = r.flushRoutingCache(); err == nil {
		logger.Info("flush routing cache successfully")
		*tdbctlNotFlushed = false
		return nil
	}
	// flushRoutingCache 失败：FLUSH ROUTING 按 spider_master→spider_slave 串行执行，
	// 部分节点内存路由可能已生效，立即标记不可回滚，避免 defer 误触发自动回滚
	*flushRoutingFailed = true
	logger.Warn("flush routing cache failed %v，部分节点路由可能已生效，尝试 flush routing force 补救...", err)
	logger.Info("执行 TDBCTL FLUSH ROUTING FORCE，刷新各节点内存路由缓存使切换生效...")
	err = r.flushRoutingForce()
	if err != nil {
		logger.Error("flush routing force failed %v,flush routing 刷新次序是：spider-master、spider_slave,"+
			"即使这里失败也可能spider-master 的路由生效，要确认 spider-master 的路由是否生效，如果生效了，就不能回滚了", err)
		return err
	}
	// flushRoutingForce 成功补救：所有节点路由已全部刷新，状态确定，恢复可回滚标志
	*flushRoutingFailed = false
	*tdbctlNotFlushed = false
	return nil
}

// CutOverSlave 切换从分片路由并刷新中控路由缓存。
// 通过与主分片切换共用同一个文件锁 fdLock，保证同中控节点上多批次路由变更互斥执行。
func (r *SpiderClusterBackendSwitchComp) CutOverSlave() (err error) {
	if len(r.slaveShardSwitchSqls) == 0 {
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

	if _, err = r.tdbCtlConn.ExecMore(r.slaveShardSwitchSqls); err != nil {
		logger.Error("执行切换从分片路由失败: %v", err)
		return err
	}
	// flush 到中控生效
	logger.Info("执行:tdbctl flush routing cache")
	err = r.flushRoutingCache()
	if err == nil {
		logger.Info("switch slave successfully,execute flush routing cache successfully")
		return nil
	}
	logger.Warn("execute flush routing cache failed %s", err.Error())
	logger.Info("try flush routing force")
	return r.flushRoutingForce()
}

// PersistenceRollbackFile 持久化需要回滚的切换路由的SQL文件
func (r *SpiderClusterBackendSwitchComp) PersistenceRollbackFile() (err error) {
	var masterRbSqls, slaveRbSqls, w []string
	for _, ins_pair := range r.realSwitchSvrPairs {
		// 回滚时必须带 WITH SYNC，确保回滚路由同步写入各 spider 节点的 mysql.servers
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

func buildSwitchSlaveSptRtSQLFileName(taskId string, batchId int) string {
	return fmt.Sprintf(".%s_%d_switch_slave_spt.sql", taskId, batchId)
}

// OutputBinLogPosCtx output the instance binlog position ctx
func (r *SpiderClusterBackendSwitchComp) OutputBinLogPosCtx() (err error) {
	return components.PrintOutputCtx(r.newMasterPosInfos)
}

func (r *SpiderClusterBackendSwitchComp) recordBinLogPos() (err error) {
	r.newMasterPosInfos = make(map[string]native.MasterStatusResp)
	for _, swpair := range r.Params.SwitchPairs {
		addr := swpair.Slave.IpPort()
		conn, ok := r.slavesConn[addr]
		if !ok {
			return fmt.Errorf("get  %s conn failed", addr)
		}
		pos, err := conn.ShowMasterStatus()
		if err != nil {
			return err
		}
		// ShowMasterStatus 在查无结果（如未开启 binlog）时返回空结构且 err=nil，必须拦截防止无 binlog 节点被切为主库
		if pos.File == "" {
			return fmt.Errorf("show master status on %s returned empty binlog file (binlog may be disabled)", addr)
		}
		logger.Info("%s,current pos is binlog_file:%s,binlog_pos:%d,gitid_sets:%s", addr, pos.File,
			pos.Position,
			pos.ExecutedGtidSet)
		r.newMasterPosInfos[addr] = pos
	}
	return nil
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

// StopRepl stop slave repl
func (r *SpiderClusterBackendSwitchComp) StopRepl() (err error) {
	for _, swpair := range r.Params.SwitchPairs {
		conn, ok := r.slavesConn[swpair.Slave.IpPort()]
		if !ok {
			return fmt.Errorf("get  %s conn failed", swpair.Slave.IpPort())
		}
		if _, err = conn.ExecMore([]string{"stop slave;", "reset slave all;"}); err != nil {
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

// GetFileLock get file lock
func (c *CutOverCtx) GetFileLock() (err error) {
	logger.Info("get file lock ...")
	err = cmutil.Retry(cmutil.RetryConfig{
		Times: 300,
		// nolint
		DelayTime: time.Duration(rand.IntN(100)+200) * time.Millisecond,
	}, func() (err error) {
		locked, err := c.fdLock.TryLock()
		if err != nil {
			return err
		}
		if !locked {
			return fmt.Errorf("lock file failed,try it later")
		}
		logger.Info("get file lock successfully~")
		return nil
	})
	return err
}

func (c *CutOverCtx) getSysUsers(servers []native.Server, sysUsers []string) {
	for _, server := range servers {
		sysUsers = append(sysUsers, server.Username)
	}
	// get sys user
	c.sysUsers = cmutil.RemoveDuplicate(sysUsers)
	logger.Info("system user: %v", c.sysUsers)
}

func (c *CutOverCtx) getSlaveSptServers() (slaveSptServers []native.Server) {
	for svrName, server := range c.svrNameServersMap {
		if native.SvrNameIsSlaveShard(svrName) {
			slaveSptServers = append(slaveSptServers, server)
		}
	}
	return
}

func (c *CutOverCtx) getSlaveSpiderServers() (slaveSpiderServers []native.Server) {
	for svrName, server := range c.svrNameServersMap {
		if native.SvrNameIsSlaveSpiderShard(svrName) {
			slaveSpiderServers = append(slaveSpiderServers, server)
		}
	}
	return
}

// CheckSpiderAppProcesslist  check spider app processlist
func (c *CutOverCtx) CheckSpiderAppProcesslist() (err error) {
	for addr, spider_conn := range c.spidersConn {
		pls, err := spider_conn.ShowApplicationProcesslist(c.sysUsers)
		if err != nil {
			return err
		}
		if len(pls) > 0 {
			return fmt.Errorf("spider: %s have application processlist %v", addr, pls)
		}
	}
	return
}

// Spider 锁与刷表操作超时配置（定义为包级变量以便单元测试注入毫秒级超时，生产环境使用以下默认值）。
var (
	// spiderSetupOpTimeout 会话参数设置（set lock_wait_timeout）、SELECT 1 探活及重借连接的单步超时
	spiderSetupOpTimeout = 5 * time.Second
	// spiderFTWRLOpTimeout 客户端等待 FTWRL 的兜底超时；必须大于服务端 lock_wait_timeout=10s，
	// 使常规慢查询阻塞由服务端在 10s 温和返回 Error 1205（保持 *sql.Conn 连接可用），仅在宿主机/网络黑洞时由 15s 客户端超时兜底断连
	spiderFTWRLOpTimeout = 15 * time.Second
	// spiderFlushOpTimeout 单次无锁 FLUSH TABLES 清理表缓存的超时
	spiderFlushOpTimeout = 10 * time.Second
	// spiderUnlockOpTimeout 单次 UNLOCK TABLES 释放表锁的超时
	spiderUnlockOpTimeout = 5 * time.Second
	// spiderLockRetryDelay 整轮加锁重试及刷表/解锁单节点重试的等待间隔
	spiderLockRetryDelay = 1 * time.Second
)

// spiderLockMaxRounds Master Spider 整轮原子加锁的最大尝试轮数
const spiderLockMaxRounds = 3

// lockMasterSpidersWrite 按“整轮全有或全无”的原子语义并发对所有 Master Spider 节点加全局读锁（FTWRL），最多重试 3 轮。
//
// 设计原因：若按单节点各自独立重试 3 次，慢节点会耗时约 32s，导致已提前锁成功的其他 Spider 节点陪绑封写 32s。
// 改为整轮并发后，任一节点在当前轮次失败会立即并发释放本轮已加锁节点，放开业务写入；
// 随后在主协程探活并从 spidersConn 重借失活连接，间隔 1s 再发起下一轮并发加锁。
func (c *CutOverCtx) lockMasterSpidersWrite() error {
	totalNodes := len(c.masterSpidersLockConn)
	if totalNodes == 0 {
		logger.Info("lock master spiders skipped: masterSpidersLockConn is empty")
		return nil
	}
	stepStart := time.Now()
	logger.Info("start locking %d master spider nodes concurrently (limit=%d, max_rounds=%d, server_lock_wait_timeout=10s, client_timeout=%s)",
		totalNodes, defaultSpiderParallelLimit, spiderLockMaxRounds, spiderFTWRLOpTimeout)

	var lastErr error
	for round := 1; round <= spiderLockMaxRounds; round++ {
		roundStart := time.Now()
		logger.Info("[round %d/%d] starting concurrent FTWRL across %d master spider nodes",
			round, spiderLockMaxRounds, totalNodes)

		lockedConns, failedAddrs, roundErr := c.tryLockMasterSpidersOneRound(round)
		roundElapsed := time.Since(roundStart).Round(time.Millisecond)
		if roundErr == nil {
			logger.Info("[round %d/%d] all %d master spider nodes locked successfully (round_elapsed=%s, total_elapsed=%s)",
				round, spiderLockMaxRounds, totalNodes, roundElapsed, time.Since(stepStart).Round(time.Millisecond))
			return nil
		}
		lastErr = roundErr
		logger.Warn("[round %d/%d] lock master spiders failed (locked=%d, failed=%d, failed_nodes=%v, round_elapsed=%s): %v",
			round, spiderLockMaxRounds, len(lockedConns), len(failedAddrs), failedAddrs, roundElapsed, roundErr)

		// 本轮存在失败节点：优先释放本轮已取得 FTWRL 的节点；若解锁本身失败则服务端锁状态未知，立即熔断终止重试
		if rerr := c.rollbackLockedSpiders(round, lockedConns); rerr != nil {
			logger.Error("[round %d/%d] aborting lock retries due to unconfirmed rollback unlock: %v",
				round, spiderLockMaxRounds, rerr)
			return fmt.Errorf("round %d/%d lock failed (%w) and rollback unlock failed: %w",
				round, spiderLockMaxRounds, roundErr, rerr)
		}
		if round == spiderLockMaxRounds {
			break
		}
		// 仅在主协程同步检查并替换失活的 *sql.Conn，避免并发读写 c.masterSpidersLockConn
		if cerr := c.refreshBrokenSpiderLockConns(round, failedAddrs); cerr != nil {
			logger.Error("[round %d/%d] aborting lock retries because broken spider lockConn could not be refreshed: %v",
				round, spiderLockMaxRounds, cerr)
			return fmt.Errorf("round %d/%d lock failed (%w) and refresh lock conn failed: %w",
				round, spiderLockMaxRounds, roundErr, cerr)
		}
		logger.Warn("[round %d/%d] partial FTWRL rolled back and connections verified, sleeping %s before round %d",
			round, spiderLockMaxRounds, spiderLockRetryDelay, round+1)
		time.Sleep(spiderLockRetryDelay)
	}
	logger.Error("lock master spiders exhausted all %d rounds (total_elapsed=%s): %v",
		spiderLockMaxRounds, time.Since(stepStart).Round(time.Millisecond), lastErr)
	return lastErr
}

// tryLockMasterSpidersOneRound 执行单轮并发加锁，返回本轮已成功持锁的连接表、失败节点地址列表及汇总错误。
//
// 注意：此处故意传入 context.Background() 而不使用“任一失败即联动 cancel”的共享 ctx——
// 因为在 database/sql 中一旦通过客户端 ctx 取消正在执行的 *sql.Conn 请求，go-sql-driver 会直接断开底层 TCP 连接并将该 *sql.Conn 永久标坏；
// 不联动取消可让其他在途节点通过服务端 lock_wait_timeout=10s 正常返回，最大限度保留健康的专用连接供下一轮复用。
func (c *CutOverCtx) tryLockMasterSpidersOneRound(round int) (map[string]*sql.Conn, []string, error) {
	var (
		mu          sync.Mutex
		lockedConns = make(map[string]*sql.Conn, len(c.masterSpidersLockConn))
		failedAddrs []string
	)
	err := parallelForEach(context.Background(), c.masterSpidersLockConn, defaultSpiderParallelLimit,
		func(_ context.Context, addr string, lockConn *sql.Conn) error {
			nodeStart := time.Now()
			logger.Info("[round %d/%d] spider %s: setting lock_wait_timeout=10 and acquiring FTWRL",
				round, spiderLockMaxRounds, addr)

			// 会话级 lock_wait_timeout 必须在与 FTWRL 相同的专用 *sql.Conn 上执行才生效
			setupCtx, setupCancel := context.WithTimeout(context.Background(), spiderSetupOpTimeout)
			_, serr := lockConn.ExecContext(setupCtx, "set lock_wait_timeout = 10;")
			setupCancel()
			if serr != nil {
				elapsed := time.Since(nodeStart).Round(time.Millisecond)
				logger.Warn("[round %d/%d] spider %s: set lock_wait_timeout=10 failed (elapsed=%s): %v",
					round, spiderLockMaxRounds, addr, elapsed, serr)
				mu.Lock()
				failedAddrs = append(failedAddrs, addr)
				mu.Unlock()
				return fmt.Errorf("set lock_wait_timeout at %s failed,err:%w", addr, serr)
			}

			ftwrlStart := time.Now()
			lockCtx, lockCancel := context.WithTimeout(context.Background(), spiderFTWRLOpTimeout)
			_, lerr := lockConn.ExecContext(lockCtx, "flush table with read lock;")
			lockCancel()
			if lerr != nil {
				logger.Warn("[round %d/%d] spider %s: flush table with read lock failed (ftwrl_elapsed=%s, total_elapsed=%s): %v",
					round, spiderLockMaxRounds, addr,
					time.Since(ftwrlStart).Round(time.Millisecond),
					time.Since(nodeStart).Round(time.Millisecond), lerr)
				mu.Lock()
				failedAddrs = append(failedAddrs, addr)
				mu.Unlock()
				return fmt.Errorf("lock tables at %s,err:%w", addr, lerr)
			}

			logger.Info("[round %d/%d] spider %s: acquired FTWRL successfully (elapsed=%s)",
				round, spiderLockMaxRounds, addr, time.Since(nodeStart).Round(time.Millisecond))
			mu.Lock()
			lockedConns[addr] = lockConn
			mu.Unlock()
			return nil
		})
	return lockedConns, failedAddrs, err
}

// rollbackLockedSpiders 并发释放单轮加锁失败时已取得 FTWRL 的节点。
// 解锁成功后不调用 lockConn.Close()，因为 (*sql.Conn).Close() 会使该连接句柄永久变为 sql.ErrConnDone 而无法在下一轮重试中复用；
// 若某节点连回滚解锁都失败，则在主协程强制关闭其底层连接池断开服务端会话，并返回错误终止后续重试。
func (c *CutOverCtx) rollbackLockedSpiders(round int, lockedConns map[string]*sql.Conn) error {
	if len(lockedConns) == 0 {
		logger.Info("[round %d/%d] no spider node acquired FTWRL in this failed round, skip rollback unlock",
			round, spiderLockMaxRounds)
		return nil
	}
	logger.Warn("[round %d/%d] rolling back FTWRL on %d already-locked spider nodes",
		round, spiderLockMaxRounds, len(lockedConns))

	var (
		mu               sync.Mutex
		unconfirmedAddrs []string
	)
	err := parallelForEach(context.Background(), lockedConns, defaultSpiderParallelLimit,
		func(_ context.Context, addr string, lockConn *sql.Conn) error {
			ustart := time.Now()
			uctx, ucancel := context.WithTimeout(context.Background(), spiderUnlockOpTimeout)
			_, uerr := lockConn.ExecContext(uctx, "unlock tables")
			ucancel()
			elapsed := time.Since(ustart).Round(time.Millisecond)
			if uerr != nil {
				logger.Error("[round %d/%d] spider %s: rollback unlock tables failed (elapsed=%s): %v",
					round, spiderLockMaxRounds, addr, elapsed, uerr)
				mu.Lock()
				unconfirmedAddrs = append(unconfirmedAddrs, addr)
				mu.Unlock()
				return fmt.Errorf("rollback unlock tables at %s failed,err:%w", addr, uerr)
			}
			logger.Info("[round %d/%d] spider %s: rollback unlock tables succeeded (elapsed=%s)",
				round, spiderLockMaxRounds, addr, elapsed)
			return nil
		})
	// 统一在并发结束后由主协程移除并强关失联节点，保证 masterSpidersLockConn map 无并发写
	for _, addr := range unconfirmedAddrs {
		logger.Error("[round %d/%d] spider %s: force closing lockConn and db pool after rollback unlock failure",
			round, spiderLockMaxRounds, addr)
		c.forceCloseSpiderLockNode(addr)
	}
	return err
}

// refreshBrokenSpiderLockConns 在主协程逐一探活本轮加锁失败节点的专用 *sql.Conn。
// *sql.Conn 绑定单一物理连接，一旦因客户端 ctx 超时（15s）或网络闪断被标为坏连接便无法自动重连；
// 此时关闭旧句柄并从底层 spidersConn 连接池重新借出新 *sql.Conn 替换，用 SELECT 1 而非 Ping 以兼容 Spider 协议与单元测试驱动。
func (c *CutOverCtx) refreshBrokenSpiderLockConns(round int, failedAddrs []string) error {
	for _, addr := range failedAddrs {
		lockConn, ok := c.masterSpidersLockConn[addr]
		if !ok || lockConn == nil {
			continue
		}
		pctx, pcancel := context.WithTimeout(context.Background(), spiderSetupOpTimeout)
		_, perr := lockConn.ExecContext(pctx, "SELECT 1")
		pcancel()
		if perr == nil {
			// 服务端普通报错（如 Error 1205 锁等待超时）不会破坏 TCP 会话，原连接可直接用于下一轮
			logger.Info("[round %d/%d] spider %s: lockConn health check (SELECT 1) passed, reusing existing connection",
				round, spiderLockMaxRounds, addr)
			continue
		}
		logger.Warn("[round %d/%d] spider %s: lockConn health check failed (%v), closing and re-borrowing from spidersConn",
			round, spiderLockMaxRounds, addr, perr)
		_ = lockConn.Close()
		worker, wok := c.spidersConn[addr]
		if !wok || worker == nil || worker.Db == nil {
			delete(c.masterSpidersLockConn, addr)
			return fmt.Errorf("spider %s lock conn broken (%w) and spidersConn unavailable", addr, perr)
		}
		cctx, ccancel := context.WithTimeout(context.Background(), spiderSetupOpTimeout)
		newConn, cerr := worker.Db.Conn(cctx)
		ccancel()
		if cerr != nil {
			logger.Error("[round %d/%d] spider %s: re-borrow lockConn failed (%v), force closing db pool",
				round, spiderLockMaxRounds, addr, cerr)
			worker.Close()
			delete(c.masterSpidersLockConn, addr)
			return fmt.Errorf("re-acquire spider %s lock conn failed: %w", addr, cerr)
		}
		c.masterSpidersLockConn[addr] = newConn
		logger.Info("[round %d/%d] spider %s: re-borrowed fresh lockConn successfully",
			round, spiderLockMaxRounds, addr)
	}
	return nil
}

// forceCloseSpiderLockNode 强制销毁指定 Spider 节点的专用持锁连接与底层 *sql.DB 连接池（仅允许在主协程调用）。
// 仅调用 (*sql.Conn).Close() 只会将未标坏的连接归还到 *sql.DB 空闲池，服务端会话不断开则 FTWRL 仍会残留；
// 同步关闭 spidersConn[addr] 连接池可确保物理 TCP 连接被切断，使服务端立即释放该会话持有的全局读锁。
func (c *CutOverCtx) forceCloseSpiderLockNode(addr string) {
	if lockConn, ok := c.masterSpidersLockConn[addr]; ok && lockConn != nil {
		_ = lockConn.Close()
		delete(c.masterSpidersLockConn, addr)
	}
	if worker, ok := c.spidersConn[addr]; ok && worker != nil {
		worker.Close()
	}
}

// isConnUnusableErr 判断错误是否已导致专用 *sql.Conn 物理连接断开或被驱动标坏，原地重试无法恢复。
func isConnUnusableErr(err error) bool {
	return errors.Is(err, context.DeadlineExceeded) ||
		errors.Is(err, context.Canceled) ||
		errors.Is(err, sql.ErrConnDone) ||
		errors.Is(err, driver.ErrBadConn) ||
		errors.Is(err, mysql.ErrInvalidConn) ||
		errors.Is(err, io.EOF)
}

// flushTablesAtEverySpiderNode 并发在所有 Master Spider 节点执行无锁 FLUSH TABLES 清理表缓存。
// 每次重试尝试（attempt）内部独立创建超时 Context；若命中连接不可用错误则立即终止该节点重试（避免在死连接上空等）。
func (c *CutOverCtx) flushTablesAtEverySpiderNode() error {
	totalNodes := len(c.masterSpidersLockConn)
	if totalNodes == 0 {
		logger.Info("flush tables skipped: masterSpidersLockConn is empty")
		return nil
	}
	stepStart := time.Now()
	logger.Info("start executing FLUSH TABLES on %d master spider nodes concurrently (limit=%d, per_attempt_timeout=%s, max_attempts=3)",
		totalNodes, defaultSpiderParallelLimit, spiderFlushOpTimeout)

	err := parallelForEach(context.Background(), c.masterSpidersLockConn, defaultSpiderParallelLimit,
		func(_ context.Context, addr string, lockConn *sql.Conn) error {
			var lastErr error
			for attempt := 1; attempt <= 3; attempt++ {
				attemptStart := time.Now()
				ctx, cancel := context.WithTimeout(context.Background(), spiderFlushOpTimeout)
				_, e := lockConn.ExecContext(ctx, "FLUSH TABLES")
				cancel()
				if e == nil {
					logger.Info("spider %s: FLUSH TABLES succeeded (attempt=%d/3, elapsed=%s)",
						addr, attempt, time.Since(attemptStart).Round(time.Millisecond))
					return nil
				}
				lastErr = fmt.Errorf("flush tables at %s,err:%w", addr, e)
				logger.Warn("spider %s: FLUSH TABLES attempt %d/3 failed (elapsed=%s): %v",
					addr, attempt, time.Since(attemptStart).Round(time.Millisecond), e)
				if isConnUnusableErr(e) {
					logger.Warn("spider %s: FLUSH TABLES conn unusable on attempt %d/3, aborting retries", addr, attempt)
					break
				}
				if attempt < 3 {
					time.Sleep(spiderLockRetryDelay)
				}
			}
			return lastErr
		})
	totalElapsed := time.Since(stepStart).Round(time.Millisecond)
	if err != nil {
		logger.Error("FLUSH TABLES failed on master spider nodes (total_elapsed=%s): %v", totalElapsed, err)
		return err
	}
	logger.Info("FLUSH TABLES completed on all %d master spider nodes (total_elapsed=%s)", totalNodes, totalElapsed)
	return nil
}

// UnlockMasterSpiders 并发释放所有 Master Spider 节点的表锁并归还专用连接。
// 单节点解锁失败绝不阻断其余健康节点继续解锁；若命中连接不可用错误则立即终止该节点重试并交由主协程
// 调用 forceCloseSpiderLockNode 强关底层连接池以切断服务端会话释放 FTWRL，最后清空 masterSpidersLockConn 保证重复调用幂等。
func (c *CutOverCtx) UnlockMasterSpiders() error {
	totalNodes := len(c.masterSpidersLockConn)
	if totalNodes == 0 {
		logger.Info("unlock master spiders skipped: no active lockConn remaining")
		return nil
	}
	stepStart := time.Now()
	logger.Info("start unlocking %d master spider nodes concurrently (limit=%d, per_attempt_timeout=%s, max_attempts=3)",
		totalNodes, defaultSpiderParallelLimit, spiderUnlockOpTimeout)

	var (
		mu          sync.Mutex
		failedAddrs []string
	)
	err := parallelForEach(context.Background(), c.masterSpidersLockConn, defaultSpiderParallelLimit,
		func(_ context.Context, addr string, lockConn *sql.Conn) error {
			var lastErr error
			for attempt := 1; attempt <= 3; attempt++ {
				attemptStart := time.Now()
				ctx, cancel := context.WithTimeout(context.Background(), spiderUnlockOpTimeout)
				_, ierr := lockConn.ExecContext(ctx, "unlock tables")
				cancel()
				if ierr == nil {
					// 归还连接到连接池
					logger.Info("unlock lock tables at %s successfully (attempt=%d/3, elapsed=%s)",
						addr, attempt, time.Since(attemptStart).Round(time.Millisecond))
					_ = lockConn.Close()
					return nil
				}
				lastErr = ierr
				logger.Warn("spider %s: unlock tables attempt %d/3 failed (elapsed=%s): %v",
					addr, attempt, time.Since(attemptStart).Round(time.Millisecond), ierr)
				if isConnUnusableErr(ierr) {
					logger.Warn("spider %s: unlock tables conn unusable on attempt %d/3, aborting retries to force close", addr, attempt)
					break
				}
				if attempt < 3 {
					time.Sleep(spiderLockRetryDelay)
				}
			}
			mu.Lock()
			failedAddrs = append(failedAddrs, addr)
			mu.Unlock()
			return fmt.Errorf("unlock lock tables at %s failed,err:%w", addr, lastErr)
		})
	for _, addr := range failedAddrs {
		logger.Error("spider %s: unlock tables failed, force closing lockConn and db pool to ensure server FTWRL release", addr)
		c.forceCloseSpiderLockNode(addr)
	}
	clear(c.masterSpidersLockConn)
	logger.Info("unlock master spiders finished: total=%d, unlocked=%d, force_closed=%d, total_elapsed=%s",
		totalNodes, totalNodes-len(failedAddrs), len(failedAddrs), time.Since(stepStart).Round(time.Millisecond))
	return err
}

func (c *CutOverCtx) flushRoutingForce() (err error) {
	if err = cmutil.Retry(cmutil.RetryConfig{Times: 3, DelayTime: 1 * time.Second}, func() error {
		_, ferr := c.tdbCtlConn.Exec("TDBCTL FLUSH ROUTING FORCE;")
		return ferr
	}); err != nil {
		return err
	}
	return
}

func (c *CutOverCtx) flushRoutingCache() (err error) {
	if err = cmutil.Retry(cmutil.RetryConfig{Times: 3, DelayTime: 1 * time.Second}, func() error {
		_, ferr := c.tdbCtlConn.Exec("TDBCTL FLUSH ROUTING CACHE;")
		return ferr
	}); err != nil {
		return err
	}
	return
}

func (c *CutOverCtx) initRollbackRouteFile() (err error) {
	fileName := "rollback.sql"
	currentPath, err := os.Getwd()
	if err != nil {
		return
	}
	var fsInfo os.FileInfo
	logger.Info("init rollback route sql file in %s", currentPath)
	if cmutil.FileExists(fileName) {
		fsInfo, err = os.Stat(fileName)
		if err != nil {
			return err
		}
		err = os.Rename(fileName, fileName+"."+fsInfo.ModTime().Format(cst.TimeLayoutDir))
		if err != nil {
			return err
		}
	}
	c.fd, err = os.OpenFile(fileName, os.O_CREATE|os.O_RDWR|os.O_APPEND, 0644)
	if err != nil {
		return err
	}
	logger.Info("create rollback sql file : %s", path.Join(currentPath, fileName))
	return
}

func writeContents(fd *os.File, contents []string) (err error) {
	write := bufio.NewWriter(fd)
	for _, content := range contents {
		_, err = write.WriteString(content + "\n\r")
		if err != nil {
			return err
		}
	}
	if err = write.Flush(); err != nil {
		return err
	}
	return
}
