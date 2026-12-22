// Package jobmanager 原子任务工厂类 与 管理类
package jobmanager

import (
	"context"
	"fmt"
	"log"
	"math/rand"
	"path/filepath"
	"runtime/debug"
	"strings"
	"sync"
	"time"

	"dbm-services/redis/db-tools/dbactuator/pkg/atomjobs/atomproxy"
	"dbm-services/redis/db-tools/dbactuator/pkg/atomjobs/atomredis"
	"dbm-services/redis/db-tools/dbactuator/pkg/atomjobs/atomsys"
	"dbm-services/redis/db-tools/dbactuator/pkg/consts"
	"dbm-services/redis/db-tools/dbactuator/pkg/jobruntime"
	"dbm-services/redis/db-tools/dbactuator/pkg/util"

	"github.com/gofrs/flock"
)

// AtomJobCreatorFunc 原子任务创建接口
type AtomJobCreatorFunc func() jobruntime.JobRunner

// JobGenericManager 原子任务管理者
type JobGenericManager struct {
	Runners       []jobruntime.JobRunner `json:"runners"`
	atomJobMapper map[string]AtomJobCreatorFunc
	once          sync.Once
	runtime       *jobruntime.JobGenericRuntime
}

// NewJobGenericManager new
func NewJobGenericManager(uid, rootID, nodeID, versionID, payload, payloadFormat,
	atomJobs, baseDir string, multiProcConcurr int) (
	ret *JobGenericManager, err error) {
	runtime, err := jobruntime.NewJobGenericRuntime(uid, rootID, nodeID, versionID,
		payload, payloadFormat, atomJobs, baseDir, multiProcConcurr)
	if err != nil {
		log.Panicf(err.Error())
	}
	ret = &JobGenericManager{
		runtime: runtime,
	}
	return
}

// LoadAtomJobs 加载子任务
func (m *JobGenericManager) LoadAtomJobs() (err error) {
	defer func() {
		// err最后输出到标准错误
		if err != nil {
			m.runtime.PrintToStderr(err.Error())
		}
	}()
	defer func() {
		if r := recover(); r != nil {
			err = fmt.Errorf("%s", (debug.Stack()))
		}
	}()
	m.runtime.AtomJobList = strings.TrimSpace(m.runtime.AtomJobList)
	if m.runtime.AtomJobList == "" {
		err = fmt.Errorf("atomJobList(%s) cannot be empty", m.runtime.AtomJobList)
		m.runtime.Logger.Error(err.Error())
		return
	}
	jobList := strings.Split(m.runtime.AtomJobList, ",")
	for _, atomName := range jobList {
		atomName = strings.TrimSpace(atomName)
		if atomName == "" {
			continue
		}
		atom := m.GetAtomJobInstance(atomName)
		if atom == nil {
			err = fmt.Errorf("atomJob(%s) not found", atomName)
			m.runtime.Logger.Error(err.Error())
			return
		}
		m.Runners = append(m.Runners, atom)
		m.runtime.Logger.Info(fmt.Sprintf("atomJob:%s instance load success", atomName))
	}
	return
}

func (m *JobGenericManager) tryFileLock(lockFile string, timeout time.Duration) (
	locked bool, flockP *flock.Flock) {
	m.runtime.Logger.Info(fmt.Sprintf("try to lock file:%s", lockFile))
	flockP = flock.New(lockFile)
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	locked, err := flockP.TryLockContext(ctx, time.Second)
	if err != nil {
		m.runtime.Logger.Error(fmt.Sprintf("try to lock file:%s failed,err:%s", lockFile, err))
		return false, nil
	}
	if !locked {
		m.runtime.Logger.Error(fmt.Sprintf("try to lock file:%s failed", lockFile))
		return false, nil
	}
	m.runtime.Logger.Info(fmt.Sprintf("try to lock file:%s success", lockFile))
	return true, flockP
}

