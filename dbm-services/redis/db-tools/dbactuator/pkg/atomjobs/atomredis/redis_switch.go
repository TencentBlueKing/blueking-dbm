package atomredis

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"net"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"dbm-services/redis/db-tools/dbactuator/models/myredis"
	"dbm-services/redis/db-tools/dbactuator/pkg/consts"
	"dbm-services/redis/db-tools/dbactuator/pkg/jobruntime"
	"dbm-services/redis/db-tools/dbactuator/pkg/util"

	"github.com/go-playground/validator/v10"
)

/*
	支持集群切换
		1. Twemproxy + Tendis 架构支持
		2. Predixy + RedisCluster （TODO)

	单实例切换（TODO）
		1. 单实例绑定了 DNS/CLB/北极星
		2. 这里需要 直接调用 接口，进行切换

	是否同城：： 这里在Actor 不能校验！！！，所以， 这个参数传过来也没用 >_<

	// 输入参数
	{
    "cluster_meta":{
        "bk_biz_id":1,
        "immute_domain":"xx.db",
        "cluster_type":"xxx",
        "major_version":"sss",
        "twemproxy_set":[
            "1.1.a.1:50000"
        ],
        "redis_master_set":[
            "2.2.b.2:30000 1-10"
        ],
        "redis_slave_set":[
            "2.3.c.4:30000 1-10"
        ],
        "proxy_pass":"**",
        "storage_pass":"**"
    },
    "switch_info":[
        {
            "master":{
                "ip":"1.1.a.1",
                "port":30000,
            },
            "slave":{
                "ip":"1.1.b.2",
                "port":30000,
            }
        }
    ],
    "switch_condition":{
        "is_check_sync":true,
        "slave_master_diff_time":61,
        "last_io_second_ago":100,
        "can_write_before_switch":true,
        "sync_type":"msms"
    }
}
*/

// InstanceSwitchParam switch param
type InstanceSwitchParam struct {
	MasterInfo InstanceParam `json:"master"`
	SlaveInfo  InstanceParam `json:"slave"`
}

// InstanceParam instance (tendis/predixy/twemproxy) info
type InstanceParam struct {
	IP   string `json:"ip"`
	Port int    `json:"port"`
	// Passwrod string `json:"password"`
}

// SwitchSyncCheckParam swtich sync check param
type SwitchSyncCheckParam struct {
	IsCheckSync              bool `json:"is_check_sync"`          // 代表是否需要强制切换
	MaxSlaveMasterDiffTime   int  `json:"slave_master_diff_time"` // 最大心跳时间
	MaxSlaveLastIOSecondsAgo int  `json:"last_io_second_ago"`     // slave io线程最大时间
	// http://tendis.cn/#/Tendisplus/知识库/集群/manual_failover
	SwitchOpt string `json:"switch_opt"` // CLUSTER FAILOVER [FORCE|TAKEOVER]

	// CanWriteBeforeSwitch ,控制 slave 是否可写 【切换前可写、切换后可写】
	CanWriteBeforeSwitch bool   `json:"can_write_before_switch"`
	InstanceSyncType     string `json:"sync_type"` // mms msms
}

// ClusterInfo 集群信息，
type ClusterInfo struct {
	BkBizID      int    `json:"bk_biz_id"`
	ImmuteDomain string `json:"immute_domain"`
	ClusterType  string `json:"cluster_type"`
	MajorVersion string `json:"major_version"`
	// ProxySet        []string          `json:"twemproxy_set"`        // addr ip:port
	ProxyStatusSet     map[string]string `json:"twemproxy_status_set"` // addr ip:port
	RedisMasterSet     []string          `json:"redis_master_set"`     // addr ip:port [seg_start seg_end]
	RedisSlaveSet      []string          `json:"redis_slave_set"`      // addr ip:port
	ProxyPassword      string            `json:"proxy_pass"`
	ProxyAdminPassword string            `json:"proxy_admin_pass"`
	StoragePassword    string            `json:"storage_pass"`
	// CacheBackupMode 可选(aof/rdb), 决定 cluster 互切降级方向(old_master 变从库)的 appendonly 目标值;
	// rdb 模式从库不开 AOF, aof / 未配置(空)时开 AOF. 缺省按现状口径(aof)处理.
	CacheBackupMode string `json:"cache_backup_mode"`
}

// SwitchParam cluster bind entry
type SwitchParam struct {
	ClusterMeta    ClusterInfo           `json:"cluster_meta"`
	SwitchRelation []InstanceSwitchParam `json:"switch_info"`
	SyncCondition  SwitchSyncCheckParam  `json:"switch_condition"`
}

type SwitchInstacne struct {
	IP     string `json:"ip"`
	Port   int    `json:"port"`
	Target struct {
		IP          string `json:"ip"`
		Port        int    `json:"port"`
		IsSwitched  bool   `json:"is_switched"`
		SwitchTime  int64  `json:"switch_time"`
		SwitchCount int    `json:"switch_times"`
	} `json:"target"`
}

// RedisSwitch entry
type RedisSwitch struct {
	runtime *jobruntime.JobGenericRuntime
	params  *SwitchParam

	HasLastSwitched bool
	SwitchRstFile   string
	SwitchFeild     map[string]*SwitchInstacne

	errChan chan error
}

// NewRedisSwitch 创建一个redis switch对象, 支持切换重试
// 1. cluster模式下， cluster forget, 2.  切换逻辑验证, 3. 同步状态校验
func NewRedisSwitch() jobruntime.JobRunner {
	return &RedisSwitch{
		SwitchFeild: map[string]*SwitchInstacne{},
	}
}

var (
	supportedClusterType            map[string]struct{}
	slaveOfNoOneWaitDuration        = 3 * time.Second
	predixyAdminChangeMaxRetry      = 3
	predixyAdminChangeRetryInterval = 1 * time.Second
)

func init() {
	supportedClusterType = map[string]struct{}{}
	supportedClusterType[consts.TendisTypeTwemproxyTendisSSDInstance] = struct{}{}
	supportedClusterType[consts.TendisTypeTwemproxyRedisInstance] = struct{}{}
	supportedClusterType[consts.TendisTypePredixyTendisplusCluster] = struct{}{}
	supportedClusterType[consts.TendisTypePredixyTendisplusInstance] = struct{}{}
	supportedClusterType[consts.TendisTypePredixyRedisCluster] = struct{}{}
	supportedClusterType[consts.TendisTypeRedisCluster] = struct{}{}
	supportedClusterType[consts.TendisTypeRedisInstance] = struct{}{}
}

// Init 初始化
func (job *RedisSwitch) Init(m *jobruntime.JobGenericRuntime) error {
	job.runtime = m
	err := json.Unmarshal([]byte(job.runtime.PayloadDecoded), &job.params)
	if err != nil {
		job.runtime.Logger.Error(fmt.Sprintf("json.Unmarshal failed,err:%+v", err))
		return err
	}

	// 参数有效性检查
	validate := validator.New()
	err = validate.Struct(job.params)
	if err != nil {
		if _, ok := err.(*validator.InvalidValidationError); ok {
			job.runtime.Logger.Error("RedisSwitch Init params validate failed,err:%v,params:%+v",
				err, job.params)
			return err
		}
		for _, err := range err.(validator.ValidationErrors) {
			job.runtime.Logger.Error("RedisSwitch Init params validate failed,err:%v,params:%+v",
				err, job.params)
			return err
		}
	}

	// 集群类型支持校验
	if _, ok := supportedClusterType[job.params.ClusterMeta.ClusterType]; !ok {
		job.runtime.Logger.Error("unsupported cluster type :%s", job.params.ClusterMeta.ClusterType)
		return fmt.Errorf("unsupported cluster type :%s", job.params.ClusterMeta.ClusterType)
	}

	// 尝试加载，切换结果
	job.SwitchRstFile = fmt.Sprintf("%s.%s", job.runtime.UID, job.runtime.RootID)
	if _, err := os.Stat(job.SwitchRstFile); err == nil {
		if fc, err := os.ReadFile(job.SwitchRstFile); err != nil {
			job.runtime.Logger.Warn("read switch result file %s:%+v", job.SwitchRstFile, err)
		} else {
			if err := json.Unmarshal(fc, &job.SwitchFeild); err != nil {
				job.HasLastSwitched = true
				job.runtime.Logger.Warn("load switch result from file %s:%+v", job.SwitchRstFile, err)
			}
			x, _ := json.Marshal(job.SwitchFeild)
			job.runtime.Logger.Info("load switch result from file %s:%s", job.SwitchRstFile, x)
		}
	}
	return nil
}

