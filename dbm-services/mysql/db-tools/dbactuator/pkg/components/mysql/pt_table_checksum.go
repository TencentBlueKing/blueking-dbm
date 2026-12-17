package mysql

import (
	"bytes"
	"context"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/peripheraltools/v2/checksum"
	"dbm-services/mysql/db-tools/mysql-table-checksum/pkg/config"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path"
	"time"

	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql/common"
	"dbm-services/mysql/db-tools/dbactuator/pkg/core/cst"
	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
	"dbm-services/mysql/db-tools/dbactuator/pkg/tools"

	_ "github.com/go-sql-driver/mysql" // mysql 驱动
	"github.com/jmoiron/sqlx"
	"gopkg.in/yaml.v2"
)

// PtTableChecksumComp 数据校验基本结构
type PtTableChecksumComp struct {
	GeneralParam *components.GeneralParam `json:"general"`
	Params       *PtTableChecksumParam    `json:"extend"`
	PtTableChecksumCtx
	tools *tools.ToolSet
}

// PtTableChecksumParam godoc
type PtTableChecksumParam struct {
	BkBizId                   int64       `json:"bk_biz_id"`                    // 业务 id
	ClusterId                 int64       `json:"cluster_id"`                   // 集群 id
	ImmuteDomain              string      `json:"immute_domain"`                // 集群域名
	MasterIp                  string      `json:"master_ip"`                    // 执行校验的 db ip
	MasterPort                int         `json:"master_port"`                  // 执行校验的 db port
	InnerRole                 string      `json:"inner_role"`                   // 执行校验的 db inner role, 应该是[master, repeater]
	MasterAccessSlaveUser     string      `json:"master_access_slave_user"`     // 从 db 访问 slave 的用户名
	MasterAccessSlavePassword string      `json:"master_access_slave_password"` // 从 db 访问 slave 的密码
	DbPatterns                []string    `json:"db_patterns"`                  // 库表过滤选项
	IgnoreDbs                 []string    `json:"ignore_dbs"`                   // 库表过滤选项
	TablePatterns             []string    `json:"table_patterns"`               // 库表过滤选项
	IgnoreTables              []string    `json:"ignore_tables"`                // 库表过滤选项
	RuntimeHour               int         `json:"runtime_hour"`                 // 校验运行时长
	ReplicateTable            string      `json:"replicate_table"`              // 结果表, 带库前缀
	Slaves                    []SlaveInfo `json:"slaves"`                       // slave 列表
	SystemDbs                 []string    `json:"system_dbs"`                   // 系统表
	StageDBHeader             string      `json:"stage_db_header"`
	RollbackDBTail            string      `json:"rollback_db_tail"`
	DtsMode                   bool        `json:"dts_mode"`
}

// SlaveInfo slave 描述
type SlaveInfo struct {
	Id   int    `json:"id"`   // slave id
	Ip   string `json:"ip"`   // slave ip
	Port int    `json:"port"` // slave port
}

// PtTableChecksumCtx 上下文信息
type PtTableChecksumCtx struct {
	uid     string
	cfgFile string
	dbh     *sqlx.DB
}

func (c *PtTableChecksumComp) CleanLegacy() error {
	conn, err := c.dbh.Connx(context.Background())
	if err != nil {
		return err
	}
	defer func() {
		_ = conn.Close()
	}()

	_, err = conn.ExecContext(
		context.Background(), `SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ;`,
	)
	if err != nil {
		return err
	}

	_, err = conn.ExecContext(context.Background(), `SET BINLOG_FORMAT = 'STATEMENT'`)
	if err != nil {
		return err
	}

	if !c.Params.DtsMode {
		_, err = conn.ExecContext(context.Background(), fmt.Sprintf(`DROP TABLE IF EXISTS %s`, c.Params.ReplicateTable))
		if err != nil {
			return err
		}
	}
	return nil
}

