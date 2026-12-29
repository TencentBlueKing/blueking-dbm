/*
 * @Description:
 	建立主从关系,并不实际操作建立主从关系之前的操作比如数据同步
	并判断主从关系是否正常

	预检查
	1 master: 端口连通性
	2 master: repl 账户权限
	3 当前实例: 是否已经存在主从关系
		3.1 存在主从关系,但是主从关系错误 reset slave后继续执行
		3.2 存在主从关系,但是主从关系ok  直接抛错
		3.3 增加 force 参数，reset slave 继续执行
	4 当前实例: 端口连通性`
*/

package mysql

import (
	"fmt"
	"strings"
	"time"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/common/go-pubpkg/mysqlcomm"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql/common"
	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/mysqlutil"
)

// BuildMSRelationComp 构建主从关系组件
type BuildMSRelationComp struct {
	// 本地使用 ADMIN, change master 使用 repl
	GeneralParam *components.GeneralParam `json:"general"`
	Params       *BuildMSRelationParam    `json:"extend"`
	db           *native.DbWorker         // 本地db链接
	mdb          *native.DbWorker         // 使用repl账户去连接master db
	checkVars    []string                 // 同步前需要检查的参数
}

// BuildMSRelationParam 构建主从关系参数
type BuildMSRelationParam struct {
	// 具体操作内容需要操作的参数
	Host        string `json:"host"  validate:"required,ip"`                        // 当前实例的主机地址
	Port        int    `json:"port"  validate:"required,lte=65535,gte=3306"`        // 当前实例的端口
	MasterHost  string `json:"master_host"  validate:"required,ip" `                // change master to 主库ip
	MasterPort  int    `json:"master_port"  validate:"required,lte=65535,gte=3306"` // change master to 主库端口
	IsGtid      bool   `json:"is_gtid"`                                             // 是否启动GID方式进行建立主从
	BinFile     string `json:"bin_file"`                                            // binlog 文件名称
	BinPosition int64  `json:"bin_position" validate:"gte=0"`                       // binlog 位点信息
	// ExecutedGtidSet 备份恢复后建立复制时传入备份一致性位点的 gtid set。
	// 不为空且主从都开启 gtid 时，优先使用 SET GLOBAL gtid_purged + MASTER_AUTO_POSITION=1，忽略 is_gtid、bin_file、bin_position；
	// 主从有一个未开启 gtid 时，回退到 bin_file + bin_position
	ExecutedGtidSet string `json:"executed_gtid_set"`
	// 最大容忍延迟, 当 主从延迟 小于 该值, 认为建立主从关系成功. 不传或者为 0 时，表示不检查
	MaxTolerateDelay int `json:"max_tolerate_delay"`
	// 如果当前实例存在主从关系是否直接reset slave后,强制change master
	Force bool `json:"force" example:"false"`
	// 不启动 io_thread。默认false 表示启动 io_thread
	NotStartIOThread bool `json:"not_start_io_thread" example:"false"`
	// 不启动 sql_thread。默认false 表示启动 sql_thread
	NotStartSQLThread bool `json:"not_start_sql_thread" example:"false"`
	// 只change master,不检查主从状态
	NotCheckReplStatus bool `json:"not_check_repl_status" example:"false"`
}

// Example 示例
func (b *BuildMSRelationComp) Example() interface{} {
	comp := BuildMSRelationComp{
		GeneralParam: &components.GeneralParam{
			RuntimeAccountParam: components.RuntimeAccountParam{
				MySQLAccountParam: common.MySQLAdminReplExample,
			},
		},
		Params: &BuildMSRelationParam{
			Host:              "1.1.1.1",
			Port:              3306,
			MasterHost:        "1.1.1.2",
			MasterPort:        3306,
			BinFile:           "binlog20000.001234",
			BinPosition:       4,
			NotStartIOThread:  false,
			NotStartSQLThread: false,
			Force:             false,
		},
	}
	return comp
}

// Init 初始化数据库连接
func (b *BuildMSRelationComp) Init() (err error) {
	b.db, err = native.InsObject{
		Host: b.Params.Host,
		Port: b.Params.Port,
		User: b.GeneralParam.RuntimeAccountParam.AdminUser,
		Pwd:  b.GeneralParam.RuntimeAccountParam.AdminPwd,
	}.Conn()
	if err != nil {
		logger.Error("connect %s:%d failed,err:%s", b.Params.Host, b.Params.Port, err.Error())
		return err
	}
	b.mdb, err = native.InsObject{
		Host: b.Params.MasterHost,
		Port: b.Params.MasterPort,
		User: b.GeneralParam.RuntimeAccountParam.ReplUser,
		Pwd:  b.GeneralParam.RuntimeAccountParam.ReplPwd,
	}.Conn()
	if err != nil {
		logger.Error("connect master %s:%d failed,err:%s", b.Params.MasterHost, b.Params.MasterPort, err.Error())
		return err
	}
	b.checkVars = []string{"character_set_server", "collation_server", "character_set_client"}
	return nil
}