// Run 运行切换逻辑
func (job *RedisSwitch) Run() (err error) {
	xx, _ := json.Marshal(job.params)
	job.runtime.Logger.Info("redisswitch start; params:%s", xx)

	// 保存切换结果 .
	defer func() {
		x, _ := json.Marshal(job.SwitchFeild)
		job.runtime.Logger.Info("save switch result 2 file %s:%s !", job.SwitchRstFile, x)
		//WriteFile truncates it before writing
		if err := os.WriteFile(job.SwitchRstFile, x, 0666); err != nil {
			job.runtime.Logger.Warn("rewrite switch result 2 file:%+v !", err)
		}
	}()

	// // 前置检查 - 独立出来
	// if err := job.precheckForSwitch(); err != nil {
	// 	job.runtime.Logger.Error("redisswitch precheck err:%v, params:%+v", err, job.params)
	// 	return err
	// }
	// job.runtime.Logger.Info("redisswitch precheck all success !")

	job.runtime.Logger.Info("redisswitch begin do storages switch .")
	// 执行切换， proxy并行，instance 窜行
	for idx, storagePair := range job.params.SwitchRelation {
		switchMaster := fmt.Sprintf("%s:%d", storagePair.MasterInfo.IP, storagePair.MasterInfo.Port)
		if _, ok := job.SwitchFeild[switchMaster]; !ok {
			job.SwitchFeild[switchMaster] = &SwitchInstacne{
				IP:   storagePair.MasterInfo.IP,
				Port: storagePair.MasterInfo.Port,
				Target: struct {
					IP          string `json:"ip"`
					Port        int    `json:"port"`
					IsSwitched  bool   `json:"is_switched"`
					SwitchTime  int64  `json:"switch_time"`
					SwitchCount int    `json:"switch_times"`
				}{IP: storagePair.SlaveInfo.IP, Port: storagePair.SlaveInfo.Port},
			}
		}
		// 跳过已切换的实例
		if job.SwitchFeild[switchMaster].Target.IsSwitched {
			x, _ := json.Marshal(job.SwitchFeild[switchMaster])
			job.runtime.Logger.Info("instance aleardy switched success, skip 4 this time:%d||%#v||%s", idx, storagePair, x)
			continue
		}

		if job.params.SyncCondition.CanWriteBeforeSwitch &&
			(consts.IsTwemproxyClusterType(job.params.ClusterMeta.ClusterType) ||
				job.params.ClusterMeta.ClusterType == consts.TendisTypePredixyTendisplusInstance) {
			if err := job.enableWrite4Slave(storagePair.SlaveInfo.IP,
				storagePair.SlaveInfo.Port, job.params.ClusterMeta.StoragePassword); err != nil {
				job.runtime.Logger.Error("enable write before change 2 master %d:[%+v];with err:%+v", idx, storagePair, err)
			}
		}
		// cache 架构从库为备份通常带着 appendonly=yes 运行(建同步时 CreateReplicaREL / dbmon CheckPersist 打开,
		// 或版本升级重建配置时 StepAppendonlyForReplica 写入). 它一旦被切换提升为 master,
		// 没有任何后续动作会把 appendonly 翻回 no, 运行态 yes 再被任何一次 config rewrite 固化,
		// 就成了重启也无法纠正的 AOF master. 因此关闭并落盘内聚在切换原语里: 角色变到哪, 配置跟到哪.
		if consts.IsRedisInstanceDbType(job.params.ClusterMeta.ClusterType) {
			if err := job.disableAppendonly4NewMaster(storagePair.SlaveInfo.IP,
				storagePair.SlaveInfo.Port, job.params.ClusterMeta.StoragePassword); err != nil {
				job.runtime.Logger.Error("disable appendonly before change 2 master %d:[%+v];with err:%+v", idx, storagePair, err)
				return err
			}
		}
		// 这里需要区分集群类型， 不同架构切换方式不一致
		if consts.IsTwemproxyClusterType(job.params.ClusterMeta.ClusterType) {
			job.runtime.Logger.Info("do switch of twemproxy arch %s:%s",
				job.params.ClusterMeta.ImmuteDomain, job.params.ClusterMeta.ClusterType)
			if err := job.doTendisStorageSwitch4Twemproxy(storagePair); err != nil {
				job.runtime.Logger.Error("redisswitch switch failed when do %d:[%+v];with err:%+v", idx, storagePair, err)
				return err
			}
			if err := job.doSlaveOfNoOne4NewMaster(storagePair.SlaveInfo.IP,
				storagePair.SlaveInfo.Port, job.params.ClusterMeta.StoragePassword); err != nil {
				job.runtime.Logger.Error("redisswitch slaveof no one failed when do %d:[%+v];with err:%+v", idx, storagePair, err)
				return err
			}
			// 可能有 部分proxy 挂掉了（元数据里边时Unavaiable状态）， 会导致切换失败
			// if err := job.checkProxyConsistency(); err != nil {
			// 	job.runtime.Logger.Error("redisswitch after check all proxy backends consistency with err:%+v", err)
			// 	return err
			// }
		} else if job.params.ClusterMeta.ClusterType == consts.TendisTypePredixyTendisplusInstance {
			job.runtime.Logger.Info("do switch of predixy standalone arch %s:%s",
				job.params.ClusterMeta.ImmuteDomain, job.params.ClusterMeta.ClusterType)
			if err := job.doTendisStorageSwitch4PredixyStandalone(storagePair); err != nil {
				job.runtime.Logger.Error("redisswitch switch failed when do %d:[%+v];with err:%+v", idx, storagePair, err)
				return err
			}
			if err := job.doSlaveOfNoOne4NewMaster(storagePair.SlaveInfo.IP,
				storagePair.SlaveInfo.Port, job.params.ClusterMeta.StoragePassword); err != nil {
				job.runtime.Logger.Error("redisswitch slaveof no one failed when do %d:[%+v];with err:%+v", idx, storagePair, err)
				return err
			}
		} else if consts.IsClusterDbType(job.params.ClusterMeta.ClusterType) {
			if err := job.doTendisStorageSwitch4Cluster(storagePair); err != nil {
				job.runtime.Logger.Error("redisswitch switch failed when do %d:[%+v];with err:%+v", idx, storagePair, err)
				return err
			}
		} else if consts.TendisTypeRedisInstance == job.params.ClusterMeta.ClusterType {
			job.tryShutdownMasterInstance(storagePair.MasterInfo.IP,
				storagePair.MasterInfo.Port, job.params.ClusterMeta.StoragePassword)

			if err := job.doSlaveOfNoOne4NewMaster(storagePair.SlaveInfo.IP,
				storagePair.SlaveInfo.Port, job.params.ClusterMeta.StoragePassword); err != nil {
				job.runtime.Logger.Error("redisswitch slaveof no one failed when do %d:[%+v];with err:%+v", idx, storagePair, err)
				return err
			}
		} else {
			job.runtime.Logger.Error("unsupported cluster type :%+v", job.params.ClusterMeta)
		}
		job.runtime.Logger.Info("switch from:%s:%d to:%s:%d success",
			storagePair.MasterInfo.IP, storagePair.MasterInfo.Port,
			storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port)
	}
	job.runtime.Logger.Info("redisswitch switch all success; domain:%s", job.params.ClusterMeta.ImmuteDomain)
	return nil
}

func (job *RedisSwitch) enableWrite4Slave(ip string, port int, pass string) error {
	newMasterAddr := fmt.Sprintf("%s:%d", ip, port)
	newMasterConn, err := myredis.NewRedisClientWithRetry(newMasterAddr,
		pass, 0, job.params.ClusterMeta.ClusterType, time.Second*10)
	if err != nil {
		return err
	}
	defer newMasterConn.Close()
	rst, err := newMasterConn.ConfigSet("slave-read-only", "no")
	if err != nil {
		job.runtime.Logger.Error("[%s] config set slave-read-only no for failed:%+v", newMasterAddr, err)
		return err
	}
	if rst != "OK" {
		job.runtime.Logger.Error("[%s] config set slave-read-only no failed:%s", newMasterAddr, rst)
		return fmt.Errorf("slaveofNooNE:%s", rst)
	}
	job.runtime.Logger.Info("[%s] config set slave-read-only no result:%s", newMasterAddr, rst)
	return nil
}

// disableAppendonly4NewMaster cache 架构从库升主前关闭 AOF 并落盘.
//
// 只关运行态不够: conf 文件里残留的 appendonly yes 会在下次重启时打回原形,
// 而切换链路里其他动作(如 trySetMasterAuth)的 config rewrite 恰恰会把运行态固化.
// 所以这里 config set + config rewrite 一起做, 保证磁盘配置与升主后的角色一致.
func (job *RedisSwitch) disableAppendonly4NewMaster(ip string, port int, pass string) error {
	newMasterAddr := fmt.Sprintf("%s:%d", ip, port)
	newMasterConn, err := myredis.NewRedisClientWithRetry(newMasterAddr,
		pass, 0, job.params.ClusterMeta.ClusterType, time.Second*10)
	if err != nil {
		return err
	}
	defer newMasterConn.Close()
	rst, err := newMasterConn.ConfigSet("appendonly", "no")
	if err != nil {
		job.runtime.Logger.Error("[%s] config set appendonly no failed:%+v", newMasterAddr, err)
		return err
	}
	if rst != "OK" {
		job.runtime.Logger.Error("[%s] config set appendonly no failed:%s", newMasterAddr, rst)
		return fmt.Errorf("appendonlyNo:%s", rst)
	}
	if _, err := newMasterConn.ConfigRewrite(); err != nil {
		job.runtime.Logger.Error("[%s] config rewrite after appendonly no failed:%+v", newMasterAddr, err)
		return err
	}
	job.runtime.Logger.Info("[%s] config set appendonly no + rewrite success", newMasterAddr)
	return nil
}

