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
	"fmt"
	"math/rand/v2"
	"os"
	"path"
	"strings"
	"time"

	"github.com/gofrs/flock"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/common/go-pubpkg/mysqlcomm"
	"dbm-services/mysql/db-tools/dbactuator/pkg/core/cst"
	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
)

// ============================================================================
// 核心类型、常量与执行计划
// ============================================================================

// IPPORT 表示 "host:port" 格式的实例地址别名。
type IPPORT = string

// SVRNAME 表示中控 mysql.servers 表中的 Server_name 别名（如 SPT0、SPT_SLAVE0、SPIDER0）。
type SVRNAME = string

// CutOverCtx 保存【主从互切 / 主故障切换】与【成对迁移切换】共用的中控连接、Spider 连接池、
// 持锁专用连接、路由表缓存、回滚 SQL 及端口互斥文件锁等运行时上下文。
type CutOverCtx struct {
	tdbCtlConn  *native.TdbctlDbWork
	spidersConn map[string]*native.DbWorker
	// 仅包含 master spider 节点的连接池，用于无锁 FLUSH TABLES 与加锁时按需借出专用连接
	masterSpidersConn map[string]*native.DbWorker
	// 仅在 lockMasterSpidersWrite 全量加锁成功至 UnlockMasterSpiders 释放的持锁窗口内保存当前持锁的专用连接
	masterSpidersLockConn    map[string]*sql.Conn
	ipPortServersMap         map[IPPORT]native.Server
	svrNameServersMap        map[SVRNAME]native.Server
	newMasterPosInfos        map[string]native.MasterStatusResp
	sysUsers                 []string
	primaryShardrollbackSqls []string
	slaveShardrollbackSqls   []string
	fd                       *os.File // 持久化回滚 SQL 文件句柄
	primaryShardSwitchSqls   []string
	slaveShardSwitchSqls     []string
	fdLock                   *flock.Flock
}

// cutoverPhase 刻画 CutOver 切换流程的线性生命周期阶段，用于驱动失败时的确定性回滚决策。
//
// 适用于两类后端切换场景：
//   - 【主从互切 / 主故障切换】（SpiderClusterBackendSwitchComp）
//   - 【成对迁移切换】（SpiderClusterBackendMigrateCutoverComp，含主从成对迁移、扩缩容重均衡、存储迁移升级）
type cutoverPhase uint8

const (
	// phaseInit 初始阶段：尚未修改中控 mysql.servers（例如前置无锁 FLUSH TABLES 阶段）。
	// 此时失败线上路由零变更，跳过路由回滚；若已有尝试停止复制的节点则幂等执行 START SLAVE 恢复现场。
	phaseInit cutoverPhase = iota

	// phaseRouteAltered 路由表已写入阶段：已开始或完成 TDBCTL ALTER NODE，但尚未执行 FLUSH ROUTING 刷新内存缓存。
	// 此时 Spider 内存路由仍 100% 指向旧主；失败时在释放 FTWRL 后执行 RollbackSQLs（WITH SYNC）恢复 mysql.servers，
	// 无需刷新路由缓存，并对已停复制的目标主库幂等执行 START SLAVE（保障 Bamboo 节点点击重试能通过 PreCheck）。
	phaseRouteAltered

	// phaseFlushingRouting 路由缓存刷新中阶段：已向中控发起 TDBCTL FLUSH ROUTING（按 spider_master -> spider_slave 串行执行）但未全部成功。
	// 此时部分 Spider 节点内存路由可能已切向新主并承接写入，状态不确定；严禁自动执行路由回滚或 START SLAVE，仅释放 FTWRL 并告警人工介入。
	phaseFlushingRouting

	// phaseCompleted 路由切换完成阶段：所有节点内存路由缓存已刷新生效（后续 CHECK ROUTING 与快照对比仅作告警/日志，不再返回错误触发回滚）。
	phaseCompleted
)

// binlogPosPolicy 定义切换窗口内目标新主库 binlog 位点（SHOW MASTER STATUS / SHOW BINARY LOG STATUS）的采集契约。
type binlogPosPolicy uint8

const (
	// binlogPosRequired 强校验采集策略（用于【主从互切 / 主故障切换】backend_switch.go）：
	//   - SaaS 流程绑定 write_payload_var="masters_bin_pos_map"，下游 switch-slave-router 强依赖该位点将旧主 CHANGE MASTER TO 新主；
	//   - 按单实例超时（spiderRecordPosOpTimeout=5s）查询 RequiredPosAddrs 中所有新主位点，强校验 File 非空并写入 CutOverCtx.newMasterPosInfos；
	//   - 任一节点缺失连接、查询超时或未开启 binlog（File 为空）均立即返回错误，在 FLUSH ROUTING 生效前中止切换并触发回滚。
	binlogPosRequired binlogPosPolicy = iota

	// binlogPosBestEffort 尽力审计采集策略（用于【成对迁移切换】backend_migrate_cutover.go）：
	//   - 成对迁移中 destSlave 已提前级联挂载在 destMaster 下（old_master -> destMaster -> destSlave），SaaS 无 <ctx> 位点消费；
	//   - 受单实例 2s 与整步总计 4s 双重短超时约束，遍历 TargetMasterConns 采集位点仅输出排障/审计日志，失败或超时仅记录 Warn 不阻断切流。
	binlogPosBestEffort
)