// RunAtomJobs 顺序执行原子任务
func (m *JobGenericManager) RunAtomJobs() (err error) {
	defer func() {
		// err最后输出到标准错误
		if err != nil {
			m.runtime.PrintToStderr(err.Error() + "\n")
		}
	}()
	defer func() {
		if r := recover(); r != nil {
			err = fmt.Errorf("%s", string(debug.Stack()))
		}
	}()

	m.runtime.StartHeartbeat(10 * time.Second)

	defer m.runtime.StopHeartbeat()

	var locked bool
	var flockP *flock.Flock = nil
	if m.runtime.MultiProcessConcurr > 0 {
		rand.Seed(time.Now().UnixNano())

		lockFile := fmt.Sprintf("actuator_%d.lock", rand.Intn(1000)%m.runtime.MultiProcessConcurr)
		lockFile = filepath.Join(consts.PackageSavePath, lockFile)
		locked, flockP = m.tryFileLock(lockFile, 7*24*time.Hour)
		if !locked {
			// 获取Lock 失败，流程需要失败
			err = fmt.Errorf("get lock failed :%+v", locked)
			return
		}
	}
	if locked && flockP != nil {
		defer flockP.Unlock()
	}

	for _, runner := range m.Runners {
		name := util.GetTypeName(runner)
		m.runtime.Logger.Info(fmt.Sprintf("begin to run %s init", name))
		if err = runner.Init(m.runtime); err != nil {
			return
		}
		m.runtime.Logger.Info(fmt.Sprintf("begin to run %s", name))
		err = runner.Run()
		if err != nil {
			m.runtime.Logger.Info(fmt.Sprintf("runner %s run failed,err:%s", name, err))
			// err = runner.Rollback()
			// if err != nil {
			// 	err = fmt.Errorf("runner %s rollback failed,err:%+v", name, err)
			// 	m.runtime.Logger.Error(err.Error())
			// 	return
			// }
			// m.runtime.Logger.Info(fmt.Sprintf("runner %s rollback success!!!", name))
			return
		}
		m.runtime.Logger.Info(fmt.Sprintf("finished run %s", name))
	}
	m.runtime.Logger.Info(fmt.Sprintf("run all atomJobList:%s success", m.runtime.AtomJobList))

	m.runtime.OutputPipeContextData()
	return
}