func (job *RedisSwitch) doSlaveOfNoOne4NewMaster(ip string, port int, pass string) error {
	newMasterAddr := fmt.Sprintf("%s:%d", ip, port)
	job.runtime.Logger.Info("[%s] before exec SLAVEOF NO ONE wait %s chessing master",
		newMasterAddr, slaveOfNoOneWaitDuration)
	if slaveOfNoOneWaitDuration > 0 {
		time.Sleep(slaveOfNoOneWaitDuration)
	}
	newMasterConn, err := myredis.NewRedisClientWithRetry(newMasterAddr,
		pass, 1, job.params.ClusterMeta.ClusterType, time.Second*10)
	if err != nil {
		return fmt.Errorf("[%s] conn new master failed :%+v", newMasterAddr, err)
	}
	defer newMasterConn.Close()
	rst, err := newMasterConn.SlaveOf("No", "oNE")
	if err != nil {
		job.runtime.Logger.Error("[%s] exec slaveof No oNE for failed:%+v", newMasterAddr, err)
		return fmt.Errorf("[%s] exec slaveof No oNE for failed:%+v", newMasterAddr, err)
	}
	if rst != "OK" {
		job.runtime.Logger.Error("[%s] exec slaveof No oNE for failed:%s", newMasterAddr, rst)
		return fmt.Errorf("[%s] slaveofNooNE:%s", newMasterAddr, rst)
	}
	_, err = newMasterConn.ConfigRewrite()
	if err != nil {
		return fmt.Errorf("[%s] exec ConfigRewrite for failed:%+v", newMasterAddr, err)
	}
	job.runtime.Logger.Info("[%s] exec slaveof No oNE for result:%s", newMasterAddr, rst)
	return nil
}

// tryShutdownMasterInstance 尝试去关掉master实例，使得长链接断开，重连到新的master实例上去
func (job *RedisSwitch) tryShutdownMasterInstance(ip string, port int, pass string) {
	oldMasterAddr := fmt.Sprintf("%s:%d", ip, port)
	oldMasterConn, err := myredis.NewRedisClientWithRetry(oldMasterAddr,
		pass, 1, job.params.ClusterMeta.ClusterType, time.Second*10)
	if err != nil {
		job.runtime.Logger.Warn("[%s] conn old master failed:%+v", oldMasterAddr, err)
		return
	}
	defer oldMasterConn.Close()
	job.runtime.Logger.Warn("[%s] try shutdown instance , when RedisInstance exec switch.", oldMasterAddr)
	// NOSAVE: 这台实例有存盘点时, 裸 SHUTDOWN 会先做一次阻塞式 SAVE, 长链接迟迟不断;
	// 而这份数据紧接着就会被"作为新从库重新同步"整个覆盖掉, 存下来没人用
	if _, err := oldMasterConn.DoCommand([]string{"ShutDown", "NOSAVE"}, 0); err != nil {
		job.runtime.Logger.Warn("[%s] shutdown old master failed:%+v", oldMasterAddr, err)
	}
}

// doTendisStorageSwitch4Cluster rediscluster 类型架构切换姿势 http://redis.cn/commands/cluster-failover.html
func (job *RedisSwitch) doTendisStorageSwitch4Cluster(storagePair InstanceSwitchParam) error {
	newMasterAddr := fmt.Sprintf("%s:%d", storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port)
	newMasterConn, err := myredis.NewRedisClientWithRetry(newMasterAddr,
		job.params.ClusterMeta.StoragePassword, 0, job.params.ClusterMeta.ClusterType, time.Second*10)
	if err != nil {
		return err
	}
	defer newMasterConn.Close()

	for i := 0; i < 10; i++ {
		// 该命令只能在群集slave节点执行，让slave节点进行一次人工故障切换。
		if job.params.SyncCondition.SwitchOpt == "" {
			if rst := newMasterConn.InstanceClient.ClusterFailover(context.TODO()); rst.Err() != nil {
				job.runtime.Logger.Error("on [%s] exec %s  failed:%+v", newMasterAddr, rst.String(), err)
			}
		} else {
			if _, err = newMasterConn.DoCommand([]string{"CLUSTER", "FAILOVER",
				job.params.SyncCondition.SwitchOpt}, 0); err != nil {
				job.runtime.Logger.Error("exec cluster FAILOVER %s for %s failed:%+v",
					newMasterAddr, job.params.SyncCondition.SwitchOpt, err)
			}
		}
		job.runtime.Logger.Info("sleep 60s, witing vote :%s", newMasterAddr)
		time.Sleep(time.Second * 60) // 预留足够的投票时间
		infomap := map[string]string{}
		if infomap, err = newMasterConn.Info("replication"); err != nil {
			job.runtime.Logger.Error("exec info replication for %s failed:%s", newMasterAddr, err)
			job.setSwitchRst(storagePair, false) // 这里基本不应该有的结果.
			err = fmt.Errorf("ErrInfo:%s", err)
		} else {
			job.runtime.Logger.Info("on [%s] info replication : %+v", newMasterAddr, infomap)
			if strings.ToUpper(infomap["role"]) == "SLAVE" {
				job.runtime.Logger.Error("on [%s] exec cluster failover %s with no err, but role is <SLAVE>",
					newMasterAddr, job.params.SyncCondition.SwitchOpt)
				job.setSwitchRst(storagePair, false)
				err = fmt.Errorf("Err:SwitchFailed4Role<SLAVE>")
			} else {
				job.setSwitchRst(storagePair, true)
				job.trySetMasterAuth(storagePair)
				job.runtime.Logger.Info("on [%s] exec cluster failover %s with no err, and role is <MASTER>",
					newMasterAddr, job.params.SyncCondition.SwitchOpt)
				break
			}
		}

		confFile, _ := myredis.GetRedisLoccalConfFile(storagePair.SlaveInfo.Port)
		sedCmd := fmt.Sprintf("sed -i -e '/^slaveof/d' %s", confFile)
		job.runtime.Logger.Info(sedCmd)
		if _, err2 := util.RunBashCmd(sedCmd, "", nil, 10*time.Second); err2 != nil {
			job.runtime.Logger.Warn("[%s] exec ConfigRewrite for failed:%+v", newMasterAddr, err2)
		}

		if _, err2 := newMasterConn.ConfigRewrite(); err2 != nil {
			job.runtime.Logger.Warn("[%s] exec ConfigRewrite for failed:%+v", newMasterAddr, err2)
		}
	}
	if err != nil {
		return err
	}

	clusterNodes, _ := newMasterConn.GetClusterNodes()
	job.runtime.PipeContextData = clusterNodes
	x, _ := json.Marshal(clusterNodes)
	job.runtime.Logger.Info("switch succ from:%s:%d to:%s:%d ^_^ ; current clusterNodes:%s",
		storagePair.MasterInfo.IP, storagePair.MasterInfo.Port,
		storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port, x)
	return nil
}

// cluster模式下，执行互切，尝试给新slave（OldMaster）设置密码
func (job *RedisSwitch) trySetMasterAuth(sp InstanceSwitchParam) {
	oldAddr := fmt.Sprintf("%s:%d", sp.MasterInfo.IP, sp.MasterInfo.Port)
	conn, err := myredis.NewRedisClientWithRetry(oldAddr,
		job.params.ClusterMeta.StoragePassword, 0, job.params.ClusterMeta.ClusterType, time.Second*10)
	if err != nil {
		job.runtime.Logger.Warn("try conn old master :%s:%d failed:%+v", sp.MasterInfo.IP, sp.MasterInfo.Port, err)
		return
	}
	defer conn.Close()
	if _, err := conn.ConfigSet("masterauth", job.params.ClusterMeta.StoragePassword); err != nil {
		job.runtime.Logger.Warn("try set old master :%s:%d failed:%+v", sp.MasterInfo.IP, sp.MasterInfo.Port, err)
	}
	// cluster failover 后 old_master 已自动成为 new_master 的从库, cache 架构按集群备份模式设置 appendonly:
	// rdb 备份的从库不开 AOF(与 dbmon CheckPersist 对 rdb 模式从库关 AOF 的口径一致);
	// aof / 未配置(空)时开 AOF, 与升级链路重建配置的 StepAppendonlyForReplica 口径一致.
	// 随后的 rewrite 把磁盘配置一并翻过来.
	if consts.IsRedisInstanceDbType(job.params.ClusterMeta.ClusterType) {
		appendonlyTarget := "yes"
		if strings.EqualFold(strings.TrimSpace(job.params.ClusterMeta.CacheBackupMode), "rdb") {
			appendonlyTarget = "no"
		}
		if _, err := conn.ConfigSet("appendonly", appendonlyTarget); err != nil {
			job.runtime.Logger.Warn("try set old master :%s:%d appendonly %s failed:%+v",
				sp.MasterInfo.IP, sp.MasterInfo.Port, appendonlyTarget, err)
		}
	}
	if _, err := conn.ConfigRewrite(); err != nil {
		job.runtime.Logger.Warn("try rewrite old master :%s:%d failed:%+v", sp.MasterInfo.IP, sp.MasterInfo.Port, err)
	}
	job.runtime.Logger.Info("try set new slave masterAuth :%s:%d success ^_^", sp.MasterInfo.IP, sp.MasterInfo.Port)
}