// spiderRecordPosOpTimeout 强校验模式下单目标主库 SHOW MASTER STATUS 的超时上限（防止持锁期黑洞连接永久挂死 FTWRL）。
var spiderRecordPosOpTimeout = 5 * time.Second

const (
	// recordBinlogPosPerNodeTimeout 尽力审计模式下单个目标主库执行 SHOW MASTER STATUS 的超时上限（兜底无 readTimeout 的黑洞连接）
	recordBinlogPosPerNodeTimeout = 2 * time.Second
	// recordBinlogPosTotalTimeout 尽力审计模式下整步位点采集的总耗时硬上限（防止多实例连续超时累加拖长 FTWRL 封写窗口）
	recordBinlogPosTotalTimeout = 4 * time.Second
)

// cutoverPlan 描述一次后端路由切换的纯数据驱动执行计划（零闭包回调）。
//
// 调用方对照：
//   - 【主从互切 / 主故障切换】（SpiderClusterBackendSwitchComp.CutOver）：
//     Force=r.Params.Force，仅切主分片 SPT{N}，TargetMasterConns=r.slavesConn，BinlogPosPolicy=binlogPosRequired。
//   - 【成对迁移切换】（SpiderClusterBackendMigrateCutoverComp.CutOver）：
//     Force=false，同一原子窗口同时切主分片 SPT{N} 与从分片 SPT_SLAVE{N}，TargetMasterConns=s.destMasterConn，BinlogPosPolicy=binlogPosBestEffort。
type cutoverPlan struct {
	// Force 是否启用强制容灾切换模式：
	//   - true（仅【主故障切换】使用）：跳过无锁 FLUSH TABLES、Master Spider 全局读锁（FTWRL）及复制零延迟检查；
	//     在记录位点前尽力并发 STOP SLAVE（失败仅告警放行，不阻断容灾逃生），最后直接执行 TDBCTL FLUSH ROUTING FORCE。
	//   - false（【主从互切】与【成对迁移切换】使用）：执行完整安全切换（无锁刷表 -> 改路由 WITH SYNC -> 锁 Master Spider ->
	//     复核零延迟 -> 并发 STOP SLAVE -> 采集位点 -> FLUSH ROUTING CACHE 并在失败时自动尝试 FLUSH ROUTING FORCE 自愈）。
	Force bool

	// SwitchSQLs 正向路由切换 SQL 列表（TDBCTL ALTER NODE ...），将在同一中控连接上按序执行并自动脱敏密码日志：
	//   - 【主从互切 / 主故障切换】：仅包含主分片 SPT{N} 的切换 SQL（互切带 WITH SYNC，从分片 SPT_SLAVE{N} 留待下一节点
	//     switch-slave-router 重建反向同步后再切；故障强切不带 WITH SYNC 且不切从分片）。
	//   - 【成对迁移切换】：同时包含主分片 SPT{N} 与（当存在远程从分片时）从分片 SPT_SLAVE{N} 的 WITH SYNC 切换 SQL。
	SwitchSQLs []string

	// RollbackSQLs 失败回滚路由 SQL 列表（统一带 WITH SYNC，确保回滚同步写回 tdbctl 及各 Spider 节点的 mysql.servers）：
	//   - 【主从互切 / 主故障切换】：仅包含主分片 SPT{N} 切回原主库的回滚 SQL（r.primaryShardrollbackSqls）。
	//   - 【成对迁移切换】：包含主分片 SPT{N} 及从分片 SPT_SLAVE{N} 切回原集群实例的回滚 SQL。
	RollbackSQLs []string

	// TrackedServerNames 切换前后需从中控 mysql.servers 采集快照并输出 "old_host:port -> new_host:port" 对比日志的节点名列表：
	//   - 【主从互切 / 主故障切换】：传入本次切换涉及的 MptName（SPT{N}）与 SptName（SPT_SLAVE{N}）。
	//   - 【成对迁移切换】：传入本次迁移涉及的 MasterSvr.ServerName（SPT{N}）及（存在从库时）SlaveSvr.ServerName（SPT_SLAVE{N}）。
	TrackedServerNames []string

	// TargetMasterConns 待接管流量的目标新主库连接映射（key 为 "host:port"），用于正常模式下复核零复制延迟、
	// 切换前并发执行 STOP SLAVE、安全回滚时恢复 START SLAVE，以及采集 binlog 位点：
	//   - 【主从互切 / 主故障切换】：传入 r.slavesConn（即将晋升为新主的原从库连接集合）。
	//   - 【成对迁移切换】：传入 s.destMasterConn（新机器上的目标主库连接集合）。
	TargetMasterConns map[IPPORT]*native.DbWorker

	// RequiredPosAddrs 强校验位点模式下必须采集到有效 binlog 位点的目标新主库地址列表（"host:port"）：
	//   - 【主从互切 / 主故障切换】（BinlogPosPolicy == binlogPosRequired）：按 SwitchPairs 中各分片的 Slave.IpPort() 去重传入，
	//     保证每个待晋升新主均存在于 TargetMasterConns 且返回非空 binlog 文件名。
	//   - 【成对迁移切换】（BinlogPosPolicy == binlogPosBestEffort）：无需指定，传 nil 即可（直接遍历 TargetMasterConns 尽力采集）。
	RequiredPosAddrs []IPPORT

	// BinlogPosPolicy 目标新主库的 binlog 位点采集策略：
	//   - 【主从互切 / 主故障切换】：传 binlogPosRequired（强校验并写入 CutOverCtx.newMasterPosInfos 供 OutputBinLogPosCtx 输出 <ctx>）。
	//   - 【成对迁移切换】：传 binlogPosBestEffort（双层短超时尽力打审计日志，不阻断切流）。
	BinlogPosPolicy binlogPosPolicy
}