// Precheck 预检查
// master, slaves 连接
// 依赖文件存在
func (c *PtTableChecksumComp) Precheck() (err error) {
	_, err = native.InsObject{
		Host: c.Params.MasterIp,
		Port: c.Params.MasterPort,
		User: c.GeneralParam.RuntimeAccountParam.MonitorUser,
		Pwd:  c.GeneralParam.RuntimeAccountParam.MonitorPwd,
	}.Conn()
	if err != nil {
		logger.Error("connect %s:%d failed:%s", c.Params.MasterIp, c.Params.MasterPort, err.Error())
		return err
	}

	logger.Info("dts mode: %v", c.Params.DtsMode)
	if !c.Params.DtsMode {
		for _, slave := range c.Params.Slaves {
			_, err = native.InsObject{
				Host: slave.Ip,
				Port: slave.Port,
				User: c.Params.MasterAccessSlaveUser,
				Pwd:  c.Params.MasterAccessSlavePassword,
			}.Conn()
			if err != nil {
				logger.Error("connect slave %s:%d failed:%s", slave.Ip, slave.Port, err.Error())
				return err
			}
		}

		err = c.checkSlaveStatus()
		if err != nil {
			logger.Error("slave status check failed: %s", err.Error())
			return err
		}
	}

	c.tools, err = tools.NewToolSetWithPick(tools.ToolMysqlTableChecksum, tools.ToolPtTableChecksum)
	if err != nil {
		logger.Error("init toolset failed: %s", err.Error())
		return err
	}

	return nil
}

// Init 连接 master
func (c *PtTableChecksumComp) Init(uid string) (err error) {
	c.uid = uid

	dsn := fmt.Sprintf(
		`%s:%s@tcp(%s:%d)/test`,
		c.GeneralParam.RuntimeAccountParam.MonitorUser,
		c.GeneralParam.RuntimeAccountParam.MonitorPwd,
		c.Params.MasterIp,
		c.Params.MasterPort,
	)
	c.dbh, err = sqlx.Connect("mysql", dsn)
	if err != nil {
		logger.Error("connect %s failed: %s", dsn, err.Error())
		return err
	}

	return nil
}

// GenerateConfigFile 生成 mysql-table-checksum 配置文件
func (c *PtTableChecksumComp) GenerateConfigFile() (err error) {
	logDir := path.Join(cst.ChecksumInstallPath, "logs")

	cfg := checksum.NewRuntimeConfig(
		c.Params.BkBizId, c.Params.ClusterId, c.Params.MasterPort,
		c.Params.InnerRole, "", c.Params.ImmuteDomain, c.Params.MasterIp,
		c.GeneralParam.RuntimeAccountParam.MonitorUser, c.GeneralParam.RuntimeAccountParam.MonitorPwd,
		"http://127.0.0.1:9999", logDir, c.Params.RuntimeHour, c.tools,
	)

	cfg.PtChecksum.Replicate = c.Params.ReplicateTable

	var ignoreDbs []string
	ignoreDbs = append(ignoreDbs, c.Params.SystemDbs...)
	ignoreDbs = append(
		ignoreDbs, []string{
			fmt.Sprintf(`%s%%`, c.Params.StageDBHeader),
			`bak_%`,
			fmt.Sprintf(`%%%s`, c.Params.RollbackDBTail),
		}...,
	)

	cfg.SetFilter(c.Params.DbPatterns, ignoreDbs, c.Params.TablePatterns, c.Params.IgnoreTables)

	for _, slave := range c.Params.Slaves {
		cfg.Slaves = append(
			cfg.Slaves, config.Host{
				User:     c.Params.MasterAccessSlaveUser,
				Password: c.Params.MasterAccessSlavePassword,
				Ip:       slave.Ip,
				Port:     slave.Port,
			},
		)
	}

	yamlData, err := yaml.Marshal(&cfg)
	if err != nil {
		logger.Error("generate yaml config failed: %s", err.Error())
		return err
	}

	c.cfgFile = path.Join("/tmp", fmt.Sprintf("checksum_%d_%s.yaml", c.Params.MasterPort, c.uid))
	err = os.WriteFile(c.cfgFile, yamlData, 0644)
	if err != nil {
		logger.Error("write config failed: %s", err.Error())
		return err
	}

	logger.Info("mysql-table-checksum config: %s", cfg)
	return nil
}