// doTendisStorageSwitch4Twemproxy 刷新twemproxy 后端
func (job *RedisSwitch) doTendisStorageSwitch4Twemproxy(storagePair InstanceSwitchParam) error {
	wg := &sync.WaitGroup{}
	errCh := make(chan error, len(job.params.ClusterMeta.ProxyStatusSet))
	for proxy, status := range job.params.ClusterMeta.ProxyStatusSet {
		wg.Add(1)
		go func(wg *sync.WaitGroup, proxy string, status string) {
			defer wg.Done()
			addrx := strings.Split(proxy, ":")
			port, _ := strconv.Atoi(addrx[1])
			rst, err := util.DoSwitchTwemproxyBackends(addrx[0], port,
				fmt.Sprintf("%s:%d", storagePair.MasterInfo.IP, storagePair.MasterInfo.Port),
				fmt.Sprintf("%s:%d", storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port))
			if err != nil || (!strings.Contains(rst, "success") &&
				!strings.Contains(rst, "exits in server pool nosqlproxy")) && status == "running" {
				errCh <- fmt.Errorf("[%s:%d]switch proxy [%s:%s] to:%s:%d result:%s,err:%+v",
					storagePair.MasterInfo.IP, storagePair.MasterInfo.Port, proxy, status,
					storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port, rst, err)
			}
			job.runtime.Logger.Info("[%s:%d]switch proxy [%s:%s] to:%s:%d result:%s",
				storagePair.MasterInfo.IP, storagePair.MasterInfo.Port, proxy, status,
				storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port, rst)
		}(wg, proxy, status)
	}
	wg.Wait()
	close(errCh)

	for someErr := range errCh {
		return someErr
	}
	job.setSwitchRst(storagePair, true)
	job.runtime.Logger.Info("[%s:%d]all proxy(running) switch succ to:%s:%d ^_^",
		storagePair.MasterInfo.IP, storagePair.MasterInfo.Port,
		storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port)
	return nil
}

// doTendisStorageSwitch4PredixyStandalone 刷新 Predixy StandaloneServerPool 后端 (ADMIN CHANGE)
func (job *RedisSwitch) doTendisStorageSwitch4PredixyStandalone(storagePair InstanceSwitchParam) error {
	if strings.TrimSpace(job.params.ClusterMeta.ProxyAdminPassword) == "" {
		return fmt.Errorf("proxy_admin_pass is empty for cluster %s(%s)",
			job.params.ClusterMeta.ImmuteDomain, job.params.ClusterMeta.ClusterType)
	}
	if len(job.params.ClusterMeta.ProxyStatusSet) < 1 {
		return fmt.Errorf("where is proxies ??:%s", job.params.ClusterMeta.ImmuteDomain)
	}
	runningCount := 0
	for _, status := range job.params.ClusterMeta.ProxyStatusSet {
		if status == "running" {
			runningCount++
		}
	}
	if runningCount == 0 {
		return fmt.Errorf("no running predixy proxy found for %s", job.params.ClusterMeta.ImmuteDomain)
	}

	oldMasterAddr := fmt.Sprintf("%s:%d", storagePair.MasterInfo.IP, storagePair.MasterInfo.Port)
	newMasterAddr := fmt.Sprintf("%s:%d", storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port)

	wg := &sync.WaitGroup{}
	errCh := make(chan error, len(job.params.ClusterMeta.ProxyStatusSet))
	for proxy, status := range job.params.ClusterMeta.ProxyStatusSet {
		wg.Add(1)
		go func(proxy, status string) {
			defer wg.Done()
			ip, port, err := parseProxyHostPort(proxy)
			if err != nil {
				if status == "running" {
					errCh <- fmt.Errorf("[%s]switch predixy [%s:%s] to:%s failed:%+v",
						oldMasterAddr, proxy, status, newMasterAddr, err)
				} else {
					job.runtime.Logger.Warn("[%s]skip invalid non-running predixy [%s:%s]:%+v",
						oldMasterAddr, proxy, status, err)
				}
				return
			}
			if err := job.switchSinglePredixyBackend(ip, port, oldMasterAddr, newMasterAddr); err != nil {
				if status == "running" {
					errCh <- fmt.Errorf("[%s]switch predixy [%s:%s] to:%s failed:%+v",
						oldMasterAddr, proxy, status, newMasterAddr, err)
				} else {
					job.runtime.Logger.Warn("[%s]non-running predixy [%s:%s] switch to:%s failed(ignored):%+v",
						oldMasterAddr, proxy, status, newMasterAddr, err)
				}
				return
			}
			job.runtime.Logger.Info("[%s]switch predixy [%s:%s] to:%s success",
				oldMasterAddr, proxy, status, newMasterAddr)
		}(proxy, status)
	}
	wg.Wait()
	close(errCh)

	for someErr := range errCh {
		return someErr
	}
	job.setSwitchRst(storagePair, true)
	job.runtime.Logger.Info("[%s]all predixy(running) switch succ to:%s ^_^", oldMasterAddr, newMasterAddr)
	return nil
}

func (job *RedisSwitch) switchSinglePredixyBackend(ip string, port int, oldMasterAddr, newMasterAddr string) error {
	proxyAddr := fmt.Sprintf("%s:%d", ip, port)
	maxRetry := predixyAdminChangeMaxRetry
	if maxRetry <= 0 {
		maxRetry = 1
	}

	var lastErr error
	for attempt := 1; attempt <= maxRetry; attempt++ {
		cli, connErr := myredis.NewRedisClient(proxyAddr, job.params.ClusterMeta.ProxyAdminPassword,
			0, consts.TendisTypeRedisInstance, 10*time.Second)
		if connErr != nil {
			lastErr = connErr
		} else {
			rawRet, cmdErr := cli.DoCommand([]string{"admin", "change", oldMasterAddr, newMasterAddr}, 0)
			reply := strings.ToUpper(strings.TrimSpace(predixyReplyString(rawRet)))
			if cmdErr == nil && reply == "OK" {
				job.bestEffortPredixyConfigRewrite(cli, proxyAddr, oldMasterAddr, newMasterAddr)
				cli.Close()
				return nil
			}
			if cmdErr != nil {
				lastErr = cmdErr
			} else {
				lastErr = fmt.Errorf("predixy admin change response is not OK: %s", reply)
			}

			// 重试幂等判定: 若 INFO Servers 中 newMaster 已存活且 oldMaster 已不在存活列表，视为已切换成功
			if rawInfo, infoErr := cli.InstanceClient.Info(context.TODO(), "servers").Result(); infoErr == nil {
				if isPredixyBackendAlreadySwitched(myredis.ParsePredixyInfoServers(rawInfo), oldMasterAddr, newMasterAddr) {
					job.runtime.Logger.Info("[%s]predixy %s already switched (%s -> %s), treat as idempotent success",
						oldMasterAddr, proxyAddr, oldMasterAddr, newMasterAddr)
					job.bestEffortPredixyConfigRewrite(cli, proxyAddr, oldMasterAddr, newMasterAddr)
					cli.Close()
					return nil
				}
			}
			cli.Close()
		}

		job.runtime.Logger.Warn("[%s]predixy %s admin change to %s attempt %d/%d failed:%+v",
			oldMasterAddr, proxyAddr, newMasterAddr, attempt, maxRetry, lastErr)
		if attempt < maxRetry && predixyAdminChangeRetryInterval > 0 {
			time.Sleep(predixyAdminChangeRetryInterval)
		}
	}
	return lastErr
}

func (job *RedisSwitch) bestEffortPredixyConfigRewrite(
	cli *myredis.RedisClient, proxyAddr, oldMasterAddr, newMasterAddr string) {
	if rsp, err := cli.ConfigRewrite(); err != nil {
		job.runtime.Logger.Warn("[%s]predixy %s config rewrite after switch to %s failed(ignored):%+v",
			oldMasterAddr, proxyAddr, newMasterAddr, err)
	} else {
		job.runtime.Logger.Info("[%s]predixy %s config rewrite after switch to %s result:%s",
			oldMasterAddr, proxyAddr, newMasterAddr, rsp)
	}
}

func predixyReplyString(raw interface{}) string {
	switch v := raw.(type) {
	case nil:
		return ""
	case string:
		return v
	case []byte:
		return string(v)
	default:
		return fmt.Sprintf("%v", v)
	}
}

func isPredixyBackendAlreadySwitched(servers []*myredis.PredixyInfoServer, oldMasterAddr, newMasterAddr string) bool {
	hasLiveNew := false
	hasLiveOld := false
	for _, svr := range servers {
		if svr == nil || svr.CurrentIsFail == 1 {
			continue
		}
		if svr.Server == newMasterAddr {
			hasLiveNew = true
		}
		if svr.Server == oldMasterAddr {
			hasLiveOld = true
		}
	}
	return hasLiveNew && !hasLiveOld
}

func (job *RedisSwitch) setSwitchRst(storagePair InstanceSwitchParam, isSucc bool) {
	switchMaster := fmt.Sprintf("%s:%d", storagePair.MasterInfo.IP, storagePair.MasterInfo.Port)
	job.SwitchFeild[switchMaster].Target.SwitchCount += 1
	job.SwitchFeild[switchMaster].Target.IsSwitched = isSucc
	job.SwitchFeild[switchMaster].Target.SwitchTime = time.Now().Unix()
}

// Name 原子任务名
func (job *RedisSwitch) Name() string {
	return "redis_switch"
}

// Retry times
func (job *RedisSwitch) Retry() uint {
	return 2
}

// Rollback rollback
func (job *RedisSwitch) Rollback() error {
	return nil
}

/******************************************************************************************************/
// 独立 一个flow - node 出来
type RedisSwitchPreCheck struct {
	runtime *jobruntime.JobGenericRuntime
	params  *SwitchParam

	HasLastSwitched bool
	SwitchRstFile   string
	SwitchFeild     map[string]*SwitchInstacne

	errChan chan error
}