// ============================================================================
// 顶层切换编排与回滚状态机
// ============================================================================

// executeCutover 是【主从互切/故障切换】与【成对迁移切换】共用的顶层路由切换编排入口。
//
// 执行契约：
//  1. 前置快速校验 SwitchSQLs 非空（避免空 SQL 场景抢占文件锁、查路由或触发无谓的 FLUSH TABLES）；
//  2. 获取中控端口文件锁，并通过外层 defer 保证回滚全部结束后才释放文件锁；
//  3. 切换前从中控查询 TrackedServerNames 路由快照（查询失败仅告警不阻断切换）；
//  4. 按 plan.Force 分派常规安全切换（runCutoverNormal）或强制容灾切换（runCutoverForce）；
//  5. 若发生错误，在 defer 中调用 rollbackCutover 按 cutoverPhase 执行确定性回滚并将回滚错误合并进返回值 err；
//  6. 切换成功后执行 TDBCTL CHECK ROUTING 校验路由一致性，并输出切换前后节点变更对比日志。
func (c *CutOverCtx) executeCutover(plan cutoverPlan) (err error) {
	if !hasNonEmptySQL(plan.SwitchSQLs) {
		return fmt.Errorf("switch route sqls is empty")
	}
	if err = c.GetFileLock(); err != nil {
		logger.Error("get file lock failed %s", err.Error())
		return err
	}
	defer func() {
		if uerr := c.fdLock.Unlock(); uerr != nil {
			logger.Error("unlock file lock failed %s", uerr.Error())
		}
	}()

	var (
		phase              = phaseInit
		attemptedReplConns map[IPPORT]*native.DbWorker
	)
	defer func() {
		if err != nil {
			err = c.rollbackCutover(err, phase, plan.RollbackSQLs, attemptedReplConns)
		}
	}()

	logger.Info("the switching operation will be performed (force=%v)", plan.Force)
	beforeSnapshot, snapErr := c.selectServersByNames(plan.TrackedServerNames)
	if snapErr != nil {
		logger.Warn("切换前路由快照查询失败，切换完成后将无法输出对比信息: %v", snapErr)
	}

	if plan.Force {
		err = c.runCutoverForce(plan, &phase, &attemptedReplConns)
	} else {
		err = c.runCutoverNormal(plan, &phase, &attemptedReplConns)
	}
	if err != nil {
		return err
	}

	logger.Info("已经完成,已经刷新了路由")
	if _, cerr := c.tdbCtlConn.Exec("TDBCTL CHECK ROUTING;"); cerr != nil {
		logger.Warn("[切换完成] 路由校验失败，各节点路由与 tdbctl 主节点可能不一致，请手动执行 TDBCTL CHECK ROUTING 确认: %v", cerr)
	} else {
		logger.Info("[切换完成] 路由校验通过，各节点路由与 tdbctl 主节点一致")
	}
	if snapErr == nil {
		c.logRoutingChanges(beforeSnapshot, plan.TrackedServerNames)
	}
	return nil
}