func (c *PtTableChecksumComp) DoChecksumOld() (err error) {
	errCh1 := make(chan error)
	errCh2 := make(chan error)
	doneCh := make(chan bool)

	if !c.Params.DtsMode {
		go func() {
			ticker := time.NewTicker(5 * time.Second)
			defer ticker.Stop()
			for {
				select {
				case <-doneCh:
					return
				case <-ticker.C:
					err := c.checkSlaveStatus()
					if err != nil {
						errCh1 <- err
					}
				}
			}
		}()
	}

	time.Sleep(6 * time.Second) // 稍微暂停下, 确保检查循环真的起来了

	go func() {
		errCh2 <- c.doChecksum()
	}()

	for {
		if c.Params.DtsMode {
			select {
			case err := <-errCh2:
				doneCh <- true
				if err != nil {
					logger.Error("pt table checksum check failed: %s", err.Error())
					return err
				}
				return nil
			default:
			}
		} else {
			select {
			case err := <-errCh1:
				logger.Error("slave status check failed: %s", err.Error())
				doneCh <- true
				return err
			case err := <-errCh2:
				doneCh <- true
				if err != nil {
					logger.Error("pt table checksum check failed: %s", err.Error())
					return err
				}
				return nil
			default:
			}
		}
	}
}

const slaveStatusWatchInterval = 5 * time.Second

// DoChecksum 跑 demand 校验，非 DtsMode 时并行监控 slave 复制；复制异常则 cancel 子进程。
func (c *PtTableChecksumComp) DoChecksum() (err error) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	if c.Params.DtsMode {
		return c.doChecksumCtx(ctx)
	}

	slaveErrCh := make(chan error, 1)
	go c.watchSlaveStatus(ctx, cancel, slaveErrCh)

	checksumErrCh := make(chan error, 1)
	go func() {
		checksumErrCh <- c.doChecksumCtx(ctx)
	}()

	select {
	case err := <-slaveErrCh:
		logger.Error("slave status check failed: %s", err.Error())
		<-checksumErrCh
		return err
	case err := <-checksumErrCh:
		if err != nil {
			if ctx.Err() != nil {
				return ctx.Err()
			}
			logger.Error("pt table checksum check failed: %s", err.Error())
			return err
		}
		return nil
	}
}

func (c *PtTableChecksumComp) watchSlaveStatus(
	ctx context.Context, cancel context.CancelFunc, errCh chan<- error,
) {
	ticker := time.NewTicker(slaveStatusWatchInterval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			if err := c.checkSlaveStatus(); err != nil {
				select {
				case errCh <- err:
				default:
				}
				cancel()
				return
			}
		}
	}
}

func (c *PtTableChecksumComp) doChecksumCtx(ctx context.Context) (err error) {
	mysqlTableChecksumPath, err := c.tools.Get(tools.ToolMysqlTableChecksum)
	if err != nil {
		logger.Error("get %s failed: %s", tools.ToolMysqlTableChecksum, err.Error())
		return err
	}

	checksumMode := "demand"
	if c.Params.DtsMode {
		checksumMode = "dts-mode"
	}

	command := exec.CommandContext(
		ctx,
		mysqlTableChecksumPath,
		checksumMode,
		"--config", c.cfgFile,
		"--uuid", c.uid,
	)
	logger.Info("command: %s", command)
	var stdout, stderr bytes.Buffer
	command.Stdout = &stdout
	command.Stderr = &stderr

	err = command.Run()
	if ctx.Err() != nil {
		return ctx.Err()
	}
	if err != nil {
		logger.Error("execute check command failed: %s, %s", err.Error(), stderr.String())
		return err
	}

	o := make(map[string]string)
	o["raw_checksum_report"] = stdout.String()
	b, _ := json.Marshal(o)

	fmt.Println(components.WrapperOutputString(string(b)))
	return nil
}