// NewRedisSwitch 创建一个redis switch对象, 支持切换重试
// 1. cluster模式下， cluster forget, 2.  切换逻辑验证, 3. 同步状态校验
func NewRedisSwitchPreCheck() jobruntime.JobRunner {
	return &RedisSwitchPreCheck{
		SwitchFeild: map[string]*SwitchInstacne{},
	}
}

// Init 初始化
func (job *RedisSwitchPreCheck) Init(m *jobruntime.JobGenericRuntime) error {
	job.runtime = m
	err := json.Unmarshal([]byte(job.runtime.PayloadDecoded), &job.params)
	if err != nil {
		job.runtime.Logger.Error(fmt.Sprintf("json.Unmarshal failed,err:%+v", err))
		return err
	}

	// 参数有效性检查
	validate := validator.New()
	err = validate.Struct(job.params)
	if err != nil {
		if _, ok := err.(*validator.InvalidValidationError); ok {
			job.runtime.Logger.Error("RedisSwitchPreCheck Init params validate failed,err:%v,params:%+v",
				err, job.params)
			return err
		}
		for _, err := range err.(validator.ValidationErrors) {
			job.runtime.Logger.Error("RedisSwitchPreCheck Init params validate failed,err:%v,params:%+v",
				err, job.params)
			return err
		}
	}

	// 集群类型支持校验
	if _, ok := supportedClusterType[job.params.ClusterMeta.ClusterType]; !ok {
		job.runtime.Logger.Error("unsupported cluster type :%s", job.params.ClusterMeta.ClusterType)
		return fmt.Errorf("unsupported cluster type :%s", job.params.ClusterMeta.ClusterType)
	}
	return nil
}

// Run 运行切换逻辑
func (job *RedisSwitchPreCheck) Run() (err error) {
	xx, _ := json.Marshal(job.params)
	job.runtime.Logger.Info("redisswitch start; params:%s", xx)

	// 前置检查
	if err := job.precheckForSwitch(); err != nil {
		job.runtime.Logger.Error("redisswitch precheck err:%v, params:%+v", err, job.params)
		return err
	}
	job.runtime.Logger.Info("redisswitch precheck all success !")
	return nil
}

// precheckForSwitch 切换前的检查
func (job *RedisSwitchPreCheck) precheckForSwitch() error {
	// // 1. 检查密码相同 job.params.ClusterMeta.StoragePassword
	// for _, pair := range job.params.SwitchRelation {
	// 	if pair.MasterInfo.Passwrod != job.params.ClusterMeta.StoragePassword {
	// 		return fmt.Errorf("err password not equal %s VS %s",
	// 			pair.MasterInfo.Passwrod, job.params.ClusterMeta.StoragePassword)
	// 	}
	// 	if pair.SlaveInfo.Passwrod != job.params.ClusterMeta.StoragePassword {
	// 		return fmt.Errorf("err password not equal %s VS %s",
	// 			pair.SlaveInfo.Passwrod, job.params.ClusterMeta.StoragePassword)
	// 	}
	// }

	runtimeMaster, err := job.GetClusterRuntimeMasters()
	if err != nil {
		return fmt.Errorf("err precheck get cluster {%s} runtime failed:%+v",
			job.params.ClusterMeta.ImmuteDomain, err)
	}
	xx, _ := json.Marshal(runtimeMaster)
	job.runtime.Logger.Info("precheck cluster current runtime masterS %s:%s",
		job.params.ClusterMeta.ImmuteDomain, xx)

	// 2. 检查old master 是集群的master节点
	oldmasters := map[string]struct{}{}
	for _, oldmaster := range job.params.ClusterMeta.RedisMasterSet {
		if strings.Contains(oldmaster, "-") { // "2.2.x.4:30000 0-1"
			oldmaster = strings.Split(oldmaster, " ")[0]
		}
		oldmasters[oldmaster] = struct{}{}
	}
	for _, pair := range job.params.SwitchRelation {
		switchFrom := fmt.Sprintf("%s:%d", pair.MasterInfo.IP, pair.MasterInfo.Port)
		if _, ok := oldmasters[switchFrom]; !ok {
			// 1. Old master 是集群Master
			// 2. old master 不原集群Master, 但新Master在集群里边 （需要获取当前集群Master 列表的函数）
			if segs, ok := runtimeMaster[switchFrom]; ok {
				if srst, ok := job.SwitchFeild[switchFrom]; ok {
					x, _ := json.Marshal(srst)
					job.runtime.Logger.Info("precheck instance is aleardy master yet %s.segs:%s", x, segs)
				} else {
					xx, _ := json.Marshal(pair)
					job.runtime.Logger.Info("precheck instance is aleardy master yet (NoSwitched??)%s.segs:%s", xx, segs)
				}
				continue
			}
			return fmt.Errorf("err switch from storage {%s} not in cluster {%s}",
				switchFrom, job.params.ClusterMeta.ImmuteDomain)
		}
	}

	if consts.TendisTypeRedisInstance != job.params.ClusterMeta.ClusterType {
		// 3. 检查 proxy 可登陆 & proxy 状态一致
		job.runtime.Logger.Info("precheck for all proxies; domain:%s, proxies:%+v",
			job.params.ClusterMeta.ImmuteDomain, job.params.ClusterMeta.ProxyStatusSet)
		if err := job.precheckForProxy(); err != nil {
			return err
		}
		job.runtime.Logger.Info("precheck for all proxies succ !")
	}
	// 4. 检查redis 可登陆
	job.runtime.Logger.Info("precheck for [switchlink storages sync] storages:%+v", job.params.SwitchRelation)
	if err := job.precheckStorageLogin(); err != nil {
		return err
	}
	job.runtime.Logger.Info("precheck for [switchlink storages sync] login succ !")

	// 5. 检查同步状态 [跳过NewMaster已经是Master角色的实例检查]
	job.runtime.Logger.Info("precheck for [switchlink storages sync] status .")
	if err := job.precheckStorageSync(); err != nil {
		return err
	}
	return nil
}

// 获取集群当前运行状态的 Master 列表
func (job *RedisSwitchPreCheck) GetClusterRuntimeMasters() (map[string]string, error) {
	runtimeMasters := map[string]string{}
	if len(job.params.SwitchRelation) < 1 {
		return runtimeMasters, fmt.Errorf("where is switch todo ??:%s", job.params.ClusterMeta.ImmuteDomain)
	}
	oneSwitch := job.params.SwitchRelation[0]
	addr := fmt.Sprintf("%s:%d", oneSwitch.MasterInfo.IP, oneSwitch.MasterInfo.Port)

	// Twemproxy架构
	if consts.IsTwemproxyClusterType(job.params.ClusterMeta.ClusterType) {
		if len(job.params.ClusterMeta.ProxyStatusSet) < 1 {
			return runtimeMasters, fmt.Errorf("where is proxies ??:%s", job.params.ClusterMeta.ImmuteDomain)
		}
		// 只取一个就行， 默认所有的proxy的后端都是一致的，看个大概而已
		for oneNutracker, status := range job.params.ClusterMeta.ProxyStatusSet {
			if status != "running" {
				continue
			}
			pinfo := strings.Split(oneNutracker, ":")
			port, _ := strconv.Atoi(pinfo[1])
			return util.GetTwemproxyBackends(pinfo[0], port)
		}
		// Predixy StandaloneServerPool 架构 (Tendisplus 主从版)
	} else if job.params.ClusterMeta.ClusterType == consts.TendisTypePredixyTendisplusInstance {
		if len(job.params.ClusterMeta.ProxyStatusSet) < 1 {
			return runtimeMasters, fmt.Errorf("where is proxies ??:%s", job.params.ClusterMeta.ImmuteDomain)
		}
		var lastErr error
		foundRunning := false
		for proxy, status := range job.params.ClusterMeta.ProxyStatusSet {
			if status != "running" {
				continue
			}
			foundRunning = true
			ip, port, parseErr := parseProxyHostPort(proxy)
			if parseErr != nil {
				lastErr = parseErr
				continue
			}
			servers, err := myredis.GetPredixyInfoServersDecoded(ip, port, job.params.ClusterMeta.ProxyPassword)
			if err != nil {
				lastErr = fmt.Errorf("get predixy %s info servers failed:%+v", proxy, err)
				continue
			}
			for _, svr := range servers {
				if svr == nil || svr.Server == "" || svr.CurrentIsFail == 1 {
					continue
				}
				slots := svr.Slots
				if slots == "" {
					slots = "standalone"
				}
				runtimeMasters[svr.Server] = slots
			}
			return runtimeMasters, nil
		}
		if !foundRunning {
			return runtimeMasters, fmt.Errorf("no running predixy proxy found for %s", job.params.ClusterMeta.ImmuteDomain)
		}
		return runtimeMasters, lastErr
		// gossip cluster模式
	} else if consts.IsPredixyClusterType(job.params.ClusterMeta.ClusterType) {
		rconn, err := myredis.NewRedisClientWithRetry(addr,
			job.params.ClusterMeta.StoragePassword, 0, job.params.ClusterMeta.ClusterType, time.Second*10)
		if err != nil {
			return runtimeMasters, fmt.Errorf("conn redis failed:%s;%+v", job.params.ClusterMeta.ImmuteDomain, err)
		}
		defer rconn.Close()
		if nodes, err := rconn.GetClusterNodes(); err != nil {
			return runtimeMasters, fmt.Errorf("get cluster nodes failed:%s;%+v", job.params.ClusterMeta.ImmuteDomain, err)
		} else {
			for _, node := range nodes {
				if node.Role == "master" && node.SlotSrcStr != "" { //需要是Master，并且承担Slot的节点
					runtimeMasters[node.Addr] = node.SlotSrcStr
				}
			}
		}
		// 单实例主从模式
	} else if job.params.ClusterMeta.ClusterType == consts.TendisTypeRedisInstance {
		runtimeMasters[addr] = "single-instance"
		// 不知道撒情况
	} else {
		return runtimeMasters, fmt.Errorf("unKnown clusterType:%s", job.params.ClusterMeta.ClusterType)
	}
	return runtimeMasters, nil
}