// runCutoverNormal 执行常规安全切换流程（【主从互切 Force=false】与【成对迁移切换】共用）。
//
// 步骤顺序：
//  1. 并发在所有 Master Spider 执行无锁 FLUSH TABLES；
//  2. 标记 phaseRouteAltered，执行 TDBCTL ALTER NODE ... WITH SYNC；
//  3. 注册内层 defer UnlockMasterSpiders（保证返回时先释放 FTWRL 再执行外层路由回滚），并发对所有 Master Spider 加 FTWRL；
//  4. 复核 TargetMasterConns 复制零延迟（checkReplicationStatus）；
//  5. 持锁窗口内并发执行 STOP SLAVE（不执行 RESET SLAVE ALL），锁定静止位点并防止解锁后旧主残余事件回放污染新主；
//  6. 按 plan.BinlogPosPolicy 采集新主 binlog 位点；
//  7. 标记 phaseFlushingRouting 执行 TDBCTL FLUSH ROUTING CACHE；若因只读 SPIDER_SLAVE 慢查询超时失败，自动尝试 FLUSH ROUTING FORCE 刷齐自愈。
func (c *CutOverCtx) runCutoverNormal(
	plan cutoverPlan,
	phase *cutoverPhase,
	attemptedRepl *map[IPPORT]*native.DbWorker,
) error {
	// Step 1: 在每个 Master Spider 节点执行无锁 FLUSH TABLES
	if err := c.flushTablesAtEverySpiderNode(); err != nil {
		logger.Error("[未切换，可重试]: flush tables failed: %v", err)
		return fmt.Errorf("[未切换，可重试]: flush tables failed: %w", err)
	}

	// Step 2: 修改路由前先推进到 phaseRouteAltered，确保多条 SQL 中途失败时能完整回滚前序已变更分片
	*phase = phaseRouteAltered
	logger.Info("执行 TDBCTL ALTER NODE WITH SYNC，路由变更将写入 tdbctl 及各 spider 节点 mysql.servers（内存路由缓存将在刷路由步骤统一生效）...")
	if err := c.execRouteSQLs("执行路由切换SQL", plan.SwitchSQLs); err != nil {
		return err
	}
	logger.Info("[已变更-自动保护] 路由切换SQL(WITH SYNC)执行成功，路由已写入 tdbctl 及各 spider 节点 mysql.servers；若后续步骤失败将自动触发回滚")

	// Step 3: 锁定所有 Master Spider 写入并复核复制零延迟。
	// 必须在加锁前注册解锁 defer：既覆盖加锁失败后的兜底清理，也保证函数返回时先释放 FTWRL 再进入外层 rollbackCutover。
	defer func() {
		if uerr := c.UnlockMasterSpiders(); uerr != nil {
			logger.Error("unlock failed: %v", uerr)
		} else {
			logger.Info("unlock master spiders successfully")
		}
	}()
	logger.Info("准备锁定所有 Master Spider 节点，开始锁定...")
	if err := c.lockMasterSpidersWrite(); err != nil {
		logger.Error("锁定所有 Master Spider 节点失败: %v", err)
		return err
	}
	logger.Info("Spider节点锁定成功，开始检查复制状态")
	if err := checkReplicationStatus(plan.TargetMasterConns); err != nil {
		return err
	}

	// Step 4: 持锁期间先并发 STOP SLAVE（不执行 RESET SLAVE ALL），随后按策略采集 binlog 位点。
	// 若此处失败（phase 仍为 phaseRouteAltered），将立即中止切换并按 defer 顺序：
	// 释放 Master Spider FTWRL -> 执行 RollbackSQLs(WITH SYNC，不刷缓存) -> 对 attemptedRepl 全部节点幂等 START SLAVE 恢复现场。
	attempted, stopErr := c.stopReplBeforeCutover(plan.TargetMasterConns)
	*attemptedRepl = attempted
	if stopErr != nil {
		return stopErr
	}
	if err := c.collectBinlogPos(plan); err != nil {
		return err
	}

	// Step 5: 刷新各节点内存路由缓存使切换生效（CACHE 失败时统一尝试无锁 FORCE 刷齐剩余节点自愈）
	*phase = phaseFlushingRouting
	logger.Info("执行 TDBCTL FLUSH ROUTING CACHE，刷新各节点内存路由缓存使切换生效...")
	if err := c.flushRoutingCache(); err == nil {
		logger.Info("flush routing cache successfully")
		*phase = phaseCompleted
		return nil
	} else {
		logger.Warn("flush routing cache failed %v，部分节点路由可能已生效，尝试 flush routing force 补救...", err)
	}
	logger.Info("执行 TDBCTL FLUSH ROUTING FORCE，刷新各节点内存路由缓存使切换生效...")
	if err := c.flushRoutingForce(); err != nil {
		logger.Error("flush routing force failed %v,flush routing 刷新次序是：spider-master、spider_slave,"+
			"即使这里失败也可能spider-master 的路由生效，要确认 spider-master 的路由是否生效，如果生效了，就不能回滚了", err)
		return err
	}
	*phase = phaseCompleted
	return nil
}