func (m *JobGenericManager) atomjobsMapperLoading() {
	m.once.Do(func() {
		m.atomJobMapper = make(map[string]AtomJobCreatorFunc)
		m.atomJobMapper[atomsys.NewSysInit().Name()] = atomsys.NewSysInit

		// redis atom jobs
		m.atomJobMapper[atomredis.NewRedisInstall().Name()] = atomredis.NewRedisInstall
		m.atomJobMapper[atomredis.NewRedisReplicaOf().Name()] = atomredis.NewRedisReplicaOf
		m.atomJobMapper[atomredis.NewRedisReplicaBatch().Name()] = atomredis.NewRedisReplicaBatch
		m.atomJobMapper[atomredis.NewRedisClusterForget().Name()] = atomredis.NewRedisClusterForget
		m.atomJobMapper[atomredis.NewClusterMeetSlotsAssign().Name()] = atomredis.NewClusterMeetSlotsAssign
		m.atomJobMapper[atomproxy.NewTwemproxyInstall().Name()] = atomproxy.NewTwemproxyInstall
		m.atomJobMapper[atomredis.NewRedisBackup().Name()] = atomredis.NewRedisBackup
		m.atomJobMapper[atomredis.NewTendisKeysPattern().Name()] = atomredis.NewTendisKeysPattern
		m.atomJobMapper[atomredis.NewTendisKeysPatternDelete().Name()] = atomredis.NewTendisKeysPatternDelete
		m.atomJobMapper[atomredis.NewTendisKeysFilesDelete().Name()] = atomredis.NewTendisKeysFilesDelete
		m.atomJobMapper[atomproxy.NewPredixyInstall().Name()] = atomproxy.NewPredixyInstall
		m.atomJobMapper[atomproxy.NewProxyReUse().Name()] = atomproxy.NewProxyReUse
		m.atomJobMapper[atomredis.NewTendisssdDrRestore().Name()] = atomredis.NewTendisssdDrRestore
		m.atomJobMapper[atomproxy.NewTwemproxyOperate().Name()] = atomproxy.NewTwemproxyOperate
		m.atomJobMapper[atomproxy.NewPredixyOperate().Name()] = atomproxy.NewPredixyOperate
		m.atomJobMapper[atomredis.NewRedisShutdown().Name()] = atomredis.NewRedisShutdown
		m.atomJobMapper[atomredis.NewRedisFlushData().Name()] = atomredis.NewRedisFlushData
		m.atomJobMapper[atomsys.NewRedisCapturer().Name()] = atomsys.NewRedisCapturer
		m.atomJobMapper[atomsys.NewHotkeyAnalysis().Name()] = atomsys.NewHotkeyAnalysis
		m.atomJobMapper[atomredis.NewRedisSwitch().Name()] = atomredis.NewRedisSwitch
		m.atomJobMapper[atomredis.NewRedisSwitchPreCheck().Name()] = atomredis.NewRedisSwitchPreCheck
		m.atomJobMapper[atomredis.NewBkDbmonInstall().Name()] = atomredis.NewBkDbmonInstall
		m.atomJobMapper[atomredis.NewClusterMigrateSlots().Name()] = atomredis.NewClusterMigrateSlots
		m.atomJobMapper[atomredis.NewRedisDtsDataCheck().Name()] = atomredis.NewRedisDtsDataCheck
		m.atomJobMapper[atomredis.NewRedisDtsDataRepair().Name()] = atomredis.NewRedisDtsDataRepair
		m.atomJobMapper[atomredis.NewRedisAddDtsServer().Name()] = atomredis.NewRedisAddDtsServer
		m.atomJobMapper[atomredis.NewRedisRemoveDtsServer().Name()] = atomredis.NewRedisRemoveDtsServer
		m.atomJobMapper[atomredis.NewRedisCliConnsKill().Name()] = atomredis.NewRedisCliConnsKill
		m.atomJobMapper[atomproxy.NewPredixyConfServersRewrite().Name()] = atomproxy.NewPredixyConfServersRewrite
		m.atomJobMapper[atomproxy.NewProxyVersionUpgrade().Name()] = atomproxy.NewProxyVersionUpgrade
		m.atomJobMapper[atomredis.NewRedisMaxMemoryDynamicalSet().Name()] = atomredis.NewRedisMaxMemoryDynamicalSet
		m.atomJobMapper[atomredis.NewRedisConfigSet().Name()] = atomredis.NewRedisConfigSet
		m.atomJobMapper[atomsys.NewChangePassword().Name()] = atomsys.NewChangePassword
		m.atomJobMapper[atomredis.NewRedisLoadModules().Name()] = atomredis.NewRedisLoadModules
		m.atomJobMapper[atomproxy.NewPredixyAddModulesCmds().Name()] = atomproxy.NewPredixyAddModulesCmds
		m.atomJobMapper[atomredis.NewRedisReshape().Name()] = atomredis.NewRedisReshape
		m.atomJobMapper[atomredis.NewClusterResetFlushMeet().Name()] = atomredis.NewClusterResetFlushMeet
		m.atomJobMapper[atomredis.NewReplicasForceResync().Name()] = atomredis.NewReplicasForceResync
		m.atomJobMapper[atomredis.NewRedisLocalDoDR().Name()] = atomredis.NewRedisLocalDoDR

		// 老备份系统
		// m.atomJobMapper[atomredis.NewRedisDataRecover().Name()] = atomredis.NewRedisDataRecover
		m.atomJobMapper[atomredis.NewRedisDataStructure().Name()] = atomredis.NewRedisDataStructure
		m.atomJobMapper[atomredis.NewRedisRollback().Name()] = atomredis.NewRedisRollback
		m.atomJobMapper[atomredis.NewRedisRollbackVerify().Name()] = atomredis.NewRedisRollbackVerify
		m.atomJobMapper[atomredis.NewRedisRollbackFormCluster().Name()] = atomredis.NewRedisRollbackFormCluster
		m.atomJobMapper[atomredis.NewClusterMeetCheckFinish().Name()] = atomredis.NewClusterMeetCheckFinish
		m.atomJobMapper[atomredis.NewRedisDtsOnlineSwitch().Name()] = atomredis.NewRedisDtsOnlineSwitch
		m.atomJobMapper[atomredis.NewRedisVersionUpdate().Name()] = atomredis.NewRedisVersionUpdate
		m.atomJobMapper[atomredis.NewRedisConfRefresh().Name()] = atomredis.NewRedisConfRefresh
		m.atomJobMapper[atomredis.NewRedisClusterFailover().Name()] = atomredis.NewRedisClusterFailover
		// scene needs.
		m.atomJobMapper[atomproxy.NewTwemproxySceneCheckBackends().Name()] = atomproxy.NewTwemproxySceneCheckBackends
		m.atomJobMapper[atomredis.NewRedisSceneSyncCheck().Name()] = atomredis.NewRedisSceneSyncCheck
		m.atomJobMapper[atomredis.NewRedisSceneKillDeadConn().Name()] = atomredis.NewRedisSceneKillDeadConn
		m.atomJobMapper[atomredis.NewRedisSceneSyncPrams().Name()] = atomredis.NewRedisSceneSyncPrams
		m.atomJobMapper[atomsys.NewRestartExporter().Name()] = atomsys.NewRestartExporter
		m.atomJobMapper[atomsys.NewReverseAPIConfig().Name()] = atomsys.NewReverseAPIConfig
		// 迁移
		m.atomJobMapper[atomredis.NewRedisReuploadOldBackupRecords().Name()] =
			atomredis.NewRedisReuploadOldBackupRecords
		// 内存分析
		m.atomJobMapper[atomsys.NewKeyStat().Name()] = atomsys.NewKeyStat
		m.atomJobMapper[atomsys.NewKeyStatSetMaxmemoryPolicy().Name()] = atomsys.NewKeyStatSetMaxmemoryPolicy
		m.atomJobMapper[atomsys.NewValueExtract().Name()] = atomsys.NewValueExtract

	})
}

// SupportAtomJobs 返回支持的atomJob列表
func (m *JobGenericManager) SupportAtomJobs() []string {
	m.atomjobsMapperLoading()
	atomJobs := make([]string, 0, len(m.atomJobMapper))
	for k := range m.atomJobMapper {
		atomJobs = append(atomJobs, k)
	}
	return atomJobs
}

// GetAtomJobInstance 根据atomJobName,从m.atomJobMapper中获取其creator函数,执行creator函数
func (m *JobGenericManager) GetAtomJobInstance(atomJob string) jobruntime.JobRunner {
	m.atomjobsMapperLoading()
	creator, ok := m.atomJobMapper[strings.ToLower(atomJob)]
	if ok {
		return creator()
	}
	return nil
}