func (job *RedisSwitchPreCheck) precheckForProxy() error {
	if consts.IsTwemproxyClusterType(job.params.ClusterMeta.ClusterType) {
		// 3.1 检查 proxy 可登陆
		if err := job.precheckProxyLogin(); err != nil {
			job.runtime.Logger.Error("some [proxy login] failed :%+v", err)
			return err
		}
		job.runtime.Logger.Info("all [proxy login] succ !")

		// 3.2 检查proxy 状态一致
		if err := job.checkProxyConsistency(); err != nil {
			if job.HasLastSwitched {
				job.runtime.Logger.Warn("had proxy not consistent; but retry switch !:+%v", err)
				return nil
			}
			return err
		}
	} else if job.params.ClusterMeta.ClusterType == consts.TendisTypePredixyTendisplusInstance {
		if strings.TrimSpace(job.params.ClusterMeta.ProxyAdminPassword) == "" {
			return fmt.Errorf("proxy_admin_pass is empty for cluster %s(%s)",
				job.params.ClusterMeta.ImmuteDomain, job.params.ClusterMeta.ClusterType)
		}
		if len(job.params.ClusterMeta.ProxyStatusSet) < 1 {
			return fmt.Errorf("where is proxies ??:%s", job.params.ClusterMeta.ImmuteDomain)
		}
		// 3.1 检查全部 running predixy 的数据密码与管理密码均可登录
		if err := job.precheckPredixyProxyLogin(); err != nil {
			job.runtime.Logger.Error("some [predixy login] failed :%+v", err)
			return err
		}
		job.runtime.Logger.Info("all [predixy login] succ !")

		// 3.2 检查全部 running predixy 后端路由摘要一致
		if err := job.checkPredixyProxyConsistency(); err != nil {
			if job.HasLastSwitched {
				job.runtime.Logger.Warn("had predixy not consistent; but retry switch !:%+v", err)
				return nil
			}
			return err
		}
	} else {
		job.runtime.Logger.Warn("[%s] proxy check skiped !", job.params.ClusterMeta.ClusterType)
	}
	return nil
}

func parseProxyHostPort(proxy string) (string, int, error) {
	host, portStr, err := net.SplitHostPort(strings.TrimSpace(proxy))
	if err != nil {
		return "", 0, fmt.Errorf("invalid proxy addr %s: %+v", proxy, err)
	}
	port, err := strconv.Atoi(portStr)
	if err != nil {
		return "", 0, fmt.Errorf("invalid proxy port in %s: %+v", proxy, err)
	}
	return host, port, nil
}

func (job *RedisSwitchPreCheck) precheckPredixyProxyLogin() error {
	wg := &sync.WaitGroup{}
	errCh := make(chan error, len(job.params.ClusterMeta.ProxyStatusSet)*2)
	for proxy, status := range job.params.ClusterMeta.ProxyStatusSet {
		wg.Add(1)
		go func(proxy, status string) {
			defer wg.Done()
			if err := job.precheckLoginNoRetry(proxy, job.params.ClusterMeta.ProxyPassword); err != nil {
				if status == "running" {
					errCh <- fmt.Errorf("predixy data login failed addr:%s(%s),err:%+v", proxy, status, err)
				} else {
					job.runtime.Logger.Warn("non-running predixy data login failed addr:%s(%s),err:%+v", proxy, status, err)
				}
			}
			if err := job.precheckLoginNoRetry(proxy, job.params.ClusterMeta.ProxyAdminPassword); err != nil {
				if status == "running" {
					errCh <- fmt.Errorf("predixy admin login failed addr:%s(%s),err:%+v", proxy, status, err)
				} else {
					job.runtime.Logger.Warn("non-running predixy admin login failed addr:%s(%s),err:%+v", proxy, status, err)
				}
			}
		}(proxy, status)
	}
	wg.Wait()
	close(errCh)

	var lastErr error
	for err := range errCh {
		job.runtime.Logger.Error("precheck for [predixy login] got err :%+v", err)
		lastErr = err
	}
	return lastErr
}

func (job *RedisSwitchPreCheck) precheckLoginNoRetry(addr, pass string) error {
	rconn, err := myredis.NewRedisClient(addr, pass, 0, consts.TendisTypeRedisInstance, 10*time.Second)
	if err != nil {
		return fmt.Errorf("conn redis %s failed:%+v", addr, err)
	}
	defer rconn.Close()

	if _, err := rconn.DoCommand([]string{"PING"}, 0); err != nil {
		return fmt.Errorf("do cmd PING failed %s:%+v", addr, err)
	}
	return nil
}

func (job *RedisSwitchPreCheck) checkPredixyProxyConsistency() error {
	type predixyDigestRes struct {
		addr   string
		status string
		md5    string
		err    error
	}
	wg := &sync.WaitGroup{}
	resCh := make(chan predixyDigestRes, len(job.params.ClusterMeta.ProxyStatusSet))
	for proxy, status := range job.params.ClusterMeta.ProxyStatusSet {
		wg.Add(1)
		go func(proxy, status string) {
			defer wg.Done()
			ip, port, err := parseProxyHostPort(proxy)
			if err != nil {
				resCh <- predixyDigestRes{addr: proxy, status: status, err: err}
				return
			}
			servers, err := myredis.GetPredixyInfoServersDecoded(ip, port, job.params.ClusterMeta.ProxyPassword)
			if err != nil {
				resCh <- predixyDigestRes{addr: proxy, status: status, err: err}
				return
			}
			resCh <- predixyDigestRes{
				addr:   proxy,
				status: status,
				md5:    myredis.PredixyServersMD5(servers),
			}
		}(proxy, status)
	}
	wg.Wait()
	close(resCh)

	proxyRunningMd5s, proxyOtherMd5s := map[string][]string{}, map[string][]string{}
	for res := range resCh {
		if res.err != nil {
			if res.status == "running" {
				return fmt.Errorf("predixy(%s) get info servers failed:%+v", res.addr, res.err)
			}
			job.runtime.Logger.Warn("non-running predixy(%s:%s) get info servers failed:%+v",
				res.addr, res.status, res.err)
			continue
		}
		if res.status == "running" {
			proxyRunningMd5s[res.md5] = append(proxyRunningMd5s[res.md5], res.addr)
		} else {
			proxyOtherMd5s[res.md5] = append(proxyOtherMd5s[res.md5], res.addr)
		}
	}
	if len(proxyRunningMd5s) == 0 {
		return fmt.Errorf("no running predixy proxy found for %s", job.params.ClusterMeta.ImmuteDomain)
	}
	if len(proxyRunningMd5s) != 1 {
		return fmt.Errorf("err multi [predixy(running) backends md5] got [%+v]", proxyRunningMd5s)
	}
	if len(proxyOtherMd5s) > 0 {
		var runningMD5 string
		for k := range proxyRunningMd5s {
			runningMD5 = k
		}
		for k, addrs := range proxyOtherMd5s {
			if k != runningMD5 {
				job.runtime.Logger.Warn("non-running predixy backends md5 %s(%+v) differs from running %s",
					k, addrs, runningMD5)
			}
		}
	}
	job.runtime.Logger.Info("all [predixy backends md5] consistency [%+v]", proxyRunningMd5s)
	return nil
}

func (job *RedisSwitchPreCheck) checkProxyConsistency() error {
	wg := &sync.WaitGroup{}
	md5Ch := make(chan string, len(job.params.ClusterMeta.ProxyStatusSet))

	for proxy, status := range job.params.ClusterMeta.ProxyStatusSet {
		wg.Add(1)
		go func(proxy, status string, wg *sync.WaitGroup, md5Ch chan string) {
			defer wg.Done()
			pmd5, _ := util.GetTwemProxyBackendsMd5Sum(proxy, status)
			md5Ch <- pmd5
		}(proxy, status, wg, md5Ch)
	}
	wg.Wait()
	close(md5Ch)

	proxyRunningMd5s, proxyOtherMd5s := map[string][]string{}, map[string][]string{}
	for pmd5 := range md5Ch {
		rsts := strings.Split(pmd5, "||")
		addr, status, md5x := rsts[0], rsts[1], rsts[2]
		if status == "running" {
			if _, ok := proxyRunningMd5s[md5x]; !ok {
				proxyRunningMd5s[md5x] = []string{}
			}
			proxyRunningMd5s[md5x] = append(proxyRunningMd5s[md5x], addr)
		} else {
			if _, ok := proxyOtherMd5s[md5x]; !ok {
				proxyOtherMd5s[md5x] = []string{}
			}
			proxyOtherMd5s[md5x] = append(proxyOtherMd5s[md5x], addr)
		}
	}
	if len(proxyRunningMd5s) != 1 {
		return fmt.Errorf("err mutil [proxy(running) backends md5(‼️后端不一致啦😭😭😭)] got [%+v]", proxyRunningMd5s)
	}
	// 看看 非Running状态的proxy 得状态情况
	if len(proxyOtherMd5s) > 0 {
		keys := make([]string, 0, len(proxyOtherMd5s))
		for k := range proxyOtherMd5s {
			keys = append(keys, k)
		}
		keys2 := make([]string, 0, len(proxyRunningMd5s))
		for k := range proxyRunningMd5s {
			keys2 = append(keys2, k)
		}
		if keys[0] != keys2[0] {
			job.runtime.Logger.Warn("err mutil [proxy(!running) backends md5(有好几种状态哇？)] got [%+v]", keys)
			job.runtime.Logger.Warn("err mutil [proxy(!running) backends md5(‼️后端不一致啦😢😓😳)] got [%+v]", proxyOtherMd5s)
		}
	}
	job.runtime.Logger.Info("all [proxy backends md5] consistency [%+v]", proxyRunningMd5s)
	return nil
}