// runCutoverForce 执行强制容灾切换流程（仅【主故障切换 Force=true】使用）。
// 跳过无锁刷表、Spider 加锁与复制延迟检查；在采集位点前尽力并发停止新主复制（失败仅告警放行，绝不中止容灾把路由回滚至死主）。
func (c *CutOverCtx) runCutoverForce(
	plan cutoverPlan,
	phase *cutoverPhase,
	attemptedRepl *map[IPPORT]*native.DbWorker,
) error {
	logger.Info("force switch mode: skip flush tables, lock spider and replication check")

	*phase = phaseRouteAltered
	if err := c.execRouteSQLs("执行强制路由切换SQL", plan.SwitchSQLs); err != nil {
		return err
	}

	// 强制容灾场景下尽力并发 STOP SLAVE（不执行 RESET SLAVE ALL）：
	// 失败仅记录 Warn 告警并放行继续切流，绝不中止容灾把路由切回死主；切流完成后由外层 ResetRepl() 再次幂等 STOP + RESET 兜底。
	// 仅当后续 collectBinlogPos 失败触发回滚时，rollbackCutover 才会对 attemptedRepl 执行 START SLAVE。
	attempted, stopErr := c.stopReplBeforeCutover(plan.TargetMasterConns)
	*attemptedRepl = attempted
	if stopErr != nil {
		logger.Warn("[force switch] stop slave on new masters encountered error, continue force cutover: %v", stopErr)
	}

	if err := c.collectBinlogPos(plan); err != nil {
		return err
	}

	*phase = phaseFlushingRouting
	logger.Info("execute:tdbctl flush routing force")
	if err := c.flushRoutingForce(); err != nil {
		return err
	}
	*phase = phaseCompleted
	return nil
}

// rollbackCutover 按切换失败时所处的线性阶段执行路由回滚与复制恢复（调用时内层 Master Spider FTWRL 已优先释放）。
func (c *CutOverCtx) rollbackCutover(
	primaryErr error,
	phase cutoverPhase,
	rollbackSQLs []string,
	attemptedRepl map[IPPORT]*native.DbWorker,
) error {
	switch phase {
	case phaseFlushingRouting:
		logger.Error("[不可重试] FLUSH ROUTING 执行失败，部分节点内存路由状态不确定，" +
			"自动回滚与复制恢复已跳过，请人工确认各节点路由状态及新主复制状态后执行 TDBCTL CHECK ROUTING 并手动处理")
		return primaryErr

	case phaseInit:
		logger.Info("[未切换] 尚未修改路由表，跳过路由回滚")
		if len(attemptedRepl) > 0 {
			if serr := c.rollbackStoppedRepl(attemptedRepl); serr != nil {
				return fmt.Errorf("%w,restore repl err:%w", primaryErr, serr)
			}
		}
		return primaryErr

	case phaseRouteAltered:
		// 内存路由缓存从未刷新，线上流量仍 100% 指向旧主：
		// 1) 若配置了回滚 SQL，通过 WITH SYNC 恢复 tdbctl 及各 Spider 节点的 mysql.servers（无需执行 FLUSH ROUTING CACHE）；
		// 2) 无论回滚 SQL 是否成功，恢复已停复制均安全且必要（避免原从库永久断同步或 Bamboo 重试卡在 PreCheck）。
		outErr := primaryErr
		if hasNonEmptySQL(rollbackSQLs) {
			if rerr := c.execRouteSQLs("执行路由回滚SQL(WITH SYNC)", rollbackSQLs); rerr != nil {
				logger.Error("[不可重试] 路由回滚SQL执行失败，mysql.servers 状态不确定，请人工介入: %v", rerr)
				outErr = fmt.Errorf("%w,rollback err:%w", primaryErr, rerr)
			} else {
				logger.Info("内存路由缓存未刷新，回滚 SQL 已通过 WITH SYNC 同步至各 spider 节点 mysql.servers，跳过 FLUSH ROUTING CACHE")
			}
		}
		if len(attemptedRepl) > 0 {
			if serr := c.rollbackStoppedRepl(attemptedRepl); serr != nil {
				outErr = fmt.Errorf("%w,restore repl err:%w", outErr, serr)
			}
		}
		return outErr

	default:
		return primaryErr
	}
}

// ============================================================================
// 切换步骤原语（按执行顺序排列：路由 SQL -> 复制同步/停启 -> 位点采集 -> 刷路由与快照）
// ============================================================================

// sanitizedRouteErr 包装底层路由 SQL 执行错误，在对外输出 Error() 文本时自动抹除明文密码，同时通过 Unwrap() 保留错误链供 errors.Is/As 判断。
type sanitizedRouteErr struct {
	cause error
}

func (e sanitizedRouteErr) Error() string {
	return mysqlcomm.CleanSvrPassword(e.cause.Error())
}

func (e sanitizedRouteErr) Unwrap() error {
	return e.cause
}

// execRouteSQLs 脱敏打印路由 SQL 并在中控单连接上按序执行，执行失败时自动抹除错误文本中的明文密码。
func (c *CutOverCtx) execRouteSQLs(logPrefix string, sqls []string) error {
	for _, sqlStr := range sqls {
		if strings.TrimSpace(sqlStr) == "" {
			continue
		}
		logger.Info("%s: %s", logPrefix, mysqlcomm.CleanSvrPassword(sqlStr))
	}
	if _, err := c.tdbCtlConn.ExecMore(sqls); err != nil {
		return sanitizedRouteErr{cause: err}
	}
	return nil
}