// CheckMSVersion 检查主从的版本
//
//	@receiver b
//	@return err
func (b *BuildMSRelationComp) CheckMSVersion() (err error) {
	slaveVersion, err := b.db.SelectVersion()
	if err != nil {
		return fmt.Errorf("get slave version failed:%w", err)
	}
	masterVersion, err := b.mdb.SelectVersion()
	if err != nil {
		return fmt.Errorf("get master version failed:%w", err)
	}
	return mysqlutil.VersionCompare(masterVersion, slaveVersion)
}

// CheckCharSet 检查主从的字符集是否一致
//
//	@receiver b
//	@return err
func (b *BuildMSRelationComp) CheckCharSet() (err error) {
	return b.db.MySQLVarsCompare(b.mdb, b.checkVars)
}

// CheckCurrentSlaveStatus 检查当前实例是否存在复制关系 如果force= false,会退出
//
//	@receiver b
//	@return err
func (b *BuildMSRelationComp) CheckCurrentSlaveStatus() (err error) {
	// 检查当前实例是否已经存在进程
	slaveStatus, err := b.db.ShowSlaveStatus()
	if err != nil {
		logger.Error("show slave status failed,err:%s", err.Error())
		return err
	}
	var emptySlaveStatus native.ShowSlaveStatusResp
	// 当前实例无同步信息
	if slaveStatus == emptySlaveStatus {
		return nil
	}
	//  如果没有加强制参数，只要存在关系，就抛出错误
	if !b.Params.Force {
		return fmt.Errorf("当前实例实际存在主从关系, master_host=%s, master_port=%d",
			slaveStatus.MasterHost, slaveStatus.MasterPort)
	}
	logger.Info("show slave status Info is %v", slaveStatus)
	// 强制参数force=true，直接执行stop slave && reset slave
	// Stop Slave
	if err = b.db.StopSlave(); err != nil {
		logger.Error("Force Change Master,Stop Slave Failed %s", err.Error())
		return
	}
	// Reset Slave All
	if err = b.db.ResetSlave(true); err != nil {
		logger.Error("Force Change Master,Reset Slave All Failed %s", err.Error())
		return
	}
	return
}

/**
 * @description: 执行change master,建立主从关系
 * @return {*}
 */
func (b *BuildMSRelationComp) BuildMSRelation() (err error) {
	logger.Info("begin change Master to %s:%d", b.Params.MasterHost, b.Params.Port)
	if err = b.chooseGtidOrPosition(); err != nil {
		return err
	}
	changeMasterSql := b.getChangeMasterSql()
	logger.Info("change master sql: %s", mysqlcomm.ClearMasterPasswordInSQL(changeMasterSql))
	if _, err = b.db.Exec(changeMasterSql); err != nil {
		logger.Error("change master to %s:%d failed,err:%s", b.Params.MasterHost, b.Params.MasterPort, err.Error())
		return err
	}
	if err = b.db.StartSlaveWithThread(!b.Params.NotStartIOThread, !b.Params.NotStartSQLThread); err != nil {
		logger.Error("start slave failed:%s", err.Error())
		return err
	}
	return
}

// chooseGtidOrPosition 决定用 gtid auto_position 还是 file/pos 建立复制
// executed_gtid_set 不为空且主从都开启 gtid 时，设置 gtid_purged 后使用 auto_position，
// 多线程复制的 slave 上备份时 file/pos 可能不准，gtid set 是准确的
func (b *BuildMSRelationComp) chooseGtidOrPosition() error {
	gtidSet := mysqlutil.NormalizeGtidSet(b.Params.ExecutedGtidSet)
	if gtidSet != "" {
		localGtidOn, localErr := b.gtidModeOn(b.db)
		masterGtidOn, masterErr := b.gtidModeOn(b.mdb)
		if localErr == nil && masterErr == nil && localGtidOn && masterGtidOn {
			if err := b.setGtidPurged(gtidSet); err != nil {
				return err
			}
			b.Params.IsGtid = true
			return nil
		}
		if b.Params.BinFile == "" {
			return fmt.Errorf("executed_gtid_set is given but gtid can not be used(local gtid_mode on:%v err:%v, "+
				"master gtid_mode on:%v err:%v), and bin_file is empty", localGtidOn, localErr, masterGtidOn, masterErr)
		}
		logger.Warn("executed_gtid_set is given but gtid can not be used(local gtid_mode on:%v err:%v, "+
			"master gtid_mode on:%v err:%v), use bin_file and bin_position", localGtidOn, localErr, masterGtidOn, masterErr)
		b.Params.IsGtid = false
	}
	if !b.Params.IsGtid && (b.Params.BinFile == "" || b.Params.BinPosition <= 0) {
		return fmt.Errorf("bin_file and bin_position are required when not using gtid, got bin_file=%s bin_position=%d",
			b.Params.BinFile, b.Params.BinPosition)
	}
	return nil
}