// precheckStorageSync 检查节点间同步状态
func (job *RedisSwitchPreCheck) precheckStorageSync() error {
	wg := &sync.WaitGroup{}
	job.errChan = make(chan error, len(job.params.SwitchRelation)*3)

	for _, storagePair := range job.params.SwitchRelation {
		wg.Add(1)
		go func(storagePair InstanceSwitchParam, wg *sync.WaitGroup) {
			defer wg.Done()
			// oldMasterAddr := fmt.Sprintf("%s:%d", storagePair.MasterInfo.IP, storagePair.MasterInfo.Port)
			newMasterAddr := fmt.Sprintf("%s:%d", storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port)
			newMasterConn, err := myredis.NewRedisClientWithRetry(newMasterAddr,
				job.params.ClusterMeta.StoragePassword, 0, job.params.ClusterMeta.ClusterType, time.Second*10)
			if err != nil {
				job.errChan <- fmt.Errorf("[%s]new master node, err:%+v", newMasterAddr, err)
				return
			}
			defer newMasterConn.Close()

			replic, err := newMasterConn.Info("replication")
			if err != nil {
				job.errChan <- fmt.Errorf("[%s]new master node,with info,err:%+v", newMasterAddr, err)
				return
			}
			job.runtime.Logger.Info("[%s]new master node replication info :%+v", newMasterAddr, replic)

			// 如果有slave 已经是master了/ 或是是同步异常，或许是被DBHA切过了的情况
			if replic["role"] == "master" && !job.params.SyncCondition.IsCheckSync {
				job.runtime.Logger.Warn("[%s]is aleardy master, skip check syncStatus. maybe switched before.", newMasterAddr)
				return
			}

			if _, ok := replic["slave0"]; !ok {
				job.runtime.Logger.Warn("[%s]new master node got no slave connected or replication , please note.", newMasterAddr)
			}

			if replic["role"] != "slave" || replic["master_link_status"] != "up" {
				job.runtime.Logger.Error("[%s]new master node role is %s(SLAVE), master_link_status is %s(UP)",
					newMasterAddr, replic["role"], replic["master_link_status"])
				job.errChan <- fmt.Errorf("[%s]new master node, bad role or link status", newMasterAddr)
			}
			// TendisPlus 的 master_link_status 仅在 REPL_ERR 时变 down, 全量同步或个别 store 尚未 online 时
			// 依然是 up; 且 db1 心跳 key 只落在单个 RocksDB store 上, 必须同时校验全量同步状态和全部 store online.
			if consts.IsTendisplusInstanceDbType(job.params.ClusterMeta.ClusterType) {
				expectMaster := ""
				if replic["master_host"] != "" && replic["master_port"] != "" {
					expectMaster = net.JoinHostPort(replic["master_host"], replic["master_port"])
				}
				expectedStores := queryTendisplusStoreCount(newMasterConn, job.params.ClusterMeta.ClusterType, job.runtime.Logger)
				if ok, reason := checkTendisplusStoresOnline(replic, expectMaster, expectedStores); !ok {
					job.runtime.Logger.Error("[%s]new master tendisplus stores not online: %s", newMasterAddr, reason)
					job.errChan <- fmt.Errorf("[%s]new master tendisplus sync not ready: %s", newMasterAddr, reason)
				}
			}

			if consts.IsTwemproxyClusterType(job.params.ClusterMeta.ClusterType) ||
				consts.TendisTypeRedisInstance == job.params.ClusterMeta.ClusterType ||
				consts.TendisTypePredixyTendisplusInstance == job.params.ClusterMeta.ClusterType {
				// 3. 检查监控写入心跳 master:PORT:time 时间差。 Twemproxy / 单实例 / PredixyTendisplusInstance 架构
				if err := job.checkReplicationSync(newMasterConn, storagePair, replic); err != nil {
					job.errChan <- err
				}
			}

			// 4. 检查信息对等 ，slave 的master 是真实的master
			realMasterIP := replic["master_host"]
			realMasterPort := replic["master_port"]
			if err := job.checkReplicationDetail(storagePair, realMasterIP, realMasterPort); err != nil {
				job.errChan <- err
			}
		}(storagePair, wg)
	}
	wg.Wait()
	close(job.errChan)

	var err error
	for err = range job.errChan {
		job.runtime.Logger.Error("got err :%+v", err)
	}
	return err
}

// checkReplicationDetail 检查redis运行状态上真实的主从关系
func (job *RedisSwitchPreCheck) checkReplicationDetail(
	storagePair InstanceSwitchParam, realIP, realPort string) error {

	if job.params.SyncCondition.InstanceSyncType == "mms" ||
		job.params.SyncCondition.InstanceSyncType == "ms" {
		// check slave's master
		if storagePair.MasterInfo.IP != realIP && strconv.Itoa(storagePair.MasterInfo.Port) != realPort {
			return fmt.Errorf("err switch type [%s] new master's [%s:%d] real master [%s:%s] not eq inputed [%s:%d]",
				job.params.SyncCondition.InstanceSyncType, storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port,
				realIP, realPort, storagePair.MasterInfo.IP, storagePair.MasterInfo.Port)
		}
		// check master && slave version compactiable.
		job.runtime.Logger.Info("[%s:%d] storage really had running confied master %s:%s in [ms] mode ! ok~",
			storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port, realIP, realPort)
	} else if job.params.SyncCondition.InstanceSyncType == "msms" {
		oldSlaveConn, err := myredis.NewRedisClientWithRetry(fmt.Sprintf("%s:%s", realIP, realPort),
			job.params.ClusterMeta.StoragePassword, 1, job.params.ClusterMeta.ClusterType, time.Second*10)
		if err != nil {
			return fmt.Errorf("[%s:%d] conn addr:%s:%s,err:%+v",
				storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port, realIP, realPort, err)
		}
		defer oldSlaveConn.Close()
		slaveReplic, err := oldSlaveConn.Info("replication")
		if err != nil {
			return fmt.Errorf("[%s:%d] conn new master's master failed %s:%s,err:%+v",
				storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port, realIP, realPort, err)
		}
		job.runtime.Logger.Info("[%s:%d] cluster old slave: %s:%s replication info msms:%+v",
			storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port, realIP, realPort, slaveReplic)

		masterMasterHost := slaveReplic["master_host"]
		masterMasterPort := slaveReplic["master_port"]
		masterLastIOSeconds, _ := strconv.Atoi(slaveReplic["master_last_io_seconds_ago"])

		if slaveReplic["role"] != "slave" || slaveReplic["master_link_status"] != "up" {
			job.runtime.Logger.Error("[%s:%d] cluster old slave: %s:%s role:%s(SLAVE), master_link_status:%s(UP)",
				storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port,
				realIP, realPort, slaveReplic["role"], slaveReplic["master_link_status"])
			return fmt.Errorf("addr:%s:%s,new master bad role or link status", realIP, realPort)
		}
		job.runtime.Logger.Info("[%s:%d] cluster old slave: %s:%s role:%s, master_link_status:%s succ !",
			storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port,
			realIP, realPort, slaveReplic["role"], slaveReplic["master_link_status"])

		if masterMasterHost != storagePair.MasterInfo.IP || strconv.Itoa(storagePair.MasterInfo.Port) != masterMasterPort {
			return fmt.Errorf("addr:%s:%s,master bad run time with inputed old master :%s:%d",
				realIP, realPort, storagePair.MasterInfo.IP, storagePair.MasterInfo.Port)
		}
		job.runtime.Logger.Info("[%s:%d] cluster old slave: %s:%s really had confied master %s:%s succ !",
			storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port, realIP, realPort, masterMasterHost, masterMasterPort)

		if masterLastIOSeconds > job.params.SyncCondition.MaxSlaveLastIOSecondsAgo {
			return fmt.Errorf("err old slave's (%s:%s)[%s:%d] master_last_io_seconds_ago %d > %d ",
				realIP, realPort, storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port,
				masterLastIOSeconds, job.params.SyncCondition.MaxSlaveLastIOSecondsAgo)
		}
		job.runtime.Logger.Info("[%s:%d] cluster old slave: %s:%s master_last_io_seconds_ago:%d<(%d) succ !",
			storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port, realIP, realPort,
			masterLastIOSeconds, job.params.SyncCondition.MaxSlaveLastIOSecondsAgo)
	} else {
		return fmt.Errorf("[%s:%d] err unkown switch type : %s",
			storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port, job.params.SyncCondition.InstanceSyncType)
	}
	return nil
}