// hasNonEmptySQL 判断 SQL 列表中是否包含至少一条非空白 SQL。
func hasNonEmptySQL(sqls []string) bool {
	for _, s := range sqls {
		if strings.TrimSpace(s) != "" {
			return true
		}
	}
	return false
}

// checkReplicationStatus 在持有 FTWRL 期间并发复核所有目标新主的复制状态正常且复制延迟字节归零（单实例最多重试 20 次），
// 避免多分片集群串行等待线性放大全集群封写窗口。
func checkReplicationStatus(conns map[IPPORT]*native.DbWorker) error {
	if len(conns) == 0 {
		return nil
	}
	return parallelForEach(context.Background(), conns, defaultSpiderParallelLimit,
		func(_ context.Context, addr string, conn *native.DbWorker) error {
			if conn == nil {
				return fmt.Errorf("[%s] db worker is nil", addr)
			}
			logger.Info("[%s] check replicate status...", addr)
			slaveStatus, err := conn.ShowSlaveStatus()
			if err != nil {
				return fmt.Errorf("[%s] show slave status failed: %w", addr, err)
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
				logger.Info("[%s] waiting for the slave to be fully synchronized...", addr)
				return conn.CheckDelayBytesToZero()
			})
			if err != nil {
				logger.Error("[%s]check delay bytes failed: %s", addr, err.Error())
				return fmt.Errorf("[%s] check delay bytes failed: %w", addr, err)
			}
			return nil
		})
}

// stopReplBeforeCutover 在切换窗口内并发停止所有目标新主的复制线程（单节点超时 spiderStopReplOpTimeout，不执行 RESET SLAVE ALL，保留回滚能力）。
//
// 返回的 attempted 集合包含所有已发起过 STOP SLAVE 的节点（而非仅成功节点）：
// 当客户端触发超时断开时，MySQL 服务端可能已接收 STOP SLAVE 并在后台完成停止，
// 将全部已发起节点纳入待恢复集合并在回滚时幂等执行 START SLAVE，可彻底避免“幽灵停止”导致的静默断复制。
//
// 失败后的后续行为由调用方模式决定：
//   - 常规安全切换（runCutoverNormal，主从互切/成对迁移）：立即返回错误中止切换（phase=phaseRouteAltered），
//     依次执行：释放 Master Spider FTWRL -> RollbackSQLs(WITH SYNC，不刷缓存) -> 对 attempted 全部节点幂等 START SLAVE -> 释放文件锁；
//   - 强制容灾切换（runCutoverForce，主故障切换）：仅记录 Warn 告警并放行继续切流，绝不中止容灾把路由回滚至死主，
//     由切流成功后的外层 ResetRepl() 再次幂等 STOP SLAVE + RESET SLAVE ALL 兜底。
func (c *CutOverCtx) stopReplBeforeCutover(conns map[IPPORT]*native.DbWorker) (map[IPPORT]*native.DbWorker, error) {
	if len(conns) == 0 {
		return nil, nil
	}
	stepStart := time.Now()
	attempted := make(map[IPPORT]*native.DbWorker, len(conns))
	for addr, conn := range conns {
		if conn != nil {
			attempted[addr] = conn
		}
	}
	if len(attempted) == 0 {
		return nil, nil
	}
	logger.Info("start stopping replication on %d target master nodes concurrently (per_node_timeout=%s)",
		len(attempted), spiderStopReplOpTimeout)

	err := parallelForEach(context.Background(), attempted, defaultSpiderParallelLimit,
		func(_ context.Context, addr string, conn *native.DbWorker) error {
			nodeStart := time.Now()
			ctx, cancel := context.WithTimeout(context.Background(), spiderStopReplOpTimeout)
			serr := conn.StopSlaveContext(ctx)
			cancel()
			elapsed := time.Since(nodeStart).Round(time.Millisecond)
			if serr != nil {
				logger.Error("stop slave on %s failed (elapsed=%s): %v", addr, elapsed, serr)
				return fmt.Errorf("stop slave on %s failed: %w", addr, serr)
			}
			logger.Info("stop slave on %s succeeded (elapsed=%s)", addr, elapsed)
			return nil
		})
	logger.Info("stop replication before cutover finished (total=%d, elapsed=%s, err=%v)",
		len(attempted), time.Since(stepStart).Round(time.Millisecond), err)
	return attempted, err
}