// gtidModeOn gtid_mode 是否为 ON
func (b *BuildMSRelationComp) gtidModeOn(db *native.DbWorker) (bool, error) {
	val, err := db.GetSingleGlobalVar("gtid_mode")
	if err != nil {
		return false, err
	}
	return strings.EqualFold(strings.TrimSpace(val), "ON"), nil
}

// setGtidPurged 设置本地实例的 gtid_purged 为备份一致性位点的 gtid set
// 本地 gtid_executed 已经等于目标值时不处理；不为空时先 reset master 清空本地 binlog 和 gtid_executed
func (b *BuildMSRelationComp) setGtidPurged(gtidSet string) error {
	var localExecuted string
	if err := b.db.Get(&localExecuted, "select @@global.gtid_executed"); err != nil {
		return fmt.Errorf("get local gtid_executed failed: %w", err)
	}
	localExecuted = mysqlutil.NormalizeGtidSet(localExecuted)
	if localExecuted == gtidSet {
		logger.Info("local gtid_executed is already %s, no need to set gtid_purged", gtidSet)
		return nil
	}
	if localExecuted != "" {
		logger.Warn("local gtid_executed is %s, will reset master before set gtid_purged", localExecuted)
		if err := b.db.ResetMaster(); err != nil {
			return fmt.Errorf("reset master before set gtid_purged failed: %w", err)
		}
	}
	setSql := fmt.Sprintf("SET GLOBAL gtid_purged='%s'", gtidSet)
	logger.Info("set gtid_purged: %s", setSql)
	if _, err := b.db.Exec(setSql); err != nil {
		return fmt.Errorf("set global gtid_purged failed: %w", err)
	}
	return nil
}

/**
 * @description: 尝试多次去check show slave status,建立主从关系可能会因为网络等原因,会比较慢
 * @return {*}
 */
func (b *BuildMSRelationComp) CheckBuildOk() (err error) {
	return util.Retry(
		util.RetryConfig{Times: 60, DelayTime: 2 * time.Second},
		func() error { return b.checkSlaveStatus() },
	)
}

// CloseAllDbConn 关闭所有数据库连接
// Init 可能在任意一步失败, b.db / b.mdb 都可能是 nil, Close 内部已兼容
func (b *BuildMSRelationComp) CloseAllDbConn() {
	b.db.Close()
	b.mdb.Close()
}

/**
 * @description: 根据show slave status 检查主从是否建立正常
 * @return {*}
 */
func (b *BuildMSRelationComp) checkSlaveStatus() (err error) {
	ss, err := b.db.ShowSlaveStatus()
	if err != nil {
		logger.Error("exec show slave status failed:%s", err.Error())
	}
	if !ss.ReplSyncIsOk() {
		errMsg := fmt.Sprintf("IOThread:%s,SQLThread:%s", ss.SlaveIORunning, ss.SlaveSQLRunning)
		return fmt.Errorf(errMsg)
	}
	if b.Params.MaxTolerateDelay > 0 && int(ss.SecondsBehindMaster.Int64) > b.Params.MaxTolerateDelay {
		errMsg := fmt.Sprintf(
			"同步线程IO已经正常, 主从延迟%d 大于%d",
			ss.SecondsBehindMaster.Int64,
			b.Params.MaxTolerateDelay,
		)
		return fmt.Errorf(errMsg)
	}
	return nil
}

/**
 * @description: 拼接 change master sql
 * @return {*}
 */
func (b *BuildMSRelationComp) getChangeMasterSql() (changeMasterSQL string) {
	replUser := b.GeneralParam.RuntimeAccountParam.ReplUser
	replPwd := b.GeneralParam.RuntimeAccountParam.ReplPwd
	changeMasterSQL = fmt.Sprintf(
		`CHANGE MASTER TO MASTER_HOST='%s', 
	MASTER_USER ='%s', 
	MASTER_PASSWORD='%s',
	MASTER_PORT=%d,MASTER_LOG_FILE='%s',
	MASTER_LOG_POS=%d`,
		b.Params.MasterHost, replUser, replPwd, b.Params.MasterPort, b.Params.BinFile, b.Params.BinPosition,
	)

	if b.Params.IsGtid {
		// 如果是gtid，则使用gtid方式构建主从复制命令
		changeMasterSQL = fmt.Sprintf(
			`CHANGE MASTER TO MASTER_HOST='%s', 
		MASTER_USER ='%s', MASTER_PASSWORD='%s',MASTER_PORT=%d, MASTER_AUTO_POSITION = 1;`,
			b.Params.MasterHost, replUser, replPwd, b.Params.MasterPort,
		)
	}
	if cmutil.MySQLVersionCompare(b.db.ServerVersion, "8.4.0") > 0 {
		changeMasterSQL = strings.ReplaceAll(changeMasterSQL, "MASTER", "SOURCE")
		changeMasterSQL = strings.Replace(changeMasterSQL, "CHANGE", "CHANGE REPLICATION", 1)
	}
	return
}