func (c *PtTableChecksumComp) doChecksum() (err error) {
	return c.doChecksumCtx(context.Background())
}

func (c *PtTableChecksumComp) checkSlaveStatus() (err error) {
	var dbCollection []*native.DbWorker
	defer func() {
		for _, db := range dbCollection {
			db.Close()
		}
	}()

	for _, slave := range c.Params.Slaves {
		db, err := native.InsObject{
			Host: slave.Ip,
			Port: slave.Port,
			User: c.Params.MasterAccessSlaveUser,
			Pwd:  c.Params.MasterAccessSlavePassword,
		}.Conn()
		if err != nil {
			return err
		}
		dbCollection = append(dbCollection, db)

		slaveStatus, err := db.ShowSlaveStatus()
		if err != nil {
			return err
		}

		if !slaveStatus.ReplSyncIsOk() {
			return fmt.Errorf(
				"[%s:%d] replication status is abnormal ,IO Thread: %s,SQL Thread:%s",
				slave.Ip,
				slave.Port,
				slaveStatus.SlaveIORunning,
				slaveStatus.SlaveSQLRunning,
			)
		}
	}
	return nil
}

//func (c *PtTableChecksumComp) CopyResult() (err error) {
//	splitR := strings.Split(c.Params.ReplicateTable, ".")
//	sourceDB := splitR[0]
//	sourceTable := splitR[1]
//
//	conn, err := c.dbh.Connx(context.Background())
//	if err != nil {
//		return err
//	}
//	defer func() {
//		_ = conn.Close()
//	}()
//
//	_, err = conn.ExecContext(
//		context.Background(), `SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ;`,
//	)
//	if err != nil {
//		return err
//	}
//
//	_, err = conn.ExecContext(context.Background(), `SET BINLOG_FORMAT = 'STATEMENT'`)
//	if err != nil {
//		return err
//	}
//
//	_, err = conn.ExecContext(
//		context.Background(),
//		fmt.Sprintf(
//			"REPLACE INTO `%s`.`%s` SELECT *, 1 AS reported FROM `%s`.`%s`",
//			native.INFODBA_SCHEMA, "checksum_history", sourceDB, sourceTable,
//		),
//	)
//	if err != nil {
//		return err
//	}
//
//	return nil
//}

// Example 样例
func (c *PtTableChecksumComp) Example() interface{} {
	comp := PtTableChecksumComp{
		GeneralParam: &components.GeneralParam{
			RuntimeAccountParam: components.RuntimeAccountParam{
				MySQLAccountParam: common.AccountMonitorExample,
			},
		},
		Params: &PtTableChecksumParam{
			BkBizId:                   1,
			ClusterId:                 1,
			ImmuteDomain:              "example.db.com",
			MasterIp:                  "127.0.0.1",
			MasterPort:                20000,
			InnerRole:                 "master",
			MasterAccessSlaveUser:     "dummyuser",
			MasterAccessSlavePassword: "dummypassword",
			DbPatterns:                []string{"db1%", "db2%"},
			IgnoreDbs:                 []string{"db11", "db22"},
			TablePatterns:             []string{},
			IgnoreTables:              []string{"table_user_%", "table_mail_%"},
			RuntimeHour:               2,
			ReplicateTable:            fmt.Sprintf("%s.checksum", native.INFODBA_SCHEMA),
			Slaves: []SlaveInfo{
				{
					Id:   11,
					Ip:   "127.0.0.2",
					Port: 20000,
				},
				{
					Id:   12,
					Ip:   "127.0.0.3",
					Port: 20000,
				},
			},
			SystemDbs: []string{native.INFODBA_SCHEMA, native.TEST_DB, "mysql"},
		},
		PtTableChecksumCtx: PtTableChecksumCtx{},
	}
	return comp
}