// rollbackStoppedRepl 在切换失败且线上流量确定仍在旧主时，并发对已尝试停复制的节点幂等执行 START SLAVE 恢复原主从同步。
// 单节点恢复失败仅记录 Error 日志并汇总返回，不中断其余节点恢复；返回错误由 rollbackCutover 合并进主错误以便调用方感知人工介入需求。
func (c *CutOverCtx) rollbackStoppedRepl(conns map[IPPORT]*native.DbWorker) error {
	if len(conns) == 0 {
		return nil
	}
	stepStart := time.Now()
	logger.Warn("restoring replication (START SLAVE) on %d nodes after cutover rollback", len(conns))
	err := parallelForEach(context.Background(), conns, defaultSpiderParallelLimit,
		func(_ context.Context, addr string, conn *native.DbWorker) error {
			if conn == nil {
				return nil
			}
			nodeStart := time.Now()
			if serr := conn.StartSlave(); serr != nil {
				logger.Error("[不可重试] 回滚恢复复制失败，请手动在 %s 执行 START SLAVE (elapsed=%s): %v",
					addr, time.Since(nodeStart).Round(time.Millisecond), serr)
				return fmt.Errorf("start slave on %s failed: %w", addr, serr)
			}
			logger.Info("rollback start slave on %s succeeded (elapsed=%s)",
				addr, time.Since(nodeStart).Round(time.Millisecond))
			return nil
		})
	if err != nil {
		logger.Error("rollback start slave finished with errors (total=%d, elapsed=%s): %v",
			len(conns), time.Since(stepStart).Round(time.Millisecond), err)
		return err
	}
	logger.Info("rollback start slave succeeded on all %d nodes (elapsed=%s)",
		len(conns), time.Since(stepStart).Round(time.Millisecond))
	return nil
}

// collectBinlogPos 按 cutoverPlan.BinlogPosPolicy 分派目标新主的 binlog 位点采集。
func (c *CutOverCtx) collectBinlogPos(plan cutoverPlan) error {
	logger.Info("record the location of each node binlog")
	switch plan.BinlogPosPolicy {
	case binlogPosRequired:
		return c.recordBinlogPosRequired(plan.TargetMasterConns, plan.RequiredPosAddrs, spiderRecordPosOpTimeout)
	case binlogPosBestEffort:
		c.recordBinlogPosBestEffort(plan.TargetMasterConns, recordBinlogPosPerNodeTimeout, recordBinlogPosTotalTimeout)
		return nil
	default:
		return fmt.Errorf("unsupported binlog pos policy: %d", plan.BinlogPosPolicy)
	}
}

// recordBinlogPosRequired 强校验采集目标新主库的 binlog 位点并写入 c.newMasterPosInfos（用于【主从互切 / 主故障切换】）。
// 通过 perNodeTimeout 兜底异常黑洞连接，若任一目标主库连接缺失、查询失败或未开启 binlog（File 为空）立即返回错误。
func (c *CutOverCtx) recordBinlogPosRequired(
	conns map[IPPORT]*native.DbWorker,
	requiredAddrs []IPPORT,
	perNodeTimeout time.Duration,
) error {
	c.newMasterPosInfos = make(map[string]native.MasterStatusResp, len(requiredAddrs))
	for _, addr := range requiredAddrs {
		if _, recorded := c.newMasterPosInfos[addr]; recorded {
			continue
		}
		conn, ok := conns[addr]
		if !ok || conn == nil {
			return fmt.Errorf("get  %s conn failed", addr)
		}
		ctx, cancel := context.WithTimeout(context.Background(), perNodeTimeout)
		pos, err := conn.ShowMasterStatusContext(ctx)
		cancel()
		if err != nil {
			return err
		}
		// ShowMasterStatusContext 在查无结果（如未开启 binlog）时返回空结构且 err=nil，必须拦截防止无 binlog 节点被切为主库
		if pos.File == "" {
			return fmt.Errorf("show master status on %s returned empty binlog file (binlog may be disabled)", addr)
		}
		logger.Info("%s,current pos is binlog_file:%s,binlog_pos:%d,gitid_sets:%s",
			addr, pos.File, pos.Position, pos.ExecutedGtidSet)
		c.newMasterPosInfos[addr] = pos
	}
	return nil
}