// checkReplicationSync # here we just check the master heartbeat:
func (job *RedisSwitchPreCheck) checkReplicationSync(newMasterConn *myredis.RedisClient,
	storagePair InstanceSwitchParam, replic map[string]string) error {
	var err error
	var masterTime, masterDbsize, slaveTime int64
	oldMasterAddr := fmt.Sprintf("%s:%d", storagePair.MasterInfo.IP, storagePair.MasterInfo.Port)
	newMasterAddr := fmt.Sprintf("%s:%d", storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port)
	if err := job.trySetHeartBeatWhenDbmonStoped(storagePair); err != nil {
		time.Sleep(time.Second * 2)
		job.trySetHeartBeatWhenDbmonStoped(storagePair)
	}
	if err := newMasterConn.SelectDB(1); err != nil {
		return fmt.Errorf("[%s] select db 1, exec cmd err:%+v", newMasterAddr, err)
	}
	rst := newMasterConn.InstanceClient.Get(context.TODO(), fmt.Sprintf("%s:time", oldMasterAddr))
	if rst.Err() != nil {
		return fmt.Errorf("[%s]new master node, get old master time :%+v", newMasterAddr, rst)
	}
	if masterTime, err = rst.Int64(); err != nil {
		return fmt.Errorf("[%s]new master node, time2Int64 err:%+v", newMasterAddr, err)
	}

	if !consts.IsTendisplusInstanceDbType(job.params.ClusterMeta.ClusterType) {
		if rst = newMasterConn.InstanceClient.Get(context.TODO(),
			fmt.Sprintf("%s:0:dbsize", oldMasterAddr)); rst.Err() != nil {
			return fmt.Errorf("[%s]new master node, get old master dbsize :%+v", newMasterAddr, rst)
		}
		if masterDbsize, err = rst.Int64(); err != nil {
			job.runtime.Logger.Warn("[%s]new master node, get db0,dbsize2Int64 err:%+v", newMasterAddr, err)
		}
	}

	slaveTime = time.Now().Unix() // here gcs.perl use redis-cli time
	lastIOseconds, _ := strconv.Atoi(replic["master_last_io_seconds_ago"])

	slaveMasterDiffTime := math.Abs(float64(slaveTime) - float64(masterTime))
	if slaveMasterDiffTime > float64(job.params.SyncCondition.MaxSlaveMasterDiffTime) {
		if job.params.SyncCondition.IsCheckSync {
			return fmt.Errorf("err master slave sync too long %s => %s diff: %.0f(%d)",
				oldMasterAddr, newMasterAddr, slaveMasterDiffTime, job.params.SyncCondition.MaxSlaveMasterDiffTime)
		}
		job.runtime.Logger.Warn("master slave sync too long %s => %s diff: %.0f(%d)",
			oldMasterAddr, newMasterAddr, slaveMasterDiffTime, job.params.SyncCondition.MaxSlaveMasterDiffTime)
	}
	if lastIOseconds > job.params.SyncCondition.MaxSlaveLastIOSecondsAgo {
		if job.params.SyncCondition.IsCheckSync {
			return fmt.Errorf("err slave's (%s) master_last_io_seconds_ago %d > %d ",
				newMasterAddr, lastIOseconds, job.params.SyncCondition.MaxSlaveLastIOSecondsAgo)
		}
		job.runtime.Logger.Warn("slave's (%s) master_last_io_seconds_ago %d > %d ",
			newMasterAddr, lastIOseconds, job.params.SyncCondition.MaxSlaveLastIOSecondsAgo)
	}
	if consts.IsTendisplusInstanceDbType(job.params.ClusterMeta.ClusterType) {
		if ok, reason := checkTendisplusStoresLag(replic, job.params.SyncCondition.MaxSlaveMasterDiffTime); !ok {
			if job.params.SyncCondition.IsCheckSync {
				return fmt.Errorf("err slave's (%s) tendisplus binlog lag check failed: %s", newMasterAddr, reason)
			}
			job.runtime.Logger.Warn("slave's (%s) tendisplus binlog lag check failed: %s", newMasterAddr, reason)
		}
	}

	job.runtime.Logger.Info(
		"[%s]new master node, master on slave time:%d, diff:%.0f dbsize:%d; slave time:%d, master_last_io_seconds_ago:%d",
		newMasterAddr, masterTime, slaveMasterDiffTime, masterDbsize, slaveTime, lastIOseconds)
	return nil
}

// setHeartBeatWhenDbmonStoped # here we just set on the master heartbeat:
func (job *RedisSwitchPreCheck) trySetHeartBeatWhenDbmonStoped(storagePair InstanceSwitchParam) error {
	oldMasterAddr := fmt.Sprintf("%s:%d", storagePair.MasterInfo.IP, storagePair.MasterInfo.Port)
	oldMasterConn, err := myredis.NewRedisClientWithRetry(oldMasterAddr,
		job.params.ClusterMeta.StoragePassword, 0, job.params.ClusterMeta.ClusterType, time.Second*10)
	if err != nil {
		job.runtime.Logger.Warn("[%s] conntect 2 old master failed :%+v", oldMasterAddr, err)
		return err
	}
	defer oldMasterConn.Close()

	if err := oldMasterConn.SelectDB(1); err != nil {
		job.runtime.Logger.Warn("[%s] select db 1 on  master failed :%+v", oldMasterAddr, err)
		return err
	}
	job.runtime.Logger.Info("[%s] try reset dbmon heartbeat key [%s] value 2 current", oldMasterAddr, fmt.Sprintf("%s:time", oldMasterAddr))
	rst := oldMasterConn.InstanceClient.Set(context.TODO(), fmt.Sprintf("%s:time", oldMasterAddr), time.Now().Unix(), 0)
	if rst.Err() != nil {
		job.runtime.Logger.Warn("[%s] set on old master failed :%+v", oldMasterAddr, err)
		return err
	}
	return nil
}

// precheckStorageLogin make sure all todo switch redis can login
func (job *RedisSwitchPreCheck) precheckStorageLogin() error {
	wg := &sync.WaitGroup{}
	job.errChan = make(chan error, len(job.params.SwitchRelation))
	for _, storagePair := range job.params.SwitchRelation {
		wg.Add(1)
		go func(storagePair InstanceSwitchParam, clusterType string, wg *sync.WaitGroup) {
			defer wg.Done()
			addr := fmt.Sprintf("%s:%d", storagePair.MasterInfo.IP, storagePair.MasterInfo.Port)
			if err := job.precheckLogin(addr, job.params.ClusterMeta.StoragePassword, clusterType); err != nil {
				// job.errChan <- fmt.Errorf("addr:%s,err:%+v", addr, err)
				job.runtime.Logger.Warn("old master login failed :%s:%+v", addr, err)
			}
			if err := job.precheckLogin(fmt.Sprintf("%s:%d", storagePair.SlaveInfo.IP, storagePair.SlaveInfo.Port),
				job.params.ClusterMeta.StoragePassword, clusterType); err != nil {
				job.errChan <- fmt.Errorf("addr:%s,err:%+v", addr, err)
			}
		}(storagePair, job.params.ClusterMeta.ClusterType, wg)
	}
	wg.Wait()
	close(job.errChan)

	var err error
	for err = range job.errChan {
		job.runtime.Logger.Error("got err :%+v", err)
	}
	return err
}

// precheckProxyLogin proxy 链接性检查
func (job *RedisSwitchPreCheck) precheckProxyLogin() error {
	wg := &sync.WaitGroup{}
	job.errChan = make(chan error, len(job.params.ClusterMeta.ProxyStatusSet))
	for proxy, status := range job.params.ClusterMeta.ProxyStatusSet {
		wg.Add(1)
		go func(proxy, status string, clusterType string, wg *sync.WaitGroup) {
			defer wg.Done()
			if err := job.precheckLogin(proxy, job.params.ClusterMeta.ProxyPassword, clusterType); err != nil {
				job.errChan <- fmt.Errorf("addr:%s:%s,err:%+v", proxy, status, err)
			}
		}(proxy, status, job.params.ClusterMeta.ClusterType, wg)
	}
	wg.Wait()
	close(job.errChan)

	var err error
	for err = range job.errChan {
		job.runtime.Logger.Error("precheck for [proxy login] got err :%+v", err)
	}
	return err
}

// precheckLogin 检查 proxy/redis 可以登录
func (job *RedisSwitchPreCheck) precheckLogin(addr, pass, clusterType string) error {
	rconn, err := myredis.NewRedisClientWithRetry(addr, pass, 0, clusterType, time.Second*10)
	if err != nil {
		return fmt.Errorf("conn redis %s failed:%+v", addr, err)
	}
	defer rconn.Close()

	if _, err := rconn.DoCommand([]string{"PING"}, 0); err != nil {
		if strings.Contains(fmt.Sprintf("%s", err), "MOVED") {
			job.runtime.Logger.Warn("precheck for [redis login] got moved :%+v", err)
			return nil
		}
		return fmt.Errorf("do cmd failed %s:%+v", addr, err)
	}
	return nil
}

// Name 原子任务名 ; 把precheck 独立出来.
func (job *RedisSwitchPreCheck) Name() string {
	return "redis_switch_precheck"
}

// Retry times
func (job *RedisSwitchPreCheck) Retry() uint {
	return 2
}

// Rollback rollback
func (job *RedisSwitchPreCheck) Rollback() error {
	return nil
}