// recordBinlogPosBestEffort 在单实例超时与整步总超时双重预算内尽力查询并输出各目标主库的位点审计日志（用于【成对迁移切换】）。
// 单实例报错或超时仅记录 Warn 并继续处理其余实例，绝不阻断切换。
func (c *CutOverCtx) recordBinlogPosBestEffort(
	conns map[IPPORT]*native.DbWorker,
	perNodeTimeout time.Duration,
	totalTimeout time.Duration,
) {
	totalNodes := len(conns)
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
	for hostPort, destMasterConn := range conns {
		if err := totalCtx.Err(); err != nil {
			skipped := totalNodes - succeeded - failed
			logger.Warn("record binlog pos total timeout (%s) reached, skipping remaining %d instances: %v",
				totalTimeout, skipped, err)
			break
		}
		if destMasterConn == nil {
			failed++
			logger.Warn("%s show master status skipped: db worker is nil", hostPort)
			continue
		}
		nodeStart := time.Now()
		logger.Info("record %s master status (timeout=%s)", hostPort, perNodeTimeout)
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

// flushRoutingCache 在中控执行 TDBCTL FLUSH ROUTING CACHE（在各 Spider 加 FTWRL 刷路由缓存，最多重试 3 次）。
func (c *CutOverCtx) flushRoutingCache() (err error) {
	if err = cmutil.Retry(cmutil.RetryConfig{Times: 3, DelayTime: 1 * time.Second}, func() error {
		_, ferr := c.tdbCtlConn.Exec("TDBCTL FLUSH ROUTING CACHE;")
		return ferr
	}); err != nil {
		return err
	}
	return
}

// flushRoutingForce 在中控执行 TDBCTL FLUSH ROUTING FORCE（不加锁刷路由缓存，最多重试 3 次）。
func (c *CutOverCtx) flushRoutingForce() (err error) {
	if err = cmutil.Retry(cmutil.RetryConfig{Times: 3, DelayTime: 1 * time.Second}, func() error {
		_, ferr := c.tdbCtlConn.Exec("TDBCTL FLUSH ROUTING FORCE;")
		return ferr
	}); err != nil {
		return err
	}
	return
}

// selectServersByNames 从中控查询指定 ServerName 的路由快照，返回 map[ServerName]Server。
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

// logRoutingChanges 查询中控当前路由，与切换前快照对比后输出变更日志。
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

// ============================================================================
// 端口文件锁与回滚 SQL 持久化
// ============================================================================

// initFileLock 按中控管理端口初始化统一互斥文件锁（<install_path>/.cutover.lock.<port>）。
// 【主从互切/故障切换】与【成对迁移切换】共用同一锁命名规则，确保同一 tdbctl 实例上跨命令并发改路由互斥，同时避免同机多端口中控误互斥。
func (c *CutOverCtx) initFileLock(tdbctlPort int) {
	c.fdLock = flock.New(path.Join(cst.BK_PKG_INSTALL_PATH, fmt.Sprintf("%s.%d", LOCK_FILE_NAME, tdbctlPort)))
}

// GetFileLock 获取中控端口互斥文件锁（最多重试 300 次，每次间隔 200~300ms）。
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

// initRollbackRouteFile 初始化当前工作目录下的 rollback.sql 文件（若已存在则按修改时间轮转备份）。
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

// writeContents 将 SQL 列表顺序写入持久化文件并刷盘。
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

// ============================================================================
// Init / PreCheck 共用辅助函数
// ============================================================================

// connSpiders 建立集群内所有 Spider 节点的数据库连接池，并拆分返回全量 Spider 连接池与仅 Master Spider 连接池。
// 不在初始化阶段提前借出专用 *sql.Conn，避免 PreCheck 耗时过长导致长连接过期失效；专用连接仅在加锁窗口内按需借出。
func connSpiders(servers []native.Server) (
	conns map[string]*native.DbWorker,
	masterConns map[string]*native.DbWorker,
	err error,
) {
	conns = make(map[string]*native.DbWorker)
	masterConns = make(map[string]*native.DbWorker)
	for _, server := range servers {
		isMasterSpider := native.SvrNameIsMasterSpiderShard(server.ServerName)
		isSlaveSpider := native.SvrNameIsSlaveSpiderShard(server.ServerName)
		if !isMasterSpider && !isSlaveSpider {
			continue
		}
		conn, cerr := native.InsObject{
			Host: server.Host,
			Port: server.Port,
			User: server.Username,
			Pwd:  server.Password,
		}.Conn()
		if cerr != nil {
			for _, opened := range conns {
				opened.Close()
			}
			return nil, nil, cerr
		}
		key := fmt.Sprintf("%s:%d", server.Host, server.Port)
		conns[key] = conn
		// SPIDER_SLAVE 节点不参与切换刷表与加锁，仅 Master Spider 写入 masterConns
		if isMasterSpider {
			masterConns[key] = conn
		}
	}
	return conns, masterConns, nil
}

// transServersToMap 将 mysql.servers 列表分别索引为 "host:port" 映射与 Server_name 映射。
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

// getSysUsers 汇总中控 mysql.servers 中登记的系统账号与运行时系统账号，用于过滤应用连接检查。
func (c *CutOverCtx) getSysUsers(servers []native.Server, sysUsers []string) {
	for _, server := range servers {
		sysUsers = append(sysUsers, server.Username)
	}
	c.sysUsers = cmutil.RemoveDuplicate(sysUsers)
	logger.Info("system user: %v", c.sysUsers)
}

// getSlaveSptServers 返回中控路由表中的所有后端从分片节点（SPT_SLAVE*）。
func (c *CutOverCtx) getSlaveSptServers() (slaveSptServers []native.Server) {
	for svrName, server := range c.svrNameServersMap {
		if native.SvrNameIsSlaveShard(svrName) {
			slaveSptServers = append(slaveSptServers, server)
		}
	}
	return
}

// getSlaveSpiderServers 返回中控路由表中的所有从 Spider 节点（SPIDER_SLAVE*）。
func (c *CutOverCtx) getSlaveSpiderServers() (slaveSpiderServers []native.Server) {
	for svrName, server := range c.svrNameServersMap {
		if native.SvrNameIsSlaveSpiderShard(svrName) {
			slaveSpiderServers = append(slaveSpiderServers, server)
		}
	}
	return
}

// CheckSpiderAppProcesslist 检查所有 Spider 节点是否存在非系统账号的业务活跃连接。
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
